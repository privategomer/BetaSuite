import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { UnsavedDialog } from './components/UnsavedDialog';
import { Player } from './components/Player';
import { LibraryPhotoViewer } from './components/PhotoViewer';
import { StatusStrip } from './components/StatusStrip';
import { t } from './i18n/format';
import { revealHelpOrigin } from './help/focus';
import { HELP_HOME, type HelpRequest, type OpenHelp } from './help/location';
import { describeError, log } from './log';
import { StyleEditor } from './hide/StyleEditor';
import { WhatToHide } from './hide/WhatToHide';
import { useAppIcon } from './appIcon';
import { JobBenchmark } from './benchmark';
import { useBackground } from './library/background';
import { queueNow } from './library/jobs';
import { LibraryView, type PlaybackOrigin } from './library/LibraryView';
import type { LibraryPhotoSession } from './library/photos';
import { RunCloseDialog } from './library/RunCloseDialog';
import { ModelsView } from './models/ModelsView';
import { PerformanceView } from './resources/PerformanceView';
import { UpdateActions, UpdateDialog, useReleaseUpdates } from './releases/Updates';
import { StickersView } from './stickers/StickersView';
import { StorageView } from './resources/StorageView';
import { AllSettings } from './settings/AllSettings';
import { SettingsView } from './settings/SettingsView';
import { registerStyleEditor } from './settings/structured';
import { uiReady, type StartupInfo } from './shell';
import { closeWindow, onCloseRequested, protect, stay, usePrompt } from './unsaved';

interface AppProps {
  startup: StartupInfo | null;
}

// The help panel and the reference it shows load on first use, keeping
// them out of the startup bundle.
const AboutView = lazy( () => import( './about/AboutView' ).then( ( module ) => ( { default: module.AboutView } ) ) );
const HelpPanel = lazy( () => import( './help/HelpPanel' ).then( ( module ) => ( { default: module.HelpPanel } ) ) );

registerStyleEditor( 'censor_style', StyleEditor );
registerStyleEditor( 'frame_style', StyleEditor );
registerStyleEditor( 'window_style', StyleEditor );

type View = 'library' | 'player' | 'photo' | 'what_to_hide' | 'models' | 'stickers' | 'performance' | 'storage' | 'settings' | 'all_settings' | 'about';

function startView( view: StartupInfo[ 'view' ] | undefined, opening: boolean ): View {
  switch ( view ) {
    case 'library': return 'library';
    case 'player': return 'player';
    case 'what-to-hide': return 'what_to_hide';
    case 'models': return 'models';
    case 'performance': return 'performance';
    case 'storage': return 'storage';
    case 'settings': return 'settings';
    case 'all-settings': return 'all_settings';
    case 'about': return 'about';
    default: return opening ? 'player' : 'library';
  }
}

export function App( { startup }: AppProps ) {
  const [ view, setView ] = useState<View>( startView( startup?.view, startup?.open !== null && startup?.open !== undefined ) );
  const [ libraryVisited, setLibraryVisited ] = useState( view === 'library' );
  // A library video to play: the path, and a count so the same one plays again.
  const [ playing, setPlaying ] = useState<{ path: string; nonce: number } | null>( null );
  const [ photo, setPhoto ] = useState<LibraryPhotoSession | null>( null );
  const [ playback, setPlayback ] = useState<{ origin: PlaybackOrigin; viewer: 'player' | 'photo' } | null>( null );
  const [ closingRun, setClosingRun ] = useState( false );
  const [ stickerOrigin, setStickerOrigin ] = useState<{ label: string; opener: HTMLButtonElement } | null>( null );
  const [ stickerVisit, setStickerVisit ] = useState( 0 );
  const [ managingStickers, setManagingStickers ] = useState( false );
  const returnFocus = useRef<HTMLButtonElement | null>( null );
  const manageStickers = useCallback( ( label: string, opener: HTMLButtonElement ) => {
    setStickerOrigin( { label, opener } );
    setView( 'stickers' );
  }, [] );
  const returnToLook = () => {
    if ( stickerOrigin === null || managingStickers ) { return; }
    returnFocus.current = stickerOrigin.opener;
    setStickerVisit( visit => visit + 1 );
    setView( 'what_to_hide' );
    setStickerOrigin( null );
  };
  useLayoutEffect( () => {
    if ( view === 'what_to_hide' && returnFocus.current !== null ) {
      returnFocus.current.focus();
      returnFocus.current = null;
    }
  }, [ view ] );
  const updates = useReleaseUpdates( startup?.native_updates === true );
  useBackground();
  useAppIcon();
  const play = useCallback( ( path: string, origin: PlaybackOrigin ) => {
    protect( 'leave', () => {
      setPlayback( { origin, viewer: 'player' } );
      setPlaying( ( current ) => ( { path, nonce: ( current?.nonce ?? 0 ) + 1 } ) );
      setView( 'player' );
    } );
  }, [] );
  const viewPhoto = useCallback( ( session: LibraryPhotoSession, origin: PlaybackOrigin ) => {
    protect( 'leave', () => {
      setPlayback( { origin, viewer: 'photo' } );
      setPhoto( session );
      setView( 'photo' );
    } );
  }, [] );
  const [ help, setHelp ] = useState<HelpRequest | null>( () => (
    startup?.help_topic == null ? null : { topic: startup.help_topic }
  ) );
  const onHelp = useCallback<OpenHelp>( ( topic, legacyAnchor, origin ) => { setHelp( { topic, legacyAnchor, origin } ); }, [] );
  const closeHelp = useCallback( () => { setHelp( null ); }, [] );
  const previousHelp = useRef<HelpRequest | null>( null );
  useLayoutEffect( () => {
    const origin = previousHelp.current?.origin;
    previousHelp.current = help;
    if ( help === null && origin?.isConnected === true ) {
      // The panel is gone and the settings have their full width again.
      revealHelpOrigin( origin );
      origin.focus( { preventScroll: true } );
    }
  }, [ help ] );
  const prompt = usePrompt();
  const go = ( target: View ) => {
    if ( managingStickers ) { return; }
    if ( target === 'what_to_hide' && stickerOrigin !== null ) {
      returnToLook();
      return;
    }
    if ( target !== view ) {
      protect( 'leave', () => {
        if ( target === 'library' ) { setLibraryVisited( true ); }
        if ( view === 'library' ) { setPlayback( null ); }
        if ( view === 'photo' ) { setPhoto( null ); }
        setStickerOrigin( null );
        setView( target );
      } );
    }
  };

  useEffect( () => {
    const unlisten = onCloseRequested( () => { protect( 'close', () => {
      const queue = queueNow();
      if ( queue.busy || queue.submitting ) {
        setClosingRun( true );
      } else {
        closeWindow().catch( ( error: unknown ) => { log.error( `close_window failed: ${describeError( error )}` ); } );
      }
    } ); } );
    return () => { unlisten.then( ( stop ) => { stop(); }, () => undefined ); };
  }, [] );

  useEffect( () => {
    // Show the window once the first render is in the DOM. WebKitGTK stalls
    // about a second when a window is shown before its page has content.
    // Not tied to requestAnimationFrame: a hidden window may never get one.
    uiReady( t( 'app.window_title' ) ).catch( ( error: unknown ) => {
      log.error( `ui_ready failed: ${describeError( error )}` );
    } );
  }, [] );

  const tab = ( id: View, label: string ) => (
    <button type="button" className="nav-tab" disabled={managingStickers}
      aria-current={view === id ? 'page' : undefined} onClick={() => { go( id ); }}>
      {label}
    </button>
  );

  return (
    <div className="app">
      {startup?.measure_job != null && <JobBenchmark request={startup.measure_job} />}
      <header className="app-header">
        <h1>{t( 'app.name' )}</h1>
        <nav className="app-nav" aria-label={t( 'nav.label' )}>
          {tab( 'library', t( 'nav.library' ) )}
          {tab( 'player', t( 'nav.player' ) )}
          {tab( 'what_to_hide', t( 'nav.what_to_hide' ) )}
          {tab( 'models', t( 'nav.models' ) )}
          {tab( 'stickers', t( 'nav.stickers' ) )}
          {tab( 'performance', t( 'nav.performance' ) )}
          {tab( 'storage', t( 'nav.storage' ) )}
          {tab( 'settings', t( 'nav.settings' ) )}
          {tab( 'all_settings', t( 'nav.all_settings' ) )}
          {tab( 'about', t( 'nav.about' ) )}
          <button type="button" className="nav-tab" aria-expanded={help !== null} aria-controls={help === null ? undefined : 'desktop-help'} onClick={( event ) => {
            if ( help === null ) {
              onHelp( HELP_HOME, undefined, event.currentTarget );
            } else {
              closeHelp();
            }
          }}>
            {t( 'help.title' )}
          </button>
        </nav>
      </header>
      <div className="app-body">
      <main className="app-main">
        {/* The player stays mounted, so a video keeps its place across views. */}
        <div className="view" hidden={view !== 'player'}>
          <Player openAtStart={startup?.open ?? null} openError={startup?.open_error ?? null} request={playing}
            suspendPlayback={view !== 'player'} onBack={view === 'player' && playback?.viewer === 'player' ? () => { go( 'library' ); } : undefined}
            onPicked={() => { setPlayback( null ); }} measureScrub={startup?.measure_scrub ?? false}
            measureScrubOnce={startup?.measure_scrub_once ?? false} />
        </div>
        {libraryVisited && <LibraryView active={view === 'library'} returnOrigin={view === 'library' ? playback?.origin ?? null : null}
          onPlay={play} onViewPhoto={viewPhoto} onHelp={onHelp} refreshMs={startup?.measure_library_scroll ?? null} />}
        {view === 'photo' && photo !== null && <LibraryPhotoViewer session={photo} onClose={() => { go( 'library' ); }} />}
        {( view === 'what_to_hide' || stickerOrigin !== null ) &&
          <WhatToHide onHelp={onHelp} active={view === 'what_to_hide'} visit={stickerVisit} onManageStickers={manageStickers} />}
        {view === 'models' && <ModelsView />}
        {view === 'stickers' && <StickersView onBusyChange={setManagingStickers}
          returnToLook={stickerOrigin === null ? undefined : { label: stickerOrigin.label, back: returnToLook }} />}
        {view === 'performance' && <PerformanceView />}
        {view === 'storage' && <StorageView />}
        {view === 'settings' && <SettingsView onHelp={onHelp} />}
        {view === 'all_settings' && <AllSettings initialQuery={startup?.search ?? ''} onHelp={onHelp} />}
        {view === 'about' && <Suspense fallback={null}><AboutView uninstall={startup?.native_uninstall_choice === true} updates={
          startup?.native_updates === true ? <UpdateActions updates={updates} /> : null
        } /></Suspense>}
      </main>
      {help !== null && (
        <Suspense fallback={null}>
          <HelpPanel request={help} onClose={closeHelp} />
        </Suspense>
      )}
      </div>
      {startup?.native_updates === true && <UpdateDialog updates={updates} installed={startup.version} />}
      {prompt !== null && (
        <UnsavedDialog guard={prompt.guard} intent={prompt.intent} onStay={stay} />
      )}
      {closingRun && (
        <RunCloseDialog
          onClose={() => {
            setClosingRun( false );
            closeWindow().catch( ( error: unknown ) => { log.error( `close_window failed: ${describeError( error )}` ); } );
          }}
          onStay={() => { setClosingRun( false ); }}
        />
      )}
      <StatusStrip />
    </div>
  );
}
