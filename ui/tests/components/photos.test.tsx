import { mockWindows } from '@tauri-apps/api/mocks';
import { act, useState } from 'react';
import { expect, onTestFinished, test, vi } from 'vitest';
import type { ItemDetail, ListPage, OutputFile } from '../../src/library/api';
import type { LibraryPhotoSession } from '../../src/library/photos';
import type { PlayableVideo } from '../../src/shell';
import { button, change, click } from './editing-controls';
import { ipc as mockIpc, render } from './harness';
import { settingsFixture } from './settings-fixture';

function ipc( handlers: Parameters<typeof mockIpc>[0] ) {
  mockIpc( { ui_log: vi.fn(), ...handlers } );
}

function output( path: string, present = true ): OutputFile {
  return { path, present, detection_key: 'detect', censor_key: path, encode_key: null };
}

function detail( name: string, outputs = [ output( `/censored-${name}.png` ) ] ): ItemDetail {
  return {
    item: name, name: `${name}.png`, kind: 'photo', status: 'done', availability: 'present',
    copies: 0, size: 10, pin: null, censors: [], added_at: 0,
    outputs: outputs.filter( file => file.present ).length, outputs_missing: outputs.filter( file => !file.present ).length,
    type: { profile: null, params: {}, when: 'declared', rule: null },
    locations: [ { path: `/${name}.png`, folder: null, availability: 'present' } ],
    output_files: outputs, history: [],
  };
}

function page( items: ListPage['items'], total = items.length ): ListPage {
  return { items, total, pending: 0, reclaimable_bytes: 0 };
}

function file( path: string ): PlayableVideo {
  return { path, name: path.slice( 1 ), file_url: `file://${path}` };
}

function deferred<T>() {
  let resolve!: ( value: T ) => void;
  const promise = new Promise<T>( done => { resolve = done; } );
  return { promise, resolve };
}

const keys = { detection: 'detect', censor: 'censor', encode: null };
const marks = { result: { kind: 'photo', item: 'start', keys, preview: false, offset: 0 }, records: [], labels: [] };

async function key( name: string, target: Element = document.activeElement!, init: KeyboardEventInit = {} ) {
  await act( () => { target.dispatchEvent( new KeyboardEvent( 'keydown', { key: name, bubbles: true, cancelable: true, ...init } ) ); } );
}

function image( host: ParentNode ) { return host.querySelector<HTMLImageElement>( 'img.photo' ); }

function versionControl( host: ParentNode ): HTMLSelectElement {
  const control = Array.from( host.querySelectorAll( 'select' ) ).find( select =>
    Array.from( select.labels ?? [] ).some( label => label.querySelector( 'span' )?.textContent === 'Result version' ) );
  expect( control, 'Result version combobox' ).toBeDefined();
  return control!;
}

function descriptionParts( control: HTMLElement ) {
  return control.getAttribute( 'aria-describedby' )?.split( /\s+/ )
    .map( id => document.getElementById( id )?.textContent );
}

async function imageEvent( host: ParentNode, name: 'load' | 'error' ) {
  expect( image( host ) ).not.toBeNull();
  await act( () => { image( host )!.dispatchEvent( new Event( name ) ); } );
}

async function viewer( session: LibraryPhotoSession ) {
  const { LibraryPhotoViewer } = await import( '../../src/components/PhotoViewer' );
  function Fixture() {
    const [ shown, setShown ] = useState( true );
    return shown ? <LibraryPhotoViewer session={session} onClose={() => { setShown( false ); }} /> : null;
  }
  return await render( <Fixture /> );
}

test( 'Library photo arrows follow pages in order and skip videos and absent results without opening sources', async () => {
  const start = detail( 'start' );
  const video = { ...detail( 'video' ), kind: 'video' as const };
  const stale = detail( 'stale' );
  const forgotten = detail( 'forgotten' );
  const next = detail( 'next', [ output( '/deleted.png', false ), output( '/next-render.png' ), output( '/second-render.png' ) ] );
  const end = detail( 'end' );
  const get = vi.fn( ( { data } ) => {
    switch ( ( data as { item: string } ).item ) {
      case 'start': return start;
      case 'next': return { ...next, locations: [] };
      case 'end': return end;
      case 'forgotten': throw { code: 'catalog.no_such_item', params: {} };
      case 'stale': return detail( 'stale', [] );
      default: throw new Error( 'Unexpected photo detail request' );
    }
  } );
  const open = vi.fn( ( { path } ) => file( String( path ) ) );
  const fetchPage = vi.fn().mockResolvedValueOnce( page( [ start, stale, forgotten, next ], 7 ) )
    .mockResolvedValueOnce( page( [ end ], 7 ) );
  ipc( { open_video: open, 'engine_request/catalog.get': get } );
  const host = await viewer( {
    selection: { detail: start, path: '/start.png', original: true }, items: [ video, start ], total: 7, fetchPage,
  } );
  expect( image( host )?.alt ).toBe( 'Original photo: start.png' );
  expect( document.activeElement ).toBe( button( host, 'Close photo' ) );
  expect( button( host, 'Previous photo' ).getAttribute( 'aria-disabled' ) ).toBe( 'true' );
  await key( 'ArrowRight', document.activeElement!, { altKey: true } );
  expect( fetchPage ).not.toHaveBeenCalled();
  await key( 'ArrowRight' );
  expect( image( host )?.alt ).toBe( 'Photo: next-render.png' );
  expect( host.textContent ).not.toContain( 'Show original' );
  expect( document.activeElement ).toBe( button( host, 'Next photo' ) );
  await key( 'ArrowRight' );
  expect( image( host )?.alt ).toBe( 'Photo: censored-end.png' );
  expect( button( host, 'Next photo' ).getAttribute( 'aria-disabled' ) ).toBe( 'true' );
  await click( button( host, 'Previous photo' ) );
  await key( 'ArrowLeft' );
  expect( image( host )?.alt ).toBe( 'Photo: censored-start.png' );
  expect( fetchPage.mock.calls ).toEqual( [ [ 2 ], [ 6 ] ] );
  expect( open.mock.calls.map( ( [ args ] ) => args.path ) ).toEqual( [
    '/start.png', '/next-render.png', '/censored-end.png', '/next-render.png', '/censored-start.png',
  ] );
} );

test( 'comparison marks only a successfully loaded selected render and scopes arrow keys away from feedback', async () => {
  const start = detail( 'start', [ output( '/first.png' ), output( '/second.png' ) ] );
  const fetchPage = vi.fn( () => Promise.resolve( page( [] ) ) );
  const open = vi.fn( ( { path } ) => file( String( path ) ) );
  const list = vi.fn( () => marks );
  const add = vi.fn( () => ( {
    id: 1, time: null, at_seconds: null, verdict: 'missed', label: null, keys, preview: false, created_at: 0,
  } ) );
  ipc( { open_video: open, 'engine_request/feedback.list': list, 'engine_request/feedback.add': add } );
  const host = await viewer( {
    selection: { detail: start, path: '/second.png', original: false }, items: [ start ], total: 2, fetchPage,
  } );
  expect( open ).toHaveBeenCalledExactlyOnceWith( { path: '/second.png' } );
  expect( list ).not.toHaveBeenCalled();
  await imageEvent( host, 'load' );
  const opener = button( host, 'Missed something' );
  await click( opener );
  expect( document.activeElement ).toBe( button( host, 'Not sure' ) );
  await key( 'ArrowRight' );
  expect( fetchPage ).not.toHaveBeenCalled();
  await key( 'Escape' );
  expect( document.activeElement ).toBe( opener );
  await click( button( host, 'Show original' ) );
  await imageEvent( host, 'load' );
  expect( host.querySelector( '.feedback' ) ).toBeNull();
  await click( button( host, 'Show censored' ) );
  expect( image( host )?.src ).toBe( 'file:///second.png' );
  expect( host.querySelector( '.feedback' ) ).toBeNull();
  await imageEvent( host, 'error' );
  expect( host.querySelector( '[role="alert"]' )?.textContent ).toContain( 'This photo could not be shown' );
  expect( host.querySelector( '.feedback' ) ).toBeNull();
  expect( list ).toHaveBeenCalledOnce();

  await click( button( host, 'Show original' ) );
  await click( button( host, 'Show censored' ) );
  await imageEvent( host, 'load' );
  await click( button( host, 'Missed something' ) );
  await click( button( host, 'Not sure' ) );
  expect( add ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
    data: { path: '/second.png', time: null, verdict: 'missed', label: null },
  } ) );
  expect( list.mock.calls ).toHaveLength( 2 );
} );

test( 'choosing a version keeps the current photo, its comparison and exact-result feedback', async () => {
  const first = '/newer/start.png';
  const missing = '/missing/start.png';
  const older = '/older/start.png';
  const start = detail( 'start', [ output( first ), output( missing, false ), output( older ) ] );
  const next = detail( 'next' );
  const pending = deferred<PlayableVideo>();
  const open = vi.fn( ( { path } ) => Promise.resolve( file( String( path ) ) ) )
    .mockResolvedValueOnce( file( older ) ).mockReturnValueOnce( pending.promise );
  const get = vi.fn( () => next );
  const list = vi.fn( () => marks );
  const add = vi.fn( () => ( {
    id: 1, time: null, at_seconds: null, verdict: 'missed', label: null, keys, preview: false, created_at: 0,
  } ) );
  ipc( { open_video: open, 'engine_request/catalog.get': get, 'engine_request/feedback.list': list,
    'engine_request/feedback.add': add } );
  const host = await viewer( {
    selection: { detail: start, path: older, original: false }, items: [ start, next ], total: 2, fetchPage: vi.fn(),
  } );
  const control = versionControl( host );
  expect( Array.from( control.options, option => [ option.value, option.text ] ) ).toEqual( [
    [ first, 'Version 1' ], [ older, 'Version 3' ],
  ] );
  expect( control.value ).toBe( older );
  expect( open ).toHaveBeenCalledExactlyOnceWith( { path: older } );
  await imageEvent( host, 'load' );
  const previousImage = image( host )!;
  expect( list ).toHaveBeenLastCalledWith( expect.objectContaining( { data: { path: older } } ) );
  control.focus();
  await key( 'ArrowLeft' );
  await key( 'ArrowRight' );
  expect( document.activeElement ).toBe( control );
  expect( get ).not.toHaveBeenCalled();
  await change( control, first );
  expect( document.activeElement ).toBe( control );
  expect( host.querySelector( '.player-file' )?.textContent ).toBe( 'start.png' );
  expect( image( host ) ).toBeNull();
  await act( () => { previousImage.dispatchEvent( new Event( 'load' ) ); } );
  expect( host.querySelector( '.feedback' ) ).toBeNull();
  expect( list ).toHaveBeenCalledOnce();
  await act( () => { pending.resolve( file( first ) ); } );
  expect( image( host )?.src ).toBe( `file://${first}` );
  await click( button( host, 'Show original' ) );
  expect( image( host )?.alt ).toBe( 'Original photo: start.png' );
  expect( control.value ).toBe( first );
  await click( button( host, 'Show censored' ) );
  expect( image( host )?.src ).toBe( `file://${first}` );
  expect( host.querySelector( '.feedback' ) ).toBeNull();
  await imageEvent( host, 'load' );
  expect( list ).toHaveBeenLastCalledWith( expect.objectContaining( { data: { path: first } } ) );
  await click( button( host, 'Missed something' ) );
  await click( button( host, 'Not sure' ) );
  expect( add ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
    data: { path: first, time: null, verdict: 'missed', label: null },
  } ) );
  await click( button( host, 'Show original' ) );
  await change( control, older );
  expect( image( host )?.src ).toBe( `file://${older}` );
  expect( host.querySelector( '.feedback' ) ).toBeNull();
  await click( button( host, 'Next photo' ) );
  expect( host.querySelector( '.player-file' )?.textContent ).toBe( 'next.png' );
  expect( button( host, 'Next photo' ).getAttribute( 'aria-disabled' ) ).toBe( 'true' );
  expect( host.querySelector( 'select' ) ).toBeNull();
  await click( button( host, 'Next photo' ) );
  expect( get ).toHaveBeenCalledOnce();
  expect( open.mock.calls.map( ( [ args ] ) => args.path ) ).toEqual( [
    older, first, '/start.png', first, '/start.png', older, '/censored-next.png',
  ] );
} );

test( 'rapid version changes discard stale loads and retry the selected result after an error', async () => {
  const first = '/newer/start.png';
  const older = '/older/start.png';
  const start = detail( 'start', [ output( first ), output( older ) ] );
  const slow = deferred<PlayableVideo>();
  const open = vi.fn().mockReturnValueOnce( slow.promise )
    .mockRejectedValueOnce( new Error( 'File unavailable' ) ).mockResolvedValue( file( older ) );
  const list = vi.fn( () => marks );
  ipc( { open_video: open, 'engine_request/feedback.list': list } );
  const host = await viewer( {
    selection: { detail: start, path: first, original: false }, items: [ start ], total: 1, fetchPage: vi.fn(),
  } );
  expect( host.querySelector( '[role="status"]' )?.textContent ).toContain( 'Loading photo' );
  await change( versionControl( host ), older );
  expect( host.querySelector( '[role="alert"]' )?.textContent ).toContain( 'This photo could not be shown' );
  await act( () => { slow.resolve( file( first ) ); } );
  expect( image( host ) ).toBeNull();
  expect( list ).not.toHaveBeenCalled();
  await click( button( host, 'Retry photo' ) );
  expect( image( host )?.src ).toBe( `file://${older}` );
  expect( host.querySelector( '[role="alert"]' ) ).toBeNull();
  expect( document.activeElement ).toBe( host.querySelector( '.player-stage' ) );
  await imageEvent( host, 'error' );
  expect( image( host ) ).toBeNull();
  await click( button( host, 'Retry photo' ) );
  expect( image( host )?.src ).toBe( `file://${older}` );
  expect( list ).not.toHaveBeenCalled();
  await imageEvent( host, 'load' );
  expect( list ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { path: older } } ) );
  expect( open.mock.calls ).toEqual( [ [ { path: first } ], [ { path: older } ], [ { path: older } ], [ { path: older } ] ] );
} );

test( 'an inaccessible censored file surfaces an error and never falls back to its original', async () => {
  const row = detail( 'broken' );
  const open = vi.fn().mockRejectedValueOnce( new Error( 'Missing file' ) )
    .mockResolvedValueOnce( file( '/broken.png' ) );
  ipc( { open_video: open } );
  const host = await viewer( {
    selection: { detail: row, path: '/censored-broken.png', original: false }, items: [ row ], total: 1,
    fetchPage: vi.fn(),
  } );
  expect( host.querySelector( '[role="alert"]' )?.textContent ).toContain( 'This photo could not be shown' );
  expect( image( host ) ).toBeNull();
  expect( open ).toHaveBeenCalledExactlyOnceWith( { path: '/censored-broken.png' } );
  await click( button( host, 'Show original' ) );
  expect( image( host )?.alt ).toBe( 'Original photo: broken.png' );
} );

test( 'a slow original reply cannot replace the censored side the user returned to', async () => {
  const row = detail( 'start' );
  const slow = deferred<PlayableVideo>();
  ipc( { open_video: ( { path } ) => path === '/start.png' ? slow.promise : file( String( path ) ) } );
  const host = await viewer( {
    selection: { detail: row, path: '/censored-start.png', original: false }, items: [ row ], total: 1,
    fetchPage: vi.fn(),
  } );
  await click( button( host, 'Show original' ) );
  expect( image( host ) ).toBeNull();
  await click( button( host, 'Show censored' ) );
  await act( () => { slow.resolve( file( '/start.png' ) ); } );
  expect( image( host )?.src ).toBe( 'file:///censored-start.png' );
} );

test( 'a paging failure is retryable and closing discards an in-flight page', async () => {
  const row = detail( 'start' );
  const next = detail( 'next' );
  const slow = deferred<ListPage>();
  const fetchPage = vi.fn().mockRejectedValueOnce( new Error( 'Catalog busy' ) ).mockReturnValueOnce( slow.promise );
  const get = vi.fn( () => next );
  const open = vi.fn( ( { path } ) => file( String( path ) ) );
  ipc( { open_video: open, 'engine_request/catalog.get': get } );
  const host = await viewer( {
    selection: { detail: row, path: '/censored-start.png', original: false }, items: [ row ], total: 2, fetchPage,
  } );
  const forward = button( host, 'Next photo' );
  await click( forward );
  expect( host.querySelector( '[role="alert"]' )?.textContent ).toContain( 'Could not load the neighboring photos' );
  expect( image( host )?.src ).toBe( 'file:///censored-start.png' );
  await click( forward );
  expect( forward.getAttribute( 'aria-disabled' ) ).toBe( 'true' );
  await key( 'ArrowRight' );
  expect( fetchPage ).toHaveBeenCalledTimes( 2 );
  await click( button( host, 'Close photo' ) );
  await act( () => { slow.resolve( page( [ next ], 2 ) ); } );
  expect( host.textContent ).toBe( '' );
  expect( get ).not.toHaveBeenCalled();
  expect( open ).toHaveBeenCalledOnce();
} );

test( 'the Library passes its filter and sort through the next page and Close restores its drawer, selection, focus and scroll', async () => {
  const prototype = HTMLDialogElement.prototype;
  const dialogMethods = Object.getOwnPropertyDescriptors( prototype );
  Object.defineProperties( prototype, {
    showModal: { configurable: true, value( this: HTMLDialogElement ) { this.open = true; } },
    close: { configurable: true, value( this: HTMLDialogElement ) { this.open = false; } },
  } );
  onTestFinished( () => {
    for ( const method of [ 'showModal', 'close' ] ) {
      const original = dialogMethods[ method ];
      if ( original === undefined ) { Reflect.deleteProperty( prototype, method ); }
      else { Object.defineProperty( prototype, method, original ); }
    }
  } );
  const start = detail( 'start', [ output( '/censored-start.png' ), output( '/older/start.png' ) ] );
  const next = detail( 'next' );
  const rows = [ ...Array.from( { length: 99 }, ( _, i ) => detail( `older-${String( i )}`, [] ) ), start, next ];
  const fixture = settingsFixture( {} );
  const list = vi.fn( ( { data } ) => {
    const { offset, limit } = data as { offset: number; limit: number };
    return page( rows.slice( offset, offset + limit ), rows.length );
  } );
  const thumbs = vi.fn( () => ( { mime: 'image/png', data: 'YQ==' } ) );
  const open = vi.fn( ( { path } ) => file( String( path ) ) );
  ipc( {
    ...fixture.handlers, 'engine_request/catalog.list': list, 'engine_request/catalog.thumbnail': thumbs,
    'engine_request/catalog.get': ( { data } ) => ( data as { item: string } ).item === next.item ? next : start,
    'engine_request/config.pending': () => ( { pending: [] } ), 'engine_request/job.list': () => ( { jobs: [] } ),
    'engine_request/governor.get': () => ( { active: false, history: [] } ),
    'engine_request/job.estimate': () => ( { seconds: 0, files: [], look_seen: true } ),
    ui_ready: vi.fn(), tray_setup: vi.fn(), set_unsaved: vi.fn(), open_video: open,
  } );
  mockWindows( 'main' );
  const { App } = await import( '../../src/App' );
  const host = await render( <App startup={null} /> );
  const { setGuard } = await import( '../../src/unsaved' );
  const filters = Array.from( host.querySelectorAll( '.library-filters select' ) ) as HTMLSelectElement[];
  const status = filters.find( select => select.parentElement?.querySelector( 'span' )?.textContent === 'Status' )!;
  const sort = filters.find( select => select.parentElement?.querySelector( 'span' )?.textContent === 'Sort by' )!;
  await change( status, 'done' );
  await change( sort, 'size' );
  await click( button( host, 'Descending' ) );
  const checkbox = host.querySelector<HTMLInputElement>( 'input[aria-label="Choose start.png"]' )!;
  await click( checkbox );
  await click( button( host, 'start.png' ) );
  const drawer = host.querySelector<HTMLElement>( '.item-drawer' )!;
  const table = host.querySelector<HTMLElement>( '.library-table-wrap' )!;
  const opener = button( drawer, 'View original' );
  table.scrollTop = 90;
  drawer.scrollTop = 40;
  const thumbnailCount = thumbs.mock.calls.length;
  const discard = vi.fn();
  await act( () => { setGuard( {
    count: 1, writing: false, canApply: true, check: { state: 'idle' }, apply: async () => true, discard,
  } ); } );
  await click( opener );
  expect( open ).not.toHaveBeenCalled();
  await click( button( host.querySelector( 'dialog' )!, 'Stay' ) );
  await act( () => { setGuard( null ); } );
  expect( open ).not.toHaveBeenCalled();
  expect( discard ).not.toHaveBeenCalled();

  await click( opener );
  expect( image( host )?.alt ).toBe( 'Original photo: start.png' );
  expect( host.querySelector( '.library' )?.hasAttribute( 'inert' ) ).toBe( true );
  await click( button( host, 'Show censored' ) );
  expect( image( host )?.src ).toBe( 'file:///censored-start.png' );
  await key( 'ArrowRight' );
  expect( image( host )?.src ).toBe( 'file:///censored-next.png' );
  expect( list ).toHaveBeenLastCalledWith( {
    name: 'catalog.list', data: { filter: { status: [ 'done' ] }, sort: 'size', descending: false, offset: 100, limit: 100 },
  } );
  expect( thumbs ).toHaveBeenCalledTimes( thumbnailCount );
  table.scrollTop = 0;
  drawer.scrollTop = 0;
  await click( button( host, 'Close photo' ) );
  expect( checkbox.checked ).toBe( true );
  expect( status.value ).toBe( 'done' );
  expect( sort.value ).toBe( 'size' );
  expect( table.scrollTop ).toBe( 90 );
  expect( drawer.scrollTop ).toBe( 40 );
  expect( document.activeElement ).toBe( opener );
  expect( image( host ) ).toBeNull();
  expect( host.querySelectorAll( '.library tbody tr' ) ).toHaveLength( 100 );
  expect( drawer.querySelector( 'h3' )?.textContent ).toBe( 'start.png' );
  await key( 'ArrowRight' );
  expect( open.mock.calls.map( ( [ args ] ) => args.path ) ).toEqual( [ '/start.png', '/censored-start.png', '/censored-next.png' ] );

  const resultRows = Array.from( drawer.querySelectorAll( '.item-results li' ) );
  const [ newerRow, olderRow ] = resultRows;
  expect( newerRow?.querySelector( '.item-result-name' )?.textContent ).toContain( 'Version 1' );
  expect( olderRow?.querySelector( '.item-result-name' )?.textContent ).toContain( 'Version 2' );
  const newerOpener = button( newerRow!, 'View censored' );
  const olderOpener = button( olderRow!, 'View censored' );
  expect( descriptionParts( newerOpener ) ).toEqual( [ 'Version 1', '/censored-start.png' ] );
  expect( descriptionParts( olderOpener ) ).toEqual( [ 'Version 2', '/older/start.png' ] );
  for ( const action of [ 'Show result in folder', 'Save a copy' ] ) {
    expect( descriptionParts( button( olderRow!, action ) ) ).toEqual( [ '/older/start.png' ] );
  }
  await click( olderOpener );
  expect( image( host )?.src ).toBe( 'file:///older/start.png' );
  expect( versionControl( host ).value ).toBe( '/older/start.png' );
  await change( versionControl( host ), '/censored-start.png' );
  expect( image( host )?.src ).toBe( 'file:///censored-start.png' );
  await click( button( host, 'Close photo' ) );
  expect( document.activeElement ).toBe( olderOpener );
} );

test( 'a delayed video open and a late play event respect the Library photo viewer, then playback works normally', async () => {
  const slow = deferred<PlayableVideo>();
  const videoDetail = {
    ...detail( 'video', [] ), name: 'video.mp4', kind: 'video' as const,
    locations: [ { path: '/video.mp4', folder: null, availability: 'present' as const } ],
  };
  const photo = detail( 'start' );
  const fixture = settingsFixture( {} );
  const frameCallback = Object.getOwnPropertyDescriptor( HTMLVideoElement.prototype, 'requestVideoFrameCallback' );
  Object.defineProperty( HTMLVideoElement.prototype, 'requestVideoFrameCallback', { configurable: true, value: vi.fn() } );
  const pause = vi.spyOn( HTMLMediaElement.prototype, 'pause' ).mockImplementation( () => undefined );
  const play = vi.spyOn( HTMLMediaElement.prototype, 'play' ).mockResolvedValue( undefined );
  ipc( {
    ...fixture.handlers,
    open_video: ( { path } ) => path === '/video.mp4' ? slow.promise : file( String( path ) ),
    'engine_request/catalog.list': () => page( [ videoDetail, photo ] ),
    'engine_request/catalog.get': ( { data } ) => ( data as { item: string } ).item === 'video' ? videoDetail : photo,
    'engine_request/catalog.thumbnail': () => ( { mime: 'image/png', data: 'YQ==' } ),
    'engine_request/config.pending': () => ( { pending: [] } ),
    'engine_request/governor.get': () => ( { active: false, history: [] } ),
    'engine_request/job.list': () => ( { jobs: [] } ),
    'engine_request/catalog.strip': () => ( { ready: false, building: false } ),
    'engine_request/feedback.list': () => ( { result: null, labels: [], records: [] } ),
    ui_ready: vi.fn(), tray_setup: vi.fn(), set_unsaved: vi.fn(),
  } );
  mockWindows( 'main' );
  const { App } = await import( '../../src/App' );
  try {
    const host = await render( <App startup={null} /> );
    const nav = host.querySelector( '.app-nav' )!;
    await click( button( host, 'video.mp4' ) );
    await click( button( host, 'Play original' ) );
    await click( button( nav, 'Library' ) );
    await click( button( host, 'start.png' ) );
    const photoOpener = button( host, 'View censored' );
    expect( descriptionParts( photoOpener ) ).toEqual( [ '/censored-start.png' ] );
    await click( photoOpener );
    expect( image( host )?.src ).toBe( 'file:///censored-start.png' );
    expect( host.querySelector( 'video' ) ).toBeNull();
    await act( () => { slow.resolve( file( '/video.mp4' ) ); } );
    const video = host.querySelector( 'video' )!;
    expect( video.paused ).toBe( true );
    expect( video.autoplay ).toBe( false );
    expect( pause ).not.toHaveBeenCalled();
    await act( () => { video.dispatchEvent( new Event( 'play' ) ); } );
    expect( pause ).toHaveBeenCalledOnce();
    video.currentTime = 4;
    await click( button( nav, 'Player' ) );
    expect( host.querySelector( 'video' ) ).toBe( video );
    expect( video.currentTime ).toBe( 4 );
    expect( video.autoplay ).toBe( false );
    await click( video );
    expect( play ).toHaveBeenCalledOnce();
    await act( () => { video.dispatchEvent( new Event( 'play' ) ); } );
    expect( pause ).toHaveBeenCalledOnce();
    await click( button( nav, 'Library' ) );
    await click( button( host, 'video.mp4' ) );
    await click( button( host, 'Play original' ) );
    expect( host.querySelector( 'video' ) ).not.toBe( video );
    expect( host.querySelector( 'video' )?.autoplay ).toBe( true );
  } finally {
    if ( frameCallback === undefined ) { Reflect.deleteProperty( HTMLVideoElement.prototype, 'requestVideoFrameCallback' ); }
    else { Object.defineProperty( HTMLVideoElement.prototype, 'requestVideoFrameCallback', frameCallback ); }
  }
} );

test( 'the standalone picker keeps its label and Close returns focus without opening the original', async () => {
  const original = detail( 'start' );
  const open = vi.fn( ( { path } ) => file( String( path ) ) );
  ipc( {
    engine_status: () => ( { state: 'starting' } ),
    pick_video: () => file( '/second.png' ), open_video: open,
    'engine_request/feedback.list': () => marks, 'engine_request/catalog.get': () => original,
  } );
  const { Player } = await import( '../../src/components/Player' );
  const host = await render( <Player openAtStart={null} openError={null} request={null} /> );
  const picker = button( host, 'Open media file' );
  await click( picker );
  expect( image( host )?.src ).toBe( 'file:///second.png' );
  expect( open ).not.toHaveBeenCalled();
  expect( button( host, 'Show original' ) ).toBeDefined();
  await key( 'ArrowRight' );
  expect( open ).not.toHaveBeenCalled();
  await click( button( host, 'Close photo' ) );
  expect( image( host ) ).toBeNull();
  expect( document.activeElement ).toBe( picker );
} );
