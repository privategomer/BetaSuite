import { vi } from 'vitest';
import catalog from '../../../assets/models/catalog.json';
import type { ModelKind, ModelRow, ModelsList } from '../../src/models/api';

export const small = 'nudenet-320n';
export const large = 'nudenet-640m';
export const defaultPerson = 'rf-detr-seg-nano';
const finished = { dry_run: false, written: true, moves: [ 'detection' ], may_move: [] };

export function modelsFixture( hasGpu = false, detector = small, person = defaultPerson ) {
  let rows: ModelRow[] = catalog.models.map( row => ( {
    id: row.id, kind: row.kind as ModelKind, variant: row.variant, backend: row.backend,
    size: row.size, bytes: 0, state: 'absent', license: catalog.licenses[ row.license as keyof typeof catalog.licenses ],
  } ) );
  const inUse = { detector, person };
  let gpu = { usable: hasGpu, enabled: false, name: hasGpu ? 'Fixture GPU' : null };
  const setRow = ( id: string, state: ModelRow['state'], bytes = 0 ) => {
    rows = rows.map( row => row.id === id ? { ...row, state, bytes: state === 'installed' ? row.size : bytes } : row );
  };
  const list = vi.fn( (): ModelsList => ( {
    models: rows,
    in_use: { ...inUse },
    custom: {},
    recommended: hasGpu ? { detector: large, reason: 'gpu' } : { detector: small, reason: 'cpu' },
    gpu,
  } ) );
  const review = vi.fn( ( { data }: Record<string, unknown> ) => {
    const { id } = data as { id: string };
    const row = rows.find( model => model.id === id );
    if ( row?.state !== 'installed' ) { throw new Error( 'Review requires a verified installation' ); }
    return { ...finished, dry_run: true, written: false, moves: row.kind === 'person' ? [ 'censor' ] : [ 'detection' ] };
  } );
  const use = vi.fn( ( { data } ) => {
    const request = data as { id: string; gpu: boolean };
    const selected = rows.find( row => row.id === request.id )!;
    inUse[ selected.kind ] = selected.id;
    if ( request.gpu ) { gpu = { ...gpu, enabled: true }; }
    return finished;
  } );
  return {
    setRow, use, review, handlers: {
      engine_status: () => ( { state: 'ready', pid: 42, version: '2.0.0', protocol: 1 } ),
      'engine_request/models.list': list,
      'engine_request/models.use': ( args: Record<string, unknown> ) => ( args[ 'data' ] as { dry_run: boolean } ).dry_run ? review( args ) : use( { data: args[ 'data' ] } ),
      'engine_request/governor.get': () => ( { active: false, history: [] } ),
      'engine_request/config.pending': () => ( { pending: [] } ),
      ui_log: vi.fn(),
    },
  };
}
