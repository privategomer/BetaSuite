import { useEffect, useState } from 'react';
import { onEvent } from '../engine/events';
import { useEngineStatus } from '../engine/status';
import { ART_STYLE_PATH, DEFAULT_ART_STYLE } from '../hide/model';
import { describeError, log } from '../log';
import { getValues, onSettingsWritten } from '../settings/api';

export function useHelpArtStyle(): string {
  const engine = useEngineStatus();
  const pid = engine.state === 'ready' ? engine.pid : null;
  const [ saved, setSaved ] = useState<{ pid: number; style: string } | null>( null );

  useEffect( () => {
    if ( pid === null ) {
      return;
    }
    // An applied change can start a new read before the previous one finishes.
    // A stale reply must never switch the illustration back to an older style.
    let generation = 0;
    const refresh = () => {
      const request = ++generation;
      getValues( { paths: [ ART_STYLE_PATH ] } ).then( ( values ) => {
        const style = values.settings.find( ( row ) => row.path === ART_STYLE_PATH )?.value;
        if ( request === generation ) {
          setSaved( { pid, style: typeof style === 'string' ? style : DEFAULT_ART_STYLE } );
        }
      }, ( error: unknown ) => {
        if ( request === generation ) {
          log.warn( `cannot read Help art style: ${describeError( error )}` );
          setSaved( { pid, style: DEFAULT_ART_STYLE } );
        }
      } );
    };
    const stopWrites = onSettingsWritten( ( paths ) => {
      if ( paths.includes( ART_STYLE_PATH ) ) {
        refresh();
      }
    } );
    const stopDeferred = onEvent( 'config.applied', refresh );
    refresh();
    return () => {
      generation += 1;
      stopWrites();
      stopDeferred();
    };
  }, [ pid ] );

  return saved?.pid === pid ? saved.style : DEFAULT_ART_STYLE;
}
