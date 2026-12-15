"""Person masks and checkpoints follow the exact sampling cadence."""

import math
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

import numpy as np

import betaconfig
import betaconst
import betatv
import betautils_cache_paths as cache
import betautils_hash as hashing
import betautils_log as log
import betautils_person as person
import betautils_storage as storage
import betautils_video as video
from tests import config_harness as harness
from tools.analysis import analyze_person_windows as analysis


BACKENDS = ( 'rf_detr_seg', 'yolo11_seg' )
RATES = ( 10, 10.00004 )
FRAME_COUNT = 60
SOURCE_FPS = 30
DIGEST = '0123456789abcdef'
MASK = np.full( ( 8, 8 ), 255, dtype=np.uint8 )


class Capture:
    """Tag each synthetic frame with its source index."""

    def set( self, _prop, position ):
        self.index = position - 1

    def grab( self ):
        self.index += 1
        return self.index < FRAME_COUNT

    def retrieve( self ):
        return True, np.full( ( 64, 64, 3 ), self.index, dtype=np.uint8 )

    def release( self ):
        pass


def mask_at( timestamp ):
    return dict( t=timestamp, x=0, y=0, w=60, h=60, score=0.9, mask=MASK, mask_box=( 0, 0, 60, 60 ) )


class TestPersonSampleRate( unittest.TestCase ):

    def setUp( self ):
        self.enterContext( harness.shipped() )
        self.enterContext( harness.environment( BETASUITE_PERSON_BACKEND_OVERRIDE=None,
                                                BETASUITE_PERSON_VARIANT_OVERRIDE=None ) )
        self.scratch = Path( self.enterContext( tempfile.TemporaryDirectory() ) )
        self.enterContext( mock.patch.object( cache, 'VID_HASH_DIR', str( self.scratch ) ) )
        self.enterContext( mock.patch.object( betaconst, 'run_key_dir', str( self.scratch ) ) )
        betaconfig.reverse['enabled'] = True
        betaconfig.reverse['person_windows']['enabled'] = True
        betaconfig.detection_prefetch_frames = 0
        betaconfig.detection_checkpoint_frames = 0

    def cases( self ):
        for backend in BACKENDS:
            betaconfig.person_backend = { 'selected': backend, backend: { 'batch_size': 1 } }
            for limit in ( None, 1.0 ):
                suffix = cache.preview_cache_suffix( limit is not None, 0, limit, 2 )
                for first, second in ( RATES, RATES[::-1] ):
                    yield backend, limit, suffix, first, second

    def run_pass( self, digest, fps, limit, suffix, stop=None ):
        def infer( frames, times, *_args ):
            if stop is not None and times[0] == 1 / fps:
                stop.set()
            return [ mask_at( t ) for frame, t in zip( frames, times ) if frame[0, 0, 0] == 2 ]

        source = SimpleNamespace( vid_fps=SOURCE_FPS, num_frames=FRAME_COUNT,
                                  open_capture=mock.Mock( side_effect=Capture ) )
        with mock.patch.object( person, 'get_session' ) as session, \
             mock.patch.object( person, 'persons_for_imgs', side_effect=infer ), \
             mock.patch.object( log, 'ProgressReporter' ), \
             mock.patch.object( video, 'iter_sampled_frames', wraps=video.iter_sampled_frames ) as sample:
            times, people = person.persons_for_video( source, 'source', digest, suffix, 0, limit,
                                                      mock.Mock(), fps, stop_event=stop )
        starts = [ call.kwargs['start_sample_index'] for call in sample.call_args_list ]
        self.assertEqual( len( starts ), session.call_count )
        self.assertEqual( len( starts ), source.open_capture.call_count )
        self.assert_samples( fps, limit, times, people )
        return starts

    def assert_samples( self, fps, limit, times, people ):
        expected = 10 if limit else 20
        if fps == RATES[1]:
            expected += 1
        self.assertEqual( [ index / fps for index in range( expected ) ], times )
        evidence = [ dict( t=1 / fps, class_id='face_masc', score=0.85, x=10, y=10, w=20, h=20, size=320 ) ]
        timeline = person.window_masks_for_video( times, people, evidence, 64, 64, fps )
        self.assertEqual( int( fps == RATES[1] ), len( people ) )
        self.assertEqual( int( fps == RATES[1] ), timeline.windowed_samples() )

    def test_cold_and_warm_runs_keep_both_sampling_rates( self ):
        for case, ( backend, limit, suffix, first, second ) in enumerate( self.cases() ):
            with self.subTest( backend=backend, suffix=suffix, first=first ):
                digest = f'{case:016x}'
                for fps, starts in ( ( first, [0] ), ( second, [0] ), ( first, [] ), ( second, [] ) ):
                    self.assertEqual( starts, self.run_pass( digest, fps, limit, suffix ) )

    def test_current_checkpoint_only_resumes_its_own_rate( self ):
        for case, ( backend, limit, suffix, first, second ) in enumerate( self.cases() ):
            with self.subTest( backend=backend, suffix=suffix, first=first ):
                digest = f'{case:016x}'
                path = cache.person_cache_path_for( digest, first, backend, person.identity(), suffix )
                checkpoint = Path( person.checkpoint_path_for( path ) )
                with self.assertRaises( person.Stopped ):
                    self.run_pass( digest, first, limit, suffix, threading.Event() )
                original = checkpoint.read_bytes()
                self.assertEqual( 2, person.load_checkpoint( checkpoint )[2] )
                self.assertEqual( [0], self.run_pass( digest, second, limit, suffix ) )
                self.assertEqual( original, checkpoint.read_bytes() )
                self.assertEqual( [2], self.run_pass( digest, first, limit, suffix ) )
                self.assertFalse( checkpoint.exists() )
                self.assertEqual( [], self.run_pass( digest, first, limit, suffix ) )
                self.assertEqual( [], self.run_pass( digest, second, limit, suffix ) )

    def test_legacy_masks_and_checkpoints_never_prove_their_rate( self ):
        for case, ( backend, limit, suffix, old_fps, new_fps ) in enumerate( self.cases() ):
            for finished in ( False, True ):
                with self.subTest( backend=backend, suffix=suffix, old_fps=old_fps, finished=finished ):
                    digest = f'{2 * case + int( finished ):016x}'
                    old_key = hashing.dictionary_hash( person.identity(), betaconst.legacy_person_cache_key_len )
                    # Pre-upgrade filenames used %g, even for masks sampled at 10.00004.
                    legacy = self.scratch / ( '%s-person-%s-%g-p%s%s.npz' % (
                        digest, backend, old_fps, old_key, suffix ) )
                    if not finished:
                        legacy = Path( person.checkpoint_path_for( str( legacy ) ) )
                    sample_count = 2
                    if finished:
                        sample_count = ( 10 if limit else 20 ) + int( old_fps == RATES[1] )
                    rows = [ mask_at( 1 / old_fps ) ] if old_fps == RATES[1] else []
                    person.save_cache( str( legacy ), [ i / old_fps for i in range( sample_count ) ], rows,
                                       next_index=None if finished else sample_count )
                    original = legacy.read_bytes()
                    self.assertEqual( [0], self.run_pass( digest, new_fps, limit, suffix ) )
                    self.assertEqual( [0], self.run_pass( digest, old_fps, limit, suffix ) )
                    self.assertEqual( original, legacy.read_bytes() )

    def test_runtime_paths_round_trip_through_existing_readers( self ):
        suffix = cache.preview_cache_suffix( True, 0.5, 1, 2 )
        for fps in ( 10, 10.00004, math.nextafter( 10.0, math.inf ), 1e-7, 1e20 ):
            for backend in BACKENDS:
                with self.subTest( fps=fps, backend=backend ):
                    path = Path( cache.person_cache_path_for( DIGEST, fps, backend, {}, suffix ) )
                    parsed = analysis.parse_person_cache_name( path.name )
                    self.assertIsNotNone( parsed )
                    self.assertEqual( ( DIGEST, backend, fps, suffix ),
                                      ( parsed['hash'], parsed['backend'], parsed['fps'], parsed['suffix'] ) )
                    self.assertTrue( storage.is_relocated_cache_file( 'vid_hashes', path.name ) )
                    self.assertTrue( ( self.scratch / f"person-{parsed['key']}.json" ).is_file() )
                    self.assertIsNone( analysis.parse_person_cache_name( path.name + '.checkpoint.npz' ) )

        legacy = f'{DIGEST}-person-yolo11_seg-10-pabcdef{suffix}.npz'
        self.assertEqual( 10, analysis.parse_person_cache_name( legacy )['fps'] )
        self.assertTrue( storage.is_relocated_cache_file( 'vid_hashes', legacy ) )
        foreign = f'{DIGEST}-person-yolo11_seg-10-pabcdefa{suffix}.npz'
        self.assertFalse( storage.is_relocated_cache_file( 'vid_hashes', foreign ) )
        integer_path = cache.person_cache_path_for( DIGEST, 10, 'yolo11_seg', {} )
        self.assertEqual( integer_path, cache.person_cache_path_for( DIGEST, 10.0, 'yolo11_seg', {} ) )
        self.assertIn( '-10-p', integer_path )

    def test_analysis_prefers_exact_masks_to_overlapping_legacy_names( self ):
        model_key = hashing.dictionary_hash( {}, betaconst.legacy_person_cache_key_len )
        suffix = cache.preview_cache_suffix( True, 0.5, 1, 2 )
        exact = Path( cache.person_cache_path_for( DIGEST, RATES[1], 'rf_detr_seg', {}, suffix ) )
        exact_low = Path( cache.person_cache_path_for( DIGEST, RATES[0], 'rf_detr_seg', {}, suffix ) )
        ambiguous = self.scratch / f'{DIGEST}-person-rf_detr_seg-10-p{model_key}{suffix}.npz'
        lengthless = self.scratch / f'{DIGEST}-person-rf_detr_seg-10-p{model_key}-preview@0.5s.npz'
        other_rate = self.scratch / f'{DIGEST}-person-rf_detr_seg-11-p{model_key}{suffix}.npz'
        full = self.scratch / f'{DIGEST}-person-rf_detr_seg-10-p{model_key}.npz'
        other_model = self.scratch / f'{DIGEST}-person-rf_detr_seg-10-pabcdef{suffix}.npz'
        for path in ( ambiguous, lengthless, other_rate, full, other_model ):
            path.touch()
        self.assertEqual( { ambiguous, other_rate, full, other_model },
                          { Path( path ) for path, _ in analysis.person_caches( self.scratch ) } )
        exact.touch()
        self.assertEqual( { exact, other_rate, full, other_model },
                          { Path( path ) for path, _ in analysis.person_caches( self.scratch ) } )
        ambiguous.unlink()
        self.assertEqual( { exact, other_rate, full, other_model },
                          { Path( path ) for path, _ in analysis.person_caches( self.scratch ) } )
        exact_low.touch()
        self.assertEqual( { exact, exact_low, other_rate, full, other_model },
                          { Path( path ) for path, _ in analysis.person_caches( self.scratch ) } )

    def test_analysis_checks_the_rate_of_fallback_detections_for_exact_masks( self ):
        fps = RATES[1]
        path = cache.person_cache_path_for( DIGEST, fps, 'rf_detr_seg', {} )
        person.save_cache( path, [0, 1 / fps], [mask_at( 1 / fps )] )
        boxes = [ dict( t=1 / fps, class_id='face_masc', score=0.85, x=10, y=10, w=20, h=20, size=320 ) ]
        unknown = cache.box_hash_path_for( DIGEST, 320, RATES[0], 0.12, 'nudenet_v3', det_key='000000' )
        wrong = cache.box_hash_path_for( DIGEST, 320, RATES[0], 0.12, 'nudenet_v3', det_key='000001' )
        right = cache.box_hash_path_for( DIGEST, 320, fps, 0.12, 'nudenet_v3', det_key='000002' )
        cache.record_run_key( 'detection', '000001', { 'sample_fps': RATES[0] } )
        cache.record_run_key( 'detection', '000002', { 'sample_fps': fps } )
        hashing.write_json( [], wrong )
        caches = analysis.person_caches( self.scratch )
        warnings = []
        args = ( caches, 'nudenet_v3', [320], 0.12, { DIGEST: 'source' }, lambda _: ( 64, 64 ) )
        self.assertEqual( {}, analysis.analyse( *args, warnings.append ) )
        self.assertEqual( 1, len( warnings ) )
        hashing.write_json( [], unknown )
        hashing.write_json( boxes, right )
        result, = analysis.analyse( *args, self.fail ).values()
        self.assertEqual( 1, result['tally']['outlines_shown'] )

    def test_product_paths_already_distinguish_the_rates( self ):
        for preview in ( False, True ):
            with self.subTest( preview=preview ):
                low, high = [
                    betatv._build_paths( str( self.scratch ), 'source', DIGEST, [320],
                                         preview, 0, 1.0, 2.0, sample_fps=fps )
                    for fps in RATES
                ]
                self.assertNotEqual( low['detection_key'], high['detection_key'] )
                self.assertNotEqual( low['final'], high['final'] )
                self.assertNotEqual( low['intermediate'], high['intermediate'] )
                for key in ( 'censor_key', 'encode_key', 'preview_suffix' ):
                    self.assertEqual( low[key], high[key] )
