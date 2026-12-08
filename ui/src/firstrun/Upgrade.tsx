import { invoke } from '@tauri-apps/api/core';
import { useCallback, useEffect, useRef, useState } from 'react';
import { msgKey, t } from '../i18n/format';
import { formatBytes } from '../library/names';
import { uiReady, type Regeneration } from '../shell';
import { closeWindow } from '../unsaved';
import { onSetupProgress } from './api';

type Plan =
  | { stage: 'runtime'; package_set: 'cpu' | 'gpu'; steps: readonly string[]; download_bytes: number | null }
  | { stage: 'models'; models: readonly { id: string; size: number; sha256: string }[] }
  | { stage: 'ready'; regeneration: Regeneration | null };

export function Upgrade( { recoveryLog, onDone }: { recoveryLog: string; onDone: ( result: Regeneration | null ) => void } ) {
  const [ plan, setPlan ] = useState<Plan | null>( null );
  const [ error, setError ] = useState<string | null>( null );
  const [ busy, setBusy ] = useState( true );
  const [ runtimeStep, setRuntimeStep ] = useState<string | null>( null );
  const started = useRef( false );
  const advance = useCallback( async ( runtime: boolean, models: readonly string[] ) => {
    setBusy( true );
    setError( null );
    setRuntimeStep( null );
    try {
      setPlan( await invoke<Plan>( 'upgrade_step', { runtime, models } ) );
    } catch ( failure ) {
      setError( String( failure ) );
    } finally {
      setBusy( false );
    }
  }, [] );
  useEffect( () => {
    if ( !started.current ) {
      started.current = true;
      void uiReady( t( 'app.window_title' ) );
      void advance( false, [] );
    }
  }, [ advance ] );
  useEffect( () => {
    const subscription = onSetupProgress( ( event ) => {
      if ( event.kind === 'step' ) {
        setRuntimeStep( event.state === 'running' ? event.step : null );
      }
    } );
    return () => { void subscription.then( ( stop ) => { stop(); }, () => undefined ); };
  }, [] );
  useEffect( () => {
    if ( plan?.stage === 'ready' ) {
      onDone( plan.regeneration );
    }
  }, [ onDone, plan ] );

  return (
    <div className="app firstrun">
      <header className="app-header">
        <h1>{t( 'upgrade.title' )}</h1>
      </header>
      <main className="app-main firstrun-main">
        {busy ? <p role="status">{runtimeStep === null
          ? t( 'upgrade.working' )
          : t( 'upgrade.runtime_step', { step: t( msgKey( 'firstrun.step.', runtimeStep ) ) } )}</p> : error !== null ? (
          <>
            <p role="alert">{t( 'upgrade.failed' )}</p>
            <pre className="firstrun-error" style={{ whiteSpace: 'pre-wrap' }}>{error}</pre>
            <button type="button" onClick={() => { void advance( false, [] ); }}>{t( 'firstrun.model.retry' )}</button>
          </>
        ) : plan?.stage === 'runtime' ? (
          <>
            <p>{t( 'upgrade.runtime', { set: plan.package_set.toUpperCase() } )}</p>
            <ul>{plan.steps.map( ( step ) => <li key={step}>{t( msgKey( 'firstrun.step.', step ) )}</li> )}</ul>
            {plan.download_bytes === null
              ? <p>{t( 'upgrade.size_unknown' )}</p>
              : <p>{t( 'upgrade.size_estimate', { bytes: formatBytes( plan.download_bytes ) } )}</p>}
            <button type="button" className="primary" onClick={() => { void advance( true, [] ); }}>{t( 'upgrade.download_runtime' )}</button>
          </>
        ) : plan?.stage === 'models' ? (
          <>
            <p>{t( 'upgrade.models' )}</p>
            <ul>{plan.models.map( ( model ) => (
              <li key={model.id}>{t( 'upgrade.model_size', { name: model.id, size: formatBytes( model.size ) } )}</li>
            ) )}</ul>
            <button type="button" className="primary" onClick={() => {
              void advance( false, plan.models.map( ( model ) => `${model.id}:${model.sha256}` ) );
            }}>{t( 'upgrade.download_models' )}</button>
          </>
        ) : null}
        {!busy && plan?.stage !== 'ready' && (
          <button type="button" onClick={() => { void closeWindow(); }}>{t( 'upgrade.later' )}</button>
        )}
        <p>{t( 'upgrade.recover', { log: recoveryLog } )}</p>
      </main>
    </div>
  );
}
