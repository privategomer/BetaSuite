"""Exercise processor fallbacks with a differently tuned shipped config."""

import ast
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock


ROOT = Path( __file__ ).resolve().parents[1]
REVERSE_TUNING = """
reverse['frame_style']['strength'] = 9
reverse['fade_seconds'] = 0.125
reverse['trigger'].update( min_prob=0.5, hold_seconds=0.75 )
reverse['person_windows'].update( male_labels=['face_masc'], evidence_min_prob=0.625, shrink=0.04 )
"""
PERSON_TUNING = """
person_backend['yolo11_seg'].update( model_variant='m', picture_size=320, min_prob=0.625, nms_iou=0.375, batch_size=2 )
person_backend['rf_detr_seg'].update( model_variant='small', min_prob=0.5, batch_size=3 )
"""
LOCAL_CONFIG = """
reverse = { 'enabled': True, 'trigger': { 'min_prob': 0 }, 'person_windows': { 'evidence_min_prob': 0 } }
person_backend = { 'yolo11_seg': { 'min_prob': 0, 'nms_iou': 0, 'batch_size': None },
                   'rf_detr_seg': { 'min_prob': 0, 'batch_size': None } }
"""


class TestProcessorConfidenceDefaults( unittest.TestCase ):

    def run_check( self, case, *, local='', reverse=REVERSE_TUNING, person=PERSON_TUNING ):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path( tmp )
            config = ( ROOT / 'betaconfig.py' ).read_text( encoding='utf-8' )
            lines = config.splitlines( keepends=True )
            updates = { 'reverse': reverse, 'person_backend': person }
            for node in reversed( ast.parse( config ).body ):
                if isinstance( node, ast.Assign ) and isinstance( node.targets[0], ast.Name ):
                    update = updates.pop( node.targets[0].id, '' )
                    if update:
                        lines[node.end_lineno:node.end_lineno] = [ update ]
            self.assertEqual( {}, updates )
            ( root / 'betaconfig.py' ).write_text( ''.join( lines ), encoding='utf-8' )
            local_path = root / 'local.py'
            local_path.write_text( local, encoding='utf-8' )
            env = dict( os.environ, BETASUITE_LOCAL_CONFIG=str( local_path ) )
            for key in ( 'BETASUITE_DATA_ROOT', 'BETASUITE_DETECTOR_BACKEND_OVERRIDE',
                         'BETASUITE_DETECTOR_VARIANT_OVERRIDE', 'BETASUITE_PERSON_VARIANT_OVERRIDE',
                         'BETASUITE_PERSON_BACKEND_OVERRIDE' ):
                env.pop( key, None )
            for key in ( 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME',
                         'LOCALAPPDATA', 'BETASUITE_CACHE_DIR', 'BETASUITE_INPUT_DIR', 'BETASUITE_OUTPUT_DIR' ):
                folder = root / key.lower()
                folder.mkdir()
                env[key] = str( folder )
            result = subprocess.run(
                [ sys.executable, '-B', '-c',
                  'import sys, unittest\nsys.path.extend(sys.argv[1:3])\n'
                  'unittest.main(module=None, argv=["unittest", sys.argv[3]])',
                  str( ROOT ), str( ROOT / 'tests' ), f'test_processor_confidence_defaults.ProcessorChecks.{case}' ],
                cwd=root, env=env, capture_output=True, text=True, timeout=30, check=False )
            self.assertEqual( 0, result.returncode, result.stdout + result.stderr )

    def test_reverse_defaults_at_independent_boundaries_and_in_cache_keys( self ):
        self.run_check( 'reverse_boundaries' )

    def test_yolo_defaults_in_decoder_and_cache_keys( self ):
        self.run_check( 'yolo_defaults' )

    def test_rf_detr_defaults_in_decoder_and_cache_keys( self ):
        self.run_check( 'rf_defaults' )

    def test_local_overrides_and_reset( self ):
        self.run_check( 'local_reset', local=LOCAL_CONFIG )

    def test_defaults_are_isolated_from_writes_before_and_after_processor_import( self ):
        self.run_check( 'isolated', local=LOCAL_CONFIG, reverse=REVERSE_TUNING + "\nreverse['enabled'] = True\n" )

    def test_missing_required_tuning_has_no_implicit_fallback( self ):
        self.run_check( 'missing_tuning',
                        reverse=REVERSE_TUNING + """
del reverse['trigger']['min_prob']
del reverse['person_windows']['evidence_min_prob']
""",
                        person=PERSON_TUNING + """
del person_backend['yolo11_seg']['min_prob']
del person_backend['rf_detr_seg']['min_prob']
""" )

    def test_missing_backend_blocks_report_each_required_field( self ):
        self.run_check( 'missing_backend_blocks', person="""
del person_backend['yolo11_seg']
del person_backend['rf_detr_seg']
""" )


def load_tests( loader, _tests, _pattern ):
    # The named checks run in fresh interpreters with the fixture's config.
    return loader.loadTestsFromTestCase( TestProcessorConfidenceDefaults )


class ProcessorChecks( unittest.TestCase ):

    def reverse_boundaries( self ):
        import betaconfig
        import betautils_config_store as store
        import betautils_person as person
        import betautils_reverse as reverse
        import betautils_track as track

        betaconfig.reverse = { 'enabled': True, 'trigger': { 'labels': ['face_masc'] },
                               'person_windows': { 'enabled': True } }
        scores = [ 0.375, 0.5, 0.5625, 0.625, 0.75 ]
        hits = [ { 'class_id': 'face_masc', 'score': score, 't': index }
                 for index, score in enumerate( scores ) ]
        high_other_label = { 'class_id': 'covered_buttocks', 'score': 0.875, 't': 5 }
        candidates = hits + [ high_other_label ]
        with self.subTest( decision='trigger' ):
            self.assertEqual( hits[2:], list( reverse.qualifying_triggers( candidates ) ) )
        with mock.patch.object( track, 'filter_raw_detections', return_value=( candidates, {} ) ):
            evidence = person.evidence_detections( candidates, 64, 64 )
        with self.subTest( decision='evidence' ):
            self.assertEqual( [ [ hit ] for hit in hits[3:] ], list( evidence.values() ) )

        settings = reverse.settings()
        self.assertEqual( 9, settings['frame_style']['strength'] )
        self.assertEqual( 0.125, settings['fade_seconds'] )
        self.assertEqual( 0.75, settings['trigger']['hold_seconds'] )
        self.assertEqual( 0.04, settings['person_windows']['shrink'] )
        self.assertEqual( ['face_masc'], settings['person_windows']['male_labels'] )

        inherited = store.current_keys()
        betaconfig.reverse['trigger']['min_prob'] = 0.5
        betaconfig.reverse['person_windows']['evidence_min_prob'] = 0.625
        self.assertEqual( inherited, store.current_keys() )
        for key, setting in ( ( 'trigger', 'min_prob' ), ( 'person_windows', 'evidence_min_prob' ) ):
            with mock.patch.dict( betaconfig.reverse[key], { setting: 0 } ):
                self.assertEqual( ['censor'], store.moved( inherited, store.current_keys() ) )

    def yolo_defaults( self ):
        import numpy as np
        from segmenters import yolo11_seg as yolo

        predictions = np.zeros( ( 1, 116, 4 ), dtype=np.float32 )
        predictions[0, :5] = [ [ 80, 104, 200, 280 ], [ 80, 80, 80, 80 ], [ 64, 64, 32, 32 ],
                                [ 64, 64, 32, 32 ], [ 0.875, 0.75, 0.625, 0.5 ] ]
        prototypes = np.zeros( ( 1, 32, 8, 8 ), dtype=np.float32 )
        session = mock.Mock()
        session.get_inputs.return_value = [ SimpleNamespace( name='image' ) ]
        session.run.return_value = [ predictions, prototypes ]
        image = np.zeros( ( 32, 32, 3 ), dtype=np.uint8 )
        partial = { 'min_prob': 0, 'nms_iou': 0, 'batch_size': None }
        with self.subTest( decision='mask admission' ):
            with mock.patch.object( yolo.cv2.dnn, 'NMSBoxes', wraps=yolo.cv2.dnn.NMSBoxes ) as nms:
                inherited = yolo.persons_for_imgs( [image], session, [0], { 'picture_size': 320 } )
            self.assertEqual( [0.875], [ hit['score'] for hit in inherited ] )
            self.assertEqual( [0.875, 0.75, 0.625], nms.call_args.args[1] )
        self.assertEqual( [0.875, 0.75],
                          [ hit['score'] for hit in yolo.persons_for_imgs( [image], session, [0], { 'nms_iou': 0.5 } ) ] )
        self.assertEqual( [0.875, 0.625, 0.5],
                          [ hit['score'] for hit in yolo.persons_for_imgs( [image], session, [0], partial ) ] )
        self.assertEqual( ( 1, 3, 320, 320 ), session.run.call_args.args[1]['image'].shape )
        self.assertEqual( { 'model_variant': 'm', 'model_path': yolo.VARIANTS['m']['model_path'],
                            'picture_size': 320, 'min_prob': 0.625, 'nms_iou': 0.375, 'batch_size': 2 },
                          yolo.resolve_config( {} ) )
        self.check_person_key( yolo, 'yolo11_seg', 0.625 )

    def rf_defaults( self ):
        import numpy as np
        from segmenters import rf_detr_seg as rf

        session = mock.Mock()
        session.get_inputs.return_value = [ SimpleNamespace( name='image', shape=( 1, 3, 'h', 'w' ) ) ]
        session.get_outputs.return_value = [ SimpleNamespace( name=name ) for name in ('dets', 'labels', 'masks') ]
        boxes = np.array( [ [ [ 0.25, 0.5, 0.25, 0.25 ], [ 0.75, 0.5, 0.25, 0.25 ] ] ], dtype=np.float32 )
        logits = np.zeros( ( 1, 2, 91 ), dtype=np.float32 )
        logits[0, 0, 1] = -0.25
        session.run.return_value = [ boxes, logits, np.zeros( ( 1, 2, 4, 4 ), dtype=np.float32 ) ]
        image = np.zeros( ( 32, 32, 3 ), dtype=np.uint8 )
        with self.subTest( decision='mask admission' ):
            self.assertEqual( [0.5], [ hit['score'] for hit in rf.persons_for_imgs( [image], session, [0], {} ) ] )
        self.assertEqual( ( 1, 3, 384, 384 ), session.run.call_args.args[1]['image'].shape )
        self.assertEqual( 2, len( rf.persons_for_imgs( [image], session, [0], { 'min_prob': 0 } ) ) )
        self.assertEqual( { 'model_variant': 'small', 'model_path': rf.VARIANTS['small']['model_path'],
                            'min_prob': 0.5, 'batch_size': 3 }, rf.resolve_config( {} ) )
        self.check_person_key( rf, 'rf_detr_seg', 0.5 )

    def check_person_key( self, segmenter, name, floor ):
        import betaconfig
        import betautils_cache_paths as cache
        import betautils_config_store as store
        import betautils_person as person

        def mask_path():
            return cache.person_cache_path_for( 'fixture', 10, name, person.identity() )

        betaconfig.reverse = { 'enabled': True, 'person_windows': { 'enabled': True } }
        betaconfig.person_backend = { 'selected': name }
        inherited = store.current_keys(), mask_path()
        betaconfig.person_backend[name] = { 'min_prob': floor }
        self.assertEqual( inherited, ( store.current_keys(), mask_path() ) )
        betaconfig.person_backend[name]['min_prob'] = 0
        self.assertEqual( ['censor'], store.moved( inherited[0], store.current_keys() ) )
        self.assertNotEqual( inherited[1], mask_path() )
        self.assertEqual( 0, person.resolve_config()['min_prob'] )
        with mock.patch.dict( os.environ, { person.VARIANT_OVERRIDE_ENV_VAR: next( iter( segmenter.VARIANTS ) ) } ):
            config = { 'model_variant': segmenter.resolve_config( {} )['model_variant'], 'model_path': 'custom.onnx' }
            resolved = segmenter.resolve_config( config )
            self.assertEqual( next( iter( segmenter.VARIANTS ) ), resolved['model_variant'] )
            self.assertEqual( 'custom.onnx', resolved['model_path'] )

    def local_reset( self ):
        import betaconfig
        import betautils_config_store as store
        import betautils_person as person
        import betautils_reverse as reverse

        settings = reverse.settings()
        self.assertEqual( 0, settings['trigger']['min_prob'] )
        self.assertEqual( 0, settings['person_windows']['evidence_min_prob'] )
        self.assertEqual( 0.75, settings['trigger']['hold_seconds'] )
        for backend in ( 'yolo11_seg', 'rf_detr_seg' ):
            self.assertEqual( 0, person.resolve_config( backend )['min_prob'] )
            self.assertIsNone( person.resolve_config( backend )['batch_size'] )
        self.assertEqual( 0, person.resolve_config( 'yolo11_seg' )['nms_iou'] )

        store.ConfigStore().write( '' )
        self.assertFalse( reverse.enabled() )
        self.assertEqual( 0.5, reverse.settings()['trigger']['min_prob'] )
        self.assertEqual( 0.625, reverse.settings()['person_windows']['evidence_min_prob'] )
        self.assertEqual( 0.625, person.resolve_config( 'yolo11_seg' )['min_prob'] )
        self.assertEqual( 0.5, person.resolve_config( 'rf_detr_seg' )['min_prob'] )
        betaconfig.reverse = {}
        betaconfig.person_backend = {}
        self.assertEqual( 0.5, reverse.settings()['trigger']['min_prob'] )
        self.assertEqual( 0.625, reverse.settings()['person_windows']['evidence_min_prob'] )
        self.assertEqual( 0.625, person.resolve_config( 'yolo11_seg' )['min_prob'] )
        self.assertEqual( 0.5, person.resolve_config( 'rf_detr_seg' )['min_prob'] )

    def isolated( self ):
        import betautils_settings as registry

        self.assertNotIn( 'betaconfig', sys.modules )
        import betaconfig

        betaconfig.reverse['frame_style']['strength'] = 99
        betaconfig.reverse['person_windows']['male_labels'].append( 'exposed_chest' )
        betaconfig.person_backend['yolo11_seg']['picture_size'] = 96
        registry.processor_defaults( 'reverse' )['person_windows']['male_labels'].clear()
        registry.processor_defaults( 'person_backend', 'yolo11_seg' )['picture_size'] = 128
        from segmenters import rf_detr_seg
        import betautils_reverse as reverse
        from segmenters import yolo11_seg

        self.assertEqual( 0.5, reverse.DEFAULTS['trigger']['min_prob'] )
        self.assertEqual( 0.625, yolo11_seg.resolve_config( {} )['min_prob'] )
        self.assertEqual( 0.5, rf_detr_seg.resolve_config( {} )['min_prob'] )
        self.assertEqual( 320, yolo11_seg.resolve_config( {} )['picture_size'] )
        betaconfig.reverse = {}
        self.assertTrue( reverse.enabled() )
        settings = reverse.settings()
        self.assertEqual( 9, settings['frame_style']['strength'] )
        self.assertEqual( ['face_masc'], settings['person_windows']['male_labels'] )
        settings['frame_style']['strength'] = 90
        settings['person_windows']['male_labels'].clear()
        with mock.patch.dict( reverse.DEFAULTS['trigger'], { 'min_prob': 0 } ):
            self.assertEqual( 0.5, reverse.settings()['trigger']['min_prob'] )
        self.assertEqual( 9, reverse.settings()['frame_style']['strength'] )
        self.assertEqual( ['face_masc'], reverse.settings()['person_windows']['male_labels'] )

    def missing_tuning( self ):
        import betaconfig
        import betautils_local as local
        import betautils_person as person
        import betautils_reverse as reverse
        from segmenters import rf_detr_seg, yolo11_seg

        with self.assertRaisesRegex( RuntimeError, r'^reverse\.trigger\.min_prob is missing.*at least 0 and below 1' ):
            reverse.settings()
        betaconfig.reverse['trigger']['min_prob'] = 0
        with self.assertRaisesRegex( RuntimeError, r'^reverse\.person_windows\.evidence_min_prob is missing.*at least 0 and below 1' ):
            reverse.settings()
        for name, segmenter in ( ( 'rf_detr_seg', rf_detr_seg ), ( 'yolo11_seg', yolo11_seg ) ):
            with self.subTest( segmenter=name ):
                message = rf'^person_backend\.{name}\.min_prob is missing.*above 0 and below 1'
                with self.assertRaisesRegex( RuntimeError, message ):
                    segmenter.resolve_config( {} )
                self.assertEqual( 0, segmenter.resolve_config( { 'min_prob': 0 } )['min_prob'] )

        Path( os.environ[local.ENV_VAR] ).write_text( LOCAL_CONFIG, encoding='utf-8' )
        local.apply( vars( betaconfig ) )
        settings = reverse.settings()
        self.assertEqual( 0, settings['trigger']['min_prob'] )
        self.assertEqual( 0, settings['person_windows']['evidence_min_prob'] )
        self.assertEqual( 0, person.resolve_config( 'yolo11_seg' )['min_prob'] )
        self.assertEqual( 0, person.resolve_config( 'rf_detr_seg' )['min_prob'] )

    def missing_backend_blocks( self ):
        from segmenters import rf_detr_seg, yolo11_seg

        cases = [
            ( 'yolo11_seg', yolo11_seg,
              { 'model_variant': 'n', 'picture_size': 320, 'min_prob': 0, 'nms_iou': 0, 'batch_size': None },
              { 'model_variant': 'one of m, n, s', 'picture_size': 'a positive multiple of 32',
                'nms_iou': 'a number above 0 and below 1' } ),
            ( 'rf_detr_seg', rf_detr_seg,
              { 'model_variant': 'medium', 'min_prob': 0, 'batch_size': None },
              { 'model_variant': 'one of medium, nano, small' } ),
        ]
        for name, segmenter, supplied, other_expectations in cases:
            resolved = segmenter.resolve_config( supplied )
            self.assertEqual( supplied, { key: resolved[key] for key in supplied } )
            expectations = { 'min_prob': 'a number above 0 and below 1',
                             'batch_size': 'a whole number at least 1 or None', **other_expectations }
            for key, expected in expectations.items():
                with self.subTest( backend=name, key=key ):
                    partial = { field: value for field, value in supplied.items() if field != key }
                    with self.assertRaises( RuntimeError ) as error:
                        segmenter.resolve_config( partial )
                    self.assertIn( f'person_backend.{name}.{key} is missing', str( error.exception ) )
                    self.assertIn( f'Expected {expected}.', str( error.exception ) )
