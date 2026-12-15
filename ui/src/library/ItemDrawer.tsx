// One video or photo in detail: where it is, a video's type and why (with
// the pin; a photo has no video type), its results with Play (View for a
// photo) and Save a copy, and its runs. A result has a friendly
// name here and when saved; its keyed file name stays underneath as the
// cache identity (spec section 4).
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { isEngineError, type EngineError } from '../engine/client';
import { onEvent } from '../engine/events';
import { errorText } from '../i18n/errors';
import { msgKey, t } from '../i18n/format';
import { labelName } from '../i18n/labels';
import { describeError, log } from '../log';
import { answerCopy, type CopyWarning, getItem, pinType, saveAs, showResult, videoTypes, type ItemDetail } from './api';
import { lookName, statusName, typeHint, typeName, typeWhy } from './names';
import { photoVersionLabel, type PhotoSelection } from './photos';

interface ItemDrawerProps {
  readonly item: string;
  readonly active: boolean;
  readonly returnFocus?: HTMLButtonElement | null;
  readonly onPlay: ( path: string, control: HTMLButtonElement ) => void;
  readonly onViewPhoto: ( selection: PhotoSelection, control: HTMLButtonElement ) => void;
  readonly onClose: () => void;
}

function stemAndExtension( path: string ): { stem: string; ext: string } {
  const name = path.split( /[\\/]/ ).pop() ?? path;
  const dot = name.lastIndexOf( '.' );
  return dot > 0 ? { stem: name.slice( 0, dot ), ext: name.slice( dot + 1 ) } : { stem: name, ext: 'mp4' };
}

function dateText( seconds: number ): string {
  return new Intl.DateTimeFormat( document.documentElement.lang || undefined, { dateStyle: 'medium', timeStyle: 'short' } )
    .format( new Date( seconds * 1000 ) );
}

export function ItemDrawer( { item, active, returnFocus = null, onPlay, onViewPhoto, onClose }: ItemDrawerProps ) {
  const heading = useRef<HTMLHeadingElement>( null );
  const pendingFocus = useRef<{ opener: HTMLButtonElement; previous: Element | null } | null>( null );
  useLayoutEffect( () => { heading.current?.focus( { preventScroll: true } ); }, [] );
  const [ detail, setDetail ] = useState<ItemDetail | null>( null );
  const [ problem, setProblem ] = useState<EngineError | null>( null );
  const [ generation, setGeneration ] = useState( 0 );
  const [ verifiedGeneration, setVerifiedGeneration ] = useState<number | null>( null );
  const [ wasActive, setWasActive ] = useState( active );
  if ( wasActive !== active ) {
    setWasActive( active );
    setVerifiedGeneration( null );
  }
  const [ types, setTypes ] = useState<readonly string[]>( [] );

  useLayoutEffect( () => {
    pendingFocus.current = returnFocus === null ? null : { opener: returnFocus, previous: document.activeElement };
  }, [ returnFocus ] );

  useLayoutEffect( () => {
    const pending = pendingFocus.current;
    if ( !active || pending === null || ( verifiedGeneration !== generation && detail !== null ) ) { return; }
    pendingFocus.current = null;
    // The opener may disappear during revalidation. Keep any focus the user moved meanwhile.
    if ( document.activeElement === document.body || document.activeElement === pending.previous ) {
      ( pending.opener.isConnected && !pending.opener.disabled ? pending.opener : heading.current )
        ?.focus( { preventScroll: true } );
    }
  }, [ active, detail, generation, returnFocus, verifiedGeneration ] );

  useEffect( () => {
    videoTypes().then( setTypes, ( error: unknown ) => { log.warn( `video types: ${describeError( error )}` ); } );
  }, [] );

  useEffect( () => onEvent( 'catalog.changed', ( data ) => {
    const items = data[ 'items' ];
    if ( data[ 'all' ] === true || ( Array.isArray( items ) && items.includes( item ) ) ) {
      setGeneration( ( value ) => value + 1 );
    }
  } ), [ item ] );

  useEffect( () => {
    if ( !active ) { return; }
    let live = true;
    getItem( item ).then( ( found ) => {
      if ( live ) {
        setDetail( found );
        setVerifiedGeneration( generation );
      }
    }, ( error: unknown ) => {
      log.warn( `catalog.get failed: ${describeError( error )}` );
      if ( live ) {
        setDetail( null );
        setProblem( isEngineError( error ) ? error : { code: 'unknown', params: {} } );
      }
    } );
    return () => { live = false; };
  }, [ active, item, generation ] );

  const fail = ( what: string ) => ( error: unknown ) => {
    log.warn( `${what} failed: ${describeError( error )}` );
    setProblem( isEngineError( error ) ? error : { code: 'unknown', params: {} } );
  };

  const pin = ( value: string ) => {
    setProblem( null );
    pinType( item, value === '' ? null : value ).then( () => { setGeneration( ( current ) => current + 1 ); }, fail( 'catalog.pin_type' ) );
  };

  const source = detail?.locations.find( ( location ) => location.availability === 'present' )?.path ?? null;
  const photo = detail?.kind === 'photo';
  const previews = detail?.preview_files ?? [];
  const playbackPending = verifiedGeneration !== generation;

  return (
    <aside className="item-drawer" aria-labelledby="item-drawer-title">
      <div className="item-drawer-head">
        <h3 id="item-drawer-title" ref={heading} tabIndex={-1}>{detail?.name ?? t( 'library.loading' )}</h3>
        <button type="button" onClick={onClose}>{t( 'library.close_details' )}</button>
      </div>
      {problem !== null && <p className="run-problem" role="alert">{errorText( problem )}</p>}
      {detail !== null && (
        <>
          <dl className="item-facts">
            <dt>{t( 'library.col.status' )}</dt>
            <dd>{statusName( detail.status )}</dd>
            {!photo && (
              <>
                <dt>{t( 'library.col.type' )}</dt>
                <dd>
                  <span>{typeName( detail.type.profile )}</span>
                  <span className="item-why">{typeWhy( detail.type )}</span>
                </dd>
              </>
            )}
          </dl>

          {!photo && (
            <label className="item-pin">
              <span>{t( 'library.pin_label' )}</span>
              <select value={detail.pin ?? ''} onChange={( event ) => { pin( event.target.value ); }}>
                <option value="">{t( 'type.auto' )}</option>
                {types.map( ( profile ) => (
                  <option key={profile} value={profile} title={typeHint( profile ) ?? undefined}>{typeName( profile )}</option>
                ) )}
              </select>
            </label>
          )}

          {!photo && (
            <section aria-labelledby="item-previews-title">
              <h4 id="item-previews-title">{t( 'library.previews' )}</h4>
              {previews.length === 0 && <p>{t( 'library.no_previews' )}</p>}
              {previews.length > 0 && <ul className="item-results">
                {previews.map( ( preview, index ) => (
                  <li key={preview.path}>
                    <button type="button" disabled={verifiedGeneration !== generation}
                      onClick={event => { onPlay( preview.path, event.currentTarget ); }}>
                      {t( 'library.play_preview', { number: index + 1 } )}
                    </button>
                    <span>{dateText( preview.ended_at )}</span>
                  </li>
                ) )}
              </ul>}
            </section>
          )}
          <h4>{t( 'library.results' )}</h4>
          {detail.output_files.length === 0 && (
            <p>{previews.length > 0 ? t( 'library.no_full_result' ) : t( 'library.no_results' )}</p>
          )}
          <ul className="item-results">
            {detail.output_files.map( ( output, index ) => {
              const pathId = `result-path-${String( index )}`;
              const versionId = photo && detail.output_files.length > 1 ? `result-version-${String( index )}` : null;
              const viewDescription = versionId === null ? pathId : [ versionId, pathId ].join( ' ' );
              return (
                <li key={output.path}>
                  <span className="item-result-name">
                    {t( 'library.result_name', { name: stemAndExtension( detail.name ).stem } )}
                    {versionId !== null && (
                      <> <span className="item-result-version" id={versionId}>{photoVersionLabel( index )}</span></>
                    )}
                  </span>
                  <span className="item-path" id={pathId}>{output.path}</span>
                  {output.present
                    ? (
                      <>
                        <button type="button" className="primary" aria-describedby={viewDescription} disabled={playbackPending}
                          onClick={( event ) => {
                            if ( photo ) { onViewPhoto( { detail, path: output.path, original: false }, event.currentTarget ); }
                            else { onPlay( output.path, event.currentTarget ); }
                          }}>
                          {photo ? t( 'library.view' ) : t( 'library.play' )}
                        </button>
                        <ResultActions key={`${String( generation )}-${String( active )}`} item={item}
                          pathId={pathId} output={output.path} original={source ?? detail.name}
                          enabled={active && verifiedGeneration === generation} />
                      </>
                    )
                    : <span>{t( 'library.result_missing' )}</span>}
                </li>
              );
            } )}
          </ul>

          {detail.censors.length > 0 && (
            <>
              <h4>{t( 'library.col.censors' )}</h4>
              <ul className="item-censors">
                {detail.censors.map( ( censor ) => (
                  <li key={censor.label}>
                    <span>{labelName( censor.label )}</span>
                    <span className="item-why">{censor.looks.map( lookName ).join( ', ' )}</span>
                  </li>
                ) )}
              </ul>
            </>
          )}

          <h4>{t( 'library.where' )}</h4>
          <ul className="item-locations">
            {detail.locations.map( ( location ) => (
              <li key={location.path}>
                <span className="item-path">{location.path}</span>
                <span className="item-why">{t( msgKey( 'availability.', location.availability ) )}</span>
                {location.availability === 'present' && (
                  <button type="button" disabled={playbackPending} onClick={( event ) => {
                    if ( photo ) { onViewPhoto( { detail, path: location.path, original: true }, event.currentTarget ); }
                    else { onPlay( location.path, event.currentTarget ); }
                  }}>
                    {photo ? t( 'library.view_source' ) : t( 'library.play_source' )}
                  </button>
                )}
              </li>
            ) )}
          </ul>

          <h4>{t( 'library.history' )}</h4>
          {detail.history.length === 0 && <p>{t( 'library.no_history' )}</p>}
          <ul className="item-history">
            {detail.history.slice( 0, 10 ).map( ( run ) => (
              <li key={`${String( run.started_at )}-${run.outcome}`}>
                <span>{dateText( run.ended_at )}</span>
                <span>{t( msgKey( 'history.outcome.', run.outcome ) )}</span>
                {!photo && run.preview && <span>{t( 'queue.preview' )}</span>}
              </li>
            ) )}
          </ul>
        </>
      )}
    </aside>
  );
}

// Scope each reply to one keyed output and drawer generation. A late
// completion must never report success against a refreshed result.
function ResultActions( { item, output, original, pathId, enabled }: {
  item: string; output: string; original: string; pathId: string; enabled: boolean;
} ) {
  const [ pending, setPending ] = useState( false );
  const [ saved, setSaved ] = useState<string | null>( null );
  const [ problem, setProblem ] = useState<EngineError | null>( null );

  const [ warning, setWarning ] = useState<CopyWarning | null>( null );
  const waiting = useRef<CopyWarning | null>( null );
  const live = useRef( true );

  const answer = ( choice: CopyWarning, accepted: boolean ) => {
    void answerCopy( choice, accepted ).catch( ( error: unknown ) => {
      log.warn( `copy decision failed: ${describeError( error )}` );
      setProblem( { code: 'ui.files.changed', params: {} } );
    } );
  };

  useLayoutEffect( () => {
    live.current = true;
    return () => {
      live.current = false;
      if ( waiting.current !== null ) { answer( waiting.current, false ); }
    };
  }, [] );

  const run = async ( action: 'copy' | 'show' ) => {
    setPending( true );
    setProblem( null );
    setSaved( null );
    try {
      if ( action === 'show' ) {
        await showResult( item, output );
      } else {
        const { stem } = stemAndExtension( original );
        const { ext } = stemAndExtension( output );
        setSaved( await saveAs( item, output, t( 'library.save_title' ), t( 'library.save_name', { stem, ext } ),
          choice => {
            if ( !live.current ) { answer( choice, false ); return; }
            waiting.current = choice;
            setWarning( choice );
          } ) );
      }
    } catch ( error ) {
      log.warn( `${action} result failed: ${describeError( error )}` );
      setProblem( isEngineError( error ) ? error : { code: 'unknown', params: {} } );
    } finally {
      waiting.current = null;
      setWarning( null );
      setPending( false );
    }
  };

  return (
    <>
      <button type="button" aria-describedby={pathId} disabled={!enabled || pending}
        onClick={() => { void run( 'show' ); }}>{t( 'library.show_result' )}</button>
      <button type="button" aria-describedby={pathId} disabled={!enabled || pending}
        onClick={() => { void run( 'copy' ); }}>{t( 'library.save_as' )}</button>
      {warning !== null && <CopyDialog warning={warning} decide={accepted => {
        waiting.current = null;
        setWarning( null );
        answer( warning, accepted );
      }} />}
      {pending && <span role="status">{t( 'library.loading' )}</span>}
      {saved !== null && <span className="item-path" role="status">{t( 'library.saved', { path: saved } )}</span>}
      {problem !== null && <span className="run-problem" role="alert">{errorText( problem )}</span>}
    </>
  );
}

function CopyDialog( { warning, decide }: { warning: CopyWarning; decide: ( accepted: boolean ) => void } ) {
  const dialog = useRef<HTMLDialogElement>( null );
  const cancel = useRef<HTMLButtonElement>( null );
  useEffect( () => {
    const element = dialog.current;
    element?.showModal();
    cancel.current?.focus();
    return () => { element?.close(); };
  }, [] );
  return (
    <dialog ref={dialog} className="queue-confirm" aria-labelledby="copy-title" aria-describedby="copy-warning copy-path"
      onCancel={event => { event.preventDefault(); decide( false ); }}>
      <h2 id="copy-title">{t( 'library.save_title' )}</h2>
      <p id="copy-warning">{warning.watch === 'watched' ? t( 'library.save_warning' ) : t( 'library.save_uncertain' )}</p>
      <p className="item-path" id="copy-path">{warning.path}</p>
      <div className="queue-actions">
        <button ref={cancel} type="button" onClick={() => { decide( false ); }}>{t( 'library.save_cancel' )}</button>
        <button type="button" onClick={() => { decide( true ); }}>{t( 'library.save_anyway' )}</button>
      </div>
    </dialog>
  );
}
