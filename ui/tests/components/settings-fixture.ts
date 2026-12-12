import { vi } from 'vitest';
import registry from '../../scripts/fixtures/settings.json';
import type { LabelView } from '../../src/settings/api';
import type { Schema, ValueRow } from '../../src/settings/model';

export const schema = registry.schema as Schema;
export function entry( path: string ) {
  const setting = schema.settings.find( row => row.path === path );
  if ( setting === undefined ) { throw new Error( `Missing registry setting ${path}` ); }
  return setting;
}

interface Edit {
  values: Record<string, unknown>;
  dry_run: boolean;
}

export function settingsFixture( defaults: Record<string, unknown>, labels: LabelView[] = [] ) {
  const local = new Map<string, unknown>();
  const get = () => ( { labels, settings: Object.entries( defaults ).map( ( [ path, value ] ): ValueRow => ( {
    path, value: local.has( path ) ? local.get( path ) : value, default: value,
    source: local.has( path ) ? 'local' : 'default', changed: local.has( path ), layers: [],
  } ) ) } );
  const set = vi.fn( ( { data } ) => {
    const { values, dry_run } = data as Edit;
    if ( !dry_run ) {
      for ( const [ path, value ] of Object.entries( values ) ) { local.set( path, value ); }
    }
    return { written: !dry_run, dry_run, moves: Object.keys( values ).flatMap( path => entry(
      path.startsWith( 'item_overrides.' ) ? 'item_overrides.<label>.censor_style' : path,
    ).moves ), may_move: [] };
  } );
  return { local, set, handlers: {
    engine_status: () => ( { state: 'ready', version: '2.0.0', pid: 42, protocol: 1 } ),
    'engine_request/config.schema': () => schema,
    'engine_request/config.get': get,
    'engine_request/config.set': set,
    ui_log: vi.fn(),
  } };
}
