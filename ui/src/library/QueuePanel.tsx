// The queue (spec section 4): one job at a time, reorder, pause, resume and
// cancel. A running job shows its stage's progress and the time left at its
// current rate, the way the command line's progress line does. Jobs kept
// from the last session come back paused, marked as such.
import { useEffect, useId, useRef, useState } from 'react';
import { isEngineError, type EngineError } from '../engine/client';
import { errorText } from '../i18n/errors';
import { msgKey, t } from '../i18n/format';
import { describeError, log } from '../log';
import { protect } from '../unsaved';
import { jobCommand, moveJob, type JobRow, type QueueCommand } from './api';
import { controlQueue, queueNow, refreshJobs, stageSecondsLeft, useQueue, type Progress, type Queue } from './jobs';
import { formatSeconds, isPhotoPath } from './names';

const REQUEST_TEXT = {
  'job.pause_all': () => t( 'queue.request.pause' ),
  'job.resume_all': () => t( 'queue.request.resume' ),
  'job.cancel_all': () => t( 'queue.request.cancel' ),
} as const;

function baseName( path: string ): string {
  const parts = path.split( /[\\/]/ );
  return parts[ parts.length - 1 ] ?? path;
}

function jobName( row: JobRow ): string {
  const first = baseName( row.files[ 0 ] ?? '' );
  return row.files.length > 1 ? t( 'queue.many_files', { name: first, more: row.files.length - 1 } ) : first;
}

function isPreview( row: JobRow ): boolean {
  return row.overrides[ 'preview_mode_enabled' ] === true && row.files.length > 0
    && row.files.every( path => !isPhotoPath( path ) );
}

function jobStatus( row: JobRow ): string {
  const { failed, processed, skipped } = row.counts;
  if ( row.state === 'completed' ) {
    if ( failed > 0 ) { return processed + skipped > 0 ? t( 'queue.partial_failure' ) : t( 'queue.failed' ); }
    if ( processed === 0 && skipped > 0 ) { return t( 'queue.file.skipped' ); }
  }
  return t( msgKey( 'queue.state.', row.state ) );
}

type Results = Queue['details'][string] | undefined;

function zeroIntervals( details: Results ) {
  return Object.entries( details?.files ?? {} ).filter( ( [ , file ] ) => file.reverse?.intervals === 0 );
}

function JobResults( { row, details }: { row: JobRow; details: Results } ) {
  const { failed, processed, skipped } = row.counts;
  const files = Object.entries( details?.files ?? {} );
  const error = details?.error ?? ( row.code === undefined ? undefined : { code: row.code, params: row.params ?? {} } );
  const hasFileError = files.some( ( [ , file ] ) => file.error?.code === error?.code && file.error !== undefined );
  const notice = failed > 0 || error !== undefined;
  return (
    <>
      {notice && <p role="alert">
        {failed > 0 && t( 'queue.file_failures', { failed, processed, skipped } )}
        {error !== undefined && !hasFileError && <> {errorText( error )}</>}
      </p>}
      {zeroIntervals( details ).map( ( [ index, file ] ) => (
        <p key={index} role="status" className="queue-name">
          {t( 'queue.file_name', { number: Number( index ) + 1, name: baseName( row.files[ Number( index ) ] ?? '' ) } )}{' '}
          {file.reverse?.emptyFrame === 'obscure' ? t( 'queue.reverse.obscured' ) : t( 'queue.reverse.clear' )}
        </p>
      ) )}
      {files.length > 0 && <details>
        <summary>{t( 'queue.file_results' )}</summary>
        <ul>
          {files.map( ( [ index, file ] ) => (
            <li key={index} className="queue-name">
              {t( 'queue.file_name', { number: Number( index ) + 1, name: baseName( row.files[ Number( index ) ] ?? '' ) } )}
              {file.outcome !== undefined && <> {t( msgKey( 'queue.file.', file.outcome ) )}</>}
              {file.reverse && <> {t( 'queue.reverse.intervals', { count: file.reverse.intervals } )}</>}
              {file.error !== undefined && <> {errorText( file.error )}</>}
            </li>
          ))}
        </ul>
      </details>}
    </>
  );
}

function ProgressLine( { row, progress }: { row: JobRow; progress: Progress | undefined } ) {
  const done = row.counts.processed + row.counts.skipped + row.counts.failed;
  const left = stageSecondsLeft( progress );
  const fraction = progress?.total ? Math.min( 1, progress.done / progress.total ) : null;
  return (
    <div className="queue-progress">
      {fraction !== null && <progress max={1} value={fraction} aria-label={t( 'queue.progress_label' )} />}
      <span>
        {progress === undefined
          ? t( 'queue.files_done', { done, total: row.counts.total } )
          : t( 'queue.stage', {
            stage: t( msgKey( 'queue.stage.', progress.stage === '' ? 'other' : progress.stage ) ),
            file: progress.file + 1, total: row.counts.total,
          } )}
      </span>
      {left !== null && <span>{t( 'queue.left', { time: formatSeconds( left ) } )}</span>}
    </div>
  );
}

function CancelAllDialog( { onKeep, onCancelAll }: { onKeep: () => void; onCancelAll: () => void } ) {
  const dialog = useRef<HTMLDialogElement>( null );
  const keep = useRef<HTMLButtonElement>( null );
  useEffect( () => {
    const element = dialog.current;
    element?.showModal();
    keep.current?.focus();
    return () => { element?.close(); };
  }, [] );
  return (
    <dialog ref={dialog} className="queue-confirm" aria-labelledby="queue-confirm-title"
      aria-describedby="queue-confirm-body" onCancel={( event ) => { event.preventDefault(); onKeep(); }}>
      <h2 id="queue-confirm-title">{t( 'queue.confirm_title' )}</h2>
      <p id="queue-confirm-body">{t( 'queue.confirm_body' )}</p>
      <div className="queue-actions">
        <button ref={keep} type="button" className="primary" onClick={onKeep}>{t( 'queue.keep_jobs' )}</button>
        <button type="button" onClick={onCancelAll}>{t( 'queue.confirm_cancel' )}</button>
      </div>
    </dialog>
  );
}

export function QueuePanel( { active = true, onPlay }: { active?: boolean; onPlay: ( path: string, control: HTMLButtonElement ) => void } ) {
  const queue = useQueue();
  const [ problem, setProblem ] = useState<{ error: EngineError; connection: number } | null>( null );
  const [ confirming, setConfirming ] = useState<number | null>( null );
  const previewDescription = useId();
  const live = queue.rows.filter( ( row ) => row.position !== null );
  const ended = queue.rows.filter( ( row ) => row.position === null );
  const endedWithProblems = ended.filter( row => row.counts.failed > 0 || row.code !== undefined || queue.details[ row.job ]?.error !== undefined ).length;
  const untriggered = ended.reduce( ( count, row ) => count + zeroIntervals( queue.details[ row.job ] ).length, 0 );
  const waiting = live.filter( ( row ) => row.state === 'queued' );
  const rowActionsDisabled = !queue.loaded || queue.pending !== null || queue.state?.cancelling === true;
  const unavailable = rowActionsDisabled || queue.state === null;
  const pauseDisabled = unavailable || queue.state.paused;
  const resumeDisabled = unavailable || ( !queue.state.paused && !live.some( ( row ) => row.state === 'paused' ) );
  const cancelDisabled = unavailable || ( live.length === 0 && !queue.submitting );

  const act = ( promise: Promise<void>, what: string ) => {
    setProblem( null );
    promise.catch( ( error: unknown ) => {
      log.warn( `${what} failed: ${describeError( error )}` );
      if ( queueNow().connection === queue.connection ) {
        setProblem( { error: isEngineError( error ) ? error : { code: 'unknown', params: {} }, connection: queue.connection } );
      }
    } );
  };

  const wideAction = ( command: QueueCommand ) => {
    act( controlQueue( command ), command );
  };

  const rowAction = ( promise: Promise<void>, what: string ) => {
    act( promise.finally( () => {
      if ( queueNow().connection === queue.connection ) {
        void refreshJobs();
      }
    } ), what );
  };

  const move = ( row: JobRow, by: number ) => {
    if ( row.position !== null ) {
      rowAction( moveJob( row.job, Math.max( 0, row.position + by ) ), 'job.move' );
    }
  };

  return (
    <section className="queue" aria-labelledby="queue-title">
      <h3 id="queue-title" tabIndex={-1}>{t( 'queue.title' )}</h3>
      <span id={previewDescription} hidden>{t( 'queue.play_preview' )}</span>
      {queue.controls && (
        <div className="queue-actions">
          <button type="button" aria-disabled={pauseDisabled} onClick={() => {
            if ( !pauseDisabled ) { wideAction( 'job.pause_all' ); }
          }}>{t( 'queue.pause_all' )}</button>
          <button type="button" aria-disabled={resumeDisabled} onClick={() => {
            if ( !resumeDisabled ) {
              protect( 'work', () => {
                if ( queueNow().connection === queue.connection ) { wideAction( 'job.resume_all' ); }
              } );
            }
          }}>{t( 'queue.resume_all' )}</button>
          <button type="button" aria-disabled={cancelDisabled} onClick={() => {
            if ( !cancelDisabled ) { setConfirming( queue.connection ); }
          }}>{t( 'queue.cancel_all' )}</button>
        </div>
      )}
      <div role="status" className="queue-status">
        {queue.state?.paused === true && <p>{t( 'queue.dispatch_paused' )}</p>}
        {queue.state?.cancelling === true
          ? <p>{t( 'queue.cancelling' )}</p>
          : queue.pending !== null && <p>{REQUEST_TEXT[ queue.pending ]()}</p>}
        {queue.loadFailed && (
          <p>{t( 'queue.refresh_needed' )} <button type="button" onClick={() => { void refreshJobs(); }}>{t( 'queue.retry' )}</button></p>
        )}
      </div>
      {queue.loaded && live.length === 0 && <p className="queue-empty">{t( 'queue.empty' )}</p>}
      <ol className="queue-list">
        {live.map( ( row ) => (
          <li key={row.job} className={`queue-row queue-${row.state}`}>
            <div className="queue-head">
              <span className="queue-name">{jobName( row )}</span>
              <span className="queue-tags">
                <span>{jobStatus( row )}</span>
                {isPreview( row ) && <span>{t( 'queue.preview' )}</span>}
                {row.restored === true && <span>{t( 'queue.restored' )}</span>}
              </span>
            </div>
            {( row.state === 'running' || row.state === 'paused' ) && (
              <ProgressLine row={row} progress={queue.progress[ row.job ]} />
            )}
            <div className="queue-actions">
              {row.state === 'running' && (
                <button type="button" disabled={rowActionsDisabled} onClick={() => { rowAction( jobCommand( 'job.pause', row.job ), 'job.pause' ); }}>{t( 'queue.pause' )}</button>
              )}
              {row.state === 'paused' && (
                <button type="button" className="primary" disabled={rowActionsDisabled} onClick={() => {
                  protect( 'work', () => {
                    const now = queueNow();
                    if ( now.connection === queue.connection && now.loaded && now.pending === null && !now.state?.cancelling
                      && now.rows.some( item => item.job === row.job && item.state === 'paused' ) ) {
                      rowAction( jobCommand( 'job.resume', row.job ), 'job.resume' );
                    }
                  } );
                }}>{t( 'queue.resume' )}</button>
              )}
              {row.state === 'queued' && row !== waiting[ 0 ] && (
                <button type="button" disabled={rowActionsDisabled} aria-label={t( 'queue.up_label', { name: jobName( row ) } )} onClick={() => { move( row, -1 ); }}>{t( 'queue.up' )}</button>
              )}
              {row.state === 'queued' && row !== waiting.at( -1 ) && (
                <button type="button" disabled={rowActionsDisabled} aria-label={t( 'queue.down_label', { name: jobName( row ) } )} onClick={() => { move( row, 1 ); }}>{t( 'queue.down' )}</button>
              )}
              <button type="button" disabled={rowActionsDisabled} onClick={() => { rowAction( jobCommand( 'job.cancel', row.job ), 'job.cancel' ); }}>{t( 'queue.cancel' )}</button>
            </div>
            <JobResults row={row} details={queue.details[ row.job ]} />
          </li>
        ) )}
      </ol>
      {problem?.connection === queue.connection && <p className="run-problem" role="alert">{errorText( problem.error )}</p>}
      {ended.length > 0 && (
        <details className="queue-ended">
          <summary>
            {t( 'queue.ended', { count: ended.length } )}
            {endedWithProblems > 0 && <> {t( 'queue.ended_problems', { count: endedWithProblems } )}</>}
            {untriggered > 0 && <> {t( 'queue.reverse.summary', { count: untriggered } )}</>}
          </summary>
          <ul>
            {ended.map( ( row ) => (
              <li key={row.job}>
                <div className="queue-tags">
                  <span>{jobName( row )}</span>
                  <span>{jobStatus( row )}</span>
                  {( queue.outputs[ row.job ] ?? [] ).map( ( output ) => {
                    const photo = isPhotoPath( output );
                    const preview = !photo && row.overrides[ 'preview_mode_enabled' ] === true;
                    const name = baseName( output );
                    const label = photo ? t( 'queue.view_label', { name } ) : t( 'queue.play_label', { name } );
                    return (
                      <button key={output} type="button" aria-label={label} aria-describedby={preview ? previewDescription : undefined}
                        onClick={event => { onPlay( output, event.currentTarget ); }}>{photo ? t( 'queue.view' ) : preview ? t( 'queue.play_preview' ) : t( 'queue.play' )}</button>
                    );
                  } )}
                </div>
                <JobResults row={row} details={queue.details[ row.job ]} />
              </li>
            ) )}
          </ul>
        </details>
      )}
      {active && confirming === queue.connection && (
        <CancelAllDialog onKeep={() => { setConfirming( null ); }} onCancelAll={() => {
          setConfirming( null );
          if ( !unavailable ) {
            wideAction( 'job.cancel_all' );
          }
        }} />
      )}
    </section>
  );
}
