import { mockWindows } from '@tauri-apps/api/mocks';
import { act } from 'react';
import { expect, onTestFinished, test, vi } from 'vitest';
import { button, change, checkEdits, click } from './editing-controls';
import { ipc, render, send } from './harness';
import { schema, settingsFixture } from './settings-fixture';

const label = 'face_masc';
const normalPath = `item_overrides.${label}.censor_style`;
const reversePath = `reverse.censor.overrides.${label}.censor_style`;
const triggerPath = `reverse.trigger.overrides.${label}`;
const explicit = { type: 'sticker', dir: '../legacy/one', images: [ '../legacy/a.png', '../legacy/a.png' ], feather: 0.25, weight: 2 };
const other = { type: 'sticker', images: [], weight: 1 };
const records = Array.from( { length: 6 }, ( _, i ) => ( {
  hash: String( i ), path: `/scratch/stickers/${i}.png`, name: `sticker ${i}.png`,
  labels: i === 5 ? [ 'face_femme' ] : [ label ], eligible: i !== 4,
} ) );

async function desktop( values: Record<string, unknown>, initial = records ) {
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
  const fixture = settingsFixture( { items_to_censor: [ label ], art_style: 'flat', ...values } );
  let rows = initial;
  const setRows = ( next: typeof records ) => { rows = next; };
  const list = vi.fn( () => ( { stickers: rows, labels: [ label, 'face_femme' ] } ) );
  const preview = vi.fn( ( { data } ) => {
    const request = data as { previews: unknown[] };
    return { previews: request.previews.map( () => ( { key: 'a'.repeat( 64 ), width: 10, height: 10, boxes: [],
      path: '/scratch/look_previews/sample.png' } ) ) };
  } );
  const pick = vi.fn( () => [ '/scratch/source.png' ] );
  const write = vi.fn( () => ( {} ) );
  const open = vi.fn( ( { path } ) => ( { path, file_url: `file://${String( path )}` } ) );
  const untag = vi.fn();
  const tag = vi.fn();
  const close = vi.fn();
  ipc( { ...fixture.handlers,
    'engine_request/config.pending': () => ( { pending: [] } ),
    'engine_request/config.schema': () => ( { ...schema, presets: [ ...( schema.presets ?? [] ), ...( rows.some(
      row => row.eligible && row.labels.includes( label ),
    ) ? [ {
      id: 'stickers', style: { type: 'sticker' }, version: 1, labels: [ label ],
    } ] : [] ) ] } ),
    'engine_request/preview.look': preview,
    'engine_request/stickers.list': list,
    'engine_request/stickers.import': write,
    'engine_request/stickers.untag': untag,
    'engine_request/stickers.tag': tag,
    'engine_request/governor.get': () => ( { active: false, history: [] } ),
    'engine_request/job.list': () => ( { jobs: [] } ),
    'engine_request/models.list': () => ( { in_use: { person: null }, custom: {}, models: [] } ),
    close_window: close, look_image: () => [ 0 ], open_video: open, pick_files: pick,
    ui_ready: vi.fn(), set_unsaved: vi.fn(), tray_setup: vi.fn(),
  } );
  mockWindows( 'main' );
  const { App } = await import( '../../src/App' );
  const host = await render( <App startup={{
    version: '2.0.0', view: 'what-to-hide', search: null, locale: null, theme: null,
    help_topic: null, measure_scrub: false, measure_scrub_once: false,
    measure_library_scroll: null, measure_job: null, first_run: false, native_updates: false,
    native_uninstall_choice: false, upgrade_recovery_log: null, regeneration: null,
    shell_crash_folder: null, open: null, open_error: null,
  }} /> );
  await checkEdits();
  const tile = host.querySelector<HTMLElement>( `.hide-tile[data-label="${label}"]` )!;
  const editor = () => host.querySelector<HTMLElement>( '.hide-customize' )!;
  const customize = () => {
    editor().scrollIntoView = vi.fn();
    return click( button( tile, 'Customize appearance' ) );
  };
  const manager = () => host.querySelector<HTMLElement>( '.stickers-view' )!;
  const scale = () => Array.from( editor().querySelectorAll( 'label' ) ).find( item => item.textContent === 'Sticker scale' )?.control as HTMLInputElement;
  const returnToPart = () => button( manager(), 'Back to Male face' );
  const refresh = () => act( () => { window.dispatchEvent( new Event( 'focus' ) ); } );
  return { ...fixture, host, tile, editor, customize, manager, scale, returnToPart, refresh, preview, list, setRows, open, pick, write, tag, untag, close };
}

test( 'sticker count stays in view with Look on growth and with Manage after returning', async () => {
  const { host, tile, returnToPart } = await desktop( { [ normalPath ]: schema.presets!.find( row => row.id === 'blur' )!.style } );
  const scroll = host.querySelector<HTMLElement>( '.hide-scroll' )!;
  const look = tile.querySelector( 'select' )!;
  const manage = () => button( tile, 'Manage stickers' );
  const count = () => Array.from( tile.querySelectorAll( '[role="status"]' ) ).find(
    node => node.textContent === '4 usable stickers tagged for Male face',
  );
  const box = ( top: number, height: number ) => new DOMRect( 10, top - scroll.scrollTop, 160, height );
  let countHeight = 46;
  const originalBounds = HTMLElement.prototype.getBoundingClientRect;
  vi.spyOn( HTMLElement.prototype, 'getBoundingClientRect' ).mockImplementation( function ( this: HTMLElement ) {
    if ( this === scroll ) { return new DOMRect( 0, 0, 720, 240 ); }
    if ( this === look || this === look.closest( 'label' ) ) { return box( 175, 30 ); }
    if ( this === count() ) { return box( 222, countHeight ); }
    if ( this === manage() ) { return box( count() ? 275 : 205, 25 ); }
    return originalBounds.call( this );
  } );
  const visible = ( node: Element ) => {
    const bounds = node.getBoundingClientRect();
    return bounds.top >= 0 && bounds.bottom <= 240;
  };
  await act( () => { look.focus(); vi.advanceTimersToNextFrame(); } );
  expect( visible( look ) ).toBe( true );
  await change( look, 'stickers' );
  await checkEdits();
  expect( document.activeElement ).toBe( look );
  expect( visible( count()! ) ).toBe( true );
  expect( visible( look ) ).toBe( true );
  const opener = manage();
  const reveal = vi.fn( () => { scroll.scrollTop = 90; } );
  opener.scrollIntoView = reveal;
  await act( () => { opener.focus(); vi.advanceTimersToNextFrame(); } );
  expect( visible( opener ) && visible( count()! ) ).toBe( true );
  await click( opener );
  scroll.scrollTop = 0;
  await click( returnToPart() );
  await checkEdits();
  expect( document.activeElement ).toBe( opener );
  expect( visible( opener ) && visible( count()! ) ).toBe( true );

  reveal.mockClear();
  await act( () => {
    opener.blur();
    scroll.scrollTop = 0;
    countHeight = 250;
    opener.focus();
    vi.advanceTimersToNextFrame();
  } );
  expect( document.activeElement ).toBe( opener );
  expect( reveal ).toHaveBeenCalled();
  expect( visible( opener ) ).toBe( true );
} );

test( 'eligible samples and full count follow list eligibility while pending reverse edits survive management and restart', async () => {
  const view = await desktop( { 'reverse.enabled': true, 'reverse.censor.labels': [ label ], [ reversePath ]: { type: 'sticker', scale: 1.2 } } );
  const { tile, host, editor, manager, scale, preview, returnToPart, customize, setRows, open, pick, write, untag, set, close } = view;
  expect( tile.querySelector( 'select' )?.value ).toBe( 'stickers' );
  expect( tile.textContent ).toContain( '4 usable stickers tagged for Male face' );
  expect( Array.from( tile.querySelectorAll( '.tagged-sticker-samples img' ), img => img.getAttribute( 'alt' ) ) )
    .toEqual( records.slice( 0, 3 ).map( row => row.name ) );
  expect( open ).toHaveBeenCalledTimes( 3 );
  await customize();
  await change( scale(), '1.5' );
  await click( tile.querySelector<HTMLInputElement>( '[name="trigger"]' )! );
  await checkEdits();
  const opener = button( editor(), 'Manage stickers' );
  await act( () => { opener.focus(); } );
  await click( opener );
  expect( document.activeElement ).toBe( returnToPart() );
  expect( host.querySelector( '.hide-view' )?.hasAttribute( 'inert' ) ).toBe( true );
  expect( manager().textContent ).toContain( 'The stored copy is missing or changed' );
  await send( 'close-requested', {} );
  const dialog = host.querySelector<HTMLDialogElement>( 'dialog[open]' )!;
  expect( dialog ).not.toBeNull();
  expect( close ).not.toHaveBeenCalled();
  await click( button( dialog, 'Stay' ) );
  await click( button( host.querySelector( 'nav' )!, 'Library' ) );
  await click( button( host.querySelector( 'dialog[open]' )!, 'Stay' ) );
  await click( button( manager(), 'Import stickers' ) );
  expect( pick ).toHaveBeenCalledOnce();
  await click( button( manager(), 'Copy to library' ) );
  expect( write ).toHaveBeenCalledExactlyOnceWith( { name: 'stickers.import', data: { path: '/scratch/source.png', move: false } } );
  const tags = manager().querySelector<HTMLInputElement>( 'input[type="checkbox"]' )!;
  const unavailable = records.map( row => ( { ...row, eligible: false } ) );
  setRows( unavailable );
  await click( tags );
  expect( untag ).toHaveBeenCalledWith( { name: 'stickers.untag', data: { hash: '0', label } } );
  await click( returnToPart() );
  expect( document.activeElement ).toBe( opener );
  await checkEdits();
  expect( tile.textContent ).toContain( '0 usable stickers tagged for Male face' );
  expect( tile.textContent ).toContain( 'fallback black bar' );
  expect( tile.querySelector( '.tagged-sticker-samples img' ) ).toBeNull();
  expect( scale().value ).toBe( '1.5' );
  expect( tile.querySelector<HTMLInputElement>( '[name="trigger"]' )?.checked ).toBe( false );
  expect( preview.mock.lastCall?.[ 0 ].data ).toMatchObject( { overrides: {
    [ reversePath ]: { type: 'sticker', scale: 1.5 }, [ triggerPath ]: false,
  } } );
  expect( set.mock.calls.every( ( [ { data } ] ) => data.dry_run ) ).toBe( true );
  await send( 'engine-status', { state: 'ready', pid: 43, version: '2.0.0', protocol: 1 } );
  await checkEdits();
  expect( scale().value ).toBe( '1.5' );
  expect( tile.textContent ).toContain( '0 usable stickers tagged for Male face' );
  const batches = preview.mock.calls.length;
  setRows( records );
  await view.refresh();
  await checkEdits();
  expect( tile.textContent ).toContain( '4 usable stickers tagged for Male face' );
  expect( preview.mock.calls.length ).toBeGreaterThan( batches );
} );

test( 'a selected Blur censor can tag its first sticker, choose the new preset and cancel pending edits', async () => {
  const blur = schema.presets!.find( preset => preset.id === 'blur' )!;
  const pixel = schema.presets!.find( preset => preset.id === 'pixelate' )!;
  const untagged = { ...records[ 0 ]!, labels: [] };
  const view = await desktop( { [ normalPath ]: blur.style }, [ untagged ] );
  const { host, tile, manager, returnToPart, setRows, preview, tag, list } = view;
  const look = tile.querySelector( 'select' )!;
  expect( look.value ).toBe( 'blur' );
  expect( look.querySelector( 'option[value="stickers"]' ) ).toBeNull();
  await change( look, pixel.id );
  await checkEdits();
  const opener = button( tile, 'Manage stickers' );
  await click( opener );
  tag.mockImplementation( () => { setRows( [ { ...untagged, labels: [ label ] } ] ); } );
  await click( manager().querySelector<HTMLInputElement>( 'input[type="checkbox"]' )! );
  expect( tag ).toHaveBeenCalledExactlyOnceWith( { name: 'stickers.tag', data: { hash: untagged.hash, label } } );
  await click( returnToPart() );
  await checkEdits();
  expect( document.activeElement ).toBe( opener );
  expect( look.value ).toBe( pixel.id );
  expect( look.querySelector<HTMLOptionElement>( 'option[value="stickers"]' )?.disabled ).toBe( false );
  await change( look, 'stickers' );
  await checkEdits();
  expect( preview.mock.lastCall?.[ 0 ].data ).toMatchObject( { overrides: { [ normalPath ]: { type: 'sticker' } } } );
  expect( tile.textContent ).toContain( '1 usable sticker tagged for Male face' );
  list.mockRejectedValueOnce( new Error( 'list failed' ) );
  await view.refresh();
  expect( tile.textContent ).toContain( 'Could not check which tagged stickers are usable' );
  expect( tile.textContent ).not.toContain( '0 usable stickers' );
  await click( button( tile, 'Retry' ) );
  expect( tile.textContent ).toContain( '1 usable sticker tagged for Male face' );
  await click( button( host.querySelector( '.hide-pending' )!, 'Discard' ) );
  expect( look.value ).toBe( 'blur' );
  expect( view.local.size ).toBe( 0 );
} );

test.each( [ normalPath, reversePath ] )( 'deliberate conversion removes only the selected sources, and Cancel restores %s', async path => {
  const mixed = [ explicit, other ];
  const view = await desktop( { 'reverse.enabled': path === reversePath, 'reverse.censor.labels': [ label ], [ path ]: mixed } );
  const { tile, editor, customize, manager, returnToPart, scale, set, local, preview } = view;
  expect( tile.querySelector( 'option[value="stickers"]' ) ).toBeNull();
  await customize();
  expect( editor().textContent ).not.toMatch( /Choose sticker (folder|images)|Add image path/u );
  expect( view.pick ).not.toHaveBeenCalled();
  expect( local.size ).toBe( 0 );
  await change( scale(), '1.4' );
  await click( button( editor(), 'Manage stickers' ) );
  expect( manager() ).not.toBeNull();
  await click( returnToPart() );
  await checkEdits();
  expect( preview.mock.lastCall?.[ 0 ].data ).toMatchObject( { overrides: { [ path ]: [ { ...explicit, scale: 1.4 }, other ] } } );
  await click( button( editor(), 'Use tagged stickers' ) );
  await checkEdits();
  const converted = { type: 'sticker', weight: 2, feather: 0.25, scale: 1.4 };
  expect( ( preview.mock.lastCall?.[ 0 ].data as { overrides: object } ).overrides ).toEqual( { [ path ]: [ converted, other ] } );
  await click( button( editor(), 'Cancel' ) );
  await checkEdits();
  expect( button( editor(), 'Use tagged stickers' ) ).toBeDefined();
  expect( ( preview.mock.lastCall?.[ 0 ].data as { overrides: object } ).overrides ?? {} ).toEqual( {} );
  if ( path === reversePath ) {
    const pending = [ { ...explicit, scale: 1.7 }, other ];
    await change( scale(), '1.7' );
    const censor = tile.querySelector<HTMLInputElement>( '[name="censor"]' )!;
    await click( censor );
    await checkEdits();
    expect( preview.mock.lastCall?.[ 0 ].data ).toMatchObject( { overrides: {
      'reverse.censor.inactive.face_masc': { censor_style: pending },
    } } );
    await click( censor );
    await checkEdits();
    expect( preview.mock.lastCall?.[ 0 ].data ).toMatchObject( { overrides: { [ reversePath ]: pending } } );
  }
  expect( set.mock.calls.every( ( [ { data } ] ) => data.dry_run ) ).toBe( true );
} );
