// Keep one draft through page filters, collapsed editors and engine restarts.
import { useLayoutEffect, useMemo, useState, useSyncExternalStore } from 'react';
import { useEngineStatus } from '../engine/status';
import { setGuard, stay } from '../unsaved';
import { Draft } from './draft';

export function useSettings( firstRun = false ) {
  const engine = useEngineStatus();
  const pid = engine.state === 'ready' ? engine.pid : null;
  const [ draft ] = useState( () => new Draft( firstRun ) );
  const version = useSyncExternalStore( draft.subscribe, draft.snapshot );
  useLayoutEffect( () => draft.connect( pid !== null ), [ draft, pid ] );
  useLayoutEffect( () => () => { if ( !firstRun ) { stay(); setGuard( null ); } }, [ firstRun ] );
  return useMemo( () => ( { data: draft.data(), draft, version } ), [ draft, version ] );
}
