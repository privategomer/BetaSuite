import { act } from 'react';
import { expect, test, vi } from 'vitest';
import errorsCatalog from '../../../i18n/en-US/errors.json';
import type { PackageSet, Probe, SetupProgress, SetupResult, SetupStatus } from '../../src/firstrun/api';
import type { ModelsList } from '../../src/models/api';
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

async function wizard( probe: Probe = gpuProbe, status: SetupStatus = fresh, overrides: Parameters<typeof ipc>[0] = {} ) {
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
    ...overrides,
  } );
  const { FirstRun } = await import( '../../src/firstrun/FirstRun' );
  const host = await render( <FirstRun onDone={done} /> );
  const radio = ( set: PackageSet ) => host.querySelector<HTMLInputElement>( `input[value="${set}"]` )!;
  const press = ( name: string ) => click( button( host, name ) );
  return { host, radio, press, start, cancel, finish, done, settings, models };
}

const progress = ( event: SetupProgress ) => send( 'setup-progress', event );
const result = ( event: SetupResult ) => send( 'setup-result', event );
const modelState = ( id: string, state: string, error = {} ) => send( 'engine-event', {
  name: 'models.state', data: { id, state, ...error },
} );
const rawFailure = 'private native failure detail';

function deferred<T>() {
  let resolve!: ( value: T ) => void;
  let reject!: ( reason: unknown ) => void;
  const promise = new Promise<T>( ( yes, no ) => { resolve = yes; reject = no; } );
  return { promise, resolve, reject };
}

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

test( 'setup provides a keyboard scroll target containing the chooser and its answers', async () => {
  const { host } = await wizard( gpuProbe, { ...fresh, venv_ready: true, package_set: 'gpu' } );
  const main = host.querySelector( 'main' )!;
  const title = main.querySelector( '#firstrun-hide-title' )!;
  const chooser = title.closest( 'section' )!;
  expect( main.tabIndex ).toBe( 0 );
  main.focus();
  expect( document.activeElement ).toBe( main );
  expect( chooser.contains( button( host, 'Done' ) ) ).toBe( true );
  expect( chooser.contains( button( host, 'Skip: hide exposed breasts and vulvas' ) ) ).toBe( true );
  const choices = title.closest<HTMLElement>( '[role="region"]' )!;
  expect( choices.tabIndex ).toBe( 0 );
  choices.focus();
  expect( document.activeElement ).toBe( choices );
  expect( choices.querySelector( '[data-label] input' ) ).not.toBeNull();
  expect( choices.contains( button( host, 'Done' ) ) ).toBe( false );
  expect( choices.contains( button( host, 'Skip: hide exposed breasts and vulvas' ) ) ).toBe( false );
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

test.each( [
  { gpu: null, note: 'No NVIDIA graphics card was found', free: 4_000_000_000 },
  { gpu: { name: 'Fixture GPU', driver: '524.0', supported: false }, note: 'driver (524.0) is too old', free: 800_000_000 },
] )( 'a resumed GPU selection falls back to CPU and uses its disk requirement for $note', async ( { gpu, note, free } ) => {
  const { host, radio, press, start } = await wizard( {
    ...gpuProbe, gpu, recommended: 'cpu', free_bytes: { runtime: free, cache: null },
  }, { ...fresh, package_set: 'gpu' } );
  expect( host.textContent ).toContain( note );
  expect( radio( 'gpu' ) ).toMatchObject( { checked: false, disabled: true } );
  expect( radio( 'cpu' ) ).toMatchObject( { checked: true, disabled: false } );
  expect( radio( 'cpu' ).closest( 'label' )!.textContent ).toContain( 'Downloads about 400 MB; needs about 900 MB' );
  const alert = host.querySelector( '[role="alert"]' );
  if ( free === 800_000_000 ) {
    expect( alert?.textContent ).toContain( '800 MB free, and setup needs about 900 MB' );
  } else {
    expect( alert ).toBeNull();
  }
  expect( start ).not.toHaveBeenCalled();
  await press( 'Continue setup' );
  expect( start ).toHaveBeenCalledExactlyOnceWith( { set: 'cpu' } );
} );

test( 'a resumed GPU choice remains selected when it is still eligible', async () => {
  const { host, radio, press, start } = await wizard( gpuProbe, { ...fresh, package_set: 'gpu' } );
  expect( radio( 'gpu' ) ).toMatchObject( { checked: true, disabled: false } );
  expect( radio( 'cpu' ).checked ).toBe( false );
  expect( host.querySelector( '[role="alert"]' )?.textContent ).toContain( '4 GB free, and setup needs about 11 GB' );
  expect( start ).not.toHaveBeenCalled();
  await press( 'Continue setup' );
  expect( start ).toHaveBeenCalledExactlyOnceWith( { set: 'gpu' } );
} );

test( 'a rejected hardware probe leaves a processor choice and explains the failed check', async () => {
  const { host, radio, press, start } = await wizard( gpuProbe, { ...fresh, package_set: 'gpu' }, {
    setup_probe: () => Promise.reject( { code: 'ui.setup.io_failed', params: { step: 'probe', os_error: rawFailure } } ),
  } );
  expect( host.textContent ).toContain( 'BetaSuite could not check this computer for a supported graphics card' );
  expect( host.textContent ).not.toContain( 'No NVIDIA graphics card was found' );
  expect( host.textContent ).not.toContain( rawFailure );
  expect( radio( 'gpu' ) ).toMatchObject( { checked: false, disabled: true } );
  expect( radio( 'cpu' ) ).toMatchObject( { checked: true, disabled: false } );
  expect( start ).not.toHaveBeenCalled();
  await press( 'Continue setup' );
  expect( start ).toHaveBeenCalledExactlyOnceWith( { set: 'cpu' } );
} );

test( 'status transport and coded failures recover through Back and Try again', async () => {
  const status = vi.fn( () => Promise.resolve( fresh ) )
    .mockRejectedValueOnce( rawFailure )
    .mockRejectedValueOnce( { code: 'ui.setup.pins_invalid', params: { detail: rawFailure } } );
  const probe = vi.fn( () => gpuProbe );
  const { host, radio, press, start } = await wizard( gpuProbe, fresh, { setup_status: status, setup_probe: probe } );
  const alert = () => host.querySelector( '[role="alert"]' )?.textContent;
  expect( alert() ).toBe( 'Something went wrong (code unknown). The app log has details.' );
  expect( host.textContent ).not.toContain( rawFailure );
  expect( probe ).not.toHaveBeenCalled();
  await press( 'Back' );
  expect( status ).toHaveBeenCalledTimes( 2 );
  expect( alert() ).toBe( "The app's list of what to install is missing or damaged. Reinstall the app." );
  expect( host.textContent ).toContain( 'Code: ui.setup.pins_invalid' );
  expect( host.textContent ).not.toContain( rawFailure );
  await press( 'Try again' );
  expect( status ).toHaveBeenCalledTimes( 3 );
  expect( probe ).toHaveBeenCalledTimes( 1 );
  expect( radio( 'gpu' ).checked ).toBe( true );
  expect( host.textContent ).not.toContain( 'Code: ui.setup.pins_invalid' );
  expect( start ).not.toHaveBeenCalled();
} );

test( 'a setup result received during status recovery takes precedence over the running snapshot', async () => {
  const pending = deferred<SetupStatus>();
  const status = vi.fn( () => pending.promise ).mockRejectedValueOnce( rawFailure );
  const { host, press } = await wizard( gpuProbe, fresh, { setup_status: status } );
  await press( 'Back' );
  expect( host.textContent ).toContain( 'Checking what is already set up' );
  await result( { ok: true } );
  await act( () => { pending.resolve( { ...fresh, running: true, package_set: 'gpu' } ); } );
  expect( host.textContent ).toContain( 'What do you want hidden?' );
  expect( host.textContent ).not.toContain( 'Checking what is already set up' );
} );

test( 'finish failure retries cleanup alone, clears old errors and keeps the saved choices', async () => {
  const pending = deferred<number>();
  const install = vi.fn();
  const finish = vi.fn( () => Promise.resolve( 5000 ) )
    .mockRejectedValueOnce( { code: 'ui.setup.io_failed', params: { step: 'finish', os_error: 'permission denied' } } )
    .mockImplementationOnce( () => pending.promise );
  const { host, press, settings, models, start } = await wizard( gpuProbe, {
    ...fresh, venv_ready: true, package_set: 'gpu',
  }, { setup_finish: finish, 'engine_request/models.install': install } );
  await press( 'Skip: hide exposed breasts and vulvas' );
  const alert = () => host.querySelector( '[role="alert"]' )?.textContent;
  expect( alert() ).toContain( 'Setup could not write its files (permission denied)' );
  const retry = button( host, 'Try again' );
  await act( () => { retry.click(); retry.click(); } );
  expect( finish ).toHaveBeenCalledTimes( 2 );
  expect( alert() ).toBeUndefined();
  await act( () => { pending.reject( rawFailure ); } );
  expect( alert() ).toBe( 'Something went wrong (code unknown). The app log has details.' );
  expect( host.textContent ).not.toContain( rawFailure );
  await press( 'Try again' );
  expect( host.textContent ).toContain( 'BetaSuite is ready' );
  expect( alert() ).toBeUndefined();
  expect( host.textContent ).not.toContain( 'Try again' );
  const payload = { model: large, hide: 'skipped' };
  expect( finish.mock.calls ).toEqual( [ [ payload ], [ payload ], [ payload ] ] );
  expect( settings.set ).toHaveBeenCalledTimes( 1 );
  expect( models.use ).toHaveBeenCalledTimes( 1 );
  expect( start ).not.toHaveBeenCalled();
  expect( install ).not.toHaveBeenCalled();
} );

async function downloadingPerson() {
  const list = vi.fn<() => ModelsList | Promise<ModelsList>>();
  const install = vi.fn();
  const view = await wizard( gpuProbe, { ...fresh, running: true }, {
    'engine_request/models.list': list, 'engine_request/models.install': install,
  } );
  const snapshot = view.models.handlers[ 'engine_request/models.list' ];
  list.mockImplementation( snapshot );
  view.models.setRow( defaultPerson, 'absent' );
  await result( { ok: true } );
  expect( install ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { id: defaultPerson } } ) );
  await view.press( 'Skip: hide exposed breasts and vulvas' );
  expect( view.finish ).not.toHaveBeenCalled();
  return { ...view, list, snapshot, install };
}

test.each( [ 'rejected', 'downloading', 'installed' ] )( 'model list reports %s after the reverse-mode installed event', async observation => {
  const { host, press, list, models, install, finish } = await downloadingPerson();
  if ( observation === 'rejected' ) {
    list.mockImplementationOnce( () => { throw new Error( rawFailure ); } );
  }
  models.setRow( defaultPerson, observation === 'downloading' ? 'downloading' : 'installed' );
  const reads = list.mock.calls.length;
  await modelState( defaultPerson, 'installed' );
  expect( list ).toHaveBeenCalledTimes( reads + 1 );
  if ( observation !== 'installed' ) {
    expect( finish ).not.toHaveBeenCalled();
    expect( host.textContent ).toContain( 'Could not confirm that the reverse-mode model is installed' );
    expect( host.textContent ).not.toContain( 'Downloading the reverse-mode model' );
    expect( host.textContent ).not.toContain( rawFailure );
    if ( observation === 'downloading' ) {
      await press( 'Check again' );
      expect( list ).toHaveBeenCalledTimes( reads + 2 );
      expect( install ).toHaveBeenCalledTimes( 1 );
      expect( finish ).not.toHaveBeenCalled();
    }
    models.setRow( defaultPerson, 'installed' );
    await press( 'Check again' );
    expect( list ).toHaveBeenCalledTimes( reads + ( observation === 'downloading' ? 3 : 2 ) );
  }
  expect( install ).toHaveBeenCalledTimes( 1 );
  expect( finish ).toHaveBeenCalledExactlyOnceWith( { model: large, hide: 'skipped' } );
  expect( host.textContent ).toContain( 'BetaSuite is ready' );
  expect( host.textContent ).not.toContain( 'Check again' );
} );

test( 'a late model status response cannot replace a download failure or its retry', async () => {
  const { host, press, list, snapshot, models, install, finish } = await downloadingPerson();
  const pending = deferred<ModelsList>();
  list.mockImplementationOnce( () => pending.promise );
  await modelState( defaultPerson, 'installed' );
  await modelState( defaultPerson, 'failed', { code: 'model.download_failed', params: { reason: 'network' } } );
  models.setRow( defaultPerson, 'installed' );
  await act( () => { pending.resolve( snapshot() ); } );
  expect( host.textContent ).toContain( 'The download stopped because the connection was lost' );
  expect( finish ).not.toHaveBeenCalled();
  expect( install ).toHaveBeenCalledTimes( 1 );
  models.setRow( defaultPerson, 'partial' );
  await press( 'Try again' );
  expect( install ).toHaveBeenCalledTimes( 2 );
  expect( host.textContent ).not.toContain( 'The download stopped because the connection was lost' );
  models.setRow( defaultPerson, 'installed' );
  await modelState( defaultPerson, 'installed' );
  expect( finish ).toHaveBeenCalledExactlyOnceWith( { model: large, hide: 'skipped' } );
} );

test( 'detector activation confirms the file even while the list still reports a download', async () => {
  const install = vi.fn();
  const { host, press, models, finish } = await wizard( gpuProbe, { ...fresh, running: true }, {
    'engine_request/models.install': install,
  } );
  models.setRow( large, 'absent' );
  await result( { ok: true } );
  await press( 'Skip: hide exposed breasts and vulvas' );
  expect( install ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { id: large } } ) );
  expect( finish ).not.toHaveBeenCalled();
  models.setRow( large, 'downloading' );
  await modelState( large, 'installed' );
  expect( models.use ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
    data: { id: large, gpu: true, dry_run: false },
  } ) );
  expect( finish ).toHaveBeenCalledExactlyOnceWith( { model: large, hide: 'skipped' } );
  expect( host.textContent ).toContain( 'BetaSuite is ready' );
} );

test( 'errorText supplies missing codes and keeps catalog messages for valid errors', async () => {
  const writeLog = vi.fn();
  ipc( { ui_log: writeLog } );
  const { errorText } = await import( '../../src/i18n/errors' );
  expect( errorText( { code: 'unknown', params: {} } ) ).toBe( 'Something went wrong (code unknown). The app log has details.' );
  expect( errorText( { code: 'setup.future_code', params: { detail: rawFailure } } ) )
    .toBe( 'Something went wrong (code setup.future_code). The app log has details.' );
  expect( writeLog ).not.toHaveBeenCalled();
  expect( errorText( { code: 'ui.setup.disk_full', params: { needed_gb: 11, free_gb: 4 } } ) )
    .toBe( 'Setup needs about 11 GB free on this disk, and it has 4 GB. Free some space, then try again.' );
  expect( errorText( { code: 'ui.setup.disk_full', params: { detail: rawFailure } } ) )
    .toBe( 'Something went wrong (code ui.setup.disk_full). The app log has details.' );
  expect( errorText( { code: 'ui.engine.hello_failed', params: { code: 'protocol.unsupported_version' } } ) )
    .toContain( 'The engine started but would not connect (protocol.unsupported_version)' );
  const recovery = errorText( { code: 'job.nothing_to_render', params: {} } );
  expect( recovery ).toBe( errorsCatalog[ 'error.job.nothing_to_render' ] );
  expect( recovery )
    .toContain( 'In What to hide, choose at least one part the selected model can find' );
  expect( recovery ).toMatch( /\bIn Reverse mode\b[^.]*\b(?:hide|censor)\b/i );
  expect( recovery ).toMatch( /\bdetectable part\b[^,.]*\btrigger\b/i );
  expect( recovery ).toContain( 'keep the whole-picture effect on without a qualifying trigger, set “Frames with nothing found” to obscure' );
} );

test( 'nothing to render recovery names the current setup actions', () => {
  expect( errorsCatalog[ 'error.job.nothing_to_render' ] ).toBe( [
    'This job has nothing it can hide.',
    'In What to hide, choose at least one part the selected model can find.',
    'In Reverse mode, select Censor this part or Trigger effect on a detectable part. Check clear window activation under Customize,',
    'or add a detectable part to Trigger parts.',
    'To keep the whole-picture effect on without a qualifying trigger, set “Frames with nothing found” to obscure.',
    'Apply your changes and try again.',
  ].join( ' ' ) );
} );
