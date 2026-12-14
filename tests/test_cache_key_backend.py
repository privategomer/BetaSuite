"""Regression tests for backend-specific video and photo detection caches."""

import os
import tempfile
import unittest
from unittest import mock

import numpy as np

import betaconfig
import betautils_cache_paths as bu_cache
import betautils_config as bu_config
import betautils_detector as bu_detector
import betautils_hash as bu_hash
import betautils_photo as bu_photo
from tests import config_harness as harness


class BackendCacheTestCase( unittest.TestCase ):

    def setUp( self ):
        # Cleanups run in reverse order, so invalidate after restoring config.
        self.addCleanup( bu_config.invalidate_config_caches )
        self.enterContext( mock.patch.dict( os.environ ) )
        os.environ.pop( 'BETASUITE_DETECTOR_BACKEND_OVERRIDE', None )
        os.environ.pop( 'BETASUITE_DETECTOR_VARIANT_OVERRIDE', None )
        self.enterContext( mock.patch.object( betaconfig, 'global_min_prob', 0.1, create=True ) )
        self.enterContext( mock.patch.object( betaconfig, 'detector_backend', {}, create=True ) )
        self.select_backend( 'retinanet_v2' )

    def select_backend( self, name ):
        betaconfig.detector_backend = { 'selected': name, 'retinanet_v2': {}, 'nudenet_v3': {} }
        bu_config.invalidate_config_caches()


class TestVideoCachePathIncludesBackend( BackendCacheTestCase ):

    def setUp( self ):
        super().setUp()
        self.enterContext( mock.patch.object( betaconfig, 'video_censor_fps', 9, create=True ) )
        bu_config.invalidate_config_caches()

    def test_different_backends_produce_different_cache_paths( self ):
        self.select_backend( 'retinanet_v2' )
        retinanet_path = bu_cache.box_hash_path_for( 'abc123', 640, betaconfig.video_censor_fps, betaconfig.global_min_prob, bu_detector.selected_backend_name() )

        self.select_backend( 'nudenet_v3' )
        nudenet_path = bu_cache.box_hash_path_for( 'abc123', 640, betaconfig.video_censor_fps, betaconfig.global_min_prob, bu_detector.selected_backend_name() )

        self.assertNotEqual( retinanet_path, nudenet_path )
        self.assertIn( 'retinanet_v2', retinanet_path )
        self.assertIn( 'nudenet_v3', nudenet_path )

    def test_same_backend_same_everything_else_produces_the_same_path( self ):
        # sanity check the fix didn't accidentally make paths
        # non-deterministic (e.g. via some unstable ordering)
        self.select_backend( 'nudenet_v3' )
        path_a = bu_cache.box_hash_path_for( 'abc123', 640, betaconfig.video_censor_fps, betaconfig.global_min_prob, bu_detector.selected_backend_name() )
        path_b = bu_cache.box_hash_path_for( 'abc123', 640, betaconfig.video_censor_fps, betaconfig.global_min_prob, bu_detector.selected_backend_name() )
        self.assertEqual( path_a, path_b )



class TestPictureCachePathIncludesBackend( BackendCacheTestCase ):

    def setUp( self ):
        super().setUp()
        scratch = self.enterContext( tempfile.TemporaryDirectory() )
        self.enterContext( mock.patch.object( bu_cache, 'PIC_HASH_DIR', scratch ) )

    def test_cache_seeded_for_one_backend_is_not_hit_by_another( self ):
        image = np.zeros( ( 4, 4, 3 ), dtype=np.uint8 )
        image_hash = 'fakehash'
        size = 640
        seeded_boxes = [ { 'x': 1, 'y': 1, 'w': 2, 'h': 2, 'class_id': 'exposed_breast', 'score': 0.9, 't': 0 } ]
        other_boxes = [ dict( seeded_boxes[0], x=2 ) ]
        retinanet_path = bu_cache.pic_hash_path_for( image_hash, size, betaconfig.global_min_prob, 'retinanet_v2' )
        bu_hash.write_json( seeded_boxes, retinanet_path )

        retinanet = bu_detector.get_detector( 'retinanet_v2' )
        nudenet = bu_detector.get_detector( 'nudenet_v3' )
        with mock.patch.object( retinanet, 'raw_boxes_for_img', return_value=[] ) as detect_retinanet, \
             mock.patch.object( nudenet, 'raw_boxes_for_img', return_value=other_boxes ) as detect_nudenet:
            self.assertEqual( bu_photo.raw_boxes_for_size( image, size, None, image_hash ),
                              ( seeded_boxes, False ) )
            detect_retinanet.assert_not_called()
            detect_nudenet.assert_not_called()

            self.select_backend( 'nudenet_v3' )
            nudenet_path = bu_cache.pic_hash_path_for( image_hash, size, betaconfig.global_min_prob, 'nudenet_v3' )
            self.assertFalse( os.path.exists( nudenet_path ) )
            self.assertEqual( bu_photo.raw_boxes_for_size( image, size, None, image_hash ),
                              ( other_boxes, True ) )
            detect_retinanet.assert_not_called()
            self.assertEqual( detect_nudenet.call_count, 1 )
            args, kwargs = detect_nudenet.call_args
            self.assertIs( args[0], image )
            self.assertEqual( args[1:], ( size, None, 0 ) )
            self.assertEqual( kwargs, {} )
            self.assertEqual( bu_hash.read_json( nudenet_path ), other_boxes )
            self.assertEqual( bu_hash.read_json( retinanet_path ), seeded_boxes )


class TestBackendCacheFixtureCleanup( unittest.TestCase ):

    def test_restores_original_settings_including_none_and_missing( self ):
        missing = object()
        configured = {
            'global_min_prob': 0.23,
            'video_censor_fps': 7,
            'detector_backend': { 'selected': 'retinanet_v2' },
        }
        for fixture in ( TestVideoCachePathIncludesBackend, TestPictureCachePathIncludesBackend ):
            for state in ( 'configured', 'none', 'missing' ):
                with self.subTest( fixture=fixture.__name__, state=state ):
                    with harness.preserved():
                        for name, value in configured.items():
                            if state == 'missing':
                                vars( betaconfig ).pop( name, None )
                            else:
                                setattr( betaconfig, name, value if state == 'configured' else None )
                        original = { name: getattr( betaconfig, name, missing ) for name in configured }
                        case = fixture()
                        try:
                            case.setUp()
                        finally:
                            case.doCleanups()
                        for name, value in original.items():
                            self.assertIs( getattr( betaconfig, name, missing ), value, name )

    def test_invalidates_backend_settings_resolved_during_each_fixture( self ):
        label = 'exposed_breast'
        for fixture in ( TestVideoCachePathIncludesBackend, TestPictureCachePathIncludesBackend ):
            with self.subTest( fixture=fixture.__name__ ), harness.shipped():
                betaconfig.items_to_censor = [ label ]
                betaconfig.item_overrides = {}
                betaconfig.default_min_prob = 0.21
                betaconfig.detector_backend = {
                    'selected': 'retinanet_v2',
                    'retinanet_v2': { 'item_overrides': { label: { 'min_prob': 0.73 } } },
                }
                bu_config.invalidate_config_caches()
                self.assertEqual( bu_config.get_parts_to_blur()[label]['min_prob'], 0.73 )

                case = fixture()
                try:
                    case.setUp()
                    self.assertEqual( bu_config.get_parts_to_blur()[label]['min_prob'], 0.21 )
                finally:
                    case.doCleanups()
                self.assertEqual( bu_config.get_parts_to_blur( 'retinanet_v2' )[label]['min_prob'], 0.73 )


if __name__ == '__main__':
    unittest.main()
