import { expect, test, vi } from 'vitest';
import type { JobRow } from '../../src/library/api';
import { ipc, render, send } from './harness';
import captured from './queue-failed-reply.json';

const ready = { state: 'ready', pid: 42, protocol: 1, version: '2.0.0',
  commands: [ 'job.pause_all', 'job.resume_all', 'job.cancel_all' ] };
const failed = captured.queue.jobs[ 0 ]! as JobRow;
const queue = { paused: false, cancelling: false };

test( 'the engine reply marks a completed one-file failure even without live events', async () => {
  ipc( { engine_status: () => ready, ui_log: vi.fn(), 'engine_request/job.list': () => captured.queue } );
  const { QueuePanel } = await import( '../../src/library/QueuePanel' );
  const host = await render( <QueuePanel onPlay={vi.fn()} /> );
  const history = host.querySelector( '.queue-ended' )!;
  expect( history.querySelector( 'summary' )?.textContent ).toContain( '1 with problems' );
  expect( history.textContent ).toContain( 'bad.mp4' );
  expect( history.textContent ).toContain( 'Failed' );
  expect( history.textContent ).not.toContain( 'Done' );
  expect( history.querySelector( '[role="alert"]' )?.textContent ).toContain( '1 file failed. 0 processed, 0 skipped.' );
  for ( const { name, data } of captured.events ) { await send( 'engine-event', { name, data } ); }
  const file = history.querySelector( 'details li' )!;
  expect( file.textContent ).toContain( 'File 1 (bad.mp4) Failed' );
  expect( file.textContent ).toContain( 'could not be processed' );
} );

test( 'a requeued batch can finish with mixed file outcomes while keeping skipped and completed results playable', async () => {
  const processed = '/fixtures/output/ok.mp4';
  const skipped = '/fixtures/output/skip.mp4';
  const replacement: JobRow = { ...failed, files: [ '/fixtures/bad.mp4', '/fixtures/ok.mp4', '/fixtures/skip.mp4' ],
    position: 0, state: 'running', counts: { total: 3, failed: 1, processed: 0, skipped: 0 } };
  const original: JobRow = { ...replacement, job: 'original', state: 'cancelled', position: null };
  const allSkipped: JobRow = { ...failed, job: 'all-skipped', files: [ '/fixtures/previous.mp4' ],
    counts: { total: 1, failed: 0, processed: 0, skipped: 1 } };
  const success: JobRow = { ...failed, job: 'all-done', files: [ '/fixtures/success.mp4' ],
    counts: { total: 1, failed: 0, processed: 1, skipped: 0 } };
  let row = replacement;
  ipc( { engine_status: () => ready, ui_log: vi.fn(),
    'engine_request/job.list': () => ( { jobs: [ row, original, allSkipped, success ], queue } ) } );
  const { QueuePanel } = await import( '../../src/library/QueuePanel' );
  const host = await render( <QueuePanel onPlay={vi.fn()} /> );
  for ( const { name, data } of captured.events.filter( event => event.name === 'job.error' || event.name === 'job.file' ) ) {
    await send( 'engine-event', { name, data } );
  }
  const live = host.querySelector( '.queue-row' )!;
  expect( live.querySelector( '[role="alert"]' )?.textContent ).toContain( '1 file failed' );
  const details = live.querySelector( 'details' )!;
  expect( details.open ).toBe( false );
  expect( live.querySelector( '.queue-actions' )?.compareDocumentPosition( details ) ).toBe( Node.DOCUMENT_POSITION_FOLLOWING );
  await send( 'engine-event', { name: 'job.file', data: { job: row.job, file: 1, state: 'processed', output: processed } } );
  await send( 'engine-event', { name: 'job.file', data: { job: row.job, file: 2, state: 'skipped', output: skipped } } );
  row = { ...row, position: null, state: 'completed', counts: { total: 3, failed: 1, processed: 1, skipped: 1 } };
  await send( 'engine-event', { name: 'job.state', data: { job: row.job, state: row.state, counts: row.counts } } );
  const history = host.querySelector( '.queue-ended' )!;
  expect( history.textContent ).toContain( 'Finished with failures' );
  expect( history.textContent ).toContain( 'File 2 (ok.mp4) Processed' );
  expect( history.textContent ).toContain( 'File 3 (skip.mp4) Skipped' );
  expect( history.textContent ).toContain( 'previous.mp4Skipped' );
  expect( history.textContent ).toContain( 'success.mp4Done' );
  expect( history.textContent ).toContain( 'Cancelled' );
  expect( [ ...history.querySelectorAll( 'button' ) ].map( item => item.getAttribute( 'aria-label' ) ) )
    .toEqual( [ 'Play ok.mp4', 'Play skip.mp4' ] );
} );

test( 'restored and cancelled work retains aggregate failures without guessing a failed file', async () => {
  const restored: JobRow = { ...failed, state: 'paused', position: 0, restored: true,
    files: [ '/fixtures/one.mp4', '/fixtures/two.mp4' ], counts: { total: 2, failed: 1, processed: 0, skipped: 0 } };
  let row = restored;
  ipc( { engine_status: () => ready, ui_log: vi.fn(), 'engine_request/job.list': () => ( { jobs: [ row ], queue } ) } );
  const { QueuePanel } = await import( '../../src/library/QueuePanel' );
  const host = await render( <QueuePanel onPlay={vi.fn()} /> );
  expect( host.querySelector( '.queue-row' )?.textContent ).toContain( 'From last time' );
  expect( host.querySelector( '.queue-row [role="alert"]' )?.textContent ).toContain( '1 file failed' );
  expect( host.querySelector( '.queue-row details' ) ).toBeNull();
  row = { ...row, state: 'cancelled', position: null };
  await send( 'engine-event', { name: 'job.state', data: { job: row.job, state: row.state } } );
  expect( host.querySelector( '.queue-ended' )?.textContent ).toContain( 'Cancelled' );
  expect( host.querySelector( '.queue-ended [role="alert"]' )?.textContent ).toContain( '1 file failed' );
} );
