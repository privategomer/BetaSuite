"""Discoverable profile tuning and recovery from obsolete admission overrides."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import betautils_serve_config as serve
import betautils_settings as settings
from betautils_config_store import ConfigStore
from betautils_protocol import ProtocolError
from tests import config_harness
from tools.maintenance import generate_settings_reference as reference


PROFILE_PATTERN = 'detector_backend.<backend>.profiles.variants.<profile>.item_overrides.<label>'
PROFILE_PATH = 'detector_backend.nudenet_v3.profiles.variants.scene.item_overrides.face_masc'
THRESHOLDS = { 'min_prob': 0.47, 'min_prob_continue': 0.13 }
TRACK_GAP = PROFILE_PATH + '.track_max_gap'
OLD_SETTINGS = {
    PROFILE_PATH + '.' + field: value for field, value in THRESHOLDS.items()
}
VALID_SCOPES = (
    ( 'detector_backend.<backend>.item_overrides.<label>',
      'detector_backend.nudenet_v3.item_overrides.face_masc' ),
    ( 'detector_backend.nudenet_v3.variants.<model_variant>.item_overrides.<label>',
      'detector_backend.nudenet_v3.variants.640m.item_overrides.face_masc' ),
    ( 'reverse.censor.overrides.<label>', 'reverse.censor.overrides.exposed_breast' ),
    ( 'reverse.windows.<label>', 'reverse.windows.face_femme' ),
)


class TestProfileAdmissionSchema( unittest.TestCase ):

    def setUp( self ):
        self.enterContext( config_harness.shipped() )
        directory = self.enterContext( tempfile.TemporaryDirectory() )
        self.local = Path( directory ) / 'betaconfig_local.py'
        self.store = ConfigStore( path=str( self.local ) )
        self.enterContext( patch.object( serve, 'store', return_value=self.store ) )

    def test_schema_and_help_offer_only_usable_profile_fields( self ):
        schema_paths = { row['path'] for row in serve.config_schema( None, {} )['settings'] }
        pages = reference.render_reference()
        help_bundle = reference.build_help_bundle( pages )
        for field in ( *THRESHOLDS, 'track_max_gap', 'confirm_score' ):
            with self.subTest( field=field ):
                path = PROFILE_PATTERN + '.' + field
                name = reference.page_name( path )
                active = field not in THRESHOLDS
                self.assertEqual( active, path in schema_paths )
                self.assertEqual( active, name in pages )
                self.assertEqual( active, path in help_bundle['settings'] )
                self.assertEqual( active, 'docs/settings/' + name in help_bundle['pages']['en-US'] )

    def test_alternatives_are_advertised_and_can_be_edited( self ):
        schema_paths = { row['path'] for row in serve.config_schema( None, {} )['settings'] }
        for pattern, concrete in VALID_SCOPES:
            with self.subTest( scope=concrete ):
                values = { concrete + '.' + field: value for field, value in THRESHOLDS.items() }
                self.assertTrue( { pattern + '.' + field for field in THRESHOLDS } <= schema_paths )
                updates = { 'reverse.enabled': True, **values } if concrete.startswith( 'reverse.' ) else values
                result = serve.config_set( None, { 'values': updates, 'dry_run': True, 'include_draft': True } )
                rows = { row['path']: row['value'] for row in result['draft']['settings'] }
                self.assertEqual( values, { key: rows[key] for key in values } )
                self.assertFalse( result['written'] )
        self.assertFalse( self.local.exists() )

    def test_draft_input_gets_the_specific_rule_and_never_writes( self ):
        for handler, field in ( ( serve.config_get, 'overrides' ), ( serve.config_set, 'values' ) ):
            for path, value in OLD_SETTINGS.items():
                with self.subTest( handler=handler.__name__, path=path ), self.assertRaises( ProtocolError ) as err:
                    handler( None, { field: { path: value } } )
                self.assertEqual( 'config.invalid', err.exception.code )
                self.assertEqual( [ { 'code': 'config.rule', 'params': {
                    'rule': 'profiles.unused_threshold', 'path': path
                } } ], err.exception.error['params']['problems'] )
        self.assertFalse( self.local.exists() )

    def test_local_input_has_removal_guidance_and_stays_repairable( self ):
        self.local.write_text( "detector_backend = {'nudenet_v3': {'profiles': {'variants': {"
                               "'scene': {'item_overrides': {'face_masc': {"
                               "'min_prob': 0.47, 'min_prob_continue': 0.13, 'track_max_gap': 1.0"
                               "}}}}}}}\n", encoding='utf-8' )
        saved = self.store.text()
        evaluation = self.store.evaluate( saved )
        self.assertFalse( evaluation.ok )
        errors = { error.params['path']: error for error in evaluation.errors }
        self.assertEqual( OLD_SETTINGS.keys(), errors.keys() )
        for path, value in OLD_SETTINGS.items():
            with self.subTest( path=path ):
                error = errors[path]
                self.assertEqual( 'profiles.unused_threshold', error.params['rule'] )
                self.assertIn( repr( value ), error )
                self.assertIn( 'Remove this key and set it on the backend, model variant or reverse label', error )

        dry = serve.config_reset( None, { 'paths': list( OLD_SETTINGS ), 'dry_run': True } )
        self.assertFalse( dry['written'] )
        self.assertEqual( saved, self.store.text() )
        reset = serve.config_reset( None, { 'paths': list( OLD_SETTINGS ) } )
        self.assertTrue( reset['written'] )
        self.assertEqual( { TRACK_GAP: 1.0 }, self.profile_values() )
        edit = serve.config_set( None, { 'values': { TRACK_GAP: 1.25 } } )
        self.assertEqual( [ 'censor' ], edit['moves'] )
        self.assertEqual( { TRACK_GAP: 1.25 }, self.profile_values() )
        self.assertFalse( serve.config_reset( None, { 'paths': list( OLD_SETTINGS ) } )['written'] )

    def test_typo_suggestions_withdraw_thresholds_and_keep_tracking( self ):
        for field in THRESHOLDS:
            self.assertIsNone( settings.suggestion( PROFILE_PATH + '.' + field + 'x' ) )
        self.assertEqual( TRACK_GAP, settings.suggestion( TRACK_GAP + 'x' ) )

    def profile_values( self ):
        rows = serve.config_get( None, { 'paths': [ PROFILE_PATH ] } )['settings']
        return { row['path']: row['value'] for row in rows if row['source'] == 'local' }
