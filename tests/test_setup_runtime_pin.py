"""
assets/setup/runtime.json: the pins the desktop app's first run installs
(a uv release per platform, the Python version, the package sets). The
shell reads it (ui/src-tauri/src/setup); these checks keep a hand edit
from shipping a pin the shell would reject or a URL that names another
version than the one pinned. No network.
"""

import json
import os
import re
import unittest

REPO = os.path.dirname( os.path.dirname( os.path.abspath( __file__ ) ) )
PIN_PATH = os.path.join( REPO, 'assets', 'setup', 'runtime.json' )
PLATFORMS = { 'linux-x86_64', 'linux-aarch64', 'windows-x86_64' }
UV_RELEASES = 'https://github.com/astral-sh/uv/releases/download/'


def _pin():
    with open( PIN_PATH, encoding='utf-8' ) as handle:
        return json.load( handle )


class TestRuntimePin( unittest.TestCase ):

    def setUp( self ):
        self.pin = _pin()

    def test_format( self ):
        self.assertEqual( self.pin['format'], 1 )
        self.assertEqual( set( self.pin ), { 'format', 'uv', 'python', 'packages', 'sizes_measured_on' } )

    def test_uv_files_name_the_pinned_version( self ):
        version = self.pin['uv']['version']
        self.assertRegex( version, r'^\d+\.\d+\.\d+$' )
        files = self.pin['uv']['files']
        self.assertEqual( set( files ), PLATFORMS )
        for platform, row in files.items():
            self.assertEqual( set( row ), { 'name', 'url', 'size', 'sha256' }, platform )
            self.assertEqual( row['url'], UV_RELEASES + version + '/' + row['name'], platform )
            self.assertRegex( row['sha256'], r'^[0-9a-f]{64}$', platform )
            self.assertIsInstance( row['size'], int, platform )
            self.assertGreater( row['size'], 0, platform )
            archive = '.zip' if platform.startswith( 'windows' ) else '.tar.gz'
            self.assertTrue( row['name'].endswith( archive ), platform )
        hashes = [ row['sha256'] for row in files.values() ]
        self.assertEqual( len( hashes ), len( set( hashes ) ), "one archive pinned for two platforms" )

    def test_python_is_the_engine_version_and_cpython( self ):
        python = self.pin['python']
        with open( os.path.join( REPO, '.python-version' ), encoding='utf-8' ) as handle:
            engine_version = handle.read().strip()
        self.assertRegex( python['version'], r'^\d+\.\d+\.\d+$' )
        self.assertTrue( python['version'].startswith( engine_version + '.' ), python['version'] )
        # Asked for as cpython so uv never picks another implementation of
        # the same version (PyPy, GraalPy).
        self.assertEqual( python['request'], 'cpython-' + python['version'] )

    def test_package_sets_name_requirement_files_in_the_repo( self ):
        packages = self.pin['packages']
        self.assertEqual( set( packages ), { 'cpu', 'gpu' } )
        for name, row in packages.items():
            self.assertEqual( set( row ), { 'requirements', 'download_bytes', 'disk_bytes' }, name )
            self.assertTrue( os.path.isfile( os.path.join( REPO, row['requirements'] ) ), name )
            self.assertGreater( row['download_bytes'], 0, name )
            self.assertGreater( row['disk_bytes'], row['download_bytes'], name )
        self.assertGreater( packages['gpu']['download_bytes'], packages['cpu']['download_bytes'] )

    def test_sizes_cite_their_stack_not_a_date( self ):
        text = self.pin['sizes_measured_on']
        self.assertIn( 'x86_64', text )
        self.assertIsNone( re.search( r'\b20\d\d-\d\d', text ) )


if __name__ == '__main__':
    unittest.main()
