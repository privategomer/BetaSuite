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

async function desktop( view: 'library' | 'all-settings', active = false, query = 'encode_crf', delayed: boolean | 'readback' = false, overrides: Parameters<typeof ipc>[0] = {} ) {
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
    ...overrides,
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

test( 'Library return keeps completed Queue results expanded and restores the exact video opener after an open error', async () => {
  const { host, play } = await desktop( 'library' );
  const library = host.querySelector<HTMLElement>( '.library' )!;
  const queue = library.querySelector<HTMLDetailsElement>( '.queue-ended' )!;
  const side = library.querySelector<HTMLElement>( '.library-side' )!;
  await send( 'engine-event', { name: 'job.file', data: { job: 'result', output: '/result.mp4' } } );
  queue.open = true;
  const opener = button( queue, 'Play' );
  side.scrollTop = 130;
  await click( opener );
  expect( play ).toHaveBeenCalledExactlyOnceWith( { path: '/result.mp4' } );
  expect( host.querySelector( '.player [role="alert"]' ) ).not.toBeNull();
  side.scrollTop = 0;
  await click( button( host.querySelector( 'nav' )!, 'Library' ) );
  expect( library.querySelector( '.queue-ended' ) ).toBe( queue );
  expect( queue.open ).toBe( true );
  expect( side.scrollTop ).toBe( 130 );
  expect( document.activeElement ).toBe( opener );
  await click( opener );
  expect( play ).toHaveBeenCalledTimes( 2 );
  await click( button( host, 'Back to Library' ) );
  expect( document.activeElement ).toBe( opener );
} );

test( 'a historical Queue photo uses View, loads the exact result, and returns to the Queue if the job disappears', async () => {
  const job = { job: 'photo', files: [ '/still.png' ], state: 'completed', position: null,
    overrides: { preview_mode_enabled: true }, counts: { total: 1, processed: 1, failed: 0, skipped: 0 } };
  let jobs: { job: string; files: string[]; state: string; position: number | null; overrides: object; counts: object }[] = [
    { ...job, state: 'queued', position: 0 },
  ];
  const open = vi.fn( () => ( { path: '/result.PNG', name: 'result.PNG', file_url: 'file:///result.PNG' } ) );
  const marks = vi.fn( () => ( { result: null, records: [], labels: [] } ) );
  const { host } = await desktop( 'library', false, '', false, {
    'engine_request/job.list': () => ( { jobs } ), open_video: open, 'engine_request/feedback.list': marks,
  } );
  expect( host.querySelector( '.queue-list .queue-tags' )?.textContent ).toBe( 'Waiting' );
  jobs = [ job ];
  await send( 'engine-event', { name: 'job.file', data: { job: job.job, file: 0, state: 'processed', output: '/result.PNG' } } );
  const ended = host.querySelector<HTMLDetailsElement>( '.queue-ended' )!;
  ended.open = true;
  const view = button( ended, 'View' );
  expect( view.getAttribute( 'aria-label' ) ).toBe( 'View result.PNG' );
  expect( ended.textContent ).not.toContain( 'Play preview' );
  await click( view );
  expect( open ).toHaveBeenCalledExactlyOnceWith( { path: '/result.PNG' } );
  expect( host.querySelector( 'img.photo' ) ).toHaveProperty( 'src', 'file:///result.PNG' );
  expect( marks ).toHaveBeenCalledWith( { name: 'feedback.list', data: { path: '/result.PNG' } } );
  await click( button( host, 'Close photo' ) );
  expect( ended.open ).toBe( true );
  expect( document.activeElement ).toBe( view );

  await click( view );
  jobs = [];
  await send( 'engine-event', { name: 'job.state', data: { job: job.job, state: 'completed' } } );
  await click( button( host, 'Close photo' ) );
  expect( ended.isConnected ).toBe( false );
  expect( document.activeElement ).toBe( host.querySelector( '#queue-title' ) );
} );

test( 'video return waits for a fresh drawer and falls back to its heading when the result disappears', async () => {
  const visible = { name: 'sample.mp4', kind: 'video', locations: [], pin: null,
    type: { profile: null, params: {}, rule: null, when: 'at_run' },
    output_files: [ { path: '/result.mp4', present: true } ], history: [], censors: [] };
  let recheck!: ( item: typeof visible ) => void;
  const get = vi.fn<() => typeof visible | Promise<typeof visible>>( () => visible ).mockImplementationOnce( () => visible )
    .mockImplementationOnce( () => new Promise( resolve => { recheck = resolve; } ) );
  const { host, play } = await desktop( 'library', false, '', false, { 'engine_request/catalog.get': get } );
  await click( button( host, 'sample.mp4' ) );
  const drawer = host.querySelector( '.item-drawer' )!;
  const opener = button( drawer, 'Play' );
  await click( opener );
  expect( play ).toHaveBeenCalledExactlyOnceWith( { path: '/result.mp4' } );
  const back = button( host, 'Back to Library' );
  expect( document.activeElement ).toBe( back );
  await click( back );
  expect( opener.disabled ).toBe( true );
  expect( document.activeElement ).not.toBe( opener );
  expect( document.activeElement ).not.toBe( drawer.querySelector( 'h3' ) );
  await act( () => { recheck( { ...visible, output_files: [ { path: '/result.mp4', present: false } ] } ); } );
  expect( opener.isConnected ).toBe( false );
  expect( document.activeElement ).toBe( drawer.querySelector( 'h3' ) );
} );

test( 'mixed Preview submits only the present video and leaves the chosen photo for a full run', async () => {
  const items = [ { item: 'video', name: 'clip.mp4', kind: 'video' }, { item: 'photo', name: 'still.png', kind: 'photo' },
    { item: 'missing', name: 'missing.mp4', kind: 'video' } ].map( item => ( {
    ...item, size: 10, availability: item.item === 'missing' ? 'missing' : 'present', status: 'new', censors: [],
    outputs: 0, outputs_missing: 0, type: { profile: null, rule: null, when: 'declared', params: {} }, added_at: 0,
  } ) );
  const estimate = vi.fn( () => ( { seconds: 10, look_seen: true } ) );
  const { host, submitted } = await desktop( 'library', false, '', false, {
    'engine_request/catalog.list': () => ( { items, total: items.length, pending: 0 } ),
    'engine_request/catalog.get': ( { data } ) => {
      const item = items.find( candidate => candidate.item === ( data as { item: string } ).item )!;
      return { ...item, locations: [ { path: `/${item.name}`, availability: item.availability } ] };
    },
    'engine_request/job.estimate': estimate,
  } );
  const choose = ( name: string ) => host.querySelector<HTMLInputElement>( `input[aria-label="Choose ${name}"]` )!;
  await click( choose( 'clip.mp4' ) );
  await click( choose( 'still.png' ) );
  await click( choose( 'missing.mp4' ) );
  const preview = { preview_mode_enabled: true, preview_max_seconds: 20 };
  const full = { preview_mode_enabled: false };
  expect( estimate.mock.calls.slice( -2 ) ).toEqual( [
    [ { name: 'job.estimate', data: { files: [ '/clip.mp4', '/still.png' ], overrides: full } } ],
    [ { name: 'job.estimate', data: { files: [ '/clip.mp4' ], overrides: preview } } ],
  ] );
  const previewButton = button( host, 'Preview 20 s' );
  expect( document.getElementById( previewButton.getAttribute( 'aria-describedby' )! )?.textContent )
    .toBe( 'Previews include only available videos.' );
  await click( previewButton );
  expect( submitted ).toHaveBeenCalledExactlyOnceWith( { name: 'job.submit', data: { files: [ '/clip.mp4' ], overrides: preview } } );
  expect( choose( 'clip.mp4' ).checked ).toBe( false );
  expect( choose( 'still.png' ).checked ).toBe( true );
  expect( choose( 'missing.mp4' ).checked ).toBe( true );
  await click( button( host, 'Censor' ) );
  expect( submitted ).toHaveBeenCalledTimes( 2 );
  expect( submitted ).toHaveBeenLastCalledWith( { name: 'job.submit', data: { files: [ '/still.png' ], overrides: full } } );
  expect( choose( 'still.png' ).checked ).toBe( false );
  expect( choose( 'missing.mp4' ).checked ).toBe( true );

  await click( choose( 'clip.mp4' ) );
  await click( choose( 'still.png' ) );
  await click( button( host, 'Censor' ) );
  expect( submitted.mock.calls.slice( 2 ) ).toEqual( [
    [ { name: 'job.submit', data: { files: [ '/clip.mp4' ], overrides: full } } ],
    [ { name: 'job.submit', data: { files: [ '/still.png' ], overrides: full } } ],
  ] );
  expect( choose( 'clip.mp4' ).checked ).toBe( false );
  expect( choose( 'still.png' ).checked ).toBe( false );
  expect( choose( 'missing.mp4' ).checked ).toBe( true );
} );

test( 'an interrupted mixed batch keeps failed and unattempted files selected for retry', async () => {
  const items = [ { item: 'first', name: 'first.mp4', kind: 'video' }, { item: 'second', name: 'second.mp4', kind: 'video' },
    { item: 'photo', name: 'still.png', kind: 'photo' } ].map( item => ( {
    ...item, size: 10, availability: 'present', status: 'new', censors: [], outputs: 0, outputs_missing: 0,
    type: { profile: null, rule: null, when: 'declared', params: {} }, added_at: 0,
  } ) );
  const submit = vi.fn().mockResolvedValueOnce( { job: 'first', position: 0 } )
    .mockRejectedValueOnce( { code: 'engine.stopping', params: {} } );
  const estimate = vi.fn( () => ( { seconds: 10, look_seen: true } ) );
  const { host } = await desktop( 'library', false, '', false, {
    'engine_request/catalog.list': () => ( { items, total: items.length, pending: 0 } ),
    'engine_request/catalog.get': ( { data } ) => {
      const item = items.find( candidate => candidate.item === ( data as { item: string } ).item )!;
      return { ...item, locations: [ { path: `/${item.name}`, availability: item.availability } ] };
    },
    'engine_request/job.submit': submit, 'engine_request/job.estimate': estimate,
  } );
  const controls = Array.from( host.querySelectorAll<HTMLInputElement>( 'tbody input' ) );
  for ( const control of controls ) { await click( control ); }
  await click( button( host, 'Censor' ) );
  const sent = () => submit.mock.calls.map( ( [ args ] ) => args.data.files );
  const chosen = () => controls.map( control => control.checked );
  expect( sent() ).toEqual( [ [ '/first.mp4' ], [ '/second.mp4' ] ] );
  expect( chosen() ).toEqual( [ false, true, true ] );
  expect( host.querySelector( '.run-bar [role="alert"]' )?.textContent ).toContain( 'shutting down' );
  expect( estimate.mock.calls.slice( -2 ) ).toEqual( [
    [ { name: 'job.estimate', data: { files: [ '/second.mp4', '/still.png' ], overrides: { preview_mode_enabled: false } } } ],
    [ { name: 'job.estimate', data: { files: [ '/second.mp4' ], overrides: { preview_mode_enabled: true, preview_max_seconds: 20 } } } ],
  ] );
  await click( button( host, 'Preview 20 s' ) );
  expect( sent() ).toEqual( [ [ '/first.mp4' ], [ '/second.mp4' ], [ '/second.mp4' ] ] );
  expect( chosen() ).toEqual( [ false, false, true ] );
  expect( host.querySelector( '.run-bar [role="alert"]' ) ).toBeNull();
  expect( host.querySelector( '.run-bar' )?.textContent ).not.toContain( 'Preview 20 s' );
  await click( button( host, 'Censor' ) );
  expect( sent() ).toEqual( [ [ '/first.mp4' ], [ '/second.mp4' ], [ '/second.mp4' ], [ '/still.png' ] ] );
  expect( chosen() ).toEqual( [ false, false, false ] );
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

test( 'Library keeps its deep page and selection through Player and gives Settings the draft guard', async () => {
  const rows = Array.from( { length: 501 }, ( _, index ) => ( {
    item: String( index ), name: `clip-${index}.mp4`, kind: 'video', status: 'new', availability: 'present',
    type: { profile: null, params: {}, rule: null, when: 'at_run' }, censors: [], size: 1, added_at: 0,
    outputs: 0, outputs_missing: 0,
  } ) );
  const list = vi.fn( ( { data } ) => {
    const { offset, limit } = data as { offset: number; limit: number };
    return { items: rows.slice( offset, offset + limit ), total: rows.length, pending: 0 };
  } );
  let finishReveal!: ( image: { mime: string; data: string } ) => void;
  const thumbnail = vi.fn( ( { data } ) => ( data as { reveal: boolean } ).reveal
    ? new Promise( resolve => { finishReveal = resolve; } )
    : { mime: 'image/png', data: 'YQ==' } );
  const estimate = vi.fn( () => ( { seconds: 10, look_seen: true } ) );
  let finishLookup!: () => void;
  const lookup = new Promise<void>( resolve => { finishLookup = resolve; } );
  let first = true;
  const { host, edit, play, submitted, dialog } = await desktop( 'library', false, 'encode_crf', false, {
    'engine_request/catalog.list': list,
    'engine_request/catalog.get': async ( { data } ) => {
      if ( first ) { first = false; await lookup; }
      return {
        ...rows[ Number( ( data as { item: string } ).item ) ],
        locations: [ { path: '/clip.mp4', availability: 'present' } ], output_files: [], history: [],
        preview_files: [ { path: '/slice.mp4', ended_at: 10 } ],
      };
    },
    'engine_request/catalog.thumbnail': thumbnail,
    'engine_request/job.estimate': estimate,
  } );
  await click( button( host, 'Previews' ) );
  for ( const remaining of [ 401, 301, 201, 101, 1 ] ) {
    await click( button( host, `Show more (${remaining} left)` ) );
  }
  expect( list ).toHaveBeenLastCalledWith( { name: 'catalog.list', data: {
    filter: { previews: true }, sort: 'added_at', descending: true, offset: 500, limit: 100,
  } } );
  const library = host.querySelector<HTMLElement>( '.library' )!;
  const table = library.querySelector<HTMLElement>( '.library-table-wrap' )!;
  const chosen = table.querySelector<HTMLInputElement>( '[aria-label="Choose clip-500.mp4"]' )!;
  await click( chosen );
  await click( table.querySelector<HTMLButtonElement>( '[aria-label="View previews for clip-500.mp4"]' )! );
  const drawer = library.querySelector<HTMLElement>( '.item-drawer' )!;
  const thumb = table.querySelector<HTMLButtonElement>( 'tbody tr:last-child .thumb' )!;
  await act( () => { thumb.focus(); } );
  library.scrollTop = 250;
  table.scrollTop = 12000;
  table.scrollLeft = 30;
  drawer.scrollTop = 45;
  await click( button( drawer, 'Play preview 1' ) );
  expect( play ).toHaveBeenCalledExactlyOnceWith( { path: '/slice.mp4' } );
  expect( library.hidden && library.hasAttribute( 'inert' ) ).toBe( true );
  expect( library.contains( document.activeElement ) ).toBe( false );
  expect( library.querySelector( '.run-bar' ) ).toBeNull();
  expect( library.querySelector( '[aria-labelledby="library-options-title"]' ) ).toBeNull();
  const lookups = list.mock.calls.length;
  const thumbnails = thumbnail.mock.calls.length;
  await act( () => { finishReveal( { mime: 'image/png', data: 'Y2xlYXI=' } ); finishLookup(); } );
  await send( 'engine-event', { name: 'catalog.changed', data: { items: [ '500' ] } } );
  await act( () => vi.advanceTimersByTimeAsync( 300 ) );
  expect( list ).toHaveBeenCalledTimes( lookups );
  expect( thumbnail ).toHaveBeenCalledTimes( thumbnails );
  expect( estimate ).not.toHaveBeenCalled();
  expect( thumb.querySelector( 'img' )?.src ).toBe( 'data:image/png;base64,YQ==' );
  expect( submitted ).not.toHaveBeenCalled();

  // Model a WebView that resets scroll offsets when the section is hidden.
  library.scrollTop = 0;
  table.scrollTop = 0;
  table.scrollLeft = 0;
  drawer.scrollTop = 0;
  const nav = host.querySelector( 'nav' )!;
  await click( button( nav, 'All settings' ) );
  await edit();
  await click( button( nav, 'Library' ) );
  expect( dialog() ).not.toBeNull();
  expect( library.hidden ).toBe( true );
  await checkEdits();
  await click( button( dialog(), 'Discard' ) );
  expect( library.hidden || library.hasAttribute( 'inert' ) ).toBe( false );
  expect( button( library, 'Previews' ).getAttribute( 'aria-pressed' ) ).toBe( 'true' );
  expect( table.querySelector( 'tbody tr:last-child .link' )?.textContent ).toBe( 'clip-500.mp4' );
  expect( chosen.checked ).toBe( true );
  expect( [ library.scrollTop, table.scrollTop, table.scrollLeft, drawer.scrollTop ] ).toEqual( [ 250, 12000, 30, 45 ] );
  expect( thumb.querySelector( 'img' )?.src ).toBe( 'data:image/png;base64,YQ==' );
  expect( submitted ).not.toHaveBeenCalled();
}, 20_000 );
