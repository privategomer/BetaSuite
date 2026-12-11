// Tiny repository and Help bundle fixtures exercise the same rules used in CI.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { checkDocs } from './check-docs.mjs';

const guide = 'docs/guide.md';
const setting = 'docs/settings/choice.md';
const otherSetting = 'docs/settings/other.md';
const svg = 'docs/images/pipeline.svg';
const png = 'docs/images/example.png';
const french = `i18n/fr/help/${guide}`;

function fixture() {
  const english = Object.fromEntries( [ 'README.md', 'SETUP.md', 'CONFIG_REFERENCE.md', 'CHANGELOG.md',
    'THIRD_PARTY_NOTICES.md', 'protocol/README.md', 'ui/README.md' ].map( file => [ file, '# Support\n' ] ) );
  english[guide] = '[Reference link][ref]\n\n[Repeat](#repeat-1)\n\n## Repeat\n\n## Repeat\n\n' +
    '[ref]: ../README.md#support\n\n![Arrows show the order](images/pipeline.svg)\n\n' +
    '![A detailed result](images/example.png)\n\n[Releases](https://example.invalid/releases)\n\n' +
    '```md\n[Fake link](missing.md)\n```\n';
  english[setting] = '# Choice\n\nConfiguration key: `choice`\n';
  english[otherSetting] = '# Other\n\nConfiguration key: `other`\n';
  const translations = { [guide]: '[Choix](settings/choice.md#choice)\n' };
  const vector = '<svg><path d="M0 0L1 1"/></svg>\n';
  const sources = new Map( Object.entries( {
    ...english, [french]: translations[guide], [svg]: vector,
    'docs/images/precedence.svg': vector, 'docs/images/regeneration.svg': vector, [png]: 'png fixture',
  } ) );
  const images = Object.fromEntries( [ svg, 'docs/images/precedence.svg', 'docs/images/regeneration.svg', png ].map( file => {
    const mime = file === png ? 'image/png' : 'image/svg+xml';
    return [ file, { url: `data:${mime};base64,${Buffer.from( sources.get( file ) ).toString( 'base64' )}` } ];
  } ) );
  const bundle = { pages: { 'en-US': english, fr: translations }, images, settings: { choice: setting, other: otherSetting } };
  const registry = [ { path: 'choice' }, { path: 'other' } ];
  const check = () => checkDocs( [ ...sources.keys() ], file => Buffer.from( sources.get( file ) ), bundle, registry );
  const edit = ( page, addition ) => {
    english[page] += `\n${addition}\n`;
    sources.set( page, english[page] );
  };
  return { sources, bundle, edit, check };
}

test( 'tracked pages, reference links, numbered headings, diagrams and page-by-page fallback pass', () => {
  const result = fixture().check();
  assert.deepEqual( result.findings, [] );
  assert.equal( result.externalLinks, 1 );
  assert.equal( result.imageReferences, 2 );
  assert.equal( result.diagrams, 3 );
} );

for ( const [ name, page, addition, finding ] of [
  [ 'unresolved relative file', guide, '[Missing](missing.md)', 'docs.link' ],
  [ 'unresolved cross-page heading in a support page', 'README.md', '[Missing](docs/guide.md#repeat-2)', 'docs.heading' ],
  [ 'unresolved same-page heading', guide, '[Missing](#missing)', 'docs.heading' ],
  [ 'blank alt text', guide, '![](images/example.png)', 'docs.alt' ],
  [ 'placeholder alt text', guide, '![Screenshot](images/example.png)', 'docs.alt' ],
  [ 'raw HTML image', guide, '<img src="images/example.png">', 'docs.html' ],
] ) {
  test( `rejects ${name}`, () => {
    const { edit, check } = fixture();
    edit( page, addition );
    assert.match( check().findings.join( '\n' ), new RegExp( `: ${finding}:` ) );
  } );
}

for ( const [ name, before, after, hasRawHtml ] of [
  [ 'ignores commented links and images in an HTML block', '', '', false ],
  [ 'rejects a raw link before a comment', '<a href="../README.md">Read more</a>\n', '', true ],
  [ 'rejects a raw image after a comment', '', '<img src="images/example.png" alt="A detailed result">\n', true ],
] ) {
  test( name, () => {
    const { edit, check } = fixture();
    edit( guide, `<div>\n${before}<!--\n<a href="../README.md">Draft link</a>\n<img src="images/example.png">\n-->\n${after}</div>` );
    assert.deepEqual( check().findings, hasRawHtml ? [ `${guide}: docs.html: use Markdown syntax for links and images` ] : [] );
  } );
}

test( 'does not assemble tag text across a comment in an HTML block', () => {
  const { edit, check } = fixture();
  // End the block with plain text so the example has no complete image tag.
  edit( guide, '<div>\nSketch label: <<!-- Draft note -->img' );
  assert.deepEqual( check().findings, [] );
} );

test( 'rejects an absent self-sourced SVG diagram', () => {
  const { sources, check } = fixture();
  sources.delete( svg );
  assert.match( check().findings.join( '\n' ), /pipeline\.svg: docs\.diagram:/u );
} );

test( 'rejects an SVG group containing only an embedded raster', () => {
  const { sources, bundle, check } = fixture();
  const vector = '<svg><g><image href="data:image/png;base64,AA=="/></g></svg>\n';
  sources.set( svg, vector );
  bundle.images[svg].url = `data:image/svg+xml;base64,${Buffer.from( vector ).toString( 'base64' )}`;
  assert.match( check().findings.join( '\n' ), /pipeline\.svg: docs\.diagram:/u );
} );

for ( const [ name, vector, editable ] of [
  [ 'rejects a diagram with an editable element only in a comment',
    '<svg><!-- <path d="M0 0L1 1"/> --><image href="data:image/png;base64,AA=="/></svg>\n', false ],
  [ 'rejects a diagram with an SVG tag only in a comment',
    '<!-- <svg></svg> --><g><path d="M0 0L1 1"/></g>\n', false ],
  [ 'accepts an SVG with a real editable element after a comment',
    '<svg><!-- Diagram outline --><path d="M0 0L1 1"/></svg>\n', true ],
] ) {
  test( name, () => {
    const { sources, bundle, check } = fixture();
    sources.set( svg, vector );
    bundle.images[svg].url = `data:image/svg+xml;base64,${Buffer.from( vector ).toString( 'base64' )}`;
    assert.deepEqual( check().findings, editable ? [] : [ `${svg}: docs.diagram: missing editable SVG or Mermaid source` ] );
  } );
}

test( 'a raster diagram needs a tracked editable sibling', () => {
  const { sources, bundle, edit, check } = fixture();
  const raster = 'docs/images/diagrams/flow.png';
  sources.set( raster, sources.get( png ) );
  bundle.images[raster] = bundle.images[png];
  edit( guide, '![Arrows show the flow](images/diagrams/flow.png)' );
  assert.match( check().findings.join( '\n' ), /flow\.png: docs\.diagram:/u );
  sources.set( 'docs/images/diagrams/flow.mmd', 'flowchart LR\n  Start --> Finish\n' );
  assert.deepEqual( check().findings, [] );
} );

test( 'rejects a local illustration that Help cannot bundle', () => {
  const { sources, edit, check } = fixture();
  sources.set( 'docs/images/example.jpg', 'illustration fixture' );
  edit( guide, '![A detailed result](images/example.jpg)' );
  assert.match( check().findings.join( '\n' ), /guide\.md: help\.image:/u );
} );

test( 'rejects a translation without an English destination', () => {
  const { sources, check } = fixture();
  sources.set( 'i18n/fr/help/docs/absent.md', '# Aide\n' );
  assert.match( check().findings.join( '\n' ), /absent\.md: docs\.translation:/u );
} );

for ( const [ name, change, finding ] of [
  [ 'page content drift', bundle => { bundle.pages['en-US'][guide] += 'Drift\n'; }, /guide\.md: help\.page:/u ],
  [ 'missing page', bundle => { delete bundle.pages['en-US'][setting]; }, /choice\.md: help\.page:/u ],
  [ 'missing translation', bundle => { delete bundle.pages.fr[guide]; }, /i18n\/fr\/help\/docs\/guide\.md: help\.page:/u ],
  [ 'image content drift', bundle => { bundle.images[png].url += 'extra'; }, /example\.png: help\.image:/u ],
  [ 'missing image', bundle => { delete bundle.images[png]; }, /example\.png: help\.image:/u ],
  [ 'missing setting destination', bundle => { delete bundle.settings.choice; }, /choice: help\.setting:/u ],
  [ 'wrong setting destination', bundle => { bundle.settings.choice = otherSetting; }, /choice: help\.setting:/u ],
] ) {
  test( `rejects ${name} in the Help bundle`, () => {
    const { bundle, check } = fixture();
    change( bundle );
    assert.match( check().findings.join( '\n' ), finding );
  } );
}
