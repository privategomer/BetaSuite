import { act } from 'react';
import { expect, test, vi } from 'vitest';
import { button, change, checkEdits, click } from './editing-controls';
import { ipc, render, send } from './harness';
import { settingsFixture } from './settings-fixture';

const ready = { state: 'ready', version: '2.0.0', pid: 42, protocol: 1, commands: [ 'job.restart_with_changes' ] };
const jobs = [ 'running', 'queued' ];
const path = 'encode_crf';
type WireData = Record<string, unknown>;

async function open( options: { legacy?: boolean; automatic?: boolean; ack?: ( reply: WireData ) => unknown } = {} ) {
  vi.useFakeTimers();
  const fixture = settingsFixture( { [ path ]: 17 } );
  const schema = fixture.handlers[ 'engine_request/config.schema' ]();
  const busyError = { code: 'config.busy', params: { job: jobs[ 0 ] } };
  const set = vi.fn( ( args: WireData ) => {
    if ( !options.automatic || ( args.data as WireData )[ 'dry_run' ] === true ) { throw busyError; }
    return fixture.set( args );
  } );
  const restart = vi.fn( ( { data }: WireData ) => {
    const { restart_id, mode } = data as WireData;
    const reply = { mode, jobs, ...( restart_id === undefined ? {} : { restart_id } ) };
    return options.ack === undefined ? reply : options.ack( reply );
  } );
  const get = vi.fn( (): unknown => fixture.handlers[ 'engine_request/config.get' ]() );
  ipc( {
    ...fixture.handlers,
    engine_status: options.legacy ? fixture.handlers.engine_status : () => ready,
    'engine_request/config.schema': () => options.automatic
      ? { ...schema, settings: schema.settings.map( row => row.path === path ? { ...row, saving: 'automatic' } : row ) } : schema,
    'engine_request/config.get': get,
    'engine_request/config.set': set,
    'engine_request/config.pending': () => ( { pending: [] } ),
    'engine_request/governor.get': () => ( { active: false, history: [] } ),
    'engine_request/job.restart_with_changes': restart,
  } );
  const { AllSettings } = await import( '../../src/settings/AllSettings' );
  const { StatusStrip } = await import( '../../src/components/StatusStrip' );
  const { getGuard } = await import( '../../src/unsaved' );
  const host = await render( <><AllSettings initialQuery={path} onHelp={vi.fn()} /><StatusStrip /></> );
  const input = () => host.querySelector<HTMLInputElement>( `[data-path="${path}"] input` )!;
  const bar = () => host.querySelector( '.draft-bar' )!;
  await change( input(), '20' );
  await checkEdits();
  const resume = () => click( button( bar(), 'Pause, apply and carry on' ) );
  const requeue = async () => {
    await click( button( bar(), 'Cancel the jobs and start again with it' ) );
    expect( bar().textContent ).toContain( 'checks the new settings and the remaining files before replacing' );
    expect( bar().textContent ).toContain( 'Jobs held from a previous session stay paused' );
    await click( button( bar(), 'Cancel and start again' ) );
  };
  const retry = async () => {
    await click( button( bar(), 'Retry' ) );
    await checkEdits();
  };
  const tag = ( i = 0 ) => ( restart.mock.calls[ i ]?.[ 0 ].data as WireData | undefined )?.[ 'restart_id' ];
  return { ...fixture, host, input, bar, resume, requeue, retry, tag, restart, get, set, getGuard };
}

const advance = ( ms: number ) => act( () => vi.advanceTimersByTimeAsync( ms ) );
const applied = ( restart_id: unknown ) => send( 'engine-event', { name: 'config.applied',
  data: { id: null, restart_id, moves: [ 'encode' ], may_move: [] } } );
const refused = ( restart_id: unknown, code: string, params: WireData = {} ) => send( 'engine-event', {
  name: 'config.pending_failed', data: { id: null, restart_id, error: { code, params } },
} );

test( 'missing terminal event unlocks an untagged restart and requires a correlated retry', async () => {
  const ui = await open( { legacy: true } );
  await ui.resume();
  expect( ui.tag() ).toBeUndefined();
  await advance( 600_000 );
  expect( ui.getGuard()?.writing ).toBe( true );
  await advance( 60_000 );
  expect( ui.getGuard()?.writing ).toBe( false );
  expect( ui.input().disabled ).toBe( false );
  expect( ui.input().value ).toBe( '20' );
  expect( ui.bar().textContent ).toContain( 'could not confirm that the settings restart finished' );
  await ui.retry();
  await ui.resume();
  expect( ui.tag( 1 ) ).toMatch( /^[a-f0-9]{32}$/ );
  await refused( undefined, 'job.restart_timeout' );
  expect( ui.input().disabled ).toBe( true );
  expect( ui.host.querySelector( 'footer' )?.querySelector( '[role="alert"]' ) ).toBeNull();
  ui.local.set( path, 20 );
  await applied( ui.tag( 1 ) );
  expect( ui.bar() ).toBeNull();
  expect( ui.restart ).toHaveBeenCalledTimes( 2 );
} );

test( 'an early matching engine timeout wins even when the acknowledgement arrives later', async () => {
  let ack!: () => void;
  const ui = await open( { ack: reply => new Promise( resolve => { ack = () => { resolve( reply ); }; } ) } );
  await ui.requeue();
  expect( ui.tag() ).toMatch( /^[a-f0-9]{32}$/ );
  await refused( ui.tag(), 'job.restart_timeout' );
  expect( ui.getGuard()?.writing ).toBe( true );
  await act( async () => { ack(); } );
  expect( ui.bar().querySelector( '[role="alert"]' )?.textContent ).toContain( 'did not reach a safe point in time' );
  expect( ui.input().value ).toBe( '20' );
  expect( ui.input().disabled ).toBe( false );
} );

test( 'missing source in one of several requeued jobs is one-based and preserves the draft', async () => {
  const ui = await open();
  await ui.requeue();
  await refused( ui.tag(), 'job.no_such_file', { index: 0 } );
  expect( ui.bar().textContent ).toContain( 'remaining file 1 in one of the jobs' );
  expect( ui.bar().textContent ).toContain( 'restore the missing source, then retry' );
  expect( ui.local.size ).toBe( 0 );
  await ui.retry();
  await ui.requeue();
  expect( ui.tag( 1 ) ).not.toBe( ui.tag() );
  await refused( ui.tag(), 'job.no_such_file', { index: 0 } );
  expect( ui.input().disabled ).toBe( true );
  ui.local.set( path, 20 );
  await applied( ui.tag( 1 ) );
  expect( ui.bar() ).toBeNull();
} );

test( 'a tagged restart needs both a terminal event and a verifying readback', async () => {
  let ack!: () => void;
  const ui = await open( { ack: reply => new Promise( resolve => { ack = () => { resolve( reply ); }; } ) } );
  await ui.resume();
  await applied( 'earlier-restart' );
  await act( async () => { ack(); } );
  expect( ui.input().disabled ).toBe( true );
  await applied( ui.tag() );
  expect( ui.bar().textContent ).toContain( 'could not confirm' );
  expect( ui.input().value ).toBe( '20' );
  expect( ui.local.size ).toBe( 0 );
} );

test( 'matching saved values alone do not confirm a tagged restart', async () => {
  let ack!: () => void;
  const ui = await open( { ack: reply => new Promise( resolve => { ack = () => { resolve( reply ); }; } ) } );
  await ui.resume();
  ui.local.set( path, 20 );
  await act( async () => { ack(); } );
  expect( ui.getGuard()?.writing ).toBe( true );
  await applied( ui.tag() );
  expect( ui.bar() ).toBeNull();
} );

test( 'reconnecting preserves the edit and ignores late results from the disconnected engine', async () => {
  const ui = await open();
  await ui.resume();
  await send( 'engine-status', { state: 'exited', code: 0, signal: null, crash_report_folder: null } );
  expect( ui.getGuard()?.writing ).toBe( false );
  await send( 'engine-status', { ...ready, pid: 43 } );
  expect( ui.bar().textContent ).toContain( 'engine disconnected' );
  expect( ui.input().value ).toBe( '20' );
  await ui.retry();
  await ui.resume();
  await applied( ui.tag() );
  expect( ui.getGuard()?.writing ).toBe( true );
  ui.local.set( path, 20 );
  await applied( ui.tag( 1 ) );
  expect( ui.bar() ).toBeNull();
} );

test( 'automatic retry after a lost restart result reads saved values and does not write again', async () => {
  const ui = await open( { automatic: true } );
  await ui.resume();
  ui.local.set( path, 20 );
  await advance( 660_000 );
  expect( ui.bar().textContent ).toContain( 'could not confirm' );
  ui.get.mockClear();
  await ui.retry();
  expect( ui.get ).toHaveBeenCalledOnce();
  expect( ui.bar().textContent ).toContain( 'saved settings already match your draft' );
  expect( ui.set ).toHaveBeenCalledOnce();
  expect( ui.restart ).toHaveBeenCalledOnce();
} );

test( 'an edit made while an automatic retry checks disk supersedes the earlier value', async () => {
  const ui = await open( { automatic: true } );
  await ui.resume();
  await advance( 660_000 );
  let deliver!: () => void;
  ui.get.mockImplementationOnce( () => new Promise( resolve => {
    deliver = () => { resolve( ui.handlers[ 'engine_request/config.get' ]() ); };
  } ) );
  await click( button( ui.bar(), 'Retry' ) );
  await change( ui.input(), '22' );
  ui.set.mockImplementation( ui.handlers[ 'engine_request/config.set' ] );
  await act( async () => { deliver(); } );
  expect( ui.set.mock.calls.map( ( [ args ] ) => ( args.data as WireData )[ 'values' ] ) )
    .toEqual( [ { [ path ]: 20 }, { [ path ]: 22 }, { [ path ]: 22 } ] );
  expect( ui.local.get( path ) ).toBe( 22 );
  expect( ui.input().value ).toBe( '22' );
} );
