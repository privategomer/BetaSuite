"""One detection cutoff for raw rows, saved settings, drafts and cache lookups."""

import tempfile
import unittest
from unittest import mock

import numpy as np

import betaconfig
import betaconst
import betautils_cache_paths as cache
import betautils_config as config
import betautils_estimate as rates
import betautils_hash as hashing
import betautils_photo as photo
import betautils_serve_estimate as estimate
import betautils_settings as registry
from betautils_config_store import ConfigStore
from detectors import nudenet_v3, retinanet_v2
from tests import config_harness as harness
from tests.test_serve_config import _ConfigEngineTest


OLD = 'detector_backend.nudenet_v3.candidate_floor'


class TestGlobalFloor( unittest.TestCase ):

    def setUp( self ):
        self.enterContext( harness.shipped() )
        self.folder = self.enterContext( tempfile.TemporaryDirectory() )
        self.enterContext( mock.patch.object( cache, 'PIC_HASH_DIR', self.folder ) )
        self.enterContext( mock.patch.object( cache, 'VID_HASH_DIR', self.folder ) )
        self.enterContext( mock.patch.object( betaconst, 'run_key_dir', self.folder ) )

    def test_retinanet_strict_boundaries( self ):
        for floor in ( 0, 0.09, 0.12, 0.1200004, 0.21 ):
            with self.subTest( floor=floor ):
                betaconfig.global_min_prob = floor
                at = np.float32( floor )
                scores = np.array( [ np.nextafter( at, np.float32( -1 ) ), at,
                                     np.nextafter( at, np.float32( 1 ) ) ], dtype=np.float32 )
                rows, = retinanet_v2.raw_boxes_from_model_output(
                    ( [ [ [ 1, 2, 8, 9 ] ] * 3 ], [ scores ], [ [ 0, 0, 0 ] ] ), [ 1 ], [ 0 ] )
                self.assertEqual( [ float( scores[2] ) ], [ row['score'] for row in rows ] )

    def test_backend_defaults_come_from_the_shipped_block( self ):
        shipped = registry.processor_defaults( 'detector_backend', 'nudenet_v3' )
        actual = nudenet_v3.resolve_config( {} )
        for key in ( 'model_variant', 'nms_mode', 'nms_iou' ):
            self.assertEqual( shipped[key], actual[key] )
        self.assertNotIn( 'candidate_floor', actual )
        self.assertIsNone( registry.find( OLD ) )
        self.assertFalse( hasattr( betaconst, 'global_min_prob' ) )

    def test_missing_and_invalid_floor_are_diagnosed( self ):
        del betaconfig.global_min_prob
        error, = config._collect_validation_errors()
        self.assertEqual( { 'path': 'global_min_prob', 'expected': 'number', 'received': '<unset>' },
                          error.params )
        self.assertTrue( any( 'global_min_prob' in message for message in config._collect_validation_errors() ) )
        with self.assertRaises( SystemExit ):
            config.validate_config()
        with self.assertRaisesRegex( RuntimeError, 'global_min_prob' ):
            cache.detection_identity()
        betaconfig.global_min_prob = 0.12
        for invalid in ( None, False, 'high', -1, 1, float( 'nan' ), float( 'inf' ) ):
            with self.subTest( value=invalid ):
                result = ConfigStore( path=None ).evaluate( '', { ( 'global_min_prob', ): invalid } )
                self.assertTrue( any( e.params['path'] == 'global_min_prob' for e in result.errors ) )

    def test_nonfinite_nms_cutoff_has_a_registry_error( self ):
        path = 'detector_backend.nudenet_v3.nms_iou'
        result = ConfigStore( path=None ).evaluate( '', { tuple( path.split( '.' ) ): float( 'nan' ) } )
        self.assertEqual( [ path ], [ error.params['path'] for error in result.errors ] )

    def test_no_fallback_when_required_detector_tuning_is_missing( self ):
        for key in ( 'model_variant', 'nms_mode', 'nms_iou' ):
            with self.subTest( key=key ), mock.patch.dict( nudenet_v3._DEFAULTS ):
                del nudenet_v3._DEFAULTS[key]
                with self.assertRaisesRegex( RuntimeError, 'detector_backend.nudenet_v3.' + key ):
                    nudenet_v3.resolve_config( {} )

    def test_only_exact_thresholds_hit_warm_estimates( self ):
        betaconfig.preview_mode_enabled = False
        facts = { 'duration': 2, 'fps': 30 }
        for backend in ( 'nudenet_v3', 'retinanet_v2' ):
            betaconfig.detector_backend['selected'] = backend
            before = estimate.context()
            with mock.patch.object( betaconfig, 'global_min_prob', 0.1200004 ):
                draft = estimate.context()
                for size in before['sizes']:
                    hashing.write_json( [], cache.pic_hash_path_for( 'image', size, 0.12, backend ) )
                    hashing.write_json( [], cache.box_hash_path_for( 'video', size, before['sample_fps'],
                                                                      0.12, backend ) )
                self.assertEqual( rates.CACHED, estimate.photo_cache_state( 'image', before ) )
                self.assertEqual( rates.CACHED, estimate.cache_state( 'video', facts, before ) )
            self.assertEqual( rates.FRESH, estimate.photo_cache_state( 'image', draft ) )
            self.assertEqual( rates.FRESH, estimate.cache_state( 'video', facts, draft ) )

    def test_retired_local_leaf_preserves_its_neighbors( self ):
        store = ConfigStore( path=None )
        text = "detector_backend = {'nudenet_v3': {'candidate_floor': 0.07, 'nms_iou': 0.42}}"
        result = store.evaluate( text )
        self.assertTrue( result.ok, result.errors )
        self.assertEqual( 1, len( result.loaded.retired ) )
        warning = result.loaded.retired[0]
        for phrase in ( 'betaconfig_local.py', OLD, '0.07', 'global_min_prob', 'Remove' ):
            self.assertIn( phrase, warning )
        block = result.values['detector_backend']['nudenet_v3']
        self.assertNotIn( 'candidate_floor', block )
        self.assertEqual( 0.42, block['nms_iou'] )
        self.assertEqual( 0.12, result.values['global_min_prob'] )
        draft = store.evaluate( text, { tuple( OLD.split( '.' ) ): 0.09 } )
        self.assertFalse( draft.ok )
        self.assertIn( 'global_min_prob', str( draft.errors ) )

    def test_exact_saved_and_draft_estimates_and_paths( self ):
        for backend in ( 'nudenet_v3', 'retinanet_v2' ):
            with self.subTest( backend=backend ):
                betaconfig.detector_backend['selected'] = backend
                store = ConfigStore( path=None )
                snapshots = []
                for floor in ( 0.12, 0.1200004, 0 ):
                    saved = store.evaluate( f'global_min_prob = {floor}' )
                    draft = store.evaluate( 'global_min_prob = 0.11', { ( 'global_min_prob', ): floor } )
                    self.assertTrue( draft.ok, draft.errors )
                    self.assertEqual( saved.keys, draft.keys )
                    with store.evaluation_applied( draft ):
                        context = estimate.context()
                        size = context['sizes'][0]
                        fps = context['sample_fps']
                        self.assertEqual( floor, context['min_prob'] )
                        self.assertEqual( floor, context['probe_fingerprint']['min_prob'] )
                        self.assertEqual( cache.detection_key( backend, size ), context['detection_keys'][size] )
                        snapshots.append( ( saved.keys['detection'], context['video_detection_keys'][fps][size],
                                            cache.pic_hash_path_for( 'abc', size, floor, backend ),
                                            cache.box_hash_path_for( 'abc', size, fps, floor, backend, '-preview' ) ) )
                for values in zip( *snapshots ):
                    self.assertEqual( 3, len( set( values ) ), values )
                self.assertEqual( 0.12, betaconfig.global_min_prob )

    def test_old_rounded_cache_and_adjacent_cutoffs_do_not_alias( self ):
        for name, adapter in ( ( 'retinanet_v2', retinanet_v2 ), ( 'nudenet_v3', nudenet_v3 ) ):
            with self.subTest( backend=name ), mock.patch.object( adapter, 'raw_boxes_for_img' ) as detect:
                betaconfig.detector_backend['selected'] = name
                old = cache.detection_identity( name, 320, min_prob=0.12 )
                old.pop( 'threshold_precision', None )
                if name == 'nudenet_v3':
                    old['backend_tunables']['candidate_floor'] = 0.15
                key = hashing.dictionary_hash( old, betaconst.detection_key_len )
                path = cache.pic_hash_path_for( 'abc', 320, 0.12, name, key )
                hashing.write_json( [ 'old' ], path )
                for floor, rows, cold in ( ( 0.12, [ 0.1200002 ], True ), ( 0.1200004, [], True ),
                                           ( 0.12, [ 0.1200002 ], False ), ( 0.1200004, [], False ) ):
                    betaconfig.global_min_prob = floor
                    detect.return_value = rows
                    self.assertEqual( ( rows, cold ), photo.raw_boxes_for_size( None, 320, None, 'abc' ) )
                self.assertEqual( 2, detect.call_count )
                self.assertEqual( [ 'old' ], hashing.read_json( path ) )

    def test_nms_threshold_precision( self ):
        before = estimate.context()
        betaconfig.detector_backend['nudenet_v3']['nms_iou'] = 0.4500004
        after = estimate.context()
        self.assertNotEqual( before['detection_keys'], after['detection_keys'] )
        self.assertNotEqual( before['probe_fingerprint'], after['probe_fingerprint'] )


class TestFloorDraft( _ConfigEngineTest ):

    def test_local_zero_and_draft_precision_survive_desktop_lookup( self ):
        text = "global_min_prob = 0\ndetector_backend = {'nudenet_v3': {'candidate_floor': 0.15, 'nms_iou': 0.41}}\n"
        with open( self.local, 'w', encoding='utf-8' ) as handle:
            handle.write( text )
        engine = self.engine()
        change = engine.request( 'config.set', { 'values': { 'global_min_prob': 0.1200004 },
                                                 'dry_run': True, 'include_draft': True } )
        self.assertTrue( change['ok'], change )
        self.assertEqual( [ 'detection' ], change['data']['moves'] )
        draft = { row['path']: row['value'] for row in change['data']['draft']['settings'] }
        self.assertEqual( 0.1200004, draft['global_min_prob'] )
        self.assertNotIn( OLD, draft )
        saved = engine.request( 'config.get', {} )
        self.assertTrue( saved['ok'], saved )
        settings = { row['path']: row['value'] for row in saved['data']['settings'] }
        self.assertEqual( 0, settings['global_min_prob'] )
        self.assertEqual( 0.41, settings['detector_backend.nudenet_v3.nms_iou'] )
        self.assertNotIn( OLD, settings )
        self.assertEqual( text, self.text() )

    def test_retired_draft_has_a_recovery_path_and_writes_nothing( self ):
        engine = self.engine()
        for command, field in ( ( 'config.set', 'values' ), ( 'config.get', 'overrides' ) ):
            result = engine.request( command, { field: { OLD: 0.08 } } )
            self.assertError( result, 'config.retired_setting',
                              { 'path': OLD, 'received': '0.08', 'replacement': 'global_min_prob' } )
        self.assertIsNone( self.text() )
