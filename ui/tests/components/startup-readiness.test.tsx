import { act, useState } from 'react';
import { expect, test, vi } from 'vitest';
import type { EngineStatus } from '../../src/engine/client';
import type { GovernorState, PendingChange, Sample } from '../../src/resources/api';
import { ipc, render, send } from './harness';

const ready = { state: 'ready', version: '2.0.0', protocol: 1, pid: 42 } satisfies EngineStatus;
const starting = { state: 'starting' } satisfies EngineStatus;
const governor: GovernorState = {
  worker_cap: null, priority: 'normal', pace: 0, reasons: [], guard: false, override: null,
  throttled: false, planned: null, running: null, enabled: true, active: false, time: 1,
};
const pending: PendingChange = { id: 'waiting', values: { gpu_enabled: 0 }, resets: [], at: 1 };
const sample: Sample = {
  time: 1, memory_pressure: null, memory_available_mb: null, memory_total_mb: null,
  on_battery: null, battery_percent: null, cpu_percent: null, other_cpu_percent: null, own_cpu_percent: null,
  input_idle_seconds: null, gpu_percent: null, vram_used_mb: null, vram_total_mb: null, own_rss_mb: null,
  cache_free_bytes: null, outputs_free_bytes: null,
};

const status = ( value: EngineStatus ) => send( 'engine-status', value );
const event = ( name: string, data: unknown ) => send( 'engine-event', { name, data } );

function deferred<T>() {
  let resolve!: ( value: T ) => void;
  let reject!: ( reason: Error ) => void;
  const promise = new Promise<T>( ( done, fail ) => { resolve = done; reject = fail; } );
  return { promise, resolve, reject };
}

function setup( readStatus: () => EngineStatus | Promise<EngineStatus> ) {
  const get = vi.fn<() => GovernorState | Promise<GovernorState>>( () => governor );
  const list = vi.fn<() => { pending: PendingChange[] } | Promise<{ pending: PendingChange[] }>>(
    () => ( { pending: [ pending ] } ),
  );
  type WatchAnswer = { watching: boolean; sample: Sample | null };
  const watch = vi.fn<( on: boolean ) => WatchAnswer | Promise<WatchAnswer>>(
    on => ( { watching: on, sample: on ? sample : null } ),
  );
  ipc( {
    engine_status: readStatus,
    'engine_request/governor.get': get,
    'engine_request/config.pending': list,
    'engine_request/resources.watch': ( { data } ) => watch( ( data as { on: boolean } ).on ),
    ui_log: vi.fn(),
  } );
  return { get, list, watch };
}

async function open( initialWatchers = 0 ) {
  const store = await import( '../../src/resources/store' );
  function Samples() {
    const samples = store.useSamples();
    return <div data-samples={samples.map( item => item.time ).join( ',' )} />;
  }
  let setWatchers!: ( count: number ) => void;
  function Probe() {
    const state = store.useResources();
    const [ count, setCount ] = useState( initialWatchers );
    setWatchers = setCount;
    return <>
      <div data-governor={state.governor?.time ?? ''} data-history={state.changes.map( change => change.time ).join( ',' )}
        data-pending={state.pending.map( change => change.id ).join( ',' )}
        data-applied={state.lastChange?.applied ?? ''} />
      {Array.from( { length: count }, ( _, index ) => <Samples key={index} /> )}
    </>;
  }
  const host = await render( <Probe /> );
  return {
    ...store,
    field: ( name: string ) => host.querySelector( `[data-${name}]` )?.getAttribute( `data-${name}` ),
    watchers: async ( count: number ) => { await act( () => { setWatchers( count ); } ); },
  };
}

test( 'an already Ready engine loads resources from its snapshot without a status event', async () => {
  const snapshot = deferred<EngineStatus>();
  const { get, list, watch } = setup( () => snapshot.promise );
  const { field } = await open( 1 );
  expect( get ).not.toHaveBeenCalled();
  expect( list ).not.toHaveBeenCalled();
  expect( watch ).not.toHaveBeenCalled();
  await act( () => { snapshot.resolve( ready ); } );
  expect( get ).toHaveBeenCalledOnce();
  expect( list ).toHaveBeenCalledOnce();
  expect( watch.mock.calls ).toEqual( [ [ true ] ] );
  expect( field( 'governor' ) ).toBe( '1' );
  expect( field( 'pending' ) ).toBe( 'waiting' );
  expect( field( 'samples' ) ).toBe( '1' );
} );

test( 'a subscriber joining after the shared status is Ready immediately loads resources', async () => {
  const { get, list } = setup( () => ready );
  const { followEngineStatus } = await import( '../../src/engine/status' );
  await new Promise<void>( resolve => { followEngineStatus( state => { if ( state.state === 'ready' ) { resolve(); } } ); } );
  const { field } = await open();
  expect( get ).toHaveBeenCalledOnce();
  expect( list ).toHaveBeenCalledOnce();
  expect( field( 'governor' ) ).toBe( '1' );
} );

test( 'a Ready event starts requests before the initial status read resolves and survives its stale reply', async () => {
  const snapshot = deferred<EngineStatus>();
  const { get, list, watch } = setup( () => snapshot.promise );
  const { field, refreshGovernor, refreshPending, watchers } = await open( 1 );
  await act( () => { refreshGovernor(); refreshPending(); } );
  await watchers( 0 );
  await watchers( 2 );
  expect( get ).not.toHaveBeenCalled();
  expect( list ).not.toHaveBeenCalled();
  expect( watch ).not.toHaveBeenCalled();

  await status( ready );
  await act( () => { snapshot.resolve( starting ); } );
  await status( ready );
  expect( get ).toHaveBeenCalledOnce();
  expect( list ).toHaveBeenCalledOnce();
  expect( watch.mock.calls ).toEqual( [ [ true ] ] );
  expect( field( 'governor' ) ).toBe( '1' );
  await act( () => { refreshGovernor(); refreshPending(); } );
  expect( get ).toHaveBeenCalledTimes( 2 );
  expect( list ).toHaveBeenCalledTimes( 2 );
  await watchers( 1 );
  expect( watch.mock.calls ).toEqual( [ [ true ] ] );
  await watchers( 0 );
  expect( watch.mock.calls ).toEqual( [ [ true ], [ false ] ] );
} );

test( 'a stale Ready snapshot cannot open a connection after a newer starting event', async () => {
  const snapshot = deferred<EngineStatus>();
  const { get, list, watch } = setup( () => snapshot.promise );
  await open( 1 );
  await status( starting );
  await act( () => { snapshot.resolve( ready ); } );
  expect( get ).not.toHaveBeenCalled();
  expect( list ).not.toHaveBeenCalled();
  expect( watch ).not.toHaveBeenCalled();
  await status( { ...ready, pid: 43 } );
  expect( get ).toHaveBeenCalledOnce();
  expect( list ).toHaveBeenCalledOnce();
  expect( watch.mock.calls ).toEqual( [ [ true ] ] );
} );

test( 'a governor event and a newer pending refresh win over delayed startup replies', async () => {
  const oldGovernor = deferred<GovernorState>();
  const oldPending = deferred<{ pending: PendingChange[] }>();
  const { get, list } = setup( () => ready );
  get.mockReturnValueOnce( oldGovernor.promise );
  list.mockReturnValueOnce( oldPending.promise ).mockReturnValueOnce( { pending: [] } );
  const { field } = await open();
  await event( 'governor.change', { ...governor, time: 2 } );
  await event( 'config.applied', { id: pending.id } );
  expect( list ).toHaveBeenCalledTimes( 2 );
  await act( () => {
    oldGovernor.resolve( { ...governor, history: [ { ...governor, time: 1 } ] } );
    oldPending.resolve( { pending: [ pending ] } );
  } );
  expect( field( 'governor' ) ).toBe( '2' );
  expect( field( 'history' ) ).toBe( '2' );
  expect( field( 'pending' ) ).toBe( '' );
  expect( field( 'applied' ) ).toBe( 'true' );
} );

test( 'out-of-order explicit governor reads keep the latest snapshot and its history', async () => {
  const slow = deferred<GovernorState>();
  const { get } = setup( () => ready );
  get.mockReturnValueOnce( governor ).mockReturnValueOnce( slow.promise )
    .mockReturnValueOnce( { ...governor, time: 4, history: [ { ...governor, time: 2 }, { ...governor, time: 3 } ] } );
  const { field, refreshGovernor } = await open();
  await act( () => { refreshGovernor(); refreshGovernor(); } );
  expect( get ).toHaveBeenCalledTimes( 3 );
  await act( () => { slow.resolve( { ...governor, time: 2 } ); } );
  expect( field( 'governor' ) ).toBe( '4' );
  expect( field( 'history' ) ).toBe( '3,2' );
} );

test( 'a disconnected engine cannot publish late replies and Ready loads settings changed during restart', async () => {
  const oldGovernor = deferred<GovernorState>();
  const oldPending = deferred<{ pending: PendingChange[] }>();
  const oldWatch = deferred<{ watching: boolean; sample: Sample }>();
  const newWatch = deferred<{ watching: boolean; sample: Sample }>();
  const { get, list, watch } = setup( () => ready );
  get.mockReturnValueOnce( oldGovernor.promise ).mockReturnValueOnce( { ...governor, time: 3 } );
  list.mockReturnValueOnce( oldPending.promise ).mockReturnValueOnce( { pending: [] } );
  watch.mockReturnValueOnce( oldWatch.promise ).mockReturnValueOnce( newWatch.promise );
  const { field } = await open( 1 );
  await status( { state: 'stopping' } );
  await status( starting );
  await event( 'config.applied', { id: pending.id } );
  await act( () => {
    oldGovernor.resolve( governor );
    oldPending.resolve( { pending: [ pending ] } );
  } );
  expect( field( 'governor' ) ).toBe( '' );
  expect( field( 'pending' ) ).toBe( '' );
  expect( get ).toHaveBeenCalledOnce();
  expect( list ).toHaveBeenCalledOnce();
  expect( watch.mock.calls ).toEqual( [ [ true ] ] );

  // Even a reused PID identifies a new session after a disconnect.
  await status( ready );
  await act( () => { oldWatch.resolve( { watching: true, sample } ); } );
  expect( field( 'samples' ) ).toBe( '' );
  await act( () => { newWatch.resolve( { watching: true, sample: { ...sample, time: 3 } } ); } );
  expect( get ).toHaveBeenCalledTimes( 2 );
  expect( list ).toHaveBeenCalledTimes( 2 );
  expect( watch.mock.calls ).toEqual( [ [ true ], [ true ] ] );
  expect( field( 'governor' ) ).toBe( '3' );
  expect( field( 'pending' ) ).toBe( '' );
  expect( field( 'applied' ) ).toBe( 'true' );
  expect( field( 'samples' ) ).toBe( '3' );
} );

test( 'watch replies preserve newer samples and cleanup follows an in-flight watch', async () => {
  const firstWatch = deferred<{ watching: boolean; sample: Sample }>();
  const nextWatch = deferred<{ watching: boolean; sample: Sample }>();
  const { watch } = setup( () => ready );
  watch.mockReturnValueOnce( firstWatch.promise ).mockReturnValueOnce( { watching: false, sample: null } )
    .mockReturnValueOnce( nextWatch.promise );
  const { field, watchers } = await open( 1 );
  await event( 'resource.sample', { ...sample, time: 2 } );
  await act( () => { firstWatch.resolve( { watching: true, sample } ); } );
  expect( field( 'samples' ) ).toBe( '2' );

  await watchers( 0 );
  await watchers( 1 );
  await watchers( 0 );
  expect( watch.mock.calls ).toEqual( [ [ true ], [ false ], [ true ] ] );
  await act( () => { nextWatch.resolve( { watching: true, sample } ); } );
  expect( watch.mock.calls ).toEqual( [ [ true ], [ false ], [ true ], [ false ] ] );
  await status( starting );
  await status( { ...ready, pid: 43 } );
  expect( watch ).toHaveBeenCalledTimes( 4 );
} );

test( 'a rejected watch waits for changed demand, and a rejected cleanup does not block the next watcher', async () => {
  const stop = deferred<{ watching: boolean; sample: null }>();
  const { watch } = setup( () => ready );
  watch.mockRejectedValueOnce( new Error( 'watch unavailable' ) ).mockReturnValueOnce( stop.promise );
  const { field, watchers } = await open( 1 );
  expect( watch.mock.calls ).toEqual( [ [ true ] ] );
  expect( field( 'samples' ) ).toBe( '' );
  await watchers( 2 );
  await watchers( 1 );
  expect( watch.mock.calls ).toEqual( [ [ true ] ] );
  await watchers( 0 );
  await watchers( 1 );
  expect( watch.mock.calls ).toEqual( [ [ true ], [ false ] ] );
  await act( () => { stop.reject( new Error( 'unwatch unavailable' ) ); } );
  expect( watch.mock.calls ).toEqual( [ [ true ], [ false ], [ true ] ] );
  expect( field( 'samples' ) ).toBe( '1' );
  watch.mockRejectedValueOnce( new Error( 'unwatch unavailable again' ) );
  await watchers( 0 );
  expect( watch.mock.calls ).toEqual( [ [ true ], [ false ], [ true ], [ false ] ] );
  await status( starting );
  await status( ready );
  expect( watch ).toHaveBeenCalledTimes( 4 );
} );

test( 'a failed in-flight watch reconciles the removal of its last subscriber', async () => {
  const attempt = deferred<{ watching: boolean; sample: Sample }>();
  const { watch } = setup( () => ready );
  watch.mockReturnValueOnce( attempt.promise );
  const { watchers } = await open( 1 );
  await watchers( 0 );
  expect( watch.mock.calls ).toEqual( [ [ true ] ] );
  await act( () => { attempt.reject( new Error( 'watch unavailable' ) ); } );
  expect( watch.mock.calls ).toEqual( [ [ true ], [ false ] ] );
} );

test( 'a new subscriber can recover when a watch from an earlier subscriber fails', async () => {
  const attempt = deferred<{ watching: boolean; sample: Sample }>();
  const { watch } = setup( () => ready );
  watch.mockReturnValueOnce( attempt.promise );
  const { field, watchers } = await open( 1 );
  await watchers( 0 );
  await watchers( 1 );
  expect( watch.mock.calls ).toEqual( [ [ true ] ] );
  await act( () => { attempt.reject( new Error( 'watch unavailable' ) ); } );
  expect( watch.mock.calls ).toEqual( [ [ true ], [ true ] ] );
  expect( field( 'samples' ) ).toBe( '1' );
} );

test( 'disconnect clears displayed engine state before a replacement has replied', async () => {
  const nextGovernor = deferred<GovernorState>();
  const nextPending = deferred<{ pending: PendingChange[] }>();
  const { get, list, watch } = setup( () => ready );
  get.mockReturnValueOnce( { ...governor, history: [ { ...governor, time: 1 } ] } )
    .mockReturnValueOnce( nextGovernor.promise );
  list.mockReturnValueOnce( { pending: [ pending ] } ).mockReturnValueOnce( nextPending.promise );
  watch.mockImplementationOnce( () => ( { watching: true, sample } ) )
    .mockImplementationOnce( () => ( { watching: true, sample: null } ) );
  const { field } = await open( 1 );
  expect( field( 'governor' ) ).toBe( '1' );
  expect( field( 'history' ) ).toBe( '1' );
  expect( field( 'pending' ) ).toBe( 'waiting' );
  expect( field( 'samples' ) ).toBe( '1' );
  await status( starting );
  await event( 'governor.change', { ...governor, time: 2 } );
  await event( 'resource.sample', { ...sample, time: 2 } );
  for ( const name of [ 'governor', 'history', 'pending', 'samples' ] ) { expect( field( name ) ).toBe( '' ); }
  await status( { ...ready, pid: 43 } );
  for ( const name of [ 'governor', 'history', 'pending', 'samples' ] ) { expect( field( name ) ).toBe( '' ); }
  await act( () => {
    nextGovernor.resolve( { ...governor, time: 3 } );
    nextPending.resolve( { pending: [ { ...pending, id: 'replacement' } ] } );
  } );
  expect( field( 'governor' ) ).toBe( '3' );
  expect( field( 'pending' ) ).toBe( 'replacement' );
} );
