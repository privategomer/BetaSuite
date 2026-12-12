import { expect, test, vi } from 'vitest';
import { HELP_HOME } from '../../src/help/location';
import { button, click } from './editing-controls';
import { ipc, render } from './harness';

test( 'bundled Help navigates through a settings group and restores its place with Back', async () => {
  ipc( { engine_status: () => ( { state: 'idle' } ) } );
  // jsdom omits CSS.escape. The heading IDs exercised here are already safe selectors.
  vi.stubGlobal( 'CSS', { escape: ( id: string ) => {
    expect( id ).toMatch( /^[a-z][a-z-]*$/u );
    return id;
  } } );
  const { HelpPanel } = await import( '../../src/help/HelpPanel' );
  const host = await render( <HelpPanel request={{ topic: HELP_HOME }} onClose={vi.fn()} /> );
  const body = host.querySelector<HTMLElement>( '.help-body' )!;
  const link = ( href: string ) => {
    const found = body.querySelector<HTMLAnchorElement>( `a[data-help-link="${href}"]` );
    expect( found, href ).not.toBeNull();
    return found!;
  };
  const setting = 'item_overrides.by-label.censor_style.md';
  const back = button( host, 'Back' );

  expect( back.disabled ).toBe( true );
  await click( link( 'settings/README.md' ) );
  await click( link( '#what-to-hide' ) );
  expect( document.activeElement?.id ).toBe( 'what-to-hide' );
  body.scrollTop = 120;
  await click( link( setting ) );
  expect( body.textContent ).toContain( 'Configuration key: item_overrides.<label>.censor_style' );
  await click( back );
  expect( document.activeElement ).toBe( link( setting ) );
  expect( body.scrollTop ).toBe( 120 );

  await click( link( setting ) );
  await click( link( 'README.md#what-to-hide' ) );
  expect( document.activeElement?.id ).toBe( 'what-to-hide' );
  await click( link( '../README.md' ) );
  expect( body.querySelector( 'h1' )?.textContent ).toBe( 'BetaSuite desktop docs' );
} );
