import { isEngineError } from '../engine/client';
import { t } from '../i18n/format';
import { getItem, type Item, type ItemDetail, type ListPage } from './api';

export interface PhotoSelection {
  readonly detail: ItemDetail;
  readonly path: string;
  readonly original: boolean;
}

export interface LibraryPhotoSession {
  readonly selection: PhotoSelection;
  readonly items: readonly Item[];
  readonly total: number;
  readonly fetchPage: ( offset: number ) => Promise<ListPage>;
}

function hasCensoredPhoto( item: Item ): boolean {
  return item.kind === 'photo' && item.outputs > 0;
}

export function firstCensoredPhoto( detail: ItemDetail ): string | null {
  return detail.output_files.find( file => file.present )?.path ?? null;
}

// Number results in catalog order so the drawer and viewer agree even if a file is missing.
export function photoVersionLabel( index: number ): string {
  return t( 'photo.version', { number: index + 1 } );
}

export function firstOriginalPhoto( detail: ItemDetail ): string | null {
  return detail.locations.find( location => location.availability === 'present' )?.path ?? null;
}

export function photoOrder( session: LibraryPhotoSession ) {
  const rows = [ ...session.items ];
  const seen = new Set( rows.map( row => row.item ) );
  let offset = rows.length;
  let total = session.total;
  const start = rows.findIndex( row => row.item === session.selection.detail.item );

  const canMove = ( from: number, direction: -1 | 1 ): boolean => from >= 0 && (
    direction === -1 ? rows.slice( 0, from ).some( hasCensoredPhoto )
      : rows.slice( from + 1 ).some( hasCensoredPhoto ) || offset < total
  );

  // The viewer keeps the Library's loaded order and extends it only when
  // asked. It never changes the Library's loaded range or requests thumbnails.
  const move = async ( from: number, direction: -1 | 1, signal: AbortSignal ) => {
    for ( let index = from + direction; index >= 0; index += direction ) {
      signal.throwIfAborted();
      while ( index >= rows.length && direction === 1 && offset < total ) {
        const page = await session.fetchPage( offset );
        signal.throwIfAborted();
        offset += page.items.length;
        total = page.items.length === 0 ? offset : Math.min( total, page.total );
        for ( const row of page.items ) {
          // A catalog change can shift an already loaded item onto a later page.
          if ( !seen.has( row.item ) ) {
            rows.push( row );
            seen.add( row.item );
          }
        }
      }
      const row = rows[ index ];
      if ( row === undefined ) { return null; }
      if ( !hasCensoredPhoto( row ) ) { continue; }
      const detail = await getItem( row.item ).catch( ( reason: unknown ) => {
        // A forgotten item can still be in a loaded page. Other failures
        // leave the cursor in place so the user can retry that direction.
        if ( isEngineError( reason ) && reason.code === 'catalog.no_such_item' ) {
          return null;
        }
        throw reason;
      } );
      signal.throwIfAborted();
      if ( detail?.kind !== 'photo' ) { continue; }
      const path = firstCensoredPhoto( detail );
      if ( path !== null ) {
        return { index, selection: { detail, path, original: false } };
      }
    }
    return null;
  };

  return { start, canMove, move };
}
