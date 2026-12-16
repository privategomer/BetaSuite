"""Person thresholds that make different decisions must select different masks."""

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import numpy as np

import betaconfig
import betaconst
import betatv
import betautils_cache_paths as cache
from betautils_catalog_scan import output_fields
import betautils_log as log
import betautils_models as models
import betautils_person as person
import betautils_photo as photo
import betautils_serve_estimate as estimate
import betautils_settings as settings
import betautils_video as video
from tests import config_harness as harness


THRESHOLDS = (
    ( 'rf_detr_seg', 'min_prob' ),
    ( 'yolo11_seg', 'min_prob' ),
    ( 'yolo11_seg', 'nms_iou' ),
)
DIGEST = '0123456789abcdef'
FPS = 9
FRAME = np.zeros( ( 64, 64, 3 ), dtype=np.uint8 )


def synthetic_session( backend, field, midpoint ):
    """Supply ONNX outputs at the cutoff while running real adapter decoding and NMS."""
    session = mock.Mock()
    session.get_inputs.return_value = [ SimpleNamespace( name='image', shape=( 1, 3, 64, 64 ) ) ]
    if backend == 'rf_detr_seg':
        boxes = np.array( [[[0.5, 0.5, 0.5, 0.5]]], dtype=np.float32 )
        logits = np.zeros( ( 1, 1, 91 ), dtype=np.float32 )
        logits[0, 0, 1] = np.log( midpoint / ( 1 - midpoint ) )
        masks = np.zeros( ( 1, 1, 16, 16 ), dtype=np.float32 )
        session.get_outputs.return_value = [ SimpleNamespace( name=name ) for name in ( 'dets', 'labels', 'masks' ) ]
        session.run.return_value = ( boxes, logits, masks )
    else:
        is_overlap = field == 'nms_iou'
        predictions = np.zeros( ( 1, 116, 2 if is_overlap else 1 ), dtype=np.float32 )
        predictions[0, :5, 0] = ( 16, 16, 32, 32, 0.9 if is_overlap else midpoint )
        if is_overlap:
            # Equal boxes shifted horizontally have IoU (width - shift) / (width + shift).
            shift = 32 * ( 1 - midpoint ) / ( 1 + midpoint )
            predictions[0, :5, 1] = ( 16 + shift, 16, 32, 32, 0.8 )
        session.run.return_value = ( predictions, np.zeros( ( 1, 32, 16, 16 ), dtype=np.float32 ) )
    return session


def legacy_identity( adapter, config ):
    """The identity recorded on disk before exact thresholds."""
    resolved = adapter.resolve_config( config )
    identity = { key: resolved[key] for key in ( 'model_variant', 'model_path' ) }
    identity['model_sha256'] = models.file_identity( resolved['model_path'] )
    identity['min_prob'] = round( float( resolved['min_prob'] ), 6 )
    if 'nms_iou' in resolved:
        identity['picture_size'] = int( resolved['picture_size'] )
        identity['nms_iou'] = round( float( resolved['nms_iou'] ), 6 )
    return identity


class TestPersonCachePrecision( unittest.TestCase ):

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

    def select( self, backend, **overrides ):
        # A partial override must inherit the effective defaults from the adapter.
        betaconfig.person_backend = { 'selected': backend, backend: overrides }

    def mask_path( self, digest=DIGEST, suffix='' ):
        backend = person.selected_backend_name()
        return cache.person_cache_path_for( digest, FPS, backend, person.identity(), suffix )

    def read_video_masks( self, digest, session, suffix='' ):
        def sampled( *args, start_sample_index, **kwargs ):
            for index in range( start_sample_index, 2 ):
                yield index, index / FPS, FRAME

        source = mock.Mock( vid_fps=FPS, num_frames=2 )
        with mock.patch.object( person, 'get_session', return_value=session ) as get_session, \
             mock.patch.object( video, 'iter_sampled_frames', side_effect=sampled ) as sample, \
             mock.patch.object( log, 'ProgressReporter' ):
            times, rows = person.persons_for_video( source, 'source', digest, suffix, 0, None, mock.Mock(), FPS )
        self.assertEqual( [0, 1 / FPS], times )
        return rows, get_session.call_count, [ call.kwargs['start_sample_index'] for call in sample.call_args_list ]

    def test_close_thresholds_select_distinct_cold_and_warm_masks( self ):
        for backend, field in THRESHOLDS:
            path = f'person_backend.{backend}.{field}'
            spec = settings.find( path )
            for low, high in ( ( 0.12, 0.1200004 ), ( 0.00000001, 0.0000004 ) ):
                for order in ( ( low, high ), ( high, low ) ):
                    with self.subTest( backend=backend, field=field, order=order ):
                        self.assertEqual( round( low, 6 ), round( high, 6 ) )
                        session = synthetic_session( backend, field, ( low + high ) / 2 )
                        counts = { low: 1, high: 2 if field == 'nms_iou' else 0 }
                        suffix = '' if order[0] == low else cache.preview_cache_suffix( True, 0, 2, 5 )
                        digest = f'{backend}-{field}-{low:g}'
                        paths = []
                        cold_masks = {}
                        for cutoff in order:
                            self.assertEqual( [], settings.check_value( path, cutoff, spec ) )
                            overrides = { 'batch_size': 1, field: cutoff }
                            if backend == 'yolo11_seg':
                                overrides['picture_size'] = 64
                            self.select( backend, **overrides )
                            self.assertEqual( counts[cutoff], len( person.persons_for_imgs( [FRAME], [0], session ) ) )
                            paths.append( self.mask_path( digest, suffix ) )
                            rows, opened, starts = self.read_video_masks( digest, session, suffix )
                            self.assertEqual( ( counts[cutoff] * 2, 1, [0] ), ( len( rows ), opened, starts ) )
                            self.assertTrue( Path( paths[-1] ).is_file() )
                            cold_masks[cutoff] = [ ( row['mask_shape'], row['mask_bits'].tobytes() ) for row in rows ]
                        self.assertNotEqual( *paths )
                        for cutoff in reversed( order ):
                            betaconfig.person_backend[backend][field] = cutoff
                            rows, opened, starts = self.read_video_masks( digest, session, suffix )
                            self.assertEqual( ( counts[cutoff] * 2, 0, [] ), ( len( rows ), opened, starts ) )
                            self.assertEqual( cold_masks[cutoff],
                                              [ ( row['mask_shape'], row['mask_bits'].tobytes() ) for row in rows ] )

    def test_identity_keeps_adjacent_configured_floats( self ):
        for backend, field in THRESHOLDS:
            with self.subTest( backend=backend, field=field ):
                adjacent = float( np.nextafter( 0.12, 1.0 ) )
                self.select( backend, **{ field: 0.12 } )
                path = self.mask_path()
                self.select( backend, **{ field: adjacent } )
                self.assertEqual( adjacent, person.identity()[field] )
                self.assertNotEqual( path, self.mask_path() )

    def test_legacy_masks_and_checkpoints_at_shipped_identity_are_bypassed( self ):
        for backend, field in THRESHOLDS:
            with self.subTest( backend=backend, field=field ):
                self.select( backend, batch_size=1 )
                if backend == 'yolo11_seg':
                    betaconfig.person_backend[backend]['picture_size'] = 64
                config = betaconfig.person_backend[backend]
                adapter = person.get_segmenter()
                shipped = person.resolve_config()[field]
                old_override = { **config, field: shipped + 0.0000004 }
                old = legacy_identity( adapter, old_override )
                self.assertEqual( legacy_identity( adapter, config ), old )
                session = synthetic_session( backend, field, shipped + 0.0000002 )
                old_rows = [ person.compact( row ) for row in adapter.persons_for_imgs( [FRAME], session,
                                                                                        [0], old_override ) ]
                digest = f'{backend}-{field}'
                old_path = Path( cache.person_cache_path_for( digest, FPS, backend, dict( old, backend=backend ) ) )
                old_checkpoint = Path( person.checkpoint_path_for( str( old_path ) ) )
                person.save_cache( str( old_path ), [0], old_rows )
                person.save_cache( str( old_checkpoint ), [0], old_rows, next_index=1 )
                old_bytes = old_path.read_bytes(), old_checkpoint.read_bytes()
                self.assertNotEqual( str( old_path ), self.mask_path( digest ) )

                # Even after a prior full result disappears, an ambiguous checkpoint is stale.
                resume_digest = digest + '-resume'
                legacy_resume_path = cache.person_cache_path_for( resume_digest, FPS, backend,
                                                                  dict( old, backend=backend ) )
                legacy_resume = person.checkpoint_path_for( legacy_resume_path )
                person.save_cache( legacy_resume, [0], old_rows, next_index=1 )
                for key in ( digest, resume_digest ):
                    rows, opened, starts = self.read_video_masks( key, session )
                    self.assertEqual( ( 2, 1, [0] ), ( len( rows ), opened, starts ) )
                self.assertNotEqual( 1, len( old_rows ) )
                self.assertEqual( old_bytes, ( old_path.read_bytes(), old_checkpoint.read_bytes() ) )
                self.assertEqual( 1, person.load_checkpoint( legacy_resume )[2] )

                current = self.mask_path( resume_digest )
                checkpoint = person.checkpoint_path_for( current )
                times, rows = person.load_cache( current )
                person.save_cache( checkpoint, times[:1], rows[:1], next_index=1 )
                Path( current ).unlink()
                resumed, opened, starts = self.read_video_masks( resume_digest, session )
                self.assertEqual( ( 2, 1, [1] ), ( len( resumed ), opened, starts ) )
                self.assertFalse( Path( checkpoint ).exists() )

    def paths_and_estimate( self, preview ):
        betaconfig.preview_mode_enabled = preview
        video_paths = betatv._build_paths( str( self.scratch ), 'source', DIGEST, [320], preview, 0, 2, 5,
                                           sample_fps=FPS )
        photo_paths = photo.output_paths( str( self.scratch ), 'source', '.png', DIGEST )
        context = estimate.context()
        self.assertEqual( context['censor_key'], video_paths['censor_key'] )
        self.assertEqual( context['photo_censor_key'], photo_paths['censor_key'] )
        for paths in ( video_paths, photo_paths ):
            fields = output_fields( Path( paths['final'] ).name )
            self.assertEqual( paths['censor_key'], fields['censor_key'] )
            self.assertEqual( paths['detection_key'], fields['detection_key'] )
        return video_paths, photo_paths, context

    def test_censor_keys_reach_estimate_and_results_without_moving_other_keys( self ):
        for backend, field in THRESHOLDS:
            for preview in ( False, True ):
                with self.subTest( backend=backend, field=field, preview=preview ):
                    self.select( backend )
                    adapter = person.get_segmenter()
                    with mock.patch.object( adapter, 'identity',
                                            side_effect=lambda config: legacy_identity( adapter, config ) ):
                        legacy_video, legacy_photo, legacy_context = self.paths_and_estimate( preview )
                    prior_chunk = cache.chunk_path_for( legacy_video['intermediate'], 0 )
                    old_files = [ Path( p ) for p in ( legacy_video['final'], legacy_photo['final'], prior_chunk ) ]
                    for path in old_files:
                        path.write_bytes( b'old' )

                    shipped_video, shipped_photo, shipped_context = self.paths_and_estimate( preview )
                    self.select( backend, **{ field: person.resolve_config()[field] + 0.0000004 } )
                    precise_video, precise_photo, precise_context = self.paths_and_estimate( preview )
                    for group in ( ( legacy_video, shipped_video, precise_video ),
                                   ( legacy_photo, shipped_photo, precise_photo ) ):
                        self.assertEqual( 3, len( { row['final'] for row in group } ) )
                        self.assertEqual( 1, len( { row['detection_key'] for row in group } ) )
                        self.assertEqual( 1, len( { row['encode_key'] for row in group } ) )
                    self.assertIn( prior_chunk, cache.partial_outputs( legacy_video['final'] ) )
                    self.assertEqual( [], cache.partial_outputs( shipped_video['final'] ) )
                    self.assertEqual( [b'old'] * 3, [ path.read_bytes() for path in old_files ] )
                    seen = { legacy_video['censor_key'], legacy_photo['censor_key'] }
                    for context, expected in ( ( legacy_context, True ), ( shipped_context, False ),
                                               ( precise_context, False ) ):
                        result = estimate.answer(
                            ['source.mp4', 'source.png'], context, [], lambda path: DIGEST, seen.__contains__,
                            probe=lambda path: { 'streams': [{ 'codec_type': 'video', 'width': 64, 'height': 64,
                                                              'avg_frame_rate': '9/1', 'duration': '5' }] },
                            photo_of=lambda path: ( DIGEST, 64, 64 ) )
                        self.assertIs( result['look_seen'], expected )

    def test_unused_settings_and_disabled_person_windows_keep_their_keys( self ):
        for backend, _field in THRESHOLDS[:2]:
            with self.subTest( backend=backend ):
                self.select( backend )
                before = self.mask_path(), harness.keys()
                other = 'yolo11_seg' if backend == 'rf_detr_seg' else 'rf_detr_seg'
                betaconfig.person_backend[other] = { 'min_prob': 0.1200004 }
                betaconfig.person_backend[backend]['batch_size'] = 7
                self.assertEqual( before, ( self.mask_path(), harness.keys() ) )
                with mock.patch.dict( betaconfig.reverse['person_windows'], enabled=False ):
                    no_windows = harness.keys()
                    betaconfig.person_backend[backend]['min_prob'] = 0.1200004
                    self.assertEqual( no_windows, harness.keys() )
