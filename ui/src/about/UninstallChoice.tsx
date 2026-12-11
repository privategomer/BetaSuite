import { invoke } from '@tauri-apps/api/core';
import { useCallback, useEffect, useState } from 'react';
import { t } from '../i18n/format';
import { describeError, log } from '../log';

export function UninstallChoice() {
  const [ armed, setArmed ] = useState( false );
  const [ busy, setBusy ] = useState( true );
  const [ failed, setFailed ] = useState( false );
  const readChoice = useCallback( ( action: 'status' | 'stage' | 'keep' ) => {
    void invoke<boolean>( 'uninstall_choice', { action } ).then( setArmed, ( error: unknown ) => {
      log.warn( `App data choice failed: ${describeError( error )}` );
      setFailed( true );
    } ).finally( () => { setBusy( false ); } );
  }, [] );

  useEffect( () => {
    readChoice( 'status' );
  }, [ readChoice ] );

  function choose( action: 'stage' | 'keep' ) {
    setBusy( true );
    setFailed( false );
    readChoice( action );
  }

  return (
    <section className="about-notice" aria-labelledby="uninstall-title">
      <h3 id="uninstall-title">{t( 'uninstall.title' )}</h3>
      <p>{t( 'uninstall.scope' )}</p>
      <button type="button" disabled={busy} onClick={() => { choose( 'stage' ); }}>
        {t( 'uninstall.remove' )}
      </button>
      {armed && (
        <button type="button" disabled={busy} onClick={() => { choose( 'keep' ); }}>
          {t( 'uninstall.keep' )}
        </button>
      )}
      {failed && <p role="alert">{t( 'uninstall.failed' )}</p>}
      {armed && <p role="status">{t( 'uninstall.armed' )}</p>}
    </section>
  );
}
