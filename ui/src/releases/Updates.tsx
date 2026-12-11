import { invoke } from '@tauri-apps/api/core';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useEngineStatus } from '../engine/status';
import { msgKey, t } from '../i18n/format';
import { formatBytes } from '../library/names';
import { describeError, log } from '../log';

interface Asset {
  name: string;
  size: number;
  sha256: string | null;
}

interface Offer {
  version: string;
  notes: string;
  asset: Asset;
  impact: {
    runtime: string | null;
    models: string | null;
    extra_download_bytes: number | null;
    extra_disk_bytes: number | null;
  };
}

interface Check {
  package: 'nsis' | 'deb' | 'rpm';
  offered: Offer | null;
  previous: Asset | null;
}

export function useReleaseUpdates( native: boolean ) {
  const engine = useEngineStatus();
  const [ result, setResult ] = useState<Check | null>( null );
  const [ status, setStatus ] = useState<'idle' | 'checking' | 'unavailable' | 'current'>( 'idle' );
  const [ dialog, setDialog ] = useState<'offer' | 'stage' | null>( null );
  const active = useRef( false );
  const launched = useRef( false );
  const check = useCallback( async ( launch: boolean ) => {
    if ( active.current ) {
      return;
    }
    active.current = true;
    setStatus( 'checking' );
    try {
      const found = await invoke<Check | null>( 'check_releases', { launch } );
      setResult( found );
      if ( found?.offered != null ) {
        setDialog( ( current ) => current ?? 'offer' );
      }
      setStatus( !launch && found?.offered == null ? 'current' : 'idle' );
    } catch ( error ) {
      log.warn( `Release check failed: ${describeError( error )}` );
      setStatus( launch ? 'idle' : 'unavailable' );
    } finally {
      active.current = false;
    }
  }, [] );

  useEffect( () => {
    if ( native && engine.state === 'ready' && !launched.current ) {
      launched.current = true;
      void check( true );
    }
  }, [ native, engine.state, check ] );

  return { result, status, dialog, setDialog, check };
}

type UpdatesState = ReturnType<typeof useReleaseUpdates>;

export function UpdateActions( { updates }: { updates: UpdatesState } ) {
  return (
    <section aria-labelledby="updates-title">
      <h3 id="updates-title">{t( 'updates.title' )}</h3>
      <p>{t( 'updates.check_scope' )}</p>
      <button type="button" disabled={updates.status === 'checking'} onClick={() => { void updates.check( false ); }}>
        {updates.status === 'unavailable' ? t( 'updates.retry' ) : t( 'updates.check' )}
      </button>
      {updates.result?.offered != null && (
        <button type="button" onClick={() => { updates.setDialog( 'offer' ); }}>{t( 'updates.review' )}</button>
      )}
      <button type="button" onClick={() => { updates.setDialog( 'stage' ); }}>{t( 'updates.stage' )}</button>
      {updates.status !== 'idle' && <p role="status">{t( msgKey( 'updates.status.', updates.status ) )}</p>}
    </section>
  );
}

function bytes( value: number | null ): string {
  return value === null ? t( 'updates.unknown' ) : formatBytes( value );
}

export function UpdateDialog( { updates, installed }: { updates: UpdatesState; installed: string } ) {
  const dialog = useRef<HTMLDialogElement>( null );
  const [ digest, setDigest ] = useState( '' );
  const [ busy, setBusy ] = useState( false );
  const [ staged, setStaged ] = useState( false );
  const [ failed, setFailed ] = useState( false );
  const result = updates.result;
  const offer = result?.offered;
  const mode = updates.dialog;
  const published = result?.previous?.sha256 ?? null;

  useEffect( () => {
    const element = dialog.current;
    if ( mode !== null && element !== null && !element.open ) {
      element.showModal();
    }
  }, [ mode ] );

  const action = async ( run: () => Promise<void> ) => {
    setFailed( false );
    setBusy( true );
    try {
      await run();
    } catch ( failure ) {
      log.warn( `Release action failed: ${describeError( failure )}` );
      setFailed( true );
    } finally {
      setBusy( false );
    }
  };

  const open = ( previous: boolean ) => {
    void action( async () => { await invoke( 'open_release', { previous } ); } );
  };

  if ( mode === null ) {
    return null;
  }
  return (
    <dialog ref={dialog} className="unsaved-dialog update-dialog" aria-labelledby="release-dialog-title"
      onCancel={( event ) => {
        event.preventDefault();
        if ( !busy ) {
          setFailed( false );
          updates.setDialog( null );
        }
      }}>
      <h2 id="release-dialog-title">{mode === 'offer' ? t( 'updates.preview' ) : t( 'updates.stage' )}</h2>
      {mode === 'offer' && offer != null && result != null ? (
        <>
          <p>{t( 'updates.versions', { installed, offered: offer.version } )}</p>
          <p>{t( 'updates.artifact', {
            package: t( msgKey( 'updates.package.', result.package ) ), size: formatBytes( offer.asset.size ),
            file: offer.asset.name,
          } )}</p>
          <p>{t( 'updates.artifact_hash', { digest: offer.asset.sha256 ?? t( 'updates.unknown' ) } )}</p>
          <details open>
            <summary>{t( 'updates.notes' )}</summary>
            <pre>{offer.notes || t( 'updates.unknown' )}</pre>
          </details>
          <p>{t( 'updates.runtime', { change: offer.impact.runtime || t( 'updates.unknown' ) } )}</p>
          <p>{t( 'updates.models', { change: offer.impact.models || t( 'updates.unknown' ) } )}</p>
          <p>{t( 'updates.extra_download', { size: bytes( offer.impact.extra_download_bytes ) } )}</p>
          <p>{t( 'updates.extra_disk', { size: bytes( offer.impact.extra_disk_bytes ) } )}</p>
          <p>{t( 'updates.retained' )}</p>
          <p>{t( 'updates.restart' )}</p>
          <p>{t( 'updates.separate_consent' )}</p>
          <button type="button" disabled={busy} onClick={() => { setFailed( false ); updates.setDialog( 'stage' ); }}>
            {t( 'updates.stage' )}
          </button>
          <button type="button" disabled={busy} onClick={() => { open( false ); }}>{t( 'updates.instructions' )}</button>
        </>
      ) : (
        <>
          <p>{t( 'updates.stage_how', { installed } )}</p>
          <p>{t( 'updates.offline' )}</p>
          <p>{t( 'updates.separate_consent' )}</p>
          <button type="button" disabled={busy} onClick={() => { open( true ); }}>{t( 'updates.previous_instructions' )}</button>
          {published === null ? (
            <label className="update-checksum">
              {t( 'updates.published_hash' )}
              <input value={digest} maxLength={64} spellCheck={false} onChange={( event ) => { setDigest( event.currentTarget.value ); }} />
            </label>
          ) : <p>{t( 'updates.verified_against', { name: result?.previous?.name ?? '' } )} <code>{published}</code></p>}
          <button type="button" disabled={busy || ( published === null && !/^[a-f0-9]{64}$/iu.test( digest.trim() ) )}
            onClick={() => {
              void action( async () => {
                const done = await invoke<boolean>( 'stage_previous', {
                  title: t( 'updates.pick_previous' ), filter: t( 'updates.native_package' ), sha256: digest.trim(),
                } );
                if ( done ) {
                  setStaged( true );
                }
              } );
            }}>{t( 'updates.pick_previous' )}</button>
          {staged && <p role="status">{t( 'updates.staged' )}</p>}
          {offer != null && (
            <button type="button" disabled={busy} onClick={() => { setFailed( false ); updates.setDialog( 'offer' ); }}>{t( 'updates.review' )}</button>
          )}
        </>
      )}
      {failed && <p role="alert">{t( 'updates.action_failed' )}</p>}
      <button type="button" disabled={busy} onClick={() => { setFailed( false ); updates.setDialog( null ); }}>
        {t( 'upgrade.later' )}
      </button>
    </dialog>
  );
}
