"""Exact preview windows through runtime paths, estimates and archived readers."""

import math
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import betaconfig
import betaconst
import betatv
import betautils_cache_paths as cache
import betautils_catalog_feedback as feedback
import betautils_hash as hashed
import betautils_person as person
import betautils_render as render
import betautils_serve_estimate as estimate
import betautils_video as video
from tests.config_harness import shipped
from tools.analysis import analyze_person_windows


DIGEST = 'abcd1234abcd1234'


class TestPreviewSliceIdentity( unittest.TestCase ):
    def test_distinct_ranges_have_distinct_artifacts_and_feedback_offsets( self ):
        seen = set()
        for start, bound, frames in ( ( 30.0, 8.0, (900, 1140) ),
                                      ( 30.04, 8.0, (901, 1141) ),
                                      ( 30.0, 8.04, (900, 1142) ) ):
            with self.subTest( start=start, bound=bound ):
                paths = betatv._build_paths( 'out', 'clip', DIGEST, [320], True, start, bound, 60 )
                suffix = paths['preview_suffix']
                plan, = render.plan_chunks( paths['intermediate'], 30, 1800, True, False, start, bound )
                self.assertEqual( (plan.start_frame, plan.end_frame), frames )
                artifacts = {
                    paths['final'], paths['intermediate'], plan.path, plan.meta_path,
                    cache.box_hash_path_for( DIGEST, 320, 9, 0.12, 'nudenet_v3', suffix ),
                    cache.person_cache_path_for( DIGEST, 9, 'yolo11_seg', {}, suffix ),
                }
                self.assertTrue( seen.isdisjoint( artifacts ) )
                seen.update( artifacts )
                self.assertEqual( feedback.preview_offset( os.path.basename( paths['final'] ) ), start )

    def test_checkpoint_and_complete_cache_only_match_their_own_window( self ):
        pairs = ( (30.0, 8.0), (math.nextafter( 30.0, math.inf ), 8.0),
                  (30.0, math.nextafter( 8.0, math.inf )), (5e-324, 2e-6) )
        facts = { 'duration': 60.0, 'fps': 30 }
        self.enterContext( shipped() )
        ctx = estimate.context()
        size, = ctx['sizes']
        fps, backend, floor = ctx['sample_fps'], ctx['backend'], ctx['min_prob']
        for order in ( pairs, pairs[::-1] ):
            with tempfile.TemporaryDirectory() as folder, patch.object( cache, 'VID_HASH_DIR', folder ):
                for i, (start, bound) in enumerate( order ):
                    suffix = video.preview_suffix_for_slice( 30, 1800, True, bound, start, False )
                    path = cache.box_hash_path_for( DIGEST, size, fps, floor, backend, suffix )
                    settings = dict( ctx, preview=True, preview_start=start, preview_max=bound, preview_random=False )
                    self.assertEqual( estimate._video_window( facts, settings ), (bound, suffix) )
                    self.assertEqual( estimate.cache_state( DIGEST, facts, settings ), 'fresh' )
                    hashed.write_checkpoint( [], 1, 0.1, path )
                    self.assertEqual( betatv.detection_cache_state( DIGEST, [size], fps, suffix ), 'partial' )
                    self.assertEqual( estimate.cache_state( DIGEST, facts, settings ), 'partial' )
                    for other_start, other_bound in order[i+1:]:
                        other = dict( settings, preview_start=other_start, preview_max=other_bound )
                        self.assertEqual( estimate.cache_state( DIGEST, facts, other ), 'fresh' )
                    hashed.write_json( [], path )
                    self.assertEqual( betatv.detection_cache_state( DIGEST, [size], fps, suffix ), 'cached' )
                    self.assertEqual( estimate.cache_state( DIGEST, facts, settings ), 'cached' )

    def test_exact_end_canonicalization_does_not_round_a_shorter_bound( self ):
        suffix = cache.preview_cache_suffix
        self.assertEqual( suffix( False, 52.0, 8.0, 60.0 ), '' )
        self.assertEqual( suffix( True, 52.0, 8.0, 60.0 ), '-preview@52.0s+all' )
        self.assertEqual( suffix( True, 52.0, 8.04, 60.0 ), '-preview@52.0s+all' )
        close = math.nextafter( 8.0, 0 )
        self.assertEqual( 52.0 + close, 60.0 )
        self.assertEqual( cache.parse_preview_suffix( suffix( True, 52.0, close, 60.0 ) )['preview_seconds'], close )
        start, unlimited = video.resolve_preview_slice( 30, 1800, True, close, 60.0 )
        self.assertEqual( video.preview_suffix_for_slice( 30, 1800, True, close, start, unlimited ), '-preview+all' )

    def test_exponents_round_trip_in_names_and_archived_names_still_parse( self ):
        suffix = cache.preview_cache_suffix( True, 5e-324, 2e-6, 60.0 )
        self.assertLess( len( suffix ), 58 )
        self.assertEqual( cache.parse_preview_suffix( suffix ), {
            'offset_seconds': 5e-324, 'preview_seconds': 2e-6, 'to_end': False, 'length_known': True,
        } )
        name = cache.video_output_basename( 'clip', DIGEST, [320], 9, 'a', 'b', 'c',
                                            suffix, 'variant-a', '-reverse' ) + '.mp4'
        self.assertEqual( feedback.preview_offset( name ), 5e-324 )
        scan = cache.shot_cut_path_for( DIGEST, 9, 0.4, suffix, 2e-6 )
        parsed = cache.parse_shot_cut_path( scan )
        self.assertEqual( (parsed['offset_seconds'], parsed['max_seconds'], parsed['preview_suffix']),
                          (5e-324, 2e-6, suffix) )
        self.assertEqual( cache.longest_preview_suffix( (suffix, '-preview+0.1s') ), None )
        self.assertEqual( cache.parse_preview_suffix( '-preview@30.0s' )['offset_seconds'], 30.0 )
        for bad in ( '-preview@1.2.3s', '-preview@1e999s', '-preview+2e-s', '-preview+1s\n' ):
            self.assertIsNone( cache.parse_preview_suffix( bad ) )

    def test_random_draw_can_be_pinned_exactly( self ):
        source = SimpleNamespace( vid_fps=30, num_frames=1800, transcoded=False, width=160, height=90 )
        draw = math.nextafter( 30.0, math.inf )
        log = Mock()
        with patch.multiple( betaconfig, preview_start_seconds=None, preview_random_slice=True ), \
                patch( 'random.uniform', return_value=draw ) as uniform:
            start, unlimited = betatv._resolve_preview_slice( 'clip', source, True, 8.0, log )
        uniform.assert_called_once_with( 0.0, 52.0 )
        text = log.info.call_args.args[0]
        pinned = float( text.split( 'preview_start_seconds = ' )[1].split( ']' )[0] )
        self.assertEqual( start, draw )
        self.assertEqual( video.resolve_preview_slice( 30, 1800, True, 8.0, pinned ), (start, unlimited) )
        paths = betatv._build_paths( 'out', 'clip', DIGEST, [320], True, start, 8.0, 60 )
        stats = betatv._stats_record( 'clip', paths, True, start, 0, 0, 0, [320], None, source, {}, {} )
        self.assertEqual( stats['preview_offset_seconds'], draw )

    def test_estimate_uses_frame_count_to_clamp_and_only_assumes_fixed_start_when_known( self ):
        info = { 'width': '160', 'height': '90', 'avg_frame_rate': '30000/1001',
                 'duration': '1.034367', 'nb_frames': '31' }
        facts = estimate.stream_facts( 'clip.mp4', lambda _: info )
        ctx = { 'preview': True, 'preview_max': 0.1, 'preview_start': 1.0 }
        fps, frames = 30000 / 1001, 31
        start, unlimited = video.resolve_preview_slice( fps, frames, True, 0.1, 1.0 )
        self.assertEqual( estimate._scan_window( facts, ctx ), (start, 0.1) )
        self.assertEqual( estimate._video_window( facts, ctx )[1],
                          video.preview_suffix_for_slice( fps, frames, True, 0.1, start, unlimited ) )
        self.assertEqual( estimate._video_window( facts, dict( ctx, preview_start=None ) ), (0.1, None) )
        self.assertEqual( estimate._video_window( facts, dict( ctx, preview_start=None, preview_random=False ) ),
                          (0.1, '-preview+0.1s') )
        self.assertEqual( estimate._video_window( facts, dict( ctx, preview_start=None, preview_max=2 ) ),
                          (frames / fps, '-preview+all') )

    def test_replay_refuses_a_scan_stored_under_an_older_rounded_alias( self ):
        with tempfile.TemporaryDirectory() as folder, patch.object( betaconst, 'shot_cut_dir', folder ):
            start, bound = 30.04, 8.04
            exact = cache.preview_cache_suffix( True, start, bound, 60 )
            aliases = ('-preview@30.0s+8.04s', '-preview@30.04s+8.0s', '-preview@30.04s+all')
            for suffix in (*aliases, exact):
                path = cache.shot_cut_path_for( DIGEST, 9, 0.4, suffix, bound, preview_offset_seconds=start )
                hashed.write_json( [2.0], path )
            for suffix in aliases:
                self.assertIsNone( video.cached_shot_cuts( DIGEST, 9, 0.4, 60, suffix, require_preview_suffix=True ) )
            found = video.cached_shot_cuts( DIGEST, 9, 0.4, 60, exact, require_preview_suffix=True )
            self.assertEqual( (found.cuts, found.offset_seconds, found.scanned_seconds), ([2.0], start, bound) )
            old_name = '-preview@30.0s'
            hashed.write_json( [], cache.shot_cut_path_for( DIGEST, 9, 0.4, old_name, 8.0 ) )
            old = video.cached_shot_cuts( DIGEST, 9, 0.4, 60, old_name, require_preview_suffix=True )
            self.assertEqual( (old.cuts, old.offset_seconds, old.scanned_seconds), ([], 30.0, 8.0) )

    def test_strict_replay_distinguishes_full_and_to_end_even_without_duration( self ):
        with tempfile.TemporaryDirectory() as folder, patch.object( betaconst, 'shot_cut_dir', folder ):
            def read( suffix, duration ):
                return video.cached_shot_cuts( DIGEST, 9, 0.4, duration, suffix, require_preview_suffix=True )

            complete = cache.shot_cut_path_for( DIGEST, 9, 0.4 )
            bounded = cache.shot_cut_path_for( DIGEST, 9, 0.4, '-preview@52.0s+all', 8.0 )
            unbounded = cache.shot_cut_path_for( DIGEST, 9, 0.4, '-preview+all' )
            malformed = cache.shot_cut_path_for( DIGEST, 9, 0.4, '-preview@1e999s+all', preview_offset_seconds=1.0 )
            for path, cuts in ((complete, [1.5]), (bounded, [2.0]), (unbounded, [3.0]), (malformed, [4.0])):
                hashed.write_json( cuts, path )
            for duration in (None, 60.0):
                with self.subTest( duration=duration ):
                    full = read( '', duration )
                    self.assertEqual( (full.cuts, full.scanned_seconds, full.is_whole_file), ([1.5], duration, True) )
                    self.assertEqual( read( '-preview+all', duration ).cuts, [3.0] )
                    self.assertIsNone( read( '-preview@1e999s+all', duration ) )
            self.assertIsNone( cache.parse_shot_cut_path( malformed ) )
            self.assertIsNone( read( '-preview@52.0s+all', None ) )
            self.assertEqual( read( '-preview@52.0s+all', 60 ).cuts, [2.0] )
            os.unlink( complete )
            hashed.write_json( [5.0], cache.shot_cut_path_for( DIGEST, 9, 0.4, preview_max_seconds=60 ) )
            self.assertIsNone( read( '', None ) )
            self.assertIsNone( read( '', 60 ) )

    def test_person_and_render_checkpoints_stay_with_their_windows( self ):
        starts = (0.0, 5e-324)
        for order in (starts, starts[::-1]):
            with tempfile.TemporaryDirectory() as folder, patch.object( cache, 'VID_HASH_DIR', folder ):
                for start in order:
                    suffix = cache.preview_cache_suffix( True, start, 2e-6, 60 )
                    path = cache.person_cache_path_for( DIGEST, 9, 'yolo11_seg', {}, suffix )
                    self.assertFalse( Path( path ).exists() )
                    self.assertEqual( analyze_person_windows.parse_person_cache_name( Path( path ).name )['suffix'], suffix )
                    person.save_cache( path, [start], [] )
                    self.assertEqual( person.load_cache( path ), ([start], []) )
                    paths = betatv._build_paths( folder, 'clip', DIGEST, [320], True, start, 2e-6, 60 )
                    self.assertEqual( cache.partial_outputs( paths['final'] ), [] )
                    plan, = render.plan_chunks( paths['intermediate'], 30, 1800, True, False, start, 2e-6 )
                    Path( plan.path ).touch()
                    render._write_chunk_metadata( plan, 1 )
                    self.assertEqual( cache.partial_outputs( paths['final'] ), [plan.path, plan.meta_path] )

    def test_long_unicode_source_names_fit_in_one_output_folder( self ):
        suffix = cache.preview_cache_suffix( True, math.nextafter( 30.0, math.inf ),
                                             math.nextafter( 8.0, math.inf ), 60 )
        with tempfile.TemporaryDirectory() as folder:
            names = []
            for ending, digest in (('a', DIGEST), ('b', DIGEST), ('c', 'a' * 16)):
                stem = '\u00e9' * 96 + ending
                final, intermediate = cache.video_output_paths( folder, stem, digest, [320], 9,
                                                               'abcd1234', 'abcd1234', 'abcd', suffix )
                plan, = render.plan_chunks( intermediate, 30, 1800, True, False, 30.0, 8.0 )
                for path in (final, intermediate, plan.path, plan.meta_path):
                    self.assertEqual( Path( path ).parent, Path( folder ) )
                    Path( path ).touch()
                render._write_chunk_metadata( plan, 240 )
                fields = cache.parse_video_output_basename( Path( final ).stem )
                self.assertEqual( (fields['hash'], fields['tail']), (digest, suffix) )
                names.append( final )
            self.assertEqual( len( set( names ) ), 3 )
