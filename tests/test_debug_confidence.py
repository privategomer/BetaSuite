"""Diagnostic labels use the same admission and tracking settings as a run."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

import betaconfig as cfg
import betaconst as const
import betautils_cache_paths as cache
import betautils_config as config
import betautils_detector as detector
import betautils_hash as hashes
import betautils_preview as preview
import betautils_still as still
import betautils_track as track
from betautils_config_store import overrides_applied
from tests import config_harness as harness


MODELS = ( ('nudenet_v3', '320n'), ('nudenet_v3', '640m'), ('retinanet_v2', None) )


def detection( label, score, timestamp=0.0 ):
    return dict( x=44, y=48, w=65, h=60, t=timestamp, size=640, class_id=label, score=score )


class TestDebugConfidence( unittest.TestCase ):

    def setUp( self ):
        self.enterContext( harness.shipped() )
        cfg.debug_mode = 1

    def select_model( self, backend, variant ):
        cfg.detector_backend['selected'] = backend
        block = cfg.detector_backend[backend]
        if variant is not None:
            block['model_variant'] = variant
            block = block.setdefault( 'variants', {} ).setdefault( variant, {} )
        config.invalidate_config_caches()
        return block.setdefault( 'item_overrides', {} )

    def test_all_classes_resolve_tuning_in_normal_and_reverse_modes( self ):
        for backend, variant in MODELS:
            overrides = self.select_model( backend, variant )
            first, second, third = sorted( detector.supported_labels( backend ) )[:3]
            cfg.items_to_censor = [ first ]
            cfg.reverse['windows'] = { second: dict( min_prob=.43, min_prob_continue=.27 ) }
            cfg.reverse['censor']['overrides'] = { first: dict( min_prob=.44, min_prob_continue=.28 ) }
            overrides.setdefault( third, {} ).update( min_prob=.31, min_prob_continue=.19 )
            cfg.item_overrides.setdefault( third, {} ).update( width_area_safety=.25, time_safety=.65 )
            for debug in ( 1, 3 ):
                for reverse in ( False, True ):
                    with self.subTest( backend=backend, variant=variant, debug=debug, reverse=reverse ):
                        cfg.debug_mode = debug
                        cfg.reverse['enabled'] = reverse
                        config.invalidate_config_caches()
                        parts = config.get_parts_to_blur()
                        self.assertEqual( set( const.classes ), set( parts ) )
                        self.assertEqual( len( parts ), len( { id( p ) for p in parts.values() } ) )
                        self.assertEqual( len( parts ), len( { id( p['censor_style'] ) for p in parts.values() } ) )
                        for label, colour in const.classes.items():
                            expected = config.get_label_settings( label )
                            expected.update( censor_style=dict( type='debug', color=colour ), censor_shape='box' )
                            self.assertEqual( expected, parts[label], label )
                        self.assertEqual( (.31, .19), ( parts[third]['min_prob'], parts[third]['min_prob_continue'] ) )
                        if reverse:
                            self.assertEqual( (.43, .27), ( parts[second]['min_prob'], parts[second]['min_prob_continue'] ) )
                            self.assertEqual( (.44, .28), ( parts[first]['min_prob'], parts[first]['min_prob_continue'] ) )

    def test_actual_face_preview_and_authored_looks( self ):
        overrides = self.select_model( 'nudenet_v3', '640m' )
        cfg.items_to_censor = []
        label = 'face_masc'
        raw = [ detection( label, .14859 ) ]
        image = np.full( (640, 640, 3), 127, dtype=np.uint8 )
        authored = preview.raw_detections( [ dict( raw[0], label=label ) ], 640, 640 )
        self.assertEqual( 1.0, authored[0]['score'] )
        with tempfile.TemporaryDirectory() as folder:
            boxes = still.still_boxes( [ raw ], 640, 640 )
            self.assertEqual( [(label, .14859, 'debug')],
                              [(b['label'], b['score'], b['censor_style']['type']) for b in boxes] )
            self.assertEqual( [], preview.resolve( image, raw, [], seed=0 ) )
            actual = preview.preview( image, raw, None, cache_dir=folder )
            self.assertFalse( actual['cached'] )
            self.assertFalse( np.array_equal( image, preview.read_image( actual['path'] ) ) )
            warm = preview.preview( image, raw, None, cache_dir=folder )
            self.assertEqual( actual['key'], warm['key'] )
            self.assertTrue( warm['cached'] )
            overrides[label]['min_prob'] = .16
            config.invalidate_config_caches()
            rejected = preview.preview( image, raw, None, cache_dir=folder )
            self.assertFalse( rejected['cached'] )
            self.assertNotEqual( actual['key'], rejected['key'] )
            np.testing.assert_array_equal( image, preview.read_image( rejected['path'] ) )
            demo, = preview.resolve( image, authored, [ label ], seed=0 )
            self.assertEqual( config.get_label_settings( label )['censor_style']['type'], demo['censor_style']['type'] )
            self.assertNotEqual( 'debug', demo['censor_style']['type'] )
            labelled, = preview.resolve( image, authored, None, seed=0 )
            self.assertEqual( 'debug', labelled['censor_style']['type'] )

    def test_start_continuation_and_selection_in_real_pipeline( self ):
        for backend, variant in MODELS:
            self.select_model( backend, variant )
            label = 'face_masc'
            self.assertIn( label, detector.supported_labels( backend ) )
            for reverse in ( False, True ):
                with self.subTest( backend=backend, variant=variant, reverse=reverse ):
                    cfg.reverse['enabled'] = reverse
                    cfg.reverse['windows'] = {}
                    cfg.items_to_censor = []
                    config.invalidate_config_caches()
                    # Pin the effective values here even on backends with shipped face overrides.
                    path = ('detector_backend', backend)
                    if variant is not None:
                        path += ('variants', variant)
                    path += ('item_overrides', label)
                    per_run = { path + ( 'min_prob', ): .4, path + ( 'min_prob_continue', ): .2,
                                path + ( 'time_safety', ): .6, path + ( 'min_track_hits', ): 1,
                                path + ( 'interpolation_enabled', ): False }
                    with overrides_applied( per_run ):
                        start = detection( label, .41, 1.0 )
                        on_start_boundary = detection( label, .4, 1.1 )
                        continuation = detection( label, .21, 1.2 )
                        on_stay_boundary = detection( label, .2, 1.3 )
                        rows = [ start, on_start_boundary, continuation, on_stay_boundary ]
                        boxes, _ = track.prepare_tracking_inputs( rows, 640, 640 )
                        self.assertEqual( [(1.0, False), (1.1, True), (1.2, True)],
                                          [(b['t'], b['provisional']) for b in boxes] )
                        self.assertAlmostEqual( 1.3, boxes[0]['end'] )
                        rendered, _ = track.prepare_boxes_for_render( rows, 640, 640, sample_fps=10, style_seed=0 )
                        self.assertEqual( [1.0, 1.1, 1.2], [b['t'] for b in rendered] )
                        orphan, _ = track.prepare_boxes_for_render( rows[1:], 640, 640, sample_fps=10, style_seed=0 )
                        self.assertEqual( [], orphan )
                        self.assertEqual( [], still.still_boxes( [[ continuation ]], 640, 640 ) )
                        with overrides_applied( { ('debug_mode',): 0 } ):
                            self.assertEqual( [], still.still_boxes( [[ start ]], 640, 640 ) )

    def test_session_override_for_unselected_label_updates_only_render_keys( self ):
        self.select_model( 'nudenet_v3', '320n' )
        cfg.items_to_censor = [ 'face_femme' ]
        label = 'face_masc'
        path = ( 'detector_backend', 'nudenet_v3', 'variants', '320n', 'item_overrides', label )

        def keys():
            return cache.censor_key(), cache.photo_censor_key(), cache.detection_key( 'nudenet_v3', 320, 9 )

        baseline = keys()
        # The old diagnostic censor keys moved even while the display
        # ignored these settings. Assert the cached table and real output too.
        seen = [ baseline ]
        for start, stay in ( (.41, None), (.41, .21), (.41, .2100001), (.4100001, .21) ):
            with overrides_applied( { path + ('min_prob',): start, path + ('min_prob_continue',): stay } ):
                settings = config.get_parts_to_blur()[label]
                self.assertEqual( (start, stay), (settings['min_prob'], settings['min_prob_continue']) )
                seen.append( keys() )
            self.assertEqual( baseline, keys() )
        self.assertEqual( len(seen), len({k[0] for k in seen}) )
        self.assertEqual( len(seen), len({k[1] for k in seen}) )
        self.assertEqual( {baseline[2]}, {k[2] for k in seen} )

    def test_previous_debug_outputs_expire_but_raw_caches_are_reused( self ):
        backend, variant = MODELS[0]
        self.select_model( backend, variant )
        cfg.items_to_censor = [ 'face_femme' ]
        digest, size, fps = 'f' * 16, 320, 9
        floor = detector.global_min_prob()
        video_detection_key = cache.detection_key( backend, size, fps )
        photo_detection_key = cache.detection_key( backend, size )
        encode_key = cache.encode_key()

        with tempfile.TemporaryDirectory() as folder, \
                patch.object( cache, 'VID_HASH_DIR', folder ), patch.object( cache, 'PIC_HASH_DIR', folder ):
            def video_paths( censor_key ):
                return cache.video_output_paths( folder, 'sample', digest, [size], fps,
                                                 video_detection_key, censor_key, encode_key )

            def photo_path( censor_key ):
                return cache.picture_output_path( folder, 'sample', '.png', digest, [size],
                                                 photo_detection_key, censor_key )

            # Keys recorded before resolving diagnostic tuning.
            old_video, old_intermediate = video_paths( '86c011' )
            old_chunk = cache.chunk_path_for( old_intermediate, 0 )
            old_outputs = [ Path( p ) for p in ( old_video, old_chunk, photo_path( '0e994a' ) ) ]
            for path in old_outputs:
                path.touch()

            rows = [ detection( 'face_femme', .6 ) ]
            hashes.write_json( rows, cache.box_hash_path_for( digest, size, fps, floor, backend,
                                                             det_key='bcc544' ) )
            hashes.write_json( rows, cache.pic_hash_path_for( digest, size, floor, backend,
                                                             det_key=photo_detection_key ) )

            current_video, _ = video_paths( cache.censor_key() )
            self.assertFalse( Path( current_video ).exists() )
            self.assertEqual( [], cache.partial_outputs( current_video ) )
            self.assertFalse( Path( photo_path( cache.photo_censor_key() ) ).exists() )
            self.assertTrue( all( path.is_file() for path in old_outputs ) )
            self.assertEqual( rows, hashes.read_json( cache.box_hash_path_for( digest, size, fps, floor, backend ) ) )
            self.assertEqual( rows, hashes.read_json( cache.pic_hash_path_for( digest, size, floor, backend ) ) )
            with overrides_applied( { ('debug_mode',): 0 } ):
                # Only the video key moves for tracking and shot scan compatibility.
                self.assertNotEqual( 'b7cc61', cache.censor_key() )
                self.assertEqual( ('07aa38', '7b57b6'), ( cache.censor_key(), cache.photo_censor_key() ) )


if __name__ == '__main__':
    unittest.main()
