// Reverse mode's "show men's whole bodies" switch, with the person model it
// needs. Turning it on starts that model's download at once, so a run does
// not wait for it; the size and progress show here, from the same model
// events the Models page follows. The model is whichever person model the
// settings select (models.list in_use), so a newer default needs no change.
import { useEffect, useId, useState } from 'react';
import { isEngineError } from '../engine/client';
import { errorText } from '../i18n/errors';
import { t } from '../i18n/format';
import { describeError, log } from '../log';
import { installModel, listModels, type ModelsList } from '../models/api';
import { megabytes, modelName } from '../models/ModelsView';
import { markQueued, useModelEvents } from '../models/store';

const NEEDS_DOWNLOAD = new Set( [ 'absent', 'partial' ] );

interface PersonWindowsProps {
  readonly on: boolean;
  readonly evidence?: string;
  readonly disabled: boolean;
  readonly onFocus?: ( field: HTMLInputElement ) => void;
  readonly onChange: ( on: boolean ) => void;
}

export function PersonWindows( { on, evidence, disabled, onFocus, onChange }: PersonWindowsProps ) {
  const id = useId();
  const events = useModelEvents();
  const [ models, setModels ] = useState<ModelsList | null>( null );
  const [ problem, setProblem ] = useState<string | null>( null );

  useEffect( () => {
    let live = true;
    listModels().then(
      ( list ) => { if ( live ) { setModels( list ); } },
      ( error: unknown ) => { log.warn( `models not listed: ${describeError( error )}` ); },
    );
    return () => { live = false; };
  }, [ events.version ] );

  const modelId = models?.in_use.person ?? null;
  const row = models?.models.find( ( model ) => model.id === modelId );
  const progress = modelId === null ? undefined : events.active.get( modelId );
  const failure = modelId === null ? undefined : events.failures.get( modelId );
  const missing = row !== undefined && NEEDS_DOWNLOAD.has( row.state ) && progress === undefined;

  const download = () => {
    if ( row === undefined ) {
      return;
    }
    setProblem( null );
    log.info( `person windows: downloading ${row.id}` );
    markQueued( row.id );
    installModel( row.id ).catch( ( error: unknown ) => {
      log.error( `person model download not started: ${describeError( error )}` );
      setProblem( isEngineError( error ) ? errorText( error ) : t( 'models.request_failed' ) );
    } );
  };
  const toggle = ( next: boolean ) => {
    onChange( next );
    if ( next && missing && failure === undefined ) {
      download();
    }
  };

  let status: string | null = null;
  if ( models?.custom.person !== undefined ) {
    status = t( 'hide.person.custom' );
  } else if ( row !== undefined && modelId !== null ) {
    const name = modelName( modelId );
    if ( progress !== undefined ) {
      status = progress === null ? t( 'hide.person.queued', { name } )
        : t( 'hide.person.downloading', { name, done: Math.round( progress.bytes / 1e6 ), total: Math.round( progress.total / 1e6 ) } );
    } else if ( row.state === 'installed' ) {
      status = t( 'hide.person.ready', { name, size: megabytes( row.size ) } );
    } else if ( missing ) {
      status = on ? t( 'hide.person.not_downloaded', { name, size: megabytes( row.size ) } )
        : t( 'hide.person.downloads_on_use', { name, size: megabytes( row.size ) } );
    }
  }

  return (
    <div className="person-windows">
      <div className="person-windows-controls">
        <label className="person-windows-switch">
          <input type="checkbox" checked={on} disabled={disabled} aria-describedby={`${id}-about`}
            onFocus={event => { onFocus?.( event.currentTarget ); }}
            onChange={( event ) => { toggle( event.target.checked ); }} />
          <span>{t( 'hide.person.switch' )}</span>
        </label>
        {on && missing && (
          <button type="button" onClick={download}>{failure === undefined ? t( 'hide.person.download' ) : t( 'hide.person.retry' )}</button>
        )}
      </div>
      <p id={`${id}-about`} className="hide-hint">
        {t( 'hide.person.about', { evidence: evidence === undefined ? t( 'hide.person.unknown' ) : t( 'hide.person.evidence', { evidence } ) } )}
      </p>
      {status !== null && <p className="person-windows-status" role="status">{status}</p>}
      {progress !== undefined && progress !== null && (
        <progress className="model-progress" max={progress.total} value={progress.bytes}
          aria-label={t( 'models.progress_label', { name: modelId === null ? '' : modelName( modelId ) } )} />
      )}
      {( failure !== undefined || problem !== null ) && (
        <p className="hide-notice" role="alert">{problem ?? ( failure === undefined ? '' : errorText( failure ) )}</p>
      )}
    </div>
  );
}
