import { emit } from '@tauri-apps/api/event';
import { clearMocks, mockIPC } from '@tauri-apps/api/mocks';
import { act, type ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, vi } from 'vitest';

type Handler = ( args: Record<string, unknown> ) => unknown;
let root: Root | undefined;
const unexpected: string[] = [];

// Import page modules dynamically after reset: their stores subscribe once
// per page and keep the last snapshot even after a component unmounts.
beforeEach( async () => {
  vi.resetModules();
  vi.stubGlobal( 'IS_REACT_ACT_ENVIRONMENT', true );
  ipc( {} );
  const { initCatalog } = await import( '../../src/i18n/format' );
  initCatalog( [ 'en-US' ] );
} );

export function ipc( handlers: Record<string, Handler> ) {
  mockIPC( ( command, payload ) => {
    const args = ( payload ?? {} ) as Record<string, unknown>;
    const key = command === 'engine_request' ? `engine_request/${String( args.name )}` : command;
    if ( !Object.hasOwn( handlers, key ) ) {
      // Page code may intentionally catch an IPC rejection. Fail the test anyway.
      unexpected.push( key );
      throw new Error( `Unexpected IPC ${key}` );
    }
    return handlers[ key ]!( args );
  }, { shouldMockEvents: true } );
}

export async function render( node: ReactNode ) {
  const host = document.body.appendChild( document.createElement( 'div' ) );
  root = createRoot( host );
  await act( () => { root?.render( node ); } );
  return host;
}

export async function send( event: string, payload: unknown ) {
  await act( () => emit( event, payload ) );
}

afterEach( async () => {
  try {
    await act( () => { root?.unmount(); } );
    expect( unexpected ).toEqual( [] );
  } finally {
    root = undefined;
    unexpected.length = 0;
    clearMocks();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    vi.useRealTimers();
    localStorage.clear();
    sessionStorage.clear();
    document.body.replaceChildren();
    for ( const attr of [ 'data-theme', 'lang', 'dir' ] ) {
      document.documentElement.removeAttribute( attr );
    }
  }
} );
