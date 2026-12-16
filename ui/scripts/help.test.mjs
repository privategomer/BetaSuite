import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { HELP_HOME } from '../build/help-test/location.js';
import { helpArt, helpHtml, helpLink, helpSource, helpStart } from '../build/help-test/render.js';

const bundle = JSON.parse( readFileSync( new URL( '../build/help-bundle.json', import.meta.url ), 'utf8' ) );
const looks = 'docs/guides/looks.md';
const lookKey = 'item_overrides.<label>.censor_style';
const lookPage = 'docs/settings/item_overrides.by-label.censor_style.md';
const legacy = 'CONFIG_REFERENCE.md';
const index = 'docs/settings/README.md';

function render( page ) {
  return helpHtml( bundle, page, helpSource( bundle, 'en-US', page ).source );
}

function follow( page, href ) {
  assert.ok( render( page ).includes( `data-help-link="${href}"` ), `${page} links to ${href}` );
  const location = helpLink( bundle, page, href );
  assert.ok( location, `${href} is bundled` );
  if ( location.anchor ) {
    assert.ok( render( location.page ).includes( `id="${location.anchor}"` ), `${href} has a heading` );
  }
  return location;
}

test( 'the built tutorial links into the look example, setting and regeneration explanation', () => {
  const quick = follow( HELP_HOME, 'quick-start.md' );
  const example = follow( quick.page, 'guides/looks.md#compare-pixelation-strength' );
  assert.deepEqual( example, { page: looks, anchor: 'compare-pixelation-strength' } );
  const setting = follow( example.page, '../settings/item_overrides.by-label.censor_style.md' );
  assert.equal( setting.page, lookPage );
  const explanation = follow( setting.page, '../explanations/regeneration.md#when-betasuite-redraws-or-re-encodes' );
  assert.equal( explanation.page, 'docs/explanations/regeneration.md' );
  assert.deepEqual( follow( looks, '#change-models' ), { page: looks, anchor: 'change-models' } );
} );

test( 'desktop categories and settings breadcrumbs resolve in the rendered bundle', () => {
  for ( const [ anchor, href, back ] of [
    [ 'tutorial', 'quick-start.md', 'README.md' ],
    [ 'how-to-guides', 'guides/looks.md', '../README.md' ],
    [ 'explanations', 'explanations/precedence.md', '../README.md' ],
    [ 'reference', 'settings/README.md', '../README.md' ],
  ] ) {
    const category = follow( HELP_HOME, `#${anchor}` );
    const page = follow( category.page, href );
    assert.deepEqual( follow( page.page, `${back}#${anchor}` ), category );
  }
  const group = follow( index, '#what-to-hide' );
  const setting = follow( group.page, 'item_overrides.by-label.censor_style.md' );
  assert.deepEqual( setting, { page: lookPage } );
  assert.deepEqual( follow( setting.page, 'README.md#what-to-hide' ), group );
  assert.deepEqual( follow( setting.page, 'README.md' ), { page: index } );
  assert.deepEqual( follow( setting.page, '../README.md' ), { page: HELP_HOME } );
} );

test( 'registry keys select distinct pages and the legacy deep links still resolve', () => {
  assert.deepEqual( helpStart( bundle, { topic: lookKey, legacyAnchor: 'censor-styles' } ), { page: lookPage } );
  assert.deepEqual( helpStart( bundle, { topic: 'default_censor_style', legacyAnchor: 'censor-styles' } ), {
    page: 'docs/settings/default_censor_style.md',
  } );
  assert.deepEqual( helpStart( bundle, { topic: 'censor-styles' } ), { page: legacy, anchor: 'censor-styles' } );
  assert.deepEqual( helpStart( bundle, { topic: 'CONFIG_REFERENCE.md#censor-styles' } ), {
    page: legacy, anchor: 'censor-styles',
  } );
  assert.deepEqual( helpStart( bundle, { topic: 'unknown_setting', legacyAnchor: 'censor-styles' } ), {
    page: legacy, anchor: 'censor-styles',
  } );
  assert.deepEqual( follow( lookPage, '../../CONFIG_REFERENCE.md#censor-styles' ), { page: legacy, anchor: 'censor-styles' } );
} );

test( 'offline Help connects the whole-picture effect and suppression editor to their configuration guidance', () => {
  const frame = helpStart( bundle, { topic: 'reverse.frame_style' } );
  assert.deepEqual( follow( looks, '../settings/reverse.frame_style.md' ), frame );
  assert.match( render( frame.page ), /<h1[^>]*>Whole-picture effect<\/h1>/u );
  const suppression = helpStart( bundle, { topic: 'detector_backend.<backend>.class_suppression' } );
  assert.deepEqual( follow( suppression.page, '../../CONFIG_REFERENCE.md#class-suppression' ), {
    page: legacy, anchor: 'class-suppression',
  } );
  assert.deepEqual( follow( suppression.page, '../explanations/precedence.md#detector-cutoffs-and-suppression' ), {
    page: 'docs/explanations/precedence.md', anchor: 'detector-cutoffs-and-suppression',
  } );
} );

test( 'the video guides and their registry examples link both ways in offline Help', () => {
  const part = 'detector_backend.<backend>.item_overrides.<label>.';
  for ( const [ name, key, heading ] of [
    [ 'video-preview', 'preview_start_seconds', 'preview-a-specific-moment' ],
    [ 'short-gaps', `${part}interpolation_enabled`, 'what-counts-as-a-gap' ],
    [ 'matching-pairs', `${part}paired_style`, 'when-tracks-share-a-look' ],
    [ 'smoothing', 'default_position_smoothing', undefined ],
    [ 'mask-coverage', 'item_overrides.<label>.censor_shape', 'change-the-outline-or-add-room-at-the-edges' ],
    [ 'video-types', 'force_structure_profile', 'how-auto-chooses' ],
  ] ) {
    const guide = follow( HELP_HOME, `guides/${name}.md` );
    const setting = helpStart( bundle, { topic: key } );
    assert.ok( setting.page.startsWith( 'docs/settings/' ), key );
    assert.deepEqual( follow( guide.page, `../settings/${setting.page.split( '/' ).pop()}` ), setting );
    const target = heading === undefined ? '' : `#${heading}`;
    assert.deepEqual( follow( setting.page, `../guides/${name}.md${target}` ),
      heading === undefined ? guide : { ...guide, anchor: heading } );
    assert.deepEqual( follow( guide.page, '../README.md#how-to-guides' ),
      { page: HELP_HOME, anchor: 'how-to-guides' } );
  }
} );

test( 'offline Help reaches both tuning workflows from the existing entry points', () => {
  const desktop = follow( HELP_HOME, 'guides/measure-tune-verify.md' );
  const reference = follow( HELP_HOME, 'command-line.md' );
  const cli = follow( reference.page, 'guides/measure-tune-verify-cli.md' );
  assert.deepEqual( follow( desktop.page, '../README.md#how-to-guides' ),
    { page: HELP_HOME, anchor: 'how-to-guides' } );
  assert.deepEqual( follow( cli.page, '../command-line.md#measure-tune-and-verify' ),
    { page: reference.page, anchor: 'measure-tune-and-verify' } );
  assert.deepEqual( follow( reference.page, 'guides/measure-tune-verify.md' ), desktop );

  const troubleshooting = follow( HELP_HOME, 'troubleshooting.md' );
  assert.match( render( troubleshooting.page ), /id="runs-are-slower-than-expected"/u );
  assert.deepEqual( follow( troubleshooting.page, 'guides/measure-tune-verify.md' ), desktop );
  assert.deepEqual( follow( troubleshooting.page, 'guides/measure-tune-verify-cli.md' ), cli );
  assert.deepEqual( follow( 'README.md', 'docs/guides/measure-tune-verify.md' ), desktop );
  assert.deepEqual( follow( 'README.md', 'docs/guides/measure-tune-verify-cli.md' ), cli );
} );

test( 'a missing translation falls back page by page', () => {
  const fr = { ...bundle, pages: { ...bundle.pages, fr: { [ HELP_HOME ]: '# Aide' } } };
  assert.deepEqual( helpSource( fr, 'fr', HELP_HOME ), { language: 'fr', source: '# Aide' } );
  assert.deepEqual( helpSource( fr, 'fr', looks ), { language: 'en-US', source: bundle.pages['en-US'][looks] } );
} );

test( 'only the pixelation comparison has local art variants', () => {
  assert.match( render( looks ), /<img .*alt="The same clothed figure.*data-help-art=""/u );
  const choices = [ 'flat', 'ink', 'cel', 'angular' ];
  const images = choices.map( ( style ) => helpArt( bundle, style ) );
  assert.equal( new Set( images ).size, choices.length );
  for ( const image of images ) {
    assert.match( image, /^data:image\/png;base64,/u );
  }
  assert.equal( helpArt( bundle, 'unknown' ), images[0] );
  assert.equal( helpArt( bundle, null ), images[0] );
  for ( const page of [ 'docs/settings/art_style.md', 'docs/explanations/regeneration.md' ] ) {
    const html = render( page );
    assert.match( html, /<img src="data:image\//u );
    assert.doesNotMatch( html, /data-help-art/u );
  }
} );

test( 'Markdown cannot send the webview to a remote URL or load a remote image', () => {
  const source = '[offsite](https://example.invalid/) [outside](../../absent.md)\n\n' +
    '![&lt;img src=x&gt;](https://example.invalid/photo.png)\n\n<img src="https://example.invalid/raw.png">';
  const html = helpHtml( bundle, looks, source );
  assert.doesNotMatch( html, /(?:href=|<img)/u );
  assert.match( html, /&lt;img src=x&gt;/u );
  assert.equal( helpLink( bundle, looks, '#bad%zz' ), null );
  assert.equal( helpLink( bundle, looks, '//example.invalid/page.md' ), null );
} );

test( 'offline quick start keeps both instruction lists numbered through the illustrations', () => {
  const { page } = follow( HELP_HOME, 'quick-start.md' );
  const html = render( page );
  for ( const [ anchor, count, images ] of [ [ 'install-and-set-up', 6, 1 ], [ 'censor-and-play-the-video', 5, 4 ] ] ) {
    const section = html.split( `id="${anchor}"` )[1].split( '<h2' )[0];
    const lists = section.match( /<ol(?:\s[^>]*)?>[\s\S]*?<\/ol>/gu ) ?? [];
    assert.equal( lists.length, 1, anchor );
    assert.equal( lists[0].match( /<li>/gu )?.length, count, anchor );
    assert.equal( lists[0].match( /<img /gu )?.length, images, anchor );
  }
} );

test( 'the walkthrough and advanced comparisons load their images from the offline bundle', () => {
  for ( const [ href, folder, names ] of [
    [ 'quick-start.md', 'quick-start', [
      '01-setup', '02-what-to-hide', '03-add-files', '04-select-file', '05-preview-or-censor', '06-play-result',
    ] ],
    [ 'guides/mask-coverage.md', 'advanced', [ 'shape', 'padding' ] ],
    [ 'guides/scaling-overlap.md', 'advanced', [ 'scaling', 'overlap' ] ],
    [ 'guides/smoothing.md', 'advanced', [ 'jitter', 'pulsing', 'smoothing' ] ],
  ] ) {
    const html = render( follow( HELP_HOME, href ).page );
    for ( const name of names ) {
      const path = `docs/images/${folder}/${name}.png`;
      const url = bundle.images[path]?.url;
      assert.match( url ?? '', /^data:image\/png;base64,/u, path );
      const image = html.match( /<img [^>]+>/gu )?.find( ( tag ) => tag.includes( `src="${url}"` ) );
      assert.match( image ?? '', /alt="[^"]{20,}"/u, path );
    }
  }
  const scaling = helpStart( bundle, { topic: 'censor_scale_strategy' } );
  assert.deepEqual( follow( scaling.page, '../guides/scaling-overlap.md#compare-style-scaling' ),
    { page: 'docs/guides/scaling-overlap.md', anchor: 'compare-style-scaling' } );
  const overlap = helpStart( bundle, { topic: 'censor_overlap_strategy.<style_type>' } );
  assert.deepEqual( follow( overlap.page, '../guides/scaling-overlap.md#compare-overlap-strategies' ),
    { page: 'docs/guides/scaling-overlap.md', anchor: 'compare-overlap-strategies' } );
} );
