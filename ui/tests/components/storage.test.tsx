import { expect, test, vi } from 'vitest';
import type { Category, StorageUsage } from '../../src/resources/api';
import { settingsFixture } from './settings-fixture';
import { button, change, checkEdits, click } from './editing-controls';
import { ipc, render } from './harness';

const categories = [
  { id: 'previous_cache', kind: 'cache', policy: 'costly', bytes: 3 * 2 ** 29, files: 4 },
  { id: 'download_cache', kind: 'cache', policy: 'safe', bytes: 1536, files: 1 },
  { id: 'shared_download_cache', kind: 'cache', policy: 'shared', bytes: 900, files: 1 },
  { id: 'outputs', kind: 'outputs', policy: 'kept', bytes: 2 ** 40, files: 2 },
] satisfies Category[];

async function storage( usage: () => StorageUsage, handlers: Parameters<typeof ipc>[0] ) {
  ipc( {
    ...settingsFixture( { cache_dir: null } ).handlers,
    engine_status: () => ( { state: 'ready', pid: 42, version: '2.0.0', protocol: 1 } ),
    setup_status: () => ( { finished: { cache_freed_bytes: 2 ** 20 } } ),
    'engine_request/storage.usage': usage,
    ui_log: vi.fn(),
    ...handlers,
  } );
  const { StorageView } = await import( '../../src/resources/StorageView' );
  return render( <StorageView /> );
}

test( 'cleanup previews costly work, refreshes freed sizes, and keeps shared caches and outputs protected', async () => {
  let rows = categories;
  const usage = vi.fn( (): StorageUsage => ( { categories: rows, cache_source: 'setting', busy: false, disks: [
    { kind: 'cache', volume: 1, free_bytes: 2 ** 29, total_bytes: 2 ** 30 },
    { kind: 'outputs', volume: 1, free_bytes: 2 ** 29, total_bytes: 2 ** 30 },
  ] } ) );
  const clean = vi.fn( ( { data } ) => {
    const request = data as { categories: string[]; confirm: boolean };
    const freed = rows.filter( row => request.categories.includes( row.id ) );
    rows = rows.filter( row => row.id !== 'previous_cache' || !request.categories.includes( row.id ) )
      .map( row => request.categories.includes( row.id ) ? { ...row, bytes: 0, files: 0 } : row );
    return { freed, trashed: true };
  } );
  const host = await storage( usage, { 'engine_request/storage.clean': clean } );
  const row = ( name: string ) => [...host.querySelectorAll( '.storage-row' )].find(
    item => item.querySelector( '.storage-name' )?.textContent === name,
  )!;
  const size = ( name: string ) => row( name ).querySelector( '.storage-size' )?.textContent;
  expect( Array.from( host.querySelectorAll( '.storage-disks li' ), item => item.textContent ) )
    .toEqual( [ ' 512 MB free of 1 GB: cache and censored videos' ] );
  expect( size( 'Previous cache folder' ) ).toBe( '1.5 GB' );
  expect( size( 'Setup downloads' ) ).toBe( '1.5 KB' );
  expect( row( 'Setup downloads' ).textContent ).toContain( 'Deleted after setup finished (1 MB freed).' );
  expect( size( 'Shared download cache' ) ).toBe( '900 B' );
  expect( size( 'Censored videos and photos' ) ).toBe( '1 TB' );
  expect( row( 'Shared download cache' ).querySelector( 'button' ) ).toBeNull();
  expect( row( 'Censored videos and photos' ).querySelector( 'button' ) ).toBeNull();

  const previous = row( 'Previous cache folder' );
  await click( button( previous, 'Clear' ) );
  expect( previous.querySelector( '[role="alert"] p' )?.textContent ).toBe(
    'Clear Previous cache folder (1.5 GB)? This work has to be done again.',
  );
  expect( clean ).not.toHaveBeenCalled();
  await click( button( previous, 'Keep' ) );
  expect( previous.querySelector( '[role="alert"]' ) ).toBeNull();
  expect( size( 'Previous cache folder' ) ).toBe( '1.5 GB' );
  expect( clean ).not.toHaveBeenCalled();

  await click( button( previous, 'Clear' ) );
  await click( button( previous.querySelector( '[role="alert"]' )!, 'Clear' ) );
  expect( clean ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
    data: { categories: [ 'previous_cache' ], confirm: true },
  } ) );
  expect( row( 'Previous cache folder' ) ).toBeUndefined();
  expect( host.querySelector( '.models-result' )?.textContent ).toBe(
    '1.5 GB moved to the trash. It can be put back from there.',
  );

  await click( button( row( 'Setup downloads' ), 'Clear' ) );
  expect( clean ).toHaveBeenNthCalledWith( 2, expect.objectContaining( {
    data: { categories: [ 'download_cache' ], confirm: false },
  } ) );
  expect( size( 'Setup downloads' ) ).toBe( '0 B' );
  expect( host.querySelector( '.models-result' )?.textContent ).toBe( '1.5 KB moved to the trash. It can be put back from there.' );
  expect( size( 'Shared download cache' ) ).toBe( '900 B' );
  expect( size( 'Censored videos and photos' ) ).toBe( '1 TB' );
  expect( usage ).toHaveBeenCalledTimes( 3 );
} );

test( 'setting and resetting the cache path send the selected path and explain when it takes effect', async () => {
  vi.useFakeTimers();
  const f = settingsFixture( { cache_dir: null } );
  const set = vi.fn( ( args ) => f.set( args ) );
  const reset = vi.fn( ( args ) => f.set( args ) );
  const host = await storage( () => ( { categories: [], disks: [], busy: false, cache_source: f.local.has( 'cache_dir' ) ? 'setting' : 'default' } ), {
    ...f.handlers,
    'engine_request/config.set': set, 'engine_request/config.reset': reset,
  } );
  const cache = host.querySelector( '[aria-labelledby="storage-cache"]' )!;
  const save = button( cache, 'Use this folder' );
  expect( cache.textContent ).toContain( "The cache is in the system's cache folder." );
  expect( save.disabled ).toBe( true );
  await change( cache.querySelector( 'input' )!, ' /scratch/new-cache  ' );
  expect( save.disabled ).toBe( true );
  await checkEdits();
  expect( set ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
    data: { values: { cache_dir: '/scratch/new-cache' }, dry_run: true, include_draft: true },
  } ) );
  await click( save );
  expect( set ).toHaveBeenCalledTimes( 2 );
  expect( set ).toHaveBeenLastCalledWith( expect.objectContaining( {
    data: { values: { cache_dir: '/scratch/new-cache' }, dry_run: false },
  } ) );
  expect( cache.querySelector( '[role="status"]' )?.textContent ).toBe( 'Saved. It takes effect when the app starts again.' );
  expect( cache.textContent ).toContain( 'The cache is in a folder you chose.' );
  expect( cache.textContent ).toContain( 'The old folder is then listed here to delete' );
  await click( button( cache, "Back to the system's folder" ) );
  await checkEdits();
  expect( reset ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
    data: { paths: [ 'cache_dir' ], dry_run: true, include_draft: true },
  } ) );
  await click( button( cache, 'Apply' ) );
  expect( reset ).toHaveBeenCalledTimes( 2 );
  expect( reset ).toHaveBeenLastCalledWith( expect.objectContaining( { data: { paths: [ 'cache_dir' ], dry_run: false } } ) );
  expect( cache.textContent ).toContain( "The cache is in the system's cache folder." );
} );

test( 'the cache path controlled by the environment cannot be edited in Storage', async () => {
  const host = await storage( () => ( { categories: [], disks: [], busy: false, cache_source: 'variable' } ), {} );
  const cache = host.querySelector( '[aria-labelledby="storage-cache"]' )!;
  expect( cache.textContent ).toContain( 'The cache folder is set by BETASUITE_CACHE_DIR, so it cannot be changed here.' );
  expect( cache.querySelector( 'input, button' ) ).toBeNull();
} );
