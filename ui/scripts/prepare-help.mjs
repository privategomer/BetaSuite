import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const repo = fileURLToPath( new URL( '../../', import.meta.url ) );
const python = process.env.PYTHON_BIN || ( process.platform === 'win32' ? 'python' : 'python3' );
const result = spawnSync( python, [
  'tools/maintenance/generate_settings_reference.py', '--check',
  '--bundle', 'ui/build/help-bundle.json', '--log-file', 'ui/build/prepare-help.log',
], {
  cwd: repo,
  env: { ...process.env, BETASUITE_LOCAL_CONFIG: 'off' },
  stdio: 'inherit',
} );
if ( result.error ) {
  console.error( `Could not run ${python}. Install Python or set PYTHON_BIN to its executable. ${result.error.message}` );
}
process.exitCode = result.status ?? 1;
