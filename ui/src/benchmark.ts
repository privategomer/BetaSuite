// Probes entered only by the local benchmark CLI flags.
import { useEffect, useRef } from 'react';
import { engineRequest, onEngineEvent } from './engine/client';
import { useEngineStatus } from './engine/status';
import { describeError, log } from './log';
import { uiLog } from './shell';
import { closeWindow } from './unsaved';

export async function finishBenchmark( name: string, sample: unknown ): Promise<void> {
  // Await the log write so the runner can distinguish a finished sample from an exit.
  // catalog-ignore: private benchmark log record, never displayed in the UI
  await uiLog( 'info', `${name} ${JSON.stringify( sample )}` );
  await closeWindow();
}

export function abortBenchmark( name: string, reason: unknown ): void {
  const message = [ name + ' failed:', describeError( reason ) ].join( ' ' );
  uiLog( 'error', message ).then( () => closeWindow() ).catch( ( failure: unknown ) => {
    log.error( describeError( failure ) );
  } );
}

export function JobBenchmark( { request }: { request: Readonly<Record<string, unknown>> } ): null {
  const status = useEngineStatus().state;
  const started = useRef( false );
  useEffect( () => {
    if ( status !== 'ready' || started.current ) {
      return;
    }
    started.current = true;
    const run = async () => {
      // Give the shown Library a paint before submitting. There is no UI
      // input during the job, but normal queue and progress handlers still run.
      await new Promise<void>( ( resolve ) => {
        requestAnimationFrame( () => { requestAnimationFrame( () => { resolve(); } ); } );
      } );
      let terminal: ( value: unknown ) => void = () => undefined;
      const ended = new Promise<unknown>( ( resolve ) => { terminal = resolve; } );
      const stop = await onEngineEvent( ( event ) => {
        if ( event.name === 'job.state' && [ 'completed', 'stopped', 'cancelled' ].includes( String( event.data[ 'state' ] ) ) ) {
          terminal( event.data );
        }
      } );
      try {
        const submit = await engineRequest( 'job.submit', request );
        await finishBenchmark( 'job-measure', { submit, terminal: await ended } );
      } finally {
        stop();
      }
    };
    run().catch( ( reason: unknown ) => { abortBenchmark( 'job-measure', reason ); } );
  }, [ request, status ] );
  return null;
}

export async function measureLibraryScroll( table: HTMLDivElement, refreshMs: number ): Promise<void> {
  const renderedCount = () => table.querySelectorAll( 'tbody > tr' ).length;
  const frame = () => new Promise<number>( ( resolve ) => { requestAnimationFrame( resolve ); } );
  await frame();
  await frame();
  const rows = renderedCount();
  const distance = 6000;
  const available = table.scrollHeight - table.clientHeight;
  if ( rows !== 1000 || available < distance ) {
    throw new Error( `expected 1000 rendered rows and ${String( distance )} px of scroll, saw ${String( rows )} rows and ${String( available )} px` );
  }
  table.scrollTop = 0;
  const frameIntervalsMs: number[] = [];
  const durationMs = 5000;
  const start = await frame();
  let previous = start;
  while ( previous - start < durationMs ) {
    const now = await frame();
    frameIntervalsMs.push( now - previous );
    table.scrollTop = distance * Math.min( 1, ( now - start ) / durationMs );
    previous = now;
  }
  await frame();
  if ( renderedCount() !== rows || Math.abs( table.scrollTop - distance ) > 1 ) {
    throw new Error( `scroll ended with ${String( renderedCount() )} rows at ${String( table.scrollTop )} px, expected ${String( rows )} rows at ${String( distance )} px` );
  }
  await finishBenchmark( 'scroll-measure', {
    rows, distance_px: distance, wall_ms: previous - start,
    frame_intervals_ms: frameIntervalsMs, refresh_interval_ms: refreshMs,
    missed_refresh_intervals: frameIntervalsMs.reduce( ( sum, ms ) => sum + Math.max( 0, Math.round( ms / refreshMs ) - 1 ), 0 ),
  } );
}
