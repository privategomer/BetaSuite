import { act, useState } from 'react';
import { expect, test, vi } from 'vitest';
import type { EditorProps } from '../../src/settings/editors';
import { button, change, click } from './editing-controls';
import { ipc, render } from './harness';
import { entry, schema } from './settings-fixture';

const first = '../resources/stickers/pack one/first.png';
const folder = '../resources/stickers/pack one/';
const second = 'C:\\Sticker pack\\two, blue.png';
const third = 'C:\\Sticker pack\\three.webp';
const saved = { type: 'sticker', dir: folder, images: [ first ], feather: 0.2 };
const part = 'item_overrides.exposed_breast.censor_style';
const reverse = 'reverse.censor.overrides.exposed_breast.censor_style';
const context: EditorProps[ 'context' ] = { paths: [], valueOf: () => undefined };

function deferred<Value>() {
  let resolve: ( value: Value ) => void = () => { throw new Error( 'Promise has no resolver' ); };
  let reject: ( error: Error ) => void = () => { throw new Error( 'Promise has no rejecter' ); };
  const promise = new Promise<Value>( ( ready, fail ) => { resolve = ready; reject = fail; } );
  return { promise, resolve, reject };
}

async function openEditor( handlers: Parameters<typeof ipc>[0], initial: Partial<EditorProps> = {} ) {
  vi.useFakeTimers();
  ipc( { ui_log: vi.fn(), ...handlers } );
  const { StyleEditor } = await import( '../../src/hide/StyleEditor' );
  const { StyleSlot, registerStyleEditor } = await import( '../../src/settings/structured' );
  registerStyleEditor( 'censor_style', StyleEditor );
  const onChange = vi.fn();
  let update: ( props: Partial<EditorProps> ) => void = () => { throw new Error( 'Editor did not mount' ); };

  function Harness() {
    const [ props, setProps ] = useState( initial );
    update = patch => { setProps( current => ( { ...current, ...patch } ) ); };
    const Editor = props.path === part ? StyleEditor : StyleSlot;
    return <Editor entry={entry( 'default_censor_style' )} schema={schema} context={context} value={saved} inputId="style"
      disabled={false} {...props} onChange={value => { onChange( value ); update( { value } ); }} />;
  }

  const host = await render( <Harness /> );
  return {
    host, onChange,
    update: async ( patch: Partial<EditorProps> ) => { await act( () => { update( patch ); } ); },
    pickFolder: () => button( host, 'Choose sticker folder' ),
    pickImages: () => button( host, 'Choose sticker images' ),
    folderValue: () => Array.from( host.querySelectorAll( 'label' ) ).find( el => el.textContent === 'Sticker folder' )?.control as HTMLInputElement,
    imagePaths: () => Array.from( host.querySelectorAll( 'ol li bdi' ), el => el.textContent ),
  };
}

test( 'adding multiple native images preserves paths, order, and the rest of the draft', async () => {
  const pick = vi.fn().mockResolvedValue( [ second, first, second, third ] );
  const { host, onChange, pickImages, folderValue, imagePaths } = await openEditor(
    { pick_files: pick }, { path: part, entry: entry( 'item_overrides.<label>.censor_style' ) } );
  expect( folderValue().value ).toBe( folder );
  expect( imagePaths() ).toEqual( [ first ] );
  const guidance = host.querySelector( `[id="${pickImages().getAttribute( 'aria-describedby' )}"]` )?.textContent;
  expect( guidance ).toContain( 'Choose multiple images or enter one path at a time.' );
  expect( guidance ).toContain( 'Copy to library' );
  await click( pickImages() );
  expect( pick ).toHaveBeenCalledWith( { title: 'Choose sticker images', filterName: 'Sticker images (PNG, WebP)', extensions: [ 'png', 'webp' ] } );
  expect( onChange ).toHaveBeenCalledExactlyOnceWith( { ...saved, images: [ first, second, third ] } );
  expect( imagePaths() ).toEqual( [ first, second, third ] );
  await click( pickImages() );
  expect( onChange ).toHaveBeenCalledTimes( 1 );
  expect( imagePaths() ).toEqual( [ first, second, third ] );
} );

test( 'folder selection replaces only the folder and clearing it keeps the explicit images', async () => {
  const picked = 'C:\\New sticker pack';
  const pick = vi.fn().mockResolvedValue( picked );
  const { onChange, pickFolder, folderValue, imagePaths } = await openEditor( { pick_folder: pick },
    { path: 'default_censor_style' } );
  await click( pickFolder() );
  expect( pick ).toHaveBeenCalledWith( { title: 'Choose sticker folder' } );
  expect( onChange ).toHaveBeenCalledExactlyOnceWith( { ...saved, dir: picked } );
  await click( pickFolder() );
  expect( onChange ).toHaveBeenCalledTimes( 1 );
  expect( folderValue().value ).toBe( picked );
  await change( folderValue(), '' );
  expect( onChange ).toHaveBeenLastCalledWith( { type: 'sticker', images: [ first ], feather: 0.2 } );
  expect( imagePaths() ).toEqual( [ first ] );
} );

test( 'both cancel shapes leave an empty style untouched and a failure can be retried', async () => {
  const pickFolder = vi.fn().mockResolvedValue( null );
  const pickFiles = vi.fn().mockResolvedValueOnce( [] ).mockRejectedValueOnce( new Error( 'picker failed' ) ).mockResolvedValue( [ third ] );
  const editor = await openEditor( { pick_folder: pickFolder, pick_files: pickFiles }, { value: { type: 'sticker' } } );
  await click( editor.pickFolder() );
  expect( editor.onChange ).not.toHaveBeenCalled();
  expect( editor.host.querySelector( '[role="alert"]' ) ).toBeNull();
  await click( editor.pickImages() );
  expect( editor.onChange ).not.toHaveBeenCalled();
  expect( editor.host.querySelector( '[role="alert"]' ) ).toBeNull();
  await click( editor.pickImages() );
  expect( editor.onChange ).not.toHaveBeenCalled();
  expect( editor.host.querySelector( '[role="alert"]' )?.textContent ).toContain( 'Try again' );
  await click( editor.pickImages() );
  expect( editor.host.querySelector( '[role="alert"]' ) ).toBeNull();
  expect( editor.onChange ).toHaveBeenCalledExactlyOnceWith( { type: 'sticker', images: [ third ] } );
} );

test( 'a failed stale picker cannot show an error against a newer draft', async () => {
  const images = deferred<string[]>();
  const editor = await openEditor( { pick_files: () => images.promise } );
  await click( editor.pickImages() );
  await editor.update( { value: { ...saved, images: [ third ] } } );
  await act( () => { images.reject( new Error( 'picker failed after the draft changed' ) ); } );
  expect( editor.onChange ).not.toHaveBeenCalled();
  expect( editor.host.querySelector( '[role="alert"]' ) ).toBeNull();
  expect( editor.imagePaths() ).toEqual( [ third ] );
} );

test( 'an invalid picker response never replaces configured paths', async () => {
  const editor = await openEditor( { pick_files: () => [ second, '' ], pick_folder: () => ' ' } );
  await click( editor.pickImages() );
  expect( editor.host.querySelector( '[role="alert"]' ) ).not.toBeNull();
  await click( editor.pickFolder() );
  expect( editor.host.querySelector( '[role="alert"]' ) ).not.toBeNull();
  expect( editor.onChange ).not.toHaveBeenCalled();
  expect( editor.folderValue().value ).toBe( folder );
  expect( editor.imagePaths() ).toEqual( [ first ] );
} );

test( 'manually adding and removing paths keeps order, including existing repeated entries', async () => {
  const editor = await openEditor( {}, { value: { ...saved, images: [ first, first ] } } );
  const manual = Array.from( editor.host.querySelectorAll( 'label' ) ).find( el => el.textContent === 'Image path' )?.control as HTMLInputElement;
  await change( manual, second );
  await click( button( editor.host, 'Add image path' ) );
  expect( editor.imagePaths() ).toEqual( [ first, first, second ] );
  const remove = ( index: number ) => editor.host.querySelector<HTMLButtonElement>( `button[aria-label="Remove image path ${index}"]` )!;
  await click( remove( 2 ) );
  expect( editor.imagePaths() ).toEqual( [ first, second ] );
  await click( remove( 1 ) );
  await click( remove( 1 ) );
  expect( editor.onChange ).toHaveBeenLastCalledWith( { type: 'sticker', dir: folder, feather: 0.2 } );
} );

test( 'an explicitly empty image list can be cleared to use tagged stickers', async () => {
  const editor = await openEditor( {}, { value: { type: 'sticker', images: [] } } );
  expect( editor.onChange ).not.toHaveBeenCalled();
  await click( button( editor.host, 'Clear image paths' ) );
  expect( editor.onChange ).toHaveBeenCalledExactlyOnceWith( { type: 'sticker' } );
} );

test( 'a second dialog cannot open while the first is pending, and a background edit wins', async () => {
  const images = deferred<string[]>();
  const pick = vi.fn( () => images.promise );
  const folderPick = vi.fn( () => folder );
  const editor = await openEditor( { pick_files: pick, pick_folder: folderPick } );
  await click( editor.pickImages() );
  expect( editor.pickImages().getAttribute( 'aria-disabled' ) ).toBe( 'true' );
  await click( editor.pickImages() );
  await click( editor.pickFolder() );
  expect( pick ).toHaveBeenCalledTimes( 1 );
  expect( folderPick ).not.toHaveBeenCalled();
  await editor.update( { value: { ...saved, images: [ third ], feather: 0.5 } } );
  await act( () => { images.resolve( [ second ] ); } );
  expect( editor.onChange ).not.toHaveBeenCalled();
  expect( editor.imagePaths() ).toEqual( [ third ] );
  expect( editor.pickImages().getAttribute( 'aria-disabled' ) ).toBe( 'false' );
} );

test.each( [
  [ 'a reset with the same visible value', { context: { ...context, resets: [ reverse ] } } ],
  [ 'a discarded draft', { context } ],
  [ 'a different settings instance', { path: 'reverse.censor.overrides.exposed_vulva.censor_style' } ],
  [ 'a different saved snapshot', { context: { ...context, overrides: { [ reverse ]: saved }, baseline: {} } } ],
] satisfies [ string, Partial<EditorProps> ][] )( 'a pending selection is discarded after %s', async ( _reason, patch ) => {
  const choice = deferred<string | null>();
  const editor = await openEditor( { pick_folder: () => choice.promise }, { path: reverse,
    entry: entry( 'reverse.censor.overrides.<label>.censor_style' ), context: { ...context, overrides: { [ reverse ]: saved } } } );
  await click( editor.pickFolder() );
  await editor.update( patch );
  await act( () => { choice.resolve( 'C:\\Different folder' ); } );
  expect( editor.onChange ).not.toHaveBeenCalled();
  expect( editor.folderValue().value ).toBe( folder );
} );

test( 'a draft write lock invalidates a pending picker even if it unlocks before the dialog returns', async () => {
  const images = deferred<string[]>();
  const pick = vi.fn( () => images.promise );
  const editor = await openEditor( { pick_files: pick } );
  await click( editor.pickImages() );
  await editor.update( { disabled: true } );
  expect( editor.pickImages().disabled ).toBe( true );
  await click( editor.pickImages() );
  expect( pick ).toHaveBeenCalledTimes( 1 );
  await editor.update( { disabled: false } );
  await act( () => { images.resolve( [ second ] ); } );
  expect( editor.onChange ).not.toHaveBeenCalled();
} );

test( 'a pending picker cannot write into another weighted style', async () => {
  const choice = deferred<string | null>();
  const other = { type: 'sticker', dir: 'C:\\Second pack', weight: 2 };
  const editor = await openEditor( { pick_folder: () => choice.promise }, { value: [ saved, other ] } );
  await click( editor.pickFolder() );
  const styles = editor.host.querySelector<HTMLSelectElement>( '.look-actions select' )!;
  await change( styles, '1' );
  expect( editor.folderValue().value ).toBe( other.dir );
  await act( () => { choice.resolve( folder + 'later' ); } );
  expect( editor.onChange ).not.toHaveBeenCalled();
  expect( editor.folderValue().value ).toBe( other.dir );
} );

test( 'sticker help describes the silhouette, fallback and reverse window', async () => {
  const { host } = await openEditor( {}, { path: reverse, entry: entry( 'reverse.censor.overrides.<label>.censor_style' ) } );
  const hint = ( label: string ) => {
    const control = Array.from( host.querySelectorAll( 'label' ) ).find( el => el.textContent === label )?.control;
    return host.querySelector( `[id="${control?.getAttribute( 'aria-describedby' )}"]` )?.textContent;
  };
  expect( hint( 'Style shape' ) ).toMatch( /transparency.*outline.*fallback bar.*window in reverse mode/u );
  expect( hint( 'Feather' ) ).toMatch( /softens the transparent edge.*fallback bar and reverse window edges/u );
} );
