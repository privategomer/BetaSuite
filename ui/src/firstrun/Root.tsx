// The first run's screens until it finishes, then the app.
import { useState } from 'react';
import { App } from '../App';
import { useEngineStatus } from '../engine/status';
import { t } from '../i18n/format';
import type { StartupInfo } from '../shell';
import { FirstRun } from './FirstRun';

export function Root( { startup }: { startup: StartupInfo | null } ) {
  const [ setup, setSetup ] = useState( startup?.first_run === true );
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
      {setup ? <FirstRun onDone={() => { setSetup( false ); }} /> : <App startup={startup} />}
    </>
  );
}
