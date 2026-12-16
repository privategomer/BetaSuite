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
import { isEngineError, restartEngine, type EngineError } from '../engine/client';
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
  type PackageSet, type Probe, type SetupResult, type SetupStatus, type StepName,
} from './api';

type Phase =
  | { readonly name: 'loading' }
  | { readonly name: 'status-failed'; readonly error: EngineError }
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

function commandError( error: unknown ): EngineError {
  // Some platform exceptions carry a code too. Only IPC errors have protocol parameters.
  return typeof error === 'object' && error !== null && 'params' in error
    && typeof error.params === 'object' && error.params !== null && isEngineError( error ) ? error : NO_ERROR;
}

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
  readonly previous: PackageSet | null;
  readonly resumed: boolean;
  readonly stopped: boolean;
  readonly onStart: ( set: PackageSet ) => void;
}

function Choice( { previous, resumed, stopped, onStart }: ChoiceProps ) {
  const [ probe, setProbe ] = useState<Probe | null>( null );
  const [ probeFailed, setProbeFailed ] = useState( false );
  const [ selection, setSelection ] = useState<PackageSet | null>( previous );
  useEffect( () => {
    let live = true;
    setupProbe().then(
      ( found ) => { if ( live ) { setProbe( found ); } },
      ( error: unknown ) => {
        log.error( `setup_probe failed: ${describeError( error )}` );
        if ( live ) { setProbeFailed( true ); }
      },
    );
    return () => { live = false; };
  }, [] );

  if ( probe === null && !probeFailed ) {
    return <p className="settings-wait" role="status">{t( 'firstrun.hardware.checking' )}</p>;
  }
  if ( probe !== null && !probe.platform_supported ) {
    return <p className="firstrun-error" role="alert">{t( 'firstrun.hardware.unsupported', { platform: probe.platform } )}</p>;
  }
  const gpu = probe?.gpu ?? null;
  const gpuEnabled = gpu?.supported === true;
  const requested = selection ?? probe?.recommended ?? 'cpu';
  const set = gpuEnabled ? requested : 'cpu';
  const pin = ( which: PackageSet ) => probe?.packages?.[ which ] ?? null;
  const detail = ( which: PackageSet ) => {
    const sizes = pin( which );
    return sizes === null ? '' : t( 'firstrun.hardware.sizes', {
      download: formatBytes( sizes.download_bytes ), disk: formatBytes( sizes.disk_bytes ),
    } );
  };
  const gpuNote = probeFailed ? t( 'firstrun.hardware.probe_failed' )
    : gpu === null ? t( 'firstrun.hardware.no_gpu' )
      : gpu.supported ? t( 'firstrun.hardware.gpu_found', { name: gpu.name } )
        : t( 'firstrun.hardware.gpu_old_driver', { name: gpu.name, driver: gpu.driver } );
  const chosen = pin( set );
  const free = probe === null ? null : Math.min(
    probe.free_bytes.runtime ?? Number.POSITIVE_INFINITY, probe.free_bytes.cache ?? Number.POSITIVE_INFINITY );
  const short = chosen !== null && free !== null && Number.isFinite( free ) && free < chosen.disk_bytes
    ? { free, needed: chosen.disk_bytes } : null;
  const option = ( which: PackageSet, enabled: boolean ) => (
    <label className={`firstrun-option${set === which ? ' selected' : ''}`}>
      <input type="radio" name="package-set" value={which} checked={set === which} disabled={!enabled}
        onChange={() => { setSelection( which ); }} />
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
        {option( 'gpu', gpuEnabled )}
        {option( 'cpu', true )}
      </fieldset>
      {short !== null && (
        <p className="firstrun-error" role="alert">
          {t( 'firstrun.hardware.space_low', { free: formatBytes( short.free ), needed: formatBytes( short.needed ) } )}
        </p>
      )}
      <button type="button" className="primary" onClick={() => {
        if ( requested !== set ) {
          log.info( `first run: using ${set} instead of ${requested}, ${probeFailed ? 'hardware check failed' : 'no supported GPU'}` );
        }
        onStart( set );
      }}>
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
  readonly logFolder: string | null;
  readonly showDetails: boolean;
  readonly onRetry?: () => void;
  readonly onUseCpu?: () => void;
  readonly onBack: () => void;
}

function Failed( { error, logFolder, showDetails, onRetry, onUseCpu, onBack }: FailedProps ) {
  return (
    <section className="firstrun-failed" aria-labelledby="firstrun-failed-title">
      <h2 id="firstrun-failed-title">{t( 'firstrun.failed.title' )}</h2>
      <p role="alert">{errorText( error )}</p>
      <p>{t( 'firstrun.failed.code', { code: error.code } )}</p>
      {showDetails && <pre className="firstrun-details">{JSON.stringify( { code: error.code, params: error.params } )}</pre>}
      {logFolder !== null && <p className="firstrun-note">{t( 'firstrun.failed.log', { folder: logFolder } )}</p>}
      <div className="firstrun-actions">
        {onRetry !== undefined && (
          <button type="button" className="primary" onClick={onRetry}>{t( 'firstrun.failed.retry' )}</button>
        )}
        {onUseCpu !== undefined && (
          <button type="button" onClick={onUseCpu}>{t( 'firstrun.failed.use_cpu' )}</button>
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
  | { readonly state: 'unconfirmed'; readonly id: string }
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
      fail( null, commandError( error ) );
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
function usePersonModel( start: boolean ): { person: ModelState; retry: () => void; recheck: () => void } {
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
        setPerson( ( current ) => current.state === 'ready' || current.state === 'unconfirmed'
          ? current : { state: 'failed', id: null, error: commandError( error ) } );
      }
    } );
    return () => { session.live = false; };
  }, [ start, attempt ] );
  // The worker can still report downloading just after the installed event.
  // Confirm the file with a status read, and let the user repeat just that read.
  const workingId = person.state === 'working' ? person.id : null;
  const checkId = start && workingId !== null && !events.active.has( workingId ) && !events.failures.has( workingId )
    ? workingId : null;
  useEffect( () => {
    if ( checkId === null ) {
      return undefined;
    }
    const session = { live: true };
    const confirm = ( installed: boolean ) => {
      if ( session.live ) { setPerson( { state: installed ? 'ready' : 'unconfirmed', id: checkId } ); }
    };
    listModels().then(
      ( list ) => {
        const row = list.models.find( ( candidate ) => candidate.id === checkId );
        log.debug( `first run: person model confirmation for ${checkId}: ${row?.state ?? 'unknown'}` );
        confirm( row?.state === 'installed' );
      },
      ( error: unknown ) => {
        log.warn( `first run: models.list confirmation failed: ${describeError( error )}` );
        confirm( false );
      },
    );
    return () => { session.live = false; };
  }, [ checkId ] );
  const retry = useCallback( () => {
    setPerson( { state: 'idle' } );
    setAttempt( ( count ) => count + 1 );
  }, [] );
  const recheck = () => {
    setPerson( ( current ) => current.state === 'unconfirmed' ? { state: 'working', id: current.id } : current );
  };
  return { person, retry, recheck };
}

interface ModelLineProps {
  readonly model: ModelState;
  readonly kind: 'detector' | 'person';
  readonly onRetry: () => void;
  readonly onRecheck?: () => void;
}

function ModelLine( { model, kind, onRetry, onRecheck }: ModelLineProps ) {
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
      ) : model.state === 'unconfirmed' ? (
        <>
          <span className="firstrun-error">{t( 'firstrun.person.unconfirmed' )}</span>
          <button type="button" onClick={onRecheck}>{t( 'firstrun.person.recheck' )}</button>
        </>
      ) : model.state === 'ready' ? (
        <span>{person ? t( 'firstrun.person.ready', { name: modelName( model.id ) } ) : t( 'firstrun.model.ready', { name: modelName( model.id ) } )}</span>
      ) : id === null ? (
        <span>{person ? t( 'firstrun.person.waiting' ) : t( 'firstrun.model.checking' )}</span>
      ) : person && !events.active.has( id ) ? (
        <span>{t( 'firstrun.person.checking' )}</span>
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

function resultPhase( event: SetupResult ): Phase {
  if ( event.ok ) {
    return { name: 'engine' };
  }
  return 'stopped' in event ? { name: 'welcome', resumed: true, stopped: true }
    : { name: 'failed', error: event.error };
}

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
  const latestSetupResult = useRef<SetupResult | null>( null );
  const lookupStatus = phase.name === 'loading';
  const engine = useEngineStatus();
  const engineReady = phase.name === 'engine' && engine.state === 'ready';
  // A first run redone after an update keeps every setting and asks nothing.
  const keep = status?.completed_before === true;
  const { model, retry } = useFirstModel( engineReady, keep );
  const { person, retry: retryPerson, recheck } = usePersonModel( engineReady && ( model.state === 'ready' || model.state === 'none' ) );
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
    if ( !lookupStatus ) {
      return undefined;
    }
    let live = true;
    setupStatus().then( ( found ) => {
      if ( !live ) { return; }
      log.info( `first run: venv ready ${String( found.venv_ready )}, set ${found.package_set ?? 'none'}, running ${String( found.running )}` );
      setStatus( found );
      setSet( found.package_set );
      // A runner can finish while its status snapshot is in flight.
      if ( latestSetupResult.current !== null ) {
        setPhase( resultPhase( latestSetupResult.current ) );
      } else if ( found.running ) {
        setStartedAt( Date.now() );
        setPhase( { name: 'installing' } );
      } else if ( found.venv_ready ) {
        setPhase( { name: 'engine' } );
      } else {
        setPhase( { name: 'welcome', resumed: found.package_set !== null, stopped: false } );
      }
    }, ( error: unknown ) => {
      log.error( `setup_status failed: ${describeError( error )}` );
      if ( live ) { setPhase( { name: 'status-failed', error: commandError( error ) } ); }
    } );
    return () => { live = false; };
  }, [ lookupStatus ] );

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
      latestSetupResult.current = event;
      setCancelling( false );
      if ( event.ok ) {
        log.info( 'first run: setup steps done; starting the engine' );
      } else if ( 'error' in event ) {
        log.warn( `first run: setup failed with ${event.error.code}` );
      }
      setPhase( ( current ) => current.name === 'installing' ? resultPhase( event ) : current );
    } );
    return () => {
      for ( const unlisten of [ progress, result ] ) {
        unlisten.then( ( stop ) => { stop(); }, () => undefined );
      }
    };
  }, [] );

  const start = ( chosen: PackageSet ) => {
    log.info( `first run: starting setup with the ${chosen} package set` );
    latestSetupResult.current = null;
    setSet( chosen );
    setStates( new Map() );
    setBytes( null );
    setStartedAt( Date.now() );
    setPhase( { name: 'installing' } );
    setupStart( chosen ).catch( ( error: unknown ) => {
      log.error( `setup_start failed: ${describeError( error )}` );
      setPhase( ( current ) => current.name === 'installing' ? { name: 'failed', error: commandError( error ) } : current );
    } );
  };
  const cancel = () => {
    setCancelling( true );
    setupCancel().catch( ( error: unknown ) => { log.error( `setup_cancel failed: ${describeError( error )}` ); } );
  };

  // Both answers in: the model and what to hide. Then the cache goes.
  const finish = useCallback( () => {
    const personDone = person.state === 'ready' || person.state === 'none';
    const modelDone = model.state === 'ready' || model.state === 'none';
    if ( !engineReady || answer === null || !modelDone || !personDone || finishing.current ) {
      return;
    }
    finishing.current = true;
    setFinishError( null );
    setupFinish( model.state === 'ready' ? model.id : 'custom', answer ).then(
      ( freed ) => {
        log.info( `first run finished; ${String( freed )} bytes of downloads deleted` );
        setPhase( { name: 'done', freed, hide: answer } );
      },
      ( error: unknown ) => {
        log.error( `setup_finish failed: ${describeError( error )}` );
        finishing.current = false;
        setFinishError( commandError( error ) );
      },
    );
  }, [ engineReady, answer, model, person ] );
  useEffect( () => {
    if ( finishError === null ) { finish(); }
  }, [ finish, finishError ] );
  const onHide = useCallback( ( answer: FirstRunAnswer ) => { setHide( answer ); }, [] );
  const readStatus = () => { setPhase( { name: 'loading' } ); };

  let body;
  switch ( phase.name ) {
    case 'loading':
      body = <p className="settings-wait" role="status">{t( 'firstrun.loading' )}</p>;
      break;
    case 'welcome':
      body = (
        <>
          {!phase.resumed && (
            <section className="firstrun-welcome" aria-labelledby="firstrun-welcome-title">
              <h2 id="firstrun-welcome-title">{t( 'firstrun.welcome.title' )}</h2>
              <p>{keep ? t( 'firstrun.welcome.update' ) : t( 'firstrun.welcome.text' )}</p>
            </section>
          )}
          <Choice previous={set} resumed={phase.resumed} stopped={phase.stopped} onStart={start} />
        </>
      );
      break;
    case 'status-failed':
      body = <Failed error={phase.error} logFolder={null} showDetails={false} onRetry={readStatus} onBack={readStatus} />;
      break;
    case 'installing':
      body = <Steps states={states} bytes={bytes} elapsed={elapsed} onCancel={cancel} cancelling={cancelling} />;
      break;
    case 'failed':
      body = (
        <Failed error={phase.error} logFolder={status?.log_folder ?? null} showDetails
          onRetry={set === null ? undefined : () => { start( set ); }}
          onUseCpu={set === 'gpu' && phase.error.params[ 'step' ] === 'packages' ? () => { start( 'cpu' ); } : undefined}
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
            <ModelLine model={person} kind="person" onRetry={retryPerson} onRecheck={recheck} />
            <FirstRunHide onDone={onHide} />
          </>
        );
      } else {
        body = (
          <section className="firstrun-finishing" aria-labelledby="firstrun-finishing-title">
            <h2 id="firstrun-finishing-title">{t( 'firstrun.finishing.title' )}</h2>
            <ModelLine model={model} kind="detector" onRetry={retry} />
            <ModelLine model={person} kind="person" onRetry={retryPerson} onRecheck={recheck} />
            {finishError !== null && (
              <>
                <p className="firstrun-error" role="alert">{errorText( finishError )}</p>
                <button type="button" className="primary" onClick={finish}>{t( 'firstrun.failed.retry' )}</button>
              </>
            )}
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
      {/* eslint-disable-next-line jsx-a11y-x/no-noninteractive-tabindex -- WebKit needs a tab stop for keyboard scrolling */}
      <main className="app-main firstrun-setup" tabIndex={0}>{body}</main>
    </div>
  );
}
