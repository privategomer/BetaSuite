import { expect, test, vi } from 'vitest';
import type { PackageSet, Probe, SetupProgress, SetupResult, SetupStatus } from '../../src/firstrun/api';
import { button, click } from './editing-controls';
import { ipc, render, send } from './harness';
import { defaultPerson, large, modelsFixture, small } from './models-fixture';
import { schema, settingsFixture } from './settings-fixture';

const gpuProbe: Probe = {
  platform: 'linux-x86_64', platform_supported: true, recommended: 'gpu',
  gpu: { name: 'Fixture GPU', driver: '550.0', supported: true },
  free_bytes: { runtime: null, cache: 4_000_000_000 },
  packages: {
    cpu: { requirements: 'cpu.txt', download_bytes: 400_000_000, disk_bytes: 900_000_000 },
    gpu: { requirements: 'gpu.txt', download_bytes: 5_600_000_000, disk_bytes: 11_000_000_000 },
  },
};
const fresh: SetupStatus = {
  first_run: true, running: false, venv_ready: false, package_set: null,
  completed_before: false, finished: null, error: null, log_folder: '/scratch/logs',
};

async function wizard( probe: Probe = gpuProbe, status: SetupStatus = fresh ) {
  vi.useFakeTimers();
  const start = vi.fn();
  const cancel = vi.fn();
  const finish = vi.fn( () => 5000 );
  const done = vi.fn();
  const models = modelsFixture( probe.recommended === 'gpu' );
  for ( const id of [ small, large, defaultPerson ] ) { models.setRow( id, 'installed' ); }
  const settings = settingsFixture( { items_to_censor: [], art_style: 'flat' }, schema.labels!.map( label => ( {
    label: label.id, available: true, rendered: false, window: false, fields: {},
  } ) ) );
  ipc( {
    ...models.handlers, ...settings.handlers, ui_ready: vi.fn(), set_unsaved: vi.fn(),
    setup_probe: () => probe, setup_status: () => status, setup_start: start, setup_cancel: cancel, setup_finish: finish,
  } );
  const { FirstRun } = await import( '../../src/firstrun/FirstRun' );
  const host = await render( <FirstRun onDone={done} /> );
  const radio = ( set: PackageSet ) => host.querySelector<HTMLInputElement>( `input[value="${set}"]` )!;
  const press = ( name: string ) => click( button( host, name ) );
  return { host, radio, press, start, cancel, finish, done, settings, models };
}

const progress = ( event: SetupProgress ) => send( 'setup-progress', event );
const result = ( event: SetupResult ) => send( 'setup-result', event );

test( 'GPU recommendation shows both estimates and updates the space warning on CPU selection', async () => {
  const { host, radio, press, start } = await wizard();
  expect( radio( 'gpu' ).checked ).toBe( true );
  const gpu = radio( 'gpu' ).closest( 'label' )!;
  expect( gpu.textContent ).toContain( 'Recommended for this computer' );
  expect( gpu.textContent ).toContain( 'Downloads about 5.6 GB; needs about 11 GB' );
  expect( radio( 'cpu' ).closest( 'label' )!.textContent ).toContain( 'Downloads about 400 MB; needs about 900 MB' );
  expect( host.querySelector( '[role="alert"]' )?.textContent ).toContain( '4 GB free, and setup needs about 11 GB' );
  await click( radio( 'cpu' ) );
  expect( host.querySelector( '[role="alert"]' ) ).toBeNull();
  await press( 'Set up' );
  expect( start ).toHaveBeenCalledExactlyOnceWith( { set: 'cpu' } );
} );

test.each( [
  { gpu: null, note: 'No NVIDIA graphics card was found' },
  { gpu: { name: 'Fixture GPU', driver: '524.0', supported: false }, note: 'driver (524.0) is too old' },
] )( 'CPU is recommended and GPU disabled for $note', async ( { gpu, note } ) => {
  const { host, radio } = await wizard( { ...gpuProbe, gpu, recommended: 'cpu', free_bytes: { runtime: 0, cache: null } } );
  expect( host.textContent ).toContain( note );
  expect( radio( 'cpu' ).checked ).toBe( true );
  expect( radio( 'cpu' ).closest( 'label' )!.textContent ).toContain( 'Recommended for this computer' );
  expect( radio( 'gpu' ).disabled ).toBe( true );
  expect( host.querySelector( '[role="alert"]' )?.textContent ).toContain( '0 byte free' );
} );

test( 'an unsupported platform explains why setup cannot start', async () => {
  const { host } = await wizard( { ...gpuProbe, platform: 'other', platform_supported: false, packages: null } );
  expect( host.querySelector( '[role="alert"]' )?.textContent ).toContain( 'cannot set itself up on this kind of computer (other)' );
  expect( host.querySelector( 'button' ) ).toBeNull();
} );

test( 'resume and Stop retain the previous CPU choice even on a GPU machine', async () => {
  const { host, radio, press, start, cancel } = await wizard( gpuProbe, { ...fresh, package_set: 'cpu' } );
  expect( host.textContent ).toContain( 'Setup did not finish last time' );
  expect( radio( 'cpu' ).checked ).toBe( true );
  await press( 'Continue setup' );
  await progress( { kind: 'step', step: 'uv', state: 'skipped' } );
  expect( host.querySelector( 'li' )?.textContent ).toBe( 'Installer toolDone' );
  await press( 'Stop' );
  expect( cancel ).toHaveBeenCalledTimes( 1 );
  expect( button( host, 'Stop' ).disabled ).toBe( true );
  await result( { ok: false, stopped: true } );
  expect( host.textContent ).toContain( 'Setup stopped. What it already downloaded is kept' );
  expect( radio( 'cpu' ).checked ).toBe( true );
  await press( 'Continue setup' );
  expect( start.mock.calls ).toEqual( [ [ { set: 'cpu' } ], [ { set: 'cpu' } ] ] );
  expect( button( host, 'Stop' ).disabled ).toBe( false );
} );

test( 'setup tracks ordered steps and byte estimates, then offers a coded GPU retry or CPU fallback', async () => {
  const { host, radio, press, start } = await wizard();
  await click( radio( 'cpu' ) );
  await click( radio( 'gpu' ) );
  await press( 'Set up' );
  const steps = [ 'uv', 'python', 'venv', 'packages' ] as const;
  const rows = Array.from( host.querySelectorAll( 'ol li' ) );
  expect( rows.map( row => row.firstElementChild?.textContent ) ).toEqual( [
    'Installer tool', 'Python', "The engine's Python environment", "The engine's packages",
  ] );
  for ( const [ index, step ] of steps.entries() ) {
    await progress( { kind: 'step', step, state: 'running' } );
    expect( host.querySelector( '[aria-current="step"]' ) ).toBe( rows[ index ] );
    expect( rows[ index ]?.textContent ).toContain( 'Working' );
    if ( step === 'uv' || step === 'packages' ) {
      await progress( { kind: 'bytes', step, bytes: 2300, total: 5000, estimate: step === 'packages' } );
      expect( rows[ index ]?.querySelector( 'progress' ) ).toMatchObject( { value: 2300, max: 5000 } );
      expect( rows[ index ]?.querySelector( 'progress' )?.parentElement?.textContent )
        .toBe( step === 'packages' ? 'About 2.3 kB of 5 kB' : '2.3 kB of 5 kB' );
    }
    if ( step !== 'packages' ) {
      await progress( { kind: 'step', step, state: 'done' } );
      expect( rows[ index ]?.textContent ).toContain( 'Done' );
      expect( host.querySelector( 'progress' ) ).toBeNull();
    }
  }
  const error = { code: 'ui.setup.tool_failed', params: { step: 'packages', exit_code: 3 } };
  await result( { ok: false, error } );
  expect( host.querySelector( '[role="alert"]' )?.textContent ).toContain( "The engine's packages could not be installed" );
  expect( host.textContent ).toContain( 'Code: ui.setup.tool_failed' );
  expect( host.textContent ).toContain( 'The app log is in /scratch/logs.' );
  expect( JSON.parse( host.querySelector( 'pre' )!.textContent ) ).toEqual( error );
  await press( 'Try again' );
  expect( host.querySelector( 'progress, [aria-current="step"]' ) ).toBeNull();
  await result( { ok: false, error } );
  await press( 'Set up for the processor instead' );
  expect( start.mock.calls ).toEqual( [ [ { set: 'gpu' } ], [ { set: 'gpu' } ], [ { set: 'cpu' } ] ] );
} );

test( 'a completed setup keeps the selected detector and settings across a runtime update', async () => {
  const { host, models, settings, finish } = await wizard( gpuProbe, { ...fresh, completed_before: true, running: true } );
  await result( { ok: true } );
  expect( models.handlers[ 'engine_request/models.list' ].mock.results[ 0 ]?.value.recommended.detector ).toBe( large );
  expect( models.use ).not.toHaveBeenCalled();
  expect( settings.set ).not.toHaveBeenCalled();
  expect( finish ).toHaveBeenCalledExactlyOnceWith( { model: small, hide: 'kept' } );
  expect( host.textContent ).toContain( 'Your settings are unchanged.' );
} );

test.each( [ 'skipped', 'chosen' ] )( 'an empty screen selection is %s with the correct local answer', async hide => {
  const { host, press, settings, models, finish, done } = await wizard(
    gpuProbe, { ...fresh, venv_ready: true, package_set: 'gpu' },
  );
  expect( models.use ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
    data: { id: large, gpu: true, dry_run: false },
  } ) );
  const defaults = [ 'exposed_vulva', 'exposed_breast' ];
  for ( const id of defaults ) {
    const input = host.querySelector<HTMLInputElement>( `[data-label="${id}"] input` )!;
    expect( input.checked ).toBe( true );
    await click( input );
  }
  expect( host.textContent ).toContain( 'Nothing chosen' );
  expect( settings.local.size ).toBe( 0 );
  expect( finish ).not.toHaveBeenCalled();
  await press( hide === 'skipped' ? 'Skip: hide exposed breasts and vulvas' : 'Done' );
  const expected = hide === 'skipped' ? defaults : [];
  expect( settings.local ).toEqual( new Map( [ [ 'items_to_censor', expected ] ] ) );
  expect( settings.handlers[ 'engine_request/config.get' ]().settings[ 0 ] ).toMatchObject( {
    path: 'items_to_censor', source: 'local', value: expected, default: [],
  } );
  expect( finish ).toHaveBeenCalledExactlyOnceWith( { model: large, hide } );
  await press( 'Start' );
  expect( done ).toHaveBeenCalledTimes( 1 );
} );
