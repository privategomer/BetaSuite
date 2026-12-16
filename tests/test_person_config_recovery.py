"""Recover invalid confidence settings through the settings API."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import betautils_config_store as bu_store
import betautils_protocol as bu_proto
import betautils_serve_config as api
from tests import config_harness


PERSON_THRESHOLDS = (
    ( 'rf_detr_seg', 'min_prob' ),
    ( 'yolo11_seg', 'min_prob' ),
    ( 'yolo11_seg', 'nms_iou' ),
)


class TestPersonConfigRecovery( unittest.TestCase ):

    def setUp( self ):
        self.enterContext( config_harness.shipped() )
        self.local = Path( self.enterContext( tempfile.TemporaryDirectory() ) ) / 'betaconfig_local.py'
        self.store = bu_store.ConfigStore( path=self.local )
        self.enterContext( patch.object( api, '_STORE', self.store ) )

    def save( self, backend='rf_detr_seg', *, reverse=True, person_windows=True, thresholds=None ):
        block = { 'enabled': reverse, 'person_windows': { 'enabled': person_windows },
                  'empty_frame': 'obscure' }
        settings = { 'selected': backend, **( thresholds or {} ) }
        text = f"reverse = {block!r}\nperson_backend = {settings!r}\nencode_crf = 23\n"
        self.local.write_text( text, encoding='utf-8' )
        return text

    def row( self, path, **data ):
        row, = api.config_get( None, { 'paths': [ path ], 'labels': True, **data } )['settings']
        return row

    def assert_invalid( self, method, data, problem ):
        with self.assertRaises( bu_proto.ProtocolError ) as caught:
            method( None, data )
        self.assertEqual( { 'code': 'config.invalid', 'params': { 'problems': [ problem ] } },
                          caught.exception.error )

    def test_active_draft_thresholds_keep_typed_errors_and_form_no_keys( self ):
        for backend, key in PERSON_THRESHOLDS:
            path = f'person_backend.{backend}.{key}'
            original = self.save( backend )
            self.assertTrue( self.store.evaluate( original ).ok )
            for value, received in ( ( 'bad', '<str of 3>' ), ( None, 'None' ), ( '0.5', "'0.5'" ),
                                     ( 0, '0' ), ( 1, '1' ), ( 1.5, '1.5' ) ):
                if value is None or isinstance( value, str ):
                    problem = bu_proto.error( 'config.bad_type', path=path, expected='number', received=received )
                else:
                    problem = bu_proto.error( 'config.out_of_range', path=path, minimum=0, maximum=1,
                                              min_open=True, max_open=True, odd=False, received=received )
                for method, data in (
                    ( api.config_set, { 'values': { path: value }, 'dry_run': True, 'include_draft': True } ),
                    ( api.config_get, { 'overrides': { path: value }, 'labels': True } ),
                ):
                    with self.subTest( path=path, value=value, method=method.__name__ ):
                        with patch.object( bu_store, 'current_keys', wraps=bu_store.current_keys ) as keys:
                            self.assert_invalid( method, data, problem )
                            self.assertEqual( int( method is api.config_set ), keys.call_count )
                        self.assertEqual( original, self.store.text() )

    def test_saved_threshold_can_be_overridden_repaired_and_reset( self ):
        for backend, key in PERSON_THRESHOLDS:
            path = f'person_backend.{backend}.{key}'
            for value, received in ( ( 'bad', '<str of 3>' ), ( None, 'None' ) ):
                with self.subTest( path=path, value=value ):
                    original = self.save( backend, thresholds={ backend: { key: value } } )
                    row = self.row( path )
                    self.assertEqual( ( 'local', value ), ( row['source'], row['value'] ) )
                    overrides = { path: 0.6, 'encode_crf': 25 }
                    override = self.row( path, overrides=overrides )
                    self.assertEqual( ( 'run', 0.6 ), ( override['source'], override['value'] ) )
                    self.assertEqual( [ row['default'], value, 0.6 ],
                                      [ layer['value'] for layer in override['layers'] ] )
                    self.assertEqual( 25, self.row( 'encode_crf', overrides=overrides )['value'] )
                    self.assert_invalid( api.config_set, { 'values': { 'encode_crf': 25 } },
                                         bu_proto.error( 'config.bad_type', path=path, expected='number', received=received ) )

                    draft = api.config_set( None, { 'values': { path: 0.6 }, 'dry_run': True,
                                                    'include_draft': True } )
                    self.assertFalse( draft['written'] )
                    self.assertEqual( 0.6, next( entry['value'] for entry in draft['draft']['settings']
                                                if entry['path'] == path ) )
                    self.assertEqual( original, self.store.text() )

                    self.assertTrue( api.config_set( None, { 'values': { path: 0.6 } } )['written'] )
                    self.assertEqual( 0.6, self.row( path )['value'] )
                    self.save( backend, thresholds={ backend: { key: value } } )
                    self.assertTrue( api.config_reset( None, { 'paths': [ path ] } )['written'] )
                    reset = self.row( path )
                    self.assertEqual( ( 'default', row['default'] ), ( reset['source'], reset['value'] ) )
                    self.assertEqual( 23, self.row( 'encode_crf' )['value'] )
                    self.assertEqual( backend, self.row( 'person_backend.selected' )['value'] )
                    self.assertFalse( api.config_reset( None, { 'paths': [ path ] } )['written'] )

    def test_inactive_segmenter_values_still_report_errors( self ):
        path = 'person_backend.yolo11_seg.nms_iou'
        for backend, reverse, windows in ( ( 'rf_detr_seg', True, True ), ( 'yolo11_seg', False, True ),
                                            ( 'yolo11_seg', True, False ) ):
            with self.subTest( backend=backend, reverse=reverse, windows=windows ):
                self.save( backend, reverse=reverse, person_windows=windows )
                self.assert_invalid( api.config_set, { 'values': { path: None }, 'dry_run': True },
                                     bu_proto.error( 'config.bad_type', path=path, expected='number', received='None' ) )

    def test_other_confidence_settings_keep_typed_errors( self ):
        self.save()
        for path in ( 'global_min_prob', 'detector_backend.nudenet_v3.nms_iou', 'default_min_prob',
                      'reverse.trigger.min_prob', 'reverse.person_windows.evidence_min_prob' ):
            with self.subTest( path=path ):
                with patch.object( bu_store, 'current_keys' ) as keys:
                    self.assert_invalid( api.config_get, { 'overrides': { path: 'bad' }, 'labels': True },
                                         bu_proto.error( 'config.bad_type', path=path, expected='number', received='<str of 3>' ) )
                keys.assert_not_called()

    def test_valid_zero_and_segmenter_cutoffs_still_form_keys( self ):
        self.save()
        values = { 'global_min_prob': 0, 'detector_backend.nudenet_v3.nms_iou': 0,
                   'reverse.trigger.min_prob': 0, 'reverse.person_windows.evidence_min_prob': 0 }
        draft = api.config_set( None, { 'values': values, 'dry_run': True, 'include_draft': True } )
        self.assertEqual( [ 'detection', 'censor' ], draft['moves'] )
        rows = { row['path']: row['value'] for row in draft['draft']['settings'] }
        self.assertEqual( values, { path: rows[path] for path in values } )
        for backend, key in PERSON_THRESHOLDS:
            with self.subTest( backend=backend, key=key ):
                self.save( backend )
                path = f'person_backend.{backend}.{key}'
                self.assertEqual( [ 'censor' ], api.config_set( None, {
                    'values': { path: 0.6 }, 'dry_run': True } )['moves'] )

    def test_baseline_error_does_not_construct_an_invalid_identity( self ):
        self.store.base['person_backend']['rf_detr_seg']['min_prob'] = None
        text = self.save()
        # The baseline must use the same active path as the saved evaluation.
        self.store.base['reverse']['enabled'] = True
        self.store.base['reverse']['person_windows']['enabled'] = True
        evaluation = self.store.evaluate( text )
        self.assertTrue( evaluation.ok, evaluation.errors )
        self.assertEqual( {}, evaluation.keys )
