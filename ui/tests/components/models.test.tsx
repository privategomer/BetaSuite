import { expect, test, vi } from 'vitest';
import catalog from '../../../assets/models/catalog.json';
import { button, checkEdits, click } from './editing-controls';
import { settingsFixture } from './settings-fixture';
import { ipc, render, send } from './harness';
import { defaultPerson, large, modelsFixture, small } from './models-fixture';

const older = 'nudenet-retinanet';

async function models( handlers: Parameters<typeof ipc>[0] ) {
  const config = settingsFixture( { gpu_enabled: 0 } ).handlers;
  ipc( {
    'engine_request/config.schema': config[ 'engine_request/config.schema' ],
    'engine_request/config.get': config[ 'engine_request/config.get' ],
    ...handlers,
  } );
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

test.each( catalog.models )( '$id installs, takes its own selection slot and can be removed after switching away', async ( { id, kind } ) => {
  const detector = id === small ? older : small;
  const person = id === defaultPerson ? 'yolo11n-seg' : defaultPerson;
  const [ previous, otherSlot ] = kind === 'detector' ? [ detector, person ] : [ person, detector ];
  const fixture = modelsFixture( false, detector, person );
  fixture.setRow( detector, 'installed' );
  fixture.setRow( person, 'installed' );
  const install = vi.fn( () => ( { id, queued: true } ) );
  const remove = vi.fn( () => { fixture.setRow( id, 'absent' ); return { id }; } );
  const { row } = await models( {
    ...fixture.handlers, 'engine_request/models.install': install, 'engine_request/models.remove': remove,
  } );
  const inUse = ( model: string ) => row( model ).querySelector( '.badge.in-use' )?.textContent;
  expect( inUse( previous ) ).toBe( 'In use' );
  expect( inUse( otherSlot ) ).toBe( 'In use' );
  await click( button( row( id ), 'Install' ) );
  expect( install ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { id } } ) );
  fixture.setRow( id, 'installed' );
  await state( id, 'installed' );

  expect( fixture.review ).toHaveBeenCalledWith( expect.objectContaining( { data: { id, gpu: false, dry_run: true } } ) );
  expect( row( id ).textContent ).toContain( kind === 'detector' ? 'Every video is detected again' : 'Every video is censored again' );
  await click( button( row( id ), 'Use' ) );
  expect( fixture.use ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
    data: { id, gpu: false, dry_run: false },
  } ) );
  expect( inUse( id ) ).toBe( 'In use' );
  expect( inUse( previous ) ).toBeUndefined();
  expect( inUse( otherSlot ) ).toBe( 'In use' );
  expect( names( row( id ) ) ).toEqual( [] );
  expect( remove ).not.toHaveBeenCalled();

  await click( button( row( previous ), 'Use' ) );
  expect( fixture.use ).toHaveBeenNthCalledWith( 2, expect.objectContaining( {
    data: { id: previous, gpu: false, dry_run: false },
  } ) );
  expect( inUse( previous ) ).toBe( 'In use' );
  expect( inUse( id ) ).toBeUndefined();
  await click( button( row( id ), 'Remove' ) );
  expect( remove ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { id } } ) );
  expect( row( id ).querySelector( '.model-state' )?.textContent ).toBe( 'Not installed' );
  expect( inUse( otherSlot ) ).toBe( 'In use' );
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
  expect( recommendation.textContent ).toContain( 'repeat detection and censoring' );
  expect( recommendation.textContent?.includes( 'turns on GPU detection' ) ).toBe( hasGpu );
  expect( fixture.review ).not.toHaveBeenCalled();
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

test( 'the local picker can cancel, refuse an unknown file or import a known file, and removal can be refused', async () => {
  const fixture = modelsFixture();
  const unknown = '/scratch/unknown.onnx';
  const path = '/scratch/local.onnx';
  const pick = vi.fn().mockResolvedValueOnce( null ).mockResolvedValueOnce( unknown ).mockResolvedValueOnce( path );
  const importModel = vi.fn()
    .mockRejectedValueOnce( { code: 'model.unknown_file', params: {} } )
    .mockImplementationOnce( () => { fixture.setRow( older, 'installed' ); return { id: older }; } );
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
  expect( importModel ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { path: unknown } } ) );
  expect( host.querySelector( '.models-result[role="alert"]' )?.textContent ).toBe(
    'This file is not one of the models the app can use. Pick the original model file.',
  );
  expect( host.querySelector( '.state-installed' ) ).toBeNull();
  expect( row( older ).querySelector( '.model-state' )?.textContent ).toBe( 'Not installed' );
  await click( choose );
  expect( importModel ).toHaveBeenNthCalledWith( 2, expect.objectContaining( { data: { path } } ) );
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

test( 'the GPU shortcut waits for a review even with no regeneration cost', async () => {
  vi.useFakeTimers();
  const f = settingsFixture( { gpu_enabled: 0 } );
  const { host } = await models( { ...modelsFixture( true ).handlers, ...f.handlers } );
  const { getGuard } = await import( '../../src/unsaved' );
  await click( button( host, 'Use the GPU' ) );
  expect( getGuard()?.canApply ).toBe( false );
  await checkEdits();
  const bar = host.querySelector( '.draft-bar' )!;
  expect( bar.textContent ).toContain( 'Nothing is made again' );
  expect( f.set ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
    data: { values: { gpu_enabled: 1 }, dry_run: true, include_draft: true },
  } ) );
  expect( f.local.size ).toBe( 0 );
  await click( button( bar, 'Apply' ) );
  expect( f.set ).toHaveBeenCalledTimes( 2 );
  expect( f.local.get( 'gpu_enabled' ) ).toBe( 1 );
  expect( getGuard() ).toBeNull();
} );

test( 'a model review cannot overwrite a later GPU edit, even after a verified installation', async () => {
  vi.useFakeTimers();
  const fixture = modelsFixture( true, older );
  const f = settingsFixture( { gpu_enabled: 0 } );
  const { host, row } = await models( { ...fixture.handlers, ...f.handlers, 'engine_request/models.install': vi.fn() } );
  const recommendation = host.querySelector( '.models-recommend' )!;
  await click( button( recommendation, 'Install and use' ) );
  await click( button( host, 'Use the GPU' ) );
  fixture.setRow( large, 'installed' );
  await state( large, 'installed' );
  expect( fixture.use ).not.toHaveBeenCalled();
  expect( host.textContent ).toContain( 'Settings changed during installation' );
  expect( button( row( large ), 'Use' ).disabled ).toBe( true );
  const use = recommendation.querySelector( 'button' )!;
  expect( use.disabled ).toBe( true );
  expect( recommendation.textContent ).toContain( 'turns on GPU detection' );
  expect( recommendation.textContent ).toContain( 'Every video is detected again' );
  expect( fixture.review ).toHaveBeenCalledWith( expect.objectContaining( { data: { id: large, gpu: true, dry_run: true } } ) );
  await click( button( host.querySelector( '.draft-bar' )!, 'Discard' ) );
  expect( f.local.size ).toBe( 0 );
  await click( use );
  expect( fixture.use ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { id: large, gpu: true, dry_run: false } } ) );
} );

test( 'a busy installed model can retry its review in place before Use', async () => {
  const fixture = modelsFixture();
  fixture.setRow( older, 'installed' );
  fixture.review.mockRejectedValueOnce( { code: 'config.busy', params: { job: 'running' } } );
  const { row } = await models( fixture.handlers );
  const model = row( older );
  expect( button( model, 'Use' ).disabled ).toBe( true );
  expect( fixture.review ).toHaveBeenCalledTimes( 1 );
  await click( button( model, 'Retry' ) );
  expect( fixture.review ).toHaveBeenCalledTimes( 2 );
  expect( fixture.review ).toHaveBeenLastCalledWith( expect.objectContaining( { data: { id: older, gpu: false, dry_run: true } } ) );
  expect( model.textContent ).toContain( 'Every video is detected again' );
  expect( button( model, 'Use' ).disabled ).toBe( false );
  expect( fixture.use ).not.toHaveBeenCalled();
  await click( button( model, 'Use' ) );
  expect( fixture.use ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { id: older, gpu: false, dry_run: false } } ) );
} );
