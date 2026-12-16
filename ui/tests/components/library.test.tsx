import { mockWindows } from '@tauri-apps/api/mocks';
import { act, useState } from 'react';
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

type ScanData = { scan_id: string };
type ScanResult = ScanData & { accepted: boolean };
const scanReady = { state: 'ready', version: '1.2.3', pid: 42, protocol: 1 };
const scanData = ( args: Record<string, unknown> ) => args.data as ScanData;
const acceptedScan = ( args: Record<string, unknown> ) => ( { ...scanData( args ), accepted: true } );
const scanFinished = ( data: ScanData, ok: boolean ) => send( 'engine-event', {
  name: 'catalog.rescan_finished', data: { ...data, ok },
} );

async function renderRescan( rescan: ( args: Record<string, unknown> ) => unknown ) {
  let nextId = 1;
  vi.spyOn( crypto, 'getRandomValues' ).mockImplementation( array => {
    if ( array instanceof Uint32Array ) { array.fill( nextId++ ); }
    return array;
  } );
  const list = vi.fn( () => ( { items: [], total: 0, pending: 0 } ) );
  ipc( {
    engine_status: () => scanReady,
    'engine_request/catalog.list': list,
    'engine_request/catalog.rescan': rescan,
    'engine_request/config.get': () => ( { settings: [] } ),
    'engine_request/config.schema': () => ( { settings: [], screens: [] } ),
    'engine_request/job.list': () => ( { jobs: [] } ),
    ui_log: vi.fn(),
  } );
  mockWindows( 'main' );
  const { LibraryView } = await import( '../../src/library/LibraryView' );
  const host = await render( <LibraryView onPlay={vi.fn()} onHelp={vi.fn()} refreshMs={null} /> );
  return { host, list, scan: button( host, 'Look for changes now' ),
    status: () => host.querySelector( '[role="status"]' )?.textContent,
    alert: () => host.querySelector( '[role="alert"]' )?.textContent };
}

test( 'the Library can scan with Watched folders closed and reports a rejected request', async () => {
  const rescan = vi.fn( acceptedScan ).mockRejectedValueOnce( { code: 'engine.stopping', params: {} } );
  const { host, scan, status, alert } = await renderRescan( rescan );
  expect( button( host, 'Watched folders' ).getAttribute( 'aria-expanded' ) ).toBe( 'false' );
  await click( scan );
  expect( rescan ).toHaveBeenCalledExactlyOnceWith( { name: 'catalog.rescan', data: { scan_id: expect.stringMatching( /^[0-9a-f]{32}$/u ) } } );
  expect( alert() ).toContain( 'The engine is shutting down.' );

  await click( scan );
  expect( rescan ).toHaveBeenCalledTimes( 2 );
  expect( alert() ).toBeUndefined();
  expect( status() ).toBe( 'Checking watched folders…' );
} );

test( 'rescan feedback shares the existing hint row without adding a Library row', async () => {
  const rescan = vi.fn( acceptedScan );
  const { host, scan } = await renderRescan( rescan );
  const library = host.querySelector( '.library' )!;
  const hint = library.querySelector( 'p.library-hint' )!;
  const live = hint.querySelector( 'span[role="status"]' );
  expect( hint.textContent ).toBe( 'Drop videos, photos or folders on the window to add them. Files stay where they are.' );
  expect( live ).not.toBeNull();
  expect( live?.textContent ).toBe( '' );

  const checkRow = () => {
    expect( hint.previousElementSibling?.className ).toBe( 'library-head' );
    expect( hint.nextElementSibling?.className ).toBe( 'library-quick-filters' );
    expect( hint.querySelector( 'span[role="status"]' ) ).toBe( live );
    expect( hint.querySelector( 'p, div, br' ) ).toBeNull();
  };
  checkRow();
  scan.focus();
  await click( scan );
  expect( hint.textContent ).toBe( 'Checking watched folders…' );
  checkRow();
  await scanFinished( scanData( rescan.mock.calls[ 0 ]![ 0 ] ), true );
  expect( hint.textContent ).toBe( 'Finished checking watched folders.' );
  expect( document.activeElement ).toBe( scan );
  checkRow();

  await click( scan );
  await scanFinished( scanData( rescan.mock.calls[ 1 ]![ 0 ] ), false );
  expect( hint.querySelector( 'span[role="alert"]' )?.textContent ).toContain( 'The folder check failed.' );
  expect( document.activeElement ).toBe( scan );
  checkRow();
} );

test( 'only the matching scan finishes pending, with focus and filters preserved', async () => {
  const rescan = vi.fn( acceptedScan );
  const { host, scan, status, list } = await renderRescan( rescan );
  await click( button( host, 'Failed' ) );
  scan.focus();
  await click( scan );
  await click( scan );
  expect( rescan ).toHaveBeenCalledTimes( 1 );
  expect( scan.getAttribute( 'aria-disabled' ) ).toBe( 'true' );
  const request = scanData( rescan.mock.calls[ 0 ]![ 0 ] );
  await send( 'engine-event', { name: 'catalog.changed', data: { all: true, reasons: [ 'scan' ] } } );
  await scanFinished( { scan_id: `${request.scan_id}-other` }, true );
  await send( 'engine-event', { name: 'catalog.rescan_finished', data: { ...request, ok: 'true' } } );
  expect( status() ).toBe( 'Checking watched folders…' );
  const calls = list.mock.calls.length;
  await scanFinished( request, true );
  expect( status() ).toBe( 'Finished checking watched folders.' );
  expect( scan.getAttribute( 'aria-disabled' ) ).toBe( 'false' );
  expect( document.activeElement ).toBe( scan );
  expect( list ).toHaveBeenCalledTimes( calls + 1 );
  expect( list ).toHaveBeenLastCalledWith( expect.objectContaining( { data: expect.objectContaining( { filter: { status: [ 'failed' ] } } ) } ) );
} );

test( 'completion before acknowledgement is retained, including failure followed by a fresh no-op', async () => {
  let reply!: ( result: ScanResult ) => void;
  const rescan = vi.fn( ( _args: Record<string, unknown> ) => new Promise<ScanResult>( resolve => { reply = resolve; } ) );
  const { scan, status, alert } = await renderRescan( rescan );
  await click( scan );
  const first = scanData( rescan.mock.calls[ 0 ]![ 0 ] );
  await scanFinished( first, false );
  expect( status() ).toBe( 'Checking watched folders…' );
  await act( () => { reply( { ...first, accepted: true } ); } );
  expect( alert() ).toContain( 'Check that your watched folders are accessible, then try again.' );
  await click( scan );
  const second = scanData( rescan.mock.calls[ 1 ]![ 0 ] );
  expect( second.scan_id ).not.toBe( first.scan_id );
  await scanFinished( first, false );
  await scanFinished( second, true );
  await act( () => { reply( { ...second, accepted: true } ); } );
  expect( status() ).toBe( 'Finished checking watched folders.' );
  expect( alert() ).toBeUndefined();
} );

test.each( [ false, true ] )( 'relaunch clears an undelivered scan with acknowledgement received %s', async ( acknowledged ) => {
  let lateReply!: ( result: ScanResult ) => void;
  const rescan = vi.fn( ( args: Record<string, unknown> ): ScanResult | Promise<ScanResult> => acceptedScan( args ) );
  if ( !acknowledged ) {
    rescan.mockImplementationOnce( () => new Promise<ScanResult>( resolve => { lateReply = resolve; } ) );
  }
  const { scan, status, alert } = await renderRescan( rescan );
  await click( scan );
  const first = scanData( rescan.mock.calls[ 0 ]![ 0 ] );
  await send( 'engine-status', { state: 'exited', code: 1 } );
  expect( alert() ).toContain( 'Restart it to continue.' );
  expect( status() ).toBe( '' );
  await click( scan );
  expect( rescan ).toHaveBeenCalledTimes( 1 );
  await send( 'engine-status', { ...scanReady, pid: 43 } );
  await click( scan );
  const second = scanData( rescan.mock.calls[ 1 ]![ 0 ] );
  if ( !acknowledged ) { await act( () => { lateReply( { ...first, accepted: true } ); } ); }
  await scanFinished( first, true );
  expect( status() ).toBe( 'Checking watched folders…' );
  await scanFinished( second, true );
  expect( status() ).toBe( 'Finished checking watched folders.' );
} );

test( 'no matching acknowledgement, a full queue and missing completion all allow retries', async () => {
  vi.useFakeTimers();
  const rescan = vi.fn( ( args: Record<string, unknown> ): unknown => acceptedScan( args ) )
    .mockReturnValueOnce( {} )
    .mockImplementationOnce( args => ( { ...scanData( args ), accepted: false } ) );
  const { scan, status, alert } = await renderRescan( rescan );
  await click( scan );
  expect( alert() ).toContain( 'Could not confirm the folder check.' );
  await click( scan );
  expect( alert() ).toContain( 'Too many folder checks are waiting.' );
  await click( scan );
  expect( status() ).toBe( 'Checking watched folders…' );
  await act( () => vi.advanceTimersByTimeAsync( 5 * 60 * 1000 ) );
  expect( alert() ).toContain( 'Could not confirm the folder check.' );
  await click( scan );
  await scanFinished( scanData( rescan.mock.calls[ 3 ]![ 0 ] ), true );
  expect( status() ).toBe( 'Finished checking watched folders.' );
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
  expect( submitted ).toHaveBeenCalledExactlyOnceWith( [ 'item' ] );
} );

test( 'returning to a previous selection still requires fresh paths and discards a late estimate', async () => {
  let lookup!: ( item: { kind: string; locations: { path: string; availability: string }[] } ) => void;
  const olderEstimates: (( estimate: { seconds: number; look_seen: boolean } ) => void)[] = [];
  const found = ( path: string ) => ( { kind: 'video', locations: [ { path, availability: 'present' } ] } );
  const get = vi.fn<() => ReturnType<typeof found> | Promise<ReturnType<typeof found>>>( () => found( '/other.mp4' ) )
    .mockReturnValueOnce( found( '/old.mp4' ) )
    .mockImplementationOnce( () => found( '/other.mp4' ) )
    .mockImplementationOnce( () => new Promise( resolve => { lookup = resolve; } ) );
  const estimate = vi.fn( ( { data } ) => {
    const { files } = data as { files: string[] };
    if ( files[ 0 ] === '/other.mp4' ) { return new Promise( resolve => { olderEstimates.push( resolve ); } ); }
    return { seconds: 12, look_seen: true };
  } );
  const submit = vi.fn();
  ipc( {
    engine_status: () => scanReady,
    'engine_request/catalog.get': get,
    'engine_request/job.estimate': estimate,
    'engine_request/job.submit': submit,
    'engine_request/job.list': () => ( { jobs: [] } ),
    ui_log: vi.fn(),
  } );
  const { RunBar } = await import( '../../src/library/RunBar' );
  function Selection() {
    const [ item, setItem ] = useState( 'first' );
    return <>
      <button type="button" onClick={() => { setItem( item === 'first' ? 'other' : 'first' ); }}>Change selection</button>
      <RunBar items={[ item ]} onSubmitted={vi.fn()} />
    </>;
  }
  const host = await render( <Selection /> );
  const toggle = button( host, 'Change selection' );
  const run = button( host, 'Censor' );
  const preview = button( host, 'Preview 20 s' );
  expect( run.disabled || preview.disabled ).toBe( false );
  await click( toggle );
  await click( toggle );
  expect( run.disabled && preview.disabled ).toBe( true );
  await click( run );
  await click( preview );
  expect( submit ).not.toHaveBeenCalled();
  await act( () => { lookup( found( '/current.mp4' ) ); } );
  expect( olderEstimates ).toHaveLength( 2 );
  await act( () => { olderEstimates.forEach( resolve => { resolve( { seconds: 59, look_seen: false } ); } ); } );
  expect( host.textContent ).not.toContain( '59' );
  expect( estimate.mock.calls.slice( -2 ).map( ( [ request ] ) => ( request.data as { files: string[] } ).files ) )
    .toEqual( [ [ '/current.mp4' ], [ '/current.mp4' ] ] );
  await click( preview );
  expect( submit ).toHaveBeenCalledExactlyOnceWith( { name: 'job.submit', data: {
    files: [ '/current.mp4' ], overrides: { preview_mode_enabled: true, preview_max_seconds: 20 },
  } } );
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
  expect( button.getAttribute( 'aria-label' ) ).toBe( 'Play keyed.mp4' );
  expect( document.getElementById( button.getAttribute( 'aria-describedby' )! )?.textContent ).toBe( 'Play preview' );
  await act( () => { button.click(); } );
  expect( play ).toHaveBeenCalledExactlyOnceWith( '/output/keyed.mp4', button );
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
    engine_status: () => ( { state: 'ready', pid: 42, version: '2.0.0', protocol: 1 } ),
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

test( 'quick filters combine on the wire, reset pagination and ignore an older reply', async () => {
  vi.useFakeTimers();
  const beforeMidnight = new Date( 0 );
  beforeMidnight.setHours( 23, 59, 59, 0 );
  vi.setSystemTime( beforeMidnight );
  const row: Item = {
    item: 'slice', name: 'slice.mp4', kind: 'video', size: 1, status: 'failed', availability: 'missing',
    copies: 0, pin: null, type: { profile: null, params: {}, rule: null, when: 'at_run' },
    censors: [], outputs: 0, outputs_missing: 0, added_at: 0,
  };
  const stale = { ...row, item: 'stale', name: 'stale.mp4' };
  let finish!: ( page: { items: Item[]; total: number; pending: number } ) => void;
  const list = vi.fn( ( { data } ) => {
    const request = data as { filter: { previews?: boolean; done_today?: boolean }; limit: number };
    if ( request.filter.previews && !request.filter.done_today ) {
      return new Promise( resolve => { finish = resolve; } );
    }
    return { items: [ row ], total: request.filter.done_today ? 1 : 205, pending: 0 };
  } );
  ipc( {
    engine_status: () => ( { state: 'ready', pid: 42 } ),
    'engine_request/catalog.list': list,
    'engine_request/catalog.thumbnail': () => ( { mime: 'image/png', data: 'YQ==' } ),
    'engine_request/config.get': () => ( { settings: [] } ),
    'engine_request/config.schema': () => ( { settings: [], screens: [] } ),
    'engine_request/job.list': () => ( { jobs: [] } ),
  } );
  mockWindows( 'main' );
  const { LibraryView } = await import( '../../src/library/LibraryView' );
  const host = await render( <LibraryView onPlay={vi.fn()} onHelp={vi.fn()} refreshMs={null} /> );
  await click( button( host, 'Show more (204 left)' ) );
  expect( list ).toHaveBeenLastCalledWith( expect.objectContaining( { data: expect.objectContaining( { limit: 200 } ) } ) );
  const filters = host.querySelector( '[aria-label="Quick filters"]' )!;
  const check = ( filter: object ) => {
    expect( list ).toHaveBeenLastCalledWith( { name: 'catalog.list', data: {
      filter, descending: true, sort: 'added_at', offset: 0, limit: 100,
    } } );
  };

  const kind = host.querySelector<HTMLSelectElement>( '.library-filters select' )!;
  await act( () => {
    kind.value = 'video';
    kind.dispatchEvent( new Event( 'change', { bubbles: true } ) );
  } );
  await click( button( filters, 'Previews' ) );
  check( { kind: [ 'video' ], previews: true } );
  expect( host.querySelector( 'tbody tr' ) ).toBeNull();
  await click( button( filters, 'Done today' ) );
  await click( button( filters, 'Failed' ) );
  const combined = { kind: [ 'video' ], previews: true, done_today: true, status: [ 'failed' ] };
  check( combined );
  expect( button( filters, 'Failed' ).getAttribute( 'aria-pressed' ) ).toBe( 'true' );
  const status = host.querySelectorAll<HTMLSelectElement>( '.library-filters select' )[ 1 ]!;
  expect( status.value ).toBe( 'failed' );
  await act( () => { finish( { items: [ stale ], total: 1, pending: 0 } ); } );
  expect( host.querySelector( 'tbody .link' )?.textContent ).toBe( row.name );
  const calls = list.mock.calls.length;
  await act( () => vi.advanceTimersByTimeAsync( 1000 ) );
  expect( list ).toHaveBeenCalledTimes( calls + 1 );
  check( combined );
  await act( () => {
    status.value = 'done';
    status.dispatchEvent( new Event( 'change', { bubbles: true } ) );
  } );
  check( { ...combined, status: [ 'done' ] } );
  expect( button( filters, 'Failed' ).getAttribute( 'aria-pressed' ) ).toBe( 'false' );
  await click( button( filters, 'Previews' ) );
  await click( button( filters, 'Failed' ) );
  await click( button( filters, 'Failed' ) );
  check( { kind: [ 'video' ], done_today: true } );
} );

test( 'preview slices use catalog detail paths independently of source, history and full results', async () => {
  const previewFiles = [ { path: '/output/latest.mp4', ended_at: 100 }, { path: '/output/earlier.mp4', ended_at: 50 } ];
  const detail = {
    name: 'slice.mp4', kind: 'video', status: 'failed', locations: [ { path: '/missing.mp4', availability: 'missing' } ],
    pin: null, type: { profile: null, params: {}, rule: null, when: 'at_run' },
    preview_files: previewFiles, output_files: [ { path: '/output/deleted.mp4', present: false } ],
    history: [], censors: [],
  };
  let finish!: ( found: typeof detail ) => void;
  let refresh!: ( found: typeof detail ) => void;
  const get = vi.fn()
    .mockImplementationOnce( () => new Promise( resolve => { finish = resolve; } ) )
    .mockReturnValueOnce( detail )
    .mockImplementationOnce( () => new Promise( resolve => { refresh = resolve; } ) )
    .mockReturnValueOnce( { ...detail, preview_files: undefined, output_files: [] } )
    .mockReturnValueOnce( { ...detail, preview_files: [], output_files: [ { path: '/output/full.mp4', present: true } ] } )
    .mockReturnValueOnce( { ...detail, preview_files: [], output_files: [] } );
  ipc( {
    'engine_request/catalog.get': get,
    'engine_request/config.get': () => ( { settings: [] } ),
  } );
  const { ItemDrawer } = await import( '../../src/library/ItemDrawer' );
  const { t } = await import( '../../src/i18n/format' );
  const copyLabel = t( 'library.save_as' );
  const play = vi.fn();
  const host = await render( <ItemDrawer item="slice" active onClose={vi.fn()} onPlay={play} onViewPhoto={vi.fn()} /> );
  const copyButtons = () => Array.from( host.querySelectorAll( 'button' ) )
    .filter( control => control.textContent === copyLabel );
  await send( 'engine-event', { name: 'catalog.changed', data: { items: [ 'slice' ] } } );
  await act( () => { finish( { ...detail, preview_files: [] } ); } );
  const previews = host.querySelector( '[aria-labelledby="item-previews-title"]' )!;
  expect( Array.from( previews.querySelectorAll( 'button' ), control => control.textContent ) )
    .toEqual( [ 'Play preview 1', 'Play preview 2' ] );
  const secondPreview = button( previews, 'Play preview 2' );
  const firstPreview = button( previews, 'Play preview 1' );
  await click( secondPreview );
  await click( firstPreview );
  expect( play.mock.calls ).toEqual( [ [ previewFiles[ 1 ]!.path, secondPreview ], [ previewFiles[ 0 ]!.path, firstPreview ] ] );
  expect( host.textContent ).toContain( 'Deleted' );
  expect( host.querySelector( '.item-locations button' ) ).toBeNull();
  expect( copyButtons() ).toHaveLength( 0 );
  await send( 'engine-event', { name: 'catalog.changed', data: { all: true } } );
  expect( button( previews, 'Play preview 1' ).disabled ).toBe( true );
  await act( () => { refresh( { ...detail, output_files: [] } ); } );
  expect( button( previews, 'Play preview 1' ).disabled ).toBe( false );
  expect( host.textContent ).toContain( 'No full result yet.' );
  expect( host.textContent ).not.toContain( 'Not censored yet.' );
  expect( copyButtons() ).toHaveLength( 0 );
  await send( 'engine-event', { name: 'catalog.changed', data: { all: true } } );
  expect( host.textContent ).toContain( 'No preview slices available.' );
  expect( host.textContent ).toContain( 'Not censored yet.' );
  expect( host.querySelector( '[aria-labelledby="item-previews-title"] button' ) ).toBeNull();
  expect( copyButtons() ).toHaveLength( 0 );
  await send( 'engine-event', { name: 'catalog.changed', data: { all: true } } );
  const playFull = button( host, 'Play' );
  const fullResult = playFull.closest( '.item-results > li' );
  expect( fullResult ).not.toBeNull();
  const copy = button( fullResult!, copyLabel );
  expect( copyButtons() ).toEqual( [ copy ] );
  expect( copy.matches( ':enabled' ) ).toBe( true );
  await click( playFull );
  expect( play ).toHaveBeenLastCalledWith( '/output/full.mp4', playFull );
  await send( 'engine-event', { name: 'catalog.changed', data: { all: true } } );
  expect( host.textContent ).toContain( 'Not censored yet.' );
  expect( copyButtons() ).toHaveLength( 0 );
} );

test( 'opening the same preview again restarts the video element', async () => {
  const playable = { path: '/output/slice.mp4', name: 'slice.mp4', file_url: 'file:///output/slice.mp4' };
  const open = vi.fn( () => playable );
  const original = Object.getOwnPropertyDescriptor( HTMLVideoElement.prototype, 'requestVideoFrameCallback' );
  Object.defineProperty( HTMLVideoElement.prototype, 'requestVideoFrameCallback', {
    configurable: true, value: vi.fn( () => 1 ),
  } );
  ipc( {
    engine_status: () => ( { state: 'ready', pid: 42, version: '2.0.0', protocol: 1 } ),
    open_video: open,
    'engine_request/catalog.strip': () => ( { ready: false, building: false } ),
    'engine_request/feedback.list': () => ( { result: null, labels: [], records: [] } ),
    ui_log: vi.fn(),
  } );
  try {
    const { Player } = await import( '../../src/components/Player' );
    function ReplayFixture() {
      const [ nonce, setNonce ] = useState( 0 );
      return <>
        <button type="button" onClick={() => { setNonce( value => value + 1 ); }}>Play slice</button>
        <Player openAtStart={null} openError={null} request={nonce === 0 ? null : { nonce, path: playable.path }} />
      </>;
    }
    const host = await render( <ReplayFixture /> );
    const play = button( host, 'Play slice' );
    await click( play );
    const first = host.querySelector( 'video' )!;
    first.currentTime = 2;
    await click( play );
    const replay = host.querySelector( 'video' )!;
    expect( replay ).not.toBe( first );
    expect( replay.src ).toBe( playable.file_url );
    expect( replay.currentTime ).toBe( 0 );
    expect( replay.autoplay ).toBe( true );
    expect( open.mock.calls ).toHaveLength( 2 );
  } finally {
    if ( original === undefined ) {
      Reflect.deleteProperty( HTMLVideoElement.prototype, 'requestVideoFrameCallback' );
    } else {
      Object.defineProperty( HTMLVideoElement.prototype, 'requestVideoFrameCallback', original );
    }
  }
} );

test( 'returning before a video authorization completes stops that request from autoplaying later', async () => {
  const path = '/slow.mp4';
  const playable = { path, name: 'slow.mp4', file_url: 'file:///slow.mp4' };
  let finish!: ( file: typeof playable ) => void;
  const frameCallback = Object.getOwnPropertyDescriptor( HTMLVideoElement.prototype, 'requestVideoFrameCallback' );
  Object.defineProperty( HTMLVideoElement.prototype, 'requestVideoFrameCallback', { configurable: true, value: vi.fn() } );
  ipc( {
    engine_status: () => scanReady, ui_log: vi.fn(),
    open_video: () => new Promise( resolve => { finish = resolve; } ),
    'engine_request/catalog.strip': () => ( { ready: false, building: false } ),
    'engine_request/feedback.list': () => ( { result: null, labels: [], records: [] } ),
  } );
  try {
    const { Player } = await import( '../../src/components/Player' );
    const request = { path, nonce: 1 };
    function Playback() {
      const [ visible, setVisible ] = useState( true );
      return <>
        <button type="button" onClick={() => { setVisible( true ); }}>Player tab</button>
        <div hidden={!visible}>
          <Player openAtStart={null} openError={null} request={request} suspendPlayback={!visible} onBack={() => { setVisible( false ); }} />
        </div>
      </>;
    }
    const host = await render( <Playback /> );
    expect( host.querySelector( '.player [role="status"]' )?.textContent ).toBe( 'Opening file…' );
    await click( button( host, 'Back to Library' ) );
    await click( button( host, 'Player tab' ) );
    await act( () => { finish( playable ); } );
    expect( host.querySelector( 'video' ) ).toMatchObject( { src: playable.file_url, autoplay: false } );
  } finally {
    if ( frameCallback === undefined ) { Reflect.deleteProperty( HTMLVideoElement.prototype, 'requestVideoFrameCallback' ); }
    else { Object.defineProperty( HTMLVideoElement.prototype, 'requestVideoFrameCallback', frameCallback ); }
  }
} );
