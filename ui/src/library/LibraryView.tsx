// The library (spec section 3): every video and photo the catalog points
// at, with its blurred thumbnail, status, video type and why (a photo has
// none), censors applied, results, size and when it was added. Sorted and
// filtered by the engine, a page at a time, kept live by catalog.changed.
// Files come in by the add buttons, a watched folder, or a drop on the
// window.
import { getCurrentWebview } from '@tauri-apps/api/webview';
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { abortBenchmark, measureLibraryScroll } from '../benchmark';
import { isEngineError, type EngineError } from '../engine/client';
import { onEvent } from '../engine/events';
import { useEngineStatus } from '../engine/status';
import type { OpenHelp } from '../help/location';
import { errorText } from '../i18n/errors';
import { msgKey, t } from '../i18n/format';
import { labelName } from '../i18n/labels';
import { describeError, log } from '../log';
import {
  addFiles, addFolder, listFolders, listItems, pickFiles, pickFolder, removeFolder, rescan, videoTypes,
  type Filters, type Folder, type Item, type Kind, type ListPage, type OutputState, type Sort, type Status,
} from './api';
import { ItemDrawer } from './ItemDrawer';
import { LibraryOptions } from './LibraryOptions';
import { formatBytes, lookName, MEDIA_EXTENSIONS, statusName, typeName, typeWhy } from './names';
import type { LibraryPhotoSession } from './photos';
import { QueuePanel } from './QueuePanel';
import { RunBar } from './RunBar';
import { Thumb } from './Thumb';

const PAGE = 100;
const MAX_PAGE = 500;
const NO_ITEMS: readonly Item[] = [];
const SCROLL_PANES = '.library-table-wrap, .library-side, .item-drawer';
const STATUSES: readonly Status[] = [ 'new', 'queued', 'processing', 'done', 'failed' ];
const OUTPUTS: readonly OutputState[] = [ 'present', 'missing', 'none' ];
const SORTS: readonly Sort[] = [ 'name', 'added_at', 'size', 'status' ];
const KINDS: readonly Kind[] = [ 'video', 'photo' ];

export interface PlaybackOrigin {
  readonly surface: 'drawer' | 'queue';
  readonly control: HTMLButtonElement;
}

interface LibraryViewProps {
  readonly active?: boolean;
  readonly returnOrigin?: PlaybackOrigin | null;
  readonly refreshMs: number | null;
  readonly onPlay: ( path: string, origin: PlaybackOrigin ) => void;
  readonly onViewPhoto?: ( session: LibraryPhotoSession, origin: PlaybackOrigin ) => void;
  readonly onHelp: OpenHelp;
}

function dateText( seconds: number ): string {
  return new Intl.DateTimeFormat( document.documentElement.lang || undefined, { dateStyle: 'medium' } )
    .format( new Date( seconds * 1000 ) );
}

function FoldersPanel( { onFailure, scanGeneration }: { onFailure: ( error: unknown ) => void; scanGeneration: number } ) {
  const [ folders, setFolders ] = useState<readonly Folder[]>( [] );
  const [ byFolder, setByFolder ] = useState( false );
  const [ generation, setGeneration ] = useState( 0 );

  useEffect( () => onEvent( 'catalog.changed', () => { setGeneration( ( value ) => value + 1 ); } ), [] );
  useEffect( () => {
    let live = true;
    listFolders().then( values => { if ( live ) { setFolders( values ); } },
      ( error: unknown ) => { log.warn( `catalog.folders: ${describeError( error )}` ); } );
    return () => { live = false; };
  }, [ generation, scanGeneration ] );

  const add = () => {
    pickFolder( t( 'library.folder_dialog' ) ).then( async ( path ) => {
      if ( path !== null ) {
        await addFolder( path, byFolder );
        setGeneration( ( value ) => value + 1 );
      }
    } ).catch( onFailure );
  };

  return (
    <section className="folders" aria-labelledby="folders-title">
      <h3 id="folders-title">{t( 'library.folders' )}</h3>
      <ul>
        {folders.map( ( folder ) => (
          <li key={folder.folder}>
            <span className="item-path">{folder.path}</span>
            <span className="item-why">
              {folder.available ? t( 'library.folder_items', { count: folder.items } ) : t( 'library.folder_offline' )}
              {folder.type_from_folder && <span>{t( 'library.folder_types' )}</span>}
            </span>
            <button type="button" onClick={() => {
              removeFolder( folder.folder ).then( () => { setGeneration( ( value ) => value + 1 ); }, onFailure );
            }}>{t( 'library.folder_remove' )}</button>
          </li>
        ) )}
      </ul>
      <label className="folders-option">
        <input type="checkbox" checked={byFolder} onChange={( event ) => { setByFolder( event.target.checked ); }} />
        <span>{t( 'library.folder_by_name' )}</span>
      </label>
      <button type="button" onClick={add}>{t( 'library.add_folder' )}</button>
    </section>
  );
}

export function LibraryView( { active = true, returnOrigin = null, onPlay, onViewPhoto, onHelp, refreshMs }: LibraryViewProps ) {
  const engine = useEngineStatus();
  const root = useRef<HTMLElement>( null );
  const scroll = useRef( new WeakMap<Element, { top: number; left: number }>() );
  const drawerOrigin = useRef<HTMLButtonElement>( null );
  const table = useRef<HTMLDivElement>( null );
  const measuring = useRef( false );
  const [ listing, setListing ] = useState<{ query: object; page: ListPage } | null>( null );
  const [ listError, setListError ] = useState<EngineError | null>( null );
  const [ shown, setShown ] = useState( PAGE );
  const [ sort, setSort ] = useState<Sort>( 'added_at' );
  const [ descending, setDescending ] = useState( true );
  const [ kind, setKind ] = useState<Kind | ''>( '' );
  const [ status, setStatus ] = useState<Status | ''>( '' );
  const [ previews, setPreviews ] = useState( false );
  const [ doneToday, setDoneToday ] = useState( false );
  const [ type, setType ] = useState( '' );
  const [ output, setOutput ] = useState<OutputState | ''>( '' );
  const [ label, setLabel ] = useState( '' );
  const [ look, setLook ] = useState( '' );
  const [ types, setTypes ] = useState<readonly string[]>( [] );
  const [ chosen, setChosen ] = useState<ReadonlySet<string>>( new Set() );
  const [ open, setOpen ] = useState<string | null>( null );
  const [ folders, setFolders ] = useState( false );
  const [ problem, setProblem ] = useState<EngineError | null>( null );
  const [ notice, setNotice ] = useState<string | null>( null );
  const [ generation, setGeneration ] = useState( 0 );
  const scanRequest = useRef<AbortController | null>( null );
  const [ scan, setScan ] = useState<{
    state: 'pending' | 'complete' | 'failed' | 'busy' | 'unconfirmed'; error?: EngineError;
  } | null>( null );
  const [ scanGeneration, setScanGeneration ] = useState( 0 );
  const [ versions, setVersions ] = useState<Readonly<Record<string, number>>>( {} );
  const ready = engine.state === 'ready';

  useEffect( () => () => { scanRequest.current?.abort(); }, [] );

  const filter = useMemo( (): Filters => {
    const out: Filters = {};
    if ( kind !== '' ) { out.kind = [ kind ]; }
    if ( status !== '' ) { out.status = [ status ]; }
    if ( previews ) { out.previews = true; }
    if ( doneToday ) { out.done_today = true; }
    if ( type !== '' ) { out.type = [ type ]; }
    if ( output !== '' ) { out.output = [ output ]; }
    if ( label !== '' || look !== '' ) {
      out.censored = {};
      if ( label !== '' ) { out.censored.labels = [ label ]; }
      if ( look !== '' ) { out.censored.looks = [ look ]; }
    }
    return out;
  }, [ kind, status, type, output, label, look, previews, doneToday ] );
  const query = useMemo( () => ( { filter, sort, descending } ), [ filter, sort, descending ] );
  const page = ready && listing?.query === query ? listing.page : null;
  const items = page?.items ?? NO_ITEMS;
  const total = page?.total ?? 0;
  const pending = page?.pending ?? 0;

  const openItem = ( id: string, origin: HTMLButtonElement ) => {
    drawerOrigin.current = origin;
    setOpen( id );
  };
  const changeQuery = ( change: () => void ) => {
    change();
    setShown( PAGE );
    setOpen( null );
    setListError( null );
    if ( table.current !== null ) { table.current.scrollTop = 0; }
  };

  // Hidden views can have their scroll offsets reset by the WebView.
  useLayoutEffect( () => {
    const section = root.current;
    if ( section === null ) { return; }
    if ( !active ) {
      const focused = document.activeElement;
      if ( focused instanceof HTMLElement && section.contains( focused ) ) { focused.blur(); }
      return;
    }
    for ( const pane of [ section, ...section.querySelectorAll( SCROLL_PANES ) ] ) {
      const saved = scroll.current.get( pane );
      if ( saved !== undefined ) {
        pane.scrollTop = saved.top;
        pane.scrollLeft = saved.left;
      }
    }
  }, [ active ] );

  useLayoutEffect( () => {
    if ( !active || returnOrigin?.surface !== 'queue' ) { return; }
    const opener = returnOrigin.control;
    const fallback = root.current?.querySelector<HTMLElement>( '#queue-title' );
    ( opener.isConnected && !opener.disabled && opener.closest( 'details:not([open])' ) === null ? opener : fallback )
      ?.focus( { preventScroll: true } );
  }, [ active, returnOrigin ] );

  const rememberScroll = () => {
    const section = root.current;
    if ( !active || section === null ) { return false; }
    for ( const pane of [ section, ...section.querySelectorAll( SCROLL_PANES ) ] ) {
      scroll.current.set( pane, { top: pane.scrollTop, left: pane.scrollLeft } );
    }
    return true;
  };
  const play = ( path: string, control: HTMLButtonElement, surface: PlaybackOrigin['surface'] ) => {
    if ( rememberScroll() ) { onPlay( path, { control, surface } ); }
  };

  // The engine evaluates the local calendar date when it handles the query.
  useEffect( () => {
    if ( !active || !doneToday ) { return; }
    let day = new Date().toDateString();
    let timer: number;
    const schedule = () => {
      window.clearTimeout( timer );
      const now = new Date();
      if ( now.toDateString() !== day ) {
        day = now.toDateString();
        setGeneration( value => value + 1 );
      }
      const midnight = new Date( now.getFullYear(), now.getMonth(), now.getDate() + 1 );
      timer = window.setTimeout( schedule, midnight.getTime() - now.getTime() );
    };
    schedule();
    window.addEventListener( 'focus', schedule );
    return () => { window.clearTimeout( timer ); window.removeEventListener( 'focus', schedule ); };
  }, [ active, doneToday ] );

  // The catalog changed: list again soon, a few times a second at most.
  useEffect( () => {
    let timer: number | undefined;
    const off = onEvent( 'catalog.changed', ( data ) => {
      const changed = data[ 'items' ];
      if ( Array.isArray( changed ) ) {
        setVersions( ( current ) => {
          const next = { ...current };
          for ( const id of changed ) {
            if ( typeof id === 'string' ) {
              next[ id ] = ( next[ id ] ?? 0 ) + 1;
            }
          }
          return next;
        } );
      }
      window.clearTimeout( timer );
      timer = window.setTimeout( () => { setGeneration( ( value ) => value + 1 ); }, 300 );
    } );
    return () => { off(); window.clearTimeout( timer ); };
  }, [] );

  useEffect( () => {
    if ( !active || !ready ) {
      return;
    }
    videoTypes().then( setTypes, ( error: unknown ) => { log.warn( `video types: ${describeError( error )}` ); } );
  }, [ active, ready ] );

  useEffect( () => {
    if ( !active || !ready ) {
      return;
    }
    let live = true;
    const limit = refreshMs === null ? shown : 1000;
    const fetchPage = ( offset: number ) => (
      listItems( query.filter, query.sort, query.descending, offset, Math.min( limit - offset, MAX_PAGE ) )
    );
    // Keep the ordinary single request and respect the server limit on deep pages.
    const request = limit <= MAX_PAGE
      ? fetchPage( 0 )
      : Promise.all( [
        fetchPage( 0 ),
        Promise.all( Array.from( { length: Math.ceil( limit / MAX_PAGE ) - 1 }, ( _, i ) => fetchPage( ( i + 1 ) * MAX_PAGE ) ) ),
      ] ).then( ( [ first, rest ] ) => ( { ...first, items: [ ...first.items, ...rest.flatMap( part => part.items ) ] } ) );
    request.then( ( result ) => {
      if ( live ) {
        setListing( { query, page: result } );
        setListError( null );
      }
    }, ( error: unknown ) => {
      log.warn( `catalog.list failed: ${describeError( error )}` );
      if ( live ) {
        setListing( null );
        setListError( isEngineError( error ) ? error : { code: 'unknown', params: {} } );
      }
    } );
    return () => { live = false; };
  }, [ active, ready, query, shown, generation, refreshMs ] );

  useEffect( () => {
    if ( refreshMs === null || items.length !== 1000 || total !== 1000 || table.current === null || measuring.current ) {
      return;
    }
    measuring.current = true;
    measureLibraryScroll( table.current, refreshMs ).catch( ( error: unknown ) => {
      abortBenchmark( 'scroll-measure', error );
    } );
  }, [ items.length, total, refreshMs ] );

  const add = useCallback( ( paths: readonly string[] ) => {
    if ( paths.length === 0 ) {
      return;
    }
    setProblem( null );
    addFiles( paths ).then( async ( result ) => {
      // A dropped folder is not a file: watch it instead.
      const folderPaths = result.refused.filter( ( refusal ) => refusal.reason === 'not_a_file' )
        .map( ( refusal ) => paths[ refusal.index ] ).filter( ( path ): path is string => path !== undefined );
      for ( const path of folderPaths ) {
        await addFolder( path, false );
      }
      const refused = result.refused.length - folderPaths.length;
      setNotice( t( 'library.added', { files: result.accepted, folders: folderPaths.length, refused } ) );
    } ).catch( ( error: unknown ) => {
      log.warn( `adding failed: ${describeError( error )}` );
      if ( isEngineError( error ) ) {
        setProblem( error );
      }
    } );
  }, [] );

  // Files and folders dropped on the window (Tauri's own drag-drop events).
  useEffect( () => {
    if ( !active ) { return; }
    let live = true;
    const off = getCurrentWebview().onDragDropEvent( ( event ) => {
      if ( live && event.payload.type === 'drop' ) {
        log.info( `${String( event.payload.paths.length )} path(s) dropped` );
        add( event.payload.paths );
      }
    } );
    return () => { live = false; off.then( ( stop ) => { stop(); }, () => undefined ); };
  }, [ active, add ] );

  const chooseFiles = () => {
    pickFiles( t( 'library.files_dialog' ), t( 'library.files_filter' ), MEDIA_EXTENSIONS ).then( add, ( error: unknown ) => {
      log.warn( `pick_files failed: ${describeError( error )}` );
    } );
  };

  const folderChangeFailed = ( error: unknown ) => {
    log.warn( `folder change failed: ${describeError( error )}` );
    if ( isEngineError( error ) ) {
      setProblem( error );
    }
  };
  const scanFolders = () => {
    if ( engine.state !== 'ready' || scanRequest.current !== null ) { return; }
    const request = new AbortController();
    scanRequest.current = request;
    setProblem( null );
    setScan( { state: 'pending' } );
    rescan( engine.pid, request.signal ).then( state => {
      if ( request.signal.aborted ) { return; }
      scanRequest.current = null;
      setScan( { state } );
      if ( state !== 'busy' ) {
        setGeneration( value => value + 1 );
        setScanGeneration( value => value + 1 );
      }
    }, ( error: unknown ) => {
      if ( request.signal.aborted ) { return; }
      scanRequest.current = null;
      log.warn( `catalog.rescan: ${describeError( error )}` );
      setScan( { state: 'unconfirmed', error: isEngineError( error ) ? error : undefined } );
    } );
  };

  const toggle = ( item: string ) => {
    setChosen( ( current ) => {
      const next = new Set( current );
      if ( next.has( item ) ) {
        next.delete( item );
      } else {
        next.add( item );
      }
      return next;
    } );
  };
  const allChosen = items.length > 0 && items.every( ( item ) => chosen.has( item.item ) );
  const labels = useMemo( () => [ ...new Set( [ ...items.flatMap( ( item ) => item.censors.map( ( censor ) => censor.label ) ),
    ...( label === '' ? [] : [ label ] ) ] ) ].sort(), [ items, label ] );
  // Kinds of look are data too: those the listed videos' results used.
  const looks = useMemo( () => [ ...new Set( [ ...items.flatMap( ( item ) => item.censors.flatMap( ( censor ) => censor.looks ) ),
    ...( look === '' ? [] : [ look ] ) ] ) ].sort(), [ items, look ] );

  return (
    <section ref={root} className="view library" aria-labelledby="library-title" hidden={!active} inert={!active}
      onScrollCapture={event => {
        const pane = event.target;
        if ( active && pane instanceof Element ) {
          scroll.current.set( pane, { top: pane.scrollTop, left: pane.scrollLeft } );
        }
      }}>
      <div className="library-head">
        <h2 id="library-title">{t( 'library.title' )}</h2>
        <div className="library-actions">
          <button type="button" className="primary" onClick={chooseFiles}>{t( 'library.add_files' )}</button>
          <button type="button" aria-disabled={!ready || scan?.state === 'pending'} onClick={scanFolders}>{t( 'library.rescan' )}</button>
          <button type="button" aria-expanded={folders} onClick={() => { setFolders( !folders ); }}>{t( 'library.folders' )}</button>
        </div>
      </div>
      {/* A separate status row shrinks the Queue scrollport even when empty. */}
      <p className="library-hint">
        {scan === null && t( 'library.drop_hint' )}
        <span role="status">
          {scan?.state === 'pending' && t( 'library.rescan.pending' )}
          {scan?.state === 'complete' && t( 'library.rescan.complete' )}
        </span>
        {( scan?.state === 'failed' || scan?.state === 'busy' || scan?.state === 'unconfirmed' ) && <span className="run-problem" role="alert">
          {scan.error === undefined ? null : <>{errorText( scan.error )}{' '}</>}
          {scan.state === 'failed' && t( 'library.rescan.failed' )}
          {scan.state === 'busy' && t( 'library.rescan.busy' )}
          {scan.state === 'unconfirmed' && t( 'library.rescan.unconfirmed' )}
        </span>}
      </p>
      {notice !== null && <p role="status">{notice}</p>}
      {problem !== null && <p className="run-problem" role="alert">{errorText( problem )}</p>}
      {active && folders && <FoldersPanel onFailure={folderChangeFailed} scanGeneration={scanGeneration} />}

      {listError !== null && <p className="run-problem" role="alert">{errorText( listError )}</p>}
      <div className="library-quick-filters" role="group" aria-label={t( 'library.quick_filters' )}>
        <button type="button" aria-pressed={previews} onClick={() => { changeQuery( () => { setPreviews( !previews ); } ); }}>
          {t( 'library.previews' )}
        </button>
        <button type="button" aria-pressed={doneToday} onClick={() => { changeQuery( () => { setDoneToday( !doneToday ); } ); }}>
          {t( 'library.done_today' )}
        </button>
        <button type="button" aria-pressed={status === 'failed'}
          onClick={() => { changeQuery( () => { setStatus( status === 'failed' ? '' : 'failed' ); } ); }}>
          {statusName( 'failed' )}
        </button>
      </div>
      <div className="library-filters" role="group" aria-label={t( 'library.filters' )}>
        <label>
          <span>{t( 'library.kind' )}</span>
          <select value={kind} onChange={( event ) => { changeQuery( () => { setKind( event.target.value as Kind | '' ); } ); }}>
            <option value="">{t( 'library.any' )}</option>
            {KINDS.map( ( value ) => <option key={value} value={value}>{t( msgKey( 'library.kinds.', value ) )}</option> )}
          </select>
        </label>
        <label>
          <span>{t( 'library.col.status' )}</span>
          <select value={status} onChange={( event ) => { changeQuery( () => { setStatus( event.target.value as Status | '' ); } ); }}>
            <option value="">{t( 'library.any' )}</option>
            {STATUSES.map( ( value ) => <option key={value} value={value}>{statusName( value )}</option> )}
          </select>
        </label>
        <label>
          <span>{t( 'library.col.type' )}</span>
          <select value={type} onChange={( event ) => { changeQuery( () => { setType( event.target.value ); } ); }}>
            <option value="">{t( 'library.any' )}</option>
            <option value="auto">{t( 'type.auto' )}</option>{/* catalog-ignore: the engine's filter token for no pinned type */}
            {types.map( ( value ) => <option key={value} value={value}>{typeName( value )}</option> )}
          </select>
        </label>
        <label>
          <span>{t( 'library.col.results' )}</span>
          <select value={output} onChange={( event ) => { changeQuery( () => { setOutput( event.target.value as OutputState | '' ); } ); }}>
            <option value="">{t( 'library.any' )}</option>
            {OUTPUTS.map( ( value ) => <option key={value} value={value}>{t( msgKey( 'library.output.', value ) )}</option> )}
          </select>
        </label>
        <label>
          <span>{t( 'library.filter_label' )}</span>
          <select value={label} onChange={( event ) => { changeQuery( () => { setLabel( event.target.value ); } ); }}>
            <option value="">{t( 'library.any' )}</option>
            {labels.map( ( value ) => <option key={value} value={value}>{labelName( value )}</option> )}
          </select>
        </label>
        <label>
          <span>{t( 'library.filter_look' )}</span>
          <select value={look} onChange={( event ) => { changeQuery( () => { setLook( event.target.value ); } ); }}>
            <option value="">{t( 'library.any' )}</option>
            {looks.map( ( value ) => <option key={value} value={value}>{lookName( value )}</option> )}
          </select>
        </label>
        <label>
          <span>{t( 'library.sort' )}</span>
          <select value={sort} onChange={( event ) => { changeQuery( () => { setSort( event.target.value as Sort ); } ); }}>
            {SORTS.map( ( value ) => <option key={value} value={value}>{t( msgKey( 'library.sort.', value ) )}</option> )}
          </select>
        </label>
        <button type="button" aria-pressed={descending} onClick={() => { changeQuery( () => { setDescending( !descending ); } ); }}>
          {descending ? t( 'library.descending' ) : t( 'library.ascending' )}
        </button>
      </div>

      <div className="library-body">
        <div ref={table} className="library-table-wrap">
          <table className="library-table">
            <caption className="visually-hidden">
              {t( 'library.caption', { shown: items.length, total } )}
            </caption>
            <thead>
              <tr>
                <th scope="col">
                  <input
                    type="checkbox"
                    aria-label={t( 'library.choose_all' )}
                    checked={allChosen}
                    onChange={() => { setChosen( allChosen ? new Set() : new Set( items.map( ( item ) => item.item ) ) ); }}
                  />
                </th>
                <th scope="col"><span className="visually-hidden">{t( 'library.col.thumb' )}</span></th>
                <th scope="col">{t( 'library.col.name' )}</th>
                <th scope="col">{t( 'library.col.status' )}</th>
                <th scope="col">{t( 'library.col.type' )}</th>
                <th scope="col">{t( 'library.col.censors' )}</th>
                <th scope="col">{t( 'library.col.results' )}</th>
                <th scope="col">{t( 'library.col.size' )}</th>
                <th scope="col">{t( 'library.col.added' )}</th>
              </tr>
            </thead>
            <tbody>
              {items.map( ( item ) => (
                <tr key={item.item} aria-selected={chosen.has( item.item )} className={open === item.item ? 'is-open' : undefined}>
                  <td>
                    <input
                      type="checkbox"
                      aria-label={t( 'library.choose', { name: item.name } )}
                      checked={chosen.has( item.item )}
                      onChange={() => { toggle( item.item ); }}
                    />
                  </td>
                  <td><Thumb item={item.item} name={item.name} version={versions[ item.item ] ?? 0} active={active} /></td>
                  <td>
                    <button type="button" className="link" onClick={event => { openItem( item.item, event.currentTarget ); }}>{item.name}</button>
                    {previews && <div>
                      <button type="button" className="link" aria-label={t( 'library.view_item_previews', { name: item.name } )}
                        onClick={event => { openItem( item.item, event.currentTarget ); }}>{t( 'library.view_previews' )}</button>
                    </div>}
                    {item.kind === 'photo' && <span className="chip">{t( 'library.photo_badge' )}</span>}
                    {item.availability !== 'present' && (
                      <span className="item-why">{t( msgKey( 'availability.', item.availability ) )}</span>
                    )}
                  </td>
                  <td>{statusName( item.status )}</td>
                  <td>
                    {item.kind === 'video' && (
                      <>
                        <span>{typeName( item.type.profile )}</span>
                        <span className="item-why">{typeWhy( item.type )}</span>
                      </>
                    )}
                  </td>
                  <td>
                    {item.censors.map( ( censor ) => (
                      <span key={censor.label} className="chip" title={censor.looks.map( lookName ).join( ', ' )}>
                        {labelName( censor.label )}
                      </span>
                    ) )}
                  </td>
                  <td>
                    {item.outputs > 0 && t( 'library.results_count', { count: item.outputs } )}
                    {item.outputs_missing > 0 && <span className="item-why">{t( 'library.results_missing', { count: item.outputs_missing } )}</span>}
                  </td>
                  <td>{formatBytes( item.size )}</td>
                  <td>{dateText( item.added_at )}</td>
                </tr>
              ) )}
            </tbody>
          </table>
          {items.length === 0 && page !== null && <p className="queue-empty">
            {Object.keys( filter ).length === 0 && pending === 0 ? t( 'library.empty' ) : t( 'library.none_match' )}
          </p>}
          {pending > 0 && <p role="status">{t( 'library.pending', { count: pending } )}</p>}
          {items.length < total && (
            <button type="button" onClick={() => { setShown( shown + PAGE ); }}>{t( 'library.more', { count: total - items.length } )}</button>
          )}
        </div>
        <div className="library-side">
          {active && chosen.size > 0 && <RunBar items={[ ...chosen ]} onSubmitted={ids => {
            setChosen( current => new Set( [ ...current ].filter( id => !ids.includes( id ) ) ) );
          }} />}
          <QueuePanel active={active} onPlay={( path, control ) => { play( path, control, 'queue' ); }} />
          {active && <LibraryOptions onHelp={onHelp} />}
        </div>
      </div>
      {open !== null && <ItemDrawer key={open} item={open} active={active}
        returnFocus={returnOrigin?.surface === 'drawer' ? returnOrigin.control : null}
        onPlay={( path, control ) => { play( path, control, 'drawer' ); }} onViewPhoto={( selection, control ) => {
        if ( rememberScroll() ) {
          onViewPhoto?.( { selection, items, total, fetchPage: offset => listItems( filter, sort, descending, offset, PAGE ) },
            { control, surface: 'drawer' } );
        }
      }} onClose={() => {
        setOpen( null );
        drawerOrigin.current?.focus( { preventScroll: true } );
      }} />}
    </section>
  );
}
