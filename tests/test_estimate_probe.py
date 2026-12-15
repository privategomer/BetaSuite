"""
test_estimate_probe.py - the first estimate's probe of this machine.

Covers the probe's slice, its measurement on a real clip with the stub
detector (nothing kept on disk), when job.estimate starts it (rates
missing, idle, not already measured or tried, no command-line run),
probe rates filling in only where the history has none, and the queue
holding jobs while it runs.
"""

import base64
import logging
import marshal
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import betautils_estimate_probe as bu_probe
import betautils_serve_estimate as bu_serve_estimate

from tests.test_betatv_end_to_end import BetaTvHarness, _build_clip
from tests import test_estimate as estimate_tests
from tests.test_estimate import IDENTITY, probe, timing
from tests.test_serve_changes import _ChangesTest
from tests.test_serve_job import _QueueTest


class TestSlice( unittest.TestCase ):

    def test_a_tenth_of_the_way_in( self ):
        self.assertEqual( bu_probe.slice_for( 100 ), ( 10.0, 3.0 ) )

    def test_never_past_the_end( self ):
        self.assertEqual( bu_probe.slice_for( 10 ), ( 1.0, 3.0 ) )
        offset, length = bu_probe.slice_for( 3.2 )
        self.assertAlmostEqual( offset, 0.2 )
        self.assertEqual( length, 3.0 )

    def test_a_clip_shorter_than_the_slice_is_all_of_it( self ):
        self.assertEqual( bu_probe.slice_for( 2 ), ( 0.0, 2.0 ) )
        self.assertEqual( bu_probe.slice_for( 0 ), ( 0.0, 0.0 ) )


class _Clock:
    def __init__( self, *times ):
        self.times = list( times )

    def __call__( self ):
        return self.times.pop( 0 )


class _Detector:
    def __init__( self ):
        self.batches = []

    def raw_boxes_for_imgs( self, imgs, size, session, ts ):
        self.batches.append( ( size, len( imgs ) ) )
        return []


class TestRates( unittest.TestCase ):

    def source( self, frames=10, fps=10.0, width=100, height=50 ):
        import types
        return types.SimpleNamespace( cap='cap', vid_fps=fps, num_frames=frames, width=width, height=height )

    def test_detect_rate_counts_every_size_in_batches_after_the_warm_up( self ):
        detector = _Detector()
        frames = [ ( index, index / 5.0, 'frame' ) for index in range( 7 ) ]
        with mock.patch( 'betautils_video.iter_sampled_frames', side_effect=lambda *a, **k: iter( frames ) ):
            # The clock starts after the first batch, so its 3 frames are not counted.
            rate = bu_probe.detect_rate( self.source(), 's', [ 320, 640 ], 5, 3, 0.0, 3.0, detector,
                                         clock=_Clock( 10.0, 15.5 ) )
        self.assertEqual( detector.batches, [ ( 320, 3 ), ( 320, 3 ), ( 320, 1 ), ( 640, 3 ), ( 640, 3 ), ( 640, 1 ) ] )
        self.assertEqual( rate, 11 / 5.5 )

    def test_detect_rate_with_no_time_passed_is_none( self ):
        frames = [ ( index, index / 5.0, 'frame' ) for index in range( 7 ) ]
        with mock.patch( 'betautils_video.iter_sampled_frames', side_effect=lambda *a, **k: iter( frames ) ):
            self.assertIsNone( bu_probe.detect_rate( self.source(), 's', [ 320 ], 5, 3, 0.0, 3.0, _Detector(),
                                                     clock=_Clock( 4.0, 4.0 ) ) )

    def test_detect_rate_of_only_a_warm_up_or_nothing_is_none( self ):
        for frames in ( [], [ ( 0, 0.0, 'frame' ) ] ):
            with mock.patch( 'betautils_video.iter_sampled_frames', side_effect=lambda *a, **k: iter( frames ) ):
                self.assertIsNone( bu_probe.detect_rate( self.source(), 's', [ 320 ], 5, 3, 0.0, 3.0, _Detector(),
                                                         clock=_Clock( 1.0, 2.0 ) ) )

    def renderer( self, seen ):
        def render( source, boxes, intermediate, final, preset, preview, unlimited, offset, length, logger ):
            seen.append( ( os.path.dirname( final ), boxes, preset, preview, offset, length ) )
            with open( final, 'w' ) as handle:
                handle.write( 'x' )
        return render

    def test_render_rate_takes_the_start_up_out_and_its_folder_is_removed( self ):
        seen = []
        # 3 s at 10 fps: a 1 s slice in 2.0 s (mostly start-up), the 3 s one in 3.0 s.
        rate = bu_probe.render_rate( self.source(), 'fast', 1.0, 3.0, None, clock=_Clock( 5.0, 7.0, 10.0, 13.0 ),
                                     render=self.renderer( seen ) )
        self.assertEqual( rate, ( 30 - 10 ) * 100 * 50 / ( 3.0 - 2.0 ) )
        self.assertEqual( [ ( boxes, preset, preview, offset, length ) for _f, boxes, preset, preview, offset, length in seen ],
                          [ ( [], 'fast', True, 1.0, 1.0 ), ( [], 'fast', True, 1.0, 3.0 ) ] )
        self.assertFalse( os.path.exists( seen[0][0] ) )

    def test_render_rate_falls_back_to_the_long_slice_when_the_two_do_not_differ( self ):
        rate = bu_probe.render_rate( self.source(), 'fast', 1.0, 3.0, None, clock=_Clock( 5.0, 8.0, 10.0, 12.0 ),
                                     render=self.renderer( [] ) )
        self.assertEqual( rate, 30 * 100 * 50 / 2.0 )
        rate = bu_probe.render_rate( self.source(), 'fast', 1.0, 3.0, None, clock=_Clock( 5.0, 7.0, 10.0, 12.0 ),
                                     render=self.renderer( [] ) )
        self.assertEqual( rate, 30 * 100 * 50 / 2.0 )

    def test_render_rate_of_a_picture_with_no_size_is_none( self ):
        self.assertIsNone( bu_probe.render_rate( self.source( width=0 ), 'fast', 1.0, 3.0, None,
                                                 clock=_Clock( 5.0, 6.0, 7.0, 9.0 ), render=self.renderer( [] ) ) )

    def test_a_video_with_no_length_measures_nothing( self ):
        import types
        source = types.SimpleNamespace( cap='cap', vid_fps=30.0, num_frames=0, width=10, height=10,
                                        release=lambda: None )
        with mock.patch( 'betautils_video.open_video_source', return_value=source ), \
                mock.patch.object( bu_probe, 'detect_rate' ) as detect, \
                mock.patch.object( bu_probe, 'render_rate' ) as render:
            self.assertEqual( bu_probe.probe( '/a.mp4', 'h', 's', estimate_tests.TestAnswer.CTX, None ),
                              { 'detect': None, 'render': None } )
        detect.assert_not_called()
        render.assert_not_called()


class TestProbeOnAClip( BetaTvHarness ):

    def test_measures_both_rates_and_keeps_nothing( self ):
        clip = os.path.join( self.uncensored, 'clip.mp4' )
        _build_clip( clip )
        before = sorted( os.listdir( self.tmpdir ) )
        ctx = dict( estimate_tests.TestAnswer.CTX, sizes=[ 320 ], sample_fps=5, identity=dict( IDENTITY, preset='ultrafast' ) )
        rates = bu_probe.probe( clip, 'probehash', object(), ctx, self.logger )
        self.assertGreater( rates['detect'], 0 )
        self.assertGreater( rates['render'], 0 )
        self.assertEqual( self.detector.frames_seen, 15, "3 s at 5 fps, one size" )
        self.assertEqual( sorted( os.listdir( self.tmpdir ) ), before )
        self.assertEqual( os.listdir( self.censored ), [] )


class _Jobs:
    """A queue stand-in: start_probe runs the work at once, on this thread."""

    def __init__( self, idle=True ):
        self.idle = idle
        self.busy = not idle
        self.probing = False
        self.started = []

    def start_probe( self, work, done, *, load_session, cancel ):
        if not self.idle:
            return False
        self.started.append( work )
        try:
            work( load_session() )
            ok = True
        except Exception:
            ok = False
        done( ok )
        return True


class _Server:
    def __init__( self ):
        import logging
        self._logger = logging.getLogger( 'test_estimate_probe' )
        self.events = []

    def send_event( self, name, data ):
        self.events.append( ( name, data ) )


class TestMaybeProbe( unittest.TestCase ):

    CTX = estimate_tests.TestAnswer.CTX

    def setUp( self ):
        patcher = mock.patch.object( bu_serve_estimate, 'PROBED', {} )
        patcher.start()
        self.addCleanup( patcher.stop )
        patcher = mock.patch.object( bu_serve_estimate, '_TRIED', set() )
        patcher.start()
        self.addCleanup( patcher.stop )
        patcher = mock.patch( 'betautils_runlock.library_held', return_value=False )
        self.held = patcher.start()
        self.addCleanup( patcher.stop )
        self.server = _Server()
        self.measured = []

    def measure( self, rates=None ):
        def run( path, digest, ctx, settings, needed, logger, cancel ):
            self.measured.append( ( path, digest, ctx['sample_fps'], needed ) )
            return rates if rates is not None else { 'detect': 40.0, 'render': 1e9 }
        return run

    def result( self, **fields ):
        out = { 'seconds': None, 'missing': [ 'detect', 'render' ], 'probing': False }
        out.update( fields )
        return out

    def maybe( self, jobs=None, result=None, files=( '/a.mp4', '/b.mp4' ), rates=None ):
        result = result or self.result()
        bu_serve_estimate.maybe_probe( self.server, jobs or _Jobs(), files, self.CTX, lambda path: None, result,
                                       measure=self.measure( rates ), plan=self.plan( files, result ), settings={} )
        return result

    def plan( self, files, result ):
        return { 'videos': { path: ( 5.0, 'h-' + path ) for path in files },
                 'missing': set( result['missing'] ) }

    def test_a_missing_rate_starts_a_probe_of_the_first_file_and_says_when_it_ends( self ):
        result = self.maybe()
        self.assertTrue( result['probing'] )
        self.assertEqual( self.measured, [ ( '/a.mp4', 'h-/a.mp4', 5.0, ( 'detect', 'render' ) ) ] )
        self.assertEqual( self.server.events, [ ( 'job.probed', { 'ok': True } ) ] )
        self.assertEqual( bu_serve_estimate.probed_for( self.CTX ), { 'detect': 40.0, 'render': 1e9 } )

    def test_measured_settings_are_not_probed_again( self ):
        self.maybe()
        self.assertFalse( self.maybe()['probing'] )
        self.assertEqual( len( self.measured ), 1 )

    def test_other_settings_are_probed_on_their_own( self ):
        self.maybe()
        result = self.result()
        changed = dict( self.CTX, identity=dict( IDENTITY, variant='640m' ) )
        files = [ '/a.mp4' ]
        bu_serve_estimate.maybe_probe( self.server, _Jobs(), files, changed, lambda path: None, result,
                                       measure=self.measure(), plan=self.plan( files, result ), settings={} )
        self.assertEqual( len( self.measured ), 2 )

    def test_a_probe_that_measured_nothing_tries_the_next_file_then_stops( self ):
        nothing = { 'detect': None, 'render': None }
        self.maybe( rates=nothing )
        self.assertEqual( self.server.events, [ ( 'job.probed', { 'ok': False } ) ] )
        self.maybe( rates=nothing )
        self.assertFalse( self.maybe( rates=nothing )['probing'] )
        self.assertEqual( [ path for path, *_ in self.measured ], [ '/a.mp4', '/b.mp4' ] )

    def test_a_probe_that_raises_is_tried_and_reported( self ):
        def boom( *args ):
            raise RuntimeError( 'x' )
        result = self.result()
        files = [ '/a.mp4' ]
        bu_serve_estimate.maybe_probe( self.server, _Jobs(), files, self.CTX, lambda path: None, result,
                                       measure=boom, plan=self.plan( files, result ), settings={} )
        self.assertEqual( self.server.events, [ ( 'job.probed', { 'ok': False } ) ] )
        self.assertFalse( self.maybe( files=( '/a.mp4', ) )['probing'] )

    def test_no_probe_when_the_estimate_is_known_or_nothing_is_missing( self ):
        self.assertFalse( self.maybe( result=self.result( seconds=12.0 ) )['probing'] )
        self.assertFalse( self.maybe( result=self.result( missing=[] ) )['probing'] )
        self.assertEqual( self.measured, [] )

    def test_no_probe_while_busy_or_while_a_command_line_run_holds_the_library( self ):
        self.assertFalse( self.maybe( jobs=_Jobs( idle=False ) )['probing'] )
        self.held.return_value = True
        self.assertFalse( self.maybe()['probing'] )
        self.assertEqual( self.measured, [] )

    def test_a_probe_already_running_is_reported_and_not_started_again( self ):
        jobs = _Jobs()
        jobs.probing = True
        self.assertTrue( self.maybe( jobs=jobs )['probing'] )
        self.assertEqual( jobs.started, [] )

    def test_render_only_then_detection_reuses_the_same_path_for_the_new_rate( self ):
        self.assertTrue( self.maybe( result=self.result( missing=[ 'render' ] ) )['probing'] )
        self.assertEqual( bu_serve_estimate.probed_for( self.CTX ), { 'render': 1e9 } )
        self.assertTrue( self.maybe()['probing'] )
        self.assertEqual( [ ( path, needed ) for path, _, _, needed in self.measured ],
                          [ ( '/a.mp4', ( 'render', ) ), ( '/a.mp4', ( 'detect', ) ) ] )
        self.assertEqual( bu_serve_estimate.probed_for( self.CTX ), { 'render': 1e9, 'detect': 40.0 } )

    def test_replaced_weights_cannot_reuse_a_probe_at_the_same_variant_and_batch( self ):
        result = self.result()
        original = dict( self.CTX, probe_fingerprint={ 'detector': { 'model_sha256': 'original' } } )
        changed = dict( self.CTX, probe_fingerprint={ 'detector': { 'model_sha256': 'changed' } } )
        files = [ '/a.mp4' ]
        plan = self.plan( files, result )
        bu_serve_estimate.maybe_probe( self.server, _Jobs(), files, original, lambda path: None, result,
                                       measure=self.measure(), plan=plan, settings={} )
        self.assertIsNone( bu_serve_estimate.probed_for( changed ) )
        bu_serve_estimate.maybe_probe( self.server, _Jobs(), files, changed, lambda path: None, result,
                                       measure=self.measure(), plan=plan, settings={} )
        self.assertEqual( len( self.measured ), 2 )

    def test_a_probe_uses_the_chosen_files_cadence_instead_of_the_global_rate( self ):
        result = self.result()
        plan = { 'videos': { '/different.mp4': ( 18, 'clip' ) }, 'missing': set( result['missing'] ) }
        hash_of = mock.Mock( side_effect=AssertionError( 'the plan already carries the hash' ) )
        bu_serve_estimate.maybe_probe( self.server, _Jobs(), [ '/different.mp4' ], self.CTX, hash_of, result,
                                       measure=self.measure(), plan=plan, settings={} )
        self.assertEqual( self.measured, [ ( '/different.mp4', 'clip', 18, ( 'detect', 'render' ) ) ] )
        hash_of.assert_not_called()

    def test_positional_call_measures_only_the_video_with_the_supplied_hash( self ):
        from betautils_config_store import ConfigStore

        result = self.result()
        hash_of = mock.Mock( return_value='clip' )
        with mock.patch( 'betautils_serve_config.store', return_value=ConfigStore( path=None ) ):
            bu_serve_estimate.maybe_probe( self.server, _Jobs(), [ '/still.JPG', '/clip.mp4' ], self.CTX, hash_of,
                                           result, self.measure() )
        self.assertTrue( result['probing'] )
        hash_of.assert_called_once_with( '/clip.mp4' )
        self.assertEqual( self.measured, [ ( '/clip.mp4', 'clip', 5.0, ( 'detect', 'render' ) ) ] )

    def test_prepared_plan_does_not_probe_a_photo_or_an_unreadable_video( self ):
        result = self.result()
        plan = { 'videos': { '/still.jpg': ( 5.0, 'photo' ) }, 'missing': { 'detect' } }
        jobs = _Jobs()
        bu_serve_estimate.maybe_probe( self.server, jobs, [ '/still.jpg', '/broken.mp4' ], self.CTX,
                                       lambda path: None, result, measure=self.measure(), plan=plan, settings={} )
        self.assertFalse( result['probing'] )
        self.assertEqual( jobs.started, [] )
        self.assertEqual( self.measured, [] )


class TestProbedRates( unittest.TestCase ):

    def answer( self, timings, probed ):
        return bu_serve_estimate.answer( [ '/a.mp4' ], estimate_tests.TestAnswer.CTX, timings, lambda path: None,
                                         lambda key: False, probe(), probed=probed )

    def test_probe_rates_give_an_estimate_with_basis_probe( self ):
        out = self.answer( [], { 'detect': 50.0, 'render': 3000 * 1920 * 1080 / 20.0 } )
        self.assertEqual( ( out['seconds'], out['basis'], out['missing'] ), ( 30.0, 'probe', [] ) )

    def test_history_wins_where_it_has_a_rate( self ):
        out = self.answer( [ timing( cache='cached' ) ], { 'detect': 50.0, 'render': 1.0 } )
        self.assertEqual( out['basis'], 'history' )
        self.assertEqual( out['seconds'], 32.0, "render from history, detect from the probe" )

    def test_what_neither_gives_is_missing( self ):
        out = self.answer( [], { 'detect': 50.0, 'render': None } )
        self.assertEqual( ( out['seconds'], out['missing'] ), ( None, [ 'render' ] ) )


class TestIsolatedProbe( unittest.TestCase ):

    # A ConstantOfShape graph with a [2, 3, 32, 32] input and zero scores of shape [2, 22, 1].
    WEIGHTS = base64.b64decode( 'CAg6gAEKIAoFc2hhcGUSBnNjb3JlcyIPQ29uc3RhbnRPZlNoYXBlEgp6ZXJvLWJveGVz'
                               'KhAIAxAHOgMCFgFCBXNoYXBlWiAKBmltYWdlcxIWChQIARIQCgIIAgoCCAMKAgggCgIIIGIc'
                               'CgZzY29yZXMSEgoQCAESDAoCCAIKAggWCgIIAUIECgAQDQ==' )

    def setUp( self ):
        self.scratch = Path( self.enterContext( tempfile.TemporaryDirectory() ) )
        self.logger = logging.getLogger( 'test_isolated_probe' )
        self.enterContext( mock.patch.object( tempfile, 'tempdir', str( self.scratch ) ) )

    def request( self ):
        from betautils_config_store import ConfigStore

        local = self.scratch / 'saved.py'
        weights = self.scratch / 'weights.onnx'
        weights.write_bytes( self.WEIGHTS )
        current = ConfigStore( path=str( local ) )
        nudenet = ( 'detector_backend', 'nudenet_v3' )
        self.enterContext( mock.patch.dict( os.environ, { 'BETASUITE_LOCAL_CONFIG': str( local ),
                                                         'BETASUITE_DETECTOR_BACKEND_OVERRIDE': '',
                                                         'BETASUITE_DETECTOR_VARIANT_OVERRIDE': '' } ) )
        evaluated = current.evaluate( '', { ( 'detector_backend', 'selected' ): 'nudenet_v3',
                                             nudenet + ( 'model_variant', ): '640m',
                                             nudenet + ( 'nn_batch_size', ): 2,
                                             nudenet + ( 'model_path', ): str( weights ),
                                             nudenet + ( 'native_size', ): 32,
                                             nudenet + ( 'picture_sizes', ): [ 32 ],
                                             ( 'gpu_enabled', ): 0, ( 'video_censor_fps', ): 10,
                                             ( 'preview_mode_enabled', ): True,
                                             ( 'preview_encode_preset', ): 'ultrafast',
                                             ( 'render_workers', ): 1 } )
        self.assertTrue( evaluated.ok, evaluated.errors )
        with current.evaluation_applied( evaluated ):
            ctx = bu_serve_estimate.context()
        return ctx, evaluated.values, local, weights

    def test_real_worker_uses_the_requested_model_and_batch_after_settings_are_restored( self ):
        import betaconfig
        import betautils_estimate as estimates

        ctx, settings, local, weights = self.request()
        self.assertEqual( ( ctx['identity']['variant'], ctx['identity']['nn_batch_size'] ), ( '640m', 2 ) )
        clip = self.scratch / 'synthetic.mp4'
        _build_clip( str( clip ), with_audio=False )
        live_identity = estimates.identity()
        live_fps = betaconfig.video_censor_fps
        local.write_text( "video_censor_fps = 3\nencode_preset = 'slow'\n", encoding='utf-8' )
        baseline = set( self.scratch.iterdir() )
        original = subprocess.Popen

        def inspect( command, **kwargs ):
            payload = marshal.load( kwargs['stdin'] )
            kwargs['stdin'].seek( 0 )
            self.assertEqual( payload[:2], ( str( clip ), 'fixture' ) )
            self.assertEqual( payload[2]['identity'], ctx['identity'] )
            self.assertEqual( payload[3], settings )
            self.assertEqual( payload[4], ( 'detect', 'render' ) )
            self.assertEqual( command[:2], [ sys.executable, '-B' ] )
            self.assertEqual( '-E' in command, bool( sys.flags.ignore_environment ) )
            self.assertTrue( os.path.isabs( command[-1] ) )
            self.assertNotIn( str( clip ), ' '.join( command ) )
            self.assertNotIn( str( weights ), ' '.join( command ) )
            self.assertEqual( kwargs['env']['BETASUITE_LOCAL_CONFIG'], 'none' )
            self.assertEqual( kwargs['stderr'], subprocess.DEVNULL )
            return original( command, **kwargs )

        with mock.patch.object( subprocess, 'Popen', side_effect=inspect ):
            rates = bu_probe.measure_in_child( str( clip ), 'fixture', ctx, settings, ( 'detect', 'render' ),
                                               self.logger, threading.Event() )
        self.assertEqual( set( rates ), { 'detect', 'render' } )
        self.assertGreater( rates['detect'], 0 )
        self.assertGreater( rates['render'], 0 )
        self.assertEqual( estimates.identity(), live_identity )
        self.assertEqual( betaconfig.video_censor_fps, live_fps )
        self.assertEqual( set( self.scratch.iterdir() ), baseline )

    def test_real_worker_refuses_stale_weights_and_still_allows_render_only( self ):
        from betautils_models import MISSING_FILE

        ctx, settings, _local, weights = self.request()
        clip = self.scratch / 'synthetic.mp4'
        _build_clip( str( clip ), with_audio=False )
        weights.unlink()
        with self.assertLogs( self.logger ) as log:
            self.assertEqual( bu_probe.measure_in_child( str( clip ), 'fixture', ctx, settings, ( 'detect', ),
                                                        self.logger, threading.Event() ), {} )
        self.assertNotIn( str( self.scratch ), '\n'.join( log.output ) )
        # Render-only requests need no model when they were captured without one.
        ctx['probe_fingerprint']['detector']['model_sha256'] = MISSING_FILE
        ctx['probe_fingerprint']['model_stat'] = None
        rates = bu_probe.measure_in_child( str( clip ), 'fixture', ctx, settings, ( 'render', ),
                                           self.logger, threading.Event() )
        self.assertEqual( set( rates ), { 'render' } )
        self.assertGreater( rates['render'], 0 )

    def test_real_worker_rejects_a_snapshot_of_a_different_backend_variant_or_batch( self ):
        ctx, settings, _local, _weights = self.request()
        clip = self.scratch / 'synthetic.mp4'
        _build_clip( str( clip ), with_audio=False )
        for field, value in ( ( 'backend', 'retinanet_v2' ), ( 'variant', '320n' ), ( 'nn_batch_size', 4 ) ):
            with self.subTest( field=field ), self.assertLogs( self.logger ) as log:
                mismatch = dict( ctx, identity=dict( ctx['identity'], **{ field: value } ) )
                self.assertEqual( bu_probe.measure_in_child( str( clip ), 'fixture', mismatch, settings, ( 'render', ),
                                                            self.logger, threading.Event() ), {} )
            self.assertNotIn( str( self.scratch ), '\n'.join( log.output ) )

    def test_session_checks_real_bytes_and_rejects_provider_fallback( self ):
        from betautils_hash import sha256_for_file

        weights = self.scratch / 'weights.onnx'
        weights.write_bytes( self.WEIGHTS )
        expected = { 'model_path': str( weights ), 'detector': { 'model_sha256': sha256_for_file( str( weights ) ) } }
        session = mock.Mock()
        session.get_providers.return_value = [ 'CPUExecutionProvider' ]
        detector = mock.Mock()
        detector.get_session.return_value = session
        ctx = { 'probe_fingerprint': expected, 'identity': { 'gpu': True, 'backend': 'nudenet_v3' } }
        with mock.patch( 'betautils_detector.get_detector', return_value=detector ) as get_detector:
            with self.assertRaisesRegex( RuntimeError, 'different execution provider' ):
                bu_probe._checked_session( ctx )
            get_detector.assert_called_once_with( 'nudenet_v3' )
            ctx['identity']['gpu'] = False
            self.assertIs( bu_probe._checked_session( ctx ), session )
            detector.reset_mock()
            saved_stat = weights.stat()
            weights.write_bytes( bytes( len( self.WEIGHTS ) ) )
            os.utime( weights, ns=( saved_stat.st_atime_ns, saved_stat.st_mtime_ns ) )
            with self.assertRaisesRegex( RuntimeError, 'weights differ' ):
                bu_probe._checked_session( ctx )
            detector.get_session.assert_not_called()

    def test_session_rejects_weights_replaced_during_loading( self ):
        from betautils_hash import sha256_for_file

        weights = self.scratch / 'weights.onnx'
        weights.write_bytes( self.WEIGHTS )
        ctx = { 'probe_fingerprint': { 'model_path': str( weights ),
                                       'detector': { 'model_sha256': sha256_for_file( str( weights ) ) } },
                'identity': { 'gpu': False, 'backend': 'nudenet_v3' } }

        def load():
            weights.write_bytes( b'replaced' )
            return mock.Mock( get_providers=lambda: [ 'CPUExecutionProvider' ] )

        with mock.patch( 'betautils_detector.get_detector', return_value=mock.Mock( get_session=load ) ), \
                self.assertRaisesRegex( RuntimeError, 'weights changed' ):
            bu_probe._checked_session( ctx )

    def test_reply_rejects_invalid_numeric_types_values_and_shape( self ):
        for raw in ( b'bad', b'[]', b'{"detect": 1}', b'{"detect":true,"render":null}',
                     b'{"detect":-1,"render":null}', b'{"detect":0,"render":null}',
                     b'{"detect":NaN,"render":null}', b'{"detect":1e999,"render":null}',
                     b'{"detect":"1","render":null}', b'{"detect":1,"render":2}',
                     b'{"detect":1,"render":null,"extra":false}' ):
            with self.subTest( raw=raw ), self.assertRaises( ValueError ):
                bu_probe._parse_rates( raw, ( 'detect', ) )
        self.assertEqual( bu_probe._parse_rates( b'{"detect":null,"render":21.5}', ( 'detect', 'render' ) ),
                          { 'render': 21.5 } )

    def test_timeout_kills_and_reaps_the_child_and_removes_scratch( self ):
        ctx = dict( estimate_tests.TestAnswer.CTX, probe_fingerprint={} )
        children = []
        launch = subprocess.Popen

        def stall( command, **kwargs ):
            if command[0] == 'taskkill':
                return launch( command, **kwargs )
            child = launch( [ sys.executable, '-E', '-c', 'import time; time.sleep(60)' ], **kwargs )
            children.append( child )
            return child

        with mock.patch.object( subprocess, 'Popen', side_effect=stall ), \
                mock.patch.object( bu_probe, 'PROBE_TIMEOUT_SECONDS', 0 ), self.assertLogs( self.logger ) as log:
            rates = bu_probe.measure_in_child( 'private-source', None, ctx, { 'private_key': 'private_value' },
                                               ( 'detect', ), self.logger, threading.Event() )
        self.assertEqual( rates, {} )
        self.assertEqual( len( children ), 1 )
        self.assertIsNotNone( children[0].returncode )
        self.assertEqual( list( self.scratch.iterdir() ), [] )
        self.assertIn( 'TimeoutExpired', '\n'.join( log.output ) )
        self.assertNotIn( 'private', '\n'.join( log.output ) )


class TestQueueHoldsJobsWhileProbing( _QueueTest ):

    def test_a_job_submitted_during_a_probe_waits_for_it( self ):
        gate = threading.Event()
        ended = []
        self.assertTrue( self.server.jobs.start_probe( lambda session: gate.wait( 10 ), ended.append ) )
        self.assertTrue( self.server.jobs.probing )
        job = self.submit( 'a.mp4' )
        self.assertFalse( self.server.jobs.start_probe( lambda session: None, ended.append ), "one at a time" )
        import time
        time.sleep( 0.2 )
        self.assertEqual( self.pipeline.started, [], "the job waits for the probe" )
        gate.set()
        self.wait_state( job, 'completed' )
        self.assertEqual( ended, [ True ] )
        self.assertFalse( self.server.jobs.probing )

    def test_one_probe_at_a_time( self ):
        gate = threading.Event()
        ended = threading.Event()
        self.assertTrue( self.server.jobs.start_probe( lambda session: gate.wait( 10 ), lambda ok: ended.set() ) )
        self.assertFalse( self.server.jobs.start_probe( lambda session: None, lambda ok: None ) )
        gate.set()
        self.assertTrue( ended.wait( 10 ) )

    def test_no_probe_while_a_job_is_queued( self ):
        self.pipeline.auto = False
        job = self.submit( 'a.mp4' )
        self.wait_state( job, 'running' )
        self.assertFalse( self.server.jobs.start_probe( lambda session: None, lambda ok: None ) )
        self.pipeline.auto = True
        for _ in range( 3 ):
            self.pipeline.release.release()
        self.wait_state( job, 'completed' )

    def test_done_is_called_when_the_model_does_not_load( self ):
        ended = threading.Event()
        result = []

        def done( ok ):
            result.append( ok )
            ended.set()

        with mock.patch.object( self.server.jobs, '_load_session', side_effect=RuntimeError( 'no model' ) ):
            self.assertTrue( self.server.jobs.start_probe( lambda session: None, done ) )
            self.assertTrue( ended.wait( 10 ) )
        self.assertEqual( result, [ False ] )
        self.assertFalse( self.server.jobs.probing )

    def test_shutdown_stops_the_probe_child_and_drains_scratch_before_returning( self ):
        launch = subprocess.Popen
        ready = Path( self.tmp ) / 'child-ready'
        children = []
        ctx = dict( estimate_tests.TestAnswer.CTX, probe_fingerprint={} )
        result = { 'seconds': None, 'missing': [ 'detect' ], 'probing': False }
        source = self.files['a.mp4']
        plan = { 'videos': { source: ( 5, None ) }, 'missing': { 'detect' } }
        child_code = '''
import marshal, pathlib, subprocess, sys, time
*_, scratch = marshal.load(sys.stdin.buffer)
pathlib.Path(scratch, 'render-fragment').write_bytes(b'output')
child = subprocess.Popen([sys.executable, '-E', '-c', 'import time; time.sleep(60)'])
pathlib.Path(sys.argv[1]).write_text(str(child.pid), encoding='utf-8')
time.sleep(60)
'''

        def stall( command, **kwargs ):
            if command[0] == 'taskkill':
                return launch( command, **kwargs )
            child = launch( [ sys.executable, '-E', '-c', child_code, str( ready ) ], **kwargs )
            children.append( child )
            return child

        with mock.patch.object( subprocess, 'Popen', side_effect=stall ), \
                mock.patch.object( tempfile, 'tempdir', self.tmp ), \
                mock.patch.object( self.server.jobs, '_load_session', side_effect=AssertionError( 'live load' ) ):
            bu_serve_estimate.maybe_probe( self.server, self.server.jobs, [ source ], ctx, lambda path: None, result,
                                           plan=plan, settings={} )
            try:
                self.assertTrue( result['probing'] )
                deadline = time.monotonic() + 10
                while ( not ready.is_file() or not ready.stat().st_size ) and time.monotonic() < deadline:
                    time.sleep( 0.01 )
                self.assertTrue( ready.is_file(), 'the isolated worker reached its measurement' )
                self.assertTrue( list( Path( self.tmp ).glob( 'betasuite-estimate-*/render-fragment' ) ) )
            finally:
                self.server.stop_jobs()
        self.assertEqual( len( children ), 1 )
        self.assertIsNotNone( children[0].returncode )
        self.assertFalse( self.server.jobs.probing )
        self.assertEqual( list( Path( self.tmp ).glob( 'betasuite-estimate-*' ) ), [] )
        self.assertEqual( self.wire.events( 'job.probed' ), [] )
        self.assertIsNone( bu_serve_estimate.probed_for( ctx ) )
        if sys.platform.startswith( 'linux' ):
            descendant = Path( '/proc', ready.read_text( encoding='utf-8' ), 'stat' )
            try:
                state = descendant.read_text( encoding='utf-8' ).rsplit( ')', 1 )[1].split()[0]
            except FileNotFoundError:
                pass
            else:
                if state not in ( 'Z', 'X' ):
                    import signal
                    os.kill( int( descendant.parent.name ), signal.SIGKILL )
                    self.fail( 'a killed worker left its encoder running' )


class TestEstimateProfileQueue( _ChangesTest ):

    def setUp( self ):
        super().setUp()
        self.enterContext( mock.patch( 'betautils_serve_catalog._open_quietly', return_value=None ) )
        facts = { 'duration': 60, 'fps': 30, 'width': 128, 'height': 96 }
        self.enterContext( mock.patch.object( bu_serve_estimate, 'stream_facts', return_value=facts ) )
        self.enterContext( mock.patch.object( bu_serve_estimate, 'maybe_probe' ) )

    def estimate_work( self, overrides ):
        from betautils_estimate import file_seconds

        with mock.patch( 'betautils_estimate.file_seconds', wraps=file_seconds ) as cost:
            self.ok( 'job.estimate', { 'files': [ self.files['b.mp4'] ], 'overrides': overrides } )
        return cost.call_args.args[0]

    def test_idle_override_runs_over_the_saved_profile_but_busy_uses_saved_profile( self ):
        import betaconfig

        self.ok( 'config.set', { 'values': { 'force_structure_profile': 'scene' } } )
        draft = { 'force_structure_profile': 'quick_cut', 'preview_mode_enabled': True, 'preview_max_seconds': 8 }
        idle = self.estimate_work( draft )
        self.assertEqual( ( idle['sample_fps'], idle['seconds'] ), ( 18, 8 ) )
        entered, release = threading.Event(), threading.Event()
        run = self.pipeline.process_one_video

        def hold( *args, **kwargs ):
            entered.set()
            if not release.wait( 10 ):
                raise AssertionError( 'test did not release the worker' )
            return run( *args, **kwargs )

        self.pipeline.process_one_video = hold
        self.addCleanup( release.set )
        job = self.submit( 'a.mp4', overrides={ 'force_structure_profile': 'quick_cut', 'video_censor_fps': 12 } )
        self.assertTrue( entered.wait( 10 ) )
        self.assertEqual( betaconfig.force_structure_profile, 'quick_cut' )
        busy = self.estimate_work( draft )
        self.assertEqual( ( busy['sample_fps'], busy['seconds'] ), ( 10, 8 ) )
        self.assertEqual( betaconfig.force_structure_profile, 'quick_cut' )
        release.set()
        self.wait_state( job, 'completed' )

    def test_restarting_settings_refreshes_the_profile_snapshot_while_the_queue_is_held( self ):
        self.ok( 'config.set', { 'values': { 'force_structure_profile': 'scene' } } )
        self.ok( 'job.pause_all' )
        self.submit( 'a.mp4' )
        self.assertEqual( self.estimate_work( {} )['sample_fps'], 10 )
        self.ok( 'job.restart_with_changes', { 'mode': 'requeue', 'values': {
            'force_structure_profile': 'quick_cut',
        } } )
        self.wire.wait_for( lambda message: message.get( 'name' ) == 'config.applied', 'refreshed settings' )
        self.assertEqual( self.estimate_work( {} )['sample_fps'], 18 )


if __name__ == '__main__':
    unittest.main()
