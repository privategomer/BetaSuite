// The governor, resource samples, Optimize progress, stage speeds and
// waiting settings changes as React state: one store, so the status strip
// and the Performance and Storage pages see the same thing. Samples flow
// only while something watches them (useSamples), so an idle app costs
// nothing.
import { useEffect, useSyncExternalStore } from 'react';
import { onEngineEvent, type EngineError, type EngineStatus } from '../engine/client';
import { followEngineStatus } from '../engine/status';
import { describeError, log } from '../log';
import {
  governorState, pendingChanges, watchResources,
  type GovernorState, type PendingChange, type ProposalRow, type Sample,
} from './api';

const SAMPLES_KEPT = 120;
const EVENTS_KEPT = 100;

export interface OptimizeProgress {
  readonly state: 'running' | 'finished' | 'failed' | 'cancelled';
  readonly stage: string | null;
  readonly done: number;
  readonly total: number;
  readonly proposal: readonly ProposalRow[] | null;
  readonly error: EngineError | null;
}

export interface StageSpeed {
  readonly stage: string;
  readonly rate: number;
  readonly done: number;
  readonly total: number;
}

export interface Resources {
  readonly governor: GovernorState | null;
  // This session's governor changes, newest first.
  readonly changes: readonly GovernorState[];
  readonly samples: readonly Sample[];
  readonly optimize: OptimizeProgress | null;
  readonly stages: ReadonlyMap<string, StageSpeed>;
  readonly pending: readonly PendingChange[];
  // The last settings change made while jobs ran: written, or not (with why).
  readonly lastChange: { readonly applied: boolean; readonly error: EngineError | null } | null;
}

const empty: Resources = {
  governor: null, changes: [], samples: [], optimize: null, stages: new Map(), pending: [], lastChange: null,
};
let current = empty;
const listeners = new Set<() => void>();
let started = false;
let watchers = 0;
let watchDemand = 0;
interface Connection {
  readonly pid: number;
  governorRead: number;
  pendingRead: number;
  watching: boolean | null;
  watchPending: boolean;
}
let connection: Connection | null = null;

function publish( next: Partial<Resources> ): void {
  current = { ...current, ...next };
  listeners.forEach( ( listener ) => { listener(); } );
}

function asGovernor( data: Readonly<Record<string, unknown>> ): GovernorState | null {
  return Array.isArray( data[ 'reasons' ] ) && typeof data[ 'throttled' ] === 'boolean'
    ? data as unknown as GovernorState : null;
}

export function refreshGovernor(): void {
  const active = connection;
  if ( active === null ) { return; }
  const read = ++active.governorRead;
  governorState().then(
    ( state ) => {
      if ( connection !== active || read !== active.governorRead ) { return; }
      const history = [ ...( state.history ?? [] ) ].reverse();
      publish( { governor: state, changes: history.slice( 0, EVENTS_KEPT ) } );
    },
    ( error: unknown ) => { log.warn( `governor.get failed: ${describeError( error )}` ); },
  );
}

export function refreshPending(): void {
  const active = connection;
  if ( active === null ) { return; }
  const read = ++active.pendingRead;
  pendingChanges().then(
    ( answer ) => {
      if ( connection === active && read === active.pendingRead ) { publish( { pending: answer.pending } ); }
    },
    ( error: unknown ) => { log.warn( `config.pending failed: ${describeError( error )}` ); },
  );
}

function onEvent( name: string, data: Readonly<Record<string, unknown>> ): void {
  // Deferred settings outcomes still belong to the page while the engine restarts.
  if ( connection === null && name !== 'config.applied' && name !== 'config.pending_failed' ) { return; }
  switch ( name ) {
    case 'governor.change': {
      const state = asGovernor( data );
      if ( state !== null ) {
        if ( connection !== null ) { connection.governorRead += 1; }
        publish( { governor: state, changes: [ state, ...current.changes ].slice( 0, EVENTS_KEPT ) } );
      }
      return;
    }
    case 'resource.sample':
      if ( watchers > 0 ) {
        publish( { samples: [ ...current.samples, data as unknown as Sample ].slice( -SAMPLES_KEPT ) } );
      }
      return;
    case 'perf.optimize_progress': {
      const state = data[ 'state' ];
      if ( state !== 'running' && state !== 'finished' && state !== 'failed' && state !== 'cancelled' ) {
        return;
      }
      const code = data[ 'code' ];
      publish( { optimize: {
        state,
        stage: typeof data[ 'stage' ] === 'string' ? data[ 'stage' ] : null,
        done: typeof data[ 'done' ] === 'number' ? data[ 'done' ] : 0,
        total: typeof data[ 'total' ] === 'number' ? data[ 'total' ] : 0,
        proposal: Array.isArray( data[ 'proposal' ] ) ? data[ 'proposal' ] as readonly ProposalRow[] : null,
        error: typeof code === 'string' ? { code, params: ( data[ 'params' ] ?? {} ) as Record<string, unknown> } : null,
      } } );
      return;
    }
    case 'job.progress': {
      const stage = data[ 'stage' ];
      const rate = data[ 'rate' ];
      if ( typeof stage === 'string' && typeof rate === 'number' ) {
        const stages = new Map( current.stages );
        stages.set( stage, { stage, rate,
          done: typeof data[ 'done' ] === 'number' ? data[ 'done' ] : 0,
          total: typeof data[ 'total' ] === 'number' ? data[ 'total' ] : 0 } );
        publish( { stages } );
      }
      return;
    }
    case 'config.applied':
      if ( data[ 'id' ] === null ) { return; } // Settings owns restart results.
      publish( { lastChange: { applied: true, error: null } } );
      refreshPending();
      return;
    case 'config.pending_failed': {
      if ( data[ 'id' ] === null ) { return; }
      const error = data[ 'error' ] as EngineError | undefined;
      publish( { lastChange: { applied: false, error: error ?? null } } );
      refreshPending();
      return;
    }
    default:
  }
}

function syncWatch(): void {
  const active = connection;
  const on = watchers > 0;
  if ( active === null || active.watchPending || active.watching === on ) { return; }
  // Finish the earlier command before changing the subscription on this engine.
  active.watchPending = true;
  const demand = watchDemand;
  const samples = current.samples;
  watchResources( on ).then(
    ( answer ) => {
      if ( connection !== active ) { return; }
      active.watching = answer.watching;
      if ( answer.watching && watchers > 0 && samples === current.samples && answer.sample !== null ) {
        publish( { samples: [ answer.sample ] } );
      }
    },
    ( error: unknown ) => {
      active.watching = null;
      if ( connection === active ) { log.warn( `resources.watch failed: ${describeError( error )}` ); }
    },
  ).finally( () => {
    active.watchPending = false;
    // A rejection leaves the subscription unknown. Reconcile changed demand without retrying in a loop.
    if ( connection === active && demand !== watchDemand ) { syncWatch(); }
  } );
}

function onStatus( status: EngineStatus ): void {
  const pid = status.state === 'ready' ? status.pid : null;
  if ( ( connection?.pid ?? null ) === pid ) { return; }
  if ( connection !== null ) {
    connection = null;
    publish( empty );
  }
  if ( pid === null ) { return; }
  connection = { pid, governorRead: 0, pendingRead: 0, watching: false, watchPending: false };
  refreshGovernor();
  refreshPending();
  syncWatch();
}

function start(): void {
  if ( started ) {
    return;
  }
  started = true;
  void onEngineEvent( ( event ) => { onEvent( event.name, event.data ); } ).catch( ( error: unknown ) => {
    log.error( `cannot follow resource events: ${describeError( error )}` );
  } ).then( () => { followEngineStatus( onStatus ); } );
}

function subscribe( listener: () => void ): () => void {
  start();
  listeners.add( listener );
  return () => { listeners.delete( listener ); };
}

export function useResources(): Resources {
  return useSyncExternalStore( subscribe, () => current );
}

// Samples arrive while at least one mounted view uses this.
export function useSamples(): readonly Sample[] {
  const resources = useResources();
  useEffect( () => {
    watchers += 1;
    if ( watchers === 1 ) {
      watchDemand += 1;
      syncWatch();
    }
    return () => {
      watchers -= 1;
      if ( watchers === 0 ) {
        watchDemand += 1;
        syncWatch();
      }
    };
  }, [] );
  return resources.samples;
}
