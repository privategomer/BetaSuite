import { expect, test, vi } from 'vitest';
import { button, change, checkEdits, click } from './editing-controls';
import { ipc, render } from './harness';
import { entry, settingsFixture } from './settings-fixture';

const row = ( host: ParentNode, path: string ) => host.querySelector<HTMLElement>( `[data-path="${path}"]` )!;

async function allSettings( handlers: Parameters<typeof ipc>[0], initialQuery: string ) {
  ipc( handlers );
  const { AllSettings } = await import( '../../src/settings/AllSettings' );
  return render( <AllSettings initialQuery={initialQuery} onHelp={vi.fn()} /> );
}

test.each( [
  [ 'video_censor_fps', 10, 12, 'Every video is detected again' ],
  [ 'default_area_safety', 0.1, 0.2, 'Every video is censored again' ],
  [ 'encode_crf', 17, 20, 'Every video is encoded again' ],
] as const )( '%s shows its regeneration cost before writing the new local value', async ( path, initial, next, cost ) => {
  vi.useFakeTimers();
  const { handlers, set, local } = settingsFixture( { [ path ]: initial } );
  const host = await allSettings( handlers, path );
  const setting = row( host, path );
  expect( setting.querySelector( '.source-default' )?.textContent ).toBe( 'Default' );
  await change( setting.querySelector( 'input' )!, String( next ) );
  const apply = button( setting, 'Apply' );
  expect( apply.disabled ).toBe( true );
  expect( set ).not.toHaveBeenCalled();
  await checkEdits();
  const data = { values: { [ path ]: next }, dry_run: true };
  expect( set ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data } ) );
  expect( setting.querySelector( '.cost-notice' )?.textContent ).toContain( cost );
  expect( local.size ).toBe( 0 );
  await click( apply );
  expect( set ).toHaveBeenLastCalledWith( expect.objectContaining( { data: { ...data, dry_run: false } } ) );
  expect( row( host, path ).querySelector( '.source-local' )?.textContent ).toBe( 'Your settings' );
} );

test( 'search and combined filters track local changes and remove a reset row from the changed list', async () => {
  vi.useFakeTimers();
  const { handlers, local } = settingsFixture( { encode_crf: 17, video_censor_fps: 10 } );
  local.set( 'encode_crf', 20 );
  local.set( 'video_censor_fps', 12 );
  const reset = vi.fn( ( { data } ) => {
    const { dry_run } = data as { dry_run: boolean };
    if ( !dry_run ) { local.delete( 'encode_crf' ); }
    return { written: !dry_run, dry_run, moves: [ 'encode' ], may_move: [] };
  } );
  const host = await allSettings( { ...handlers, 'engine_request/config.reset': reset }, 'video_censor_fps' );
  const search = host.querySelector<HTMLInputElement>( 'input[type="search"]' )!;
  expect( row( host, 'video_censor_fps' ) ).not.toBeNull();
  expect( row( host, 'encode_crf' ) ).toBeNull();
  await change( search, 'Quality' );
  await click( host.querySelector<HTMLInputElement>( '.settings-filters input[type="checkbox"]' )! );
  const [ screen, cost ] = host.querySelectorAll<HTMLSelectElement>( '.settings-filters select' );
  await change( screen!, 'what_to_hide' );
  expect( row( host, 'encode_crf' ) ).toBeNull();
  await change( screen!, 'run' );
  await change( cost!, 'detection' );
  expect( row( host, 'encode_crf' ) ).toBeNull();
  await change( cost!, 'encode' );
  const setting = row( host, 'encode_crf' );
  expect( setting.querySelector( '.changed' )?.textContent ).toBe( 'Changed' );
  await click( button( setting, 'Reset to default' ) );
  expect( button( setting, 'Reset' ).disabled ).toBe( true );
  await checkEdits();
  expect( reset ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { paths: [ 'encode_crf' ], dry_run: true } } ) );
  expect( setting.querySelector( '.cost-notice' )?.textContent ).toContain( 'Every video is encoded again' );
  await click( button( setting, 'Reset' ) );
  expect( reset ).toHaveBeenLastCalledWith( expect.objectContaining( { data: { paths: [ 'encode_crf' ], dry_run: false } } ) );
  expect( row( host, 'encode_crf' ) ).toBeNull();
  expect( local.get( 'video_censor_fps' ) ).toBe( 12 );
} );

test( 'an unmet parent is explained and an unset label input stays empty and shows a rule refusal', async () => {
  vi.useFakeTimers();
  const { handlers, local } = settingsFixture( { gpu_enabled: false } );
  const set = vi.fn( () => Promise.reject( { code: 'config.invalid', params: { problems: [
    { code: 'config.rule', params: { rule: 'reverse_censor.override_not_censored' } },
  ] } } ) );
  const host = await allSettings( { ...handlers, 'engine_request/config.set': set }, 'cuda_device_id' );
  const dependent = row( host, 'cuda_device_id' );
  expect( dependent.classList.contains( 'inactive' ) ).toBe( true );
  expect( dependent.querySelector( '.setting-note' )?.textContent ).toMatch( /only while .* is on/i );
  await change( host.querySelector<HTMLInputElement>( 'input[type="search"]' )!, 'reverse.censor.overrides.<label>.track_max_gap' );
  const unset = host.querySelector<HTMLElement>( '.setting-row[data-path^="reverse.censor.overrides."][data-path$=".track_max_gap"]' )!;
  const input = unset.querySelector<HTMLInputElement>( 'input' )!;
  expect( input.value ).toBe( '' );
  await change( input, '0.95' );
  await checkEdits();
  expect( set ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
    data: { dry_run: true, values: { 'reverse.censor.overrides.covered_anus.track_max_gap': 0.95 } },
  } ) );
  expect( unset.querySelector( '[role="alert"]' )?.textContent ).toContain( 'A reverse mode censor setting is for a label that is not censored there, so it never applies.' );
  expect( button( unset, 'Apply' ).disabled ).toBe( true );
  expect( local.size ).toBe( 0 );
} );

test( 'every icon shows a live tray preview before save and sends the saved icon and tray requests', async () => {
  vi.useFakeTimers();
  vi.stubGlobal( 'devicePixelRatio', 1 );
  const { handlers, set, local } = settingsFixture( { app_icon: 'censored_play', tray_icon_shown: true } );
  const choices = entry( 'app_icon' ).choices as string[];
  const image = vi.fn( ( { id, size } ) => [ choices.indexOf( String( id ) ) + 1, Number( size ) ] );
  const icon = vi.fn();
  const tray = vi.fn();
  const host = await allSettings( { ...handlers, app_icon_image: image, set_app_icon: icon, tray_shown: tray }, 'app_icon' );
  const rowIcon = row( host, 'app_icon' );
  const radios = Array.from( rowIcon.querySelectorAll<HTMLInputElement>( 'input[type="radio"]' ) );
  expect( radios.map( radio => radio.value ) ).toEqual( choices );
  for ( const [ index, radio ] of radios.entries() ) {
    await click( radio );
    expect( radio.checked ).toBe( true );
    expect( Array.from( rowIcon.querySelectorAll<HTMLImageElement>( '.tray-preview img' ), node => node.src ) )
      .toEqual( [ 16, 22, 16, 22 ].map( size => `data:image/png;base64,${btoa( String.fromCharCode( index + 1, size ) )}` ) );
    expect( icon ).toHaveBeenCalledTimes( Math.max( 1, index ) );
    expect( image ).toHaveBeenCalledWith( expect.objectContaining( { id: radio.value, size: 32 } ) );
    if ( index === 0 ) { continue; }
    await checkEdits();
    await click( button( rowIcon, 'Apply' ) );
    expect( set ).toHaveBeenLastCalledWith( expect.objectContaining( { data: { values: { app_icon: radio.value }, dry_run: false } } ) );
    expect( local.get( 'app_icon' ) ).toBe( radio.value );
    expect( icon ).toHaveBeenLastCalledWith( expect.objectContaining( { id: radio.value } ) );
  }
  await change( host.querySelector<HTMLInputElement>( 'input[type="search"]' )!, 'tray_icon_shown' );
  const rowTray = row( host, 'tray_icon_shown' );
  await click( rowTray.querySelector( 'input' )! );
  await checkEdits();
  expect( tray ).toHaveBeenCalledTimes( 1 );
  await click( button( rowTray, 'Apply' ) );
  expect( local.get( 'tray_icon_shown' ) ).toBe( false );
  expect( tray ).toHaveBeenLastCalledWith( expect.objectContaining( { shown: false } ) );
} );
