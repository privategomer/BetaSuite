import { mockWindows } from '@tauri-apps/api/mocks';
import { act } from 'react';
import { beforeEach, expect, onTestFinished, test, vi } from 'vitest';
import { button, change, checkEdits, click } from './editing-controls';
import { ipc, render, send } from './harness';
import { settingsFixture } from './settings-fixture';

beforeEach( () => {
  vi.useFakeTimers();
  const prototype = HTMLDialogElement.prototype;
  const original = Object.getOwnPropertyDescriptors( prototype );
  Object.defineProperties( prototype, {
    showModal: { configurable: true, value( this: HTMLDialogElement ) { this.open = true; } },
    close: { configurable: true, value( this: HTMLDialogElement ) { this.open = false; } },
  } );
  onTestFinished( () => {
    for ( const name of [ 'showModal', 'close' ] ) {
      const descriptor = original[ name ];
      if ( descriptor === undefined ) { Reflect.deleteProperty( prototype, name ); }
      else { Object.defineProperty( prototype, name, descriptor ); }
    }
  } );
} );

async function desktop( view: 'library' | 'all-settings', active = false, query = 'encode_crf', delayed: boolean | 'readback' = false ) {
  const f = settingsFixture( { encode_crf: 17, check_updates_on_launch: true } );
  const close = vi.fn();
  const submitted = vi.fn();
  const play = vi.fn().mockRejectedValue( { code: 'engine.stopping', params: {} } );
  const job = { job: 'result', files: [ '/sample.mp4' ], state: active ? 'running' : 'finished', position: active ? 0 : null,
    overrides: {}, counts: { total: 1, processed: 1, skipped: 0, failed: 0 } };
  const item = { item: 'one', name: 'sample.mp4', kind: 'video', size: 1, availability: 'present', status: 'new',
    censors: [], outputs: 0, outputs_missing: 0, type: { profile: null, rule: null, when: 'declared', params: {} }, added_at: 0 };
  let finish!: () => void;
  const gate = new Promise<void>( done => { finish = done; } );
  ipc( {
    ...f.handlers,
    'engine_request/config.get': async () => {
      if ( delayed === 'readback' && f.local.size > 0 ) { await gate; }
      return f.handlers[ 'engine_request/config.get' ]();
    },
    'engine_request/config.set': async args => {
      if ( delayed === true && !( args[ 'data' ] as { dry_run: boolean } ).dry_run ) { await gate; }
      return f.set( args as { data: unknown } );
    },
    'engine_request/job.list': () => ( { jobs: [ job ] } ),
    'engine_request/catalog.list': () => ( { items: [ item ], total: 1, pending: 0 } ),
    'engine_request/catalog.get': () => ( { ...item, locations: [ { path: '/sample.mp4', availability: 'present' } ] } ),
    'engine_request/catalog.thumbnail': () => ( { mime: 'image/png', data: 'YQ==' } ),
    'engine_request/job.estimate': () => ( { seconds: 10, look_seen: true } ),
    'engine_request/job.submit': submitted,
    'engine_request/config.pending': () => ( { pending: [] } ),
    'engine_request/governor.get': () => ( { active: false, history: [] } ),
    open_video: play, close_window: close, ui_ready: vi.fn(), tray_setup: vi.fn(), set_unsaved: vi.fn(),
  } );
  mockWindows( 'main' );
  const { App } = await import( '../../src/App' );
  const host = await render( <App startup={{
    version: '2.0.0', view, search: query, locale: null, theme: null,
    help_topic: null, measure_scrub: false, measure_scrub_once: false,
    measure_library_scroll: null, measure_job: null, first_run: false, native_updates: false,
    native_uninstall_choice: false, upgrade_recovery_log: null, regeneration: null,
    shell_crash_folder: null, open: null, open_error: null,
  }} /> );
  const dialog = () => host.querySelector<HTMLDialogElement>( 'dialog[open]' )!;
  const edit = async () => {
    const selector = '[data-path="encode_crf"] input';
    if ( host.querySelector( selector ) === null ) {
      for ( const fold of host.querySelectorAll<HTMLButtonElement>( '.fold-toggle' ) ) {
        await click( fold );
        if ( host.querySelector( selector ) !== null ) { break; }
      }
    }
    await change( host.querySelector<HTMLInputElement>( selector )!, '21' );
  };
  return { host, dialog, edit, ...f, close, play, submitted, finish: () => act( () => { finish(); } ) };
}

test.each( [ 'Apply', 'Discard' ] )( 'native close after %s still asks about an active queue', async action => {
  const { edit, dialog, close, local } = await desktop( 'all-settings', true );
  await edit();
  await send( 'close-requested', {} );
  expect( button( dialog(), 'Apply' ).disabled ).toBe( true );
  await checkEdits();
  expect( button( dialog(), 'Apply' ).disabled ).toBe( false );
  await click( button( dialog(), action ) );
  expect( dialog().getAttribute( 'aria-labelledby' ) ).toBe( 'run-close-title' );
  expect( close ).not.toHaveBeenCalled();
  expect( local.has( 'encode_crf' ) ).toBe( action === 'Apply' );
  await click( button( dialog(), 'Pause and close' ) );
  expect( close ).toHaveBeenCalledOnce();
} );

test.each( [ true, false ] )( 'automatic write during native close settles once and respects Stay=%s', async cancel => {
  const { host, dialog, close, finish, local } = await desktop( 'all-settings', false, 'check_updates_on_launch', true );
  await click( host.querySelector<HTMLInputElement>( '[data-path] input' )! );
  await send( 'close-requested', {} );
  expect( button( dialog(), 'Discard' ).disabled ).toBe( true );
  if ( cancel ) { await click( button( dialog(), 'Stay' ) ); }
  await finish();
  expect( local.get( 'check_updates_on_launch' ) ).toBe( false );
  expect( dialog() ).toBeNull();
  expect( close ).toHaveBeenCalledTimes( cancel ? 0 : 1 );
  await send( 'engine-event', { name: 'config.applied', data: { id: 'pending' } } );
  expect( close ).toHaveBeenCalledTimes( cancel ? 0 : 1 );
} );

test.each( [ 'Censor', 'Preview 20 s' ] )( '%s never submits until the reviewed write succeeds and preserves job overrides', async name => {
  const { edit, dialog, submitted, host, finish, local } = await desktop( 'library', false, '', true );
  await click( host.querySelector<HTMLInputElement>( 'tbody input' )! );
  await edit();
  await click( button( host, name ) );
  expect( dialog().textContent ).toContain( 'Job overrides' );
  await click( button( dialog(), 'Stay' ) );
  await checkEdits();
  expect( submitted ).not.toHaveBeenCalled();
  await click( button( host, name ) );
  await click( button( dialog(), 'Apply' ) );
  expect( submitted ).not.toHaveBeenCalled();
  expect( button( dialog(), 'Discard' ).disabled ).toBe( true );
  await finish();
  expect( local.get( 'encode_crf' ) ).toBe( 21 );
  const overrides = name === 'Censor' ? { preview_mode_enabled: false } : { preview_mode_enabled: true, preview_max_seconds: 20 };
  expect( submitted ).toHaveBeenCalledExactlyOnceWith( { name: 'job.submit', data: { files: [ '/sample.mp4' ], overrides } } );
} );

test( 'Stay during a reviewed write cancels the continuation even if close is requested too', async () => {
  const { edit, dialog, submitted, host, finish, close, local } = await desktop( 'library', false, '', true );
  await click( host.querySelector<HTMLInputElement>( 'tbody input' )! );
  await edit();
  await checkEdits();
  await click( button( host, 'Censor' ) );
  await click( button( dialog(), 'Apply' ) );
  await send( 'close-requested', {} );
  await click( button( dialog(), 'Stay' ) );
  await finish();
  expect( local.get( 'encode_crf' ) ).toBe( 21 );
  expect( submitted ).not.toHaveBeenCalled();
  expect( close ).not.toHaveBeenCalled();
} );

test( 'playing a finished Library result waits for Discard and preserves the original path', async () => {
  const { edit, dialog, play, host, local } = await desktop( 'library' );
  await send( 'engine-event', { name: 'job.file', data: { job: 'result', output: '/result.mp4' } } );
  await edit();
  await click( button( host, 'Play' ) );
  await checkEdits();
  expect( play ).not.toHaveBeenCalled();
  await click( button( dialog(), 'Discard' ) );
  expect( play ).toHaveBeenCalledExactlyOnceWith( { path: '/result.mp4' } );
  expect( local.size ).toBe( 0 );
} );

test.each( [ true, false ] )( 'a reviewed readback finishes the original Preview once unless Stay=%s', async cancel => {
  const { edit, dialog, submitted, host, finish, local, set } = await desktop( 'library', false, '', 'readback' );
  await click( host.querySelector<HTMLInputElement>( 'tbody input' )! );
  await edit();
  await click( button( host, 'Preview 20 s' ) );
  await checkEdits();
  await click( button( dialog(), 'Apply' ) );
  expect( local.get( 'encode_crf' ) ).toBe( 21 );
  expect( submitted ).not.toHaveBeenCalled();
  expect( button( dialog(), 'Apply' ).disabled ).toBe( true );
  if ( cancel ) { await click( button( dialog(), 'Stay' ) ); }
  await finish();
  await send( 'engine-event', { name: 'config.applied', data: { id: 'pending' } } );
  expect( set ).toHaveBeenCalledTimes( 2 );
  expect( submitted ).toHaveBeenCalledTimes( cancel ? 0 : 1 );
} );
