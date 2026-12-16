import { act, useState } from 'react';
import { expect, test, vi } from 'vitest';
import angular from '../../../assets/art/angular/style.json';
import cel from '../../../assets/art/cel/style.json';
import flat from '../../../assets/art/flat/style.json';
import ink from '../../../assets/art/ink/style.json';
import catalog from '../../../i18n/en-US/ui.json';
import type { PreviewRequest } from '../../src/hide/api';
import { button, change, checkEdits, click } from './editing-controls';
import { ipc, render, send } from './harness';
import { defaultPerson, modelsFixture } from './models-fixture';
import { entry, schema, settingsFixture } from './settings-fixture';

const art = { angular, cel, flat, ink };
const labels = schema.labels!.map( label => label.id );
const png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aX1sAAAAASUVORK5CYII=';

async function openHide( backend: 'nudenet_v3' | 'retinanet_v2', saved: Record<string, unknown> = {}, missingLabels = false ) {
  vi.useFakeTimers();
  const fixture = settingsFixture( { items_to_censor: [], art_style: 'flat' }, labels.map( label => {
    const available = schema.backends![ backend ]!.labels.includes( label );
    return { label, available, rendered: false, window: false, fields: {},
      ...( available ? {} : { unavailable: { code: 'label.not_in_model', params: { backend } } } ) };
  } ) );
  for ( const [ path, value ] of Object.entries( saved ) ) { fixture.local.set( path, value ); }
  let batch = 0;
  const preview = vi.fn( ( { data } ): unknown => {
    batch++;
    return { previews: ( data as { previews: PreviewRequest[] } ).previews.map( ( { art: request }, index ) => {
      const style = art[ request.style as keyof typeof art ];
      const [ kind, ...parts ] = request.item.split( '.' );
      const items = ( kind === 'tile' ? style.tiles : style.figures ) as Record<string, { canvas: number[]; boxes: unknown[] }>;
      const item = items[ parts.join( '.' ) ]!;
      const [ width, height ] = item.canvas;
      const key = ( batch * 100 + index ).toString( 16 ).padStart( 64, '0' );
      return { key, path: `/scratch/look_previews/${key}.png`, cached: false, width, height, boxes: item.boxes };
    } ) };
  } );
  ipc( { ...fixture.handlers, ...( missingLabels ? {
    'engine_request/config.get': () => ( { ...fixture.handlers['engine_request/config.get'](), labels: undefined } ),
  } : {} ), 'engine_request/preview.look': preview,
    'engine_request/models.list': () => ( { in_use: { person: null }, custom: {}, models: [] } ),
    set_unsaved: vi.fn(), look_image: () => Array.from( atob( png ), char => char.charCodeAt( 0 ) ) } );
  const { WhatToHide } = await import( '../../src/hide/WhatToHide' );
  const host = await render( <WhatToHide onHelp={vi.fn()} /> );
  await checkEdits();
  const tile = ( label: string ) => host.querySelector<HTMLElement>( `.hide-tile[data-label="${label}"]` )!;
  const toggle = ( label: string ) => tile( label ).querySelector( 'input' )!;
  const request = () => preview.mock.lastCall?.[ 0 ].data as { previews: PreviewRequest[]; overrides?: Record<string, unknown> };
  return { ...fixture, host, preview, request, tile, toggle };
}

test( 'all shipped art styles render every tile and presets send the selected label look to preview', async () => {
  const { host, tile, toggle, request, local } = await openHide( 'nudenet_v3' );
  expect( Array.from( host.querySelectorAll<HTMLElement>( '.hide-tile' ), row => row.dataset[ 'label' ] ).sort() )
    .toEqual( [ ...labels ].sort() );
  for ( const label of labels ) {
    const control = toggle( label );
    expect( control.checked, label ).toBe( false );
    await click( control );
    expect( control.checked, label ).toBe( true );
    await click( control );
    expect( control.checked, label ).toBe( false );
  }
  for ( const style of entry( 'art_style' ).choices as string[] ) {
    await click( host.querySelector<HTMLInputElement>( `input[name="art-style"][value="${style}"]` )! );
    await checkEdits();
    const tiles = request().previews.filter( item => item.art.item.startsWith( 'tile.' ) );
    expect( tiles.map( item => item.labels?.[ 0 ] ).sort() ).toEqual( [ ...labels ].sort() );
    expect( tiles.every( item => item.art.style === style ) ).toBe( true );
    expect( request().previews.slice( 0, 2 ).map( item => item.art.style ) ).toEqual( [ style, style ] );
    for ( const label of labels ) {
      expect( tile( label ).querySelector( 'img' )?.src ).toBe( `data:image/png;base64,${png}` );
      expect( Array.from( tile( label ).querySelectorAll( 'option:not(:disabled)' ), option => option.getAttribute( 'value' ) ) )
        .toEqual( schema.presets!.map( preset => preset.id ) );
    }
    expect( local.get( 'art_style' ) ).toBe( style );
  }
  const look = tile( 'exposed_breast' ).querySelector( 'select' )!;
  for ( const preset of schema.presets! ) {
    await change( look, preset.id );
    await checkEdits();
    expect( request().overrides ).toEqual( { 'item_overrides.exposed_breast.censor_style': preset.style } );
    expect( look.value ).toBe( preset.id );
  }
  expect( local.has( 'item_overrides.exposed_breast.censor_style' ) ).toBe( false );
} );

test( 'figure and grid share pending selection, with keyboard focus and no write before Apply', async () => {
  const { host, toggle, local, set, request } = await openHide( 'nudenet_v3' );
  const hotspot = () => host.querySelector<HTMLButtonElement>( '.hotspot[aria-label$="Exposed breasts"]' )!;
  const breast = toggle( 'exposed_breast' );
  expect( breast.checked ).toBe( false );
  await click( hotspot() );
  expect( breast.checked ).toBe( true );
  expect( hotspot().getAttribute( 'aria-pressed' ) ).toBe( 'true' );
  const key = ( target: HTMLElement, name: string ) => act( () => {
    target.dispatchEvent( new KeyboardEvent( 'keydown', { key: name, bubbles: true } ) );
  } );
  await act( () => { breast.focus(); } );
  expect( hotspot().classList.contains( 'focused' ) ).toBe( true );
  const index = Number( breast.dataset[ 'tileIndex' ] );
  await key( breast, 'ArrowRight' );
  expect( document.activeElement ).toBe( host.querySelector( `[data-tile-index="${index + 1}"]` ) );
  await key( document.activeElement as HTMLElement, 'End' );
  expect( document.activeElement ).toBe( host.querySelector( `[data-tile-index="${labels.length - 1}"]` ) );
  await key( document.activeElement as HTMLElement, 'Home' );
  expect( document.activeElement ).toBe( host.querySelector( '[data-tile-index="0"]' ) );
  await click( breast );
  expect( hotspot().getAttribute( 'aria-pressed' ) ).toBe( 'false' );
  await click( breast );
  const apply = button( host.querySelector( '.hide-pending' )!, 'Apply' );
  expect( apply.disabled ).toBe( true );
  await checkEdits();
  expect( request().overrides ).toEqual( { items_to_censor: [ 'exposed_breast' ] } );
  const data = { values: { items_to_censor: [ 'exposed_breast' ] }, dry_run: true, include_draft: true };
  expect( set ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data } ) );
  expect( host.querySelector( '.hide-pending .cost-notice' )?.textContent ).toContain( 'Every video is censored again' );
  expect( local.size ).toBe( 0 );
  expect( apply.disabled ).toBe( false );
  await click( apply );
  expect( set ).toHaveBeenLastCalledWith( expect.objectContaining( { data: { values: data.values, dry_run: false } } ) );
  expect( local.get( 'items_to_censor' ) ).toEqual( [ 'exposed_breast' ] );
  expect( toggle( 'exposed_breast' ).checked ).toBe( true );
} );

test.each( [ 'retinanet_v2', 'nudenet_v3' ] as const )( '%s exposes the correct covered-label availability', async backend => {
  const { toggle, tile, preview, set, local } = await openHide( backend );
  const initial = preview.mock.calls.length;
  for ( const label of [ 'covered_armpits', 'covered_anus' ] ) {
    const control = toggle( label );
    const available = backend === 'nudenet_v3';
    expect( control.getAttribute( 'aria-disabled' ) ).toBe( String( !available ) );
    const description = control.getAttribute( 'aria-describedby' );
    if ( available ) {
      expect( description ).toBeNull();
    } else {
      expect( document.getElementById( description! )?.textContent ).toMatch( /RetinaNet/i );
      expect( tile( label ).querySelector( 'select' )?.getAttribute( 'aria-describedby' ) ).toBe( description );
    }
    await click( control );
    expect( control.checked ).toBe( available );
  }
  await checkEdits();
  expect( local.size ).toBe( 0 );
  if ( backend === 'retinanet_v2' ) {
    expect( preview ).toHaveBeenCalledTimes( initial );
    expect( set ).not.toHaveBeenCalled();
  } else {
    expect( set ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( {
      data: { values: { items_to_censor: [ 'covered_armpits', 'covered_anus' ] }, dry_run: true, include_draft: true },
    } ) );
  }
} );

test.each( [ false, true ] )( 'reverse controls preserve unsupported saved roles with missing labels %s', async missing => {
  const { tile, set, local } = await openHide( 'retinanet_v2', {
    'reverse.enabled': true, 'reverse.censor.labels': [ 'covered_anus' ],
  }, missing );
  for ( const label of [ 'covered_anus', 'covered_armpits' ] ) {
    const control = tile( label ).querySelector<HTMLInputElement>( 'input[data-tile-index]' )!;
    const name = control.getAttribute( 'aria-label' );
    const reason = document.getElementById( control.getAttribute( 'aria-describedby' )! );
    expect( control.getAttribute( 'aria-disabled' ) ).toBe( 'true' );
    expect( reason?.textContent ).toContain( missing ? 'could not check' : 'retinanet_v2' );
    await act( () => { control.focus(); } );
    expect( document.activeElement ).toBe( control );
    await click( control );
    expect( control.getAttribute( 'aria-label' ) ).toBe( name );
  }
  await checkEdits();
  expect( set ).not.toHaveBeenCalled();
  expect( local.get( 'reverse.censor.labels' ) ).toEqual( [ 'covered_anus' ] );
  expect( tile( 'exposed_breast' ).querySelector( 'input[data-tile-index]' )?.getAttribute( 'aria-disabled' ) ).toBe( 'false' );
} );

test( 'reverse window, frame and person settings stay together across a mode change', async () => {
  const { host, tile, local, set } = await openHide( 'nudenet_v3' );
  const mode = ( name: string ) => host.querySelector<HTMLInputElement>( `.hide-mode input[value="${name}"]` )!;
  const strength = () => host.querySelector<HTMLInputElement>( '.hide-frame input[type="number"]' )!;
  await click( mode( 'reverse' ) );
  await click( tile( 'exposed_breast' ).querySelector<HTMLInputElement>( 'input[name="clear"]' )! );
  await change( strength(), '42' );
  await click( host.querySelector<HTMLInputElement>( '.hide-reverse input[type="checkbox"]' )! );
  await click( mode( 'normal' ) );
  await click( mode( 'reverse' ) );
  expect( strength().value ).toBe( '42' );
  await checkEdits();
  const values = {
    'reverse.enabled': true,
    ...expectedNewShowWindow( 'exposed_breast' ),
    'reverse.frame_style': { type: 'blur', method: 'triple_box', strength: 42, dim: 0.4 },
    'reverse.person_windows.enabled': true,
  };
  expect( set ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { values, dry_run: true, include_draft: true } } ) );
  expect( local.size ).toBe( 0 );
  await click( button( host.querySelector( '.draft-bar' )!, 'Apply' ) );
  expect( Object.fromEntries( local ) ).toEqual( values );
} );

test( 'only a direct frame edit reveals its focused field, leaving later scroll and focus alone', async () => {
  const { host } = await openHide( 'nudenet_v3' );
  await click( host.querySelector<HTMLInputElement>( '.hide-mode input[value="reverse"]' )! );
  const strength = host.querySelector<HTMLInputElement>( '.hide-frame input[type="number"]' )!;
  const reveal = vi.fn();
  strength.scrollIntoView = reveal;
  strength.focus();
  await change( strength, '42' );
  expect( reveal ).toHaveBeenCalledExactlyOnceWith( { block: 'nearest', inline: 'nearest' } );
  await checkEdits();
  expect( reveal ).toHaveBeenCalledTimes( 1 );
  await change( strength, '43' );
  const help = button( host.querySelector( '.hide-frame' )!, 'Learn more' );
  help.focus();
  await checkEdits();
  expect( document.activeElement ).toBe( help );
  expect( reveal ).toHaveBeenCalledTimes( 2 );
} );

test( 'a person switch clipped during focus is revealed without scrolling after focus leaves', async () => {
  const { host } = await openHide( 'nudenet_v3', { 'reverse.enabled': true } );
  const scroller = host.querySelector<HTMLElement>( '.hide-scroll' )!;
  const person = host.querySelector<HTMLInputElement>( '.person-windows-switch input' )!;
  const label = person.closest( 'label' )!;
  const help = button( host.querySelector( '.hide-frame' )!, 'Learn more' );
  const reveal = vi.fn();
  label.scrollIntoView = reveal;
  scroller.getBoundingClientRect = () => new DOMRect( 0, 0, 720, 320 );
  let top = 100;
  label.getBoundingClientRect = () => new DOMRect( 10, top, 200, 36 );
  person.getBoundingClientRect = () => new DOMRect( 10, top, 20, 20 );

  await act( () => { person.focus(); } );
  expect( document.activeElement ).toBe( person );
  expect( reveal ).not.toHaveBeenCalled();
  // A native focus can finish positioning the page after the focus event.
  top = 330;
  await act( () => { vi.advanceTimersToNextFrame(); } );
  expect( reveal ).toHaveBeenCalledExactlyOnceWith( { block: 'center', inline: 'nearest' } );

  await act( () => { person.blur(); top = 100; person.focus(); help.focus(); } );
  top = -40;
  await act( () => { vi.advanceTimersToNextFrame(); } );
  expect( document.activeElement ).toBe( help );
  expect( reveal ).toHaveBeenCalledTimes( 1 );
} );

test( 'a failed person download puts retry beside the checked switch and keeps the explanation', async () => {
  const models = modelsFixture();
  const install = vi.fn( () => ( { id: defaultPerson, queued: true } ) );
  ipc( { ...models.handlers, 'engine_request/models.install': install } );
  const { PersonWindows } = await import( '../../src/hide/PersonWindows' );
  function Panel() {
    const [ on, setOn ] = useState( false );
    return <PersonWindows on={on} disabled={false} onChange={setOn} />;
  }
  const host = await render( <Panel /> );
  const control = host.querySelector( 'input' )!;
  const hint = document.getElementById( control.getAttribute( 'aria-describedby' )! )!;
  control.focus();
  await click( control );
  expect( install ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { id: defaultPerson } } ) );
  models.setRow( defaultPerson, 'partial' );
  await send( 'engine-event', { name: 'models.state', data: {
    id: defaultPerson, state: 'failed', code: 'model.download_failed', params: { reason: 'network' },
  } } );
  const retry = button( host, 'Try the download again' );
  expect( control.closest( 'label' )!.nextElementSibling ).toBe( retry );
  expect( document.activeElement ).toBe( control );
  expect( control.checked ).toBe( true );
  expect( hint.isConnected ).toBe( true );
  expect( host.querySelector( '[role="status"]' )?.textContent ).toContain( 'not downloaded yet' );
  expect( host.querySelector( '[role="alert"]' )?.textContent ).toContain( 'connection was lost' );
  await click( retry );
  expect( install ).toHaveBeenCalledTimes( 2 );
  expect( control.checked ).toBe( true );
} );

const face = 'reverse.windows.face_masc.censor_style';
const activation = 'reverse.windows.face_masc.activates_background';
const shape = 'reverse.windows.face_masc.censor_shape';
const feathered = { type: 'show', feather: 0.25 };

function expectedNewShowWindow( label: string, look: { feather?: number } = {} ) {
  return {
    [`reverse.windows.${label}.censor_style`]: { type: 'show', ...look },
    [`reverse.windows.${label}.activates_background`]: true,
  };
}

async function reversePage( saved: Record<string, unknown> = {} ) {
  const page = await openHide( 'nudenet_v3', { 'reverse.enabled': true, ...saved } );
  const choice = ( name: string, label = 'face_masc' ) => page.tile( label ).querySelector<HTMLInputElement>( `input[name="${name}"]` )!;
  const role = ( label?: string ) => choice( 'trigger', label );
  // Replay the original window -> censor -> neither -> window regression
  // sequence using the two independent appearance controls.
  const advance = async ( label?: string ) => {
    const clear = choice( 'clear', label );
    const target = clear && !clear.checked ? clear : choice( 'censor', label );
    const checked = target.checked;
    await click( target );
    expect( target.checked ).toBe( !checked );
  };
  const editor = page.host.querySelector( '.hide-customize' )!;
  const activate = () => editor.querySelector<HTMLInputElement>( 'input[type="checkbox"][name="activates_background"]' )!;
  const feather = () => editor.querySelector<HTMLInputElement>( 'input[type="number"]' )!;
  const finish = ( action: string ) => click( button( page.host.querySelector( '.draft-bar' )!, action ) );
  return { ...page, role, choice, advance, editor, feather, finish, activate };
}

test.each( [ false, true ] )( 'Normal edits preserve inherited reverse choices with a remembered look %s', async remembered => {
  const active = 'reverse.censor.overrides.face_masc.censor_style';
  const dormant = 'reverse.censor.inactive.face_masc';
  const look = { censor_style: { type: 'pixel', strength: 20 }, min_track_hits: 2 };
  const { toggle, request, host, local } = await openHide( 'nudenet_v3', {
    'reverse.enabled': false, 'reverse.censor.labels': null, 'reverse.trigger.labels': [ 'face_femme' ],
    ...( remembered && { [ dormant ]: look } ),
  } );
  const apply = async () => {
    const control = button( host.querySelector( '.draft-bar' )!, 'Apply' );
    expect( control.disabled ).toBe( false );
    await click( control );
  };
  await click( toggle( 'face_masc' ) );
  await checkEdits();
  expect( request().overrides ).toEqual( { items_to_censor: [ 'face_masc' ], ...( remembered && {
    [ active ]: look.censor_style, 'reverse.censor.overrides.face_masc.min_track_hits': 2,
  } ) } );
  await apply();
  expect( local.has( dormant ) ).toBe( false );
  await click( toggle( 'face_masc' ) );
  await checkEdits();
  expect( request().overrides ).toEqual( { items_to_censor: [], ...( remembered && { [ dormant ]: look } ) } );
  await apply();
  expect( local.has( active ) ).toBe( false );
  expect( local.has( 'reverse.trigger.overrides.face_masc' ) ).toBe( false );
  expect( local.get( 'reverse.trigger.labels' ) ).toEqual( [ 'face_femme' ] );
  expect( local.get( dormant ) ).toEqual( remembered ? look : undefined );
} );

const summarySettings = {
  'reverse.frame_style': { type: 'blur', strength: 7, dim: 0.4 },
  'reverse.empty_frame': 'passthrough', 'reverse.trigger.hold_seconds': 0.5, 'reverse.fade_seconds': 0.25,
};

test.each( [ 'blur', 'pixel' ] )( 'whole-picture %s strength explains each scale without converting the saved value', async type => {
  const { host } = await reversePage( { ...summarySettings, 'reverse.frame_style': { type, strength: 7, dim: 0.4 } } );
  const frame = host.querySelector( '.hide-frame' )!;
  const label = Array.from( frame.querySelectorAll( 'label' ) ).find( item => item.textContent === 'Strength' )!;
  const strength = label.control as HTMLInputElement;
  const hint = document.getElementById( strength.getAttribute( 'aria-describedby' )! )!.textContent;
  expect( strength.value ).toBe( '7' );
  expect( hint ).toContain( 'With Style scaling set to Feature (default), 7 means 7% of the shorter side.' );
  expect( hint ).toContain( 'With Image, 7 means 7 thousandths of the longer side.' );
  expect( hint ).toContain( 'With None, 7 is unscaled.' );
} );

test( 'the live explanation distinguishes unknown, zero triggers and a continuous effect', async () => {
  const { host, handlers, local } = await reversePage( summarySettings );
  const summary = () => host.querySelector( '.reverse-summary[role="status"]' )!.textContent;
  expect( summary() ).toContain( 'could not confirm' );
  expect( summary() ).not.toContain( 'No available part' );
  const rows = handlers['engine_request/config.get']().labels;
  for ( const row of rows ) {
    Object.assign( row, { triggers_effect: false, triggers_detection: false, triggers_retained: false } );
  }
  const face = rows.find( row => row.label === 'face_femme' )!;
  Object.assign( face, { rendered: true, fields: { censor_style: { value: { type: 'pixel' } } } } );
  const reload = () => send( 'engine-event', { name: 'config.applied', data: { id: 'reload' } } );
  await reload();
  expect( summary() ).toBe( 'Pixelate female faces. No available part triggers the effect. The rest of the picture stays clear.' );
  local.set( 'reverse.empty_frame', 'obscure' );
  Object.assign( face, { triggers_effect: true, triggers_detection: true, triggers_retained: true } );
  await reload();
  expect( summary() ).toBe( 'Blur the whole picture and dim it by 40% throughout. Pixelate female faces.' );
} );

test( 'live explanation groups draft sources, inherited looks, visibility and independent censors', async () => {
  const { host, handlers, request, finish, choice } = await reversePage( summarySettings );
  const rows = handlers['engine_request/config.get']().labels;
  for ( const row of rows ) {
    Object.assign( row, { triggers_effect: false, triggers_detection: false, triggers_retained: false } );
  }
  const face = rows.find( row => row.label === 'face_femme' )!;
  const other = rows.find( row => row.label === 'face_masc' )!;
  Object.assign( face, { rendered: true, triggers_effect: true, triggers_detection: true, triggers_retained: true,
    fields: { censor_style: { value: { type: 'pixel' } } } } );
  Object.assign( other, { rendered: true, fields: face.fields } );
  Object.assign( rows.find( row => row.label === 'covered_breast' )!, {
    rendered: true, window: true, triggers_effect: true, triggers_detection: true, activates_background: false,
  } );
  Object.assign( rows.find( row => row.label === 'covered_anus' )!, { available: false, triggers_effect: true, triggers_detection: true } );
  await send( 'engine-event', { name: 'config.applied', data: { id: 'reload' } } );
  const text = () => host.querySelector( '.reverse-summary' )!.textContent;
  expect( text() ).toMatch( /female faces or covered breasts|covered breasts or female faces/ );
  expect( text() ).toContain( 'Tracking female faces also keeps the effect on.' );
  expect( text() ).toContain( 'Pixelate female faces.' );
  expect( text() ).toContain( 'Pixelate male faces even when the effect is off.' );
  expect( text() ).toContain( 'Keep covered breasts clear' );
  expect( text() ).not.toContain( 'covered anuses' );
  expect( text() ).toMatch( /0.5 s.*0.25 s/ );
  expect( choice( 'trigger', 'face_femme' ).checked ).toBe( true );
  expect( choice( 'censor', 'face_masc' ).checked ).toBe( true );
  const dim = host.querySelector<HTMLInputElement>( '.hide-frame input[max="100"]' )!;
  expect( dim.value ).toBe( '40' );
  await change( dim, '25' );
  Object.assign( face, { triggers_detection: false } );
  Object.assign( other, { window: true, triggers_effect: true, triggers_retained: true, activates_background: true } );
  await checkEdits();
  expect( request().overrides ).toEqual( { 'reverse.frame_style': { type: 'blur', strength: 7, dim: 0.25 } } );
  expect( text() ).toContain( 'dim it by 25%' );
  expect( text() ).toContain( 'detects covered breasts,' );
  expect( text() ).toContain( 'while censoring female faces' );
  expect( text() ).toContain( 'while showing male faces through a clear window' );
  expect( choice( 'trigger', 'face_femme' ).checked ).toBe( true );
  await change( dim, '0' );
  await checkEdits();
  expect( text() ).not.toContain( 'dim' );
  await finish( 'Discard' );
  expect( text() ).toContain( 'dim it by 40%' );
} );

test( 'reset uses the inherited engine decision and Discard returns to a saved opt-out', async () => {
  const flag = 'reverse.trigger.overrides.face_femme';
  const { host, set, handlers, request, choice, finish } = await reversePage( {
    ...summarySettings, [ flag ]: false, items_to_censor: [ 'face_femme' ], 'reverse.censor.labels': null,
  } );
  const saved = handlers['engine_request/config.get']();
  for ( const row of saved.labels ) {
    Object.assign( row, { triggers_effect: false, triggers_detection: false, triggers_retained: false } );
  }
  const face = saved.labels.find( row => row.label === 'face_femme' )!;
  Object.assign( face, { rendered: true, fields: { censor_style: { value: { type: 'pixel' } } } } );
  await send( 'engine-event', { name: 'config.applied', data: { id: 'reload' } } );
  const summary = () => host.querySelector( '.reverse-summary' )!.textContent;
  const trigger = choice( 'trigger', 'face_femme' );
  expect( trigger.checked ).toBe( false );
  await click( host.querySelector<HTMLButtonElement>( '.hide-reverse .fold-toggle' )! );
  const row = host.querySelector( '[data-path="reverse.trigger.overrides.<label>"]' )!;
  await change( row.querySelector( 'select' )!, flag );
  const draft = {
    settings: saved.settings.filter( setting => setting.path !== flag ),
    labels: saved.labels.map( item => item === face
      ? { ...item, triggers_effect: true, triggers_detection: true, triggers_retained: true } : item ),
  };
  set.mockReturnValueOnce( { draft, written: false, dry_run: true, moves: [ 'censor' ], may_move: [] } );
  await click( button( row, 'Reset to default' ) );
  expect( summary() ).toContain( 'Checking' );
  await checkEdits();
  expect( set ).toHaveBeenLastCalledWith( { name: 'config.reset', data: { paths: [ flag ], dry_run: true, include_draft: true } } );
  expect( request() ).toEqual( { previews: expect.any( Array ), resets: [ flag ] } );
  expect( trigger.checked ).toBe( true );
  expect( summary() ).toContain( 'when the model detects female faces' );
  expect( summary() ).toContain( 'Tracking keeps the effect on' );
  await finish( 'Discard' );
  expect( trigger.checked ).toBe( false );
  expect( summary() ).toContain( 'No available part triggers' );
} );

test( 'reverse figure toggles the same censor as the tile and keeps an explicit trigger choice', async () => {
  const { host, choice, request } = await reversePage( { 'reverse.trigger.overrides.face_femme': false } );
  const spot = host.querySelector<HTMLButtonElement>( '.hotspot[aria-label="Censor this part (Female face)"]' )!;
  await click( spot );
  expect( spot.getAttribute( 'aria-pressed' ) ).toBe( 'true' );
  expect( choice( 'trigger', 'face_femme' ).checked ).toBe( false );
  expect( choice( 'censor', 'face_femme' ).checked ).toBe( true );
  await checkEdits();
  expect( request().overrides ).toEqual( { 'reverse.censor.labels': [ 'face_femme' ] } );
  await click( choice( 'censor', 'face_femme' ) );
  expect( spot.getAttribute( 'aria-pressed' ) ).toBe( 'false' );
} );

test( 'the two switches cover all four states and keep an explicit opt-out through clear and restart', async () => {
  const flag = 'reverse.trigger.overrides.face_femme';
  const path = 'reverse.censor.overrides.face_femme.censor_style';
  const dormant = 'reverse.censor.inactive.face_femme';
  const pixel = schema.presets!.find( preset => preset.id === 'pixelate' )!.style;
  const { tile, host, request, set, finish, local } = await reversePage( { 'reverse.trigger.labels': [ 'face_masc' ] } );
  const part = tile( 'face_femme' );
  const control = ( name: string ) => part.querySelector<HTMLInputElement>( `input[name="${name}"]` )!;
  const state = ( trigger: boolean, censor: boolean ) => {
    expect( control( 'trigger' ).checked ).toBe( trigger );
    expect( control( 'censor' ).checked ).toBe( censor );
    expect( !!control( 'clear' ) ).toBe( !censor );
    expect( !!part.querySelector( 'select' ) ).toBe( censor );
  };
  state( false, false );
  await click( control( 'censor' ) );
  state( true, true );
  await click( control( 'trigger' ) );
  state( false, true );
  await change( part.querySelector( 'select' )!, 'pixelate' );
  await click( control( 'censor' ) );
  state( false, false );
  await click( control( 'clear' ) );
  state( false, false );
  expect( control( 'clear' ).checked ).toBe( true );
  await click( control( 'clear' ) );
  await checkEdits();
  const values = { [ flag ]: false, [ dormant ]: { censor_style: pixel } };
  expect( request().overrides ).toEqual( values );
  expect( part.querySelector( 'img' )?.src ).toBe( `data:image/png;base64,${png}` );
  expect( button( host.querySelector( '.draft-bar' )!, 'Apply' ).disabled ).toBe( false );
  await finish( 'Apply' );
  expect( set ).toHaveBeenLastCalledWith( { name: 'config.set', data: { values, dry_run: false } } );
  await send( 'engine-status', { state: 'stopped', code: 0, signal: null } );
  await send( 'engine-status', { state: 'ready', version: '2.0.0', pid: 43, protocol: 1 } );
  await click( control( 'trigger' ) );
  state( true, false );
  await finish( 'Discard' );
  await click( control( 'censor' ) );
  await checkEdits();
  state( false, true );
  expect( part.querySelector( 'select' )!.value ).toBe( 'pixelate' );
  expect( request() ).toEqual( { previews: expect.any( Array ), overrides: {
    [ path ]: pixel, 'reverse.censor.labels': [ 'face_femme' ],
  }, resets: [ dormant ] } );
  expect( local.get( flag ) ).toBe( false );
} );

test.each( [ 'saved', 'pending' ] )( 'moving a %s censor look keeps preview and Apply valid through restart', async origin => {
  const path = 'reverse.censor.overrides.face_masc.censor_style';
  const dormant = 'reverse.censor.inactive.face_masc';
  const flag = 'reverse.trigger.overrides.face_masc';
  const pixel = schema.presets!.find( preset => preset.id === 'pixelate' )!.style;
  const { tile, request, local, finish, advance } = await reversePage( {
    'reverse.censor.labels': [ 'face_masc' ], [ flag ]: false, ...( origin === 'saved' && { [ path ]: pixel } ),
  } );
  if ( origin === 'pending' ) { await change( tile( 'face_masc' ).querySelector( 'select' )!, 'pixelate' ); }
  await advance();
  await checkEdits();
  const overrides = { 'reverse.censor.labels': [], [ dormant ]: { censor_style: pixel } };
  expect( request() ).toEqual( { previews: expect.any( Array ), overrides, ...( origin === 'saved' && { resets: [ path ] } ) } );
  await advance();
  await checkEdits();
  expect( request().overrides ).toEqual( { ...overrides, ...expectedNewShowWindow( 'face_masc' ) } );
  await finish( 'Apply' );
  expect( local.has( path ) ).toBe( false );
  expect( local.get( dormant ) ).toEqual( { censor_style: pixel } );
  await send( 'engine-status', { state: 'stopped', code: 0, signal: null } );
  await send( 'engine-status', { state: 'ready', version: '2.0.0', pid: 43, protocol: 1 } );
  await advance();
  await checkEdits();
  expect( request().overrides?.[ path ] ).toEqual( pixel );
  await finish( 'Discard' );
  expect( local.has( path ) ).toBe( false );
  await advance();
  await checkEdits();
  await finish( 'Apply' );
  expect( local.get( path ) ).toEqual( pixel );
  expect( local.has( dormant ) ).toBe( false );
  expect( local.get( flag ) ).toBe( false );
} );

test( 'an explicit trigger overrides window activation and survives censor edits', async () => {
  const flag = 'reverse.trigger.overrides.face_masc';
  const { host, role, advance, activate, request, finish, local } = await reversePage( {
    [ face ]: feathered, [ activation ]: true, [ flag ]: false, 'reverse.trigger.labels': [ 'face_femme' ],
  } );
  await act( () => { role().focus(); } );
  expect( activate().checked ).toBe( false );
  expect( activate().disabled ).toBe( true );
  await advance();
  await checkEdits();
  expect( request().overrides ).toEqual( { 'reverse.censor.labels': [ 'face_masc' ] } );
  await finish( 'Apply' );
  expect( local.get( flag ) ).toBe( false );
  await click( host.querySelector<HTMLButtonElement>( '.hide-reverse .fold-toggle' )! );
  const row = host.querySelector( '[data-path="reverse.trigger.overrides.<label>"]' )!;
  await change( row.querySelector( 'select' )!, flag );
  await click( row.querySelector( 'input' )! );
  await checkEdits();
  expect( request().overrides ).toEqual( { [ flag ]: true } );
  await finish( 'Apply' );
  expect( local.get( flag ) ).toBe( true );
} );

test( 'a pending trigger opt-out wins when adding a censor outside the list', async () => {
  const flag = 'reverse.trigger.overrides.face_masc';
  const { host, advance, request, finish, local, handlers } = await reversePage( {
    [ face ]: feathered, [ activation ]: true, 'reverse.trigger.labels': [ 'face_femme' ],
  } );
  const view = handlers['engine_request/config.get']().labels.find( label => label.label === 'face_masc' )!;
  Object.assign( view, { window: true, triggers_effect: true, triggers_retained: true, triggers_detection: false } );
  await send( 'engine-event', { name: 'config.applied', data: { id: 'reload' } } );
  await click( host.querySelector<HTMLButtonElement>( '.hide-reverse .fold-toggle' )! );
  const row = host.querySelector( '[data-path="reverse.trigger.overrides.<label>"]' )!;
  await change( row.querySelector( 'select' )!, flag );
  const control = row.querySelector( 'input' )!;
  expect( control.checked ).toBe( true );
  await click( control );
  await advance();
  await checkEdits();
  expect( request().overrides ).toEqual( { 'reverse.censor.labels': [ 'face_masc' ], [ flag ]: false } );
  await finish( 'Apply' );
  expect( local.get( flag ) ).toBe( false );
} );

test( 'a new censor adds detection activation outside an explicit list and undo restores the saved window', async () => {
  const { advance, request } = await reversePage( {
    [ face ]: feathered, 'reverse.trigger.labels': [ 'face_femme' ],
  } );
  await advance();
  await checkEdits();
  expect( request().overrides ).toEqual( {
    'reverse.censor.labels': [ 'face_masc' ], 'reverse.trigger.overrides.face_masc': true,
  } );
  await advance();
  await advance();
  await checkEdits();
  expect( request().overrides ).toBeUndefined();
} );

test( 'reverse guidance follows saved and draft thresholds including zero, and points to the trigger controls', async () => {
  const trigger = 'reverse.trigger.min_prob';
  const evidence = 'reverse.person_windows.evidence_min_prob';
  const { host, finish, request } = await reversePage( {
    [ trigger ]: 0.21345, [ evidence ]: 0.58, 'reverse.person_windows.enabled': true,
  } );
  const guidance = () => host.querySelector( '.hide-mode' )!.textContent;
  const person = () => host.querySelector( '.person-windows .hide-hint' )!.textContent;
  expect( guidance() ).toContain( 'above 0.21345' );
  expect( person() ).toContain( 'at least 0.58' );
  const fold = host.querySelector<HTMLButtonElement>( '.hide-reverse .fold-toggle' )!;
  expect( fold.textContent ).toMatch( /^Show \d+ advanced settings$/ );
  await click( fold );
  expect( host.querySelector( '.hide-reverse [data-path="reverse.trigger.labels"] .setting-label' )?.textContent ).toBe( 'Trigger parts' );
  const field = ( path: string ) => host.querySelector<HTMLInputElement>( `.hide-reverse [data-path="${path}"] input[type="number"]` )!;
  await change( field( trigger ), '0' );
  await change( field( evidence ), '0.675' );
  await checkEdits();
  expect( guidance() ).toContain( 'above 0.00' );
  expect( person() ).toContain( 'at least 0.675' );
  expect( request().overrides ).toEqual( { [ trigger ]: 0, [ evidence ]: 0.675 } );
  await change( field( trigger ), '0.32' );
  await change( field( evidence ), '0' );
  expect( guidance() ).toContain( 'above 0.32' );
  expect( person() ).toContain( 'at least 0.00' );
  await finish( 'Discard' );
  expect( guidance() ).toContain( 'above 0.21345' );
  expect( person() ).toContain( 'at least 0.58' );
} );

test( 'missing thresholds leave the two conditions descriptive', async () => {
  const { host } = await reversePage();
  const text = host.querySelector( '.hide-mode' )!.textContent + host.querySelector( '.person-windows .hide-hint' )!.textContent;
  expect( text ).toContain( 'above the trigger confidence' );
  expect( text ).toContain( 'separate person evidence' );
  expect( text ).not.toMatch( /\d|undefined|null/ );
} );

test( 'an inherited window with no concrete settings stays Show until removed', async () => {
  const { handlers, role, choice, activate, set, request, advance } = await reversePage();
  const view = handlers['engine_request/config.get']().labels.find( label => label.label === 'face_masc' )!;
  Object.assign( view, { window: true, activates_background: false } );
  await send( 'engine-event', { name: 'config.applied', data: { id: 'reload' } } );
  await act( () => { role().focus(); } );
  expect( choice( 'clear' ).checked ).toBe( true );
  expect( activate().checked ).toBe( false );
  expect( set ).not.toHaveBeenCalled();
  await advance();
  expect( choice( 'censor' ).checked ).toBe( true );
  Object.assign( view, { window: false, activates_background: undefined } );
  await checkEdits();
  expect( request() ).toEqual( { previews: expect.any( Array ), resets: [ face ], overrides: { 'reverse.censor.labels': [ 'face_masc' ] } } );
} );

test( 'cancelling a new Show removes both fields and preserves other edits', async () => {
  const { advance, editor, activate, request, set, finish } = await reversePage();
  await advance( 'face_femme' );
  await advance();
  await click( activate() );
  await click( button( editor, 'Cancel' ) );
  await checkEdits();
  expect( activate() ).toBeNull();
  const values = expectedNewShowWindow( 'face_femme' );
  expect( request().overrides ).toEqual( values );
  await finish( 'Apply' );
  expect( set ).toHaveBeenLastCalledWith( { name: 'config.set', data: { values, dry_run: false } } );
} );

test( 'an activation reset survives role switching and restart without changing the saved look', async () => {
  const { role, advance, activate, request, set, finish, local } = await reversePage( { [ face ]: feathered, [ activation ]: true } );
  await act( () => { role().focus(); } );
  expect( activate().checked ).toBe( true );
  await click( button( activate().closest( 'div' )!, 'Reset to default' ) );
  expect( activate().checked ).toBe( false );
  await advance();
  await advance();
  await advance();
  await send( 'engine-status', { state: 'stopped', code: 0, signal: null } );
  await send( 'engine-status', { state: 'ready', version: '2.0.0', pid: 43, protocol: 1 } );
  await checkEdits();
  expect( activate().checked ).toBe( false );
  expect( request() ).toEqual( { previews: expect.any( Array ), resets: [ activation ] } );
  await finish( 'Apply' );
  expect( set ).toHaveBeenLastCalledWith( { name: 'config.reset', data: { paths: [ activation ], dry_run: false } } );
  expect( local.has( activation ) ).toBe( false );
  expect( local.get( face ) ).toEqual( feathered );
} );

test( 'switching detectors hides unavailable activation and reloading restores the saved choice', async () => {
  const path = 'reverse.windows.covered_anus.activates_background';
  const { role, activate, handlers, local, set } = await reversePage( { [ path ]: true } );
  const control = role( 'covered_anus' );
  await act( () => { control.focus(); } );
  expect( activate().checked ).toBe( true );
  const view = handlers['engine_request/config.get']().labels.find( label => label.label === 'covered_anus' )!;
  const reload = () => send( 'engine-event', { name: 'config.applied', data: { id: 'model' } } );
  Object.assign( view, { available: false, unavailable: { code: 'label.not_in_model', params: { backend: 'retinanet_v2' } } } );
  await reload();
  expect( activate() ).toBeNull();
  expect( control.getAttribute( 'aria-disabled' ) ).toBe( 'true' );
  await click( control );
  Object.assign( view, { available: true, unavailable: undefined } );
  await reload();
  await checkEdits();
  expect( activate().checked ).toBe( true );
  expect( local.get( path ) ).toBe( true );
  expect( set ).not.toHaveBeenCalled();
} );

test( 'Show keeps its explicit opt-out through role changes, review and readback with independent triggers', async () => {
  const triggers = [ 'face_masc', 'face_femme' ];
  const { host, advance, activate, request, finish, local, set } = await reversePage( {
    'reverse.trigger.labels': triggers, 'reverse.empty_frame': 'obscure',
  } );
  await advance();
  expect( activate().checked ).toBe( true );
  expect( activate().labels?.[ 0 ]?.textContent ).toBe( 'Trigger effect when Male face is visible' );
  expect( activate().tabIndex ).toBe( 0 );
  expect( document.getElementById( activate().getAttribute( 'aria-describedby' )! )?.textContent )
    .toContain( 'Male face is also a trigger part' );
  expect( host.textContent ).toContain( 'Without a qualifying trigger, your “Frames with nothing found” setting keeps the whole-picture effect on.' );
  await click( activate() );
  await advance();
  expect( activate() ).toBeNull();
  await advance();
  await checkEdits();
  expect( host.querySelector( '.suspended-notice' )?.textContent ).toContain( 'Male face' );
  expect( set ).not.toHaveBeenCalled();
  await advance();
  await checkEdits();
  const values = { [ face ]: { type: 'show' }, [ activation ]: false };
  expect( activate().checked ).toBe( false );
  expect( request().overrides ).toEqual( values );
  expect( set ).toHaveBeenCalledExactlyOnceWith( { name: 'config.set', data: { values, dry_run: true, include_draft: true } } );
  await finish( 'Apply' );
  expect( set ).toHaveBeenLastCalledWith( { name: 'config.set', data: { values, dry_run: false } } );
  expect( local.get( 'reverse.trigger.labels' ) ).toEqual( triggers );
  expect( activate().checked ).toBe( false );
  await advance();
  await checkEdits();
  expect( request() ).toEqual( { previews: expect.any( Array ), overrides: { 'reverse.censor.labels': [ 'face_masc' ] },
    resets: [ face, activation ] } );
} );

test( 'legacy Show activation is opt-in and a busy review can be cancelled without changing the trigger list', async () => {
  const { host, role, activate, editor, set, request, local } = await reversePage( {
    [ face ]: { type: 'show' }, 'reverse.trigger.labels': [], 'reverse.empty_frame': 'passthrough',
  } );
  await act( () => { role().focus(); } );
  expect( activate().checked ).toBe( false );
  expect( host.textContent ).toContain( 'Without a qualifying trigger, the whole-picture effect stays off.' );
  expect( host.textContent ).not.toContain( 'also a trigger part' );
  set.mockImplementationOnce( () => { throw { code: 'config.busy', params: { job: 'active' } }; } );
  await click( activate() );
  await checkEdits();
  expect( activate().checked ).toBe( true );
  expect( request().overrides ).toEqual( { [ activation ]: true } );
  expect( set ).toHaveBeenCalledExactlyOnceWith( { name: 'config.set', data: {
    values: { [ activation ]: true }, dry_run: true, include_draft: true,
  } } );
  expect( host.querySelector( '.busy-choices' ) ).toBeTruthy();
  await click( button( editor, 'Cancel' ) );
  await checkEdits();
  expect( activate().checked ).toBe( false );
  expect( request().overrides ).toBeUndefined();
  expect( host.querySelector( '.draft-bar' ) ).toBeNull();
  expect( local.has( activation ) ).toBe( false );
  expect( local.get( 'reverse.trigger.labels' ) ).toEqual( [] );
} );

test( 'cycling a saved window restores its pending look in the editor, preview, dry run and write', async () => {
  const { role, advance, feather, request, set, local, finish } = await reversePage( { [ face ]: { type: 'show' } } );
  await act( () => { role().focus(); } );
  await change( feather(), '0.25' );
  await checkEdits();
  const values = { [ face ]: feathered };
  expect( request().overrides ).toEqual( values );
  await advance();
  await checkEdits();
  const hidden = { 'reverse.censor.labels': [ 'face_masc' ] };
  expect( request() ).toEqual( { previews: expect.any( Array ), overrides: hidden, resets: [ face ] } );
  expect( set ).toHaveBeenLastCalledWith( { name: 'config.set', data: {
    values: hidden, resets: [ face ], dry_run: true, include_draft: true,
  } } );
  await advance();
  await checkEdits();
  expect( request() ).toEqual( { previews: expect.any( Array ), resets: [ face ] } );
  expect( set ).toHaveBeenLastCalledWith( { name: 'config.reset', data: { paths: [ face ], dry_run: true, include_draft: true } } );
  await advance();
  expect( feather().value ).toBe( '0.25' );
  await checkEdits();
  expect( document.activeElement ).toBe( role() );
  expect( feather().value ).toBe( '0.25' );
  expect( request() ).toEqual( { previews: expect.arrayContaining( [
    { art: { style: 'flat', item: 'tile.face_masc.male' }, mode: 'reverse', frame: 'on', seed: 0 },
  ] ), overrides: values } );
  expect( set ).toHaveBeenLastCalledWith( { name: 'config.set', data: { values, dry_run: true, include_draft: true } } );
  expect( local.get( face ) ).toEqual( { type: 'show' } );
  await finish( 'Apply' );
  expect( set ).toHaveBeenLastCalledWith( { name: 'config.set', data: { values, dry_run: false } } );
  expect( local.get( face ) ).toEqual( feathered );
} );

test( 'the figure shortcut preserves selection and each accessible switch names its part and action', async () => {
  const { host, role, choice, advance, set } = await reversePage();
  const jump = button( host.querySelector( '.hide-figures' )!, 'Go to larger tile controls' );
  await act( () => { role().focus(); jump.focus(); } );
  await click( jump );
  expect( document.activeElement ).toBe( role() );
  expect( host.querySelectorAll( '[data-tile-index][tabindex="0"]' ) ).toHaveLength( 1 );
  await checkEdits();
  expect( set ).not.toHaveBeenCalled();
  expect( [ catalog['hide.tile.trigger'], catalog['hide.tile.censor'], catalog['hide.tile.clear'] ] )
    .toEqual( [ 'Trigger effect', 'Censor this part', 'Keep clear during the effect' ] );
  for ( const key of [ 'trigger', 'censor', 'clear' ] as const ) {
    const input = choice( key );
    expect( input.tabIndex ).toBe( 0 );
    expect( input.getAttribute( 'aria-label' ) ).toBe( `${catalog[ `hide.tile.${key}` ]} for Male face` );
    expect( input.labels?.[ 0 ]?.textContent ).toBe( catalog[ `hide.tile.${key}` ] );
  }
  for ( const selected of [ 'clear', 'censor', 'neither' ] ) {
    await advance();
    expect( choice( 'censor' ).checked ).toBe( selected === 'censor' );
    expect( choice( 'clear' )?.checked ?? false ).toBe( selected === 'clear' );
    expect( document.activeElement ).toBe( role() );
  }
  await act( () => { role().dispatchEvent( new KeyboardEvent( 'keydown', { key: 'Home', bubbles: true } ) ); } );
  expect( document.activeElement ).toBe( host.querySelector( '[data-tile-index="0"]' ) );
  expect( host.querySelector( '.draft-bar' ) ).toBeNull();
  expect( host.querySelector( '.suspended-notice' ) ).toBeNull();
} );

test( 'cycling new windows through an empty draft keeps interleaved edits separate', async () => {
  const { advance, feather, request, host, finish, set } = await reversePage();
  await advance();
  await change( feather(), '0.25' );
  await advance();
  await advance();
  await checkEdits();
  expect( host.querySelector( '.draft-bar' ) ).toBeNull();
  expect( request().overrides ).toBeUndefined();
  expect( set ).not.toHaveBeenCalled();
  await advance( 'face_femme' );
  expect( feather() ).toBeInstanceOf( HTMLInputElement );
  expect( feather().value ).toBe( '' );
  await change( feather(), '0' );
  await advance( 'face_femme' );
  await advance();
  await checkEdits();
  const firstWindow = expectedNewShowWindow( 'face_masc', { feather: 0.25 } );
  expect( request().overrides ).toEqual( { ...firstWindow, 'reverse.censor.labels': [ 'face_femme' ] } );
  await advance( 'face_femme' );
  await advance( 'face_femme' );
  await checkEdits();
  const values = { ...firstWindow, ...expectedNewShowWindow( 'face_femme', { feather: 0 } ) };
  expect( request().overrides ).toEqual( values );
  await finish( 'Apply' );
  expect( set ).toHaveBeenLastCalledWith( { name: 'config.set', data: { values, dry_run: false } } );
} );

test( 'an inactive customization guards work without a cost, preview override or empty write', async () => {
  const { host, advance, feather, request, set } = await reversePage();
  const { getGuard, protect, stay } = await import( '../../src/unsaved' );
  const start = vi.fn();
  const leave = vi.fn();
  await advance();
  await change( feather(), '0.25' );
  for ( let i = 0; i < 2; i++ ) {
    await advance();
    await advance();
    await checkEdits();
    expect( host.querySelector( '.draft-bar' ) ).toBeNull();
    expect( host.querySelector( '.suspended-notice [role="status"]' )?.textContent ).toMatch( /Male face.*Keep clear.*Discard/ );
    expect( request().overrides ).toBeUndefined();
    expect( getGuard() ).toMatchObject( { count: 0, canApply: false, check: { state: 'idle' } } );
    expect( await getGuard()!.apply() ).toBe( false );
    protect( 'work', start );
    expect( start ).not.toHaveBeenCalled();
    stay();
    await advance();
    expect( feather().value ).toBe( '0.25' );
  }
  await advance();
  await advance();
  protect( 'leave', leave );
  expect( leave ).not.toHaveBeenCalled();
  await act( () => { getGuard()!.discard(); } );
  expect( leave ).toHaveBeenCalledOnce();
  expect( start ).not.toHaveBeenCalled();
  expect( getGuard() ).toBeNull();
  await advance();
  expect( feather().value ).toBe( '' );
  expect( set ).not.toHaveBeenCalled();
} );

test( 'plain Show and cleared customizations leave no warning or guard', async () => {
  const { host, advance, feather, set } = await reversePage();
  const { getGuard } = await import( '../../src/unsaved' );
  for ( const clear of [ false, true ] ) {
    await advance();
    if ( clear ) {
      await change( feather(), '0.25' );
      await change( feather(), '' );
    }
    await advance();
    expect( host.querySelector( '.draft-bar' )?.textContent ).not.toContain( 'Male face' );
    await advance();
    await checkEdits();
    expect( host.querySelector( '.draft-bar, .suspended-notice' ) ).toBeNull();
    expect( getGuard() ).toBeNull();
  }
  expect( set ).not.toHaveBeenCalled();
} );

test( 'changed warnings return to view and inactive Discard clears all named windows without a write', async () => {
  const { host, advance, feather, set } = await reversePage();
  const { getGuard } = await import( '../../src/unsaved' );
  for ( const label of [ 'face_masc', 'face_femme' ] ) {
    await advance( label );
    await change( feather(), '0' );
    const details = host.querySelector( '[aria-label="Review changes"]' )!;
    details.scrollTop = 100;
    await advance( label );
    expect( details.scrollTop ).toBe( 0 );
    expect( details.textContent ).toContain( 'only active changes' );
    await advance( label );
  }
  await checkEdits();
  const notice = host.querySelector( '.suspended-notice' )!;
  expect( notice.textContent ).toMatch( /Male face.*Female face.*Keep clear/ );
  expect( Array.from( notice.querySelectorAll( 'button' ), item => item.textContent ) ).toEqual( [ 'Discard' ] );
  await click( button( notice, 'Discard' ) );
  expect( getGuard() ).toBeNull();
  for ( const label of [ 'face_masc', 'face_femme' ] ) {
    await advance( label );
    expect( feather().value ).toBe( '' );
  }
  expect( set ).not.toHaveBeenCalled();
} );

test( 'review keeps actions outside the scrolling cost and applies only active edits', async () => {
  const { host, advance, feather, request, set, local } = await reversePage();
  const { getGuard, protect } = await import( '../../src/unsaved' );
  await advance();
  await change( feather(), '0.25' );
  await advance();
  await advance();
  await advance( 'face_femme' );
  await checkEdits();
  const bar = host.querySelector( '.draft-bar' )!;
  const details = bar.querySelector( '[aria-label="Review changes"]' );
  expect( details?.querySelector( '.cost-notice' ) ).toBeTruthy();
  expect( details?.contains( button( bar, 'Apply' ) ) ).toBe( false );
  expect( button( bar, 'Discard' ).parentElement ).toBe( button( bar, 'Apply' ).parentElement );
  expect( bar.textContent ).toMatch( /only active changes.*Male face.*Keep clear.*Discard/ );
  const values = expectedNewShowWindow( 'face_femme' );
  expect( request().overrides ).toEqual( values );
  expect( set ).toHaveBeenCalledExactlyOnceWith( { name: 'config.set', data: { values, dry_run: true, include_draft: true } } );
  expect( getGuard()?.count ).toBe( 2 );
  const start = vi.fn();
  protect( 'work', start );
  expect( start ).not.toHaveBeenCalled();
  await act( async () => { await getGuard()!.apply(); } );
  expect( start ).toHaveBeenCalledOnce();
  expect( getGuard() ).toBeNull();
  expect( set ).toHaveBeenLastCalledWith( { name: 'config.set', data: { values, dry_run: false } } );
  expect( local.has( face ) ).toBe( false );
  await advance();
  expect( feather().value ).toBe( '' );
} );

test( 'canceling an unrelated edit keeps a suspended look, canceling the restored look ends it', async () => {
  const { role, advance, feather, host, editor, request, set } = await reversePage( { [ face ]: { type: 'show' } } );
  await act( () => { role().focus(); } );
  await change( feather(), '0.25' );
  await advance();
  await advance();
  const frame = host.querySelector( '.hide-frame' )!;
  await change( frame.querySelector<HTMLInputElement>( 'input[type="number"]' )!, '19' );
  await click( button( frame, 'Cancel' ) );
  await advance();
  expect( feather().value ).toBe( '0.25' );
  await click( button( editor, 'Cancel' ) );
  await advance();
  await advance();
  await advance();
  await checkEdits();
  expect( feather().value ).toBe( '' );
  expect( request().overrides ).toBeUndefined();
  expect( host.querySelector( '.draft-bar' ) ).toBeNull();
  expect( set ).not.toHaveBeenCalled();
} );

test( 'cycling a window restores an explicit reset while keeping its other saved fields', async () => {
  const { role, advance, editor, request, finish, set, local } = await reversePage( { [ face ]: feathered, [ shape ]: 'ellipse' } );
  await act( () => { role().focus(); } );
  await click( button( editor, 'Reset to default' ) );
  await advance();
  await checkEdits();
  expect( request() ).toMatchObject( { resets: [ face, shape ] } );
  await advance();
  await advance();
  await checkEdits();
  expect( request() ).toEqual( { previews: expect.any( Array ), resets: [ face ] } );
  await finish( 'Apply' );
  expect( set ).toHaveBeenLastCalledWith( { name: 'config.reset', data: { paths: [ face ], dry_run: false } } );
  expect( local.has( face ) ).toBe( false );
  expect( local.get( shape ) ).toBe( 'ellipse' );
} );

test( 'cycling preserves a pending shape and a reset to inherited reverse labels', async () => {
  const { host, role, advance, request, finish, set } = await reversePage( {
    [ face ]: feathered, 'reverse.censor.labels': [ 'face_femme' ],
  } );
  await act( () => { role().focus(); } );
  await click( button( host.querySelector( '.hide-tiles' )!, 'Reset to default' ) );
  await click( host.querySelector<HTMLButtonElement>( '.hide-advanced > button' )! );
  const field = host.querySelector<HTMLSelectElement>( '[data-path="reverse.windows.<label>.censor_shape"] select' )!;
  await change( field, String( entry( 'reverse.windows.<label>.censor_shape' ).choices!.indexOf( 'ellipse' ) ) );
  await checkEdits();
  const values = { [ shape ]: 'ellipse' };
  const resets = [ 'reverse.censor.labels' ];
  expect( request() ).toMatchObject( { overrides: values, resets } );
  await advance();
  await checkEdits();
  expect( request().overrides ).toEqual( { 'reverse.censor.labels': [ 'face_masc' ] } );
  await advance();
  await advance();
  await checkEdits();
  expect( request() ).toMatchObject( { overrides: values, resets } );
  await finish( 'Apply' );
  expect( set ).toHaveBeenLastCalledWith( { name: 'config.set', data: { values, resets, dry_run: false } } );
} );

test.each( [ 'Apply', 'Discard' ] )( '%s ends the lifetime of inactive window edits', async action => {
  const { role, advance, feather, finish, request, set, local } = await reversePage( { [ face ]: { type: 'show' }, [ shape ]: 'ellipse' } );
  await act( () => { role().focus(); } );
  await change( feather(), '0.25' );
  await advance();
  await checkEdits();
  await finish( action );
  if ( action === 'Apply' ) {
    expect( set ).toHaveBeenLastCalledWith( { name: 'config.set', data: {
      values: { 'reverse.censor.labels': [ 'face_masc' ] }, resets: [ face, shape ], dry_run: false,
    } } );
    expect( local.has( face ) ).toBe( false );
  } else {
    expect( set ).toHaveBeenCalledTimes( 1 );
    await advance();
  }
  await advance();
  await advance();
  await checkEdits();
  expect( feather().value ).toBe( '' );
  expect( request().overrides ).toEqual( action === 'Apply'
    ? { ...expectedNewShowWindow( 'face_masc' ), 'reverse.censor.labels': [] } : undefined );
} );

test( 'a covered part selects clothed art and its live editor without applying', async () => {
  const { host, tile, toggle, local } = await openHide( 'nudenet_v3' );
  await click( toggle( 'covered_belly' ) );
  const panel = host.querySelector<HTMLElement>( '.hide-customize' )!;
  expect( panel ).not.toBeNull();
  const selected = panel.querySelector( 'select' )!;
  expect( selected.value ).toBe( 'item_overrides.covered_belly.censor_style' );
  expect( panel.textContent ).not.toContain( 'is not hidden' );
  await change( tile( 'covered_breast' ).querySelector( 'select' )!, 'pixelate' );
  expect( selected.value ).toBe( 'item_overrides.covered_breast.censor_style' );
  expect( panel.textContent ).toContain( 'is not hidden' );
  expect( host.querySelector<HTMLInputElement>( 'input[value="clothed"]' )?.checked ).toBe( true );
  await checkEdits();
  await click( host.querySelector<HTMLButtonElement>( '.hotspot[aria-label$="Covered breasts"]' )! );
  expect( toggle( 'covered_breast' ).checked ).toBe( true );
  const strength = panel.querySelector<HTMLInputElement>( 'input[type="number"]' )!;
  expect( strength.value ).toBe( '20' );
  await act( () => { strength.focus(); } );
  await change( strength, '31' );
  await checkEdits();
  expect( document.activeElement ).toBe( strength );
  expect( tile( 'covered_breast' ).querySelector( 'select' )!.value ).toBe( '' );
  expect( local.size ).toBe( 0 );
} );

test.each( [ 'normal', 'reverse' ] as const )( 'full figures compare the saved %s mode and selection, then refresh after Apply', async savedMode => {
  const { host, preview, local, tile, toggle } = await openHide( 'nudenet_v3' );
  const other = savedMode === 'normal' ? 'reverse' : 'normal';
  const choose = ( mode: string ) => click( host.querySelector<HTMLInputElement>( `.hide-mode input[value="${mode}"]` )! );
  const apply = async () => {
    await checkEdits();
    await click( button( host.querySelector( '.draft-bar' )!, 'Apply' ) );
    await checkEdits();
  };
  if ( savedMode === 'reverse' ) { await choose( savedMode ); await apply(); }
  await choose( other );
  if ( other === 'normal' ) { await click( toggle( 'covered_belly' ) ); }
  else { await click( tile( 'covered_belly' ).querySelector<HTMLInputElement>( 'input[name="clear"]' )! ); }
  await click( button( host.querySelector( '.figure-compare' )!, 'Expand and compare' ) );
  await checkEdits();
  const requests = () => preview.mock.calls.map( ( [ args ] ) => args.data as { previews: PreviewRequest[]; overrides?: Record<string, unknown> } );
  const saved = () => requests().filter( data => data.previews.length === 1 && data.previews[ 0 ]!.frame === undefined && data.previews[ 0 ]!.art.item.startsWith( 'figure.' ) );
  const proposed = requests().findLast( data => data.previews.length > 1 && data.overrides !== undefined )!;
  const art = { style: 'flat', item: 'figure.female.front.clothed' };
  expect( saved().at( -1 ) ).toEqual( { previews: [ { art, seed: 0, mode: savedMode } ] } );
  expect( proposed.previews[ 0 ] ).toEqual( { art, seed: 0, mode: other } );
  expect( proposed.overrides ).toEqual( { 'reverse.enabled': other === 'reverse', ...( other === 'normal'
    ? { items_to_censor: [ 'covered_belly' ] } : expectedNewShowWindow( 'covered_belly' ) ) } );
  expect( local.has( 'items_to_censor' ) ).toBe( false );
  const count = saved().length;
  await apply();
  expect( saved() ).toHaveLength( count + 1 );
  expect( saved().at( -1 ) ).toEqual( { previews: [ { art, seed: 0, mode: other } ] } );
  expect( host.querySelectorAll( '.figure-compare .comparison-pair img' ) ).toHaveLength( 2 );
} );

test( 'off tiles force a labelled sample while full figures follow the actual switches', async () => {
  const { host, tile, toggle, preview, local } = await openHide( 'nudenet_v3' );
  await change( tile( 'covered_breast' ).querySelector( 'select' )!, 'bars' );
  const editor = host.querySelector( '.hide-customize' )!;
  const figures = host.querySelector( '.figure-compare' )!;
  await click( button( editor, 'Expand and compare' ) );
  await click( button( figures, 'Expand and compare' ) );
  await checkEdits();
  expect( editor.textContent ).toContain( 'even when switched off' );
  expect( toggle( 'covered_breast' ).checked ).toBe( false );
  const saved = () => preview.mock.calls.map( ( [ args ] ) => args.data as { previews: PreviewRequest[] } )
    .filter( data => data.previews.length === 1 );
  const sample = { art: { style: 'flat', item: 'tile.covered_breast.female' }, seed: 0, labels: [ 'covered_breast' ] };
  const figure = { art: { style: 'flat', item: 'figure.female.front.clothed' }, seed: 0, mode: 'normal' };
  expect( saved() ).toEqual( expect.arrayContaining( [ { previews: [ sample ] }, { previews: [ figure ] } ] ) );
  await click( toggle( 'covered_breast' ) );
  await checkEdits();
  const data = preview.mock.lastCall![ 0 ].data;
  expect( data.previews ).toContainEqual( sample );
  expect( data.previews[ 0 ] ).toEqual( figure );
  expect( data.overrides.items_to_censor ).toEqual( [ 'covered_breast' ] );
  expect( local.size ).toBe( 0 );
  const count = saved().length;
  await click( button( host.querySelector( '.draft-bar' )!, 'Apply' ) );
  await checkEdits();
  expect( saved() ).toHaveLength( count + 2 );
  expect( saved().slice( -2 ) ).toEqual( expect.arrayContaining( [ { previews: [ sample ] }, { previews: [ figure ] } ] ) );
} );

test( 'Advanced keeps axes and weights separate and Choose has one set of switches', async () => {
  const { host, tile, request } = await openHide( 'nudenet_v3' );
  await change( tile( 'face_masc' ).querySelector( 'select' )!, 'blur' );
  const editor = host.querySelector( '.hide-customize' )!;
  const more = editor.querySelector<HTMLDetailsElement>( 'details.look-advanced' )!;
  expect( more.open ).toBe( false );
  expect( more.textContent ).toContain( 'Blur method' );
  expect( more.textContent ).toContain( 'Overlap handling' );
  const field = ( name: string ) => Array.from( editor.querySelectorAll( '.style-field label' ) )
    .find( label => label.textContent === name )!.parentElement!;
  expect( field( 'Feather' ).textContent?.match( /0 to 1/g ) ).toHaveLength( 1 );
  await click( button( editor, 'Add a look' ) );
  await click( more.querySelector( 'summary' )! );
  expect( more.open ).toBe( true );
  for ( const [ name, value ] of [ [ 'Horizontal padding', '0' ], [ 'Vertical padding', '0.2' ], [ 'Weight', '3' ] ] as const ) {
    const input = field( name ).querySelector( 'input' )!;
    expect( more.contains( input ) ).toBe( true );
    await change( input, value );
  }
  const advanced = host.querySelector( '.hide-advanced' )!;
  const reveal = advanced.querySelector( 'button' )!;
  expect( reveal.getAttribute( 'aria-expanded' ) ).toBe( 'false' );
  await click( reveal );
  for ( const path of [ 'art_style', 'items_to_censor' ] ) {
    expect( host.querySelector( `[data-path="${path}"]` ) ).toBeNull();
  }
  for ( const path of [ 'default_censor_shape', 'item_overrides.<label>.censor_shape', 'censor_scale_strategy',
    'type_default_shapes.<style_type>', 'censor_overlap_strategy.<style_type>', 'default_censor_style' ] ) {
    expect( advanced.querySelectorAll( `[data-path="${path}"]` ) ).toHaveLength( 1 );
  }
  await checkEdits();
  expect( request().overrides ).toEqual( { 'item_overrides.face_masc.censor_style': [
    { type: 'blur', method: 'triple_box', strength: 65, weight: 1 },
    { type: 'blur', method: 'triple_box', strength: 65, weight: 3, width_area_safety: 0, height_area_safety: 0.2 },
  ] } );
} );

test( 'reverse frame and window compare matching forced samples with separate saved and proposed settings', async () => {
  const { host, tile, preview } = await openHide( 'nudenet_v3' );
  await click( host.querySelector<HTMLInputElement>( '.hide-mode input[value="reverse"]' )! );
  await click( tile( 'face_masc' ).querySelector<HTMLInputElement>( 'input[name="clear"]' )! );
  const editor = host.querySelector( '.hide-customize' )!;
  const frame = host.querySelector( '.hide-frame' )!;
  await change( frame.querySelector<HTMLInputElement>( 'input[type="number"]' )!, '19' );
  await change( editor.querySelector<HTMLInputElement>( 'input[type="number"]' )!, '0.25' );
  for ( const panel of [ editor, frame ] ) {
    expect( panel.textContent ).toContain( 'force the frame on' );
    expect( panel.textContent ).toContain( 'Demonstration · Both sides force the frame on using illustrated boxes. Run a photo or preview a video to see actual detections.' );
    expect( panel.textContent ).not.toContain( 'qualifying trigger intervals' );
    await click( button( panel, 'Expand and compare' ) );
  }
  await checkEdits();
  const data = preview.mock.calls.map( ( [ args ] ) => args.data );
  const overrides = { 'reverse.enabled': true, ...expectedNewShowWindow( 'face_masc', { feather: 0.25 } ),
    'reverse.frame_style': { type: 'blur', method: 'triple_box', dim: 0.4, strength: 19 } };
  for ( const item of [ 'tile.face_masc.male', 'figure.female.front.clothed' ] ) {
    const sample = { art: { style: 'flat', item }, mode: 'reverse', frame: 'on', seed: 0 };
    expect( data ).toContainEqual( { previews: [ sample ] } );
    expect( data ).toContainEqual( { previews: expect.arrayContaining( [ sample ] ), overrides } );
  }
  await click( tile( 'face_masc' ).querySelector<HTMLInputElement>( 'input[name="censor"]' )! );
  await change( tile( 'face_masc' ).querySelector( 'select' )!, 'bars' );
  await checkEdits();
  const latest = preview.mock.calls.map( ( [ args ] ) => args.data ).findLast( data => data.previews.length > 1 );
  expect( latest.overrides[ 'reverse.censor.overrides.face_masc.censor_style' ].type ).toBe( 'bar' );
  expect( latest.overrides[ 'item_overrides.face_masc.censor_style' ] ).toBeUndefined();
} );

test( 'late replies and failed batches never show outdated art as proposed', async () => {
  const { host, preview, toggle } = await openHide( 'nudenet_v3' );
  const pair = host.querySelector( '.hide-customize' )!;
  await click( button( pair, 'Expand and compare' ) );
  await checkEdits();
  const pictures = () => pair.querySelectorAll( '.comparison-pair img' );
  expect( pictures() ).toHaveLength( 2 );
  let finish!: () => void;
  preview.mockImplementationOnce( () => new Promise( resolve => { finish = () => { resolve( { previews: [] } ); }; } ) );
  await click( toggle( 'face_femme' ) );
  expect( pictures() ).toHaveLength( 1 );
  await checkEdits();
  await click( toggle( 'face_femme' ) );
  await checkEdits();
  expect( pictures() ).toHaveLength( 2 );
  await act( async () => { finish(); } );
  expect( pictures() ).toHaveLength( 2 );
  preview.mockImplementationOnce( () => { throw { code: 'config.busy', params: {} }; } );
  await click( toggle( 'face_femme' ) );
  await checkEdits();
  expect( pictures() ).toHaveLength( 1 );
  expect( pair.textContent ).toContain( 'Retry after it finishes' );
  await click( button( pair, 'Retry' ) );
  await checkEdits();
  expect( pictures() ).toHaveLength( 2 );
  preview.mockImplementationOnce( () => ( { previews: [] } ) );
  await click( toggle( 'face_femme' ) );
  await checkEdits();
  expect( pictures() ).toHaveLength( 1 );
  expect( pair.textContent ).toContain( 'could not be drawn' );
} );

test.each( [ 'skip', 'done', 'kept' ] )( 'first run preserves defaults and explicit empty lists on %s', async answer => {
  vi.useFakeTimers();
  const fixture = settingsFixture( { items_to_censor: [] } );
  if ( answer === 'kept' ) { fixture.local.set( 'items_to_censor', [] ); }
  ipc( fixture.handlers );
  const done = vi.fn();
  const { FirstRunHide } = await import( '../../src/hide/WhatToHide' );
  const host = await render( <FirstRunHide onDone={done} /> );
  if ( answer === 'kept' ) {
    expect( done ).toHaveBeenCalledWith( 'kept' );
    expect( fixture.set ).not.toHaveBeenCalled();
    return;
  }
  expect( host.querySelector( '.hide-customize' ) ).toBeNull();
  const enabled = Array.from( host.querySelectorAll<HTMLInputElement>( '.hide-tile input:checked' ) );
  expect( enabled.map( input => input.closest<HTMLElement>( '.hide-tile' )?.dataset[ 'label' ] ).sort() )
    .toEqual( [ 'exposed_breast', 'exposed_vulva' ] );
  for ( const input of enabled ) { await click( input ); }
  await click( button( host, answer === 'skip' ? 'Skip: hide exposed breasts and vulvas' : 'Done' ) );
  expect( done ).toHaveBeenCalledWith( answer === 'skip' ? 'skipped' : 'chosen' );
  expect( fixture.local.get( 'items_to_censor' ) ).toEqual( answer === 'skip' ? schema.first_run_items : [] );
} );
