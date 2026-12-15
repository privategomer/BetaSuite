import type { Channel } from '@tauri-apps/api/core';
import { listen } from '@tauri-apps/api/event';
import type { CopyWarning } from '../../src/library/api';
import { act } from 'react';
import { beforeEach, expect, onTestFinished, test, vi } from 'vitest';
import { button, click } from './editing-controls';
import { ipc, render, send } from './harness';

beforeEach( () => {
  // jsdom has a dialog element but does not implement the native modal methods.
  const prototype = HTMLDialogElement.prototype;
  const previous = Object.getOwnPropertyDescriptors( prototype );
  Object.defineProperties( prototype, {
    showModal: { configurable: true, value( this: HTMLDialogElement ) { this.open = true; } },
    close: { configurable: true, value( this: HTMLDialogElement ) { this.open = false; } },
  } );
  onTestFinished( () => {
    for ( const name of [ 'showModal', 'close' ] ) {
      const descriptor = previous[ name ];
      if ( descriptor === undefined ) { Reflect.deleteProperty( prototype, name ); }
      else { Object.defineProperty( prototype, name, descriptor ); }
    }
  } );
} );

async function drawer( kind: 'photo' | 'video', save = vi.fn(), reveal = vi.fn() ) {
  const ext = kind === 'photo' ? 'png' : 'mp4';
  const original = '/input folder/one file.' + ( kind === 'photo' ? 'jpg' : ext );
  const outputs = [ 'first', 'second', 'gone' ].map( key => ( {
    path: '/output folder/' + key + '.' + ext, present: key !== 'gone',
    detection_key: 'd', censor_key: key, encode_key: kind === 'photo' ? null : 'e',
  } ) );
  const detail = {
    item: 'one', kind, name: 'one file.' + ext, status: 'done', type: { profile: null, params: {}, rule: null, when: 'at_run' },
    locations: [ { path: original, availability: 'present' } ], output_files: outputs, censors: [], history: [],
  };
  const get = vi.fn().mockReturnValue( detail );
  ipc( {
    'engine_request/catalog.get': get, 'engine_request/config.get': () => ( { settings: [] } ),
    save_as: save, show_result: reveal, ui_log: vi.fn(),
  } );
  const { ItemDrawer } = await import( '../../src/library/ItemDrawer' );
  const play = vi.fn();
  const view = vi.fn();
  const host = await render( <ItemDrawer item="one" active onClose={vi.fn()} onPlay={play} onViewPhoto={view} /> );
  const rows = host.querySelectorAll( '.item-results li' );
  return { host, rows, row: rows[ 1 ]!, original, outputs, detail, get, save, reveal, ext, play, view };
}

test.each( [ 'photo', 'video' ] as const )( '%s actions use the exact keyed version beside the friendly name', async kind => {
  const { host, rows, row, original, outputs, save, reveal, ext, play, view, detail } = await drawer( kind );
  expect( host.textContent ).toContain( 'Original locations' );
  expect( host.querySelector( '.item-locations' )?.textContent ).toContain( original );
  outputs.forEach( ( output, index ) => {
    expect( rows[ index ]!.textContent ).toContain( 'one file (censored)' );
    expect( rows[ index ]!.textContent ).toContain( output.path );
    expect( rows[ index ]!.textContent ).not.toContain( original );
  } );
  expect( rows[ 2 ]!.querySelector( 'button' ) ).toBeNull();
  const source = outputs[ 1 ]!.path;
  await click( button( row, 'Show result in folder' ) );
  expect( reveal ).toHaveBeenCalledExactlyOnceWith( { item: 'one', source } );
  save.mockResolvedValue( '/saved copy.' + ext );
  await click( button( row, 'Save a copy' ) );
  expect( save ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
    item: 'one', source, defaultName: 'one file (censored).' + ext, warning: expect.objectContaining( { onmessage: expect.any( Function ) } ),
  } ) );
  expect( row.querySelector( '[role="status"]' )?.textContent ).toContain( '/saved copy.' + ext );
  const opener = button( row, kind === 'photo' ? 'View censored' : 'Play' );
  await click( opener );
  if ( kind === 'photo' ) { expect( view ).toHaveBeenCalledExactlyOnceWith( { detail, path: source, original: false }, opener ); }
  else { expect( play ).toHaveBeenCalledExactlyOnceWith( source, opener ); }
} );

test( 'a failed copy can be retried, and cancellation clears the old status', async () => {
  const save = vi.fn().mockRejectedValueOnce( { code: 'ui.files.save_failed', params: { os_error: 'full' } } )
    .mockResolvedValueOnce( '/copy.png' ).mockResolvedValueOnce( null );
  const { row } = await drawer( 'photo', save, vi.fn().mockRejectedValue( { code: 'ui.files.reveal_failed', params: {} } ) );
  await click( button( row, 'Show result in folder' ) );
  expect( row.querySelector( '[role="alert"]' )?.textContent ).toContain( 'file manager' );
  const copy = button( row, 'Save a copy' );
  await click( copy );
  expect( row.querySelector( '[role="alert"]' )?.textContent ).toContain( 'full' );
  await click( copy );
  expect( row.querySelector( '[role="alert"]' ) ).toBeNull();
  expect( row.textContent ).toContain( '/copy.png' );
  await click( copy );
  expect( row.textContent ).not.toContain( '/copy.png' );
  expect( row.querySelector( '[role="alert"]' ) ).toBeNull();
} );

test( 'a refresh disables stale actions and ignores a late copy even for the same path', async () => {
  let finish!: ( path: string ) => void;
  let refresh!: ( value: unknown ) => void;
  const save = vi.fn( () => new Promise<string>( resolve => { finish = resolve; } ) );
  const { row, host, get, detail } = await drawer( 'video', save );
  const copy = button( row, 'Save a copy' );
  await click( copy );
  await click( copy );
  expect( save ).toHaveBeenCalledTimes( 1 );
  get.mockImplementationOnce( () => new Promise( resolve => { refresh = resolve; } ) );
  await send( 'engine-event', { name: 'catalog.changed', data: { items: [ 'one' ] } } );
  expect( button( row, 'Show result in folder' ).disabled ).toBe( true );
  await act( () => { refresh( detail ); } );
  await act( () => { finish( '/late.mp4' ); } );
  expect( host.textContent ).not.toContain( '/late.mp4' );
  expect( button( row, 'Save a copy' ).disabled ).toBe( false );
} );

test.each( [ 'watched', 'uncertain' ] as const )( '%s folders need a fresh affirmative reply for the exact destination', async watch => {
  const path = '/watch folder/new copy.png';
  const reply = 'copy-decision-1';
  const decisions: boolean[] = [];
  let finish!: () => void;
  const save = vi.fn( ( { warning }: { warning: Channel<CopyWarning> } ) => {
    warning.onmessage( { path, reply, watch } );
    return new Promise<null>( resolve => { finish = () => { resolve( null ); }; } );
  } );
  const { row } = await drawer( 'photo', save );
  const off = await listen<boolean>( reply, event => { decisions.push( event.payload ); } );
  for ( const choice of [ 'Cancel', 'Save here anyway', 'refresh' ] ) {
    await click( button( row, 'Save a copy' ) );
    const dialog = row.querySelector( 'dialog' )!;
    expect( document.activeElement ).toBe( button( dialog, 'Cancel' ) );
    expect( dialog.textContent ).toContain( path );
    expect( dialog.textContent ).toContain( watch === 'watched' ? 'folder is watched' : 'folder is unavailable' );
    if ( choice === 'refresh' ) {
      await send( 'engine-event', { name: 'catalog.changed', data: { all: true } } );
    } else {
      await click( button( dialog, choice ) );
    }
    await act( () => { finish(); } );
    expect( row.querySelector( 'dialog' ) ).toBeNull();
  }
  off();
  expect( decisions ).toEqual( [ false, true, false ] );
} );
