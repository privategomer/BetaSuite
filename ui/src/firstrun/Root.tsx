// The first run's screens until it finishes, then the app.
import { useCallback, useEffect, useState } from 'react';
import { App } from '../App';
import { useEngineStatus } from '../engine/status';
import { msgKey, t } from '../i18n/format';
import { uiReady, type Regeneration, type StartupInfo } from '../shell';
import { FirstRun } from './FirstRun';
import { Upgrade } from './Upgrade';

const SEEN = 'betasuite.upgrade.seen';

function unseen( result: Regeneration | null ): Regeneration | null {
  try {
    return result?.bundle === localStorage.getItem( SEEN ) ? null : result;
  } catch {
    return result;
  }
}

function RegenerationNotice( { result, onDone }: { result: Regeneration; onDone: () => void } ) {
  useEffect( () => { void uiReady( t( 'app.window_title' ) ); }, [] );
  return (
    <div className="app firstrun">
      <header className="app-header"><h1>{t( 'upgrade.regeneration.title' )}</h1></header>
      <main className="app-main firstrun-main">
        <p role="status">{t( msgKey( 'upgrade.regeneration.', result.outcome ) )}</p>
        <p>{t( 'upgrade.regeneration.retained' )}</p>
        <button type="button" className="primary" onClick={() => {
          try {
            localStorage.setItem( SEEN, result.bundle );
          } catch {
            // An unavailable webview store only affects repeat display.
          }
          onDone();
        }}>{t( 'upgrade.regeneration.continue' )}</button>
      </main>
    </div>
  );
}

export function Root( { startup }: { startup: StartupInfo | null } ) {
  const [ setup, setSetup ] = useState( startup?.first_run === true );
  const [ upgrade, setUpgrade ] = useState( startup?.upgrade_recovery_log ?? null );
  const [ regeneration, setRegeneration ] = useState( () => unseen( startup?.regeneration ?? null ) );
  const upgradeDone = useCallback( ( result: Regeneration | null ) => {
    setRegeneration( unseen( result ) );
    setUpgrade( null );
  }, [] );
  const engine = useEngineStatus();
  const engineFolder = engine.state === 'exited' || engine.state === 'failed' ? engine.crash_report_folder : null;
  const shellFolder = startup?.shell_crash_folder ?? null;
  return (
    <>
      <div className="crash-notices" role="status">
        {shellFolder !== null && (
          <p>{t( 'status.shell.unclean' )} {t( 'status.crash_report.folder', { folder: shellFolder } )}</p>
        )}
        {engineFolder != null && (
          <p>{t( 'status.engine.exited' )} {t( 'status.crash_report.folder', { folder: engineFolder } )}</p>
        )}
      </div>
      {upgrade !== null
        ? <Upgrade recoveryLog={upgrade} onDone={upgradeDone} />
        : regeneration !== null
          ? <RegenerationNotice result={regeneration} onDone={() => { setRegeneration( null ); }} />
          : setup ? <FirstRun onDone={() => { setSetup( false ); }} /> : <App startup={startup} />}
    </>
  );
}
