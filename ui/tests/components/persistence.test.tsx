import { act } from 'react';
import { expect, test, vi } from 'vitest';
import { button, change, checkEdits, click } from './editing-controls';
import { ipc, render, send } from './harness';
import { settingsFixture } from './settings-fixture';

function row( host: ParentNode, path: string ) {
  return host.querySelector<HTMLElement>( `[data-path="${path}"]` )!;
}

async function open( fixture: ReturnType<typeof settingsFixture>, query: string, handlers = {} ) {
  vi.useFakeTimers();
  ipc( { ...fixture.handlers, set_unsaved: vi.fn(), ...handlers } );
  const { AllSettings } = await import( '../../src/settings/AllSettings' );
  const host = await render( <AllSettings initialQuery={query} onHelp={vi.fn()} /> );
  const search = ( text: string ) => change( host.querySelector<HTMLInputElement>( 'input[type="search"]' )!, text );
  const input = ( path: string ) => row( host, path ).querySelector( 'input' )!;
  const bar = () => host.querySelector<HTMLElement>( '.draft-bar' )!;
  return { host, input, search, bar };
}

test( 'a filtered edit and reset share one cost and one atomic write, even after invalid input', async () => {
  const f = settingsFixture( { encode_crf: 17, video_censor_fps: 10 } );
  f.local.set( 'video_censor_fps', 15 );
  const { input, search, host, bar } = await open( f, 'encode_crf' );
  await change( input( 'encode_crf' ), '20' );
  await checkEdits();
  await change( input( 'encode_crf' ), '' );
  await search( 'video_censor_fps' );
  await click( button( row( host, 'video_censor_fps' ), 'Reset to default' ) );
  await checkEdits();
  await search( 'encode_crf' );
  expect( input( 'encode_crf' ).value ).toBe( '' );
  expect( button( bar(), 'Apply' ).disabled ).toBe( true );
  await change( input( 'encode_crf' ), '21' );
  await checkEdits();
  const edit = { values: { encode_crf: 21 }, resets: [ 'video_censor_fps' ] };
  expect( f.set ).toHaveBeenLastCalledWith( expect.objectContaining( { data: { ...edit, dry_run: true, include_draft: true } } ) );
  expect( bar().textContent ).toContain( 'Every video is detected again' );
  expect( bar().textContent ).toContain( 'Every video is encoded again' );
  await search( 'video_censor_fps' );
  expect( input( 'video_censor_fps' ).value ).toBe( '10' );
  await click( button( bar(), 'Apply' ) );
  expect( f.set ).toHaveBeenLastCalledWith( expect.objectContaining( { data: { ...edit, dry_run: false } } ) );
  expect( Object.fromEntries( f.local ) ).toEqual( edit.values );
  expect( bar() ).toBeNull();
} );

test( 'automatic preferences save without another gesture and leave the reviewed edit alone', async () => {
  const f = settingsFixture( { check_updates_on_launch: true, encode_crf: 17 } );
  const { input, search, host } = await open( f, 'encode_crf' );
  await change( input( 'encode_crf' ), '20' );
  await search( 'check_updates_on_launch' );
  const toggle = input( 'check_updates_on_launch' );
  toggle.focus();
  await click( toggle );
  await act( () => vi.advanceTimersByTimeAsync( 3000 ) );
  expect( document.activeElement ).toBe( toggle );
  expect( Object.fromEntries( f.local ) ).toEqual( { check_updates_on_launch: false } );
  expect( host.textContent ).toContain( 'Saved' );
  await search( 'encode_crf' );
  expect( input( 'encode_crf' ).value ).toBe( '20' );
} );

function gate() {
  let finish!: () => void;
  const promise = new Promise<void>( resolve => { finish = resolve; } );
  return { promise, finish: () => act( () => { finish(); } ) };
}

test( 'a stale cost cannot approve the latest edit or restore the wrong value', async () => {
  const f = settingsFixture( { encode_crf: 17 } );
  const first = gate();
  const set = vi.fn( async args => {
    const answer = f.set( args );
    if ( f.set.mock.calls.length === 1 ) { await first.promise; }
    return answer;
  } );
  const { input, bar } = await open( f, 'encode_crf', { 'engine_request/config.set': set } );
  await change( input( 'encode_crf' ), '18' );
  await checkEdits();
  await change( input( 'encode_crf' ), '22' );
  await first.finish();
  expect( button( bar(), 'Apply' ).disabled ).toBe( true );
  await checkEdits();
  expect( input( 'encode_crf' ).value ).toBe( '22' );
  await click( button( bar(), 'Apply' ) );
  expect( f.local.get( 'encode_crf' ) ).toBe( 22 );
} );

test( 'automatic writes serialize across keys, including a reversal while saving', async () => {
  const f = settingsFixture( { check_updates_on_launch: true, console_color: 'auto' } );
  const first = gate();
  const set = vi.fn( async args => {
    if ( !args.data.dry_run && f.set.mock.calls.length === 1 ) { await first.promise; }
    return f.set( args );
  } );
  const { input, host, search, bar } = await open( f, 'check_updates_on_launch', { 'engine_request/config.set': set } );
  const toggle = input( 'check_updates_on_launch' );
  await click( toggle );
  expect( bar().textContent ).toContain( 'Saving' );
  await click( toggle );
  expect( toggle.checked ).toBe( true );
  await search( 'console_color' );
  await change( row( host, 'console_color' ).querySelector( 'select' )!, '1' );
  expect( set ).toHaveBeenCalledTimes( 2 );
  await first.finish();
  expect( set.mock.calls.filter( ( [ args ] ) => !args.data.dry_run ).map( ( [ args ] ) => args.data.values ) )
    .toEqual( [ { check_updates_on_launch: false }, { check_updates_on_launch: true }, { console_color: 'always' } ] );
  expect( Object.fromEntries( f.local ) ).toEqual( { check_updates_on_launch: true, console_color: 'always' } );
  expect( bar().textContent ).toContain( 'Saved' );
} );

test( 'a failed automatic reset remains visible through search and retries only that reset', async () => {
  const f = settingsFixture( { check_updates_on_launch: true, encode_crf: 17 } );
  f.local.set( 'check_updates_on_launch', false );
  const reset = vi.fn( ( args ) => f.set( args ) ).mockRejectedValueOnce( { code: 'engine.stopping', params: {} } );
  const { host, input, search, bar } = await open( f, 'check_updates_on_launch', { 'engine_request/config.reset': reset } );
  await click( button( row( host, 'check_updates_on_launch' ), 'Reset to default' ) );
  expect( input( 'check_updates_on_launch' ).checked ).toBe( true );
  await search( 'encode_crf' );
  await change( input( 'encode_crf' ), '19' );
  await checkEdits();
  expect( bar().textContent ).toContain( 'Could not save check_updates_on_launch' );
  expect( button( bar(), 'Apply' ).disabled ).toBe( true );
  await click( button( bar(), 'Retry' ) );
  expect( reset ).toHaveBeenCalledTimes( 3 );
  expect( reset ).toHaveBeenLastCalledWith( { name: 'config.reset', data: { paths: [ 'check_updates_on_launch' ], dry_run: false } } );
  expect( f.local.size ).toBe( 0 );
  expect( input( 'encode_crf' ).value ).toBe( '19' );
  await checkEdits();
  expect( button( bar(), 'Apply' ).disabled ).toBe( false );
} );

test( 'busy jobs cannot accept a now inactive child through any queue option', async () => {
  const f = settingsFixture( { preview_mode_enabled: true, preview_random_slice: false } );
  const set = vi.fn().mockRejectedValue( { code: 'config.busy', params: { job: 'running' } } );
  const { input, host, bar } = await open( f, 'preview', { 'engine_request/config.set': set } );
  await click( input( 'preview_random_slice' ) );
  await click( input( 'preview_mode_enabled' ) );
  await checkEdits();
  expect( input( 'preview_random_slice' ).disabled ).toBe( true );
  expect( bar().textContent ).toContain( 'preview_random_slice' );
  expect( host.querySelector( '.busy-choices' ) ).toBeNull();
  expect( button( bar(), 'Apply' ).disabled ).toBe( true );
  await click( input( 'preview_mode_enabled' ) );
  await checkEdits();
  expect( input( 'preview_random_slice' ).disabled ).toBe( false );
  expect( input( 'preview_random_slice' ).checked ).toBe( true );
  expect( bar().querySelector( '.busy-choices' ) ).not.toBeNull();
  expect( set.mock.calls.every( ( [ args ] ) => args.data.dry_run ) ).toBe( true );
} );

test( 'invalid sizes and concrete instance survive filtering without sending a stale edit', async () => {
  const path = 'detector_backend.<backend>.picture_sizes';
  const f = settingsFixture( { 'detector_backend.retinanet_v2.picture_sizes': [ 320 ] } );
  const { host, input, search, bar } = await open( f, 'picture_sizes' );
  await change( row( host, path ).querySelector( 'select' )!, 'detector_backend.retinanet_v2.picture_sizes' );
  await change( input( path ), '640, bad' );
  await search( 'encode_crf' );
  await search( 'picture_sizes' );
  await checkEdits();
  expect( input( path ).value ).toBe( '640, bad' );
  expect( row( host, path ).querySelector( 'select' )!.value ).toBe( 'detector_backend.retinanet_v2.picture_sizes' );
  expect( button( bar(), 'Apply' ).disabled ).toBe( true );
  expect( f.set ).not.toHaveBeenCalled();
  await click( button( bar(), 'Discard' ) );
  expect( input( path ).value ).toBe( '320' );
} );

test( 'tabs and advanced folds keep a reviewed edit until explicit discard', async () => {
  vi.useFakeTimers();
  const f = settingsFixture( { global_min_prob: 0.25 } );
  ipc( f.handlers );
  const { SettingsView } = await import( '../../src/settings/SettingsView' );
  const host = await render( <SettingsView onHelp={vi.fn()} /> );
  const fold = () => host.querySelector<HTMLButtonElement>( '.settings-fold .fold-toggle' )!;
  const value = () => row( host, 'global_min_prob' ).querySelector( 'input' )!;
  await click( button( host, 'Other' ) );
  await click( fold() );
  await change( value(), '0.32' );
  await click( fold() );
  await click( button( host, 'Run' ) );
  await checkEdits();
  expect( host.querySelector( '.draft-bar' )?.textContent ).toContain( '1 change' );
  await click( button( host, 'Other' ) );
  await click( fold() );
  expect( value().value ).toBe( '0.32' );
  await click( button( host, 'Discard' ) );
  expect( value().value ).toBe( '0.25' );
  expect( f.local.size ).toBe( 0 );
} );

test( 'a missing policy stays reviewed even when there is no regeneration cost', async () => {
  const f = settingsFixture( { check_updates_on_launch: true } );
  const schema = f.handlers[ 'engine_request/config.schema' ]();
  const { input, bar } = await open( f, 'check_updates_on_launch', {
    'engine_request/config.schema': () => ( { ...schema, settings: schema.settings.map( ( { saving: _saving, ...row } ) => row ) } ),
  } );
  await click( input( 'check_updates_on_launch' ) );
  await checkEdits();
  expect( f.local.size ).toBe( 0 );
  expect( button( bar(), 'Apply' ).disabled ).toBe( false );
} );

test( 'restart acknowledgment alone cannot drop the edit and a failure remains retryable', async () => {
  const f = settingsFixture( { encode_crf: 17 } );
  const restart = vi.fn( () => ( { mode: 'resume', jobs: [ 'running' ] } ) );
  const { input, bar } = await open( f, 'encode_crf', {
    'engine_request/config.set': vi.fn().mockRejectedValue( { code: 'config.busy', params: { job: 'running' } } ),
    'engine_request/job.restart_with_changes': restart,
    'engine_request/config.pending': () => ( { pending: [] } ),
  } );
  await change( input( 'encode_crf' ), '21' );
  await checkEdits();
  await click( button( bar(), 'Pause, apply and carry on' ) );
  expect( input( 'encode_crf' ).disabled ).toBe( true );
  expect( button( bar(), 'Discard' ).disabled ).toBe( true );
  await send( 'engine-event', { name: 'config.pending_failed', data: { id: null, error: { code: 'engine.stopping', params: {} } } } );
  expect( bar().textContent ).toContain( 'shutting down' );
  expect( input( 'encode_crf' ).value ).toBe( '21' );
  await click( button( bar(), 'Retry' ) );
  await checkEdits();
  await click( button( bar(), 'Pause, apply and carry on' ) );
  f.local.set( 'encode_crf', 21 );
  await send( 'engine-event', { name: 'config.applied', data: { id: null } } );
  expect( bar() ).toBeNull();
  expect( input( 'encode_crf' ).value ).toBe( '21' );
  expect( restart ).toHaveBeenCalledTimes( 2 );
} );

test( 'edited and inherited label fields follow the engine draft, including a removed override', async () => {
  const path = 'item_overrides.covered_belly.censor_style';
  const pattern = 'item_overrides.<label>.censor_style';
  const original = { type: 'blur', strength: 21 };
  const inherited = { type: 'pixel', strength: 13 };
  const label = { label: 'covered_belly', rendered: false, window: false,
    fields: { censor_style: { value: original, source: path, chain: [ { source: path, wins: true as const } ] } } };
  const f = settingsFixture( { items_to_censor: [], art_style: 'flat', default_censor_style: inherited }, [ label ] );
  f.local.set( path, original );
  const check = vi.fn( args => {
    const result = f.set( args );
    if ( result.draft ) {
      result.draft.labels = [ { ...label, rendered: true,
        fields: { censor_style: { value: inherited, source: 'default_censor_style', chain: [] } } } ];
    }
    return result;
  } );
  const preview = vi.fn( () => ( { previews: [] } ) );
  vi.useFakeTimers();
  ipc( { ...f.handlers, 'engine_request/config.set': check, 'engine_request/preview.look': preview } );
  const { registerStyleEditor } = await import( '../../src/settings/structured' );
  const { StyleEditor } = await import( '../../src/hide/StyleEditor' );
  registerStyleEditor( 'censor_style', StyleEditor );
  const { WhatToHide } = await import( '../../src/hide/WhatToHide' );
  const host = await render( <WhatToHide onHelp={vi.fn()} /> );
  const editor = row( host, pattern );
  await change( editor.querySelector( 'select' )!, path );
  expect( editor.textContent ).toContain( 'is not hidden' );
  const source = () => editor.querySelector<HTMLDetailsElement>( '.label-status details' )!;
  expect( source().open ).toBe( false );
  expect( source().querySelector( 'summary' )?.textContent ).toBe( 'Part look' );
  expect( source().querySelector( 'code' )?.textContent ).toBe( path );
  const tile = host.querySelector( '[data-label="covered_belly"]' )!;
  await click( tile.querySelector( 'input' )! );
  await click( button( editor, 'Reset to default' ) );
  // A quick subsequent edit must not bring back the removed look.
  expect( editor.querySelector<HTMLInputElement>( 'input[type="number"]' )!.value ).toBe( '13' );
  await checkEdits();
  expect( check ).toHaveBeenCalledExactlyOnceWith( { name: 'config.set', data: {
    values: { items_to_censor: [ 'covered_belly' ] }, resets: [ path ], dry_run: true, include_draft: true,
  } } );
  expect( editor.textContent ).not.toContain( 'is not hidden' );
  expect( editor.querySelector( '.label-status' )?.textContent ).toContain( 'default_censor_style' );
  expect( source().querySelector( 'summary' )?.textContent ).toBe( 'Inherited global look' );
  expect( editor.querySelector<HTMLInputElement>( 'input[type="number"]' )!.value ).toBe( '13' );
  expect( preview ).toHaveBeenCalledWith( { name: 'preview.look', data: {
    previews: expect.any( Array ), overrides: { items_to_censor: [ 'covered_belly' ] }, resets: [ path ],
  } } );
  await click( button( host.querySelector( '.draft-bar' )!, 'Discard' ) );
  expect( editor.querySelector<HTMLInputElement>( 'input[type="number"]' )!.value ).toBe( '21' );
  expect( editor.textContent ).toContain( 'is not hidden' );
} );

test( 'duplicate profile patterns survive search without dropping either row', async () => {
  const path = 'profile_by_path_pattern';
  const f = settingsFixture( { [ path ]: { first: 'scene', second: 'compilation' } } );
  const { host, search, bar } = await open( f, path );
  const patterns = () => row( host, path ).querySelectorAll<HTMLInputElement>( 'input[type="text"]' );
  await change( patterns()[ 1 ]!, 'first' );
  await search( 'encode_crf' );
  await checkEdits();
  expect( button( bar(), 'Apply' ).disabled ).toBe( true );
  expect( f.set ).not.toHaveBeenCalled();
  await search( path );
  expect( Array.from( patterns(), input => input.value ) ).toEqual( [ 'first', 'first' ] );
  await change( patterns()[ 1 ]!, 'third' );
  await checkEdits();
  await click( button( bar(), 'Apply' ) );
  expect( f.local.get( path ) ).toEqual( { first: 'scene', third: 'compilation' } );
} );

test( 'an unconfirmed reviewed write retains the draft for an explicit retry', async () => {
  const f = settingsFixture( { encode_crf: 17 } );
  let refuse = true;
  const { input, bar } = await open( f, 'encode_crf', {
    'engine_request/config.set': ( args: { data: { dry_run: boolean } } ) => {
      if ( !args.data.dry_run && refuse ) { return { dry_run: false, written: false, moves: [], may_move: [] }; }
      return f.set( args );
    },
  } );
  await change( input( 'encode_crf' ), '21' );
  await checkEdits();
  await click( button( bar(), 'Apply' ) );
  expect( input( 'encode_crf' ).value ).toBe( '21' );
  expect( f.local.size ).toBe( 0 );
  refuse = false;
  await click( button( bar(), 'Retry' ) );
  await checkEdits();
  await click( button( bar(), 'Apply' ) );
  expect( f.local.get( 'encode_crf' ) ).toBe( 21 );
  expect( bar() ).toBeNull();
} );
