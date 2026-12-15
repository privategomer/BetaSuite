import gzip
import math
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2

import betaconfig
import betaconst
import betautils_cache_paths as bu_cache
import betautils_hash as bu_hash
import betautils_local as bu_local
import betautils_serve_estimate as bu_estimate
import betautils_tuning as bu_tuning
import betautils_video as bu_video
from tests.config_harness import shipped
from tests.test_shot_cuts import _FakeCapture, _solid_frame


class TestScannerThreshold( unittest.TestCase ):

    def setUp( self ):
        self.addCleanup( cv2.setNumThreads, cv2.getNumThreads() )
        cv2.setNumThreads( 1 )
        before = _solid_frame( (0, 0, 0), size=100 )
        after = before.copy()
        after.reshape( -1, 3 )[ :2947 ] = 255
        self.frames = [ before, before, after, after ]

    def test_omitted_threshold_uses_the_shipped_setting_and_current_override( self ):
        with shipped():
            explicit = bu_video.detect_shot_cuts( _FakeCapture( self.frames ), 10, 10,
                                                betaconfig.shot_cut_threshold )
            self.assertEqual( bu_video.detect_shot_cuts( _FakeCapture( self.frames ), 10, 10 ), explicit )
            with mock.patch.object( betaconfig, 'shot_cut_threshold', 0.4 ):
                self.assertEqual( bu_video.detect_shot_cuts( _FakeCapture( self.frames ), 10, 10 ), [ 0.2 ] )
            with mock.patch.object( betaconfig, 'shot_cut_threshold', 0.4004 ):
                self.assertEqual( bu_video.detect_shot_cuts( _FakeCapture( self.frames ), 10, 10 ), [] )
                self.assertEqual( bu_video.detect_shot_cuts( _FakeCapture( self.frames ), 10, 10, 0.4 ), [ 0.2 ] )

    def test_explicit_zero_and_the_smallest_positive_threshold_differ( self ):
        frames = [ self.frames[0] ] * 4
        with mock.patch.object( betaconfig, 'shot_cut_threshold', 1 ):
            self.assertEqual( bu_video.detect_shot_cuts( _FakeCapture( frames ), 10, 10, 0 ), [ 0.2, 0.3 ] )
            self.assertEqual( bu_video.detect_shot_cuts( _FakeCapture( frames ), 10, 10, math.ulp( 0.0 ) ), [] )

    def test_maximum_distance_meets_the_upper_threshold( self ):
        black = self.frames[0]
        white = _solid_frame( (255, 255, 255), size=100 )
        frames = [ black, black, white, white ]
        self.assertEqual( bu_video.detect_shot_cuts( _FakeCapture( frames ), 10, 10, 1 ), [ 0.2 ] )


class TestShotCutScanArtifacts( unittest.TestCase ):

    def setUp( self ):
        self.root = Path( self.enterContext( tempfile.TemporaryDirectory() ) )
        self.enterContext( mock.patch.object( betaconst, 'shot_cut_dir', str( self.root ) ) )
        self.source = mock.Mock( vid_fps=30, original_path='synthetic.mp4' )
        self.log = mock.Mock()
        self.full = Path( bu_cache.shot_cut_path_for( 'abca', 9, 0.4 ) )

    def load( self, prefer=None ):
        return bu_video.cached_shot_cuts( 'abca', 9, 0.4, 40, prefer_preview_suffix=prefer )

    def scan( self, **kwargs ):
        return bu_video.shot_cuts_for_source( self.source, 'abca', 9, 0.4, logger=self.log, **kwargs )

    def test_zero_cut_artifact_is_reused_by_both_readers_but_disabled_scan_ignores_it( self ):
        self.assertIsNone( self.load() )
        with mock.patch.object( bu_video, 'detect_shot_cuts', return_value=[] ) as detect:
            self.assertEqual( self.scan(), [] )
            self.assertEqual( self.scan(), [] )
            self.assertIsNone( self.scan( enabled=False ) )
        detect.assert_called_once()
        self.source.open_capture.assert_called_once()
        cached = self.load()
        self.assertEqual( cached.cuts, [] )
        self.assertEqual( cached.scanned_seconds, 40 )
        self.assertTrue( cached.is_whole_file )

    def test_bounded_preview_reuses_relative_cuts_and_preserves_offset( self ):
        suffix = '-preview@30.0s+20.0s'
        preview = dict( preview_offset_seconds=30, preview_max_seconds=20, preview_suffix=suffix )
        cap = self.source.open_capture.return_value
        with mock.patch.object( bu_video, 'detect_shot_cuts', side_effect=[ [2.0], [5.0] ] ) as detect:
            self.assertEqual( self.scan( **preview ), [ 2.0 ] )
            self.assertEqual( self.scan( **preview ), [ 2.0 ] )
            cap.set.assert_called_once_with( cv2.CAP_PROP_POS_FRAMES, 900 )
            self.assertEqual( self.scan(), [ 5.0 ] )
        self.assertEqual( detect.call_args_list, [
            mock.call( cap, 30, 9, 0.4, 20 ),
            mock.call( cap, 30, 9, 0.4, None ),
        ] )
        self.assertEqual( cap.release.call_count, 2 )
        self.assertEqual( self.load().cuts, [ 5.0 ] )
        cached = self.load( prefer=suffix )
        self.assertEqual( cached.cuts, [ 2.0 ] )
        self.assertEqual( cached.scanned_seconds, 10 )
        self.assertEqual( cached.offset_seconds, 30 )
        self.assertFalse( cached.is_whole_file )
        self.assertEqual( bu_video.absolute_cut_times( cached.cuts, cached.offset_seconds ), [ 32.0 ] )

    def test_unreadable_full_artifact_does_not_hide_a_usable_preview( self ):
        preview = bu_cache.shot_cut_path_for( 'abca', 9, 0.4, '-preview', 20 )
        bu_hash.write_json( [ 2 ], preview )
        for payload in ( {}, { '1.0': 0 }, '12', [ '1.0' ], [ True ], [ math.nan ],
                         [ math.inf ], [ -1 ], [ 10 ** 400 ], None ):
            with self.subTest( payload=payload ):
                bu_hash.write_json( payload, str( self.full ) )
                self.assertEqual( self.load().cuts, [ 2 ] )
        for data in ( b'not gzip', gzip.compress( b'[1]' )[ :-4 ], gzip.compress( b'[' ),
                      gzip.compress( b'[' * 10_000 + b']' * 10_000 ) ):
            self.full.write_bytes( data )
            self.assertEqual( self.load().cuts, [ 2 ] )

    def test_invalid_artifact_is_replaced_only_after_a_successful_scan( self ):
        bu_hash.write_json( {}, str( self.full ) )
        original = self.full.read_bytes()
        with mock.patch.object( bu_video, 'detect_shot_cuts',
                                side_effect=[ RuntimeError( 'decode failed' ), [ 1.0 ] ] ) as detect:
            with self.assertRaisesRegex( RuntimeError, 'decode failed' ):
                self.scan()
            self.assertEqual( self.full.read_bytes(), original )
            self.assertEqual( self.scan(), [ 1.0 ] )
            self.assertEqual( self.scan(), [ 1.0 ] )
        self.assertEqual( detect.call_count, 2 )
        self.assertEqual( self.load().cuts, [ 1.0 ] )

    def test_invalid_gzip_survives_a_failed_rescan( self ):
        original = b'not gzip'
        self.full.write_bytes( original )
        with mock.patch.object( bu_video, 'detect_shot_cuts', side_effect=RuntimeError( 'decode failed' ) ):
            with self.assertRaisesRegex( RuntimeError, 'decode failed' ):
                self.scan()
        self.assertEqual( self.full.read_bytes(), original )

    def test_exact_thresholds_stay_separate_in_both_warm_orders( self ):
        thresholds = ( 0.4, 0.4004, math.nextafter( 0.4, 1 ), math.ulp( 0.0 ), 0, 1 )
        expected = { t: [ float( i + 1 ) ] for i, t in enumerate( thresholds ) }
        expected[1] = []
        for digest, order in ( ('abca', thresholds), ('abc1', thresholds[ ::-1 ]) ):
            old = self.root / f'{digest}-9-0.400.gz'
            bu_hash.write_json( [ 8.0 ], str( old ) )
            before = old.read_bytes()
            self.assertEqual( bu_cache.parse_shot_cut_path( old )['version'], 1 )
            self.assertIsNone( bu_video.cached_shot_cuts( digest, None, 0.4, 40 ) )
            with mock.patch.object( bu_video, 'detect_shot_cuts',
                                    side_effect=lambda cap, fps, cadence, t, bound: expected[t] ) as detect:
                for t in order + order[ ::-1 ]:
                    self.assertEqual( bu_video.shot_cuts_for_source( self.source, digest, 9, t, logger=self.log ),
                                      expected[t] )
                    path = bu_cache.shot_cut_path_for( digest, 9, t )
                    self.assertEqual( bu_cache.parse_shot_cut_path( path )['threshold'], t )
                    for cadence in ( 9, None ):
                        self.assertEqual( bu_video.cached_shot_cuts( digest, cadence, t, 40 ).cuts, expected[t] )
            self.assertEqual( detect.call_count, len( thresholds ) )
            self.assertEqual( old.read_bytes(), before )

    def test_scan_names_validate_bounds_and_preserve_zero( self ):
        self.assertEqual( bu_cache.shot_cut_path_for( 'abca', 9, -0.0 ),
                          bu_cache.shot_cut_path_for( 'abca', 9.0, 0 ) )
        self.assertNotEqual( self.full, Path( bu_cache.shot_cut_path_for( 'abca', 9, 0.4, preview_max_seconds=0 ) ) )
        for value in ( -1, 1.001, math.nan, math.inf, True, '0.4' ):
            with self.subTest( value=value ), self.assertRaisesRegex( ValueError, r'shot_cut_threshold=.*\[0, 1\]' ):
                bu_cache.shot_cut_path_for( 'abca', 9, value )

    def test_discovery_skips_foreign_files_and_disappearing_candidates( self ):
        usable = bu_cache.shot_cut_path_for( 'bbca', 9, 0.4 )
        gone = bu_cache.shot_cut_path_for( 'cbca', 9, 0.4 )
        for path in ( usable, gone, bu_cache.shot_cut_path_for( 'abca', 9, 0.4004 ) ):
            bu_hash.write_json( [], path )
        self.full.mkdir()
        ( self.root / self.full.name.replace( 't0.4', 't0.4.1' ) ).touch()
        real_stat = os.stat
        def stat_candidate( path, *args, **kwargs ):
            if path == gone:
                raise FileNotFoundError( gone )
            return real_stat( path, *args, **kwargs )
        with mock.patch.object( bu_cache.os, 'stat', side_effect=stat_candidate ):
            self.assertEqual( [ path for path, _ in bu_cache.discover_shot_cut_caches( 0.4 ) ], [ usable ] )

    def test_close_preview_offsets_use_separate_scans_despite_matching_suffixes( self ):
        suffix = '-preview@30.0s+8.0s'
        windows = [ dict( preview_suffix=suffix, preview_max_seconds=8, preview_offset_seconds=t )
                    for t in (30.0, 30.04) ]
        cuts = [ [], [ n * 0.5 for n in range( 1, 12 ) ] ]
        with mock.patch.object( bu_video, 'detect_shot_cuts', side_effect=cuts ) as detect:
            self.assertEqual( [ self.scan( **window ) for window in windows + windows ], cuts + cuts )
        self.assertEqual( detect.call_count, 2 )
        self.assertIsNone( self.load( prefer=suffix ) )

    def test_estimate_reads_the_exact_scan_for_each_preview_offset( self ):
        digest, cadence, bound = 'abcd', 9, 8
        facts = { 'duration': 60.0, 'fps': 30 }
        fps = facts['fps']
        frames = facts['duration'] * fps
        fixtures = (
            ( 30.0, [], (9, True) ),
            ( 30.04, [ n * 0.5 for n in range( 1, 12 ) ], (18, True) ),
        )
        with shipped(), mock.patch.multiple( betaconfig, video_censor_fps=cadence, preview_mode_enabled=True,
                                            preview_max_seconds=bound, shot_cut_threshold=0.4 ):
            ctx = bu_estimate.context()

            def estimate( start, threshold ):
                settings = dict( ctx, preview_start=start, scan_threshold=threshold )
                duration, estimate_suffix = bu_estimate._video_window( facts, settings )
                return bu_estimate._sample_rate( 'synthetic.mp4', digest, facts, duration, estimate_suffix,
                                                settings, None )

            for offset, cuts, expected in fixtures:
                with self.subTest( offset=offset ):
                    self.assertEqual( estimate( offset, 0.4 ), (18, False) )
                    suffix = bu_video.preview_suffix_for_slice( fps, frames, True, bound, offset, False )
                    path = bu_cache.shot_cut_path_for( digest, cadence, 0.4, suffix, bound,
                                                      preview_offset_seconds=offset )
                    bu_hash.write_json( cuts, path )
                    self.assertEqual( estimate( offset, 0.4 ), expected )
            self.assertEqual( estimate( 30.0, 0.4 ), (9, True) )
            self.assertEqual( estimate( 30.04, 0.4 ), (18, True) )
            self.assertEqual( estimate( 30.04, 0.4004 ), (18, False) )

    def test_local_override_reaches_scan_identity_estimate_and_replay( self ):
        local = self.root / 'local.py'
        local.write_text( 'shot_cut_threshold = 0\nshot_cut_detection_enabled = False\n', encoding='utf-8' )
        with shipped():
            bu_local.apply( vars( betaconfig ), path=str( local ) )
            self.assertIsNone( self.scan() )
            self.source.open_capture.assert_not_called()
            identity = bu_cache.censor_identity()
            self.assertIs( identity['shot_cut_detection_enabled'], False )
            self.assertEqual( identity['shot_cut_threshold'], 0 )
            ctx = bu_estimate.context()
            self.assertEqual( ( ctx['scan_enabled'], ctx['scan_threshold'] ), (False, 0) )
            with mock.patch.object( bu_video, 'probe_duration_seconds', side_effect=AssertionError( 'disabled' ) ):
                replay = bu_tuning.replay_tracking_context( 'abca', 'synthetic.mp4', [], 'nudenet_v3', { 'abca': [1] } )
            self.assertIsNone( replay['shot_cut_times'] )
            self.assertFalse( replay['signals'].is_measured )

    def test_replay_uses_the_scan_cadence_and_passes_on_the_detection_cadence( self ):
        suffix = '-preview@30.0s+8.0s'
        detections = bu_cache.box_hash_path_for( 'abca', 320, 18, 0.12, 'nudenet_v3', suffix, 'aabbcc' )
        bu_hash.write_json( [ 3 ], bu_cache.shot_cut_path_for( 'abca', 10, 0.4 ) )
        bu_hash.write_json( [ 2 ], bu_cache.shot_cut_path_for( 'abca', 9, 0.4, suffix, 8 ) )
        bu_hash.write_json( [ 1 ], bu_cache.shot_cut_path_for( 'abca', 18, 0.4004, suffix, 8 ) )
        with shipped(), mock.patch.multiple( betaconfig, video_censor_fps=10, shot_cut_threshold=0.4 ), \
                mock.patch.object( bu_video, 'probe_duration_seconds', return_value=60 ):
            replay = bu_tuning.replay_tracking_context( 'abca', 'synthetic.mp4', [ detections ], 'nudenet_v3' )
        self.assertEqual( replay['sample_fps'], 18 )
        self.assertEqual( replay['shot_cut_times'], [ 32.0 ] )
        self.assertEqual( replay['signals'].scanned_seconds, 8 )

    def test_locked_destination_from_competing_writer_keeps_a_valid_result( self ):
        original_replace = os.replace
        def compete( source, destination ):
            if destination == str( self.full ):
                bu_hash.write_json( [], str( self.root / 'competitor' ) )
                original_replace( self.root / 'competitor', destination )
                error = PermissionError( 'sharing violation' )
                error.winerror = 32
                raise error
            return original_replace( source, destination )
        with mock.patch.object( bu_video.os, 'replace', side_effect=compete ), \
                mock.patch.object( bu_video.time, 'sleep' ) as sleep:
            bu_video._write_shot_cut_cache( [], str( self.full ) )
        sleep.assert_not_called()
        self.assertEqual( bu_video.read_shot_cut_cache( self.full ), [] )
        self.assertEqual( list( self.root.iterdir() ), [ self.full ] )

    def test_failed_windows_replace_preserves_original_and_cleans_temporary_file( self ):
        original = b'corrupt cache awaiting repair'
        self.full.write_bytes( original )
        original_replace = os.replace
        error = PermissionError( 'sharing violation' )
        error.winerror = 32
        def locked( source, destination ):
            if destination == str( self.full ):
                raise error
            return original_replace( source, destination )
        with mock.patch.object( bu_video.os, 'replace', side_effect=locked ), \
                mock.patch.object( bu_video.time, 'sleep' ) as sleep:
            with self.assertRaises( PermissionError ):
                bu_video._write_shot_cut_cache( [ 1.0 ], str( self.full ) )
        self.assertGreater( sleep.call_count, 0 )
        self.assertLess( sleep.call_count, 10 )
        self.assertEqual( self.full.read_bytes(), original )
        self.assertEqual( list( self.root.iterdir() ), [ self.full ] )

    def test_windows_replace_retries_with_the_completed_candidate( self ):
        original = b'corrupt cache awaiting repair'
        self.full.write_bytes( original )
        original_replace = os.replace
        attempts = []
        def briefly_locked( source, destination ):
            if destination == str( self.full ):
                attempts.append( source )
                if len( attempts ) == 1:
                    self.assertEqual( self.full.read_bytes(), original )
                    error = PermissionError( 'access denied' )
                    error.winerror = 5
                    raise error
            return original_replace( source, destination )
        with mock.patch.object( bu_video.os, 'replace', side_effect=briefly_locked ), \
                mock.patch.object( bu_video.time, 'sleep' ) as sleep:
            bu_video._write_shot_cut_cache( [ 1.0 ], str( self.full ) )
        sleep.assert_called_once()
        self.assertEqual( len( attempts ), 2 )
        self.assertEqual( attempts[0], attempts[1] )
        self.assertEqual( bu_video.read_shot_cut_cache( self.full ), [ 1.0 ] )
        self.assertEqual( list( self.root.iterdir() ), [ self.full ] )
