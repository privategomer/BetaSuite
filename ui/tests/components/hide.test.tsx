import { act } from 'react';
import { expect, test, vi } from 'vitest';
import angular from '../../../assets/art/angular/style.json';
import cel from '../../../assets/art/cel/style.json';
import flat from '../../../assets/art/flat/style.json';
import ink from '../../../assets/art/ink/style.json';
import type { PreviewRequest } from '../../src/hide/api';
import { button, change, checkEdits, click } from './editing-controls';
import { ipc, render } from './harness';
import { entry, schema, settingsFixture } from './settings-fixture';

const art = { angular, cel, flat, ink };
const labels = schema.labels!.map( label => label.id );
const png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aX1sAAAAASUVORK5CYII=';

async function openHide( backend: 'nudenet_v3' | 'retinanet_v2' ) {
  vi.useFakeTimers();
  const fixture = settingsFixture( { items_to_censor: [], art_style: 'flat' }, labels.map( label => {
    const available = schema.backends![ backend ]!.labels.includes( label );
    return { label, available, rendered: false, window: false, fields: {},
      ...( available ? {} : { unavailable: { code: 'label.not_in_model', params: { backend } } } ) };
  } ) );
  let batch = 0;
  const preview = vi.fn( ( { data } ) => {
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
  ipc( { ...fixture.handlers, 'engine_request/preview.look': preview,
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

test( 'reverse window, frame and person settings stay together across a mode change', async () => {
  const { host, tile, local, set } = await openHide( 'nudenet_v3' );
  const mode = ( name: string ) => host.querySelector<HTMLInputElement>( `.hide-mode input[value="${name}"]` )!;
  const strength = () => host.querySelector<HTMLInputElement>( '.hide-frame input[type="number"]' )!;
  await click( mode( 'reverse' ) );
  await click( tile( 'exposed_breast' ).querySelector( 'button' )! );
  await change( strength(), '42' );
  await click( host.querySelector<HTMLInputElement>( '.hide-reverse input[type="checkbox"]' )! );
  await click( mode( 'normal' ) );
  await click( mode( 'reverse' ) );
  expect( strength().value ).toBe( '42' );
  await checkEdits();
  const values = {
    'reverse.enabled': true,
    'reverse.windows.exposed_breast.censor_style': { type: 'show' },
    'reverse.frame_style': { type: 'blur', method: 'triple_box', strength: 42, dim: 0.4 },
    'reverse.person_windows.enabled': true,
  };
  expect( set ).toHaveBeenCalledExactlyOnceWith( expect.objectContaining( { data: { values, dry_run: true, include_draft: true } } ) );
  expect( local.size ).toBe( 0 );
  await click( button( host.querySelector( '.draft-bar' )!, 'Apply' ) );
  expect( Object.fromEntries( local ) ).toEqual( values );
} );
