import type { FocusEvent } from 'react';

export function revealSettingsFocus( { target }: FocusEvent<HTMLElement> ): void {
  if ( !target.matches( ':focus-visible' ) ) {
    return;
  }
  // Native focus scrolling can stop at the control's border. Apply the
  // scrollport's outline clearance after the browser places focus.
  requestAnimationFrame( () => {
    if ( document.activeElement === target ) {
      target.scrollIntoView( { block: 'nearest', inline: 'nearest' } );
    }
  } );
}
