"""Exercise the source setup guide's folder, verification and migration examples."""

import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest


REPO = Path( __file__ ).resolve().parents[1]
GUIDE = ( REPO / 'SETUP.md' ).read_text( encoding='utf-8' )


def section( heading ):
    match = re.search( rf'(?m)^#+ {re.escape( heading )}$', GUIDE )
    assert match is not None, f'Missing setup guide heading: {heading}'
    return re.split( r'(?m)^#+ ', GUIDE[match.end():], maxsplit=1 )[0]


def example( heading, stem ):
    blocks = re.findall( r'```[^\n]*\n(.*?)```', section( heading ), re.S )
    line, = [ line for block in blocks for line in block.splitlines() if line.startswith( f'python {stem}' ) ]
    return shlex.split( line, comments=True )[1:]


class TestSetupGuide( unittest.TestCase ):

    def setUp( self ):
        temporary = tempfile.TemporaryDirectory( prefix='source setup ' )
        self.addCleanup( temporary.cleanup )
        self.root = Path( temporary.name ).resolve()
        self.checkout = self.root / 'checkout'
        self.checkout.mkdir()
        # The legacy config is written beside its code. Use a fixture checkout for that write.
        copies = ( 'betautils_local.py', 'tools/lib/where.py', 'tools/setup/local_config.py',
                   'tools/setup/migrate_1x.py' )
        for name in copies:
            target = self.checkout / name
            target.parent.mkdir( parents=True, exist_ok=True )
            shutil.copyfile( REPO / name, target )
        self.legacy = self.root / 'legacy tree'
        self.legacy.mkdir()
        self.env = { key: value for key, value in os.environ.items() if not key.startswith( 'BETASUITE_' ) }
        self.env.update( HOME=str( self.root ), LOCALAPPDATA=str( self.root / 'Local App Data' ),
                         USERPROFILE=str( self.root ), PYTHONPATH=str( REPO ), PYTHONDONTWRITEBYTECODE='1',
                         PATH=os.pathsep.join( ( str( Path( sys.executable ).parent ), self.env['PATH'] ) ) )
        for kind in ( 'CONFIG', 'DATA', 'CACHE', 'STATE', 'RUNTIME' ):
            self.env[f'XDG_{kind}_HOME' if kind != 'RUNTIME' else 'XDG_RUNTIME_DIR'] = str( self.root / kind.lower() )
        if sys.platform == 'win32':
            app = self.root / 'Local App Data' / 'BetaSuite'
            self.config, self.data, self.state, self.media = ( app / kind for kind in ( 'config', 'data', 'state', 'library' ) )
        elif sys.platform == 'darwin':
            app = self.root / 'Library' / 'Application Support' / 'BetaSuite'
            self.config, self.data, self.state, self.media = ( app / kind for kind in ( 'config', 'data', 'state', 'library.noindex' ) )
        else:
            self.config = self.root / 'config' / 'betasuite'
            self.data = self.root / 'data' / 'betasuite' / 'data'
            self.state = self.root / 'state' / 'betasuite'
            self.media = self.root / 'data' / 'betasuite' / 'library'

    def run_command( self, command, env ):
        result = subprocess.run( command, cwd=self.checkout, env=env, capture_output=True, text=True, timeout=30 )
        self.assertEqual( result.returncode, 0, result.stdout + result.stderr )
        return result.stdout

    def test_manual_folder_recipe_follows_the_effective_layout( self ):
        language = 'powershell' if sys.platform == 'win32' else 'bash'
        script, = re.findall( rf'```{language}\n(.*?)```', section( '5. Folders' ), re.S )
        command = ( [ 'powershell', '-NoProfile', '-Command', script ] if language == 'powershell'
                    else [ 'bash', '-eu', '-c', script ] )
        for use_legacy in ( False, True ):
            with self.subTest( legacy=use_legacy ):
                env = dict( self.env )
                if use_legacy:
                    env['BETASUITE_DATA_ROOT'] = str( self.legacy )
                    data = inputs = self.legacy / 'resources'
                    state = self.legacy / 'output'
                else:
                    data, inputs, state = self.data, self.media, self.state
                self.run_command( command, env )
                for path in ( data / 'model', data / 'stickers' / 'breasts', data / 'stickers' / 'vulva',
                              inputs / 'uncensored_vids', inputs / 'uncensored_pics', inputs / 'source', state / 'logs' ):
                    self.assertTrue( path.is_dir(), path )
        self.assertFalse( ( self.root / 'resources' ).exists() )
        self.assertFalse( ( self.root / 'output' ).exists() )

    def test_quick_preview_paths_and_config_write_follow_both_layouts( self ):
        media = example( 'After the script', 'tools/lib/where.py resources/uncensored_vids' )
        paths = example( 'Verifying an install', 'tools/lib/where.py config' )
        init = example( '7. Your local config', 'tools/setup/local_config.py init' )
        show = example( '7. Your local config', 'tools/setup/local_config.py show' )
        check = example( 'Verifying an install', 'tools/setup/local_config.py check' )
        for use_legacy in ( False, True ):
            with self.subTest( legacy=use_legacy ):
                env = dict( self.env )
                if use_legacy:
                    env['BETASUITE_DATA_ROOT'] = str( self.legacy )
                    inputs, outputs, config = self.legacy / 'resources', self.legacy / 'output', self.checkout
                    settings_kind, models = inputs, inputs / 'model'
                else:
                    inputs = outputs = self.media
                    config = self.config
                    settings_kind, models = self.config, self.data / 'model'
                videos, results = inputs / 'uncensored_vids', outputs / 'censored_vids'
                self.assertEqual( [ str( path ) for path in ( videos, results ) ],
                                  self.run_command( [ sys.executable, *media ], env ).splitlines() )
                self.assertEqual( [ str( path ) for path in ( settings_kind, models, videos, results ) ],
                                  self.run_command( [ sys.executable, *paths ], env ).splitlines() )
                self.run_command( [ sys.executable, *init ], env )
                active = config / 'betaconfig_local.py'
                self.assertTrue( active.is_file() )
                self.assertIn( f'local config: {active} (present)', self.run_command( [ sys.executable, *show ], env ) )
                self.run_command( [ sys.executable, *check ], env )

    def test_migration_example_previews_then_copies_without_moving_originals( self ):
        arguments = example( 'Copy a BetaSuite 1.x installation', 'tools/setup/migrate_1x.py' )
        old_config = self.root / 'betaconfig_local.py'
        old_config.write_text( 'gpu_enabled = 0\n', encoding='utf-8' )
        source = self.legacy / 'resources' / 'uncensored_vids' / 'sample.mp4'
        source.parent.mkdir( parents=True )
        source.write_bytes( b'synthetic sample' )
        result = self.legacy / 'output' / 'censored_vids' / 'result.mp4'
        result.parent.mkdir( parents=True )
        result.write_bytes( b'synthetic result' )
        paths = { 'PATH_TO_1X_TREE': str( self.legacy ), 'PATH_TO_OLD_CONFIG': str( old_config ) }
        command = [ sys.executable, *[ paths.get( part, part ) for part in arguments ] ]
        copied = self.config / old_config.name
        self.run_command( command, self.env )
        self.assertFalse( copied.exists() )
        command.remove( '--dry-run' )
        self.run_command( [ *command, '--yes' ], self.env )
        self.assertTrue( copied.is_file(), 'Migration did not copy the selected settings file' )
        self.assertEqual( copied.read_bytes(), old_config.read_bytes() )
        copied.write_text( 'gpu_enabled = 1\n', encoding='utf-8' )
        self.run_command( [ *command, '--yes' ], self.env )
        self.assertEqual( copied.read_text( encoding='utf-8' ), 'gpu_enabled = 1\n' )
        self.assertEqual( old_config.read_text( encoding='utf-8' ), 'gpu_enabled = 0\n' )
        self.assertEqual( source.read_bytes(), b'synthetic sample' )
        self.assertEqual( result.read_bytes(), b'synthetic result' )
        self.assertFalse( ( self.media / 'uncensored_vids' / source.name ).exists() )
        self.assertFalse( ( self.media / 'censored_vids' / result.name ).exists() )
