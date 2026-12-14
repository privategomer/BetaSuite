"""
Thumbnails under the privacy rule: only a source's blurred thumbnail is
ever written; reveal decodes the clear frame in memory and writes
nothing; a censored output's thumbnail is stored like any other.

The proof that matters: after a real run (stub detector) and every kind
of thumbnail, every file under the test roots that is an image is read
back, and no image of a source is larger than the blurred size.
"""

import base64
import errno
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

import betautils_catalog as bu_catalog
import betautils_catalog_index as bu_index
import betautils_catalog_store as bu_store
import betautils_catalog_thumbs as bu_thumbs
import betautils_hash as bu_hash
import betautils_paths as bu_paths

import tests
from tests.test_betatv_end_to_end import BetaTvHarness, _build_clip, _ffmpeg_available

IMAGE_MAGIC = ( b'\x89PNG', b'\xff\xd8\xff', b'GIF8', b'BM', b'II*\x00', b'MM\x00*' )


def _is_image( path ):
    try:
        with open( path, 'rb' ) as handle:
            head = handle.read( 12 )
    except OSError:
        return False
    return head.startswith( IMAGE_MAGIC ) or ( head[:4] == b'RIFF' and head[8:12] == b'WEBP' )


def _size_of( path ):
    import cv2
    image = cv2.imread( path, cv2.IMREAD_UNCHANGED )
    return None if image is None else image.shape[:2]


class _Writes:
    """Every file this process opens for writing while active (an audit hook)."""

    _lock = threading.Lock()
    _active = None
    _installed = False

    @classmethod
    def install( cls ):
        if not cls._installed:
            sys.addaudithook( cls._hook )
            cls._installed = True

    @classmethod
    def _hook( cls, event, args ):
        active = cls._active
        if active is None:
            return
        if event == 'open' and len( args ) >= 2:
            path, mode = args[0], args[1]
            flags = args[2] if len( args ) > 2 else 0
            writing = ( isinstance( mode, str ) and any( letter in mode for letter in 'wax+' ) ) or (
                isinstance( flags, int ) and flags & ( os.O_WRONLY | os.O_RDWR | os.O_CREAT ) )
            # The null device (a child's stdin=DEVNULL) is not a file on disk.
            if writing and isinstance( path, ( str, bytes, os.PathLike ) ) and os.fsdecode( path ) != os.devnull:
                active['opened'].append( os.fsdecode( path ) )
        elif event in ( 'os.rename', 'os.replace' ):
            active['opened'].append( os.fsdecode( args[1] ) )
        elif event == 'subprocess.Popen':
            active['commands'].append( list( args[1] ) )

    def __enter__( self ):
        self.install()
        self.record = { 'opened': [], 'commands': [] }
        type( self )._active = self.record
        return self.record

    def __exit__( self, *_exc ):
        type( self )._active = None
        return False


@unittest.skipUnless( _ffmpeg_available(), "ffmpeg is needed to build the test clips" )
class TestThumbnails( unittest.TestCase ):
    def setUp( self ):
        self.root = tempfile.mkdtemp( prefix='catalog-thumbs-' )
        self.addCleanup( shutil.rmtree, self.root, ignore_errors=True )
        self.catalog = bu_catalog.Catalog( path=os.path.join( self.root, 'c.sqlite' ), seed_folders=[],
                                           thumbnails=False )
        self.addCleanup( self.catalog.store.close )
        self.clip = os.path.join( self.root, 'videos', 'clip.mp4' )
        _build_clip( self.clip, width=640, height=360 )
        self.digest = bu_hash.md5_for_file( self.clip, 16, use_memo=False )
        self.catalog.index.record_hash( self.clip, bu_index.Stat.of( os.stat( self.clip ) ), self.digest )
        self.addCleanup( bu_thumbs.forget, self.digest )

    def decode( self, answer ):
        import cv2
        import numpy
        data = base64.b64decode( answer['data'] )
        return cv2.imdecode( numpy.frombuffer( data, dtype=numpy.uint8 ), cv2.IMREAD_COLOR )

    def test_the_blurred_thumbnail_is_tiny_and_cached_in_the_cache_folder( self ):
        first = self.catalog.thumbnail( self.digest )
        self.assertEqual( ( first['mime'], first['cached'] ), ( 'image/png', False ) )
        self.assertLessEqual( max( first['width'], first['height'] ), bu_thumbs.BLUR_SIZE )
        path = bu_thumbs.blurred_path( self.digest )
        self.assertTrue( bu_index.is_within( path, bu_paths.kind_dir( 'cache' ) ) )
        self.assertLessEqual( max( _size_of( path ) ), bu_thumbs.BLUR_SIZE )
        again = self.catalog.thumbnail( self.digest )
        self.assertTrue( again['cached'] )
        self.assertEqual( again['data'], first['data'] )

    def test_the_blurred_thumbnail_keeps_no_detail( self ):
        import cv2
        image = self.decode( self.catalog.thumbnail( self.digest ) )
        clear = self.decode( self.catalog.thumbnail( self.digest, reveal=True ) )
        sharpness = lambda picture: cv2.Laplacian( cv2.cvtColor( picture, cv2.COLOR_BGR2GRAY ), cv2.CV_64F ).var()
        upscaled = cv2.resize( image, ( clear.shape[1], clear.shape[0] ), interpolation=cv2.INTER_LINEAR )
        self.assertLess( sharpness( upscaled ), sharpness( clear ) / 20 )

    def test_reveal_writes_nothing_and_ffmpeg_writes_to_a_pipe( self ):
        with _Writes() as record:
            answer = self.catalog.thumbnail( self.digest, reveal=True )
        self.assertEqual( record['opened'], [] )
        self.assertTrue( record['commands'] )
        for command in record['commands']:
            self.assertEqual( command[-1], 'pipe:1', command )
        self.assertEqual( answer['mime'], 'image/jpeg' )
        self.assertEqual( answer['width'], bu_thumbs.REVEAL_SIZE )
        self.assertFalse( answer['cached'] )
        self.assertFalse( os.path.exists( bu_thumbs.blurred_path( self.digest ) ), 'reveal does not even cache the blur' )

    def test_making_the_blurred_one_writes_only_the_blurred_file( self ):
        with _Writes() as record:
            self.catalog.thumbnail( self.digest )
        written = { os.path.normcase( os.path.abspath( path ) ) for path in record['opened'] }
        target = os.path.normcase( os.path.abspath( bu_thumbs.blurred_path( self.digest ) ) )
        self.assertEqual( { path for path in written if not path.startswith( target ) }, set() )

    def test_an_item_with_no_readable_file_is_missing( self ):
        os.remove( self.clip )
        self.catalog.index.mark( [ self.clip ], bu_index.MISSING )
        with self.assertRaises( bu_store.CatalogError ) as caught:
            self.catalog.thumbnail( self.digest )
        self.assertEqual( ( caught.exception.code, caught.exception.params ), ( 'catalog.missing', { 'item': self.digest } ) )

    def test_a_file_that_is_not_a_video_fails_as_not_video( self ):
        path = os.path.join( self.root, 'videos', 'notes.mp4' )
        with open( path, 'wb' ) as handle:
            handle.write( b'no frames here' * 100 )
        digest = bu_hash.md5_for_file( path, 16, use_memo=False )
        self.catalog.index.record_hash( path, bu_index.Stat.of( os.stat( path ) ), digest )
        with self.assertRaises( bu_store.CatalogError ) as caught:
            self.catalog.thumbnail( digest )
        self.assertEqual( caught.exception.params, { 'item': digest, 'reason': 'not_video' } )
        self.assertFalse( os.path.exists( bu_thumbs.blurred_path( digest ) ) )

    def test_forget_removes_the_blurred_thumbnail( self ):
        self.catalog.thumbnail( self.digest )
        self.catalog.forget( self.digest )
        self.assertFalse( os.path.exists( bu_thumbs.blurred_path( self.digest ) ) )


@unittest.skipUnless( _ffmpeg_available(), "ffmpeg is needed to build the test clips" )
class TestNewItemsGetTheirBlurredThumbnail( unittest.TestCase ):
    def test_the_scanner_makes_it_after_indexing_and_not_while_busy( self ):
        root = tempfile.mkdtemp( prefix='catalog-thumbs-scan-' )
        self.addCleanup( shutil.rmtree, root, ignore_errors=True )
        busy = [ True ]
        catalog = bu_catalog.Catalog( path=os.path.join( root, 'c.sqlite' ), seed_folders=[], settle=0.0,
                                      busy=lambda: busy[0],
                                      hasher=lambda path: bu_hash.md5_for_file( path, 16, use_memo=False ) )
        self.addCleanup( catalog.store.close )
        clip = os.path.join( root, 'videos', 'c.mp4' )
        _build_clip( clip )
        digest = bu_hash.md5_for_file( clip, 16, use_memo=False )
        self.addCleanup( bu_thumbs.forget, digest )
        catalog.add_folder( os.path.join( root, 'videos' ) )
        catalog.scanner.pass_now()
        catalog.scanner.hash_ready()
        self.assertEqual( catalog.list()['items'], [], 'nothing is hashed while busy' )
        busy[0] = False
        catalog.scanner.hash_ready()
        self.assertTrue( os.path.exists( bu_thumbs.blurred_path( digest ) ) )

    def test_a_thumbnail_a_run_held_back_is_made_once_idle( self ):
        root = tempfile.mkdtemp( prefix='catalog-thumbs-backlog-' )
        self.addCleanup( shutil.rmtree, root, ignore_errors=True )
        busy = [ False ]
        catalog = bu_catalog.Catalog( path=os.path.join( root, 'c.sqlite' ), seed_folders=[], settle=0.0,
                                      busy=lambda: busy[0],
                                      hasher=lambda path: bu_hash.md5_for_file( path, 16, use_memo=False ) )
        self.addCleanup( catalog.store.close )
        clip = os.path.join( root, 'videos', 'c.mp4' )
        _build_clip( clip )
        digest = bu_hash.md5_for_file( clip, 16, use_memo=False )
        self.addCleanup( bu_thumbs.forget, digest )
        catalog.add_folder( os.path.join( root, 'videos' ) )
        catalog.scanner.pass_now()
        real = catalog.scanner.on_indexed

        def run_starts_now( digests ):
            busy[0] = True       # a run starts just as the item is added
            real( digests )

        catalog.scanner.on_indexed = run_starts_now
        catalog.scanner.hash_ready()
        self.assertEqual( len( catalog.list()['items'] ), 1 )
        self.assertFalse( os.path.exists( bu_thumbs.blurred_path( digest ) ) )
        busy[0] = False
        real( set() )            # what the scanner's loop calls when idle
        self.assertTrue( os.path.exists( bu_thumbs.blurred_path( digest ) ) )


@unittest.skipUnless( _ffmpeg_available(), "ffmpeg is needed to build the test clips" )
class TestTheLogNeverHoldsTheImage( unittest.TestCase ):
    """The engine traces every message it sends; a thumbnail's image is left out."""

    def test_a_revealed_frame_is_answered_whole_and_logged_without_its_data( self ):
        import io
        import json
        import betautils_log as bu_log
        import betautils_serve as bu_serve
        from tests.test_serve_job import Wire
        root = tempfile.mkdtemp( prefix='catalog-thumbs-log-' )
        self.addCleanup( shutil.rmtree, root, ignore_errors=True )
        clip = os.path.join( root, 'videos', 'clip.mp4' )
        _build_clip( clip, width=640, height=360 )
        digest = bu_hash.md5_for_file( clip, 16, use_memo=False )
        self.addCleanup( bu_thumbs.forget, digest )
        log_path = os.path.join( root, 'engine.log' )
        logger = bu_log.tool_logger( 'test_thumbnail_trace', log_path=log_path, file_level='trace',
                                     console_level='error', console_stream=io.StringIO() )
        self.addCleanup( bu_log.close_logger, logger )
        wire = Wire()
        server = bu_serve.Server( io.BytesIO(), wire, logger )
        server.protocol = 1
        server.catalog_factory = lambda **kwargs: bu_catalog.Catalog(
            path=os.path.join( root, 'c.sqlite' ), seed_folders=[], thumbnails=False, **dict( kwargs, interval=0 ) )
        self.addCleanup( server.stop_catalog )
        bu_serve_catalog = __import__( 'betautils_serve_catalog' )
        bu_serve_catalog.catalog_for( server ).index.record_hash( clip, bu_index.Stat.of( os.stat( clip ) ), digest )
        answers = []
        for reveal in ( True, False ):
            request = json.dumps( { 'v': 1, 'kind': 'cmd', 'id': 'r%d'%( reveal ), 'name': 'catalog.thumbnail',
                                    'data': { 'item': digest, 'reveal': reveal } } ).encode()
            server.handle_line( request )
            answers.append( wire.wait_for( lambda m, i='r%d'%( reveal ): m.get( 'id' ) == i, 'thumbnail' ) )
        for handler in logger.handlers:
            handler.flush()
        with open( log_path, encoding='utf-8' ) as handle:
            text = handle.read()
        self.assertIn( 'send ', text, 'the trace is on' )
        for answer in answers:
            self.assertTrue( answer['ok'], answer )
            data = answer['data']['data']
            self.assertGreater( len( data ), 100 )
            self.assertNotIn( data[:64], text )
            self.assertIn( '<%d characters not logged>'%( len( data ), ), text )


class TestNoClearImageOfASourceIsWritten( BetaTvHarness ):
    """
    A real run, then every kind of thumbnail; then every file under the
    test roots (the OS folders, the run's tree) that is an image must be
    no larger than the blurred size, or a censored output's thumbnail.
    """

    def test_scan_every_file_after_a_run_and_thumbnails( self ):
        clip = os.path.join( self.uncensored, 'clip.mp4' )
        _build_clip( clip, width=640, height=360 )
        self.assertEqual( self.run_one(), 'processed' )
        catalog = bu_catalog.Catalog( path=os.path.join( self.tmpdir, 'catalog.sqlite' ), seed_folders=[],
                                      thumbnails=False )
        self.addCleanup( catalog.store.close )
        digest = bu_hash.md5_for_file( clip, 16, use_memo=False )
        self.addCleanup( bu_thumbs.forget, digest )
        catalog.index.record_hash( clip, bu_index.Stat.of( os.stat( clip ) ), digest )
        output = os.path.join( self.censored, self.outputs()[0] )
        catalog.index.add_output( digest, output, {
            'preview': False, 'detection_key': 'd', 'censor_key': 'c', 'encode_key': 'e' } )
        catalog.thumbnail( digest )
        catalog.thumbnail( digest, reveal=True )
        catalog.thumbnail( digest, of='output' )
        self.addCleanup( lambda: os.path.exists( bu_thumbs.output_path( output ) )
                         and os.remove( bu_thumbs.output_path( output ) ) )

        images, checked = [], 0
        for top in ( tests.TEST_OUTPUT_ROOT, self.tmpdir ):
            for folder, _dirs, names in os.walk( top ):
                for name in names:
                    path = os.path.join( folder, name )
                    checked += 1
                    if _is_image( path ):
                        images.append( path )
        self.assertGreater( checked, 5, 'the scan looked at the files of the run' )
        self.assertIn( os.path.normcase( bu_thumbs.blurred_path( digest ) ),
                       [ os.path.normcase( path ) for path in images ], 'the scan found the blurred thumbnail' )
        for path in images:
            if os.path.normcase( path ) == os.path.normcase( bu_thumbs.output_path( output ) ):
                continue   # a censored output's thumbnail, stored clear by design
            size = _size_of( path )
            self.assertIsNotNone( size, path )
            self.assertLessEqual( max( size ), bu_thumbs.BLUR_SIZE, 'a clear image was written: %s'%( path, ) )


def _windows_error( code ):
    error = PermissionError( errno.EACCES, 'simulated Windows error' )
    error.winerror = code
    return error


class TestAtomicCacheWrite( unittest.TestCase ):
    def setUp( self ):
        root = Path( self.enterContext( tempfile.TemporaryDirectory() ) )
        self.path = root / 'thumbnails' / 'item.png'
        self.path.parent.mkdir()
        self.replace = os.replace

    def test_overlapping_writers_each_publish_their_own_bytes( self ):
        publications = []

        def replace( candidate, target ):
            candidate = Path( candidate )
            self.assertEqual( candidate.parent, self.path.parent )
            self.assertFalse( self.path.exists() )
            publications.append( ( candidate, candidate.read_bytes() ) )
            if len( publications ) == 1:
                # Pause the first writer just before publication and run a second one.
                bu_thumbs._write_atomic( str( self.path ), b'second' )
                self.assertEqual( self.path.read_bytes(), b'second' )
                self.assertEqual( candidate.read_bytes(), b'first' )
            self.replace( candidate, target )

        with mock.patch( 'os.replace', side_effect=replace ):
            bu_thumbs._write_atomic( str( self.path ), b'first' )
        self.assertEqual( [ data for _, data in publications ], [ b'first', b'second' ] )
        self.assertNotEqual( publications[0][0], publications[1][0] )
        self.assertEqual( self.path.read_bytes(), b'first' )
        self.assertEqual( list( self.path.parent.iterdir() ), [ self.path ] )

    def test_reader_keeps_complete_old_data_until_windows_allows_replace( self ):
        self.path.write_bytes( b'old complete data' )
        with self.path.open( 'rb' ) as reader:
            def replace( candidate, target ):
                self.assertEqual( Path( candidate ).read_bytes(), b'new complete data' )
                if not reader.closed:
                    self.assertEqual( reader.read(), b'old complete data' )
                    raise _windows_error( 32 )
                self.replace( candidate, target )

            with mock.patch( 'os.replace', side_effect=replace ) as publish, \
                    mock.patch( 'time.sleep', side_effect=lambda _seconds: reader.close() ) as pause:
                bu_thumbs._write_atomic( str( self.path ), b'new complete data' )
            self.assertEqual( publish.call_count, 2 )
            pause.assert_called_once()

        self.assertEqual( self.path.read_bytes(), b'new complete data' )
        self.assertEqual( list( self.path.parent.iterdir() ), [ self.path ] )

    def test_persistent_windows_errors_preserve_the_destination_and_raise( self ):
        self.path.write_bytes( b'old complete data' )
        for code in ( 5, 32 ):
            with self.subTest( winerror=code ):
                error = _windows_error( code )
                failures = [ error ] * 5 + [ AssertionError( 'replacement exceeded its retry budget' ) ]
                with mock.patch( 'os.replace', side_effect=failures ) as publish, mock.patch( 'time.sleep' ) as pause:
                    with self.assertRaises( PermissionError ) as raised:
                        bu_thumbs._write_atomic( str( self.path ), b'new complete data' )
                self.assertIs( raised.exception, error )
                self.assertEqual( publish.call_count, 5 )
                delays = [ mock.call( seconds ) for seconds in ( 0.01, 0.02, 0.04, 0.08 ) ]
                self.assertEqual( pause.call_args_list, delays )
                self.assertEqual( self.path.read_bytes(), b'old complete data' )
                self.assertEqual( list( self.path.parent.iterdir() ), [ self.path ] )

    def test_other_replace_errors_propagate_without_retry_and_remove_the_temp( self ):
        for error in ( _windows_error( 19 ), PermissionError( errno.EACCES, 'access denied' ),
                       OSError( errno.ENOSPC, 'disk full' ) ):
            with self.subTest( error=repr( error ) ):
                with mock.patch( 'os.replace', side_effect=error ) as publish, mock.patch( 'time.sleep' ) as pause:
                    with self.assertRaises( OSError ) as raised:
                        bu_thumbs._write_atomic( str( self.path ), b'data' )
                self.assertIs( raised.exception, error )
                publish.assert_called_once()
                pause.assert_not_called()
                self.assertEqual( list( self.path.parent.iterdir() ), [] )

    def test_partial_write_is_cleaned_up_without_publishing( self ):
        self.path.write_bytes( b'old complete data' )
        real_fdopen = os.fdopen
        error = OSError( errno.ENOSPC, 'disk full' )

        def open_candidate( *args, **kwargs ):
            handle = real_fdopen( *args, **kwargs )
            real_write = handle.write

            def write( data ):
                real_write( data[:4] )
                raise error

            handle.write = write
            return handle

        with mock.patch( 'os.fdopen', side_effect=open_candidate ) as open_temp, \
                mock.patch( 'os.replace' ) as publish:
            with self.assertRaises( OSError ) as raised:
                bu_thumbs._write_atomic( str( self.path ), b'new complete data' )
        self.assertIs( raised.exception, error )
        open_temp.assert_called_once()
        publish.assert_not_called()
        self.assertEqual( self.path.read_bytes(), b'old complete data' )
        self.assertEqual( list( self.path.parent.iterdir() ), [ self.path ] )

    def test_cleanup_error_is_reported_without_masking_the_replace_error( self ):
        error = OSError( errno.ENOSPC, 'disk full' )
        with mock.patch( 'os.replace', side_effect=error ), \
                mock.patch( 'os.remove', side_effect=PermissionError( 'temporary file locked' ) ):
            with self.assertRaises( OSError ) as raised:
                bu_thumbs._write_atomic( str( self.path ), b'data' )
        self.assertIs( raised.exception, error )
        self.assertIn( 'temporary file locked', raised.exception.__notes__[0] )

    def test_strip_publishes_the_image_and_then_the_layout_after_sharing_errors( self ):
        import cv2
        import numpy
        import betautils_catalog_strip as bu_strip
        source = self.path.parent.parent / 'source.mp4'
        source.touch()
        cache = source.parent / 'strips'
        facts = { 'width': 160, 'height': 90, 'duration': 2.0 }
        frames = [ ( 0.0, numpy.zeros( ( 90, 160, 3 ), dtype=numpy.uint8 ) ) ]
        attempts = []

        def replace( candidate, target ):
            target = Path( target )
            attempts.append( target.suffix )
            if attempts.count( target.suffix ) == 1:
                self.assertIsNone( bu_strip.read( key ) )
                raise _windows_error( 5 )
            self.replace( candidate, target )

        with mock.patch.object( bu_strip, 'folder', return_value=str( cache ) ), \
                mock.patch.object( bu_strip, 'decode', return_value=frames ), \
                mock.patch( 'os.replace', side_effect=replace ), mock.patch( 'time.sleep' ):
            key = bu_strip.key_for( str( source ), bu_strip.KEYFRAMES, True )
            layout = bu_strip.build( str( source ), bu_strip.KEYFRAMES, True, facts )
            self.assertEqual( layout, bu_strip.read( key ) )
        self.assertEqual( attempts, [ '.jpg', '.jpg', '.json', '.json' ] )
        self.assertEqual( layout['frames'], [ 0.0 ] )
        self.assertTrue( layout['blurred'] )
        self.assertEqual( cv2.imread( layout['image'] ).shape[:2], ( 14, 24 ) )
        self.assertEqual( sorted( path.suffix for path in cache.iterdir() ), [ '.jpg', '.json' ] )

    @unittest.skipUnless( os.name == 'nt', 'requires Windows file sharing' )
    def test_windows_replacement_retries_while_the_destination_is_open( self ):
        self.path.write_bytes( b'old complete data' )
        with self.path.open( 'rb' ) as reader:
            with self.assertRaises( PermissionError ) as raised:
                other = self.path.with_suffix( '.tmp' )
                other.write_bytes( b'candidate' )
                self.replace( other, self.path )
            self.assertIn( raised.exception.winerror, ( 5, 32 ) )
            other.unlink()
            with mock.patch( 'time.sleep', side_effect=lambda _seconds: reader.close() ) as pause:
                bu_thumbs._write_atomic( str( self.path ), b'new complete data' )
            pause.assert_called_once()
        self.assertEqual( self.path.read_bytes(), b'new complete data' )
        self.assertEqual( list( self.path.parent.iterdir() ), [ self.path ] )


if __name__ == '__main__':
    unittest.main()
