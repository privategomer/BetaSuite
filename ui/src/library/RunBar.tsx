// Estimates and queues the chosen inputs. A preview only runs available videos.
// Each file is its own job so the queue can reorder them independently.
import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { isEngineError, type EngineError } from '../engine/client';
import { onEvent } from '../engine/events';
import { errorText } from '../i18n/errors';
import { t } from '../i18n/format';
import { describeError, log } from '../log';
import { estimate, getItem, PREVIEW_SECONDS, type Estimate, type Kind } from './api';
import { protect } from '../unsaved';
import { onSettingsWritten } from '../settings/api';
import { canSubmit, queueNow, submitBatch, useQueue } from './jobs';
import { formatSeconds } from './names';

interface RunBarProps {
  readonly items: readonly string[];
  readonly onSubmitted: ( items: readonly string[] ) => void;
}

interface Input {
  readonly id: string;
  readonly path: string;
  readonly kind: Kind;
}

async function presentInput( id: string ): Promise<Input | null> {
  try {
    const detail = await getItem( id );
    const location = detail.locations.find( entry => entry.availability === 'present' );
    return location === undefined ? null : { id, path: location.path, kind: detail.kind };
  } catch ( error: unknown ) {
    if ( isEngineError( error ) && error.code === 'catalog.no_such_item' ) { return null; }
    throw error;
  }
}

interface Mode {
  readonly inputs: readonly Input[];
  readonly estimate: Estimate | null;
  readonly failed: boolean;
}

async function measure( inputs: readonly Input[], preview: boolean ): Promise<Mode> {
  try {
    const result = inputs.length === 0 ? null : await estimate( inputs.map( input => input.path ), preview );
    return { inputs, estimate: result, failed: false };
  } catch ( error: unknown ) {
    log.warn( `estimate failed: ${describeError( error )}` );
    return { inputs, estimate: null, failed: true };
  }
}

function estimateText( result: Estimate | null, failed: boolean ): string {
  if ( failed ) { return t( 'run.estimate_failed' ); }
  if ( result === null ) { return t( 'run.estimating' ); }
  if ( result.seconds !== null ) {
    return result.basis === 'probe'
      ? t( 'run.estimate_probe', { time: formatSeconds( result.seconds ) } )
      : t( 'run.estimate', { time: formatSeconds( result.seconds ) } );
  }
  return result.probing ? t( 'run.estimate_measuring' ) : t( 'run.estimate_none' );
}

interface Selection {
  readonly key: string;
  readonly items: readonly string[];
}

interface Measured {
  readonly selection: Selection;
  readonly generation: number;
  readonly catalogGeneration: number;
  readonly connection: number;
  readonly full: Mode | null;
  readonly preview: Mode | null;
}

export function RunBar( { items, onSubmitted }: RunBarProps ) {
  const [ measured, setMeasured ] = useState<Measured | null>( null );
  const [ generation, setGeneration ] = useState( 0 );
  const [ catalogGeneration, setCatalogGeneration ] = useState( 0 );
  const [ problem, setProblem ] = useState<{ error: EngineError; key: string; connection: number } | null>( null );
  const queue = useQueue();
  const scope = useId();
  const key = JSON.stringify( items );
  const [ selection, setSelection ] = useState<Selection>( { key, items } );
  if ( selection.key !== key ) {
    setSelection( { key, items } );
    if ( problem !== null && problem.key !== key ) { setProblem( null ); }
  }

  const latest = useRef<{ selection: Selection; catalogGeneration: number } | null>( null );
  useLayoutEffect( () => {
    latest.current = { selection, catalogGeneration };
    return () => { latest.current = null; };
  }, [ selection, catalogGeneration ] );

  useEffect( () => onSettingsWritten( () => { setGeneration( value => value + 1 ); } ), [] );
  useEffect( () => onEvent( 'job.probed', () => { setGeneration( value => value + 1 ); } ), [] );
  useEffect( () => onEvent( 'catalog.changed', data => {
    const changed = data[ 'items' ];
    if ( data[ 'all' ] === true || ( Array.isArray( changed ) && selection.items.some( id => changed.includes( id ) ) ) ) {
      setCatalogGeneration( value => value + 1 );
    }
  } ), [ selection ] );

  useEffect( () => {
    if ( !queue.online ) { return; }
    let live = true;
    const request = { selection, generation, catalogGeneration, connection: queue.connection };
    const load = async () => {
      const found = await Promise.all( selection.items.map( presentInput ) );
      if ( !live ) { return null; }
      const inputs = found.filter( input => input !== null );
      const [ full, preview ] = await Promise.all( [
        measure( inputs, false ), measure( inputs.filter( input => input.kind === 'video' ), true ),
      ] );
      return { ...request, full, preview };
    };
    void load().then( result => {
      if ( live && result !== null ) { setMeasured( result ); }
    }, ( error: unknown ) => {
      log.warn( `catalog lookup for estimate failed: ${describeError( error )}` );
      if ( live ) { setMeasured( { ...request, full: null, preview: null } ); }
    } );
    return () => { live = false; };
  }, [ selection, generation, catalogGeneration, queue.connection, queue.online ] );

  const current = measured?.selection === selection && measured.generation === generation
    && measured.catalogGeneration === catalogGeneration && measured.connection === queue.connection ? measured : null;
  const full = current?.full ?? null;
  const preview = current?.preview ?? null;
  const lookupFailed = current !== null && full === null;
  const none = full?.inputs.length === 0;
  const showPreview = current === null || ( preview !== null && preview.inputs.length > 0 );
  const partialPreview = preview !== null && preview.inputs.length < items.length;
  const canRun = ( mode: Mode | null ) => mode !== null && !mode.failed && mode.inputs.length > 0 && canSubmit( queue );
  const nudge = preview?.estimate?.look_seen === false;

  const run = ( asPreview: boolean ) => {
    const mode = asPreview ? preview : full;
    if ( mode === null || !canRun( mode ) ) { return; }
    protect( 'work', () => {
      // Apply may refresh estimates. The reviewed input selection still has to match.
      if ( latest.current?.selection !== selection || latest.current.catalogGeneration !== catalogGeneration
        || queueNow().connection !== queue.connection ) { return; }
      setProblem( null );
      void submitBatch( mode.inputs.map( input => input.path ), asPreview ).then( ( { submitted, error } ) => {
        const accepted = mode.inputs.slice( 0, submitted ).map( input => input.id );
        if ( submitted > 0 ) {
          log.info( `${String( submitted )} ${asPreview ? 'preview' : 'full'} job(s) submitted` );
          onSubmitted( accepted );
        }
        if ( error !== undefined ) {
          log.warn( `job.submit failed: ${describeError( error )}` );
          if ( latest.current?.selection === selection && queueNow().connection === queue.connection ) {
            setProblem( {
              error: isEngineError( error ) ? error : { code: 'unknown', params: {} },
              key: JSON.stringify( selection.items.filter( id => !accepted.includes( id ) ) ),
              connection: queue.connection,
            } );
          }
        }
      } );
    } );
  };

  return (
    <div className="run-bar" role="region" aria-label={t( 'run.region' )}>
      <span className="run-count">{t( 'run.chosen', { count: items.length } )}</span>
      <div className="run-action">
        <button type="button" className="primary" disabled={!canRun( full )} onClick={() => { run( false ); }}>
          {t( 'run.run' )}
        </button>
        {!none && <span className="run-estimate">{estimateText( full?.estimate ?? null, lookupFailed || full?.failed === true )}</span>}
      </div>
      {showPreview && (
        <div className="run-action">
          <button type="button" aria-describedby={partialPreview ? scope : undefined} className={nudge ? 'nudged' : undefined} disabled={!canRun( preview )} onClick={() => { run( true ); }}>
            {t( 'run.preview', { seconds: PREVIEW_SECONDS } )}
          </button>
          <span className="run-estimate">{estimateText( preview?.estimate ?? null, preview?.failed === true )}</span>
          {partialPreview && <span id={scope} className="run-estimate">{t( 'run.preview_scope' )}</span>}
        </div>
      )}
      {nudge && <p className="run-nudge">{t( 'run.nudge', { seconds: PREVIEW_SECONDS } )}</p>}
      {none && <p className="run-problem">{t( 'run.none_present' )}</p>}
      {( lookupFailed || full?.failed === true || preview?.failed === true ) && (
        <button type="button" onClick={() => { setGeneration( value => value + 1 ); }}>{t( 'run.retry_estimate' )}</button>
      )}
      {problem?.key === selection.key && problem.connection === queue.connection && <p className="run-problem" role="alert">{errorText( problem.error )}</p>}
    </div>
  );
}
