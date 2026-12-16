import { createContext, useEffect, useState } from 'react';
import { useEngineStatus } from '../engine/status';
import { t } from '../i18n/format';
import { labelName } from '../i18n/labels';
import { describeError, log } from '../log';
import { listStickers, type Sticker } from '../stickers/library';
import { Thumbnail } from '../stickers/Thumbnail';

export type ManageStickers = ( label: string, opener: HTMLButtonElement ) => void;
type Sets = ReadonlyMap<string, readonly Sticker[]>;
type StickerSets = Sets | 'failed' | null;

export const StickerChooser = createContext<{ sets: StickerSets; manage?: ManageStickers; retry: () => void } | null>( null );

export function hasExplicitSources( style: object ): boolean {
  return Object.hasOwn( style, 'dir' ) || Object.hasOwn( style, 'images' );
}

export function stickerStyles( look: unknown ) {
  return ( Array.isArray( look ) ? look : [ look ] ).filter(
    ( style: unknown ): style is object => typeof style === 'object' && style !== null && 'type' in style && style.type === 'sticker',
  );
}

export function useStickerSets( active: boolean, visit: number ) {
  const engine = useEngineStatus();
  const pid = engine.state === 'ready' ? engine.pid : null;
  const [ retry, setRetry ] = useState( 0 );
  const [ answer, setAnswer ] = useState<{ pid: number; visit: number; retry: number; sets: StickerSets } | null>( null );
  useEffect( () => {
    if ( !active || pid === null ) { return; }
    let generation = 0;
    function refresh() {
      const requested = ++generation;
      void listStickers().then( ( library ) => {
        const byLabel = new Map<string, Sticker[]>();
        for ( const row of library.stickers ) {
          if ( typeof row.eligible !== 'boolean' ) { throw new Error( 'Sticker list is missing stored-copy eligibility' ); }
          if ( !row.eligible ) { continue; }
          for ( const label of row.labels ) {
            const rows = byLabel.get( label ) ?? [];
            rows.push( row );
            byLabel.set( label, rows );
          }
        }
        if ( generation === requested && pid !== null ) { setAnswer( { pid, visit, retry, sets: byLabel } ); }
      } ).catch( ( error: unknown ) => {
        if ( generation === requested && pid !== null ) {
          log.warn( `could not check tagged sticker sets: ${describeError( error )}` );
          setAnswer( { pid, visit, retry, sets: 'failed' } );
        }
      } );
    }
    refresh();
    window.addEventListener( 'focus', refresh );
    return () => { generation++; window.removeEventListener( 'focus', refresh ); };
  }, [ active, pid, visit, retry ] );
  const sets = active && answer?.pid === pid && answer.visit === visit && answer.retry === retry ? answer.sets : null;
  return { sets, retry: () => { setRetry( count => count + 1 ); } };
}

export function TaggedStickers( { sets, label, retry }: { sets: StickerSets; label: string; retry: () => void } ) {
  if ( sets === null ) { return <p role="status" className="hide-hint">{t( 'hide.sticker.checking' )}</p>; }
  if ( sets === 'failed' ) {
    return <p role="status" className="hide-hint">{t( 'hide.sticker.check_failed' )}{' '}
      <button type="button" onClick={retry}>{t( 'settings.retry' )}</button>
    </p>;
  }
  const rows = sets.get( label ) ?? [];
  return (
    <div className="tagged-stickers">
      {rows.length > 0 && <ul className="tagged-sticker-samples">
        {rows.slice( 0, 3 ).map( row => <li key={row.hash}><Thumbnail path={row.path} alt={row.name} /></li> )}
      </ul>}
      <p role="status" className="hide-hint">{t( 'hide.sticker.tagged_count', { count: rows.length, label: labelName( label ) } )}</p>
      <p className="hide-hint">{rows.length === 0 ? t( 'hide.sticker.empty' ) : t( 'hide.sticker.fallback' )}</p>
    </div>
  );
}

export function ManageStickerButton( { label, manage, disabled, tabIndex, onFocus }: {
  label: string; manage: ManageStickers; disabled?: boolean; tabIndex?: number; onFocus?: () => void;
} ) {
  return <button type="button" className="link tile-customize" disabled={disabled} tabIndex={tabIndex} onFocus={onFocus}
    aria-label={t( 'hide.sticker.manage_for', { label: labelName( label ) } )}
    onClick={event => { manage( label, event.currentTarget ); }}>{t( 'hide.sticker.manage' )}</button>;
}
