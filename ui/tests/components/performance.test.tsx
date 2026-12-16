import { act } from 'react';
import { expect, test, vi } from 'vitest';
import type { Evidence, GovernorState, Machine, PlanStep, Sample } from '../../src/resources/api';
import { button, checkEdits, click } from './editing-controls';
import { settingsFixture } from './settings-fixture';
import { ipc, render, send } from './harness';

const idle: GovernorState = {
  worker_cap: null, priority: 'normal', pace: 0, reasons: [], guard: false, override: null,
  throttled: false, planned: null, running: null, enabled: true, active: false, memory_start_cap: null, time: 1,
};
const sample: Sample = {
  time: 1, memory_pressure: null, memory_available_mb: null, memory_total_mb: null,
  on_battery: null, battery_percent: null, cpu_percent: null, other_cpu_percent: null, own_cpu_percent: null,
  input_idle_seconds: null, gpu_percent: null, vram_used_mb: null, vram_total_mb: null, own_rss_mb: null,
  cache_free_bytes: null, outputs_free_bytes: null,
};
const machine: Machine = {
  os: { platform: 'linux', release: null },
  cpu: { model: 'Fixture CPU', threads: 8 },
  memory: { total_mb: 8192, available_mb: 4096, swap_mb: 0 },
  gpu: null, cuda_usable: false, battery: false, disks: [], safe_settings: [],
};
const evidence: Evidence = {
  runs: 5, measured: 3,
  bands: [ { band: 'fhd', runs: 3, detected_runs: 2, detect_speed: 1.5, render_fps: 48.4, total_speed: null } ],
  memory_capped: { runs: 2, of: 5 }, optimized: null, nudges: [],
};

async function performance( current = () => idle, handlers: Parameters<typeof ipc>[0] = {} ) {
  const config = settingsFixture( { gpu_enabled: 0 } ).handlers;
  ipc( {
    'engine_request/config.schema': config[ 'engine_request/config.schema' ],
    'engine_request/config.get': config[ 'engine_request/config.get' ],
    engine_status: () => ( { state: 'ready', pid: 42, version: '2.0.0', protocol: 1 } ),
    'engine_request/governor.get': current,
    'engine_request/config.pending': () => ( { pending: [] } ),
    'engine_request/resources.watch': ( { data } ) => ( {
      watching: ( data as { on: boolean } ).on, sample: null,
    } ),
    'engine_request/hw.detect': () => machine,
    'engine_request/perf.evidence': () => evidence,
    ui_log: vi.fn(),
    ...handlers,
  } );
  const { PerformanceView } = await import( '../../src/resources/PerformanceView' );
  const { StatusStrip } = await import( '../../src/components/StatusStrip' );
  const host = await render( <><PerformanceView /><StatusStrip /></> );
  return {
    footer: host.querySelector( 'footer' )!,
    section: ( name: string ) => host.querySelector( `[aria-labelledby="perf-${name}"]` )!,
  };
}

const event = ( name: string, data: unknown ) => send( 'engine-event', { name, data } );
const buttonNames = ( scope: ParentNode ) => Array.from( scope.querySelectorAll( 'button' ), item => item.textContent );

test( 'live resource and governor events explain a slowdown and distinguish zero from a missing reading', async () => {
  let governor = idle;
  const override = vi.fn( () => {
    governor = { ...governor, override: { scope: 'run', memory_guard: true }, priority: 'normal',
      throttled: false, worker_cap: null, reasons: [ { code: 'governor.override', params: {} } ] };
    return governor;
  } );
  const { footer, section } = await performance( () => governor, { 'engine_request/governor.override': override } );
  expect( footer.querySelector( '[data-state="slowed"]' ) ).toBeNull();
  await event( 'resource.sample', { ...sample, own_cpu_percent: 0, memory_available_mb: 1536, memory_total_mb: 8192,
    gpu_percent: 42, vram_used_mb: 512, vram_total_mb: 4096, cache_free_bytes: 2 ** 30,
  } satisfies Sample );
  expect( Array.from( section( 'live' ).querySelectorAll( 'li' ), row => row.textContent ) ).toEqual( [
    'Processor, this app0%', 'Processor, other programsnot known', 'Memory1.5 GB free',
    'Graphics card42%', 'Graphics memory512 MB of 4 GB',
  ] );
  expect( section( 'live' ).textContent ).toContain( '1 GB free for the cache.' );
  await event( 'job.progress', { job: 'fixture', file: 0, stage: 'render', done: 3, total: 9, rate: 2.45 } );

  governor = { ...idle, active: true, planned: 4, running: 2, worker_cap: 2,
    throttled: true, priority: 'low', reasons: [ { code: 'governor.busy', params: { other_cpu: 87 } } ],
  };
  await event( 'governor.change', governor );
  const decision = 'Slowed down: other programs are using 87% of the processor';
  expect( footer.querySelector( '[data-state="slowed"] span' )?.textContent ).toBe( decision );
  expect( section( 'governor' ).querySelector( '[role="status"]' )?.textContent ).toBe( decision );
  expect( Array.from( section( 'governor' ).querySelectorAll( 'li' ), row => row.textContent ) ).toEqual( [
    'other programs are using 87% of the processor', '2 of 4 render parts at a time',
    'Lower priority, so other programs come first',
  ] );
  expect( section( 'speed' ).textContent ).toContain( '2 render parts running, 2 allowed, 4 planned' );
  expect( section( 'speed' ).querySelector( 'li' )?.textContent ).toBe( 'render: 2.5 a second (3 of 9)' );
  expect( section( 'history' ).querySelector( 'li' )?.textContent ).toContain( decision );

  await click( button( footer, 'Full speed anyway' ) );
  expect( override ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
    data: { scope: 'run', memory_guard: true },
  } ) );
  expect( footer.querySelector( '[data-state="full"] span' )?.textContent ).toBe( 'Running at full speed, as you asked' );
} );

test( 'an ordinary override keeps the severe memory guard until the separate warned override is confirmed', async () => {
  let governor: GovernorState = {
    ...idle, active: true, throttled: true, guard: true, worker_cap: 1, planned: 4, running: 1, priority: 'low',
    reasons: [ { code: 'governor.memory_severe', params: { available_mb: 250 } } ],
  };
  const override = vi.fn( ( { data } ) => {
    const request = data as NonNullable<GovernorState['override']>;
    governor = request.memory_guard
      ? { ...governor, override: request, priority: 'normal' }
      : { ...governor, override: request, guard: false, throttled: false, worker_cap: null, running: 4 };
    return governor;
  } );
  const { footer, section } = await performance( () => governor, { 'engine_request/governor.override': override } );
  const controls = section( 'governor' );
  await click( button( controls, 'Full speed until the app closes' ) );
  expect( override ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
    data: { scope: 'session', memory_guard: true },
  } ) );
  expect( footer.textContent ).toContain( 'Slowed down: memory is very low' );
  expect( footer.querySelector( '[data-state="slowed"] .status-detail' )?.textContent ).toBe(
    'Memory is very low, so one part renders at a time. The Performance page can turn this off too.',
  );
  expect( controls.querySelector( '.perf-guard' )?.textContent ).toContain(
    'This stays even at full speed: running out of memory gets a run stopped',
  );
  expect( section( 'speed' ).textContent ).toContain( '1 render parts running, 1 allowed, 4 planned' );
  await click( button( controls, 'Also ignore low memory' ) );
  expect( controls.querySelector( '[role="alert"]' )?.textContent ).toContain( 'the work in progress is lost' );
  await click( button( controls, 'Keep the memory guard' ) );
  expect( controls.querySelector( '[role="alert"]' ) ).toBeNull();
  expect( override ).toHaveBeenCalledTimes( 1 );

  await click( button( controls, 'Also ignore low memory' ) );
  await click( button( controls, 'Ignore low memory' ) );
  expect( override ).toHaveBeenNthCalledWith( 2, expect.objectContaining( {
    data: { scope: 'session', memory_guard: false },
  } ) );
  expect( controls.querySelector( '.perf-guard' ) ).toBeNull();
  expect( section( 'speed' ).textContent ).toContain( '4 render parts running, 4 allowed, 4 planned' );
} );

test( 'the governor switch changes the live state and explains a deferred save', async () => {
  let governor: GovernorState = { ...idle, active: true };
  const enable = vi.fn( ( { data } ) => {
    governor = { ...governor, enabled: ( data as { on: boolean } ).on };
    return { ...governor, saved: governor.active ? 'after_jobs' : 'now' };
  } );
  const { section } = await performance( () => governor, { 'engine_request/governor.enable': enable } );
  const controls = section( 'governor' );
  const toggle = controls.querySelector<HTMLInputElement>( 'input[type="checkbox"]' )!;
  expect( toggle.labels?.[ 0 ]?.textContent ).toBe( 'Slow down when the computer needs it' );
  const review = controls.querySelector( 'dialog' )!;
  review.showModal = () => { review.open = true; };
  review.close = () => { review.open = false; };
  await click( toggle );
  expect( review.open ).toBe( true );
  expect( review.textContent ).toContain( 'Turn off automatic slowing' );
  expect( review.textContent ).toContain( 'takes effect immediately and saves your preference' );
  expect( review.textContent ).toContain( 'No videos are regenerated' );
  await click( button( review, 'Cancel' ) );
  expect( review.open ).toBe( false );
  expect( enable ).not.toHaveBeenCalled();
  expect( toggle.checked ).toBe( true );
  await click( toggle );
  expect( enable ).not.toHaveBeenCalled();
  await click( button( review, 'Apply' ) );
  expect( enable ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { on: false } } ) );
  expect( toggle.checked ).toBe( false );
  expect( controls.querySelector( '.perf-state' )?.textContent ).toBe( 'Running at full speed: slowing down is off' );
  expect( controls.querySelector( '.models-result[role="status"]' )?.textContent ).toBe(
    'Changed now. The setting is saved when your jobs finish.',
  );

  governor = { ...governor, active: false, time: 2 };
  await event( 'governor.change', governor );
  await click( toggle );
  expect( review.textContent ).toContain( 'Turn on automatic slowing' );
  expect( enable ).toHaveBeenCalledTimes( 1 );
  await click( button( review, 'Apply' ) );
  expect( enable ).toHaveBeenNthCalledWith( 2, expect.objectContaining( { data: { on: true } } ) );
  expect( toggle.checked ).toBe( true );
  expect( controls.querySelector( '.perf-state' )?.textContent ).toBe( 'Nothing is running. A run would start at full speed.' );
  expect( controls.querySelector( '.models-result' ) ).toBeNull();
} );

test( 'a memory cap at render start explains the narrower plan without offering a cap override', async () => {
  const { footer, section } = await performance();
  const capped: GovernorState = {
    ...idle, active: true, running: 1, planned: 1,
    memory_start_cap: { workers: 1, wanted: 8, available_mb: 1400 },
  };
  await event( 'governor.change', capped );
  const explanation = 'Fewer render parts: memory was short when this render started (1 of 8 at a time)';
  const item = footer.querySelector( '[data-state="slowed"]' )!;
  const controls = section( 'governor' );
  expect( item.textContent ).toBe( explanation );
  expect( buttonNames( item ) ).toEqual( [] );
  expect( controls.querySelector( '[role="status"]' )?.textContent ).toBe( explanation );
  expect( controls.querySelector( '.perf-levers li' )?.textContent ).toBe( '1 of 8 render parts at a time' );
  // The ordinary governor controls remain, even though they cannot widen this render.
  expect( buttonNames( controls ) ).toEqual( [ 'Full speed for this run', 'Full speed until the app closes' ] );
  await event( 'governor.change', { ...capped, override: { scope: 'run', memory_guard: false } } );
  expect( controls.querySelector( '[role="status"]' )?.textContent ).toBe( explanation );
  expect( buttonNames( controls ) ).toEqual( [ 'Let it slow down again' ] );
  await event( 'governor.change', idle );
  expect( footer.querySelector( '[data-state="slowed"]' ) ).toBeNull();
} );

test( 'Optimize shows evidence, stops without applying, and waits for the proposal cost before Apply', async () => {
  const plan: PlanStep[] = [
    { stage: 'detect', run: true, narrow: true, code: 'perf.steady_evidence' },
    { stage: 'encode', run: false, narrow: false, code: 'perf.encode_settled' },
  ];
  const optimize = vi.fn( () => ( { plan, narrow: [ 'detect' ] } ) );
  const stop = vi.fn( () => ( { cancelled: true } ) );
  const apply = vi.fn( () => ( { applied: [ 'video_censor_fps' ] } ) );
  let costReady!: ( value: unknown ) => void;
  const check = vi.fn( () => new Promise( resolve => { costReady = resolve; } ) );
  const { section } = await performance( undefined, {
    'engine_request/perf.optimize': optimize,
    'engine_request/perf.optimize_cancel': stop,
    'engine_request/perf.optimize_apply': apply,
    'engine_request/config.set': check,
  } );
  const past = section( 'runs' );
  expect( past.textContent ).toContain( '5 runs on this computer, 3 at the settings in use' );
  expect( Array.from( past.querySelectorAll( 'tbody tr > *' ), cell => cell.textContent ) )
    .toEqual( [ '1080p', '3', '1.5x real time', '48 frames a second', 'not known' ] );
  expect( past.textContent ).toContain( 'Memory limited the render in 2 of the last 5 runs.' );
  const panel = section( 'optimize' );
  await click( button( panel, 'Optimize' ) );
  expect( optimize ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { full: false, force: false } } ) );
  expect( Array.from( panel.querySelectorAll( 'li' ), row => row.textContent ) ).toEqual( [
    'Detection batch: only values near the ones in use past runs are steady at these settings',
    'Encoder: skipped measured before with the same encoder',
  ] );

  const progress = { state: 'running', stage: 'detect', done: 1, total: 3 };
  await event( 'perf.optimize_progress', progress );
  expect( panel.querySelector( 'progress' ) ).toMatchObject( { value: 1, max: 3 } );
  expect( panel.querySelector( 'progress' )?.parentElement?.textContent ).toBe( ' Step 1 of 3' );
  await click( button( panel, 'Stop' ) );
  expect( stop ).toHaveBeenCalledOnce();
  await event( 'perf.optimize_progress', { ...progress, state: 'cancelled' } );
  expect( panel.textContent ).toContain( 'Stopped. Nothing was changed.' );
  expect( panel.querySelector( 'progress' ) ).toBeNull();
  expect( check ).not.toHaveBeenCalled();
  expect( apply ).not.toHaveBeenCalled();

  await click( button( panel, 'Optimize' ) );
  await event( 'perf.optimize_progress', { ...progress, state: 'finished', done: 3,
    proposal: [ { setting: 'video_censor_fps', value: 12, current: 10 } ],
  } );
  expect( Array.from( panel.querySelectorAll( 'tbody tr > *' ), cell => cell.textContent ) )
    .toEqual( [ 'video_censor_fps', '10', '12' ] );
  expect( button( panel, 'Apply' ).disabled ).toBe( true );
  expect( check ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
    data: { values: { video_censor_fps: 12 }, dry_run: true },
  } ) );
  await act( () => { costReady( { written: false, dry_run: true, moves: [ 'detection' ], may_move: [] } ); } );
  expect( panel.querySelector( '.cost-notice' )?.textContent ).toContain( 'Every video is detected again' );
  await click( button( panel, 'Apply' ) );
  expect( apply ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: {} } ) );
  expect( panel.querySelector( '.models-result' )?.textContent ).toBe( 'One setting changed.' );
  expect( check ).toHaveBeenCalledTimes( 1 );
} );

test( 'hardware and past run fixes share a guarded review and discard or apply together', async () => {
  vi.useFakeTimers();
  const f = settingsFixture( { gpu_enabled: 0, video_censor_fps: 10, encode_crf: 17 } );
  const values = { video_censor_fps: 15, encode_crf: 20 };
  const { section } = await performance( () => idle, {
    ...f.handlers,
    'engine_request/hw.detect': () => ( { ...machine, safe_settings: [ { code: 'hw.gpu_usable', setting: 'gpu_enabled', value: 1 } ] } ),
    'engine_request/perf.evidence': () => ( { ...evidence, nudges: [
      { code: 'perf.memory_capped', params: { runs: 2, of: 5 }, action: { kind: 'set', values } },
    ] } ),
  } );
  const { getGuard } = await import( '../../src/unsaved' );
  const bar = () => section( 'pc' ).parentElement!.querySelector( '.draft-bar' )!;
  for ( const action of [ 'Discard', 'Apply' ] ) {
    await click( button( section( 'pc' ), 'Fix it' ) );
    expect( getGuard()?.count ).toBe( 1 );
    await click( button( section( 'runs' ), 'Fix it' ) );
    expect( getGuard()?.count ).toBe( 3 );
    expect( button( bar(), 'Apply' ).disabled ).toBe( true );
    await checkEdits();
    expect( f.set ).toHaveBeenLastCalledWith( expect.objectContaining( {
      data: { values: { gpu_enabled: 1, ...values }, dry_run: true, include_draft: true },
    } ) );
    expect( bar().textContent ).toContain( 'Every video is detected again' );
    expect( bar().textContent ).toContain( 'Every video is encoded again' );
    expect( f.local.size ).toBe( 0 );
    await click( button( bar(), action ) );
    expect( getGuard() ).toBeNull();
  }
  expect( f.set ).toHaveBeenCalledTimes( 3 );
  expect( Object.fromEntries( f.local ) ).toEqual( { gpu_enabled: 1, ...values } );
} );
