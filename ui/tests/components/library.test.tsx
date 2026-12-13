import { mockWindows } from '@tauri-apps/api/mocks';
import { act } from 'react';
import { expect, test, vi } from 'vitest';
import type { Item, JobRow } from '../../src/library/api';
import { button, click } from './editing-controls';
import { ipc, render, send } from './harness';

test( 'a late clear thumbnail cannot replace the blurred frame after pointer departure', async () => {
  const blur = { mime: 'image/png', data: 'Ymx1cg==' };
  const clear = { mime: 'image/jpeg', data: 'Y2xlYXI=' };
  let finish!: ( image: typeof clear ) => void;
  const thumb = vi.fn( ( { data } ) => ( data as { reveal: boolean } ).reveal
    ? new Promise<typeof clear>( resolve => { finish = resolve; } ) : blur );
  ipc( { 'engine_request/catalog.thumbnail': thumb } );
  const { Thumb } = await import( '../../src/library/Thumb' );
  const host = await render( <Thumb item="item" name="fixture.mp4" version={0} /> );
  const button = host.querySelector( 'button' )!;
  const shown = () => button.querySelector( 'img' )?.src;
  const enter = () => act( () => { button.dispatchEvent( new Event( 'pointerover', { bubbles: true } ) ); } );
  const leave = () => act( () => { button.dispatchEvent( new Event( 'pointerout', { bubbles: true } ) ); } );
  const resolve = () => act( () => { finish( clear ); } );

  expect( shown() ).toBe( 'data:image/png;base64,Ymx1cg==' );
  await enter();
  await resolve();
  expect( shown() ).toBe( 'data:image/jpeg;base64,Y2xlYXI=' );
  expect( button.getAttribute( 'aria-pressed' ) ).toBe( 'true' );
  await leave();
  expect( shown() ).toBe( 'data:image/png;base64,Ymx1cg==' );

  await enter();
  await leave();
  await resolve();
  expect( shown() ).toBe( 'data:image/png;base64,Ymx1cg==' );
  expect( button.getAttribute( 'aria-pressed' ) ).toBe( 'false' );
  expect( thumb ).toHaveBeenCalledTimes( 3 );
} );

test( 'the Library can scan with Watched folders closed and reports a rejected request', async () => {
  const rescan = vi.fn()
    .mockRejectedValueOnce( { code: 'engine.stopping', params: {} } )
    .mockResolvedValueOnce( undefined );
  ipc( {
    engine_status: () => ( { state: 'ready', version: '1.2.3', pid: 42, protocol: 1 } ),
    'engine_request/catalog.list': () => ( { items: [], total: 0, pending: 0 } ),
    'engine_request/catalog.rescan': rescan,
    'engine_request/config.get': () => ( { settings: [] } ),
    'engine_request/config.schema': () => ( { settings: [], screens: [] } ),
    'engine_request/job.list': () => ( { jobs: [] } ),
    ui_log: vi.fn(),
  } );
  mockWindows( 'main' );
  const { LibraryView } = await import( '../../src/library/LibraryView' );
  const host = await render( <LibraryView onPlay={vi.fn()} onHelp={vi.fn()} refreshMs={null} /> );
  expect( button( host, 'Watched folders' ).getAttribute( 'aria-expanded' ) ).toBe( 'false' );
  const scan = button( host, 'Look for changes now' );

  await click( scan );
  expect( rescan ).toHaveBeenCalledExactlyOnceWith( { name: 'catalog.rescan', data: {} } );
  expect( host.querySelector( '[role="alert"]' )?.textContent ).toContain( 'The engine is shutting down.' );

  await click( scan );
  expect( rescan ).toHaveBeenCalledTimes( 2 );
  expect( host.querySelector( '[role="alert"]' ) ).toBeNull();
} );

test( 'the estimate refreshes on probe completion and the new look offers a bounded preview', async () => {
  let measured = false;
  const estimate = vi.fn( () => measured
    ? { seconds: 12, basis: 'probe', look_seen: false }
    : { seconds: null, probing: true, look_seen: false } );
  const submit = vi.fn();
  ipc( {
    engine_status: () => ( { state: 'ready', pid: 42 } ),
    'engine_request/catalog.get': () => ( {
      kind: 'video',
      locations: [ { path: '/missing.mp4', availability: 'missing' }, { path: '/fixture.mp4', availability: 'present' } ],
    } ),
    'engine_request/job.estimate': estimate,
    'engine_request/job.submit': submit,
    'engine_request/job.list': () => ( { jobs: [] } ),
    ui_log: vi.fn(),
  } );
  const submitted = vi.fn();
  const { RunBar } = await import( '../../src/library/RunBar' );
  const host = await render( <RunBar items={[ 'item' ]} onSubmitted={submitted} /> );
  expect( host.textContent ).toContain( 'Measuring this computer' );
  measured = true;
  await send( 'engine-event', { name: 'job.probed', data: {} } );
  expect( host.textContent ).toContain( 'measured on this computer just now' );
  expect( host.querySelector( '.run-nudge' )?.textContent ).toContain( '20-second preview' );
  const preview = Array.from( host.querySelectorAll( 'button' ) ).find( button => button.textContent === 'Preview 20 s' )!;
  await act( () => { preview.click(); } );
  expect( submit ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
    data: { files: [ '/fixture.mp4' ], overrides: { preview_mode_enabled: true, preview_max_seconds: 20 } },
  } ) );
  expect( submitted ).toHaveBeenCalledOnce();
} );

function job( name: string, state: JobRow['state'], position: number | null, preview = false ): JobRow {
  return {
    job: name, files: [ `/${name}.mp4` ], position, state,
    overrides: preview ? { preview_mode_enabled: true } : {},
    counts: { total: 1, processed: 0, skipped: 0, failed: 0 },
  };
}

test( 'Up targets the waiting position and a finished preview plays the path reported by the engine', async () => {
  const full = job( 'full', 'running', 0 );
  const next = job( 'next', 'queued', 1 );
  const preview = job( 'preview', 'queued', 2, true );
  let jobs = [ full, next, preview ];
  const move = vi.fn( () => { jobs = [ full, { ...preview, position: 1 }, { ...next, position: 2 } ]; } );
  ipc( {
    engine_status: () => ( { state: 'ready', pid: 42 } ),
    'engine_request/job.list': () => ( { jobs } ),
    'engine_request/job.move': move,
  } );
  const play = vi.fn();
  const { QueuePanel } = await import( '../../src/library/QueuePanel' );
  const host = await render( <QueuePanel onPlay={play} /> );
  const order = () => Array.from( host.querySelectorAll( '.queue-list .queue-name' ), element => element.textContent );
  expect( order() ).toEqual( [ 'full.mp4', 'next.mp4', 'preview.mp4' ] );
  await act( () => { host.querySelector<HTMLButtonElement>( '[aria-label="Move preview.mp4 up"]' )!.click(); } );
  expect( move ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { job: 'preview', position: 1 } } ) );
  expect( order() ).toEqual( [ 'full.mp4', 'preview.mp4', 'next.mp4' ] );

  jobs = [ job( 'preview', 'completed', null, true ), { ...next, state: 'cancelled', position: null } ];
  await send( 'engine-event', { name: 'job.file', data: { job: 'preview', output: '/output/keyed.mp4' } } );
  const finished = host.querySelector<HTMLDetailsElement>( '.queue-ended' )!;
  expect( finished.textContent ).toContain( 'next.mp4Cancelled' );
  const button = finished.querySelector( 'button' )!;
  expect( button.textContent ).toBe( 'Play preview' );
  await act( () => { button.click(); } );
  expect( play ).toHaveBeenCalledExactlyOnceWith( '/output/keyed.mp4' );
} );

test( 'dragging draws the preceding strip tile and releases to the precise media position', async () => {
  vi.useFakeTimers();
  const drawImage = vi.fn();
  vi.spyOn( HTMLCanvasElement.prototype, 'getContext' ).mockReturnValue(
    { drawImage } as unknown as CanvasRenderingContext2D );
  vi.stubGlobal( 'Image', class {
    onload?: () => void;
    set src( _url: string ) { this.onload?.(); }
  } );
  const restoreFrameCallback = Object.getOwnPropertyDescriptor( HTMLVideoElement.prototype, 'requestVideoFrameCallback' );
  Object.defineProperty( HTMLVideoElement.prototype, 'requestVideoFrameCallback', {
    configurable: true, value: vi.fn( () => 1 ),
  } );
  ipc( {
    'engine_request/catalog.strip': () => ( {
      ready: true, image: '/strip.jpg', frames: [ 0, 2, 4 ],
      tile: { width: 160, height: 90 }, columns: 2,
    } ),
    strip_image: () => 'file:///strip.jpg',
    'engine_request/feedback.list': () => ( { result: null, labels: [], records: [] } ),
    ui_log: vi.fn(),
  } );

  try {
    const { Player } = await import( '../../src/components/Player' );
    const host = await render( <Player
      openAtStart={{ path: '/fixture.mp4', name: 'fixture.mp4', file_url: 'file:///fixture.mp4' }}
      openError={null} request={null}
    /> );
    const video = host.querySelector( 'video' )!;
    const track = host.querySelector<HTMLInputElement>( 'input[type="range"]' )!;
    const canvas = host.querySelector( 'canvas' )!;
    Object.defineProperty( video, 'duration', { value: 6 } );
    await act( () => { video.dispatchEvent( new Event( 'loadedmetadata' ) ); } );
    await act( () => { track.dispatchEvent( new Event( 'pointerdown', { bubbles: true } ) ); } );
    await act( () => {
      // Use the native setter to simulate input without updating React's value tracker.
      Object.getOwnPropertyDescriptor( HTMLInputElement.prototype, 'value' )!.set!.call( track, '2.75' );
      track.dispatchEvent( new Event( 'input', { bubbles: true } ) );
    } );
    expect( canvas.hidden ).toBe( false );
    expect( drawImage ).toHaveBeenCalledExactlyOnceWith(
      expect.anything(), 160, 0, 160, 90, 0, 0, 160, 90 );
    expect( video.currentTime ).toBe( 0 );
    await act( () => { track.dispatchEvent( new Event( 'pointerup', { bubbles: true } ) ); } );
    expect( video.currentTime ).toBe( 2.75 );
    expect( canvas.hidden ).toBe( false );
    await act( () => { video.dispatchEvent( new Event( 'seeked' ) ); } );
    expect( canvas.hidden ).toBe( true );
  } finally {
    if ( restoreFrameCallback === undefined ) {
      Reflect.deleteProperty( HTMLVideoElement.prototype, 'requestVideoFrameCallback' );
    } else {
      Object.defineProperty( HTMLVideoElement.prototype, 'requestVideoFrameCallback', restoreFrameCallback );
    }
  }
} );

test( 'the library asks for size order and combines status with the selected hidden part', async () => {
  const item = ( name: string, size: number, status: Item['status'], censors: Item['censors'] ): Item => ( {
    item: name, name, size, status, kind: 'video', censors, availability: 'present', copies: 1, pin: null,
    type: { profile: null, params: {}, rule: null, when: 'declared' },
    outputs: censors.length, outputs_missing: 0, added_at: 0,
  } );
  const small = item( 'small.mp4', 1, 'new', [] );
  const medium = item( 'medium.mp4', 2, 'done', [ { label: 'exposed_vulva', looks: [ 'blur' ] } ] );
  const large = item( 'large.mp4', 3, 'done', [ { label: 'exposed_breast', looks: [ 'blur' ] } ] );
  const base = { descending: true, offset: 0, limit: 100 };
  const pages = [
    [ { ...base, sort: 'added_at', filter: {} }, [ small, large, medium ] ],
    [ { ...base, sort: 'size', filter: {} }, [ large, medium, small ] ],
    [ { ...base, sort: 'size', filter: { status: [ 'done' ] } }, [ large, medium ] ],
    [ { ...base, sort: 'size', filter: { status: [ 'done' ], censored: { labels: [ 'exposed_breast' ] } } }, [ large ] ],
  ] as const;
  let step = 0;
  const list = vi.fn( () => {
    const items = pages[ step ]![ 1 ];
    return { items, total: items.length, pending: 0, reclaimable_bytes: 0 };
  } );
  ipc( {
    engine_status: () => ( { state: 'ready', version: '1.2.3', pid: 42, protocol: 1 } ),
    'engine_request/catalog.list': list,
    'engine_request/catalog.thumbnail': () => ( { mime: 'image/png', data: 'Ymx1cg==' } ),
    'engine_request/config.get': () => ( { settings: [] } ),
    'engine_request/config.schema': () => ( { settings: [], screens: [] } ),
    'engine_request/job.list': () => ( { jobs: [] } ),
    ui_log: vi.fn(),
  } );
  mockWindows( 'main' );
  const { LibraryView } = await import( '../../src/library/LibraryView' );
  const host = await render( <LibraryView onPlay={vi.fn()} onHelp={vi.fn()} refreshMs={null} /> );
  const select = async ( label: string, value: string ) => {
    const control = Array.from( host.querySelectorAll( '.library-filters label' ) )
      .find( node => node.querySelector( 'span' )?.textContent === label )?.querySelector( 'select' );
    expect( control ).toBeDefined();
    step += 1;
    await act( () => {
      control!.value = value;
      control!.dispatchEvent( new Event( 'change', { bubbles: true } ) );
    } );
    expect( control!.value ).toBe( value );
  };
  const checkPage = () => {
    expect( list ).toHaveBeenLastCalledWith( expect.objectContaining( { data: pages[ step ]![ 0 ] } ) );
    expect( Array.from( host.querySelectorAll( 'tbody .link' ), node => node.textContent ) )
      .toEqual( pages[ step ]![ 1 ].map( row => row.name ) );
  };
  checkPage();
  await select( 'Sort by', 'size' );
  checkPage();
  await select( 'Status', 'done' );
  checkPage();
  await select( 'Hidden part', 'exposed_breast' );
  checkPage();
} );
