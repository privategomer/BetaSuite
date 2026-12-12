import { act } from 'react';
import { expect, vi } from 'vitest';

export function button( host: ParentNode, name: string ) {
  const control = Array.from( host.querySelectorAll( 'button' ) ).find( item => item.textContent === name );
  expect( control, name ).toBeDefined();
  return control!;
}

export async function click( control: HTMLElement ) {
  await act( () => { control.click(); } );
}

export async function change( control: HTMLInputElement | HTMLSelectElement, value: string ) {
  await act( () => {
    const prototype = control instanceof HTMLInputElement ? HTMLInputElement.prototype : HTMLSelectElement.prototype;
    Object.getOwnPropertyDescriptor( prototype, 'value' )!.set!.call( control, value );
    control.dispatchEvent( new Event( control instanceof HTMLInputElement ? 'input' : 'change', { bubbles: true } ) );
  } );
}

export async function checkEdits() {
  await act( () => vi.advanceTimersByTimeAsync( 300 ) );
}
