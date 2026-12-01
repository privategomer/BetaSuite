"""
test_photo_jobs.py - photos through the job runner, as the app and
betastare both run them (betautils_photo, betautils_job).

What each test prevents:
  - a photo in a job sent down the video pipeline, or its output not
    named in the job's events
  - the app and the command line writing different bytes for one photo
  - a photo's run record without the catalog's file hash, its output and
    keys, or with a timing a video estimate would read
  - a photo with a photo's name that is not one going unreported, a bad
    photo stopping the queue, a full disk not stopping the job
  - an interrupted write left looking like a finished output
  - photos placed outside the picture folders, and betastare running
    files that are not photos
"""

import os
import random
from unittest import mock

import cv2
import numpy as np

import betaconst
import betautils_estimate as bu_estimate
import betautils_hash as bu_hash
import betautils_job as bu_job
import betautils_photo as bu_photo
import betautils_run_record as bu_run_record

from tests.test_betatv_end_to_end import _build_clip
from tests.test_job_runner import JobHarness


def _photo( path, seed=3, height=90, width=120 ):
    image = np.random.RandomState( seed ).randint( 0, 256, ( height, width, 3 ), dtype=np.uint8 )
    cv2.imwrite( path, image )
    return image


class _Records:
    """A run record sink that keeps every record."""

    required = True

    def __init__( self ):
        self.runs = []

    def record( self, run ):
        self.runs.append( run )


class PhotoHarness( JobHarness ):

    def setUp( self ):
        super().setUp()
        self._saved_pictures = ( betaconst.picture_path_uncensored, betaconst.picture_path_censored )
        betaconst.picture_path_uncensored = os.path.join( self.tmpdir, 'uncensored_pics' ) + os.sep
        betaconst.picture_path_censored = os.path.join( self.tmpdir, 'censored_pics' ) + os.sep

    def tearDown( self ):
        betaconst.picture_path_uncensored, betaconst.picture_path_censored = self._saved_pictures
        super().tearDown()

    def photo_outputs( self ):
        return sorted( name for name in os.listdir( self.censored ) if not name.endswith( '.mp4' ) )


class TestPhotosInAJob( PhotoHarness ):

    def test_a_photo_and_a_video_run_in_one_job_each_by_its_own_pipeline( self ):
        _build_clip( os.path.join( self.uncensored, 'a.mp4' ) )
        _photo( os.path.join( self.uncensored, 'b.png' ) )
        self.assertEqual( self.runner.run( self.job( 'a.mp4', 'b.png' ) ), bu_job.COMPLETED )
        self.assertEqual( self.recorder.names(), [
            'state:running',
            'file0:started', 'decision0:structure.profile', 'file0:processed',
            'file1:started', 'file1:processed',
            'state:completed' ] )
        photo_output = self.recorder.of( 'job.file' )[-1]['output']
        self.assertEqual( os.path.basename( photo_output ), self.photo_outputs()[0] )
        self.assertTrue( photo_output.endswith( '.png' ) )
        self.assertIsNotNone( cv2.imread( photo_output ) )

    def test_a_second_run_skips_the_photo_and_names_its_output( self ):
        _photo( os.path.join( self.uncensored, 'b.jpg' ) )
        self.runner.run( self.job( 'b.jpg' ) )
        self.recorder.events.clear()
        self.runner.run( self.job( 'b.jpg' ) )
        self.assertEqual( self.recorder.names(), [
            'state:running', 'file0:started', 'decision0:output.present', 'file0:skipped', 'state:completed' ] )
        self.assertEqual( os.path.basename( self.recorder.of( 'job.file' )[-1]['output'] ), self.photo_outputs()[0] )

    def test_the_app_writes_the_same_photo_the_command_line_does( self ):
        import betastare
        _photo( os.path.join( self.uncensored, 'b.png' ) )
        cli_out = os.path.join( self.tmpdir, 'cli' )
        os.makedirs( cli_out )
        # A weighted look picks at random, the same way on both paths once seeded alike.
        random.seed( 11 )
        betastare._process_one_file( self.uncensored, 'b.png', cli_out, 1, 1, None, self.logger )
        random.seed( 11 )
        self.runner.run( self.job( 'b.png' ) )
        ( cli_name, ), ( app_name, ) = os.listdir( cli_out ), self.photo_outputs()
        self.assertEqual( cli_name, app_name )
        with open( os.path.join( cli_out, cli_name ), 'rb' ) as cli, \
             open( os.path.join( self.censored, app_name ), 'rb' ) as app:
            self.assertEqual( cli.read(), app.read() )

    def test_a_file_named_like_a_photo_that_is_not_one_is_skipped_and_says_why( self ):
        with open( os.path.join( self.uncensored, 'fake.jpg' ), 'w' ) as handle:
            handle.write( 'not a photo' )
        self.runner.run( self.job( 'fake.jpg' ) )
        self.assertEqual( self.recorder.names(), [
            'state:running', 'file0:started', 'decision0:source.not_photo', 'file0:skipped', 'state:completed' ] )
        self.assertNotIn( 'output', self.recorder.of( 'job.file' )[-1] )

    def test_a_bad_photo_is_reported_and_the_queue_goes_on( self ):
        for name in ( 'a.png', 'b.png', 'c.png' ):
            _photo( os.path.join( self.uncensored, name ), seed=len( name ) + ord( name[0] ) )
        real = bu_photo.render

        def fail_b( image, *args ):
            fail_b.calls += 1
            if fail_b.calls == 2:
                raise RuntimeError( 'a bad photo' )
            return real( image, *args )
        fail_b.calls = 0
        with mock.patch.object( bu_photo, 'render', fail_b ):
            state = self.runner.run( self.job( 'a.png', 'b.png', 'c.png' ) )
        self.assertEqual( state, bu_job.COMPLETED )
        self.assertEqual( self.recorder.names(), [
            'state:running', 'file0:started', 'file0:processed',
            'file1:started', 'error1:file.failed', 'file1:failed',
            'file2:started', 'file2:processed', 'state:completed' ] )
        self.assertEqual( len( self.photo_outputs() ), 2 )

    def test_a_full_disk_stops_the_job_with_its_code( self ):
        for name in ( 'a.png', 'b.png' ):
            _photo( os.path.join( self.uncensored, name ), seed=ord( name[0] ) )

        def full( *args, **kwargs ):
            raise OSError( 28, 'No space left on device' )

        with mock.patch.object( bu_photo, '_write', full ):
            state = self.runner.run( self.job( 'a.png', 'b.png' ) )
        self.assertEqual( state, bu_job.STOPPED )
        self.assertEqual( self.recorder.names(), [
            'state:running', 'file0:started', 'file0:failed', 'error0:disk.full', 'state:stopped' ] )

    def test_an_interrupted_write_leaves_no_output_that_looks_finished( self ):
        _photo( os.path.join( self.uncensored, 'a.png' ) )
        real = os.replace

        def lost_power( source, target ):
            if '.partial' in os.path.basename( source ):
                raise OSError( 5, 'I/O error' )
            return real( source, target )
        with mock.patch.object( bu_photo.os, 'replace', side_effect=lost_power ) as replace:
            self.runner.run( self.job( 'a.png' ) )
        self.assertTrue( any( '.partial' in os.path.basename( call.args[0] ) for call in replace.call_args_list ),
                         "the output is written under a temporary name first" )
        self.assertEqual( [ name for name in self.photo_outputs() if '.partial' not in name ], [] )
        self.assertEqual( self.recorder.names()[-2:], [ 'file0:failed', 'state:completed' ] )


class TestPhotoRunRecord( PhotoHarness ):

    def setUp( self ):
        super().setUp()
        self.records = _Records()
        self.runner = bu_job.Runner( self.logger, emit=self.recorder,
                                     recorder=bu_run_record.RunRecorder( [ self.records ] ) )

    def test_a_processed_photo_records_its_file_hash_output_keys_and_a_photo_timing( self ):
        path = os.path.join( self.uncensored, 'b.png' )
        image = _photo( path )
        self.runner.run( self.job( 'b.png' ) )
        ( run, ) = self.records.runs
        self.assertEqual( ( run.outcome, run.reason ), ( 'processed', None ) )
        self.assertEqual( run.hash, bu_hash.md5_for_file( path, 16 ) )
        self.assertEqual( os.path.basename( run.output ), self.photo_outputs()[0] )
        self.assertIn( bu_photo.pixel_hash( image ), os.path.basename( run.output ) )
        self.assertTrue( run.keys['detection'] and run.keys['censor'] )
        self.assertIsNone( run.keys['encode'] )
        self.assertFalse( run.preview )
        timing = run.timing
        self.assertEqual( timing['kind'], bu_photo.KIND )
        self.assertEqual( ( timing['sampled_frames'], timing['rendered_frames'] ), ( 1, 1 ) )
        self.assertEqual( ( timing['width'], timing['height'] ), ( 120, 90 ) )
        self.assertEqual( timing['detect_cache'], bu_estimate.FRESH )

    def test_a_photo_whose_detections_are_cached_says_so_in_its_timing( self ):
        _photo( os.path.join( self.uncensored, 'b.png' ) )
        self.runner.run( self.job( 'b.png' ) )
        os.remove( self.records.runs[0].output )
        self.runner.run( self.job( 'b.png' ) )
        self.assertEqual( [ run.timing['detect_cache'] for run in self.records.runs ],
                          [ bu_estimate.FRESH, bu_estimate.CACHED ] )

    def test_a_skipped_photo_records_the_reason( self ):
        _photo( os.path.join( self.uncensored, 'b.png' ) )
        self.runner.run( self.job( 'b.png' ) )
        self.runner.run( self.job( 'b.png' ) )
        self.assertEqual( [ ( run.outcome, run.reason ) for run in self.records.runs ],
                          [ ( 'processed', None ), ( 'skipped', 'output.present' ) ] )
        self.assertEqual( self.records.runs[1].output, self.records.runs[0].output )


class TestPhotoTimingsStayOutOfVideoRates( PhotoHarness ):

    def test_a_photo_timing_is_not_a_video_rate( self ):
        identity = bu_estimate.identity()
        photo = bu_photo.timing_for( 0.5, 0.25, 1.0, True, [ 320 ], 100, 100 )
        video = bu_estimate.timing_for( 2.0, 4.0, 7.0, bu_estimate.FRESH, 10.0, 5.0, [ 320 ], 100, 100, 25.0,
                                        identity )
        self.assertEqual( bu_estimate.rates( [ photo ], identity )['detect_runs'], 0 )
        self.assertEqual( bu_estimate.rates( [ photo, video ], identity ),
                          bu_estimate.rates( [ video ], identity ) )
        photo_rates = bu_estimate.rates( [ photo ], identity, kind=bu_photo.KIND )
        self.assertEqual( ( photo_rates['detect_runs'], photo_rates['render_runs'] ), ( 1, 1 ) )
        self.assertEqual( bu_estimate.rates( [ video ], identity, kind=bu_photo.KIND )['render_runs'], 0 )


class TestWhereAPhotoGoes( PhotoHarness ):

    def test_a_photo_under_the_pictures_folder_mirrors_its_folder( self ):
        inside = os.path.join( betaconst.picture_path_uncensored, 'holiday', 'p.jpg' )
        self.assertEqual( os.path.normpath( bu_job.output_folder_for( inside ) ),
                          os.path.normpath( os.path.join( betaconst.picture_path_censored, 'holiday' ) ) )

    def test_a_photo_elsewhere_goes_to_the_censored_pictures_folder( self ):
        for path in ( os.path.join( self.tmpdir, 'p.JPG' ), os.path.join( betaconst.picture_path_uncensored, 'p.webp' ),
                      os.path.join( betaconst.video_path_uncensored, 'p.png' ) ):
            self.assertEqual( bu_job.output_folder_for( path ), betaconst.picture_path_censored, path )

    def test_a_video_still_goes_to_the_video_folders( self ):
        self.assertEqual( bu_job.output_folder_for( os.path.join( self.tmpdir, 'v.mp4' ) ),
                          betaconst.video_path_censored )

    def test_photo_names_are_matched_without_case( self ):
        self.assertTrue( all( bu_photo.is_photo_name( name ) for name in ( 'a.JPG', 'b.jpeg', 'c.Png', 'd.webp' ) ) )
        self.assertFalse( any( bu_photo.is_photo_name( name ) for name in ( 'a.mp4', 'b', 'c.txt', 'jpg' ) ) )


class TestBetastareJobFiles( PhotoHarness ):

    def test_only_photos_are_run_and_the_tree_is_mirrored( self ):
        import betastare
        root = betaconst.picture_path_uncensored
        os.makedirs( os.path.join( root, 'sub' ) )
        for name in ( 'a.png', os.path.join( 'sub', 'b.jpg' ), 'notes.txt', 'clip.mp4' ):
            with open( os.path.join( root, name ), 'w' ) as handle:
                handle.write( 'x' )
        files = betastare.job_files( self.logger )
        self.assertEqual( [ os.path.relpath( entry.path, root ) for entry in files ],
                          [ 'a.png', os.path.join( 'sub', 'b.jpg' ) ] )
        self.assertEqual( os.path.normpath( files[1].censored_folder ),
                          os.path.normpath( os.path.join( betaconst.picture_path_censored, 'sub' ) ) )
        self.assertTrue( os.path.isdir( os.path.join( betaconst.picture_path_censored, 'sub' ) ) )
