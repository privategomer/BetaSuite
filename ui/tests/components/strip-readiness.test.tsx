import { act } from 'react';
import { expect, test, vi } from 'vitest';
import type { EngineStatus } from '../../src/engine/client';
import type { Strip } from '../../src/library/api';
import { ipc, render, send } from './harness';

const path = '/fixture.mp4';
const ready = { state: 'ready', version: '2.0.0', protocol: 1, pid: 42 } satisfies EngineStatus;
const starting = { state: 'starting' } satisfies EngineStatus;
const building: Strip = { path, blurred: false, ready: false, building: true };

function deferred<T>() {
  let resolve!: ( value: T ) => void;
  const promise = new Promise<T>( done => { resolve = done; } );
  return { promise, resolve };
}

function pass( frame: number ): Strip {
  return {
    path, blurred: false, ready: true, building: false, image: `/strip-${String( frame )}.jpg`, frames: [ frame ],
    tile: { width: 160, height: 90 }, density: frame === 1 ? 'keyframes' : 'even',
  };
}

function setup( readStatus: () => EngineStatus | Promise<EngineStatus> ) {
  const request = vi.fn<( args: Record<string, unknown> ) => Strip | Promise<Strip>>( () => building );
  const readImage = vi.fn<( args: Record<string, unknown> ) => ArrayBuffer | Promise<ArrayBuffer>>( () => new ArrayBuffer( 1 ) );
  ipc( {
    engine_status: readStatus,
    'engine_request/catalog.strip': request,
    strip_image: readImage,
    'engine_request/feedback.list': () => ( { result: null, labels: [], records: [] } ),
    ui_log: vi.fn(),
  } );
  return { request, readImage };
}

const status = ( value: EngineStatus ) => send( 'engine-status', { ...value } );
const passReady = ( eventPath = path, ok = true ) => send( 'engine-event', {
  name: 'catalog.strip_ready', data: { path: eventPath, ok },
} );

test( 'launching with a video waits for Ready even while the initial status is pending', async () => {
  const initial = deferred<EngineStatus>();
  const { request } = setup( () => initial.promise );
  const original = Object.getOwnPropertyDescriptor( HTMLVideoElement.prototype, 'requestVideoFrameCallback' );
  Object.defineProperty( HTMLVideoElement.prototype, 'requestVideoFrameCallback', { configurable: true, value: vi.fn() } );
  try {
    const { Player } = await import( '../../src/components/Player' );
    const host = await render( <Player openAtStart={{ path, name: 'fixture.mp4', file_url: 'file:///fixture.mp4' }}
      openError={null} request={null} /> );
    expect( host.querySelector( 'video' )?.src ).toBe( 'file:///fixture.mp4' );
    expect( request ).not.toHaveBeenCalled();
    await passReady();
    expect( request ).not.toHaveBeenCalled();
    await status( ready );
    await act( () => { initial.resolve( starting ); } );
    expect( request ).toHaveBeenCalledExactlyOnceWith( { name: 'catalog.strip', data: { path } } );
  } finally {
    if ( original === undefined ) { Reflect.deleteProperty( HTMLVideoElement.prototype, 'requestVideoFrameCallback' ); }
    else { Object.defineProperty( HTMLVideoElement.prototype, 'requestVideoFrameCallback', original ); }
  }
} );

async function openStrip( decode: ( complete: () => void ) => void = complete => { complete(); } ) {
  vi.stubGlobal( 'Image', class {
    onload?: () => void;
    set src( _url: string ) { decode( () => { this.onload?.(); } ); }
  } );
  const { useStrip } = await import( '../../src/components/strip' );
  function Probe() {
    const strip = useStrip( path );
    return <output>{strip?.frames.join( ',' ) ?? ''}</output>;
  }
  const host = await render( <Probe /> );
  return () => host.querySelector( 'output' )?.textContent;
}

test( 'the same path reloads after disconnect and late replies from the former engine cannot populate it', async () => {
  const oldReply = deferred<Strip>();
  const freshReply = deferred<Strip>();
  const { request, readImage } = setup( () => ready );
  request.mockReturnValueOnce( pass( 1 ) ).mockReturnValueOnce( oldReply.promise ).mockReturnValueOnce( freshReply.promise );
  const frames = await openStrip();
  expect( frames() ).toBe( '1' );
  await passReady();
  expect( request ).toHaveBeenCalledTimes( 2 );
  await status( { state: 'stopping' } );
  expect( frames() ).toBe( '' );
  await passReady();
  expect( request ).toHaveBeenCalledTimes( 2 );
  await status( ready );
  expect( request ).toHaveBeenCalledTimes( 3 );
  expect( frames() ).toBe( '' );
  await act( () => { freshReply.resolve( pass( 2 ) ); } );
  await act( () => { oldReply.resolve( pass( 3 ) ); } );
  expect( frames() ).toBe( '2' );
  expect( readImage.mock.calls.map( ( [ args ] ) => args.path ) ).toEqual( [ '/strip-1.jpg', '/strip-2.jpg' ] );
} );

test( 'a newer pass wins even if the previous shell image read finishes last', async () => {
  const oldImage = deferred<ArrayBuffer>();
  const decode = vi.fn( ( complete: () => void ) => { complete(); } );
  const { request, readImage } = setup( () => ready );
  request.mockReturnValueOnce( pass( 1 ) ).mockReturnValueOnce( pass( 2 ) );
  readImage.mockReturnValueOnce( oldImage.promise );
  const frames = await openStrip( decode );
  expect( readImage ).toHaveBeenCalledOnce();
  await passReady( '/other.mp4' );
  await passReady( path, false );
  expect( request ).toHaveBeenCalledOnce();
  await passReady();
  expect( frames() ).toBe( '2' );
  await act( () => { oldImage.resolve( new ArrayBuffer( 1 ) ); } );
  expect( frames() ).toBe( '2' );
  expect( decode ).toHaveBeenCalledOnce();
} );

test( 'a previously started decode cannot replace the newer pass', async () => {
  const { request } = setup( () => ready );
  request.mockReturnValueOnce( pass( 1 ) ).mockReturnValueOnce( pass( 2 ) );
  let completeFirst!: () => void;
  const decode = vi.fn<( complete: () => void ) => void>()
    .mockImplementationOnce( ( complete: () => void ) => { completeFirst = complete; } )
    .mockImplementation( ( complete: () => void ) => { complete(); } );
  const frames = await openStrip( decode );
  expect( decode ).toHaveBeenCalledOnce();
  await passReady();
  expect( frames() ).toBe( '2' );
  await act( () => { completeFirst(); } );
  expect( frames() ).toBe( '2' );
} );

test.each( [ null, '/photo.png' ] )( 'the Player makes no strip requests for %s across readiness changes', async media => {
  const { request, readImage } = setup( () => ready );
  const { Player } = await import( '../../src/components/Player' );
  const host = await render( <Player openAtStart={media === null ? null : { path: media, name: 'photo.png', file_url: 'file:///photo.png' }}
    openError={null} request={null} /> );
  expect( host.querySelector( 'video' ) ).toBeNull();
  if ( media !== null ) { expect( host.querySelector( 'img' )?.src ).toBe( 'file:///photo.png' ); }
  await passReady( media ?? path );
  await status( starting );
  await status( ready );
  expect( request ).not.toHaveBeenCalled();
  expect( readImage ).not.toHaveBeenCalled();
} );
