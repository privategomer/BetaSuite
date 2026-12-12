import { act } from 'react';
import { expect, test, vi } from 'vitest';
import type { EngineStatus } from '../../src/engine/client';
import tokens from '../../src/theme/tokens.css?raw';
import { ipc, render, send } from './harness';

const ready: EngineStatus = { state: 'ready', version: '1.2.3', pid: 42, protocol: 1 };

async function strip( status: EngineStatus | Promise<EngineStatus>, restart?: () => Promise<void> ) {
  const readStatus = vi.fn( () => status );
  ipc( {
    engine_status: readStatus,
    ...( restart && { engine_restart: restart } ),
    'engine_request/governor.get': () => ( { active: false, history: [] } ),
    'engine_request/config.pending': () => ( { pending: [] } ),
    ui_log: vi.fn(),
  } );
  const { StatusStrip } = await import( '../../src/components/StatusStrip' );
  const host = await render( <StatusStrip /> );
  expect( readStatus ).toHaveBeenCalledOnce();
  const footer = host.querySelector( '[role="status"]' )!;
  expect( footer.getAttribute( 'aria-label' ) ).toBe( 'Status' );
  return footer;
}

test( 'an event during startup wins over a stale status read', async () => {
  let resolve!: ( status: EngineStatus ) => void;
  const footer = await strip( new Promise<EngineStatus>( done => { resolve = done; } ) );
  expect( footer.textContent ).toContain( 'Starting the engine' );
  expect( footer.querySelector( '.status-icon.busy' ) ).toBeTruthy();
  await send( 'engine-status', ready );
  await act( () => { resolve( { state: 'idle' } ); } );
  expect( footer.textContent ).toContain( 'Engine ready' );
  expect( footer.textContent ).toContain( 'Version 1.2.3' );
  expect( footer.querySelector( '.status-icon.ok' ) ).toBeTruthy();
  expect( footer.querySelector( 'button' ) ).toBeNull();
} );

test( 'a normal stop offers restart only after shutdown finishes', async () => {
  const footer = await strip( ready );
  await send( 'engine-status', { state: 'stopping' } );
  expect( footer.textContent ).toContain( 'Stopping the engine' );
  expect( footer.querySelector( 'button' ) ).toBeNull();
  await send( 'engine-status', { state: 'stopped', code: 0, signal: null } );
  expect( footer.textContent ).toContain( 'Engine stopped' );
  expect( footer.querySelector( 'button' )?.textContent ).toBe( 'Restart engine' );
} );

test( 'a failed start explains the cause and offers a retry', async () => {
  const footer = await strip( {
    state: 'failed', error: { code: 'ui.engine.not_found', params: {} }, crash_report_folder: null,
  } );
  expect( footer.textContent ).toContain( 'The engine could not start.' );
  expect( footer.textContent ).toContain( 'The engine could not be found next to the app.' );
  expect( footer.querySelector( 'button' )?.textContent ).toBe( 'Restart engine' );
} );

test.each( [
  { code: null, signal: 9, detail: 'Ended by signal 9' },
  { code: 0, signal: null, detail: 'Exit code 0' },
] )( 'a crash reports $detail and allows one restart until the request settles', async ( { code, signal, detail } ) => {
  let finish!: () => void;
  const restart = vi.fn( () => new Promise<void>( done => { finish = done; } ) );
  const footer = await strip( ready, restart );
  expect( footer.textContent ).toContain( 'Engine ready' );
  await send( 'engine-status', { state: 'exited', code, signal, crash_report_folder: null } );
  expect( footer.textContent ).toContain( 'The engine stopped unexpectedly.' );
  expect( footer.querySelector( '.status-detail' )?.textContent ).toBe( detail );
  expect( footer.querySelector( '.status-icon.problem' ) ).toBeTruthy();
  const button = footer.querySelector( 'button' )!;
  expect( button.textContent ).toBe( 'Restart engine' );
  await act( () => { button.click(); } );
  expect( button.disabled ).toBe( true );
  await act( () => { button.click(); finish(); } );
  expect( restart ).toHaveBeenCalledTimes( 1 );
  await send( 'engine-status', { ...ready, pid: 43, version: '1.2.4' } );
  expect( footer.textContent ).toContain( 'Version 1.2.4' );
  expect( footer.querySelector( 'button' ) ).toBeNull();
} );

test( 'the theme override changes the active palette and clears for system preference', async () => {
  const { applyTheme } = await import( '../../src/theme/theme' );
  const style = document.body.appendChild( document.createElement( 'style' ) );
  style.textContent = tokens;
  const html = document.documentElement;
  applyTheme( 'dark' );
  expect( getComputedStyle( html ).colorScheme ).toBe( 'dark' );
  const dark = getComputedStyle( html ).getPropertyValue( '--color-bg' );
  expect( dark ).toBeTruthy();
  applyTheme( 'light' );
  expect( html.dataset.theme ).toBe( 'light' );
  expect( getComputedStyle( html ).colorScheme ).toBe( 'light' );
  expect( getComputedStyle( html ).getPropertyValue( '--color-bg' ) ).not.toBe( dark );
  applyTheme( null );
  expect( html.hasAttribute( 'data-theme' ) ).toBe( false );
} );

test( 'the page sends each severity and message to the shell for filtering', async () => {
  const record = vi.fn();
  ipc( { ui_log: record } );
  const { log } = await import( '../../src/log' );
  const levels = [ 'trace', 'debug', 'info', 'warn', 'error' ] as const;
  for ( const level of levels ) {
    log[ level ]( `message ${level}` );
  }
  expect( record.mock.calls ).toEqual( levels.map( level => [ { level, message: `message ${level}` } ] ) );
} );
