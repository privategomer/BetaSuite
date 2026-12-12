"""Retention at the engine entry points and through their existing readers."""

import errno
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import betaconfig
import betautils_history as history
import betautils_log as bu_log
import betautils_perf as perf
import betautils_retention as retention
from betautils_runlock import _try_lock
from tests.test_failure_durability import FillingDisk
from tests.test_serve import Engine
from tools.analysis import summarize_run, summarize_tune_sweep
from tools.bench import betabench
from tools.tuning import batch_ab_test


CAP = 10 * 1024 * 1024


def segments( path ):
    return [ path.with_name( f'{path.name}.2' ), path.with_name( f'{path.name}.1' ), path ]


class TestRetention( unittest.TestCase ):

    def setUp( self ):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup( scratch.cleanup )
        self.root = Path( scratch.name )
        self.stats = self.root / 'stats.jsonl'
        self.log = self.root / 'engine.log'
        bu_log.reset_logger_for_tests()
        self.addCleanup( bu_log.reset_logger_for_tests )
        config = mock.patch.multiple( betaconfig, stats_enabled=True, logging_enabled=True,
                                      stats_path=str( self.stats ), log_path=str( self.log ),
                                      console_level='error', log_level='info' )
        config.start()
        self.addCleanup( config.stop )

    def assert_caps( self, path ):
        archives = [ file for file in path.parent.glob( path.name + '.*' )
                     if file.name[len( path.name ) + 1:].isdigit() ]
        sizes = [ file.stat().st_size for file in [ path, *archives ] ]
        self.assertEqual( len( sizes ), 3 )
        self.assertTrue( all( 0 < size <= CAP for size in sizes ), sizes )
        self.assertLessEqual( sum( sizes ), 30 * 1024 * 1024 )

    def test_cli_normalizes_existing_log_and_rotates_before_overflow( self ):
        for path in segments( self.log ):
            path.write_bytes( b'x' * CAP + b'\nlegacy\n' )
        unrelated = self.root / 'engine.log.saved'
        unrelated.write_bytes( b'unrelated' )
        logger = bu_log.get_logger()
        self.assert_caps( self.log )
        self.assertEqual( self.log.read_bytes(), b'legacy\n' )
        for i in range( 4 ):
            logger.info( 'row-%d %s', i, 'é' * ( CAP // 3 ) )
            self.assert_caps( self.log )
        for i, path in enumerate( segments( self.log ), 1 ):
            self.assertIn( f'row-{i} '.encode(), path.read_bytes() )
        self.assertEqual( unrelated.read_bytes(), b'unrelated' )

    def test_serve_startup_and_writes_use_retention( self ):
        for path in segments( self.log ):
            path.write_bytes( b'x' * CAP + b'\nlegacy\n' )
        driver = '''
import sys
import betautils_serve as serve
def flood(server, data):
    for index in range(4):
        server._logger.info('serve-row-%d %s', index, 'x' * (6 * 1024 * 1024))
    return {}
serve.register('test.flood', flood)
raise SystemExit(serve.run(log_path=sys.argv[1], console_level='error'))
'''
        engine = Engine( [ sys.executable, '-c', driver, str( self.log ) ], str( self.log ) )
        self.addCleanup( engine.close )
        hello = { 'protocol': [ 1 ], 'client': { 'name': 'tests', 'version': '0' } }
        self.assertTrue( engine.request( 'hello', hello )['ok'] )
        self.assert_caps( self.log )
        self.assertTrue( engine.request( 'test.flood' )['ok'] )
        self.assertTrue( engine.request( 'shutdown' )['ok'] )
        self.assertEqual( engine.wait(), 0 )
        self.assert_caps( self.log )
        for i, path in enumerate( segments( self.log ), 1 ):
            self.assertIn( f'serve-row-{i} '.encode(), path.read_bytes() )

    def test_success_and_failure_caps_and_bounded_diagnostic( self ):
        for path, append in ( ( self.stats, bu_log.write_stats ),
                              ( Path( bu_log.failures_path_for( self.stats ) ), bu_log.write_failure ) ):
            with self.subTest( stream=path.name ):
                for i in range( 5 ):
                    append( { 'file': str( i ), 'timestamp': i, 'note': 'x' * ( 6 * 1024 * 1024 ) } )
                self.assert_caps( path )
                with mock.patch.object( bu_log, 'get_logger' ) as logger:
                    append( { 'file': 'oversized', 'note': 'x' * CAP } )
                message, name = logger.return_value.warning.call_args.args
                self.assertIn( 'dropped: exceeds 10 MiB', message )
                self.assertIn( name, ( 'stats record', 'failure record' ) )
                self.assert_caps( path )
                rows, skipped = summarize_run.load_rows( path )
                self.assertEqual( [ row['file'] for row in rows ], [ '2', '3', '4' ] )
                self.assertEqual( skipped, 0 )
        index = perf.Index.open( str( self.root / 'perf.sqlite' ), import_empty=False )
        self.addCleanup( index.close )
        self.assertEqual( index.rebuild( self.stats ), ( 3, 3 ) )
        self.assertEqual( index.db.execute( 'SELECT at FROM runs ORDER BY rowid' ).fetchall(),
                          [ ( 2, ), ( 3, ), ( 4, ) ] )

    def test_stats_startup_keeps_newest_complete_legacy_rows( self ):
        for path in ( self.stats, Path( bu_log.failures_path_for( self.stats ) ) ):
            oldest, previous, active = segments( path )
            oldest.write_bytes( b'{"file":"oldest","pad":"' + b'x' * CAP + b'"}\n{"file":"kept"}\n' )
            previous.write_bytes( b'{"file":"unterminated but complete"}' )
            active.write_bytes( b'{"file":"latest"}\n{"file":"torn' )
            sibling = path.with_suffix( '.saved' )
            sibling.write_bytes( b'untouched' )
            bu_log.prepare_stats( mock.Mock() )
            self.assertEqual( [ item['file'] for item in summarize_run.load_rows( path )[0] ],
                              [ 'kept', 'unterminated but complete', 'latest' ] )
            self.assertEqual( [ file.read_bytes()[-1:] for file in segments( path ) ], [ b'\n' ] * 3 )
            self.assertEqual( sibling.read_bytes(), b'untouched' )

    def test_readers_and_rebuild_agree_on_retained_rows( self ):
        rates = [ 10, 30, 20 ]
        expected = []
        for i, ( path, rate ) in enumerate( zip( segments( self.stats ), rates ) ):
            row = { 'file': f'clip-{i}', 'timestamp': i, 'video_width': 1920, 'video_height': 1080,
                    'encode_seconds': 1, 'render_frames_written': rate, 'picture_sizes': [ 640 ],
                    'video_censor_fps': 4, 'nn_batch_size': 8, 'detection_seconds': 2, 'total_seconds': 3 }
            path.write_text( json.dumps( row ) + '\n', encoding='utf-8' )
            expected.append( row )
        self.assertEqual( summarize_run.load_rows( self.stats ), ( expected, 0 ) )
        self.assertEqual( batch_ab_test.load_stats_rows( self.stats ), expected )
        self.assertEqual( betabench.real_render_fps( 1920, 1080 ), ( 20, 3 ) )
        args = [ 'summarize_tune_sweep', '--stats-path', str( self.stats ) ]
        with mock.patch.object( sys, 'argv', args ), mock.patch.object( sys, 'stdout', new_callable=io.StringIO ) as out:
            summarize_tune_sweep.main()
        self.assertEqual( out.getvalue().splitlines()[2].split( '|' )[1].split(), [ '3', '2.00', '1.00' ] )
        index = perf.Index.open( str( self.root / 'perf.sqlite' ), stats_path=self.stats )
        self.addCleanup( index.close )
        self.assertEqual( index.rebuild( self.stats ), ( 3, 3 ) )
        self.assertEqual( index.import_stats( self.stats ), ( 0, 3 ) )
        self.assertEqual( index.db.execute( 'SELECT at, frames_written FROM runs ORDER BY rowid' ).fetchall(),
                          list( enumerate( rates ) ) )

    def test_partial_disk_full_after_rotation_recovers_with_reserve( self ):
        with mock.patch.object( retention, 'FILE_BYTES', 256 ):
            for what, path, log in (
                ( 'log', self.log, bu_log.get_logger().info ),
                ( 'failure record', Path( bu_log.failures_path_for( self.stats ) ),
                  lambda message: bu_log.write_failure( { 'file': message } ) ),
            ):
                with self.subTest( stream=what ):
                    first, second = 'first-' + 'x' * 130, 'second-' + 'y' * 130
                    log( first )
                    self.assertTrue( bu_log.ensure_reserve( size=4096 ) )
                    filling = FillingDisk( room=3 )
                    real_release = bu_log.release_reserve

                    def release():
                        filling.free()
                        return real_release()

                    write_patch = ( mock.patch.object( bu_log.os, 'write', filling ) if what == 'log'
                                    else mock.patch.object( bu_log, '_write', filling ) )
                    with write_patch, \
                            mock.patch.object( bu_log, 'release_reserve', release ):
                        log( second )
                    self.assertIn( first, segments( path )[1].read_text( encoding='utf-8' ) )
                    contents = path.read_text( encoding='utf-8' )
                    self.assertEqual( contents.count( second ), 1 )
                    self.assertTrue( contents.endswith( '\n' ) )
                    if what == 'failure record':
                        self.assertEqual( json.loads( contents )['file'], second )
                    else:
                        self.assertRegex( contents, r'^\d{4}-\d{2}-\d{2} ' )
                    self.assertFalse( Path( bu_log.reserve_path() ).exists() )

    def test_full_disk_during_legacy_repair_keeps_original_for_retry( self ):
        data = b'{"file":"kept"}\n{"file":"torn'
        self.stats.write_bytes( data )
        logger = mock.Mock()
        self.assertTrue( bu_log.ensure_reserve( size=4096 ) )
        replace = os.replace

        def fail_once( old, new ):
            if Path( new ) == self.stats and Path( bu_log.reserve_path() ).exists():
                raise OSError( errno.ENOSPC, 'full' )
            return replace( old, new )

        with mock.patch.object( retention.os, 'replace', side_effect=fail_once ), \
                mock.patch.object( bu_log, 'release_reserve', return_value=False ):
            bu_log.prepare_stats( logger )
        self.assertEqual( self.stats.read_bytes(), data )
        self.assertEqual( list( self.root.glob( '.retention-*' ) ), [] )
        logger.warning.assert_called_once()
        with mock.patch.object( retention.os, 'replace', side_effect=fail_once ):
            bu_log.prepare_stats( logger )
        self.assertEqual( self.stats.read_bytes(), b'{"file":"kept"}\n' )

    def test_shared_writes_use_os_lock_and_clear_keeps_it( self ):
        driver = '''
import os, sys
import betaconfig
import betautils_log as log
betaconfig.log_path = sys.argv[1]
betaconfig.console_level = 'error'
logger = log.get_logger()
real_write = os.write
def write(fd, data):
    print('locked', flush=True)
    sys.stdin.readline()
    return real_write(fd, data)
os.write = write
logger.info('child row')
'''
        with subprocess.Popen( [ sys.executable, '-c', driver, str( self.log ) ],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True ) as proc:
            try:
                self.assertEqual( proc.stdout.readline().strip(), 'locked' )
                lock_path = self.root / retention.LOCK_NAME
                fd = os.open( lock_path, os.O_RDWR )
                try:
                    inode = os.fstat( fd ).st_ino
                    self.assertFalse( _try_lock( fd ), 'a different process owns the writer lock' )
                finally:
                    os.close( fd )
                proc.communicate( '\n', timeout=15 )
            finally:
                if proc.poll() is None:
                    proc.kill()
        self.assertEqual( proc.returncode, 0 )
        bu_log.get_logger().info( 'parent row' )
        self.assertIn( 'child row', self.log.read_text( encoding='utf-8' ) )
        kinds = [ history.Kind( 'logs', paths=[ history._Logs( self.root ) ] ) ]
        cleared, = history.clear( kinds, [ 'logs' ], permanent=True )
        self.assertEqual( cleared['files'], 1 )
        self.assertEqual( lock_path.stat().st_ino, inode )
        self.assertEqual( self.log.read_bytes(), b'' )

    def test_two_processes_rotate_and_append_complete_stats_rows( self ):
        driver = '''
import os, sys
import betaconfig
import betautils_log as log
import betautils_retention as retention
betaconfig.stats_path = sys.argv[1]
retention.FILE_BYTES = 4096
log._write = lambda fd, data: os.write(fd, data[:41])
print('ready', flush=True)
sys.stdin.readline()
for index in range(18):
    log.write_stats({'file': f'{sys.argv[2]}-{index}', 'note': 'x' * 220, 'timestamp': index})
'''
        processes = [
            subprocess.Popen( [ sys.executable, '-c', driver, str( self.stats ), str( worker ) ],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True )
            for worker in range( 2 )
        ]
        try:
            for proc in processes:
                self.assertEqual( proc.stdout.readline().strip(), 'ready' )
            for proc in processes:
                proc.stdin.write( '\n' )
                proc.stdin.flush()
            for proc in processes:
                self.assertEqual( proc.wait( timeout=30 ), 0 )
        finally:
            for proc in processes:
                if proc.poll() is None:
                    proc.kill()
                proc.communicate( timeout=15 )
        self.assertTrue( all( 0 < path.stat().st_size <= 4096 for path in segments( self.stats ) ) )
        rows, skipped = summarize_run.load_rows( self.stats )
        self.assertEqual( skipped, 0 )
        self.assertCountEqual( [ row['file'] for row in rows ],
                               [ f'{worker}-{index}' for worker in range( 2 ) for index in range( 18 ) ] )

    def test_clear_holds_the_same_lock_during_stats_and_log_changes( self ):
        for kind, path in ( ( 'logs', self.log ), ( 'stats', self.stats ) ):
            with self.subTest( kind=kind ):
                folder = self.root / kind
                folder.mkdir()
                active = folder / path.name
                active.write_bytes( b'trace\n' )
                lock_path = folder / retention.LOCK_NAME
                with retention.directory_lock( folder ):
                    inode = lock_path.stat().st_ino

                def discard( selected ):
                    fd = os.open( lock_path, os.O_RDWR )
                    try:
                        self.assertFalse( _try_lock( fd ) )
                    finally:
                        os.close( fd )
                    os.unlink( selected )

                paths = [ history._Logs( str( folder ) ) if kind == 'logs' else str( folder ) ]
                cleared, = history.clear( [ history.Kind( kind, paths=paths ) ], [ kind ], trash=discard )
                self.assertEqual( cleared['files'], 1 )
                self.assertEqual( lock_path.stat().st_ino, inode )

    def test_exact_fit_including_newline_stays_in_the_active_file( self ):
        with mock.patch.object( retention, 'FILE_BYTES', 128 ):
            row = { 'file': 'clip', 'timestamp': 0, 'note': '' }
            row_size = len( json.dumps( row ).encode() ) + 1
            row['note'] = 'x' * ( 64 - row_size )
            bu_log.write_stats( row )
            bu_log.write_stats( row )
            self.assertEqual( self.stats.stat().st_size, 128 )
            self.assertFalse( segments( self.stats )[1].exists() )
            bu_log.write_stats( row )
            self.assertEqual( self.stats.stat().st_size, 64 )
            self.assertEqual( segments( self.stats )[1].stat().st_size, 128 )
