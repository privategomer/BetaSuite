import { expect, test, vi } from 'vitest';
import type { PendingChange } from '../../src/resources/api';
import { button, change, checkEdits, click } from './editing-controls';
import { ipc, render, send } from './harness';
import { settingsFixture } from './settings-fixture';

const values = { encode_crf: 20 };
const job = 'job-fixture';

test.each( [
  [ 'Apply when the jobs finish', 'after_jobs' ],
  [ 'Pause, apply and carry on', 'resume' ],
  [ 'Cancel the jobs and start again with it', 'requeue' ],
] )( 'a busy settings edit can %s without sending a direct write', async ( label, mode ) => {
  vi.useFakeTimers();
  const { handlers, local } = settingsFixture( { encode_crf: 17 } );
  let pending: PendingChange[] = [];
  const set = vi.fn( async ( { data } ) => {
    if ( ( data as { when?: string } ).when === 'after_jobs' ) {
      pending = [ { id: 'change-fixture', values, resets: [], at: 1 } ];
      return { when: 'after_jobs', id: 'change-fixture', written: false, dry_run: false, moves: [ 'encode' ], may_move: [] };
    }
    throw { code: 'config.busy', params: { job } };
  } );
  const restart = vi.fn( () => {
    local.set( 'encode_crf', 20 );
    return { mode, jobs: [ job ] };
  } );
  ipc( {
    ...handlers,
    'engine_request/config.set': set,
    'engine_request/job.restart_with_changes': restart,
    'engine_request/config.pending': () => ( { pending } ),
    'engine_request/governor.get': () => ( { active: false, history: [] } ),
  } );
  const { AllSettings } = await import( '../../src/settings/AllSettings' );
  const { StatusStrip } = await import( '../../src/components/StatusStrip' );
  const host = await render( <><AllSettings initialQuery="encode_crf" onHelp={vi.fn()} /><StatusStrip /></> );
  const setting = host.querySelector( '[data-path="encode_crf"]' )!;
  const input = setting.querySelector( 'input' )!;
  await change( input, '20' );
  await checkEdits();
  expect( set ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { values, dry_run: true, include_draft: true } } ) );
  expect( button( setting, 'Apply' ).disabled ).toBe( true );
  const choice = () => button( setting.querySelector( '[role="group"][aria-label="Keep this change?"]' )!, label );
  await click( choice() );
  if ( mode === 'requeue' ) {
    expect( setting.querySelector( '.busy-choices-confirm p' )?.textContent ).toContain( 'Finished files are kept.' );
    await click( button( setting, 'Go back' ) );
    expect( restart ).not.toHaveBeenCalled();
    expect( setting.querySelector( '.busy-choices-confirm' ) ).toBeNull();
    await click( choice() );
    await click( button( setting, 'Cancel and start again' ) );
  }
  expect( setting.querySelector( '.busy-choices' ) ).toBeNull();

  const footer = host.querySelector( 'footer' )!;
  if ( mode === 'after_jobs' ) {
    expect( restart ).not.toHaveBeenCalled();
    expect( set ).toHaveBeenNthCalledWith( 2, expect.objectContaining( { data: { values, when: 'after_jobs' } } ) );
    expect( local.has( 'encode_crf' ) ).toBe( false );
    expect( input.value ).toBe( '17' );
    expect( footer.textContent ).toContain( 'One settings change waits for your jobs to finish' );
    pending = [];
    await send( 'engine-event', { name: 'config.applied', data: { id: 'change-fixture', moves: [ 'encode' ], may_move: [] } } );
    expect( footer.querySelector( '[data-state="waiting"]' ) ).toBeNull();
  } else {
    expect( set ).toHaveBeenCalledTimes( 1 );
    expect( restart ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { values, resets: [], mode } } ) );
    expect( input.value ).toBe( '20' );
    expect( setting.querySelector( '.source-local' )?.textContent ).toBe( 'Your settings' );
    expect( footer.querySelector( '[data-state="waiting"]' ) ).toBeNull();
  }
} );
