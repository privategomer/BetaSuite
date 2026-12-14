import { vi } from 'vitest';
import registry from '../../scripts/fixtures/settings.json';
import type { LabelView } from '../../src/settings/api';
import { matches, type Schema, type ValueRow } from '../../src/settings/model';

export const schema = registry.schema as Schema;
export function entry( path: string ) {
  const setting = schema.settings.find( row => row.path === path );
  if ( setting === undefined ) { throw new Error( `Missing registry setting ${path}` ); }
  return setting;
}

interface Edit {
  values: Record<string, unknown>;
  dry_run: boolean;
  resets?: string[];
  paths?: string[];
  include_draft?: boolean;
}

export function settingsFixture( defaults: Record<string, unknown>, labels: LabelView[] = [] ) {
  const local = new Map<string, unknown>();
  const snapshot = ( values: Map<string, unknown> ) => ( {
    labels,
    settings: [ ...new Set( [ ...Object.keys( defaults ), ...values.keys() ] ) ].map( ( path ): ValueRow => ( {
      path, value: values.has( path ) ? values.get( path ) : defaults[ path ], default: defaults[ path ],
      source: values.has( path ) ? 'local' : 'default', changed: values.has( path ), layers: [],
    } ) ),
  } );
  const get = () => snapshot( local );
  const set = vi.fn( ( { data } ) => {
    const { values = {}, dry_run, paths, resets = paths ?? [], include_draft } = data as Edit;
    const next = dry_run ? new Map( local ) : local;
    for ( const path of resets ) { next.delete( path ); }
    for ( const [ path, value ] of Object.entries( values ) ) { next.set( path, value ); }
    const entries = [ ...Object.keys( values ), ...resets ].map( path => {
      const row = schema.settings.find( item => matches( item.path, path ) );
      if ( !row ) { throw new Error( `Unknown setting ${path}` ); }
      return row;
    } );
    return { written: !dry_run, dry_run, moves: entries.flatMap( row => row.moves ), may_move: entries.flatMap( row => row.may_move ),
      ...( dry_run && include_draft ? { draft: snapshot( next ) } : {} ) };
  } );
  return { local, set, handlers: {
    engine_status: () => ( { state: 'ready', version: '2.0.0', pid: 42, protocol: 1 } ),
    'engine_request/config.schema': () => schema,
    'engine_request/config.get': get,
    'engine_request/config.set': set,
    'engine_request/config.reset': set,
    ui_log: vi.fn(),
  } };
}
