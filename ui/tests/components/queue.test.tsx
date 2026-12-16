import { act } from 'react';
import { beforeEach, expect, onTestFinished, test, vi } from 'vitest';
import type { JobRow, QueueState } from '../../src/library/api';
import { button, click } from './editing-controls';
import { ipc, render, send } from './harness';

beforeEach( () => {
  // jsdom has a dialog element but does not implement the native modal methods.
  const prototype = HTMLDialogElement.prototype;
  const previous = Object.getOwnPropertyDescriptors( prototype );
  Object.defineProperties( prototype, {
    showModal: { configurable: true, value( this: HTMLDialogElement ) { this.open = true; } },
    close: { configurable: true, value( this: HTMLDialogElement ) { this.open = false; } },
  } );
  onTestFinished( () => {
    for ( const name of [ 'showModal', 'close' ] ) {
      const descriptor = previous[ name ];
      if ( descriptor === undefined ) { Reflect.deleteProperty( prototype, name ); }
      else { Object.defineProperty( prototype, name, descriptor ); }
    }
  } );
} );

function deferred<T>() {
  let resolve!: ( result: T ) => void;
  let reject!: ( error: unknown ) => void;
  const promise = new Promise<T>( ( yes, no ) => { resolve = yes; reject = no; } );
  return { promise, resolve, reject };
}

const ready = {
  state: 'ready', version: '2.0.0', protocol: 1, pid: 42,
  commands: [ 'job.pause_all', 'job.resume_all', 'job.cancel_all' ],
};
const open: QueueState = { paused: false, cancelling: false };
const held: QueueState = { ...open, paused: true };
const cancelling: QueueState = { ...held, cancelling: true };
const stopping = { code: 'engine.stopping', params: {} };

function job( name: string, state: JobRow['state'], position: number | null, restored = false ): JobRow {
  return {
    job: name, files: [ `/${name}.mp4` ], state, position, restored, overrides: {},
    counts: { total: 3, processed: 1, skipped: 1, failed: 0 },
  };
}

async function event( name: string, data: unknown ) {
  await send( 'engine-event', { name, data } );
}

function available( host: HTMLElement, name: string ) {
  return button( host, name ).getAttribute( 'aria-disabled' ) === 'false';
}

async function panel( onPlay = vi.fn() ) {
  const { QueuePanel } = await import( '../../src/library/QueuePanel' );
  return render( <QueuePanel onPlay={onPlay} /> );
}

test( 'queue flags follow events during the request and stale snapshots cannot undo them', async () => {
  const active = job( 'active', 'running', 0 );
  const stale = deferred<{ jobs: JobRow[]; queue: QueueState }>();
  const trailing = deferred<{ jobs: JobRow[]; queue: QueueState }>();
  const reply = deferred<QueueState>();
  const pause = vi.fn( () => reply.promise );
  const resume = vi.fn( () => {
    snapshot = { jobs: [ active ], queue: open };
    return open;
  } );
  let snapshot = { jobs: [ active ], queue: open };
  const list = vi.fn( () => snapshot );
  ipc( {
    engine_status: () => ready, ui_log: vi.fn(),
    'engine_request/job.list': list,
    'engine_request/job.pause_all': pause,
    'engine_request/job.resume_all': resume,
  } );
  const host = await panel();
  expect( available( host, 'Resume all' ) ).toBe( false );
  await click( button( host, 'Pause all' ) );
  expect( host.textContent ).toContain( 'Requesting a pause' );
  expect( available( host, 'Cancel all' ) ).toBe( false );
  await click( button( host, 'Pause all' ) );
  expect( pause ).toHaveBeenCalledExactlyOnceWith( { name: 'job.pause_all', data: {} } );

  const read = vi.fn().mockReturnValueOnce( stale.promise ).mockReturnValueOnce( trailing.promise );
  list.mockImplementationOnce( read ).mockImplementationOnce( read );
  await event( 'job.state', { job: active.job, state: 'running' } );
  await event( 'job.queue_state', held );
  expect( host.textContent ).toContain( 'Queue paused' );
  expect( host.querySelector( '.queue-row' )?.textContent ).toContain( 'Running' );
  await event( 'job.state', { job: active.job, state: 'paused' } );
  await act( () => { stale.resolve( { jobs: [], queue: open } ); } );
  expect( host.textContent ).toContain( 'Queue paused' );
  expect( host.querySelector( '.queue-row' )?.textContent ).toContain( 'Running' );

  snapshot = { jobs: [ { ...active, state: 'paused' } ], queue: held };
  await act( () => { trailing.resolve( snapshot ); } );
  await act( () => { reply.resolve( open ); } );
  expect( host.querySelector( '.queue-row' )?.textContent ).toContain( 'Paused' );
  expect( available( host, 'Resume all' ) ).toBe( true );
  await click( button( host, 'Resume all' ) );
  expect( resume ).toHaveBeenCalledExactlyOnceWith( { name: 'job.resume_all', data: {} } );
  expect( host.textContent ).not.toContain( 'Queue paused' );
} );

test( 'Resume all can release the hold before a running job reaches its pause point', async () => {
  const active = job( 'active', 'running', 0 );
  let state = held;
  const resume = vi.fn( () => { state = open; return open; } );
  ipc( {
    engine_status: () => ready, ui_log: vi.fn(),
    'engine_request/job.list': () => ( { jobs: [ active ], queue: state } ),
    'engine_request/job.resume_all': resume,
  } );
  const host = await panel();
  expect( host.querySelector( '.queue-row' )?.textContent ).toContain( 'Running' );
  expect( available( host, 'Resume all' ) ).toBe( true );
  await click( button( host, 'Resume all' ) );
  expect( resume ).toHaveBeenCalledOnce();
  expect( host.querySelector( '.queue-row' )?.textContent ).toContain( 'Running' );
  expect( host.textContent ).not.toContain( 'Queue paused' );
} );

test( 'the confirmation defaults to Keep jobs and Escape and Keep jobs send no command', async () => {
  const cancel = vi.fn();
  ipc( {
    engine_status: () => ready, ui_log: vi.fn(),
    'engine_request/job.list': () => ( { jobs: [ job( 'waiting', 'queued', 0 ) ], queue: held } ),
    'engine_request/job.cancel_all': cancel,
  } );
  const host = await panel();
  const trigger = button( host, 'Cancel all' );
  trigger.focus();
  await click( trigger );
  const dialog = host.querySelector( 'dialog' )!;
  expect( dialog.open ).toBe( true );
  expect( document.activeElement ).toBe( button( dialog, 'Keep jobs' ) );
  expect( dialog.getAttribute( 'aria-describedby' ) ).toBe( 'queue-confirm-body' );
  const escape = new Event( 'cancel', { cancelable: true } );
  await act( () => { dialog.dispatchEvent( escape ); } );
  expect( escape.defaultPrevented ).toBe( true );
  expect( host.querySelector( 'dialog' ) ).toBeNull();
  await click( trigger );
  await click( button( host, 'Keep jobs' ) );
  expect( host.querySelector( 'dialog' ) ).toBeNull();
  expect( cancel ).not.toHaveBeenCalled();
  expect( host.textContent ).toContain( 'waiting.mp4' );
} );

test.each( [ 'accepted', 'rejected' ] )( 'Cancel all drains an in-flight submit (%s) and stops the batch tail', async ( outcome ) => {
  let snapshot = { jobs: [] as JobRow[], queue: held };
  const first = deferred<unknown>();
  const cancelReply = deferred<QueueState>();
  const submit = vi.fn().mockReturnValueOnce( first.promise );
  const cancel = vi.fn( () => cancelReply.promise );
  ipc( {
    engine_status: () => ready, ui_log: vi.fn(),
    'engine_request/job.list': () => snapshot,
    'engine_request/catalog.get': ( { data } ) => ( {
      kind: 'video', locations: [ { path: `/${String( ( data as { item: string } ).item )}.mp4`, availability: 'present' } ],
    } ),
    'engine_request/job.estimate': () => ( { seconds: 10, basis: 'history', look_seen: true } ),
    'engine_request/job.submit': submit,
    'engine_request/job.cancel_all': cancel,
  } );
  const { RunBar } = await import( '../../src/library/RunBar' );
  const { QueuePanel } = await import( '../../src/library/QueuePanel' );
  const submitted = vi.fn();
  const host = await render( <><RunBar items={[ 'one', 'two', 'three' ]} onSubmitted={submitted} /><QueuePanel onPlay={vi.fn()} /></> );
  const preview = button( host, 'Preview 20 s' );
  await click( preview );
  expect( submit ).toHaveBeenCalledOnce();
  await click( button( host, 'Cancel all' ) );
  await click( button( host, 'Cancel all jobs' ) );
  expect( cancel ).not.toHaveBeenCalled();
  expect( preview.disabled ).toBe( true );
  await act( () => {
    if ( outcome === 'accepted' ) { first.resolve( { job: 'one', position: 0 } ); }
    else { first.reject( stopping ); }
  } );
  expect( cancel ).toHaveBeenCalledExactlyOnceWith( { name: 'job.cancel_all', data: {} } );
  expect( submit ).toHaveBeenCalledOnce();
  expect( submitted ).not.toHaveBeenCalled();

  snapshot = { jobs: [ job( 'one', 'running', 0 ) ], queue: cancelling };
  await event( 'job.queue_state', cancelling );
  await act( () => { cancelReply.resolve( held ); } );
  expect( host.textContent ).toContain( 'Cancelling at the next safe point' );
  expect( preview.disabled ).toBe( true );
  await click( preview );
  expect( submit ).toHaveBeenCalledOnce();

  snapshot = { jobs: [ job( 'one', 'cancelled', null ) ], queue: held };
  await event( 'job.state', { job: 'one', state: 'cancelled' } );
  await event( 'job.queue_state', held );
  expect( preview.disabled ).toBe( false );
  expect( host.textContent ).toContain( 'Queue paused' );
  expect( host.textContent ).toContain( '1 finished job' );
  expect( submit ).toHaveBeenCalledOnce();
} );

test( 'a rejected control keeps the snapshot state and a failed refresh can be retried', async () => {
  let snapshot = { jobs: [ job( 'waiting', 'queued', 0 ) ], queue: held };
  const list = vi.fn( () => snapshot );
  const cancel = vi.fn().mockRejectedValueOnce( stopping ).mockImplementationOnce( () => {
    snapshot = { jobs: [ job( 'waiting', 'cancelled', null ) ], queue: held };
    return held;
  } );
  ipc( {
    engine_status: () => ready, ui_log: vi.fn(),
    'engine_request/job.list': list,
    'engine_request/job.cancel_all': cancel,
  } );
  const host = await panel();
  const confirm = async () => {
    await click( button( host, 'Cancel all' ) );
    await click( button( host, 'Cancel all jobs' ) );
  };
  await confirm();
  expect( host.querySelector( '[role="alert"]' )?.textContent ).toContain( 'The engine is shutting down' );
  expect( host.querySelector( '.queue-list' )?.textContent ).toContain( 'waiting.mp4' );
  expect( available( host, 'Cancel all' ) ).toBe( true );
  list.mockImplementationOnce( () => { throw stopping; } );
  await confirm();
  expect( host.querySelector( '[role="alert"]' ) ).toBeNull();
  expect( host.textContent ).toContain( 'Could not read the queue' );
  expect( available( host, 'Resume all' ) ).toBe( false );
  await click( button( host, 'Retry queue refresh' ) );
  expect( host.textContent ).not.toContain( 'Could not read the queue' );
  expect( available( host, 'Resume all' ) ).toBe( true );
  expect( host.textContent ).toContain( '1 finished job' );
} );

test( 'reconnect drops old replies, rebuilds the held queue, and can resume restored jobs', async () => {
  const old = deferred<{ jobs: JobRow[]; queue: QueueState }>();
  const pauseReply = deferred<QueueState>();
  const list = vi.fn().mockReturnValueOnce( { jobs: [], queue: open } ).mockReturnValueOnce( old.promise );
  const restored = job( 'restored', 'paused', 0, true );
  let snapshot = { jobs: [ restored ], queue: held };
  list.mockImplementation( () => snapshot );
  const resume = vi.fn( () => {
    snapshot = { jobs: [ { ...restored, restored: false, state: 'running' } ], queue: open };
    return open;
  } );
  ipc( {
    engine_status: () => ready, ui_log: vi.fn(),
    'engine_request/job.list': list,
    'engine_request/job.pause_all': () => pauseReply.promise,
    'engine_request/job.resume_all': resume,
  } );
  const host = await panel();
  await click( button( host, 'Pause all' ) );
  await event( 'job.state', { job: 'old', state: 'running' } );
  await send( 'engine-status', { state: 'stopped', code: 0, signal: null } );
  await event( 'job.queue_state', cancelling );
  await send( 'engine-status', { ...ready, pid: 43 } );
  expect( host.textContent ).toContain( 'From last time' );
  expect( host.textContent ).toContain( 'Queue paused' );
  expect( available( host, 'Resume all' ) ).toBe( true );

  await act( () => { old.resolve( { jobs: [ job( 'old', 'running', 0 ) ], queue: cancelling } ); } );
  await act( () => { pauseReply.reject( stopping ); } );
  expect( host.textContent ).not.toContain( 'old.mp4' );
  expect( host.textContent ).not.toContain( 'Cancelling' );
  expect( host.querySelector( '[role="alert"]' ) ).toBeNull();
  await click( button( host, 'Resume all' ) );
  expect( resume ).toHaveBeenCalledOnce();
  expect( host.textContent ).not.toContain( 'From last time' );
  expect( host.textContent ).toContain( 'Running' );
} );

test( 'the queue keeps individual controls when hello lacks the queue-wide commands', async () => {
  ipc( {
    engine_status: () => ( { ...ready, commands: [ 'job.cancel' ] } ),
    'engine_request/job.list': () => ( { jobs: [ job( 'active', 'running', 0 ) ], queue: open } ),
    ui_log: vi.fn(),
  } );
  const host = await panel();
  expect( button( host, 'Cancel' ).disabled ).toBe( false );
  expect( Array.from( host.querySelectorAll( 'button' ) ).map( ( control ) => control.textContent ) )
    .toEqual( [ 'Pause', 'Cancel' ] );
} );

test( 'a busy long queue shows real progress and every retained result, including old playback', async () => {
  const live = [ job( 'active', 'running', 0 ),
    ...Array.from( { length: 24 }, ( _, index ) => job( `waiting-${String( index )}`, 'queued', index + 1 ) ) ];
  const ended = Array.from( { length: 13 }, ( _, index ) =>
    job( `ended-${String( index )}`, index === 1 ? 'stopped' : index === 2 ? 'cancelled' : 'completed', null ) );
  let jobs = [ ...live, ...ended ];
  ipc( { engine_status: () => ready, 'engine_request/job.list': () => ( { jobs, queue: open } ), ui_log: vi.fn() } );
  const play = vi.fn();
  const host = await panel( play );
  expect( host.querySelectorAll( '.queue-list li' ) ).toHaveLength( 25 );
  expect( host.textContent ).toContain( '2 of 3 done' );
  await event( 'job.progress', { job: 'active', stage: 'render', file: 2, done: 4, total: 10, rate: 2 } );
  expect( host.querySelector( 'progress' )?.value ).toBe( 0.4 );
  expect( host.textContent ).toContain( 'Censoring, video 3 of 3' );
  expect( host.textContent ).toContain( '3 s left for this step' );
  const details = host.querySelector<HTMLDetailsElement>( '.queue-ended' )!;
  expect( details.open ).toBe( false );
  expect( details.querySelector( 'summary' )?.textContent ).toBe( '13 finished jobs' );
  await click( details.querySelector( 'summary' )! );
  expect( details.open ).toBe( true );
  expect( details.querySelectorAll( 'li' ) ).toHaveLength( 13 );
  expect( details.textContent ).toContain( 'ended-1.mp4Stopped' );
  expect( details.textContent ).toContain( 'ended-2.mp4Cancelled' );
  await event( 'job.file', { job: 'ended-12', output: '/result.mp4' } );
  await event( 'job.file', { job: 'ended-12', output: '/result.mp4' } );
  const output = details.querySelectorAll<HTMLButtonElement>( '[aria-label="Play result.mp4"]' );
  expect( output ).toHaveLength( 1 );
  await click( output[ 0 ]! );
  expect( play ).toHaveBeenCalledExactlyOnceWith( '/result.mp4', output[ 0 ] );
  jobs = [ ...live.slice( 1 ), { ...live[ 0 ]!, position: null, state: 'completed' }, ...ended ];
  await event( 'job.state', { job: 'active', state: 'completed' } );
  expect( host.querySelector( 'progress' ) ).toBeNull();
  expect( details.open ).toBe( true );
  expect( details.querySelector( 'summary' )?.textContent ).toBe( '14 finished jobs' );
} );
