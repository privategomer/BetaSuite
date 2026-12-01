// The first run: the screens shown before the app's own, while the shell
// sets the engine up (src-tauri/src/setup). Welcome, the package set
// (CPU or GPU, with what each downloads), the setup steps with their
// progress, a failure screen with its code, then, once the engine runs,
// the detection model in the background while the user answers what to
// hide, and a last screen once the download cache is deleted.
//
// Every step resumes: a start after a kill or a closed window comes back
// here and continues at the first step not done.
import { useCallback, useEffect, useRef, useState } from 'react';
import { restartEngine, type EngineError } from '../engine/client';
import { useEngineStatus } from '../engine/status';
import { FirstRunHide, type FirstRunAnswer } from '../hide/WhatToHide';
import { errorText } from '../i18n/errors';
import { msgKey, t } from '../i18n/format';
import { formatBytes, formatSeconds } from '../library/names';
import { describeError, log } from '../log';
import { installModel, listModels, switchToModel } from '../models/api';
import { modelName } from '../models/ModelsView';
import { installThenUse, markQueued, useModelEvents } from '../models/store';
import { uiReady } from '../shell';
import {
  onSetupProgress, onSetupResult, setupCancel, setupFinish, setupProbe, setupStart, setupStatus, STEPS,
  type PackageSet, type Probe, type SetupStatus, type StepName,
} from './api';

type Phase =
  | { readonly name: 'loading' }
  | { readonly name: 'welcome'; readonly resumed: boolean; readonly stopped: boolean }
  | { readonly name: 'installing' }
  | { readonly name: 'failed'; readonly error: EngineError }
  | { readonly name: 'engine' }
  | { readonly name: 'done'; readonly freed: number; readonly hide: FirstRunAnswer };

type StepState = 'pending' | 'running' | 'done';

interface Bytes {
  readonly step: StepName;
  readonly bytes: number;
  readonly total: number;
  readonly estimate: boolean;
}

const NO_ERROR: EngineError = { code: 'unknown', params: {} };

// Seconds since startedAt (a Date.now() value), ticking once a second.
function useElapsed( startedAt: number | null ): number {
  const [ now, setNow ] = useState( () => Date.now() );
  useEffect( () => {
    if ( startedAt === null ) {
      return undefined;
    }
    const timer = window.setInterval( () => { setNow( Date.now() ); }, 1000 );
    return () => { window.clearInterval( timer ); };
  }, [ startedAt ] );
  return startedAt === null ? 0 : Math.max( 0, ( now - startedAt ) / 1000 );
}

// ---------------------------------------------------------------------------
// The package set
// ---------------------------------------------------------------------------

interface ChoiceProps {
  readonly status: SetupStatus;
  readonly resumed: boolean;
  readonly stopped: boolean;
  readonly onStart: ( set: PackageSet ) => void;
}

function Choice( { status, resumed, stopped, onStart }: ChoiceProps ) {
  const [ probe, setProbe ] = useState<Probe | null>( null );
  const [ probeFailed, setProbeFailed ] = useState( false );
  const [ set, setSet ] = useState<PackageSet | null>( status.package_set );
  useEffect( () => {
    setupProbe().then(
      ( found ) => {
        setProbe( found );
        setSet( ( current ) => current ?? found.recommended );
      },
      ( error: unknown ) => {
        log.error( `setup_probe failed: ${describeError( error )}` );
        setProbeFailed( true );
        setSet( ( current ) => current ?? 'cpu' );
      },
    );
  }, [] );

  if ( probe === null && !probeFailed ) {
    return <p className="settings-wait" role="status">{t( 'firstrun.hardware.checking' )}</p>;
  }
  if ( probe !== null && !probe.platform_supported ) {
    return <p className="firstrun-error" role="alert">{t( 'firstrun.hardware.unsupported', { platform: probe.platform } )}</p>;
  }
  const gpu = probe?.gpu ?? null;
  const pin = ( which: PackageSet ) => probe?.packages?.[ which ] ?? null;
  const detail = ( which: PackageSet ) => {
    const sizes = pin( which );
    return sizes === null ? '' : t( 'firstrun.hardware.sizes', {
      download: formatBytes( sizes.download_bytes ), disk: formatBytes( sizes.disk_bytes ),
    } );
  };
  const gpuNote = gpu === null ? t( 'firstrun.hardware.no_gpu' )
    : gpu.supported ? t( 'firstrun.hardware.gpu_found', { name: gpu.name } )
      : t( 'firstrun.hardware.gpu_old_driver', { name: gpu.name, driver: gpu.driver } );
  const chosen = set === null ? null : pin( set );
  const free = probe === null ? null : Math.min(
    probe.free_bytes.runtime ?? Number.POSITIVE_INFINITY, probe.free_bytes.cache ?? Number.POSITIVE_INFINITY );
  const short = chosen !== null && free !== null && Number.isFinite( free ) && free < chosen.disk_bytes
    ? { free, needed: chosen.disk_bytes } : null;
  const option = ( which: PackageSet, enabled: boolean ) => (
    <label className={`firstrun-option${set === which ? ' selected' : ''}`}>
      <input type="radio" name="package-set" value={which} checked={set === which} disabled={!enabled}
        onChange={() => { setSet( which ); }} />
      <span className="firstrun-option-text">
        <strong>{t( msgKey( 'firstrun.hardware.option.', which ) )}</strong>
        {probe?.recommended === which && <span className="badge recommended">{t( 'firstrun.hardware.recommended' )}</span>}
        <span>{t( msgKey( 'firstrun.hardware.explain.', which ) )}</span>
        <span>{detail( which )}</span>
      </span>
    </label>
  );
  return (
    <section className="firstrun-choice" aria-labelledby="firstrun-choice-title">
      <h2 id="firstrun-choice-title">{t( 'firstrun.hardware.title' )}</h2>
      {stopped && <p role="status">{t( 'firstrun.stopped' )}</p>}
      {resumed && !stopped && <p role="status">{t( 'firstrun.welcome.resume' )}</p>}
      <p>{gpuNote}</p>
      <fieldset className="firstrun-options">
        <legend className="visually-hidden">{t( 'firstrun.hardware.legend' )}</legend>
        {option( 'gpu', gpu?.supported === true )}
        {option( 'cpu', true )}
      </fieldset>
      {short !== null && (
        <p className="firstrun-error" role="alert">
          {t( 'firstrun.hardware.space_low', { free: formatBytes( short.free ), needed: formatBytes( short.needed ) } )}
        </p>
      )}
      <button type="button" className="primary" disabled={set === null} onClick={() => { if ( set !== null ) { onStart( set ); } }}>
        {resumed || stopped ? t( 'firstrun.hardware.continue' ) : t( 'firstrun.hardware.start' )}
      </button>
    </section>
  );
}

// ---------------------------------------------------------------------------
// The steps
// ---------------------------------------------------------------------------

interface StepsProps {
  readonly states: ReadonlyMap<StepName, StepState>;
  readonly bytes: Bytes | null;
  readonly elapsed: number;
  readonly onCancel: () => void;
  readonly cancelling: boolean;
}

function Steps( { states, bytes, elapsed, onCancel, cancelling }: StepsProps ) {
  return (
    <section className="firstrun-steps" aria-labelledby="firstrun-steps-title">
      <h2 id="firstrun-steps-title">{t( 'firstrun.steps.title' )}</h2>
      <ol>
        {STEPS.map( ( step ) => {
          const state = states.get( step ) ?? 'pending';
          const current = bytes !== null && bytes.step === step && state === 'running' ? bytes : null;
          return (
            <li key={step} className={`firstrun-step ${state}`} aria-current={state === 'running' ? 'step' : undefined}>
              <span className="firstrun-step-name">{t( msgKey( 'firstrun.step.', step ) )}</span>
              <span className="firstrun-step-state">{t( msgKey( 'firstrun.step_state.', state ) )}</span>
              {current !== null && current.total > 0 && (
                <span className="firstrun-step-bytes">
                  <progress value={current.bytes} max={current.total} />
                  {current.estimate
                    ? t( 'firstrun.progress.about', { bytes: formatBytes( current.bytes ), total: formatBytes( current.total ) } )
                    : t( 'firstrun.progress.bytes', { bytes: formatBytes( current.bytes ), total: formatBytes( current.total ) } )}
                </span>
              )}
            </li>
          );
        } )}
      </ol>
      <p role="timer" aria-live="off">{t( 'firstrun.progress.elapsed', { time: formatSeconds( elapsed ) } )}</p>
      <p className="firstrun-note">{t( 'firstrun.steps.note' )}</p>
      <button type="button" onClick={onCancel} disabled={cancelling}>{t( 'firstrun.cancel' )}</button>
    </section>
  );
}

// ---------------------------------------------------------------------------
// Failure
// ---------------------------------------------------------------------------

interface FailedProps {
  readonly error: EngineError;
  readonly set: PackageSet | null;
  readonly logFolder: string | null;
  readonly onRetry: ( set: PackageSet ) => void;
  readonly onBack: () => void;
}

function Failed( { error, set, logFolder, onRetry, onBack }: FailedProps ) {
  const step = error.params[ 'step' ];
  const details = JSON.stringify( { code: error.code, params: error.params } );
  return (
    <section className="firstrun-failed" aria-labelledby="firstrun-failed-title">
      <h2 id="firstrun-failed-title">{t( 'firstrun.failed.title' )}</h2>
      <p role="alert">{errorText( error )}</p>
      <p>{t( 'firstrun.failed.code', { code: error.code } )}</p>
      <pre className="firstrun-details">{details}</pre>
      {logFolder !== null && <p className="firstrun-note">{t( 'firstrun.failed.log', { folder: logFolder } )}</p>}
      <div className="firstrun-actions">
        {set !== null && (
          <button type="button" className="primary" onClick={() => { onRetry( set ); }}>{t( 'firstrun.failed.retry' )}</button>
        )}
        {set === 'gpu' && step === 'packages' && (
          <button type="button" onClick={() => { onRetry( 'cpu' ); }}>{t( 'firstrun.failed.use_cpu' )}</button>
        )}
        <button type="button" onClick={onBack}>{t( 'firstrun.failed.back' )}</button>
      </div>
    </section>
  );
}

// ---------------------------------------------------------------------------
// The model, in the background of the what-to-hide step
// ---------------------------------------------------------------------------

type ModelState =
  | { readonly state: 'idle' }
  // No model of this kind is configured (a person model set to a custom file).
  | { readonly state: 'none' }
  | { readonly state: 'working'; readonly id: string | null }
  | { readonly state: 'ready'; readonly id: string }
  | { readonly state: 'failed'; readonly id: string | null; readonly error: EngineError };

// Installs and switches to the detector the engine recommends for this
// machine (it can now see whether CUDA works), the same way the Models
// page's recommendation does. With keep (a first run redone after an
// update), it only makes sure the detector the settings already name is
// installed, and changes no setting.
function useFirstModel( engineReady: boolean, keep: boolean ): { model: ModelState; retry: () => void } {
  const [ model, setModel ] = useState<ModelState>( { state: 'idle' } );
  const [ attempt, setAttempt ] = useState( 0 );
  useEffect( () => {
    if ( !engineReady ) {
      return undefined;
    }
    // An object, not a local boolean: the cleanup flips it while the
    // requests below are still waiting.
    const session = { live: true };
    const live = () => session.live;
    const fail = ( id: string | null, error: EngineError ) => { if ( live() ) { setModel( { state: 'failed', id, error } ); } };
    listModels().then( async ( list ) => {
      if ( keep && list.in_use.detector === null ) {
        // A custom detector file: nothing of the catalog's to install.
        log.info( 'first run: keeping the custom detector' );
        if ( live() ) {
          setModel( { state: 'none' } );
        }
        return;
      }
      const id = keep ? list.in_use.detector ?? list.recommended.detector : list.recommended.detector;
      const gpu = keep ? list.gpu.enabled : list.gpu.usable;
      const row = list.models.find( ( candidate ) => candidate.id === id );
      log.info( `first run: detector ${id} (${keep ? 'kept' : list.recommended.reason}), state ${row?.state ?? 'unknown'}` );
      if ( !live() ) {
        return;
      }
      setModel( { state: 'working', id } );
      if ( row?.state === 'installed' ) {
        if ( !keep && ( list.in_use.detector !== id || list.gpu.enabled !== gpu ) ) {
          await switchToModel( id, gpu );
        }
        if ( live() ) {
          setModel( { state: 'ready', id } );
        }
        return;
      }
      installThenUse( id, gpu, ( result, error ) => {
        if ( error !== null || result === null ) {
          fail( id, error ?? NO_ERROR );
        } else if ( live() ) {
          setModel( { state: 'ready', id } );
        }
      } );
      markQueued( id );
      await installModel( id );
    } ).catch( ( error: unknown ) => {
      log.error( `first run: model step failed: ${describeError( error )}` );
      fail( null, typeof error === 'object' && error !== null && 'code' in error ? error as EngineError : NO_ERROR );
    } );
    return () => { session.live = false; };
  }, [ engineReady, keep, attempt ] );
  const retry = useCallback( () => {
    setModel( { state: 'idle' } );
    setAttempt( ( count ) => count + 1 );
  }, [] );
  return { model, retry };
}

// The person model the config selects, for reverse mode. Installed during
// the first run, after the detector, so reverse mode works offline once
// setup is done; the engine's own fetch before a job stays a fallback for
// a model chosen or removed later.
function usePersonModel( start: boolean ): { person: ModelState; retry: () => void } {
  const events = useModelEvents();
  const [ person, setPerson ] = useState<ModelState>( { state: 'idle' } );
  const [ attempt, setAttempt ] = useState( 0 );
  useEffect( () => {
    if ( !start ) {
      return undefined;
    }
    const session = { live: true };
    const live = () => session.live;
    listModels().then( async ( list ) => {
      const id = list.in_use.person;
      const row = id === null ? undefined : list.models.find( ( candidate ) => candidate.id === id );
      log.info( `first run: person model ${id ?? 'none'}, state ${row?.state ?? 'unknown'}` );
      if ( !live() ) {
        return;
      }
      if ( id === null ) {
        setPerson( { state: 'none' } );
        return;
      }
      if ( row?.state === 'installed' ) {
        setPerson( { state: 'ready', id } );
        return;
      }
      setPerson( { state: 'working', id } );
      markQueued( id );
      await installModel( id );
    } ).catch( ( error: unknown ) => {
      log.error( `first run: person model step failed: ${describeError( error )}` );
      if ( live() ) {
        setPerson( { state: 'failed', id: null, error: typeof error === 'object' && error !== null && 'code' in error ? error as EngineError : NO_ERROR } );
      }
    } );
    return () => { session.live = false; };
  }, [ start, attempt ] );
  // A finished download shows as a state change; read the list again then.
  const workingId = person.state === 'working' ? person.id : null;
  useEffect( () => {
    if ( workingId === null || events.active.has( workingId ) ) {
      return undefined;
    }
    const session = { live: true };
    listModels().then( ( list ) => {
      const row = list.models.find( ( candidate ) => candidate.id === workingId );
      if ( session.live && row?.state === 'installed' ) {
        setPerson( { state: 'ready', id: workingId } );
      }
    } ).catch( ( error: unknown ) => { log.warn( `first run: models.list failed: ${describeError( error )}` ); } );
    return () => { session.live = false; };
  }, [ workingId, events ] );
  const retry = useCallback( () => {
    setPerson( { state: 'idle' } );
    setAttempt( ( count ) => count + 1 );
  }, [] );
  return { person, retry };
}

interface ModelLineProps {
  readonly model: ModelState;
  readonly kind: 'detector' | 'person';
  readonly onRetry: () => void;
}

function ModelLine( { model, kind, onRetry }: ModelLineProps ) {
  const events = useModelEvents();
  if ( model.state === 'none' ) {
    return null;
  }
  const id = model.state === 'idle' ? null : model.id;
  const progress = id === null ? null : events.active.get( id ) ?? null;
  const failure = model.state === 'failed' ? model.error : id === null ? undefined : events.failures.get( id );
  const person = kind === 'person';
  return (
    <div className="firstrun-model" role="status">
      {failure !== undefined ? (
        <>
          <span className="firstrun-error">
            {person ? t( 'firstrun.person.failed', { reason: errorText( failure ) } ) : t( 'firstrun.model.failed', { reason: errorText( failure ) } )}
          </span>
          <button type="button" onClick={onRetry}>{t( 'firstrun.model.retry' )}</button>
        </>
      ) : model.state === 'ready' ? (
        <span>{person ? t( 'firstrun.person.ready', { name: modelName( model.id ) } ) : t( 'firstrun.model.ready', { name: modelName( model.id ) } )}</span>
      ) : id === null ? (
        <span>{person ? t( 'firstrun.person.waiting' ) : t( 'firstrun.model.checking' )}</span>
      ) : (
        <>
          <span>{person ? t( 'firstrun.person.installing', { name: modelName( id ) } ) : t( 'firstrun.model.installing', { name: modelName( id ) } )}</span>
          {progress !== null && progress.total > 0 && (
            <>
              <progress value={progress.bytes} max={progress.total} />
              <span>{t( 'firstrun.progress.bytes', { bytes: formatBytes( progress.bytes ), total: formatBytes( progress.total ) } )}</span>
            </>
          )}
        </>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// The whole first run
// ---------------------------------------------------------------------------

export function FirstRun( { onDone }: { onDone: () => void } ) {
  const [ phase, setPhase ] = useState<Phase>( { name: 'loading' } );
  const [ status, setStatus ] = useState<SetupStatus | null>( null );
  const [ set, setSet ] = useState<PackageSet | null>( null );
  const [ states, setStates ] = useState<ReadonlyMap<StepName, StepState>>( new Map() );
  const [ bytes, setBytes ] = useState<Bytes | null>( null );
  const [ cancelling, setCancelling ] = useState( false );
  const [ hide, setHide ] = useState<FirstRunAnswer | null>( null );
  const [ finishError, setFinishError ] = useState<EngineError | null>( null );
  const finishing = useRef( false );
  const engine = useEngineStatus();
  const engineReady = phase.name === 'engine' && engine.state === 'ready';
  // A first run redone after an update keeps every setting and asks nothing.
  const keep = status?.completed_before === true;
  const { model, retry } = useFirstModel( engineReady, keep );
  const { person, retry: retryPerson } = usePersonModel( model.state === 'ready' || model.state === 'none' );
  const answer: FirstRunAnswer | null = keep ? 'kept' : hide;
  const [ startedAt, setStartedAt ] = useState<number | null>( null );
  const elapsed = useElapsed( phase.name === 'installing' ? startedAt : null );

  useEffect( () => {
    uiReady( t( 'app.window_title' ) ).catch( ( error: unknown ) => {
      log.error( `ui_ready failed: ${describeError( error )}` );
    } );
  }, [] );

  // Where this start picks up: after a kill or a closed window, at the
  // first thing not done.
  useEffect( () => {
    setupStatus().then( ( found ) => {
      log.info( `first run: venv ready ${String( found.venv_ready )}, set ${found.package_set ?? 'none'}, running ${String( found.running )}` );
      setStatus( found );
      setSet( found.package_set );
      if ( found.running ) {
        setStartedAt( Date.now() );
        setPhase( { name: 'installing' } );
      } else if ( found.venv_ready ) {
        setPhase( { name: 'engine' } );
      } else {
        setPhase( { name: 'welcome', resumed: found.package_set !== null, stopped: false } );
      }
    }, ( error: unknown ) => {
      log.error( `setup_status failed: ${describeError( error )}` );
      setPhase( { name: 'failed', error: NO_ERROR } );
    } );
  }, [] );

  useEffect( () => {
    const progress = onSetupProgress( ( event ) => {
      if ( event.kind === 'step' ) {
        log.debug( `setup step ${event.step}: ${event.state}` );
        setStates( ( current ) => new Map( current ).set( event.step, event.state === 'running' ? 'running' : 'done' ) );
        if ( event.state !== 'running' ) {
          setBytes( ( current ) => ( current?.step === event.step ? null : current ) );
        }
      } else {
        setBytes( event );
      }
    } );
    const result = onSetupResult( ( event ) => {
      setCancelling( false );
      if ( event.ok ) {
        log.info( 'first run: setup steps done; starting the engine' );
        setPhase( { name: 'engine' } );
      } else if ( 'stopped' in event ) {
        setPhase( { name: 'welcome', resumed: true, stopped: true } );
      } else {
        log.warn( `first run: setup failed with ${event.error.code}` );
        setPhase( { name: 'failed', error: event.error } );
      }
    } );
    return () => {
      for ( const unlisten of [ progress, result ] ) {
        unlisten.then( ( stop ) => { stop(); }, () => undefined );
      }
    };
  }, [] );

  const start = ( chosen: PackageSet ) => {
    log.info( `first run: starting setup with the ${chosen} package set` );
    setSet( chosen );
    setStates( new Map() );
    setBytes( null );
    setStartedAt( Date.now() );
    setPhase( { name: 'installing' } );
    setupStart( chosen ).catch( ( error: unknown ) => {
      log.error( `setup_start failed: ${describeError( error )}` );
      setPhase( { name: 'failed', error: typeof error === 'object' && error !== null && 'code' in error ? error as EngineError : NO_ERROR } );
    } );
  };
  const cancel = () => {
    setCancelling( true );
    setupCancel().catch( ( error: unknown ) => { log.error( `setup_cancel failed: ${describeError( error )}` ); } );
  };

  // Both answers in: the model and what to hide. Then the cache goes.
  useEffect( () => {
    const personDone = person.state === 'ready' || person.state === 'none';
    const modelDone = model.state === 'ready' || model.state === 'none';
    if ( answer === null || !modelDone || !personDone || finishing.current ) {
      return;
    }
    finishing.current = true;
    setupFinish( model.state === 'ready' ? model.id : 'custom', answer ).then(
      ( freed ) => {
        log.info( `first run finished; ${String( freed )} bytes of downloads deleted` );
        setPhase( { name: 'done', freed, hide: answer } );
      },
      ( error: unknown ) => {
        log.error( `setup_finish failed: ${describeError( error )}` );
        finishing.current = false;
        setFinishError( typeof error === 'object' && error !== null && 'code' in error ? error as EngineError : NO_ERROR );
      },
    );
  }, [ answer, model, person ] );
  const onHide = useCallback( ( answer: FirstRunAnswer ) => { setHide( answer ); }, [] );

  let body;
  switch ( phase.name ) {
    case 'loading':
      body = <p className="settings-wait" role="status">{t( 'firstrun.loading' )}</p>;
      break;
    case 'welcome':
      body = status === null ? null : (
        <>
          {!phase.resumed && (
            <section className="firstrun-welcome" aria-labelledby="firstrun-welcome-title">
              <h2 id="firstrun-welcome-title">{t( 'firstrun.welcome.title' )}</h2>
              <p>{keep ? t( 'firstrun.welcome.update' ) : t( 'firstrun.welcome.text' )}</p>
            </section>
          )}
          <Choice status={{ ...status, package_set: set }} resumed={phase.resumed} stopped={phase.stopped} onStart={start} />
        </>
      );
      break;
    case 'installing':
      body = <Steps states={states} bytes={bytes} elapsed={elapsed} onCancel={cancel} cancelling={cancelling} />;
      break;
    case 'failed':
      body = (
        <Failed error={phase.error} set={set} logFolder={status?.log_folder ?? null} onRetry={start}
          onBack={() => { setPhase( { name: 'welcome', resumed: true, stopped: false } ); }} />
      );
      break;
    case 'engine':
      if ( engine.state === 'failed' || engine.state === 'exited' ) {
        body = (
          <section className="firstrun-failed" aria-labelledby="firstrun-engine-title">
            <h2 id="firstrun-engine-title">{t( 'firstrun.engine.failed' )}</h2>
            <p role="alert">{engine.state === 'failed' ? errorText( engine.error ) : t( 'error.ui.engine.exited' )}</p>
            <button type="button" className="primary" onClick={() => {
              restartEngine().catch( ( error: unknown ) => { log.error( `engine_restart failed: ${describeError( error )}` ); } );
            }}>{t( 'firstrun.engine.restart' )}</button>
          </section>
        );
      } else if ( engine.state !== 'ready' ) {
        body = <p className="settings-wait" role="status">{t( 'firstrun.engine.waiting' )}</p>;
      } else if ( answer === null ) {
        body = (
          <>
            <ModelLine model={model} kind="detector" onRetry={retry} />
            <ModelLine model={person} kind="person" onRetry={retryPerson} />
            <FirstRunHide onDone={onHide} />
          </>
        );
      } else {
        body = (
          <section className="firstrun-finishing" aria-labelledby="firstrun-finishing-title">
            <h2 id="firstrun-finishing-title">{t( 'firstrun.finishing.title' )}</h2>
            <ModelLine model={model} kind="detector" onRetry={retry} />
            <ModelLine model={person} kind="person" onRetry={retryPerson} />
            {finishError !== null && <p className="firstrun-error" role="alert">{errorText( finishError )}</p>}
          </section>
        );
      }
      break;
    case 'done':
      body = (
        <section className="firstrun-done" aria-labelledby="firstrun-done-title">
          <h2 id="firstrun-done-title">{t( 'firstrun.done.title' )}</h2>
          <p>{phase.hide === 'skipped' ? t( 'firstrun.done.hide_skipped' )
            : phase.hide === 'kept' ? t( 'firstrun.done.hide_kept' ) : t( 'firstrun.done.hide_chosen' )}</p>
          <p>{t( 'firstrun.done.freed', { size: formatBytes( phase.freed ) } )}</p>
          <button type="button" className="primary" onClick={onDone}>{t( 'firstrun.done.start' )}</button>
        </section>
      );
      break;
  }

  return (
    <div className="app firstrun">
      <header className="app-header">
        <h1>{t( 'firstrun.title' )}</h1>
      </header>
      <main className="app-main firstrun-main">{body}</main>
    </div>
  );
}
