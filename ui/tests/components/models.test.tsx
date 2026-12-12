import { expect, test, vi } from 'vitest';
import catalog from '../../../assets/models/catalog.json';
import type { ModelKind, ModelRow, ModelsList } from '../../src/models/api';
import { button, click } from './editing-controls';
import { ipc, render, send } from './harness';

const small = 'nudenet-320n';
const large = 'nudenet-640m';
const older = 'nudenet-retinanet';
const finished = { dry_run: false, written: true, moves: [ 'detection' ], may_move: [] };

function modelsFixture( hasGpu = false, selected = small ) {
  let rows: ModelRow[] = catalog.models.map( row => ( {
    id: row.id, kind: row.kind as ModelKind, variant: row.variant, backend: row.backend,
    size: row.size, bytes: 0, state: 'absent', license: catalog.licenses[ row.license as keyof typeof catalog.licenses ],
  } ) );
  let inUse = selected;
  let gpu = { usable: hasGpu, enabled: false, name: hasGpu ? 'Fixture GPU' : null };
  const setRow = ( id: string, state: ModelRow['state'], bytes = 0 ) => {
    rows = rows.map( row => row.id === id ? { ...row, state, bytes: state === 'installed' ? row.size : bytes } : row );
  };
  const list = vi.fn( (): ModelsList => ( {
    models: rows,
    in_use: { detector: inUse, person: 'rf-detr-seg-nano' },
    custom: {},
    recommended: hasGpu ? { detector: large, reason: 'gpu' } : { detector: small, reason: 'cpu' },
    gpu,
  } ) );
  const use = vi.fn( ( { data } ) => {
    const request = data as { id: string; gpu: boolean };
    inUse = request.id;
    if ( request.gpu ) { gpu = { ...gpu, enabled: true }; }
    return finished;
  } );
  return {
    setRow, list, use, handlers: {
      engine_status: () => ( { state: 'ready', pid: 42, version: '2.0.0', protocol: 1 } ),
      'engine_request/models.list': list,
      'engine_request/models.use': use,
      'engine_request/governor.get': () => ( { active: false, history: [] } ),
      'engine_request/config.pending': () => ( { pending: [] } ),
      ui_log: vi.fn(),
    },
  };
}

async function models( handlers: Parameters<typeof ipc>[0] ) {
  ipc( handlers );
  const { ModelsView } = await import( '../../src/models/ModelsView' );
  const { StatusStrip } = await import( '../../src/components/StatusStrip' );
  const host = await render( <><ModelsView /><StatusStrip /></> );
  return {
    host,
    row: ( id: string ) => host.querySelector( `[aria-labelledby="model-${id}"]` )!,
    footer: host.querySelector( 'footer' )!,
  };
}

const state = ( id: string, next: string, error = {} ) => send( 'engine-event', {
  name: 'models.state', data: { id, state: next, ...error },
} );
const names = ( node: ParentNode ) => Array.from( node.querySelectorAll( 'button' ), item => item.textContent );

test( 'all catalog rows show their settings names and a selected missing model is distinct from one in use', async () => {
  const fixture = modelsFixture();
  fixture.setRow( older, 'installed' );
  const { host, row } = await models( fixture.handlers );
  expect( Array.from( host.querySelectorAll( '.model-row' ), item => [
    item.querySelector( 'h4' )?.textContent,
    item.querySelectorAll( '.model-facts' )[ 1 ]?.textContent,
  ] ) ).toEqual( [
    [ 'NudeNet 320n', 'In settings: nudenet_v3, 320n' ],
    [ 'NudeNet 640m', 'In settings: nudenet_v3, 640m' ],
    [ 'NudeNet RetinaNet', 'In settings: retinanet_v2' ],
    [ 'YOLO11 outlines, small', 'In settings: yolo11_seg, n' ],
    [ 'YOLO11 outlines, medium', 'In settings: yolo11_seg, s' ],
    [ 'YOLO11 outlines, large', 'In settings: yolo11_seg, m' ],
    [ 'RF-DETR outlines, small', 'In settings: rf_detr_seg, nano' ],
    [ 'RF-DETR outlines, medium', 'In settings: rf_detr_seg, small' ],
    [ 'RF-DETR outlines, large', 'In settings: rf_detr_seg, medium' ],
  ] );
  expect( row( small ).querySelector( '.badge.missing' )?.textContent ).toBe( 'Selected, not installed' );
  expect( row( small ).querySelector( '.badge.in-use' ) ).toBeNull();
  expect( names( row( small ) ) ).toEqual( [ 'Install' ] );
  expect( names( row( older ) ) ).toEqual( [ 'Use', 'Remove' ] );

  await click( button( row( older ), 'Use' ) );
  expect( fixture.use ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
    data: { id: older, gpu: false, dry_run: false },
  } ) );
  expect( row( older ).querySelector( '.badge.in-use' )?.textContent ).toBe( 'In use' );
  expect( row( older ).textContent ).toContain( 'Switch to another model to remove this one.' );
  expect( names( row( older ) ) ).toEqual( [] );
  expect( row( small ).querySelector( '.badge.missing' ) ).toBeNull();
} );

test.each( [ false, true ] )( 'install and use waits for verified installation and follows through with GPU usable=%s', async hasGpu => {
  const fixture = modelsFixture( hasGpu, older );
  fixture.setRow( older, 'installed' );
  const id = hasGpu ? large : small;
  const name = hasGpu ? 'NudeNet 640m' : 'NudeNet 320n';
  const install = vi.fn( () => ( { id, queued: true } ) );
  const { host, row, footer } = await models( { ...fixture.handlers, 'engine_request/models.install': install } );
  const recommendation = host.querySelector( '.models-recommend' )!;
  expect( recommendation.querySelector( 'h3' )?.textContent ).toBe( `Recommended for this PC: ${name}` );
  expect( recommendation.querySelector( 'p' )?.textContent ).toBe( hasGpu
    ? 'Your NVIDIA GPU (Fixture GPU) runs the most accurate detector quickly.'
    : 'Without a GPU, this detector keeps runs at a usable speed.' );
  expect( host.querySelector( '.models-notice' )?.textContent ).toContain( hasGpu
    ? 'detection runs on the processor'
    : 'NudeNet RetinaNet is several times slower without a GPU. NudeNet 320n is recommended for this PC.' );
  await click( button( recommendation, 'Install and use' ) );
  expect( install ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { id } } ) );
  expect( button( recommendation, 'Installing…' ).disabled ).toBe( true );
  expect( footer.querySelector( '[data-state="downloading"]' )?.textContent ).toBe( 'Downloading 1 model' );
  expect( fixture.use ).not.toHaveBeenCalled();

  fixture.setRow( id, 'downloading' );
  await state( id, 'downloading' );
  expect( fixture.use ).not.toHaveBeenCalled();
  fixture.setRow( id, 'installed' );
  await state( id, 'installed' );
  expect( fixture.use ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
    data: { id, gpu: hasGpu, dry_run: false },
  } ) );
  expect( row( id ).querySelector( '.badge.in-use' )?.textContent ).toBe( 'In use' );
  expect( host.querySelector( '.models-result' )?.textContent ).toBe(
    `Now using ${name}. Videos are checked again with it the next time they run.`,
  );
  expect( host.querySelector( '.models-recommend, .models-notice' ) ).toBeNull();
  expect( footer.querySelector( '[data-state="downloading"]' ) ).toBeNull();
} );

test( 'queued and running downloads expose cancel, progress and retry from the retained byte count', async () => {
  const fixture = modelsFixture();
  const install = vi.fn( ( { data } ) => ( { ...( data as { id: string } ), queued: true } ) );
  const cancel = vi.fn( () => ( { id: older, cancelled: true } ) );
  const { row, footer } = await models( {
    ...fixture.handlers, 'engine_request/models.install': install, 'engine_request/models.cancel': cancel,
  } );
  const total = catalog.models.find( item => item.id === large )!.size;
  const bytes = Math.ceil( total / 4 );
  await click( button( row( large ), 'Install' ) );
  fixture.setRow( large, 'downloading' );
  await state( large, 'downloading' );
  await send( 'engine-event', { name: 'models.progress', data: { id: large, bytes, total } } );
  expect( row( large ).querySelector( '.model-state' )?.textContent ).toBe( 'Downloading, 25%' );
  expect( row( large ).querySelector( 'progress' ) ).toMatchObject( { value: bytes, max: total } );
  expect( names( row( large ) ) ).toEqual( [ 'Pause' ] );

  await click( button( row( older ), 'Install' ) );
  fixture.setRow( older, 'queued' );
  await state( older, 'queued' );
  expect( row( older ).querySelector( '.model-state' )?.textContent ).toBe( 'Waiting to download' );
  expect( footer.querySelector( '[data-state="downloading"]' )?.textContent ).toBe( 'Downloading 2 models' );
  await click( button( row( older ), 'Cancel' ) );
  expect( cancel ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { id: older } } ) );
  fixture.setRow( older, 'absent' );
  await state( older, 'stopped' );
  expect( names( row( older ) ) ).toEqual( [ 'Install' ] );
  expect( footer.querySelector( '[data-state="downloading"]' )?.textContent ).toBe( 'Downloading NudeNet 640m, 25%' );

  fixture.setRow( large, 'partial', bytes );
  await state( large, 'failed', { code: 'model.download_failed', params: { reason: 'network' } } );
  expect( row( large ).querySelector( '.model-state' )?.textContent ).toBe( 'Partly downloaded (25%)' );
  expect( row( large ).querySelector( '[role="alert"]' )?.textContent ).toContain(
    'Install again to continue where it stopped.',
  );
  expect( row( large ).querySelector( 'progress' ) ).toBeNull();
  await click( button( row( large ), 'Continue download' ) );
  expect( install.mock.calls.map( ( [ request ] ) => request.data ) ).toEqual( [ { id: large }, { id: older }, { id: large } ] );
  expect( row( large ).querySelector( '[role="alert"]' ) ).toBeNull();
  expect( row( large ).querySelector( '.model-state' )?.textContent ).toBe( 'Waiting to download' );
} );

test( 'the local picker can cancel or import, and a refusal leaves the installed row available', async () => {
  const fixture = modelsFixture();
  const path = '/scratch/local.onnx';
  const pick = vi.fn().mockResolvedValueOnce( null ).mockResolvedValueOnce( path );
  const importModel = vi.fn( () => {
    fixture.setRow( older, 'installed' );
    return { id: older };
  } );
  const remove = vi.fn()
    .mockRejectedValueOnce( { code: 'model.in_use', params: { model: older } } )
    .mockImplementationOnce( () => { fixture.setRow( older, 'absent' ); return { id: older }; } );
  const { host, row } = await models( {
    ...fixture.handlers, pick_model: pick,
    'engine_request/models.import': importModel, 'engine_request/models.remove': remove,
  } );
  const choose = button( host, 'I already have the file' );
  await click( choose );
  expect( pick ).toHaveBeenCalledExactlyOnceWith( { title: 'Choose a model file', filterName: 'Model files' } );
  expect( importModel ).not.toHaveBeenCalled();
  await click( choose );
  expect( importModel ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { path } } ) );
  expect( host.querySelector( '.models-result' )?.textContent ).toBe(
    'NudeNet RetinaNet was installed from your file. Your copy is still where it was.',
  );
  await click( button( row( older ), 'Remove' ) );
  expect( host.querySelector( '.models-result[role="alert"]' )?.textContent ).toBe(
    'This model is in use. Switch to another model before removing it.',
  );
  expect( row( older ).querySelector( '.model-state' )?.textContent ).toBe( 'Installed' );
  await click( button( row( older ), 'Remove' ) );
  expect( remove.mock.calls.map( ( [ request ] ) => request.data ) ).toEqual( [ { id: older }, { id: older } ] );
  expect( row( older ).querySelector( '.model-state' )?.textContent ).toBe( 'Not installed' );
  expect( host.querySelector( '.models-result[role="status"]' )?.textContent ).toBe( 'NudeNet RetinaNet was removed.' );
} );
