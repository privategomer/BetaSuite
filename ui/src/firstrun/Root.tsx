// The first run's screens until it finishes, then the app.
import { useState } from 'react';
import { App } from '../App';
import type { StartupInfo } from '../shell';
import { FirstRun } from './FirstRun';

export function Root( { startup }: { startup: StartupInfo | null } ) {
  const [ setup, setSetup ] = useState( startup?.first_run === true );
  if ( setup ) {
    return <FirstRun onDone={() => { setSetup( false ); }} />;
  }
  return <App startup={startup} />;
}
