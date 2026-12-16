import { useId, useLayoutEffect, useRef, useState } from 'react';
import { t } from '../i18n/format';
import { pickFiles, pickFolder } from '../library/api';
import { describeError, log } from '../log';
import { fieldStartingPoint } from '../settings/guidance';
import type { FieldSchema } from '../settings/model';
import { settingLabel } from '../settings/text';

function isPath( value: unknown ): value is string {
  return typeof value === 'string' && value.trim() !== '' && !value.includes( '\0' );
}

interface Props {
  readonly directory: unknown;
  readonly images: unknown;
  readonly folderField: FieldSchema;
  readonly imagesField: FieldSchema;
  readonly revision: string;
  readonly baseline?: object;
  readonly disabled: boolean;
  readonly onFolder: ( value: string | undefined ) => void;
  readonly onImages: ( value: string[] | undefined ) => void;
}

export function StickerSources( { directory, images, folderField, imagesField, revision, baseline, disabled, onFolder, onImages }: Props ) {
  const id = useId();
  const folderId = `${id}-folder`;
  const imagesId = `${id}-images`;
  const folderDescription = `${folderId}-hint`;
  const imagesDescription = `${imagesId}-hint`;
  const folderTitle = t( 'hide.sticker.pick_folder' );
  const imagesTitle = t( 'hide.sticker.pick_images' );
  const currentFolder = typeof directory === 'string' ? directory : '';
  const imagePaths = Array.isArray( images ) ? images.filter( ( file: unknown ): file is string => typeof file === 'string' ) : [];
  const [ path, setPath ] = useState( '' );
  const [ pending, setPending ] = useState( false );
  const [ failed, setFailed ] = useState( false );
  const picking = useRef( false );
  const generation = useRef( 0 );

  // A late dialog result must never replace a newer draft or saved value.
  useLayoutEffect( () => () => { generation.current += 1; }, [ baseline, disabled, revision ] );

  function appendImages( picked: readonly string[] ) {
    // Preserve existing repeat entries, which can influence sticker selection.
    const seen = new Set( imagePaths );
    const next = [ ...imagePaths ];
    for ( const file of picked ) {
      if ( !seen.has( file ) ) {
        next.push( file );
        seen.add( file );
      }
    }
    if ( next.length !== imagePaths.length ) { onImages( next ); }
  }

  async function choose( read: () => Promise<readonly string[]>, accept: ( paths: readonly string[] ) => void ) {
    if ( disabled || picking.current ) { return; }
    const started = generation.current;
    picking.current = true;
    setPending( true );
    setFailed( false );
    try {
      const picked = await read();
      if ( generation.current !== started || picked.length === 0 ) { return; }
      if ( !picked.every( isPath ) ) { throw new Error( 'Sticker picker returned an invalid path' ); }
      accept( picked );
    } catch ( error: unknown ) {
      log.warn( `sticker style picker failed: ${describeError( error )}` );
      if ( generation.current === started ) { setFailed( true ); }
    } finally {
      picking.current = false;
      setPending( false );
    }
  }

  function browseFolder() {
    void choose( async () => {
      const selected = await pickFolder( folderTitle );
      return selected === null ? [] : [ selected ];
    }, ( [ selected ] ) => {
      if ( selected !== currentFolder ) { onFolder( selected ); }
    } );
  }

  function addPath() {
    if ( !isPath( path ) ) { return; }
    appendImages( [ path ] );
    setPath( '' );
  }

  return (
    <>
      <div className="style-field">
        <label htmlFor={folderId}>{settingLabel( folderField )}</label>
        <input id={folderId} type="text" aria-describedby={folderDescription} value={currentFolder} disabled={disabled}
          onChange={event => { onFolder( event.target.value || undefined ); }} />
        <button type="button" disabled={disabled} aria-disabled={pending} aria-describedby={folderDescription}
          onClick={browseFolder}>{folderTitle}</button>
        <p id={folderDescription} className="editor-hint">{fieldStartingPoint( folderField )}</p>
      </div>
      <div className="style-field" role="group" aria-labelledby={imagesId}>
        <span id={imagesId}>{settingLabel( imagesField )}</span>
        <button type="button" disabled={disabled} aria-disabled={pending} aria-describedby={imagesDescription}
          onClick={() => { void choose( () => pickFiles( imagesTitle, t( 'stickers.file_filter' ), [ 'png', 'webp' ] ), appendImages ); }}>{imagesTitle}</button>
        <p id={imagesDescription} className="editor-hint">{fieldStartingPoint( imagesField )} {t( 'hide.sticker.source' )}</p>
        {imagePaths.length > 0 && <ol>
          {imagePaths.map( ( file, index ) => (
            <li key={`${index}:${file}`}>
              <bdi id={`${id}-image-${index}`}>{file}</bdi>{' '}
              <button type="button" disabled={disabled} aria-label={t( 'hide.sticker.remove_path_number', { number: index + 1 } )}
                aria-describedby={`${id}-image-${index}`}
                onClick={() => {
                  const next = imagePaths.filter( ( _file, at ) => at !== index );
                  onImages( next.length > 0 ? next : undefined );
                }}>{t( 'hide.sticker.remove_path' )}</button>
            </li>
          ) )}
        </ol>}
        {images !== undefined && <button type="button" disabled={disabled}
          onClick={() => { onImages( undefined ); }}>{t( 'hide.sticker.clear_paths' )}</button>}
        <label htmlFor={`${id}-path`}>{t( 'hide.sticker.path' )}</label>
        <input id={`${id}-path`} type="text" value={path} disabled={disabled} onChange={event => { setPath( event.target.value ); }}
          onKeyDown={event => {
            if ( event.key === 'Enter' ) {
              event.preventDefault();
              addPath();
            }
          }} />
        <button type="button" disabled={disabled || !isPath( path )} onClick={addPath}>{t( 'hide.sticker.add_path' )}</button>
        {failed && <p role="alert">{t( 'hide.sticker.pick_failed' )}</p>}
      </div>
    </>
  );
}
