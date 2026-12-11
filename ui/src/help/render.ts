import markdownIt, { type MarkdownIt } from 'markdown-it';
import { anchorHeadings } from './anchors.js';
import { HELP_HOME, type HelpLocation, type HelpRequest } from './location.js';

export interface HelpBundle {
  readonly pages: Readonly<Record<string, Readonly<Record<string, string>>>>;
  readonly images: Readonly<Record<string, { readonly url: string; readonly width?: string; readonly height?: string }>>;
  readonly settings: Readonly<Record<string, string>>;
}

const LEGACY_PAGE = 'CONFIG_REFERENCE.md';
const BASE_LOCALE = 'en-US';
const PIXELATION_FALLBACK = 'docs/images/pixelation/flat.png';
const ORIGIN = 'https://help.invalid';

export function helpSource( bundle: HelpBundle, locale: string, page: string ): { source: string; language: string } {
  const translated = bundle.pages[ locale ]?.[ page ];
  return translated === undefined
    ? { source: bundle.pages[ BASE_LOCALE ]?.[ page ] ?? '', language: BASE_LOCALE }
    : { source: translated, language: locale };
}

function relativeLocation( page: string, href: string ): HelpLocation | null {
  if ( href === '' || /^(?:[a-z][a-z\d+.-]*:|[/\\])/iu.test( href ) ) {
    return null;
  }
  try {
    const url = new URL( href, `${ORIGIN}/${page}` );
    if ( url.origin !== ORIGIN || url.search !== '' ) {
      return null;
    }
    const path = decodeURIComponent( url.pathname.slice( 1 ) );
    return url.hash === '' ? { page: path } : { page: path, anchor: decodeURIComponent( url.hash.slice( 1 ) ) };
  } catch {
    return null;
  }
}

export function helpLink( bundle: HelpBundle, page: string, href: string ): HelpLocation | null {
  const location = relativeLocation( page, href );
  return location !== null && Object.hasOwn( bundle.pages[ BASE_LOCALE ] ?? {}, location.page ) ? location : null;
}

export function helpStart( bundle: HelpBundle, { topic, legacyAnchor }: HelpRequest ): HelpLocation {
  if ( Object.hasOwn( bundle.settings, topic ) ) {
    return { page: bundle.settings[ topic ] ?? HELP_HOME };
  }
  return legacyAnchor === undefined
    ? helpLink( bundle, LEGACY_PAGE, topic ) ?? { page: LEGACY_PAGE, anchor: topic }
    : { page: LEGACY_PAGE, anchor: legacyAnchor };
}

export function helpArt( bundle: HelpBundle, style: unknown ): string {
  const image = typeof style === 'string' ? bundle.images[ `docs/images/pixelation/${style}.png` ] : undefined;
  return image?.url ?? bundle.images[ PIXELATION_FALLBACK ]?.url ?? '';
}

export function helpParser(): MarkdownIt {
  const parser = markdownIt( { html: false, linkify: false, typographer: false } );
  parser.core.ruler.push( 'heading_anchors', ( state ) => { anchorHeadings( state.tokens ); } );
  return parser;
}

export function helpHtml( bundle: HelpBundle, page: string, source: string ): string {
  const parser = helpParser();
  parser.renderer.rules[ 'link_open' ] = ( tokens, index, options, _env, renderer ) => {
    const token = tokens[ index ];
    if ( token !== undefined ) {
      const href = String( token.attrGet( 'href' ) ?? '' );
      const location = helpLink( bundle, page, href );
      // Keep even the browser's default link actions inside this document.
      token.attrs = ( token.attrs ?? [] ).filter( ( [ name ] ) => name !== 'href' );
      if ( location !== null ) {
        token.attrSet( 'data-help-link', href );
        token.attrSet( 'href', `#${encodeURIComponent( location.anchor ?? location.page )}` );
      }
    }
    return renderer.renderToken( tokens, index, options );
  };

  const renderImage = parser.renderer.rules[ 'image' ];
  parser.renderer.rules[ 'image' ] = ( tokens, index, options, env, renderer ) => {
    const token = tokens[ index ];
    const location = relativeLocation( page, String( token?.attrGet( 'src' ) ?? '' ) );
    const image = location === null ? undefined : bundle.images[ location.page ];
    if ( token === undefined || image === undefined ) {
      return parser.utils.escapeHtml( renderer.renderInlineAsText( token?.children ?? [], options, env ) );
    }
    token.attrSet( 'src', image.url );
    if ( image.width !== undefined && image.height !== undefined ) {
      token.attrSet( 'width', image.width );
      token.attrSet( 'height', image.height );
    }
    if ( location?.page === PIXELATION_FALLBACK ) {
      token.attrSet( 'data-help-art', '' );
    }
    return renderImage?.( tokens, index, options, env, renderer ) ?? '';
  };
  return parser.render( source );
}
