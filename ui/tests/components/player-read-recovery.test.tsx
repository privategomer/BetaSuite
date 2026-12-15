import { mockConvertFileSrc } from '@tauri-apps/api/mocks';
import { act, useState } from 'react';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import type { PlayableVideo } from '../../src/shell';
import { ipc, render } from './harness';

const full = { path: '/full.mp4', name: 'full.mp4', file_url: 'file:///full.mp4' } satisfies PlayableVideo;
const preview = { path: '/preview.mp4', name: 'preview.mp4', file_url: 'file:///preview.mp4' } satisfies PlayableVideo;
const readError = 'The video file could not be read. Check that it is still there.';
const requestFrame = Object.getOwnPropertyDescriptor( HTMLVideoElement.prototype, 'requestVideoFrameCallback' );

beforeEach( () => {
  mockConvertFileSrc( 'windows' );
  Object.defineProperty( HTMLVideoElement.prototype, 'requestVideoFrameCallback', { configurable: true, value: vi.fn() } );
  vi.stubGlobal( 'MediaError', { MEDIA_ERR_ABORTED: 1, MEDIA_ERR_NETWORK: 2, MEDIA_ERR_DECODE: 3, MEDIA_ERR_SRC_NOT_SUPPORTED: 4 } );
} );

afterEach( () => {
  if ( requestFrame === undefined ) { Reflect.deleteProperty( HTMLVideoElement.prototype, 'requestVideoFrameCallback' ); }
  else { Object.defineProperty( HTMLVideoElement.prototype, 'requestVideoFrameCallback', requestFrame ); }
} );

function button( host: HTMLElement, name: string ) {
  return [ ...host.querySelectorAll( 'button' ) ].find( node => node.textContent === name );
}

function click( host: HTMLElement, name: string ) {
  const target = button( host, name );
  expect( target ).toBeDefined();
  return act( () => { target?.click(); } );
}

function video( host: HTMLElement ) {
  const node = host.querySelector( 'video' );
  if ( node === null ) { throw new Error( 'Expected a mounted video' ); }
  return node;
}

function ready( node: HTMLVideoElement ) {
  return act( () => {
    node.dispatchEvent( new Event( 'loadeddata' ) );
    node.dispatchEvent( new Event( 'canplay' ) );
  } );
}

function mediaError( node: HTMLVideoElement, code: number = MediaError.MEDIA_ERR_NETWORK ) {
  Object.defineProperty( node, 'error', { configurable: true, value: { code } } );
  return act( () => { node.dispatchEvent( new Event( 'error' ) ); } );
}

async function setup( picks: PlayableVideo[] = [ full ], openAtStart: PlayableVideo | null = null ) {
  const play = vi.spyOn( HTMLMediaElement.prototype, 'play' ).mockResolvedValue( undefined );
  const load = vi.spyOn( HTMLMediaElement.prototype, 'load' ).mockImplementation( () => undefined );
  const list = vi.fn( ( { data }: Record<string, unknown> ) => {
    const { path } = data as { path: string };
    return {
      result: { kind: 'video', offset: 0, preview: path === preview.path },
      records: path === full.path ? [ { id: 1, time: 8, verdict: 'missed', label: null } ] : [],
      labels: [],
    };
  } );
  const pick = vi.fn( () => picks.shift() ?? null );
  const onBack = vi.fn();
  ipc( {
    engine_status: () => ( { state: 'starting' } ),
    'engine_request/feedback.list': list,
    open_video: () => full,
    pick_video: pick,
    ui_log: vi.fn(),
  } );
  const { Player } = await import( '../../src/components/Player' );
  function Harness() {
    const [ suspended, setSuspended ] = useState( false );
    const [ request, setRequest ] = useState<{ path: string; nonce: number } | null>( null );
    return <>
      <button type="button" onClick={() => { setSuspended( !suspended ); }}>Toggle view</button>
      <button type="button" onClick={() => { setRequest( { path: full.path, nonce: 1 } ); }}>Open from Library</button>
      <Player openAtStart={openAtStart} openError={null} request={request} onBack={onBack} suspendPlayback={suspended} />
    </>;
  }
  const host = await render( <Harness /> );
  return { host, list, load, onBack, pick, play };
}

test( 'a read error after canplay on a reopened file reloads it paused with the same controls and feedback', async () => {
  const { host, list, load, onBack, pick, play } = await setup( [ full, preview, full ] );
  await click( host, 'Open media file' );
  await ready( video( host ) );
  await click( host, 'Play' );
  expect( play ).toHaveBeenCalledTimes( 1 );
  await click( host, 'Open media file' );
  expect( video( host ).src ).toBe( preview.file_url );
  await click( host, 'Open media file' );
  const reopened = video( host );
  expect( reopened.src ).toBe( full.file_url );
  await ready( reopened );
  await click( host, 'Mute' );
  const playButton = button( host, 'Play' );
  playButton?.focus();
  const feedback = host.querySelector( '.feedback' );
  expect( feedback ).not.toBeNull();

  await mediaError( reopened );

  expect( load ).toHaveBeenCalledTimes( 1 );
  expect( load.mock.instances[ 0 ] ).toBe( reopened );
  expect( host.querySelector( 'video' ) ).toBe( reopened );
  expect( reopened.src ).toBe( full.file_url );
  expect( reopened.paused ).toBe( true );
  expect( reopened.autoplay ).toBe( false );
  expect( reopened.muted ).toBe( true );
  expect( host.querySelector( '[role="alert"]' ) ).toBeNull();
  expect( document.activeElement ).toBe( playButton );
  expect( host.querySelector( '.feedback' ) ).toBe( feedback );
  expect( pick ).toHaveBeenCalledTimes( 3 );
  expect( list.mock.calls.map( ( [ { data } ] ) => data ) ).toEqual( [
    { path: full.path }, { path: preview.path }, { path: full.path },
  ] );
  expect( play ).toHaveBeenCalledTimes( 1 );
  await ready( reopened );
  await click( host, 'Play' );
  expect( play.mock.instances[ 1 ] ).toBe( reopened );
  await click( host, 'Back to Library' );
  expect( onBack ).toHaveBeenCalledOnce();
} );

test( 'a second read failure is terminal even after canplay fires again, and a new pick gets one reload', async () => {
  const { host, load } = await setup( [ full, full ] );
  await click( host, 'Open media file' );
  const first = video( host );
  await ready( first );
  await mediaError( first );
  expect( load ).toHaveBeenCalledTimes( 1 );
  await ready( first );
  await mediaError( first );
  expect( load ).toHaveBeenCalledTimes( 1 );
  expect( host.querySelector( '[role="alert"]' )?.textContent ).toBe( readError );

  await click( host, 'Open media file' );
  const next = video( host );
  expect( next ).not.toBe( first );
  // Events from the discarded element must not terminate or arm the new pick.
  await ready( first );
  await mediaError( first );
  expect( video( host ) ).toBe( next );
  await ready( next );
  await mediaError( next );
  expect( load ).toHaveBeenCalledTimes( 2 );
  expect( load.mock.instances[ 1 ] ).toBe( next );
  expect( host.querySelector( '[role="alert"]' ) ).toBeNull();
} );

test.each( [
  [ 'read failure before canplay', 2, false, readError ],
  [ 'aborted load', 1, true, 'Loading the video was stopped.' ],
  [ 'decode failure', 3, true, 'This video could not be decoded. The file may be damaged, or this computer may be missing a video decoder.' ],
  [ 'unsupported format', 4, true, 'This video format is not supported, or this computer is missing a decoder for it.' ],
] as const )( '%s keeps its original error', async ( _scenario, code, canPlay, message ) => {
  const { host, load } = await setup();
  await click( host, 'Open media file' );
  const node = video( host );
  if ( canPlay ) { await ready( node ); }
  await mediaError( node, code );
  expect( load ).not.toHaveBeenCalled();
  expect( host.querySelector( '[role="alert"]' )?.textContent ).toBe( message );
} );

test.each( [ null, 'https://example.test/full.mp4' ] )( 'source %s uses the existing error path', async file_url => {
  const { host, load } = await setup( [ { ...full, file_url } ] );
  await click( host, 'Open media file' );
  const node = video( host );
  await ready( node );
  await mediaError( node );
  expect( load ).not.toHaveBeenCalled();
  expect( host.querySelector( '[role="alert"]' )?.textContent ).toBe( readError );
} );

test.each( [ 'play requested', 'play then pause', 'feedback seek', 'scrub drag', 'leave and return' ] )(
  'a read error after %s never reloads the selected file', async scenario => {
    const { host, load, play } = await setup();
    await click( host, 'Open media file' );
    const node = video( host );
    await ready( node );
    switch ( scenario ) {
      case 'play requested':
        await click( host, 'Play' );
        expect( play ).toHaveBeenCalledOnce();
        break;
      case 'play then pause':
        await act( () => { node.dispatchEvent( new Event( 'play' ) ); } );
        expect( button( host, 'Pause' ) ).toBeDefined();
        await act( () => { node.dispatchEvent( new Event( 'pause' ) ); } );
        expect( button( host, 'Play' ) ).toBeDefined();
        break;
      case 'feedback seek':
        await act( () => { host.querySelector<HTMLButtonElement>( '.feedback-mark' )?.click(); } );
        expect( node.currentTime ).toBe( 8 );
        break;
      case 'scrub drag':
        await act( () => { host.querySelector( '.player-scrub' )?.dispatchEvent( new Event( 'pointerdown', { bubbles: true } ) ); } );
        break;
      case 'leave and return':
        await click( host, 'Toggle view' );
        await click( host, 'Toggle view' );
        break;
    }
    await mediaError( node );
    expect( load ).not.toHaveBeenCalled();
    expect( host.querySelector( '[role="alert"]' )?.textContent ).toBe( readError );
  },
);

test( 'startup and Library autoplay keep their existing error path', async () => {
  const { host, load } = await setup( [ full ], preview );
  const startup = video( host );
  expect( startup.autoplay ).toBe( true );
  expect( startup.muted ).toBe( true );
  await ready( startup );
  await mediaError( startup );
  expect( host.querySelector( '[role="alert"]' )?.textContent ).toBe( readError );

  await click( host, 'Open media file' );
  await ready( video( host ) );
  await click( host, 'Open from Library' );
  const library = video( host );
  expect( library.src ).toBe( full.file_url );
  expect( library.autoplay ).toBe( true );
  expect( library.muted ).toBe( false );
  await ready( library );
  await mediaError( library );
  expect( host.querySelector( '[role="alert"]' )?.textContent ).toBe( readError );
  expect( load ).not.toHaveBeenCalled();
} );
