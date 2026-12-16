// The engine's job queue as the page sees it: rebuilt from job.list when an
// engine is ready (after a restart too, when the queue it kept comes back),
// and kept current by job events. Progress per job comes from job.progress,
// the only event that may be dropped, so it is a picture, never a count.
import { useSyncExternalStore } from 'react';
import type { EngineError } from '../engine/client';
import { getGuard } from '../unsaved';
import { onEvent } from '../engine/events';
import { followEngineStatus } from '../engine/status';
import { describeError, log } from '../log';
import {
  listJobs, QUEUE_COMMANDS, queueCommand, submitJob,
  type JobRow, type JobState, type QueueCommand, type QueueState,
} from './api';

export interface Progress {
  readonly file: number;
  readonly stage: string;
  readonly done: number;
  readonly total: number | null;
  readonly rate: number;
}

export type FileOutcome = 'processed' | 'skipped' | 'failed';

interface ReverseResult {
  readonly intervals: number;
  readonly emptyFrame: 'passthrough' | 'obscure';
}

function reverseResult( measurement: unknown ): ReverseResult | undefined {
  if ( typeof measurement !== 'object' || measurement === null
    || !( 'trigger_intervals' in measurement ) || !( 'empty_frame' in measurement ) ) { return undefined; }
  const { trigger_intervals: intervals, empty_frame: emptyFrame } = measurement;
  if ( typeof intervals !== 'number' || !Number.isSafeInteger( intervals ) || intervals < 0
    || ( emptyFrame !== 'passthrough' && emptyFrame !== 'obscure' ) ) { return undefined; }
  return { intervals, emptyFrame };
}

interface JobDetails {
  readonly files: Readonly<Record<number, { outcome?: FileOutcome; error?: EngineError; reverse?: ReverseResult }>>;
  readonly error?: EngineError;
}

// Restored jobs can retain earlier outcomes, but job.list cannot confirm
// a measurement after the engine that reported it has disconnected.
function withoutMeasurements( details: Queue['details'] ): Queue['details'] {
  return Object.fromEntries( Object.entries( details ).map( ( [ job, detail ] ) => {
    const files = Object.entries( detail.files ).map( ( [ index, file ] ) => [ index, { ...file, reverse: undefined } ] as const );
    return [ job, { ...detail, files: Object.fromEntries( files ) } ];
  } ) );
}

export interface Queue {
  readonly rows: readonly JobRow[];
  readonly progress: Readonly<Record<string, Progress>>;
  readonly details: Readonly<Record<string, JobDetails>>;
  // Videos each job wrote or found already there, from its job.file events.
  // A preview's output is not an item's result in the catalog, so this is
  // where it can be played.
  readonly outputs: Readonly<Record<string, readonly string[]>>;
  // A job is queued, running or paused and holding the queue.
  readonly busy: boolean;
  readonly loaded: boolean;
  readonly loadFailed: boolean;
  readonly online: boolean;
  readonly connection: number;
  readonly controls: boolean;
  readonly state: QueueState | null;
  readonly pending: QueueCommand | null;
  readonly submitting: boolean;
}

const ACTIVE: readonly JobState[] = [ 'queued', 'running', 'paused' ];

let current: Queue = {
  rows: [], progress: {}, details: {}, outputs: {}, busy: false, loaded: false, loadFailed: false, online: false,
  connection: 0, controls: false, state: null, pending: null, submitting: false,
};
const listeners = new Set<() => void>();
const drainedHandlers = new Set<( rows: readonly JobRow[] ) => void>();
let started = false;
interface Connection {
  pid: number;
  refresh: Promise<void> | null;
  again: boolean;
  rowsRevision: number;
  stateRevision: number;
}
let session: Connection | null = null;
let batch: { stopped: boolean; inFlight: Promise<unknown> | null } | null = null;

function publish( next: Queue, notifyDrained = true ): void {
  const wasBusy = current.busy;
  current = next;
  listeners.forEach( ( listener ) => { listener(); } );
  if ( notifyDrained && wasBusy && !next.busy ) {
    drainedHandlers.forEach( ( handler ) => { handler( next.rows ); } );
  }
}

// Whether a row still holds the queue: restored jobs are held, not busy.
export function holdsQueue( row: JobRow ): boolean {
  return ACTIVE.includes( row.state ) && row.restored !== true;
}

async function readSnapshot( connection: Connection ): Promise<void> {
  connection.again = false;
  const { rowsRevision, stateRevision } = connection;
  try {
    const { jobs: rows, queue = null } = await listJobs();
    if ( session !== connection ) {
      return;
    }
    // A list read that crossed a change event may be older than the event
    // even when the reply arrives last. Progress events need no list read.
    const state = stateRevision === connection.stateRevision ? queue : current.state;
    if ( rowsRevision !== connection.rowsRevision ) {
      publish( { ...current, state } );
      return;
    }
    const live = new Set( rows.filter( ( row ) => row.position !== null ).map( ( row ) => row.job ) );
    const progress = Object.fromEntries( Object.entries( current.progress ).filter( ( [ job ] ) => live.has( job ) ) );
    const known = new Set( rows.map( ( row ) => row.job ) );
    const outputs = Object.fromEntries( Object.entries( current.outputs ).filter( ( [ job ] ) => known.has( job ) ) );
    const details = Object.fromEntries( Object.entries( current.details ).filter( ( [ job ] ) => known.has( job ) ) );
    publish( { ...current, rows, state, progress, outputs, details, busy: rows.some( holdsQueue ), loaded: true, loadFailed: false } );
  } catch ( error: unknown ) {
    if ( session === connection ) {
      log.warn( `job.list failed: ${describeError( error )}` );
      publish( { ...current, loaded: false, loadFailed: true } );
    }
  }
}

// Wait for the trailing refresh too when callers request one during a read.
export function refreshJobs(): Promise<void> {
  const connection = session;
  if ( connection === null ) {
    return Promise.resolve();
  }
  if ( connection.refresh !== null ) {
    connection.again = true;
    return connection.refresh;
  }
  const read = async () => {
    try {
      do {
        await readSnapshot( connection );
      } while ( session === connection && connection.again );
    } finally {
      connection.refresh = null;
    }
  };
  connection.refresh = read();
  return connection.refresh;
}

export function canSubmit( queue: Queue ): boolean {
  return queue.online && queue.loaded && !queue.submitting
    && queue.pending !== 'job.cancel_all' && queue.state?.cancelling !== true;
}

export async function submitBatch( paths: readonly string[], preview: boolean ): Promise<{ submitted: number; error?: unknown }> {
  if ( getGuard() !== null || !canSubmit( current ) ) {
    return { submitted: 0 };
  }
  const submission = { stopped: false, inFlight: null as Promise<unknown> | null };
  batch = submission;
  publish( { ...current, submitting: true } );
  let submitted = 0;
  try {
    for ( const path of paths ) {
      if ( submission.stopped ) {
        break;
      }
      submission.inFlight = submitJob( [ path ], preview );
      await submission.inFlight;
      submitted++;
    }
    // Cancel all includes the send already in flight. Keep those inputs selected.
    return { submitted: submission.stopped ? 0 : submitted };
  } catch ( error: unknown ) {
    return submission.stopped ? { submitted: 0 } : { submitted, error };
  } finally {
    if ( batch === submission ) {
      batch = null;
      publish( { ...current, submitting: false } );
      void refreshJobs();
    }
  }
}

export async function controlQueue( command: QueueCommand ): Promise<void> {
  const connection = session;
  if ( connection === null || !current.controls || !current.loaded || current.state === null
    || current.state.cancelling || current.pending !== null ) {
    return;
  }
  publish( { ...current, pending: command } );
  try {
    if ( command === 'job.cancel_all' && batch !== null ) {
      // Finish the send already in flight before cancelling its job. The
      // rest of this batch must stay stopped even if cancellation fails.
      batch.stopped = true;
      await batch.inFlight?.catch( () => undefined );
    }
    if ( session === connection ) {
      await queueCommand( command );
    }
  } finally {
    if ( session === connection ) {
      await refreshJobs();
      if ( session === connection ) {
        publish( { ...current, pending: null } );
      }
    }
  }
}

function start(): void {
  if ( started ) {
    return;
  }
  started = true;
  const refreshRows = () => {
    if ( session !== null ) {
      session.rowsRevision++;
      void refreshJobs();
    }
  };
  onEvent( 'job.state', refreshRows );
  onEvent( 'job.queue_state', ( data ) => {
    const { paused, cancelling } = data;
    if ( session !== null && typeof paused === 'boolean' && typeof cancelling === 'boolean' ) {
      session.stateRevision++;
      if ( cancelling && batch !== null ) {
        batch.stopped = true;
      }
      publish( { ...current, state: { paused, cancelling } } );
      void refreshJobs();
    }
  } );
  onEvent( 'job.file', ( data ) => {
    const { job, file, state, output } = data;
    if ( session === null || typeof job !== 'string' ) { return; }
    if ( typeof file === 'number' && Number.isSafeInteger( file ) && file >= 0 ) {
      const details = current.details[ job ] ?? { files: {} };
      if ( state === 'processed' || state === 'skipped' || state === 'failed' || ( state === 'started' && details.files[ file ] ) ) {
        const { [ file ]: previous, ...others } = details.files;
        const reverse = state === 'processed' ? reverseResult( data[ 'reverse' ] ) : undefined;
        const files: JobDetails['files'] = state === 'started' ? others : { ...others, [ file ]: { ...previous, outcome: state, reverse } };
        publish( { ...current, details: { ...current.details, [ job ]: { ...details, files } } } );
      }
    }
    if ( typeof output === 'string' ) {
      const paths = current.outputs[ job ] ?? [];
      if ( !paths.includes( output ) ) {
        publish( { ...current, outputs: { ...current.outputs, [ job ]: [ ...paths, output ] } } );
      }
    }
    refreshRows();
  } );
  onEvent( 'job.error', ( { job, file, code, params } ) => {
    if ( session === null || typeof job !== 'string' || typeof code !== 'string' ) { return; }
    const error = { code, params: ( params ?? {} ) as EngineError['params'] };
    const details = current.details[ job ] ?? { files: {} };
    const next = typeof file === 'number'
      ? { ...details, files: { ...details.files, [ file ]: { ...details.files[ file ], error } } }
      : { ...details, error };
    publish( { ...current, details: { ...current.details, [ job ]: next } } );
    refreshRows();
  } );
  onEvent( 'job.progress', ( data ) => {
    const job = data[ 'job' ];
    if ( session === null || typeof job !== 'string' ) {
      return;
    }
    const progress: Progress = {
      file: Number( data[ 'file' ] ?? 0 ),
      stage: typeof data[ 'stage' ] === 'string' ? data[ 'stage' ] : '',
      done: Number( data[ 'done' ] ?? 0 ),
      total: typeof data[ 'total' ] === 'number' ? data[ 'total' ] : null,
      rate: Number( data[ 'rate' ] ?? 0 ),
    };
    publish( { ...current, progress: { ...current.progress, [ job ]: progress } } );
  } );
  followEngineStatus( ( status ) => {
    if ( status.state === 'ready' ? session?.pid === status.pid : session === null ) {
      return;
    }
    if ( batch !== null ) {
      batch.stopped = true;
      batch = null;
    }
    session = status.state === 'ready'
      ? { pid: status.pid, refresh: null, again: false, rowsRevision: 0, stateRevision: 0 }
      : null;
    publish( {
      ...current, details: withoutMeasurements( current.details ),
      ...( session !== null ? { rows: [], progress: {}, busy: false } : {} ),
      connection: current.connection + 1, online: session !== null, state: null,
      controls: status.state === 'ready' && QUEUE_COMMANDS.every( ( name ) => status.commands?.includes( name ) ),
      loaded: false, loadFailed: false, pending: null, submitting: false,
    }, false );
    void refreshJobs();
  } );
}

function subscribe( listener: () => void ): () => void {
  start();
  listeners.add( listener );
  return () => { listeners.delete( listener ); };
}

export function useQueue(): Queue {
  return useSyncExternalStore( subscribe, () => current );
}

export function queueNow(): Queue {
  start();
  return current;
}

// Called when the queue goes from busy to idle (the last job ended).
export function onQueueDrained( handler: ( rows: readonly JobRow[] ) => void ): () => void {
  start();
  drainedHandlers.add( handler );
  return () => { drainedHandlers.delete( handler ); };
}

// Seconds left for a job's current stage, at its last reported rate, as the
// command line's progress line works it out; null when it cannot be said.
export function stageSecondsLeft( progress: Progress | undefined ): number | null {
  if ( progress?.total === undefined || progress.total === null || progress.rate <= 0 ) {
    return null;
  }
  return Math.max( 0, ( progress.total - progress.done ) / progress.rate );
}
