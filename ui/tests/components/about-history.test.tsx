import { expect, onTestFinished, test, vi } from 'vitest';
import { button, click } from './editing-controls';
import { ipc, render } from './harness';
import { settingsFixture } from './settings-fixture';

test( 'About discloses adult use and missed detections with expandable offline license and notices', async () => {
  ipc( settingsFixture( {} ).handlers );
  const { AboutView } = await import( '../../src/about/AboutView' );
  const host = await render( <AboutView updates={null} uninstall={false} /> );
  expect( Array.from( host.querySelectorAll( 'h3' ), item => item.textContent ) )
    .toEqual( [ 'For adults only', 'Detection misses things', 'License' ] );
  expect( host.querySelector( '#about-adults + p' )?.textContent ).toContain( 'under 18' );
  expect( host.querySelector( '#about-imperfect + p' )?.textContent ).toContain( 'Check a result' );
  const documents = Array.from( host.querySelectorAll( 'details' ) );
  expect( documents ).toHaveLength( 3 );
  for ( const [ index, marker ] of [ 'GNU AFFERO GENERAL PUBLIC LICENSE', 'BetaSuite', 'Third-party notices' ].entries() ) {
    const document = documents[ index ]!;
    expect( document.open ).toBe( false );
    await click( document.querySelector( 'summary' )! );
    expect( document.open ).toBe( true );
    expect( document.querySelector( 'pre, .about-third-party' )?.textContent ).toContain( marker );
  }
} );

test( 'Clear history previews categories and bytes, blocks while busy, and refreshes after approved cleanup', async () => {
  // jsdom does not implement modal dialogs. The native journey exercises the window guard.
  const prototype = HTMLDialogElement.prototype;
  const descriptors = [ 'showModal', 'close' ].map( name => [ name, Object.getOwnPropertyDescriptor( prototype, name ) ] as const );
  onTestFinished( () => {
    for ( const [ name, descriptor ] of descriptors ) {
      if ( descriptor === undefined ) { Reflect.deleteProperty( prototype, name ); }
      else { Object.defineProperty( prototype, name, descriptor ); }
    }
  } );
  Object.defineProperties( prototype, {
    showModal: { configurable: true, value( this: HTMLDialogElement ) { this.open = true; } },
    close: { configurable: true, value( this: HTMLDialogElement ) { this.open = false; } },
  } );
  const { handlers } = settingsFixture( {} );
  let busy = true;
  const usage = vi.fn( () => ( { categories: [], disks: [], cache_dir: '/scratch/cache', cache_source: 'variable', busy } ) );
  const kinds = [
    { id: 'logs', bytes: 1024, rows: 0, files: 1, default: true, confirm: false, ranged: true },
    { id: 'detections', bytes: 2048, rows: 0, files: 2, default: false, confirm: true, ranged: true },
  ];
  const clear = vi.fn( () => ( { cleared: kinds, trashed: true } ) );
  ipc( { ...handlers, setup_status: () => ( {} ),
    'engine_request/storage.usage': usage,
    'engine_request/storage.history': () => ( { kinds, busy, permanent: false } ),
    'engine_request/storage.clear_history': clear } );
  const { StorageView } = await import( '../../src/resources/StorageView' );
  const host = await render( <StorageView /> );
  const open = button( host, 'Clear history…' );
  await click( open );
  let dialog = host.querySelector( 'dialog' )!;
  expect( dialog.querySelector( '[role="alert"]' )?.textContent ).toContain( 'A job is running' );
  const blocked = button( dialog, 'Move 1 KB to the trash' );
  expect( blocked.disabled ).toBe( true );
  await click( blocked );
  expect( clear ).not.toHaveBeenCalled();
  await click( button( dialog, 'Cancel' ) );
  expect( host.querySelector( 'dialog' ) ).toBeNull();
  busy = false;
  await click( open );
  dialog = host.querySelector( 'dialog' )!;
  expect( Array.from( dialog.querySelectorAll( '.history-kinds label' ), item => item.textContent ) )
    .toEqual( [ 'Logs (1 KB)', 'Detections and shot cuts (2 KB)' ] );
  const [ logs, detections ] = dialog.querySelectorAll<HTMLInputElement>( '.history-kinds input' );
  expect( logs!.checked ).toBe( true );
  expect( detections!.checked ).toBe( false );
  await click( detections! );
  expect( dialog.querySelector( '[role="note"]' )?.textContent ).toMatch( /work|redo|again/i );
  expect( clear ).not.toHaveBeenCalled();
  await click( button( dialog, 'Cancel' ) );
  expect( clear ).not.toHaveBeenCalled();
  await click( open );
  dialog = host.querySelector( 'dialog' )!;
  await click( dialog.querySelectorAll<HTMLInputElement>( '.history-kinds input' )[ 1 ]! );
  await click( button( dialog, 'Move 3 KB to the trash' ) );
  expect( clear ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
    data: { kinds: [ 'logs', 'detections' ], range: 'all', confirm: true, permanent: false },
  } ) );
  expect( host.querySelector( 'dialog' ) ).toBeNull();
  expect( host.querySelector( '.models-result[role="status"]' )?.textContent ).toContain( 'History cleared: 3 KB moved to the trash' );
  expect( usage ).toHaveBeenCalledTimes( 2 );
} );
