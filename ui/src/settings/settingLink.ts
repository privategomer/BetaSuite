import { createContext, useState } from 'react';
import type { Editing } from './draft';
import { matches, type Row } from './model';

interface Destination {
  readonly row: Row;
  readonly path: string;
}

export const SettingLink = createContext<{
  readonly destination: Destination | null;
  readonly open: ( path: string ) => void;
} | null>( null );

export function useSettingLink( data: Editing | null, reveal?: ( row: Row ) => void ) {
  const [ destination, setDestination ] = useState<Destination | null>( null );
  return {
    destination,
    clear: () => { setDestination( null ); },
    open( path: string ) {
      if ( data === null ) { return; }
      const row = data.rows.find( item => matches( item.entry.path, path ) );
      if ( row === undefined ) { return; }
      data.draft.choose( row.entry.path, path );
      reveal?.( row );
      setDestination( { row, path } );
    },
  };
}
