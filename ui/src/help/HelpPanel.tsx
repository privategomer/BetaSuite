// Offline Help beside the current app view. Learn more opens the matching
// settings page. Relative links and heading jumps stay in the panel, and
// Back restores the previous scroll position and link focus.
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type MouseEvent } from 'react';
import prepared from '../../build/help-bundle.json?raw';
import { activeLocale, t } from '../i18n/format';
import { log } from '../log';
import { revealHelpOrigin } from './focus';
import { HELP_HOME, type HelpLocation, type HelpRequest } from './location';
import { helpArt, helpHtml, helpLink, helpSource, helpStart, type HelpBundle } from './render';
import { useHelpArtStyle } from './useHelpArtStyle';

const bundle = JSON.parse( prepared ) as HelpBundle;

interface HelpPanelProps {
  readonly request: HelpRequest;
  readonly onClose: () => void;
}

interface Place {
  readonly location: HelpLocation;
  readonly scrollTop: number;
  readonly linkIndex: number;
}

interface Navigation {
  readonly request: HelpRequest;
  readonly location: HelpLocation;
  readonly history: readonly Place[];
  readonly restore?: Place;
}

const LINKS = 'a[data-help-link]';

export function HelpPanel( { request, onClose }: HelpPanelProps ) {
  const body = useRef<HTMLDivElement>( null );
  const close = useRef<HTMLButtonElement>( null );
  const [ moved, setMoved ] = useState<Navigation | null>( null );
  const start = useMemo( () => helpStart( bundle, request ), [ request ] );
  const current = moved?.request === request ? moved : null;
  const location = current?.location ?? start;
  const { page, anchor } = location;
  const { language, source } = helpSource( bundle, activeLocale(), page );
  const markup = useMemo( () => ( { __html: helpHtml( bundle, page, source ) } ), [ page, source ] );
  const art = helpArt( bundle, useHelpArtStyle() );

  useLayoutEffect( () => {
    const origin = request.origin;
    const row = origin?.closest( '.setting-row' );
    if ( origin?.isConnected === true ) {
      row?.classList.add( 'help-origin' );
      revealHelpOrigin( origin );
    }
    close.current?.focus( { preventScroll: true } );
    return () => { row?.classList.remove( 'help-origin' ); };
  }, [ request ] );

  // Swap only the image so a style change leaves the reader's place and focus intact.
  useLayoutEffect( () => {
    body.current?.querySelectorAll<HTMLImageElement>( 'img[data-help-art]' ).forEach( ( image ) => {
      if ( image.src !== art ) {
        image.src = art;
      }
    } );
  }, [ art, markup ] );

  useLayoutEffect( () => {
    const content = body.current;
    if ( content === null ) {
      return;
    }
    if ( current?.restore !== undefined ) {
      const { linkIndex, scrollTop } = current.restore;
      const link = content.querySelectorAll<HTMLAnchorElement>( LINKS )[ linkIndex ];
      ( link ?? content ).focus( { preventScroll: true } );
      content.scrollTop = scrollTop;
      return;
    }
    const target = anchor === undefined ? null : content.querySelector<HTMLElement>( `#${CSS.escape( anchor )}` );
    if ( current !== null ) {
      const heading = target ?? content.querySelector<HTMLElement>( 'h1' ) ?? content;
      heading.setAttribute( 'tabindex', '-1' );
      heading.focus( { preventScroll: true } );
    }
    if ( target !== null ) {
      // Scrolling the heading into view can also scroll the app body and hide Back.
      const margin = Number.parseFloat( getComputedStyle( target ).scrollMarginBlockStart ) || 0;
      content.scrollTop += target.getBoundingClientRect().top - content.getBoundingClientRect().top - content.clientTop - margin;
    } else {
      content.scrollTop = 0;
      if ( anchor !== undefined ) {
        log.warn( `help has no section ${page}#${anchor}` );
      }
    }
  }, [ anchor, current, page, request ] );

  useEffect( () => {
    const onKey = ( event: KeyboardEvent ) => {
      if ( event.key === 'Escape' ) {
        onClose();
      }
    };
    window.addEventListener( 'keydown', onKey );
    return () => { window.removeEventListener( 'keydown', onKey ); };
  }, [ onClose ] );

  const visit = ( next: HelpLocation, linkIndex = -1 ) => {
    const place = { location, scrollTop: body.current?.scrollTop ?? 0, linkIndex };
    setMoved( { request, location: next, history: [ ...( current?.history ?? [] ), place ] } );
  };

  const back = () => {
    const restore = current?.history.at( -1 );
    if ( current !== null && restore !== undefined ) {
      setMoved( { request, location: restore.location, history: current.history.slice( 0, -1 ), restore } );
    }
  };

  const onClick = ( event: MouseEvent ) => {
    const link = event.target instanceof Element ? event.target.closest( LINKS ) : null;
    if ( link !== null ) {
      event.preventDefault();
      const next = helpLink( bundle, page, link.getAttribute( 'data-help-link' ) ?? '' );
      if ( next !== null ) {
        const links = body.current?.querySelectorAll( LINKS ) ?? [];
        visit( next, Array.from( links ).indexOf( link ) );
      }
    }
  };

  return (
    <aside id="desktop-help" className="help-panel" aria-labelledby="help-title">
      <div className="help-head">
        <h2 id="help-title">{t( 'help.title' )}</h2>
        <div className="help-actions">
          <button type="button" disabled={!current?.history.length} onClick={back}>{t( 'help.back' )}</button>
          <button type="button" disabled={page === HELP_HOME && anchor === undefined} onClick={() => { visit( { page: HELP_HOME } ); }}>{t( 'help.contents' )}</button>
          <button ref={close} type="button" onClick={onClose}>{t( 'help.close' )}</button>
        </div>
      </div>
      {/* helpHtml is the only markup source here. Its parser disables raw HTML in the Markdown. */}
      {/* eslint-disable-next-line jsx-a11y-x/no-static-element-interactions, jsx-a11y-x/click-events-have-key-events -- links handle the keyboard, and Back can return focus to the document */}
      <div ref={body} className="help-body" lang={language} tabIndex={-1} onClick={onClick} dangerouslySetInnerHTML={markup} />
    </aside>
  );
}
