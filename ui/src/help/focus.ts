// A split view can reflow an entire list. Keep the trigger visible after
// either resize, including when the sticky search filters cover its edge.
export function revealHelpOrigin( origin: HTMLElement ): void {
  origin.closest( '.setting-row' )?.scrollIntoView( { block: 'nearest', inline: 'nearest' } );
  origin.scrollIntoView( { block: 'nearest', inline: 'nearest' } );
  const list = origin.closest<HTMLElement>( '.all-settings' );
  const filters = list?.querySelector( '.settings-filters' );
  if ( list !== null && filters != null && getComputedStyle( filters ).position === 'sticky' ) {
    const overlap = filters.getBoundingClientRect().bottom - origin.getBoundingClientRect().top;
    if ( overlap > 0 ) {
      list.scrollTop -= overlap;
    }
  }
}
