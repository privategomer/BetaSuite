"""Admission, continuation and independent evidence gates on synthetic settings."""

import math
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import patch

import betaconfig as cfg
import betautils_config as config
import betautils_reverse as reverse
import betautils_serve_config as serve
import betautils_settings as settings
import betautils_track as track
from betautils_config_store import ConfigStore
from betautils_protocol import ProtocolError
from tests import config_harness


BACKEND = 'detector_backend.nudenet_v3'
FACE = 'face_masc'
LABEL = BACKEND + '.item_overrides.' + FACE
VARIANT = BACKEND + '.variants.640m.item_overrides.' + FACE
PROFILE = BACKEND + '.profiles.variants.scene.item_overrides.' + FACE


class TestThresholdValidation( unittest.TestCase ):
    def setUp( self ):
        self.enterContext( config_harness.shipped() )
        cfg.items_to_censor = [ FACE, 'exposed_vulva' ]
        cfg.global_min_prob = 0.12
        self.backend = cfg.detector_backend['nudenet_v3']
        self.backend['model_variant'] = '320n'
        self.face = self.backend['item_overrides'][FACE]
        self.variant = self.backend['variants']['640m']['item_overrides'][FACE]
        self.rule = self.backend['class_promotion']['exposed_vulva'][0]

    def problem( self, path, rule, value, *, comparison=None ):
        errors = config._collect_validation_errors()
        expected = { 'path': path, 'rule': rule }
        if comparison is not None:
            expected.update( received=value, comparison_path=comparison[0], comparison_value=comparison[1] )
        self.assertEqual( [ expected ], [ e.params for e in errors ], errors )
        self.assertIn( repr( value ), errors[0] )
        return errors[0]

    def test_default_start_must_exceed_the_effective_floor_even_at_zero( self ):
        for start, floor in ( ( 0, 0 ), ( 0.08, 0.12 ), ( 0.12, 0.12 ) ):
            with self.subTest( start=start, floor=floor ):
                cfg.global_min_prob = floor
                cfg.default_min_prob = start
                problem = self.problem( 'default_min_prob', 'min_prob.default_below_floor', start,
                                        comparison=( 'global_min_prob', floor ) )
                self.assertEqual( f'default_min_prob ({start!r}) is at or below global_min_prob ({floor!r}). '
                                  'Raise default_min_prob above global_min_prob.', problem )
                cfg.default_min_prob = 0.13
                self.assertEqual( [], config._collect_validation_errors() )

    def test_every_model_checks_the_winning_source_even_without_a_shared_look( self ):
        self.assertNotIn( FACE, cfg.item_overrides )
        for path in ( LABEL, VARIANT, 'detector_backend.retinanet_v2.item_overrides.' + FACE ):
            for value in ( 0, 0.08, cfg.global_min_prob ):
                with self.subTest( path=path, value=value ), config_harness.preserved():
                    config_harness.set_path( tuple( path.split( '.' ) ), { 'min_prob': value } )
                    error = self.problem( path + '.min_prob', 'min_prob.label_below_floor', value,
                                          comparison=( 'global_min_prob', 0.12 ) )
                    self.assertIn( 'global_min_prob', error )
                    self.assertIn( '0.12', error )

    def test_zero_floor_and_a_shadowed_backend_value( self ):
        cfg.global_min_prob = 0
        self.face['min_prob'] = 0
        self.backend['variants']['320n'] = { 'item_overrides': { FACE: { 'min_prob': 0.01 } } }
        self.assertEqual( [], config._collect_validation_errors() )
        del self.backend['variants']['320n']
        self.problem( LABEL + '.min_prob', 'min_prob.label_below_floor', 0,
                      comparison=( 'global_min_prob', 0 ) )

    def test_reverse_only_applies_when_enabled_and_wins_over_the_variant( self ):
        self.backend['model_variant'] = '640m'
        for path in ( 'reverse.windows', 'reverse.censor.overrides' ):
            with self.subTest( path=path ), config_harness.preserved():
                if path == 'reverse.windows':
                    cfg.reverse['censor']['labels'] = []
                entry = { 'min_prob': 0.08 }
                config_harness.set_path( ( *path.split( '.' ), FACE ), entry )
                self.assertEqual( [], config._collect_validation_errors() )
                cfg.reverse['enabled'] = True
                self.assertEqual( 0.08, config.get_label_settings( FACE )['min_prob'] )
                self.problem( path + '.' + FACE + '.min_prob', 'min_prob.label_below_floor', 0.08,
                              comparison=( 'global_min_prob', 0.12 ) )
                entry['min_prob'] = 0.46
                cfg.detector_backend['nudenet_v3']['variants']['640m']['item_overrides'][FACE]['min_prob'] = 0
                self.assertEqual( [], config._collect_validation_errors() )

    def test_partial_reverse_override_uses_the_inherited_start_not_the_default( self ):
        cfg.default_min_prob = 0.2
        cfg.detector_backend['retinanet_v2']['item_overrides'][FACE] = { 'min_prob': 0.4 }
        cfg.reverse.update( enabled=True, windows={ FACE: { 'min_prob_continue': 0.25 } } )
        cfg.reverse['censor']['labels'] = []
        self.variant['min_prob'] = 0.25
        self.assertEqual( [], config._collect_validation_errors() )
        self.variant['min_prob'] = 0.24
        error = self.problem( 'reverse.windows.face_masc.min_prob_continue', 'label.hysteresis_inverted', 0.25,
                              comparison=( VARIANT + '.min_prob', 0.24 ) )
        self.assertIn( '640m', error )
        self.assertIn( '0.24', error )

    def test_default_continuation_is_inherited_per_key_and_none_disables_it( self ):
        cfg.default_min_prob_continue = 0.12
        self.problem( 'default_min_prob_continue', 'label.hysteresis_below_floor', 0.12,
                      comparison=( 'global_min_prob', 0.12 ) )
        cfg.default_min_prob_continue = 0.15
        error = self.problem( 'default_min_prob_continue', 'label.hysteresis_inverted', 0.15,
                              comparison=( VARIANT + '.min_prob', 0.14 ) )
        self.assertIn( '640m', error )
        self.variant['min_prob_continue'] = None
        self.assertEqual( [], config._collect_validation_errors() )

    def test_reverse_start_can_invert_inherited_continuation( self ):
        self.face['min_prob_continue'] = 0.14
        cfg.reverse['enabled'] = True
        cfg.reverse['censor']['overrides'] = { FACE: { 'min_prob': 0.13 } }
        error = self.problem( LABEL + '.min_prob_continue', 'label.hysteresis_inverted', 0.14,
                              comparison=( 'reverse.censor.overrides.face_masc.min_prob', 0.13 ) )
        self.assertIn( 'reverse', error )
        self.assertIn( '0.13', error )

    def test_profiles_cannot_change_gates_already_applied_before_tracking( self ):
        cfg.default_profile_enabled = False
        cfg.force_structure_profile = 'scene'
        for key, value in ( ( 'min_prob', 0.08 ), ( 'min_prob', 0.6 ), ( 'min_prob', 1.0 ),
                            ( 'min_prob_continue', 0.13 ) ):
            with self.subTest( key=key, value=value ):
                config_harness.set_path( tuple( PROFILE.split( '.' ) ), { key: value } )
                self.problem( PROFILE + '.' + key, 'profiles.unused_threshold', value )

    def test_admission_uses_the_model_pair_before_tracking( self ):
        self.face.update( min_prob=0.5, min_prob_continue=0.2 )
        config_harness.set_path( tuple( PROFILE.split( '.' ) ), { 'min_prob': 0.9, 'min_prob_continue': 0.7 } )
        raw = [ dict( class_id=FACE, score=score, x=10, y=10, w=40, h=40, t=index, size=320 )
                for index, score in enumerate( ( 0.2, 0.5, 0.6 ) ) ]
        boxes, _stats = track.prepare_tracking_inputs( raw, 320, 320, rng=random.Random( 5 ) )
        self.assertEqual( [ ( 0.5, True ), ( 0.6, False ) ],
                          [ ( box['score'], box['provisional'] ) for box in boxes ] )

    def test_local_and_draft_values_are_checked_together_without_changing_live_settings( self ):
        store = ConfigStore( path=None )
        path = LABEL + '.min_prob'
        text = "detector_backend = {'nudenet_v3': {'item_overrides': {'face_masc': {'min_prob': 0.13}}}}\n"
        self.assertTrue( store.evaluate( text ).ok )
        draft = store.evaluate( text, { ( 'global_min_prob', ): 0.13 } )
        self.assertEqual( [ path ], [ e.params['path'] for e in draft.errors ] )
        self.assertTrue( store.evaluate( text, { ( 'global_min_prob', ): 0.13,
                                                tuple( path.split( '.' ) ): 0.14 } ).ok )
        self.assertEqual( 0.12, cfg.global_min_prob )

    def test_only_explicit_promotion_and_evidence_gates_warn( self ):
        evidence = self.rule['requires'][0]
        for block in ( self.rule, evidence ):
            del block['min_prob']
        for listed in ( True, False ):
            self.backend['class_promotion']['exposed_vulva'] = [ self.rule ] if listed else self.rule
            for value in ( None, 0, 0.08, 0.12, 0.13 ):
                with self.subTest( listed=listed, value=value ):
                    for block in ( self.rule, evidence ):
                        if value is None:
                            block.pop( 'min_prob', None )
                        else:
                            block['min_prob'] = value
                    self.assertEqual( [], config._collect_validation_errors() )
                    warnings = [ w for w in config._collect_validation_warnings() if 'global_min_prob' in w ]
                    if value is None or value == 0.13:
                        self.assertEqual( [], warnings )
                        continue
                    self.assertEqual( 2, len( warnings ) )
                    base = "['class_promotion']['exposed_vulva']" + ( '[0]' if listed else '' )
                    for where, warning in zip( ( base, base + "['requires'][0]" ), warnings ):
                        self.assertIn( where + "['min_prob']", warning )
                        self.assertIn( repr( value ), warning )

    def test_confirmation_can_legitimately_accept_every_started_track( self ):
        self.face.update( min_track_hits=2, confirm_score=0.08 )
        self.assertEqual( [], config._collect_validation_errors() )
        self.assertTrue( any( 'confirm_score' in w and '0.08' in w and 'min_prob' in w
                              for w in config._collect_validation_warnings() ) )
        self.face['confirm_score'] = 0.8
        self.assertFalse( any( 'confirm_score' in w for w in config._collect_validation_warnings() ) )

    def test_confirmation_warning_does_not_mask_registry_errors( self ):
        self.face.update( min_track_hits='two', confirm_score=0.08 )
        config._collect_validation_warnings()
        error, = config._collect_validation_errors()
        self.assertEqual( 'config.bad_type', error.code )
        self.assertEqual( LABEL + '.min_track_hits', error.params['path'] )

    def test_profile_confirmation_is_subordinate_to_reverse_and_requires_multiple_hits( self ):
        cfg.force_structure_profile = 'scene'
        self.face.update( min_track_hits=2, min_prob=0.4, confirm_score=0.08 )
        config_harness.set_path( tuple( PROFILE.split( '.' ) ), { 'confirm_score': None } )
        self.assertFalse( any( 'confirm_score' in w for w in config._collect_validation_warnings() ) )
        config_harness.set_path( tuple( PROFILE.split( '.' ) ), { 'confirm_score': 0.4 } )
        self.assertEqual( [], config._collect_validation_errors() )
        self.assertTrue( any( PROFILE + '.confirm_score' in w for w in config._collect_validation_warnings() ) )
        cfg.reverse['enabled'] = True
        override = { 'min_track_hits': 1 }
        cfg.reverse['censor']['overrides'] = { FACE: override }
        self.assertFalse( any( 'confirm_score' in w for w in config._collect_validation_warnings() ) )
        override.update( min_track_hits=2, confirm_score=0.8 )
        self.assertFalse( any( 'confirm_score' in w for w in config._collect_validation_warnings() ) )
        override['confirm_score'] = 0.13
        self.assertTrue( any( 'reverse.censor.overrides.face_masc.confirm_score' in w
                              for w in config._collect_validation_warnings() ) )

    def test_partial_reverse_settings_check_inherited_thresholds_when_active( self ):
        cfg.reverse = { 'enabled': True, 'person_windows': { 'enabled': True } }
        defaults = reverse.settings()
        cfg.global_min_prob = max( defaults['trigger']['min_prob'],
                                   defaults['person_windows']['evidence_min_prob'] ) + 0.01
        errors = []
        config._validate_reverse( errors, config._valid_class_names() )
        self.assertEqual( [
            dict( rule='reverse_trigger.below_floor', path='reverse.trigger.min_prob',
                  received=defaults['trigger']['min_prob'], comparison_path='global_min_prob',
                  comparison_value=cfg.global_min_prob ),
            dict( rule='person_windows.below_floor', path='reverse.person_windows.evidence_min_prob',
                  received=defaults['person_windows']['evidence_min_prob'], comparison_path='global_min_prob',
                  comparison_value=cfg.global_min_prob ),
        ], [ error.params for error in errors ] )
        cfg.reverse['enabled'] = False
        errors = []
        config._validate_reverse( errors, config._valid_class_names() )
        self.assertEqual( [], errors )

    def test_reverse_evidence_and_trigger_allow_equality_and_ignore_segmentation_scores( self ):
        cfg.reverse['enabled'] = True
        cfg.reverse['person_windows']['enabled'] = True
        cfg.person_backend['rf_detr_seg']['min_prob'] = 0.08
        for block, key, rule in ( ( 'trigger', 'min_prob', 'reverse_trigger.below_floor' ),
                                  ( 'person_windows', 'evidence_min_prob', 'person_windows.below_floor' ) ):
            cfg.reverse[block][key] = 0.08
            self.problem( 'reverse.' + block + '.' + key, rule, 0.08, comparison=( 'global_min_prob', 0.12 ) )
            cfg.reverse[block][key] = cfg.global_min_prob
            self.assertEqual( [], config._collect_validation_errors() )


class TestLabelStartBound( unittest.TestCase ):
    START_SCOPES = (
        ( 'default_min_prob', 'default_min_prob' ),
        ( 'detector_backend.<backend>.item_overrides.<label>.min_prob', LABEL + '.min_prob' ),
        ( 'detector_backend.<backend>.item_overrides.<label>.min_prob',
          'detector_backend.retinanet_v2.item_overrides.face_masc.min_prob' ),
        ( BACKEND + '.variants.<model_variant>.item_overrides.<label>.min_prob', VARIANT + '.min_prob' ),
        ( 'reverse.censor.overrides.<label>.min_prob', 'reverse.censor.overrides.face_masc.min_prob' ),
        ( 'reverse.windows.<label>.min_prob', 'reverse.windows.face_femme.min_prob' ),
    )

    def setUp( self ):
        self.enterContext( config_harness.shipped() )
        cfg.items_to_censor = [ FACE ]
        cfg.detector_backend['selected'] = 'nudenet_v3'
        cfg.detector_backend['nudenet_v3']['model_variant'] = '320n'
        directory = self.enterContext( tempfile.TemporaryDirectory() )
        self.local = Path( directory ) / 'betaconfig_local.py'
        self.store = ConfigStore( path=str( self.local ) )
        self.enterContext( patch.object( serve, 'store', return_value=self.store ) )

    def test_start_bound_in_schema_dry_run_and_run_overrides( self ):
        schema = { row['path']: row for row in serve.config_schema( None, {} )['settings'] }
        for pattern, path in self.START_SCOPES:
            with self.subTest( path=path ):
                entry = settings.find( path )
                self.assertEqual( [], settings.check_value( path, 0, entry ) )
                self.assertEqual( [ 'config.out_of_range' ],
                                  [ error.code for error in settings.check_value( path, -0.01, entry ) ] )
                row = schema[pattern]
                self.assertEqual( ( 0, 1, False, True ),
                                  ( row['minimum'], row['maximum'], row.get( 'min_open', False ),
                                    row.get( 'max_open', False ) ) )
                problem = { 'code': 'config.out_of_range', 'params': {
                    'path': path, 'received': '1.0', 'minimum': 0, 'maximum': 1,
                    'min_open': False, 'max_open': True, 'odd': False
                } }
                # Reject stored edits and run overrides even when this scope is inactive.
                with self.assertRaises( ProtocolError ) as rejected:
                    serve.config_set( None, { 'values': { path: 1.0 }, 'dry_run': True, 'include_draft': True } )
                self.assertEqual( 'config.invalid', rejected.exception.code )
                self.assertEqual( [ problem ], rejected.exception.error['params']['problems'] )
                with self.assertRaises( ProtocolError ) as rejected:
                    serve.config_get( None, { 'overrides': { path: 1.0 } } )
                self.assertEqual( 'config.invalid', rejected.exception.code )
                self.assertEqual( [ problem ], rejected.exception.error['params']['problems'] )

                value = math.nextafter( 1.0, 0.0 )
                draft = serve.config_set( None, { 'values': { path: value }, 'dry_run': True,
                                                 'include_draft': True } )['draft']
                rows = { row['path']: row['value'] for row in draft['settings'] }
                self.assertEqual( value, rows[path] )
        self.assertFalse( self.local.exists() )

    def test_nonfinite_start_and_continuation_cutoffs_are_rejected_at_every_scope( self ):
        for _, start_path in self.START_SCOPES:
            for path, min_open in ( ( start_path, False ), ( start_path + '_continue', True ) ):
                for value in ( math.nan, math.inf, -math.inf ):
                    with self.subTest( path=path, value=value ), config_harness.preserved():
                        config_harness.set_path( tuple( path.split( '.' ) ), value )
                        errors = config._collect_validation_errors()
                        self.assertEqual( [ { 'code': 'config.out_of_range', 'params': {
                            'path': path, 'received': repr( value ), 'minimum': 0, 'maximum': 1,
                            'min_open': min_open, 'max_open': True, 'odd': False
                        } } ], [ error.as_error() for error in errors ] )
                        lower = 'above 0' if min_open else 'at least 0'
                        self.assertIn( f'finite number {lower} and below 1, got {value!r}', errors[0] )

    def test_saved_overflow_literal_can_be_diagnosed_and_reset( self ):
        self.local.write_text( 'default_min_prob_continue = 1e309\n', encoding='utf-8' )
        error, = self.store.evaluate( self.store.text() ).errors
        self.assertEqual( 'default_min_prob_continue', error.params['path'] )
        self.assertIn( 'finite number above 0 and below 1, got inf', error )
        reset = serve.config_reset( None, { 'paths': [ 'default_min_prob_continue' ] } )
        self.assertTrue( reset['written'] )
        self.assertTrue( self.store.evaluate( self.store.text() ).ok )

    def test_invalid_local_literal_is_diagnosed_and_repairable( self ):
        path = LABEL + '.min_prob'
        saved = "detector_backend = {'nudenet_v3': {'item_overrides': {'face_masc': {'min_prob': 1.0}}}}\n"
        self.local.write_text( saved, encoding='utf-8' )
        error, = self.store.evaluate( saved ).errors
        self.assertEqual( path, error.params['path'] )
        self.assertIn( 'at least 0 and below 1, got 1.0', error )
        row, = serve.config_get( None, { 'paths': [ path ] } )['settings']
        self.assertEqual( ( 1.0, 'local' ), ( row['value'], row['source'] ) )

        value = math.nextafter( 1.0, 0.0 )
        self.assertTrue( serve.config_set( None, { 'values': { path: value } } )['written'] )
        row, = serve.config_get( None, { 'paths': [ path ] } )['settings']
        self.assertEqual( ( value, 'local' ), ( row['value'], row['source'] ) )
        self.local.write_text( saved, encoding='utf-8' )
        self.assertTrue( serve.config_reset( None, { 'paths': [ path ] } )['written'] )
        self.assertTrue( self.store.evaluate( self.store.text() ).ok )

    def test_inclusive_confirmation_and_promotion_thresholds_still_accept_one( self ):
        backend = cfg.detector_backend['nudenet_v3']
        backend['item_overrides'][FACE]['confirm_score'] = 1.0
        rule = backend['class_promotion']['exposed_vulva'][0]
        rule['min_prob'] = 1.0
        rule['requires'][0]['min_prob'] = 1.0
        self.assertEqual( [], config._collect_validation_errors() )

    def test_a_perfect_score_clears_the_nearest_valid_cutoff_but_a_tie_does_not( self ):
        value = math.nextafter( 1.0, 0.0 )
        cfg.detector_backend['nudenet_v3']['item_overrides'][FACE]['min_prob'] = value
        self.assertEqual( [], config._collect_validation_errors() )
        raw = [ dict( class_id=FACE, score=score, x=10, y=10, w=40, h=40, t=index, size=320 )
                for index, score in enumerate( ( value, 1.0 ) ) ]
        boxes, _stats = track.prepare_tracking_inputs( raw, 320, 320, rng=random.Random( 5 ) )
        self.assertEqual( [ ( 1.0, False ) ], [ ( box['score'], box['provisional'] ) for box in boxes ] )
