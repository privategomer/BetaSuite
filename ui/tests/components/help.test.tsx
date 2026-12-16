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

test( 'contextual Help reveals the trigger after both layout changes and restores its focus', async () => {
  const { settingsFixture } = await import( './settings-fixture' );
  const { handlers } = settingsFixture( { encode_crf: 17 } );
  ipc( {
    ...handlers,
    'engine_request/job.list': () => ( { jobs: [] } ),
    'engine_request/config.pending': () => ( { pending: [] } ),
    'engine_request/governor.get': () => ( { active: false, history: [] } ),
    ui_ready: vi.fn(), tray_setup: vi.fn(), set_unsaved: vi.fn(),
  } );
  const appearances: boolean[] = [];
  const scroll = function ( this: HTMLElement ) {
    if ( this.classList.contains( 'link' ) ) {
      appearances.push( document.querySelector( '.help-panel' ) !== null );
    }
  };
  Object.defineProperty( HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: scroll } );
  try {
    const { App } = await import( '../../src/App' );
    const host = await render( <App startup={{
      version: '2.0.0', view: 'all-settings', search: 'encode_crf', locale: null, theme: null,
      help_topic: null, measure_scrub: false, measure_scrub_once: false,
      measure_library_scroll: null, measure_job: null, first_run: false, native_updates: false,
      native_uninstall_choice: false, upgrade_recovery_log: null, regeneration: null,
      shell_crash_folder: null, open: null, open_error: null,
    }} /> );
    const origin = host.querySelector<HTMLButtonElement>( '[data-path="encode_crf"] .link' )!;
    origin.focus();
    await click( origin );
    await vi.waitFor( () => { expect( document.activeElement?.textContent ).toBe( 'Close help' ); } );
    expect( appearances ).toEqual( [ true ] );
    expect( origin.closest( '.setting-row' )?.classList.contains( 'help-origin' ) ).toBe( true );
    await click( button( host, 'Close help' ) );
    expect( document.activeElement ).toBe( origin );
    expect( appearances ).toEqual( [ true, false ] );
    expect( origin.closest( '.setting-row' )?.classList.contains( 'help-origin' ) ).toBe( false );
  } finally {
    Reflect.deleteProperty( HTMLElement.prototype, 'scrollIntoView' );
  }
} );
