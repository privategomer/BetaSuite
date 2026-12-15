import { convertFileSrc } from '@tauri-apps/api/core';
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { FeedbackPanel } from '../feedback/FeedbackPanel';
import { listMarks } from '../feedback/api';
import { t } from '../i18n/format';
import { describeError, log } from '../log';
import { getItem, openVideo, type OutputFile } from '../library/api';
import { firstCensoredPhoto, firstOriginalPhoto, photoOrder, photoVersionLabel, type LibraryPhotoSession } from '../library/photos';
import type { PlayableVideo } from '../shell';

interface Direction {
  readonly available: boolean;
  readonly move: () => void;
}

interface PhotoViewerProps {
  readonly selectionKey: string;
  readonly name: string;
  readonly originalPath: string | null;
  readonly resultPath: string | null;
  readonly versions?: readonly OutputFile[];
  readonly startOriginal: boolean;
  readonly prepared?: PlayableVideo;
  readonly onClose: () => void;
  readonly previous?: Direction;
  readonly next?: Direction;
  readonly moving?: boolean;
  readonly navigationError?: boolean;
}

function PhotoImage( { path, prepared, original, onLoaded, onRetry }: {
  path: string;
  prepared?: PlayableVideo;
  original: boolean;
  onLoaded: ( loaded: boolean ) => void;
  onRetry: () => void;
} ) {
  const [ file, setFile ] = useState( prepared?.path === path ? prepared : null );
  const [ failed, setFailed ] = useState( false );
  const [ attempt, setAttempt ] = useState( 0 );

  useEffect( () => {
    if ( attempt === 0 && prepared?.path === path ) { return; }
    let live = true;
    openVideo( path ).then( opened => {
      if ( live ) { setFile( opened ); }
    }, ( reason: unknown ) => {
      log.warn( `opening photo failed: ${describeError( reason )}` );
      if ( live ) { setFailed( true ); }
    } );
    return () => { live = false; };
  }, [ path, prepared, attempt ] );

  useEffect( () => {
    if ( file !== null ) { log.info( `showing ${file.name}` ); }
  }, [ file ] );

  if ( failed ) {
    return (
      <div className="photo-load-error">
        <p className="player-error" role="alert">{t( 'photo.error' )}</p>
        <button type="button" onClick={() => {
          onRetry();
          setFailed( false );
          setFile( null );
          setAttempt( value => value + 1 );
        }}>{t( 'photo.retry' )}</button>
      </div>
    );
  }
  if ( file === null ) { return <p role="status">{t( 'photo.loading' )}</p>; }
  return (
    <div className="player-frame">
      <img className="photo" src={file.file_url ?? convertFileSrc( file.path )}
        alt={original ? t( 'photo.alt_original', { name: file.name } ) : t( 'photo.alt', { name: file.name } )}
        onLoad={() => {
          log.debug( `photo shown at ${Math.round( performance.now() ).toString()} ms` );
          onLoaded( true );
        }}
        onError={() => {
          log.warn( `cannot show ${file.name}` );
          onLoaded( false );
          setFailed( true );
        }} />
    </div>
  );
}

function PhotoComparison( { originalPath, resultPath: startResult, startOriginal, prepared, versions }: Pick<PhotoViewerProps,
  'originalPath' | 'resultPath' | 'startOriginal' | 'prepared' | 'versions'> ) {
  const [ showOriginal, setShowOriginal ] = useState( startOriginal );
  const [ resultPath, setResultPath ] = useState( startResult );
  const [ resultLoaded, setResultLoaded ] = useState( false );
  const stage = useRef<HTMLDivElement>( null );
  const path = showOriginal ? originalPath : resultPath;
  return (
    <>
      {versions !== undefined && versions.filter( version => version.present ).length > 1 && (
        <label className="photo-version">
          <span>{t( 'photo.result_version' )}</span>
          <select value={resultPath ?? ''} onChange={event => {
            setResultLoaded( false );
            setResultPath( event.currentTarget.value );
            setShowOriginal( false );
          }}>
            {versions.map( ( version, index ) => version.present && (
              <option key={version.path} value={version.path}>{photoVersionLabel( index )}</option>
            ) )}
          </select>
        </label>
      )}
      <div className="player-stage" ref={stage} tabIndex={-1}>
        {path !== null && <PhotoImage key={path} path={path} prepared={prepared} original={showOriginal}
          onRetry={() => { stage.current?.focus( { preventScroll: true } ); }}
          onLoaded={loaded => { if ( !showOriginal ) { setResultLoaded( loaded ); } }} />}
      </div>
      {originalPath !== null && resultPath !== null && (
        <div className="player-controls" role="group" aria-label={t( 'photo.comparison' )}>
          <button type="button" onClick={() => {
            setResultLoaded( false );
            setShowOriginal( !showOriginal );
          }}>
            {showOriginal ? t( 'photo.show_result' ) : t( 'photo.show_original' )}
          </button>
        </div>
      )}
      {!showOriginal && resultLoaded && resultPath !== null && (
        <FeedbackPanel path={resultPath} now={() => 0} pause={() => undefined} seek={() => undefined} />
      )}
    </>
  );
}

function PhotoViewer( props: PhotoViewerProps ) {
  const { name, onClose, previous, next, moving = false, navigationError = false } = props;
  const root = useRef<HTMLElement>( null );
  const close = useRef<HTMLButtonElement>( null );
  const back = useRef<HTMLButtonElement>( null );
  const forward = useRef<HTMLButtonElement>( null );
  useLayoutEffect( () => { close.current?.focus( { preventScroll: true } ); }, [] );

  useEffect( () => {
    if ( previous === undefined || next === undefined ) { return; }
    const onKey = ( event: KeyboardEvent ) => {
      const target = event.target;
      if ( event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey
        || !( target instanceof HTMLElement ) || root.current === null
        || ( target !== document.body && !root.current.contains( target ) )
        || target.closest( '.feedback, input, select, textarea, [contenteditable]' ) !== null
        || root.current.querySelector( '.feedback-ask' ) !== null || document.querySelector( 'dialog[open]' ) !== null ) {
        return;
      }
      const action = event.key === 'ArrowLeft' ? previous : event.key === 'ArrowRight' ? next : null;
      if ( action !== null ) {
        event.preventDefault();
        if ( action.available && !moving ) {
          ( event.key === 'ArrowLeft' ? back : forward ).current?.focus( { preventScroll: true } );
          action.move();
        }
      }
    };
    window.addEventListener( 'keydown', onKey );
    return () => { window.removeEventListener( 'keydown', onKey ); };
  }, [ previous, next, moving ] );

  return (
    <section ref={root} className="player photo-viewer" aria-label={t( 'photo.controls' )}>
      <div className="player-bar">
        <span className="player-file" aria-live="polite">{name}</span>
        <button ref={close} type="button" onClick={onClose}>{t( 'photo.close' )}</button>
        {previous !== undefined && next !== undefined && (
          <div className="photo-navigation" role="group" aria-label={t( 'photo.navigation' )}>
            <button ref={back} type="button" aria-disabled={!previous.available || moving} onClick={() => {
              if ( previous.available && !moving ) { previous.move(); }
            }}>{t( 'photo.previous' )}</button>
            <button ref={forward} type="button" aria-disabled={!next.available || moving} onClick={() => {
              if ( next.available && !moving ) { next.move(); }
            }}>{t( 'photo.next' )}</button>
          </div>
        )}
      </div>
      {moving && <p role="status">{t( 'photo.loading' )}</p>}
      {navigationError && <p role="alert">{t( 'photo.navigation_error' )}</p>}
      <PhotoComparison key={props.selectionKey} {...props} />
    </section>
  );
}

export function LibraryPhotoViewer( { session, onClose }: { session: LibraryPhotoSession; onClose: () => void } ) {
  const [ order ] = useState( () => photoOrder( session ) );
  const [ current, setCurrent ] = useState( { index: order.start, selection: session.selection } );
  const [ exhausted, setExhausted ] = useState<readonly number[]>( [] );
  const [ navigationError, setNavigationError ] = useState( false );
  const [ moving, setMoving ] = useState( false );
  const request = useRef<AbortController | null>( null );
  useLayoutEffect( () => () => { request.current?.abort(); }, [] );

  const available = ( step: -1 | 1 ) => !exhausted.includes( step ) && order.canMove( current.index, step );
  const move = ( step: -1 | 1 ) => {
    if ( request.current !== null ) { return; }
    const controller = new AbortController();
    request.current = controller;
    setMoving( true );
    setNavigationError( false );
    order.move( current.index, step, controller.signal ).then( found => {
      if ( controller.signal.aborted ) { return; }
      if ( found === null ) { setExhausted( edges => [ ...edges, step ] ); }
      else {
        setExhausted( [] );
        setCurrent( found );
      }
    }, ( reason: unknown ) => {
      if ( !controller.signal.aborted ) {
        log.warn( `photo navigation failed: ${describeError( reason )}` );
        setNavigationError( true );
      }
    } ).finally( () => {
      if ( !controller.signal.aborted ) {
        request.current = null;
        setMoving( false );
      }
    } );
  };

  const { detail, original, path } = current.selection;
  return <PhotoViewer selectionKey={detail.item} name={detail.name} onClose={onClose}
    originalPath={original ? path : firstOriginalPhoto( detail )}
    resultPath={original ? firstCensoredPhoto( detail ) : path}
    versions={detail.output_files}
    startOriginal={original} previous={{ available: available( -1 ), move: () => { move( -1 ); } }}
    next={{ available: available( 1 ), move: () => { move( 1 ); } }} moving={moving} navigationError={navigationError} />;
}

export function StandalonePhotoViewer( { photo, onClose }: { photo: PlayableVideo; onClose: () => void } ) {
  const [ originalPath, setOriginalPath ] = useState<string | null>( null );
  useEffect( () => {
    const controller = new AbortController();
    const findOriginal = async () => {
      const marks = await listMarks( photo.path );
      controller.signal.throwIfAborted();
      if ( marks.result?.kind !== 'photo' ) { return; }
      const detail = await getItem( marks.result.item );
      controller.signal.throwIfAborted();
      setOriginalPath( firstOriginalPhoto( detail ) );
    };
    findOriginal().catch( ( reason: unknown ) => {
      if ( !controller.signal.aborted ) { log.warn( `finding the original failed: ${describeError( reason )}` ); }
    } );
    return () => { controller.abort(); };
  }, [ photo.path ] );

  return <PhotoViewer selectionKey={photo.path} name={photo.name} onClose={onClose} originalPath={originalPath}
    resultPath={photo.path} startOriginal={false} prepared={photo} />;
}
