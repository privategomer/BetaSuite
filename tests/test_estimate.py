"""
test_estimate.py - time estimates from earlier runs' timings.

Covers betautils_estimate's arithmetic (which runs count, the rates, a
file's seconds, the preview window) and betautils_serve_estimate's
answer for job.estimate (cache state, unknown rates, look_seen), with
synthetic timings and a fake stream probe: no video, no catalog, no
clock.
"""

import os
import shutil
import tempfile
import unittest
from unittest import mock

import betautils_estimate as bu_estimate
import betautils_serve_estimate as bu_serve_estimate

IDENTITY = { 'backend': 'nudenet_v3', 'variant': '320n', 'sizes': [ 320 ], 'gpu': True, 'nn_batch_size': 4,
             'reverse': False, 'preset': 'fast' }


def timing( detect=10.0, render=20.0, total=32.0, cache='fresh', sampled=500, rendered=3000, width=1920,
            height=1080, **identity ):
    ident = dict( IDENTITY )
    ident.update( identity )
    return { 'detect_seconds': detect, 'render_seconds': render, 'total_seconds': total, 'detect_cache': cache,
             'sampled_frames': sampled, 'rendered_frames': rendered, 'width': width, 'height': height,
             'identity': ident }


class TestRates( unittest.TestCase ):

    def test_rates_from_one_matching_run( self ):
        rates = bu_estimate.rates( [ timing() ], IDENTITY )
        self.assertEqual( rates['detect'], 50.0 )
        self.assertEqual( rates['render'], 3000 * 1920 * 1080 / 20.0 )
        self.assertEqual( rates['overhead'], 2.0 )
        self.assertEqual( ( rates['detect_runs'], rates['render_runs'] ), ( 1, 1 ) )

    def test_no_runs_gives_no_rates( self ):
        rates = bu_estimate.rates( [], IDENTITY )
        self.assertEqual( ( rates['detect'], rates['render'], rates['overhead'] ), ( None, None, 0.0 ) )

    def test_the_median_of_the_matching_runs( self ):
        rates = bu_estimate.rates( [ timing( detect=10.0 ), timing( detect=5.0 ), timing( detect=50.0 ) ], IDENTITY )
        self.assertEqual( rates['detect'], 50.0 )

    def test_cached_or_resumed_detection_says_nothing_about_detect_speed( self ):
        rates = bu_estimate.rates( [ timing( cache='cached', detect=0.1 ), timing( cache='partial', detect=1.0 ) ],
                                   IDENTITY )
        self.assertIsNone( rates['detect'] )
        self.assertEqual( rates['render_runs'], 2, "their render still counts" )

    def test_another_model_or_size_is_not_compared_for_detection( self ):
        for field, value in ( ( 'variant', '640m' ), ( 'sizes', [ 640 ] ), ( 'gpu', False ), ( 'backend', 'x' ),
                              ( 'nn_batch_size', 2 ), ( 'reverse', True ) ):
            rates = bu_estimate.rates( [ timing( **{ field: value } ) ], IDENTITY )
            self.assertIsNone( rates['detect'], field )

    def test_another_preset_or_gpu_is_not_compared_for_render( self ):
        for field, value in ( ( 'preset', 'ultrafast' ), ( 'gpu', False ) ):
            self.assertIsNone( bu_estimate.rates( [ timing( **{ field: value } ) ], IDENTITY )['render'], field )
        self.assertIsNotNone( bu_estimate.rates( [ timing( variant='640m' ) ], IDENTITY )['render'],
                              "the model does not change render speed" )

    def test_only_the_most_recent_runs_count( self ):
        recent = [ timing( detect=10.0 ) ] * bu_estimate.RECENT_RUNS
        rates = bu_estimate.rates( recent + [ timing( detect=1.0 ) ] * 50, IDENTITY )
        self.assertEqual( rates['detect'], 50.0 )
        self.assertEqual( rates['detect_runs'], bu_estimate.RECENT_RUNS )

    def test_unusable_timings_are_skipped( self ):
        rates = bu_estimate.rates( [ None, 'x', timing( detect=0, render=0 ), timing( width=0 ),
                                     timing( sampled=0 ) ], IDENTITY )
        self.assertEqual( rates['detect_runs'], 1 )
        self.assertEqual( rates['render_runs'], 1, "only the one with no samples still has a render" )

    def test_overhead_is_never_negative( self ):
        self.assertEqual( bu_estimate.rates( [ timing( total=1.0 ) ], IDENTITY )['overhead'], 0.0 )


class TestFileSeconds( unittest.TestCase ):

    MEASURED = { 'detect': 50.0, 'render': 1920 * 1080 * 150.0, 'overhead': 2.0 }

    def work( self, **fields ):
        out = { 'seconds': 100.0, 'fps': 30.0, 'width': 1920, 'height': 1080, 'sample_fps': 5.0, 'sizes': 1,
                'detect_cache': 'fresh' }
        out.update( fields )
        return out

    def test_detect_render_and_overhead_add_up( self ):
        # 500 samples at 50/s, 3000 frames at 150/s, 2 s overhead
        self.assertAlmostEqual( bu_estimate.file_seconds( self.work(), self.MEASURED ), 10.0 + 20.0 + 2.0 )

    def test_every_size_is_detected( self ):
        self.assertAlmostEqual( bu_estimate.file_seconds( self.work( sizes=2 ), self.MEASURED ), 20.0 + 20.0 + 2.0 )

    def test_a_cached_detection_costs_nothing_and_needs_no_detect_rate( self ):
        measured = dict( self.MEASURED, detect=None )
        self.assertAlmostEqual( bu_estimate.file_seconds( self.work( detect_cache='cached' ), measured ), 22.0 )

    def test_a_partial_detection_is_charged_in_full( self ):
        self.assertAlmostEqual( bu_estimate.file_seconds( self.work( detect_cache='partial' ), self.MEASURED ), 32.0 )

    def test_render_scales_with_the_frame_area( self ):
        seconds = bu_estimate.file_seconds( self.work( width=3840, height=2160 ), self.MEASURED )
        self.assertAlmostEqual( seconds, 10.0 + 80.0 + 2.0 )

    def test_a_missing_rate_gives_no_estimate( self ):
        self.assertIsNone( bu_estimate.file_seconds( self.work(), dict( self.MEASURED, detect=None ) ) )
        self.assertIsNone( bu_estimate.file_seconds( self.work(), dict( self.MEASURED, render=None ) ) )


class TestWindow( unittest.TestCase ):

    def test_a_full_run_is_the_whole_file( self ):
        self.assertEqual( bu_estimate.window_seconds( 600, False, 20 ), 600.0 )

    def test_a_preview_is_its_slice_or_the_file_when_shorter( self ):
        self.assertEqual( bu_estimate.window_seconds( 600, True, 20 ), 20.0 )
        self.assertEqual( bu_estimate.window_seconds( 12, True, 20 ), 12.0 )

    def test_a_preview_with_no_length_is_the_whole_file( self ):
        self.assertEqual( bu_estimate.window_seconds( 600, True, 0 ), 600.0 )


class TestTimingFor( unittest.TestCase ):

    def test_counts_the_work_of_every_size( self ):
        out = bu_estimate.timing_for( 1.23456, 2.0, 3.5, 'fresh', 10.0, 5, [ 320, 640 ], 1920, 1080, 30.0, IDENTITY )
        self.assertEqual( out['sampled_frames'], 100 )
        self.assertEqual( out['rendered_frames'], 300 )
        self.assertEqual( out['detect_seconds'], 1.235 )
        self.assertEqual( out['identity'], IDENTITY )
        self.assertIsNot( out['identity'], IDENTITY )


def probe( width='1920', height='1080', rate='30/1', duration='100.0' ):
    return lambda path: { 'width': width, 'height': height, 'avg_frame_rate': rate, 'duration': duration }


class TestStreamFacts( unittest.TestCase ):

    def test_reads_ffprobe_fields( self ):
        self.assertEqual( bu_serve_estimate.stream_facts( 'x', probe( rate='30000/1001' ) ),
                          { 'duration': 100.0, 'fps': 30000 / 1001, 'width': 1920.0, 'height': 1080.0 } )

    def test_duration_from_the_frame_count_when_the_stream_has_none( self ):
        facts = bu_serve_estimate.stream_facts(
            'x', lambda path: { 'width': '10', 'height': '10', 'avg_frame_rate': '25/1', 'nb_frames': '250' } )
        self.assertEqual( facts['duration'], 10.0 )

    def test_an_unreadable_file_has_no_facts( self ):
        with mock.patch( 'betautils_video.probe_duration_seconds', return_value=None ):
            self.assertIsNone( bu_serve_estimate.stream_facts( 'x', lambda path: {} ) )
            self.assertIsNone( bu_serve_estimate.stream_facts( 'x', probe( rate='0/0' ) ) )
            self.assertIsNone( bu_serve_estimate.stream_facts( 'x', probe( width='' ) ) )
            self.assertIsNone( bu_serve_estimate.stream_facts( 'x', probe( height='0' ) ) )


class TestAnswer( unittest.TestCase ):

    CTX = { 'identity': IDENTITY, 'preview': False, 'preview_max': 20, 'sample_fps': 5.0, 'sizes': [ 320 ],
            'backend': 'nudenet_v3', 'min_prob': 0.2, 'censor_key': 'abc' }

    def answer( self, files=( '/a.mp4', ), ctx=None, timings=None, hash_of=None, seen=None, facts=None ):
        return bu_serve_estimate.answer(
            list( files ), ctx or self.CTX, [ timing() ] if timings is None else timings,
            hash_of or ( lambda path: None ), seen or ( lambda key: False ), facts or probe() )

    def test_a_file_from_history( self ):
        out = self.answer()
        # 500 samples / 50 per s, 3000 frames / 150 per s, 2 s overhead
        self.assertEqual( out['files'], [ { 'seconds': 32.0, 'detect_cache': 'fresh' } ] )
        self.assertEqual( out['seconds'], 32.0 )
        self.assertEqual( out['basis'], 'history' )
        self.assertEqual( out['runs'], { 'detect': 1, 'render': 1 } )

    def test_files_add_up( self ):
        self.assertEqual( self.answer( files=( '/a.mp4', '/b.mp4' ) )['seconds'], 64.0 )

    def test_no_history_says_so( self ):
        out = self.answer( timings=[] )
        self.assertEqual( ( out['seconds'], out['basis'] ), ( None, 'none' ) )
        self.assertEqual( out['files'][0]['seconds'], None )

    def test_render_history_alone_is_history_and_estimates_a_cached_file( self ):
        out = self.answer( timings=[ timing( cache='cached', detect=0.1 ) ], hash_of=lambda path: 'h',
                           ctx=dict( self.CTX, sample_fps=None ) )
        self.assertEqual( out['basis'], 'history' )
        self.assertEqual( out['runs'], { 'detect': 0, 'render': 1 } )
        self.assertIsNone( out['seconds'], "a fresh detection needs a rate no run gave" )

    def test_one_unreadable_file_leaves_the_total_unknown( self ):
        calls = iter( [ probe()( 'a' ), {} ] )
        with mock.patch( 'betautils_video.probe_duration_seconds', return_value=None ):
            out = self.answer( files=( '/a.mp4', '/b.mp4' ), facts=lambda path: next( calls ) )
        self.assertEqual( out['files'][0]['seconds'], 32.0 )
        self.assertEqual( out['files'][1], { 'seconds': None, 'detect_cache': None } )
        self.assertIsNone( out['seconds'] )

    def test_a_preview_is_its_slice( self ):
        out = self.answer( ctx=dict( self.CTX, preview=True ) )
        # 100 samples / 50, 600 frames / 150, 2 s overhead
        self.assertEqual( out['seconds'], 8.0 )

    def test_look_seen_asks_for_the_jobs_censor_key( self ):
        asked = []
        self.assertTrue( self.answer( seen=lambda key: asked.append( key ) or True )['look_seen'] )
        self.assertEqual( asked, [ 'abc' ] )
        self.assertFalse( self.answer()['look_seen'] )


class TestCacheState( unittest.TestCase ):

    CTX = dict( TestAnswer.CTX, sizes=[ 320, 640 ] )
    FACTS = { 'duration': 100.0, 'fps': 30.0, 'width': 1920.0, 'height': 1080.0 }

    def setUp( self ):
        self.dir = tempfile.mkdtemp( prefix='estimate-cache-' )
        self.addCleanup( shutil.rmtree, self.dir, True )
        patcher = mock.patch( 'betautils_cache_paths.box_hash_path_for',
                              side_effect=lambda digest, size, *rest: os.path.join( self.dir, '%s-%d.json'%( digest, size ) ) )
        patcher.start()
        self.addCleanup( patcher.stop )

    def touch( self, name ):
        with open( os.path.join( self.dir, name ), 'w' ) as handle:
            handle.write( '[]' )

    def state( self, digest='h', ctx=None ):
        return bu_serve_estimate.cache_state( digest, self.FACTS, ctx or self.CTX )

    def test_fresh_partial_and_cached( self ):
        self.assertEqual( self.state(), 'fresh' )
        self.touch( 'h-320.json' )
        self.assertEqual( self.state(), 'partial' )
        self.touch( 'h-640.json' )
        self.assertEqual( self.state(), 'cached' )

    def test_a_checkpoint_is_partial( self ):
        with mock.patch( 'betautils_hash.has_checkpoint', side_effect=lambda path: path.endswith( '640.json' ) ):
            self.assertEqual( self.state(), 'partial' )

    def test_an_unknown_file_or_a_preview_is_fresh( self ):
        self.touch( 'h-320.json' )
        self.touch( 'h-640.json' )
        self.assertEqual( self.state( digest=None ), 'fresh' )
        self.assertEqual( self.state( ctx=dict( self.CTX, preview=True ) ), 'fresh' )


class TestPreviewOverridesWhileBusy( unittest.TestCase ):

    BASE = dict( TestAnswer.CTX, identity=dict( IDENTITY, preset='fast' ),
                 encode_preset='fast', preview_encode_preset='ultrafast' )

    def test_preview_overrides_apply_over_the_busy_settings( self ):
        with mock.patch( 'betaconfig.preview_encode_preset', 'superfast', create=True ):
            out = bu_serve_estimate._with_preview_overrides(
                self.BASE, { ( 'preview_mode_enabled', ): True, ( 'preview_max_seconds', ): 30 } )
        self.assertEqual( ( out['preview'], out['preview_max'], out['identity']['preset'] ), ( True, 30, 'ultrafast' ) )
        self.assertEqual( self.BASE['identity']['preset'], 'fast', "the busy settings are not changed" )

    def test_other_overrides_are_not_applied( self ):
        out = bu_serve_estimate._with_preview_overrides( self.BASE, { ( 'encode_preset', ): 'slow' } )
        self.assertEqual( out, self.BASE )


class TestVideoProfileEstimate( unittest.TestCase ):

    def setUp( self ):
        import betaconfig
        from betautils_cache_paths import box_hash_path_for

        self.scratch = self.enterContext( tempfile.TemporaryDirectory() )
        self.enterContext( mock.patch( 'betautils_cache_paths.VID_HASH_DIR', self.scratch ) )
        self.enterContext( mock.patch( 'betaconst.shot_cut_dir', self.scratch ) )
        self.enterContext( mock.patch.dict( betaconfig.detector_backend, {
            'selected': 'nudenet_v3',
            'nudenet_v3': { 'picture_sizes': [ 320, 640 ], 'model_variant': '320n', 'profiles': {
                'default': 'scene', 'match_on': 'cuts_per_min', 'variants': {
                    'scene': { 'video_censor_fps': 6 },
                    'quick_cut': { 'video_censor_fps': 18, 'min_cuts_per_min': 40 },
                },
            } },
        } ) )
        for name, value in { 'video_censor_fps': 10, 'force_structure_profile': None,
                             'default_profile_enabled': True, 'shot_cut_detection_enabled': True,
                             'shot_cut_threshold': 0.5, 'profile_by_path_pattern': {},
                             'profile_by_source_dir': {}, 'preview_mode_enabled': False }.items():
            self.enterContext( mock.patch.object( betaconfig, name, value ) )
        for name in ( 'BETASUITE_DETECTOR_BACKEND_OVERRIDE', 'BETASUITE_DETECTOR_VARIANT_OVERRIDE' ):
            self.enterContext( mock.patch.dict( os.environ, { name: '' } ) )
        self.raw_path = box_hash_path_for

    def write_raw( self, digest, size, fps, suffix='' ):
        from betautils_hash import write_json
        write_json( [], self.raw_path( digest, size, fps, 0.15, 'nudenet_v3', suffix ) )

    def write_scan( self, digest, cuts, suffix='', bound=None, threshold=0.5 ):
        from betautils_cache_paths import shot_cut_path_for
        from betautils_hash import write_json
        write_json( cuts, shot_cut_path_for( digest, 10, threshold, suffix, bound ) )

    def estimate( self, ctx, files=( '/a.mp4', ), **kwargs ):
        rows = [ timing( **ctx['identity'] ) ]
        with mock.patch( 'betautils_video.shot_cuts_for_source', side_effect=AssertionError( 'new scan' ) ), \
                mock.patch( 'betautils_estimate.file_seconds', wraps=bu_estimate.file_seconds ) as cost:
            out = bu_serve_estimate.answer( files, ctx, rows, lambda path: os.path.basename( path ),
                                            lambda key: False, probe( duration='60' ), **kwargs )
        return [ call.args[0]['sample_fps'] for call in cost.call_args_list ], out

    def test_forced_profile_keeps_its_rate_and_exact_cache_key_after_restoring_settings( self ):
        import betautils_detector as detector

        with mock.patch( 'betaconfig.force_structure_profile', 'quick_cut' ), \
                mock.patch( 'betaconfig.global_min_prob', 0.15 ):
            profile, _ = detector.declared_profile_selection( '/a.mp4' )
            runtime_rate = detector.get_profile_sample_fps( profile )
            ctx = bu_serve_estimate.context()
            self.write_raw( 'a.mp4', 320, runtime_rate )
            self.write_raw( 'a.mp4', 640, 10 )
        with mock.patch( 'betaconfig.video_censor_fps', 12 ), mock.patch( 'betaconfig.global_min_prob', 0.4 ):
            rates, out = self.estimate( ctx )
        self.assertEqual( rates, [ 18 ] )
        self.assertEqual( out['files'][0]['detect_cache'], 'partial' )
        self.write_raw( 'a.mp4', 640, runtime_rate )
        self.assertEqual( self.estimate( ctx )[1]['files'][0]['detect_cache'], 'cached' )

    def test_unknown_measured_rate_cannot_hit_even_when_global_rate_is_cached( self ):
        with mock.patch( 'betaconfig.global_min_prob', 0.15 ):
            ctx = bu_serve_estimate.context()
        for size in ctx['sizes']:
            self.write_raw( 'a.mp4', size, 10 )
        rates, out = self.estimate( ctx )
        self.assertEqual( rates, [ 18 ], 'the time estimate allows for the densest possible sampling' )
        self.assertEqual( out['files'][0]['detect_cache'], 'fresh' )

    def test_pin_path_and_watched_folder_use_the_saved_rules_in_a_mixed_estimate( self ):
        import betaconfig
        from betautils_catalog_types import RunTypes

        folders = { 'fast': 'quick_cut', 'fast/slow': 'scene' }
        files = ( '/watch/fast/pin.mp4', '/watch/fast/path.mp4', '/watch/fast/clip.mp4',
                  '/watch/fast/slow/nested.mp4', '/elsewhere/measured.mp4' )
        types = RunTypes( lambda digest: 'scene' if digest == 'pin.mp4' else None, lambda path: [ '/watch' ] )
        with mock.patch.multiple( betaconfig, profile_by_path_pattern={ 'path.mp4': 'scene' },
                                  profile_by_source_dir=folders, global_min_prob=0.15 ):
            base = bu_serve_estimate.context()
            with mock.patch( 'betaconfig.force_structure_profile', 'quick_cut' ):
                forced = bu_serve_estimate.context()
            folders['fast'] = 'scene'
        self.write_scan( 'measured.mp4', list( range( 1, 45 ) ) )
        self.write_raw( 'pin.mp4', 320, 6 )
        self.write_raw( 'clip.mp4', 640, 18 )
        for size in ( 320, 640 ):
            self.write_raw( 'measured.mp4', size, 18 )
        busy = bu_serve_estimate._with_preview_overrides( base, { ( 'force_structure_profile', ): 'scene' } )
        rates, out = self.estimate( busy, files, types=types )
        self.assertEqual( rates, [ 6, 6, 18, 6, 18 ] )
        self.assertEqual( [ row['detect_cache'] for row in out['files'] ],
                          [ 'partial', 'fresh', 'partial', 'fresh', 'cached' ] )
        self.assertEqual( self.estimate( forced, files, types=types )[0], [ 6, 18, 18, 18, 18 ] )

    def test_fixed_preview_uses_only_an_exact_current_scan_and_random_never_hits_it( self ):
        with mock.patch.multiple( __import__( 'betaconfig' ), global_min_prob=0.15, preview_mode_enabled=True,
                                  preview_max_seconds=8, preview_start_seconds=5 ):
            ctx = bu_serve_estimate.context()
        suffix = '-preview@5.0s+8.0s'
        self.write_scan( 'a.mp4', [] )
        self.write_scan( 'a.mp4', [], suffix, 12 )
        self.write_scan( 'a.mp4', [], suffix, 8, threshold=0.4 )
        for size in ( 320, 640 ):
            self.write_raw( 'a.mp4', size, 6, suffix )
        self.assertEqual( self.estimate( ctx )[0], [ 18 ] )
        self.write_scan( 'a.mp4', [ True ], suffix, 8 )
        self.assertEqual( self.estimate( ctx )[0], [ 18 ], 'a corrupt scan cannot resolve a rate' )
        self.write_scan( 'a.mp4', [], suffix, 8 )
        rates, out = self.estimate( ctx )
        self.assertEqual( rates, [ 6 ], 'an empty cached scan is a measured zero' )
        self.assertEqual( out['files'][0]['detect_cache'], 'cached' )
        random = dict( ctx, preview_start=None, preview_random=True )
        rates, out = self.estimate( random )
        self.assertEqual( rates, [ 18 ] )
        self.assertEqual( out['files'][0]['detect_cache'], 'fresh' )

    def test_disabled_scan_uses_the_runtime_fallback_even_with_an_exact_prior_scan( self ):
        with mock.patch.multiple( __import__( 'betaconfig' ), global_min_prob=0.15, shot_cut_detection_enabled=False ):
            ctx = bu_serve_estimate.context()
        self.write_scan( 'a.mp4', list( range( 1, 45 ) ) )
        for size in ( 320, 640 ):
            self.write_raw( 'a.mp4', size, 6 )
        rates, out = self.estimate( ctx )
        self.assertEqual( rates, [ 6 ] )
        self.assertEqual( out['files'][0]['detect_cache'], 'cached' )

    def test_render_only_probe_plan_when_detection_is_cached_or_has_comparable_history( self ):
        with mock.patch.multiple( __import__( 'betaconfig' ), global_min_prob=0.15, force_structure_profile='scene' ):
            ctx = bu_serve_estimate.context()
        for size in ( 320, 640 ):
            self.write_raw( 'a.mp4', size, 6 )
        plan = { 'videos': {}, 'missing': set() }
        bu_serve_estimate.answer( [ '/a.mp4' ], ctx, [], lambda path: 'a.mp4', lambda key: False,
                                  probe(), probe_plan=plan )
        self.assertEqual( plan, { 'videos': { '/a.mp4': ( 6, 'a.mp4' ) }, 'missing': { 'render' } } )
        plan = { 'videos': {}, 'missing': set() }
        comparable = timing( render=0, **ctx['identity'] )
        bu_serve_estimate.answer( [ '/b.mp4' ], ctx, [ comparable ], lambda path: None, lambda key: False,
                                  probe(), probe_plan=plan )
        self.assertEqual( plan['missing'], { 'render' } )


class TestCatalogEstimateIdentity( unittest.TestCase ):

    def test_a_replaced_file_does_not_get_the_older_content_hash( self ):
        from pathlib import Path
        from types import SimpleNamespace
        from betautils_catalog_index import Index, Stat
        from betautils_catalog_store import Store

        folder = Path( self.enterContext( tempfile.TemporaryDirectory() ) )
        path = folder / 'clip.mp4'
        path.write_bytes( b'old content' )
        store = Store( str( folder / 'catalog.sqlite3' ) )
        self.addCleanup( store.close )
        index = Index( store )
        index.record_hash( str( path ), Stat.of( path.stat() ), 'old', None )
        catalog = SimpleNamespace( store=store )
        self.assertEqual( bu_serve_estimate._catalog_digest( catalog, str( path ) ), 'old' )
        path.write_bytes( b'different content' )
        self.assertIsNone( bu_serve_estimate._catalog_digest( catalog, str( path ) ) )
        self.assertEqual( index.location_hash( str( path ) ), 'old', 'estimating never updates the catalog' )


if __name__ == '__main__':
    unittest.main()
