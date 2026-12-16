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

test( 'named search controls stay outside the results scrollport so they cannot cover focused rows', async () => {
  const { handlers } = settingsFixture( { encode_crf: 17 } );
  const host = await allSettings( handlers, 'encode_crf' );
  const filters = host.querySelector( '[role="search"]' )!;
  const search = filters.querySelector<HTMLInputElement>( 'input[type="search"]' )!;
  const results = row( host, 'encode_crf' ).closest( '.all-settings' )!;
  expect( search.labels?.[ 0 ]?.textContent ).toBeTruthy();
  expect( results.contains( filters ) ).toBe( false );
} );

test( 'reveals keyboard focus in the Settings scrollport without scrolling to an earlier target', async () => {
  vi.useFakeTimers();
  const { handlers } = settingsFixture( { encode_crf: 17 } );
  const host = await allSettings( handlers, 'encode_crf' );
  const search = host.querySelector<HTMLInputElement>( 'input[type="search"]' )!;
  const help = row( host, 'encode_crf' ).querySelector<HTMLButtonElement>( 'button.link' )!;
  const scrollSearch = vi.fn();
  const scrollHelp = vi.fn();
  Object.assign( search, { scrollIntoView: scrollSearch } );
  Object.assign( help, { scrollIntoView: scrollHelp } );
  search.focus();
  help.focus();
  vi.advanceTimersToNextFrame();
  expect( scrollSearch ).not.toHaveBeenCalled();
  expect( scrollHelp ).toHaveBeenCalledExactlyOnceWith( { block: 'nearest', inline: 'nearest' } );
} );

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
  const data = { values: { [ path ]: next }, dry_run: true, include_draft: true };
  expect( set ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data } ) );
  expect( setting.querySelector( '.cost-notice' )?.textContent ).toContain( cost );
  expect( local.size ).toBe( 0 );
  await click( apply );
  expect( set ).toHaveBeenLastCalledWith( expect.objectContaining( { data: { values: data.values, dry_run: false } } ) );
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
  expect( reset ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { paths: [ 'encode_crf' ], dry_run: true, include_draft: true } } ) );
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
    data: { dry_run: true, include_draft: true, values: { 'reverse.censor.overrides.covered_anus.track_max_gap': 0.95 } },
  } ) );
  expect( unset.querySelector( '[role="alert"]' )?.textContent ).toContain( 'A reverse mode censor setting is for a label that is not censored there, so it never applies.' );
  expect( button( unset, 'Apply' ).disabled ).toBe( true );
  expect( local.size ).toBe( 0 );
} );

test( 'a saved overflow is visible and repairable from the affected instance', async () => {
  vi.useFakeTimers();
  const pattern = 'detector_backend.nudenet_v3.variants.<model_variant>.item_overrides.<label>.min_prob';
  const path = 'detector_backend.nudenet_v3.variants.640m.item_overrides.face_masc.min_prob';
  const { handlers, local, set } = settingsFixture( { [ path ]: 0.14, encode_crf: 17 } );
  local.set( path, 'inf' );
  local.set( 'encode_crf', 24 );
  const get = () => {
    const result = handlers[ 'engine_request/config.get' ]();
    const problem = { code: 'config.out_of_range', params: {
      path, received: 'inf', minimum: 0, maximum: 1, min_open: false, max_open: true, odd: false,
    } };
    return { ...result, settings: result.settings.map( item => item.value === 'inf' ? { ...item, problems: [ problem ] } : item ) };
  };
  const host = await allSettings( { ...handlers, 'engine_request/config.get': get }, path );
  const setting = row( host, pattern );
  expect( setting.querySelector( '[role="alert"]' )?.textContent )
    .toBe( path + ' received inf. Use a finite number at least 0 and below 1.' );
  await click( button( setting, 'Reset to default' ) );
  await checkEdits();
  expect( set ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { paths: [ path ], dry_run: true, include_draft: true } } ) );
  await click( button( setting, 'Reset' ) );
  expect( local.has( path ) ).toBe( false );
  expect( local.get( 'encode_crf' ) ).toBe( 24 );
  expect( host.querySelector( '[role="alert"]' ) ).toBeNull();
} );

test( 'a rejected edit reports every received value and the exact limits in settings and shared error text', async () => {
  vi.useFakeTimers();
  const { handlers } = settingsFixture( { encode_crf: 17 } );
  const params = { path: 'encode_crf', received: '52', minimum: 0, maximum: 51, min_open: false, max_open: false, odd: false };
  const problems = [
    { code: 'config.out_of_range', params },
    { code: 'config.out_of_range', params: { ...params, path: 'continue', received: '0', maximum: 1, min_open: true, max_open: true } },
    { code: 'config.out_of_range', params: { ...params, path: 'kernel', received: '4', minimum: 3, maximum: null, odd: true } },
    { code: 'config.out_of_range', params: { ...params, path: 'offset', received: '2', minimum: null, maximum: 0 } },
    { code: 'config.bad_type', params: { path: 'global_min_prob', expected: 'number', received: 'False' } },
  ];
  const error = { code: 'config.invalid', params: { problems } };
  const expected = [
    'encode_crf received 52. Use a finite number at least 0 and at most 51.',
    'continue received 0. Use a finite number above 0 and below 1.',
    'kernel received 4. Use an odd number at least 3.',
    'offset received 2. Use a finite number at most 0.',
    'global_min_prob received False. Use a number.',
  ];
  const host = await allSettings( { ...handlers, 'engine_request/config.set': () => Promise.reject( error ) }, 'encode_crf' );
  const setting = row( host, 'encode_crf' );
  await change( setting.querySelector( 'input' )!, '52' );
  await checkEdits();
  expect( Array.from( setting.querySelectorAll( '[role="alert"] li' ), item => item.textContent ) ).toEqual( expected );
  expect( button( setting, 'Apply' ).disabled ).toBe( true );
  const { errorText } = await import( '../../src/i18n/errors' );
  expect( errorText( error ) ).toBe( expected.join( '\n' ) );
} );

test( 'a saved threshold conflict and a rejected draft display the compared values until repair', async () => {
  vi.useFakeTimers();
  const path = 'default_min_prob';
  const { handlers, local, set } = settingsFixture( { [ path ]: 0.2, global_min_prob: 0.12, encode_crf: 17 } );
  local.set( path, 0.08 );
  local.set( 'encode_crf', 24 );
  const problem = ( received: number ) => ( { code: 'config.rule', params: {
    rule: 'min_prob.default_below_floor', path, received, comparison_path: 'global_min_prob', comparison_value: 0.12,
  } } );
  const get = () => {
    const result = handlers[ 'engine_request/config.get' ]();
    return { ...result, settings: result.settings.map( item => item.path === path && item.value === 0.08
      ? { ...item, problems: [ problem( 0.08 ) ] } : item ) };
  };
  const host = await allSettings( {
    ...handlers,
    'engine_request/config.get': get,
    'engine_request/config.set': request => {
      const values = ( request.data as { values?: Record<string, unknown> } ).values;
      if ( values?.[ path ] === 0.12 ) {
        return Promise.reject( { code: 'config.invalid', params: { problems: [ problem( 0.12 ) ] } } );
      }
      return set( request );
    },
  }, path );
  const setting = row( host, path );
  const alert = () => setting.querySelector( '[role="alert"]' )?.textContent;
  expect( alert() ).toBe( 'default_min_prob (0.08) is at or below global_min_prob (0.12). Raise default_min_prob above global_min_prob.' );
  await change( setting.querySelector( 'input' )!, '0.12' );
  await checkEdits();
  expect( alert() ).toContain( 'default_min_prob (0.12) is at or below global_min_prob (0.12). Raise default_min_prob above global_min_prob.' );
  expect( button( setting, 'Apply' ).disabled ).toBe( true );
  expect( local.get( path ) ).toBe( 0.08 );

  await change( setting.querySelector( 'input' )!, '0.13' );
  await checkEdits();
  await click( button( setting, 'Apply' ) );
  expect( local.get( path ) ).toBe( 0.13 );
  expect( local.get( 'encode_crf' ) ).toBe( 24 );
  expect( alert() ).toBeUndefined();
} );

test.each( [
  [ 'min_prob.default_below_floor', 'default_min_prob', 0, 'global_min_prob', 0,
    'default_min_prob (0) is at or below global_min_prob (0). Raise default_min_prob above global_min_prob.' ],
  [ 'min_prob.label_below_floor', 'reverse.windows.face_masc.min_prob', 0.12000000001, 'global_min_prob', 0.12000000002,
    'reverse.windows.face_masc.min_prob (0.12000000001) is at or below global_min_prob (0.12000000002). Raise reverse.windows.face_masc.min_prob above global_min_prob.' ],
  [ 'label.hysteresis_below_floor', 'default_min_prob_continue', 0.12, 'global_min_prob', 0.12,
    'default_min_prob_continue (0.12) is at or below global_min_prob (0.12). Set default_min_prob_continue above global_min_prob and at or below its effective start threshold, or use None to disable it.' ],
  [ 'label.hysteresis_inverted', 'reverse.windows.face_masc.min_prob_continue', 0.25,
    'detector_backend.nudenet_v3.variants.640m.item_overrides.face_masc.min_prob', 0.24,
    'reverse.windows.face_masc.min_prob_continue (0.25) exceeds detector_backend.nudenet_v3.variants.640m.item_overrides.face_masc.min_prob (0.24). Set reverse.windows.face_masc.min_prob_continue above global_min_prob and at or below detector_backend.nudenet_v3.variants.640m.item_overrides.face_masc.min_prob, or use None to disable it.' ],
  [ 'reverse_trigger.below_floor', 'reverse.trigger.min_prob', 0, 'global_min_prob', 0.12,
    'reverse.trigger.min_prob (0) is below global_min_prob (0.12). Set reverse.trigger.min_prob at or above global_min_prob.' ],
  [ 'person_windows.below_floor', 'reverse.person_windows.evidence_min_prob', 0.08, 'global_min_prob', 0.12,
    'reverse.person_windows.evidence_min_prob (0.08) is below global_min_prob (0.12). Set reverse.person_windows.evidence_min_prob at or above global_min_prob.' ],
] as const )( '%s translates both operands, relation and repair', async ( rule, path, received, comparison_path, comparison_value, expected ) => {
  const { errorText } = await import( '../../src/i18n/errors' );
  const problem = { code: 'config.rule', params: { rule, path, received, comparison_path, comparison_value } };
  expect( errorText( problem ) ).toBe( expected );
  expect( errorText( { code: 'config.invalid', params: { problems: [ problem ] } } ) ).toBe( expected );
} );

test( 'ordinary rule errors retain their direct and nested wording', async () => {
  const { errorText } = await import( '../../src/i18n/errors' );
  const rule = 'reverse_censor.override_not_censored';
  const problem = { code: 'config.rule', params: { rule, path: 'reverse.censor.overrides.face_masc' } };
  expect( errorText( problem ) ).toBe( `The settings break one of their rules (${rule}).` );
  expect( errorText( { code: 'config.invalid', params: { problems: [ problem ] } } ) )
    .toBe( 'A reverse mode censor setting is for a label that is not censored there, so it never applies.' );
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
    radio.focus();
    await click( radio );
    expect( document.activeElement ).toBe( radio );
    expect( radio.checked ).toBe( true );
    expect( Array.from( rowIcon.querySelectorAll<HTMLImageElement>( '.tray-preview img' ), node => node.src ) )
      .toEqual( [ 16, 22, 16, 22 ].map( size => `data:image/png;base64,${btoa( String.fromCharCode( index + 1, size ) )}` ) );
    expect( icon ).toHaveBeenCalledTimes( index + 1 );
    expect( image ).toHaveBeenCalledWith( expect.objectContaining( { id: radio.value, size: 32 } ) );
    if ( index === 0 ) { continue; }
    await checkEdits();
    expect( set ).toHaveBeenCalledTimes( index * 2 );
    expect( set ).toHaveBeenNthCalledWith( index * 2 - 1, expect.objectContaining( {
      data: { values: { app_icon: radio.value }, dry_run: true, include_draft: true },
    } ) );
    expect( document.activeElement ).toBe( radio );
    expect( set ).toHaveBeenLastCalledWith( expect.objectContaining( { data: { values: { app_icon: radio.value }, dry_run: false } } ) );
    expect( local.get( 'app_icon' ) ).toBe( radio.value );
    expect( icon ).toHaveBeenLastCalledWith( expect.objectContaining( { id: radio.value } ) );
  }
  await change( host.querySelector<HTMLInputElement>( 'input[type="search"]' )!, 'tray_icon_shown' );
  const rowTray = row( host, 'tray_icon_shown' );
  await click( rowTray.querySelector( 'input' )! );
  await checkEdits();
  expect( tray ).toHaveBeenCalledTimes( 2 );
  expect( set ).toHaveBeenLastCalledWith( expect.objectContaining( { data: { values: { tray_icon_shown: false }, dry_run: false } } ) );
  expect( local.get( 'tray_icon_shown' ) ).toBe( false );
  expect( tray ).toHaveBeenLastCalledWith( expect.objectContaining( { shown: false } ) );
} );

test( 'preview dependencies block editing and retain the saved value when enabled again', async () => {
  vi.useFakeTimers();
  const { handlers, set, local } = settingsFixture( {
    preview_mode_enabled: false, preview_random_slice: true, preview_encode_preset: 'ultrafast',
  } );
  const host = await allSettings( handlers, 'preview' );
  const random = row( host, 'preview_random_slice' ).querySelector( 'input' )!;
  const preset = row( host, 'preview_encode_preset' ).querySelector( 'select' )!;
  expect( random.checked ).toBe( true );
  expect( random.disabled ).toBe( true );
  expect( preset.disabled ).toBe( true );
  await click( random );
  await checkEdits();
  expect( set ).not.toHaveBeenCalled();
  const parent = row( host, 'preview_mode_enabled' );
  await click( parent.querySelector( 'input' )! );
  await checkEdits();
  await click( button( parent, 'Apply' ) );
  expect( local.get( 'preview_mode_enabled' ) ).toBe( true );
  expect( random.disabled ).toBe( false );
  expect( random.checked ).toBe( true );
  expect( preset.disabled ).toBe( false );
} );

test( 'video types use the selected backend’s registered profiles and keep their IDs in edits', async () => {
  vi.useFakeTimers();
  const { handlers, set } = settingsFixture( {
    'detector_backend.selected': 'nudenet_v3',
    'detector_backend.nudenet_v3.profiles.variants.scene.video_censor_fps': 10,
    'detector_backend.nudenet_v3.profiles.variants.compilation.video_censor_fps': 20,
    'detector_backend.retinanet_v2.profiles.variants.quick_cut.video_censor_fps': 30,
    'profile_by_source_dir.compilation': 'scene',
    'force_structure_profile': null,
  } );
  const host = await allSettings( handlers, 'force_structure_profile' );
  const profile = row( host, 'force_structure_profile' ).querySelector( 'select' )!;
  expect( Array.from( profile.options, option => option.textContent ) ).toEqual( [ 'Auto', 'Compilation', 'Single scene' ] );
  await change( profile, 'compilation' );
  await checkEdits();
  expect( set ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
    data: { values: { force_structure_profile: 'compilation' }, dry_run: true, include_draft: true },
  } ) );
  await change( host.querySelector<HTMLInputElement>( 'input[type="search"]' )!, 'profile_by_source_dir' );
  const [ folder, mapped ] = row( host, 'profile_by_source_dir.<folder>' ).querySelectorAll( 'select' );
  expect( folder?.selectedOptions[ 0 ]?.textContent ).toBe( 'Compilation' );
  expect( mapped?.selectedOptions[ 0 ]?.textContent ).toBe( 'Single scene' );
} );

test( 'numeric and detection size guidance shows the range, units and a starting point', async () => {
  const { handlers } = settingsFixture( {
    video_censor_fps: 10, 'detector_backend.nudenet_v3.picture_sizes': [ 320 ],
  } );
  const host = await allSettings( handlers, 'video_censor_fps' );
  expect( row( host, 'video_censor_fps' ).querySelector( 'input' )?.getAttribute( 'aria-describedby' ) ).toBeTruthy();
  expect( row( host, 'video_censor_fps' ).textContent ).toMatch( /frames per second.*Start with 10/i );
  await change( host.querySelector<HTMLInputElement>( 'input[type="search"]' )!, 'picture_sizes' );
  const sizes = row( host, 'detector_backend.<backend>.picture_sizes' );
  expect( sizes.textContent ).toMatch( /positive multiples of 32.*320.*640/i );
  await change( sizes.querySelector( 'select' )!, 'detector_backend.retinanet_v2.picture_sizes' );
  expect( sizes.textContent ).toMatch( /0 keeps the original resolution.*1,280/i );
} );

test( 'Other groups preferences and hides advanced detection while All settings can search it directly', async () => {
  const { handlers } = settingsFixture( { global_min_prob: 0.25, check_updates_on_launch: true } );
  ipc( handlers );
  const { SettingsView } = await import( '../../src/settings/SettingsView' );
  const host = await render( <SettingsView onHelp={vi.fn()} /> );
  await click( button( host, 'Other' ) );
  expect( host.querySelector( 'input[type="search"]' ) ).toBeNull();
  expect( host.textContent ).toContain( 'App preferences' );
  const detection = host.querySelector( 'section[aria-labelledby]:has(h3)' );
  expect( detection?.querySelector( 'h3' )?.textContent ).toBe( 'Detection and label rules' );
  const fold = detection!.querySelector<HTMLButtonElement>( '.fold-toggle' )!;
  expect( fold.getAttribute( 'aria-expanded' ) ).toBe( 'false' );
  expect( row( host, 'global_min_prob' ) ).toBeNull();
  await click( fold );
  expect( fold.getAttribute( 'aria-expanded' ) ).toBe( 'true' );
  expect( row( detection!, 'global_min_prob' ) ).not.toBeNull();
} );

test( 'the face condition explains the score rule and keeps margin inputs on ordinary rules', async () => {
  const path = 'detector_backend.nudenet_v3.class_suppression';
  const { handlers } = settingsFixture( {
    [ path ]: {
      face_femme: [ { suppressed_by: 'face_masc', condition: '640m_face_thresholds', min_iou: 0.95 } ],
      exposed_breast: [ { suppressed_by: 'covered_breast', margin: 0.1, min_iou: 0.5 } ],
    },
  } );
  const host = await allSettings( handlers, 'class_suppression' );
  const suppression = row( host, 'detector_backend.<backend>.class_suppression' );
  const [ face, ordinary ] = suppression.querySelectorAll( '.rule' );
  expect( face?.textContent ).toContain( '640m face thresholds' );
  expect( face?.querySelector( '[data-field="margin"]' ) ).toBeNull();
  expect( face?.querySelector<HTMLInputElement>( '[data-field="min_iou"] input' )?.value ).toBe( '0.95' );
  expect( ordinary?.querySelector<HTMLInputElement>( '[data-field="margin"] input' )?.value ).toBe( '0.1' );
} );

test( 'suppression edits use the resolved cutoff row and retain untouched single-rule entries', async () => {
  vi.useFakeTimers();
  const path = 'detector_backend.nudenet_v3.class_suppression';
  const cutoff = 'detector_backend.nudenet_v3.item_overrides.covered_breast.min_prob';
  const target = { suppressed_by: 'covered_breast', margin: 0, min_iou: 0.5, variants: [ '320n' ] };
  const face = { suppressed_by: 'face_masc', condition: '640m_face_thresholds', min_iou: 0.975 };
  const { handlers, set, local } = settingsFixture( {
    [ path ]: { exposed_breast: [ target ], face_femme: face },
    [ cutoff ]: 0.4,
    'detector_backend.selected': 'nudenet_v3',
    'detector_backend.nudenet_v3.model_variant': '320n',
  }, [ {
    label: 'covered_breast', rendered: false, window: false, available: true,
    fields: { min_prob: { value: 0.4, source: cutoff, chain: [ { source: cutoff, value: 0.4, wins: true } ] } },
  } ] );
  const host = await allSettings( handlers, 'class_suppression' );
  const suppression = row( host, 'detector_backend.<backend>.class_suppression' );
  const rule = suppression.querySelector( '.rule' )!;
  const condition = rule.querySelector<HTMLSelectElement>( '[data-field="condition"] select' )!;
  expect( condition ).toBeInstanceOf( HTMLSelectElement );
  await change( condition, '1' );
  await click( rule.querySelector<HTMLInputElement>( '[data-field="require_unique_match"] input' )! );
  expect( rule.querySelector( '[data-field="margin"]' ) ).toBeNull();
  await checkEdits();
  const link = button( rule, 'Edit Covered breasts cutoff' );
  await click( link );
  const cutoffRow = row( host, 'detector_backend.<backend>.item_overrides.<label>.min_prob' );
  const input = cutoffRow.querySelector<HTMLInputElement>( 'input[type="number"]' )!;
  Object.assign( input, { scrollIntoView: vi.fn() } );
  expect( document.activeElement ).toBe( input );
  const checkStatus = () => {
    const status = cutoffRow.querySelector( '.label-status' )!;
    expect( status.textContent ).not.toContain( 'settings are not used' );
    expect( status.textContent ).toContain( 'In effect for Covered breasts.' );
    expect( status.textContent ).toContain( 'No censor is applied directly to Covered breasts.' );
    expect( status.textContent ).toContain( 'This cutoff can still affect suppression, reverse mode triggers, or other rules that use this part as evidence.' );
    expect( input.getAttribute( 'aria-describedby' )?.split( ' ' ) ).toContain( status.id );
  };
  expect( input.value ).toBe( '0.4' );
  checkStatus();
  await change( input, '0.6' );
  await checkEdits();
  await click( button( host, 'Apply' ) );
  expect( set ).toHaveBeenLastCalledWith( expect.objectContaining( { data: {
    dry_run: false,
    values: {
      [ path ]: { exposed_breast: [ { suppressed_by: 'covered_breast', condition: 'both_above_threshold',
        min_iou: 0.5, require_unique_match: true, variants: [ '320n' ] } ], face_femme: face },
      [ cutoff ]: 0.6,
    },
  } } ) );
  expect( local.get( cutoff ) ).toBe( 0.6 );
  await click( button( suppression, 'Edit Covered breasts cutoff' ) );
  expect( input.value ).toBe( '0.6' );
  checkStatus();
} );

test( 'a draft reverse cutoff links to its exact settings tab and keeps the pending rule', async () => {
  vi.useFakeTimers();
  const path = 'detector_backend.nudenet_v3.class_suppression';
  const cutoff = 'reverse.windows.covered_breast.min_prob';
  const backend = 'detector_backend.nudenet_v3.item_overrides.covered_breast.min_prob';
  const target = { suppressed_by: 'covered_breast', margin: 0, min_iou: 0.5, variants: [ '320n' ] };
  const { handlers, set, local } = settingsFixture( {
    [ path ]: { exposed_breast: target },
    [ cutoff ]: 0.55,
    [ backend ]: 0.4,
    'reverse.enabled': true,
    'detector_backend.selected': 'nudenet_v3',
    'detector_backend.nudenet_v3.model_variant': '320n',
  } );
  ipc( { ...handlers, 'engine_request/config.set': args => {
    const result = set( args );
    if ( !result.draft ) { return result; }
    return { ...result, draft: { ...result.draft, labels: [ {
      label: 'covered_breast', rendered: false, window: true, available: true,
      fields: { min_prob: { value: 0.55, source: cutoff, chain: [
        { source: backend, value: 0.4 }, { source: cutoff, value: 0.55, wins: true },
      ] } },
    } ] } };
  } } );
  const { SettingsView } = await import( '../../src/settings/SettingsView' );
  const host = await render( <SettingsView onHelp={vi.fn()} /> );
  await click( button( host, 'Other' ) );
  const detection = [ ...host.querySelectorAll( '.settings-fold' ) ].find( fold => fold.querySelector( 'h3' )?.textContent === 'Detection and label rules' )!;
  await click( detection.querySelector<HTMLButtonElement>( '.fold-toggle' )! );
  const suppression = row( host, 'detector_backend.<backend>.class_suppression' );
  await change( suppression.querySelector<HTMLSelectElement>( '[data-field="condition"] select' )!, '1' );
  await checkEdits();
  expect( suppression.querySelector( '.rule-cutoffs' )?.textContent ).toContain( 'Covered breasts: score above 0.55' );
  expect( suppression.querySelector( 'summary' )?.textContent ).toContain( cutoff );
  await click( button( suppression, 'Edit Covered breasts cutoff' ) );
  expect( row( host, 'reverse.windows.<label>.min_prob' ) ).not.toBeNull();
  expect( button( host, 'Reverse mode' ).getAttribute( 'aria-selected' ) ).toBe( 'true' );
  const cutoffRow = row( host, 'reverse.windows.<label>.min_prob' );
  const input = cutoffRow.querySelector<HTMLInputElement>( 'input[type="number"]' )!;
  expect( document.activeElement ).toBe( input );
  expect( input.value ).toBe( '0.55' );
  const status = cutoffRow.querySelector( '.label-status' );
  expect( status?.textContent ).toBe( 'In effect for Covered breasts.' );
  Object.assign( input, { scrollIntoView: vi.fn() } );
  await click( button( host, 'Discard' ) );
  expect( local.size ).toBe( 0 );
  expect( host.querySelector( '.draft-actions' ) ).toBeNull();
} );

test.each( [ false, true ] )( 'cutoff and look guidance reflect direct censoring (%s)', async ( rendered ) => {
  const cutoffPattern = 'detector_backend.<backend>.item_overrides.<label>.min_prob';
  const lookPattern = 'item_overrides.<label>.censor_shape';
  const cutoff = 'detector_backend.nudenet_v3.item_overrides.covered_breast.min_prob';
  const look = 'item_overrides.covered_breast.censor_shape';
  const { handlers } = settingsFixture( { [ cutoff ]: 0.4, [ look ]: 'box' }, [ {
    label: 'covered_breast', rendered, window: false, available: true,
    triggers_effect: true, triggers_detection: true, triggers_retained: false,
    fields: {
      min_prob: { value: 0.4, source: cutoff, chain: [ { source: cutoff, value: 0.4, wins: true } ] },
      censor_shape: { value: 'box', source: look, chain: [ { source: look, value: 'box', wins: true } ] },
    },
  } ] );
  const host = await allSettings( handlers, cutoffPattern );
  const cutoffRow = row( host, cutoffPattern );
  await change( cutoffRow.querySelector<HTMLSelectElement>( '.setting-instance select' )!, cutoff );
  const cutoffStatus = cutoffRow.querySelector( '.label-status' )?.textContent;
  if ( rendered ) {
    expect( cutoffStatus ).toBe( 'In effect for Covered breasts.' );
  } else {
    expect( cutoffStatus ).toContain( 'reverse mode triggers' );
  }
  await change( host.querySelector<HTMLInputElement>( 'input[type="search"]' )!, lookPattern );
  const lookRow = row( host, lookPattern );
  await change( lookRow.querySelector<HTMLSelectElement>( '.setting-instance select' )!, look );
  expect( lookRow.querySelector( '.label-status' )?.textContent )
    .toBe( rendered ? 'In effect for Covered breasts.' : 'In effect for Covered breasts. No censor is applied directly to Covered breasts.' );
} );

test( 'only the cutoff winner can claim an effect when other thresholds are saved', async () => {
  const backendPattern = 'detector_backend.<backend>.item_overrides.<label>.min_prob';
  const variantPattern = 'detector_backend.nudenet_v3.variants.<model_variant>.item_overrides.<label>.min_prob';
  const backend = 'detector_backend.nudenet_v3.item_overrides.covered_breast.min_prob';
  const winner = 'detector_backend.nudenet_v3.variants.320n.item_overrides.covered_breast.min_prob';
  const inactive = 'detector_backend.nudenet_v3.variants.640m.item_overrides.covered_breast.min_prob';
  const { handlers } = settingsFixture( { [ backend ]: 0.4, [ winner ]: 0.5, [ inactive ]: 0.6 }, [ {
    label: 'covered_breast', rendered: false, window: false, available: true,
    fields: { min_prob: { value: 0.5, source: winner, chain: [
      { source: backend, value: 0.4 }, { source: winner, value: 0.5, wins: true },
      { source: inactive, value: 0.6, inactive: 'variant_not_selected' },
    ] } },
  } ] );
  const host = await allSettings( handlers, backendPattern );
  const backendRow = row( host, backendPattern );
  await change( backendRow.querySelector<HTMLSelectElement>( '.setting-instance select' )!, backend );
  const status = ( setting: ParentNode ) => setting.querySelector( '.label-status' )?.textContent;
  expect( status( backendRow ) ).toBe( `Not in effect: ${winner} is used instead. No censor is applied directly to Covered breasts.` );
  await change( host.querySelector<HTMLInputElement>( 'input[type="search"]' )!, variantPattern );
  const variantRow = row( host, variantPattern );
  const instances = variantRow.querySelector<HTMLSelectElement>( '.setting-instance select' )!;
  await change( instances, inactive );
  expect( status( variantRow ) ).toBe( 'Not used: this is for a model variant that is not selected. No censor is applied directly to Covered breasts.' );
  await change( instances, winner );
  expect( status( variantRow ) ).toContain( 'This cutoff can still affect suppression' );
} );

test( 'suppression add, move and remove keep target-specific removals and reject invalid drafts', async () => {
  vi.useFakeTimers();
  const path = 'detector_backend.nudenet_v3.class_suppression';
  const face = { suppressed_by: 'face_masc', condition: '640m_face_thresholds', min_iou: 0.975 };
  const { handlers, set, local } = settingsFixture( { [ path ]: { face_femme: face } } );
  const write = vi.fn( ( args: Record<string, unknown> ) => {
    const { values } = args[ 'data' ] as { values?: Record<string, Record<string, { min_iou?: number }[]>> };
    if ( values?.[ path ]?.[ 'covered_breast' ]?.[ 0 ]?.min_iou === 1.5 ) {
      return Promise.reject( { code: 'config.invalid', params: { problems: [
        { code: 'config.out_of_range', params: { path: `${path}.covered_breast.0.min_iou`,
          received: 1.5, minimum: 0, maximum: 1, min_open: false, max_open: false, odd: false } },
      ] } } );
    }
    return set( args );
  } );
  const host = await allSettings( { ...handlers, 'engine_request/config.set': write }, 'class_suppression' );
  const suppression = row( host, 'detector_backend.<backend>.class_suppression' );
  await change( suppression.querySelector<HTMLSelectElement>( '.rule-add-label select' )!, 'exposed_breast' );
  const [ , added ] = suppression.querySelectorAll( '.rule' );
  await change( added!.querySelector<HTMLSelectElement>( '.rule-field select' )!, 'covered_breast' );
  const [ , moved ] = suppression.querySelectorAll( '.rule' );
  await change( moved!.querySelector<HTMLInputElement>( '[data-field="min_iou"] input' )!, '1.5' );
  await checkEdits();
  expect( host.querySelector( '[role="alert"]' )?.textContent ).toContain( 'received 1.5' );
  expect( button( host, 'Apply' ).disabled ).toBe( true );
  expect( local.size ).toBe( 0 );
  await click( button( host, 'Discard' ) );
  expect( suppression.querySelectorAll( '.rule' ) ).toHaveLength( 1 );
  await click( button( suppression, 'Remove' ) );
  await checkEdits();
  await click( button( host, 'Apply' ) );
  expect( local.get( path ) ).toEqual( { face_femme: [] } );
  await click( button( suppression, 'Reset to default' ) );
  await checkEdits();
  await click( button( suppression, 'Reset' ) );
  expect( local.has( path ) ).toBe( false );
  expect( suppression.querySelector( '.rule' )?.textContent ).toContain( '640m face thresholds' );
} );

test( 'a legacy overlap edit keeps the shorthand while variant edits expand it and omit an empty selector', async () => {
  vi.useFakeTimers();
  const path = 'detector_backend.nudenet_v3.class_suppression';
  const face = { suppressed_by: 'face_masc', condition: '640m_face_thresholds', min_iou: 0.975 };
  const { handlers, local } = settingsFixture( {
    [ path ]: { face_femme: face },
    'detector_backend.selected': 'nudenet_v3',
    'detector_backend.nudenet_v3.model_variant': '320n',
  } );
  const host = await allSettings( handlers, 'class_suppression' );
  const rule = host.querySelector( '.rule' )!;
  expect( rule.textContent ).toContain( 'This rule does not apply to the selected variant (320n)' );
  expect( rule.querySelector<HTMLInputElement>( '[data-field="require_unique_match"] input' )?.checked ).toBe( true );
  const [ n320, m640 ] = rule.querySelectorAll<HTMLInputElement>( '[data-field="variants"] input' );
  expect( n320?.checked ).toBe( false );
  expect( m640?.checked ).toBe( true );
  await change( rule.querySelector<HTMLInputElement>( '[data-field="min_iou"] input' )!, '0.96' );
  await checkEdits();
  await click( button( host, 'Apply' ) );
  expect( local.get( path ) ).toEqual( { face_femme: { ...face, min_iou: 0.96 } } );
  await click( m640! );
  await checkEdits();
  await click( button( host, 'Apply' ) );
  expect( local.get( path ) ).toEqual( { face_femme: {
    suppressed_by: 'face_masc', condition: 'both_above_threshold', require_unique_match: true, min_iou: 0.96,
  } } );
} );

test( 'looks expose type-specific starting strengths and promotion rules retain boolean values', async () => {
  vi.useFakeTimers();
  const rulePath = 'detector_backend.nudenet_v3.class_promotion';
  const { handlers } = settingsFixture( {
    default_censor_style: { type: 'pixel', strength: 10 },
    [ rulePath ]: { exposed_penis: [ { from: 'covered_penis', require_rendered_target: false } ] },
  } );
  const { registerStyleEditor } = await import( '../../src/settings/structured' );
  const { StyleEditor } = await import( '../../src/hide/StyleEditor' );
  registerStyleEditor( 'censor_style', StyleEditor );
  const host = await allSettings( handlers, 'default_censor_style' );
  const style = row( host, 'default_censor_style' );
  const strength = style.querySelector( 'input[type="number"]' )!;
  const hint = document.getElementById( strength.getAttribute( 'aria-describedby' )! );
  expect( hint?.textContent ).toMatch( /Greater than 0.*Start with 10.*larger blocks/i );
  await change( style.querySelector( 'select' )!, 'blur' );
  expect( hint?.textContent ).toMatch( /Start with 20.*wider blur kernel/i );
  await change( host.querySelector<HTMLInputElement>( 'input[type="search"]' )!, 'class_promotion' );
  const promotion = row( host, 'detector_backend.<backend>.class_promotion' );
  const field = promotion.querySelector<HTMLSelectElement>( '[data-field="require_rendered_target"] select' )!;
  expect( promotion.querySelector( 'legend' )?.textContent ).toBe( 'Rules for Exposed penis' );
  expect( field.value ).toBe( 'false' );
  expect( field.selectedOptions[ 0 ]?.textContent ).toBe( 'No' );
} );
