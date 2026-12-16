"""Suppression settings from the engine store through the original detections."""

import ast
import copy
import io
import json
import random
import subprocess
import sys
import types
import unittest
from unittest import mock

import betaconfig
import betautils_cache_paths as cache
import betautils_config as config
import betautils_detector as detector
import betautils_still as still
import betautils_track as track
from tests import config_harness as harness
from tests.test_derive_suppression_rules import _make_block, dsr
from tests.test_face_style_compat import raw, video
from tests.test_serve_config import _ConfigEngineTest
from tests.test_structure_bench import betabench, _quiet_logger
from tools.analysis import analyze_suppression_pairs as pairs
from tools.tuning import ab_experiments


TARGET = 'exposed_breast'
OTHER = 'covered_breast'
PREFIX = 'detector_backend.nudenet_v3.'
RULES = PREFIX + 'class_suppression'
CUTOFF = PREFIX + 'item_overrides.{}.min_prob'
BOTH = dict( suppressed_by=OTHER, min_iou=0.5, condition='both_above_threshold',
             variants=[ '320n' ], require_unique_match=True )
MARGIN = dict( suppressed_by=OTHER, min_iou=0.5, margin=0.0 )


def example():
    target = raw( TARGET, 10 )
    winner = dict( raw( OTHER, 10, 0.6 ), w=40 )
    return [ target, winner ]


class TestSavedSuppression( _ConfigEngineTest ):

    def test_inactive_sibling_keeps_render_keys_across_apply_and_restart( self ):
        sibling = dict( suppressed_by='exposed_buttocks', margin=0.133, min_iou=0.175, variants=[ '640m' ] )
        probe = """
import json, sys
import betautils_detector as detector
import betautils_serve_estimate as estimate
import betautils_track as track

context = estimate.context()
saved = detector.get_class_suppression(include_inactive=True)
kept, _ = track.apply_class_suppression(json.loads(sys.argv[1]))
print(json.dumps([saved[sys.argv[2]], kept, context['video_detection_keys'],
                  context['photo_censor_key'], context['video_censor_keys']]))
"""

        def apply_and_restart( entries, expected_moves, **settings ):
            engine = self.engine()
            values = { RULES: { TARGET: entries }, **settings }
            before = self.text()
            draft = engine.request( 'config.set', { 'values': values, 'dry_run': True, 'include_draft': True } )
            self.assertTrue( draft['ok'], draft )
            self.assertEqual( before, self.text() )
            applied = engine.request( 'config.set', { 'values': values } )
            self.assertTrue( applied['ok'], applied )
            self.assertEqual( draft['data']['moves'], applied['data']['moves'] )
            if expected_moves is not None:
                self.assertEqual( expected_moves, applied['data']['moves'] )
            self.assertTrue( engine.request( 'shutdown' )['ok'] )
            self.assertEqual( 0, engine.wait() )
            output = subprocess.check_output( [ sys.executable, '-c', probe, json.dumps( example() ), TARGET ],
                                              text=True )
            saved, kept, raw_keys, photo, videos = json.loads( output.splitlines()[-1] )
            self.assertEqual( entries, saved )
            return kept, raw_keys, photo, videos

        initial = { PREFIX + 'model_variant': '320n', 'items_to_censor': [ TARGET ],
                    CUTOFF.format( TARGET ): 0.4, CUTOFF.format( OTHER ): 0.4 }
        before = apply_and_restart( BOTH, None, **initial )
        self.assertEqual( example()[1:], before[0] )
        self.assertEqual( before, apply_and_restart( [ BOTH, sibling ], [] ) )
        self.assertEqual( before, apply_and_restart( [ BOTH ], [] ) )
        kept, raw_keys, photo, videos = apply_and_restart( dict( BOTH, min_iou=0.51 ), [ 'censor' ] )
        self.assertEqual( example(), kept )
        self.assertEqual( before[1], raw_keys )
        self.assertNotEqual( before[2], photo )
        self.assertNotEqual( before[3], videos )

    def test_editor_draft_links_the_winning_cutoff_and_preserves_other_rules( self ):
        engine = self.engine()
        backend = CUTOFF.format( OTHER )
        variant = PREFIX + f'variants.320n.item_overrides.{OTHER}.min_prob'
        reverse = f'reverse.windows.{OTHER}.min_prob'
        legacy = dict( suppressed_by='face_masc', condition='640m_face_thresholds', min_iou=0.975 )
        initial = { RULES: { TARGET: [ dict( MARGIN, variants=[ '320n' ] ) ], 'face_femme': legacy },
                    PREFIX + 'model_variant': '320n', 'items_to_censor': [ TARGET ],
                    CUTOFF.format( TARGET ): 0.4, backend: 0.4 }
        self.assertTrue( engine.request( 'config.set', { 'values': initial } )['ok'] )
        before = self.text()

        def verify( view, source, cutoff, rule ):
            settings = { row['path']: row['value'] for row in view['settings'] }
            self.assertEqual( rule, settings[RULES][TARGET] )
            self.assertEqual( legacy, settings[RULES]['face_femme'] )
            field = next( item['fields']['min_prob'] for item in view['labels'] if item['label'] == OTHER )
            self.assertEqual( ( source, cutoff ), ( field['source'], field['value'] ) )
            self.assertEqual( [ source ], [ row['source'] for row in field['chain'] if row.get( 'wins' ) ] )
            self.assertEqual( cutoff, settings[source] )

        changed = { RULES: { TARGET: [ BOTH ], 'face_femme': legacy }, variant: 0.5,
                    'reverse.enabled': True, f'reverse.windows.{OTHER}.censor_style': { 'type': 'show' },
                    reverse: 0.6 }
        dry = { 'values': changed, 'dry_run': True, 'include_draft': True }
        checked = engine.request( 'config.set', dry )
        self.assertTrue( checked['ok'], checked )
        verify( checked['data']['draft'], reverse, 0.6, [ BOTH ] )
        self.assertEqual( before, self.text() )
        verify( engine.request( 'config.get', { 'labels': True } )['data'], backend, 0.4, initial[RULES][TARGET] )
        self.assertTrue( engine.request( 'config.set', { 'values': changed } )['ok'] )
        self.assertTrue( engine.request( 'config.set', { 'values': { 'reverse.enabled': False, 'encode_crf': 19 } } )['ok'] )
        self.assertTrue( engine.request( 'shutdown' )['ok'] )
        self.assertEqual( 0, engine.wait() )
        reopened = self.engine()
        verify( reopened.request( 'config.get', { 'labels': True } )['data'], variant, 0.5, [ BOTH ] )

    def test_apply_restart_and_read_the_same_decision_in_a_fresh_cli_process( self ):
        engine = self.engine()
        fields = engine.request( 'config.schema' )['data']['rules']['suppression']
        self.assertEqual( 'margin', fields['condition']['default'] )
        self.assertIs( False, fields['require_unique_match']['default'] )
        self.assertEqual( [ '320n', '640m' ], fields['variants']['choices'] )
        values = { RULES: { TARGET: [ BOTH ] }, PREFIX + 'model_variant': '320n',
                   'items_to_censor': [ TARGET ], CUTOFF.format( TARGET ): 0.4, CUTOFF.format( OTHER ): 0.4 }
        for changes, expected in ( ( values, example()[1:] ), ( { CUTOFF.format( OTHER ): 0.6 }, example() ) ):
            result = engine.request( 'config.set', { 'values': changes } )
            self.assertTrue( result['ok'], result )
            if changes is not values:
                self.assertEqual( [ 'censor' ], result['data']['moves'] )
            self.assertTrue( engine.request( 'shutdown' )['ok'] )
            self.assertEqual( 0, engine.wait() )
            engine = self.engine()
            saved = engine.request( 'config.get', { 'paths': [ RULES ], 'labels': True } )['data']
            self.assertEqual( [ BOTH ], saved['settings'][0]['value'][TARGET] )
            gate = next( item['fields']['min_prob'] for item in saved['labels'] if item['label'] == OTHER )
            self.assertEqual( CUTOFF.format( OTHER ), gate['source'] )
            self.assertEqual( changes[gate['source']], gate['value'] )
            output = subprocess.check_output( [
                sys.executable, '-c', 'import json, sys, betautils_track as track\n'
                'print(json.dumps(track.apply_class_suppression(json.loads(sys.argv[1]))[0]))',
                json.dumps( example() ) ], text=True )
            self.assertEqual( expected, json.loads( output.strip().splitlines()[-1] ) )

    def test_invalid_rules_are_structured_errors_and_do_not_write( self ):
        engine = self.engine()
        for change in ( dict( margin=0 ), dict( variants=[] ), dict( variants=[ 'unknown' ] ),
                        dict( condition='unknown' ), dict( suppressed_by=TARGET ),
                        dict( require_unique_match=1 ) ):
            result = engine.request( 'config.set', { 'values': { RULES: { TARGET: [ dict( BOTH, **change ) ] } } } )
            self.assertError( result, 'config.invalid' )
            problem = result['error']['params']['problems'][0]
            self.assertIn( 'class_suppression', problem['params']['path'] )
            self.assertIn( next( iter( change ) ), problem['params']['path'] )
            self.assertIsNone( self.text() )


class TestSuppression( unittest.TestCase ):

    def setUp( self ):
        self.enterContext( harness.shipped() )
        betaconfig.detector_backend['selected'] = 'nudenet_v3'
        self.backend = betaconfig.detector_backend['nudenet_v3']
        self.backend['model_variant'] = '320n'
        betaconfig.items_to_censor = [ TARGET ]
        for label in ( TARGET, OTHER ):
            self.backend['item_overrides'][label]['min_prob'] = 0.4
        self.rules = self.backend['class_suppression']
        self.rules[TARGET] = [ dict( BOTH ) ]
        config.invalidate_config_caches()

    def test_qualifying_edges_only_and_uniqueness_both_ways( self ):
        target, other = example()
        for rule, winner in ( ( BOTH, other ), ( dict( MARGIN, condition='margin', require_unique_match=True ),
                                                dict( other, score=0.9 ) ) ):
            self.rules[TARGET] = [ rule ]
            for rows in ( [ target, winner ], [ winner, target ], [ target, winner, dict( winner, score=0.4 ) ] ):
                before = copy.deepcopy( rows )
                kept, counts = track.apply_class_suppression( rows )
                self.assertEqual( [ box for box in before if box['class_id'] == OTHER ], kept )
                self.assertEqual( before, rows )
                self.assertEqual( { TARGET + '<-' + OTHER: dict( total=1, renderable=0 ) }, counts )
            for rows in ( [ target, winner, target ], [ target, winner, winner ],
                          [ target, dict( winner, t=0.000001 ) ], [ target, dict( winner, w=39.99 ) ] ):
                self.assertEqual( ( rows, {} ), track.apply_class_suppression( rows ) )
            self.rules[TARGET] = [ dict( rule, require_unique_match=False ) ]
            for rows in ( [ target, winner, target ], [ target, winner, winner ] ):
                self.assertEqual( rows.count( winner ) * [ winner ], track.apply_class_suppression( rows )[0] )

    def test_strict_cutoffs_and_variant_isolation( self ):
        target, other = example()
        for rows in ( [ dict( target, score=0.4 ), other ], [ target, dict( other, score=0.4 ) ] ):
            self.assertEqual( ( rows, {} ), track.apply_class_suppression( rows ) )
        self.backend['model_variant'] = '640m'
        self.assertEqual( ( example(), {} ), track.apply_class_suppression( example() ) )
        self.rules[TARGET][0].pop( 'variants' )
        self.assertEqual( [ other ], track.apply_class_suppression( example() )[0] )
        self.backend['variants']['640m']['item_overrides'][OTHER] = { 'min_prob': 0.6 }
        self.assertEqual( ( example(), {} ), track.apply_class_suppression( example() ) )

    def test_multiple_rules_count_original_candidates_independently( self ):
        target, other = example()
        third = raw( 'exposed_buttocks', 10 )
        self.rules[TARGET].append( dict( BOTH, suppressed_by=third['class_id'] ) )
        self.rules[OTHER] = [ dict( MARGIN, suppressed_by=third['class_id'] ) ]
        kept, counts = track.apply_class_suppression( [ target, other, third, third ] )
        self.assertEqual( [ third, third ], kept )
        self.assertEqual( { TARGET + '<-' + OTHER, OTHER + '<-' + third['class_id'] }, set( counts ) )

    def test_reverse_trigger_only_and_uncensored_evidence_before_tracking( self ):
        rows = example()
        self.assertEqual( [], still.still_boxes( [ rows ], 640, 240, rng=random.Random( 7 ) ) )
        for profile in ( None, 'scene' ):
            self.assertEqual( [], track.prepare_boxes_for_render(
                rows, 640, 240, profile_name=profile, sample_fps=10, style_seed=7 )[0] )
        betaconfig.reverse.update( enabled=True, trigger={ 'labels': [ TARGET ] }, censor={ 'labels': [] } )
        config.invalidate_config_caches()
        self.assertEqual( [], track.trigger_detection_times( rows, 640, 240 ) )
        before = self.keys()
        self.backend['item_overrides'][OTHER]['min_prob'] = 0.6
        after = self.keys()
        self.assertEqual( [ 0.0 ], track.trigger_detection_times( rows, 640, 240 ) )
        self.assertEqual( before[0], after[0] )
        for index in ( 1, 2 ):
            self.assertNotEqual( before[index], after[index] )
        betaconfig.reverse['windows'] = { OTHER: { 'min_prob': 0.4 } }
        config.invalidate_config_caches()
        self.assertEqual( [], track.trigger_detection_times( rows, 640, 240 ) )

    def keys( self ):
        config.invalidate_config_caches()
        return cache.detection_identity(), cache.video_censor_key(), cache.photo_censor_key()

    def test_each_effective_gate_moves_only_render_keys( self ):
        before = self.keys()
        for changed in ( dict( BOTH, min_iou=0.51 ), dict( BOTH, require_unique_match=False ),
                         dict( BOTH, variants=[ '640m' ] ), MARGIN ):
            self.rules[TARGET] = [ changed ]
            after = self.keys()
            self.assertEqual( before[0], after[0] )
            for index in ( 1, 2 ):
                self.assertNotEqual( before[index], after[index], changed )

    def test_default_spelling_and_inactive_selectors_keep_keys( self ):
        self.rules[TARGET] = [ MARGIN ]
        keys = self.keys()
        self.assertEqual( example(), track.apply_class_suppression( example() )[0] )
        self.rules[TARGET] = [ dict( MARGIN, condition='margin', require_unique_match=False,
                                    variants=[ '640m', '320n' ] ) ]
        self.assertEqual( keys, self.keys() )
        self.rules[TARGET] = [ dict( BOTH, variants=[ '640m' ] ) ]
        inactive = self.keys()
        self.rules[TARGET][0]['min_iou'] = 0.7
        self.backend['item_overrides'][OTHER]['min_prob'] = 0.7
        self.assertEqual( inactive, self.keys() )
        self.rules.pop( TARGET )
        self.assertEqual( inactive, self.keys() )

    def test_margin_shorthand_uses_list_identity_and_keeps_active_order( self ):
        sibling = dict( MARGIN, suppressed_by='exposed_buttocks', variants=[ '640m' ] )
        self.backend['model_variant'] = '640m'
        self.rules[TARGET] = [ sibling ]
        expected = [ dict( MARGIN, suppressed_by='exposed_buttocks' ) ]
        self.assertEqual( expected, cache._suppression_identity( 'nudenet_v3' )[TARGET] )
        keys = self.keys()
        for entries in ( sibling, [ BOTH, sibling ] ):
            self.rules[TARGET] = entries
            self.assertEqual( expected, cache._suppression_identity( 'nudenet_v3' )[TARGET] )
            self.assertEqual( keys, self.keys() )
            self.assertEqual( expected, cache.censor_identity()['class_suppression'][TARGET] )
        self.rules[TARGET] = [ MARGIN, sibling ]
        ordered = self.keys()
        self.assertEqual( [ OTHER, 'exposed_buttocks' ],
                          [ rule['suppressed_by'] for rule in cache.censor_identity()['class_suppression'][TARGET] ] )
        self.rules[TARGET].reverse()
        reversed_keys = self.keys()
        self.assertEqual( ordered[0], reversed_keys[0] )
        for index in ( 1, 2 ):
            self.assertNotEqual( ordered[index], reversed_keys[index] )

    def test_legacy_face_equivalence_including_seeded_looks_and_warnings( self ):
        betaconfig.items_to_censor = [ 'face_femme', 'face_masc', TARGET ]
        rows = [ raw( 'face_femme', 10 ), dict( raw( 'face_masc', 10, 0.18 ), w=76 ), raw( TARGET, 150 ) ]
        for variant in ( '320n', '640m' ):
            self.backend['model_variant'] = variant
            legacy = dict( suppressed_by='face_masc', condition='640m_face_thresholds', min_iou=0.95 )
            self.rules['face_femme'] = [ legacy ]
            keys = self.keys()
            expected = track.apply_class_suppression( rows )
            self.assertEqual( rows[1:] if variant == '640m' else rows, expected[0] )
            looks = video( rows )[0]
            self.assertTrue( any( box['label'] == TARGET for box in looks ) )
            warnings = config._collect_validation_warnings()
            expanded = dict( BOTH, suppressed_by='face_masc', min_iou=0.95, variants=[ '640m' ] )
            for entries in ( [ expanded ], expanded, legacy ):
                self.rules['face_femme'] = entries
                self.assertEqual( keys, self.keys() )
                self.assertEqual( expected, track.apply_class_suppression( rows ) )
                self.assertEqual( looks, video( rows )[0] )
                self.assertEqual( warnings, config._collect_validation_warnings() )

    def test_only_the_equivalent_640m_decision_uses_the_historical_cache_alias( self ):
        self.rules['face_femme'] = [ dict( BOTH, suppressed_by='face_masc', variants=[ '320n', '640m' ] ) ]
        for variant, unique, expected in ( ( '320n', True, 'both_above_threshold' ),
                                           ( '640m', True, '640m_face_thresholds' ),
                                           ( '640m', False, 'both_above_threshold' ) ):
            self.backend['model_variant'] = variant
            self.rules['face_femme'][0]['require_unique_match'] = unique
            config.invalidate_config_caches()
            keyed = cache.censor_identity()['class_suppression']['face_femme'][0]
            self.assertEqual( expected, keyed['condition'] )
            self.assertEqual( 0.5, keyed['min_iou'] )
            self.assertNotIn( 'variants', keyed )
            pair = [ raw( 'face_femme', 10 ), raw( 'face_masc', 10, 0.6 ) ]
            self.assertEqual( pair[1:], track.apply_class_suppression( pair )[0] )

    def test_run_summary_and_quiet_rendering( self ):
        logger = mock.Mock()
        config.log_suppression_rules( logger )
        logger.info.assert_called_once()
        self.assertIn( 'both_above_threshold', logger.info.call_args.args[0] )
        self.assertIn( "'covered_breast': 0.4", logger.info.call_args.args[0] )
        logger.reset_mock()
        track.apply_class_suppression( example()[:1], logger=logger )
        logger.debug.assert_not_called()
        track.apply_class_suppression( example(), logger=logger )
        logger.info.assert_not_called()
        logger.debug.assert_called_once()
        self.assertIn( TARGET + '<-' + OTHER, logger.debug.call_args.args[0] )

    def test_generic_risky_pair_warns_and_a_variantless_backend_rejects_selectors( self ):
        self.rules['exposed_vulva'] = [ dict( BOTH, suppressed_by='exposed_penis' ) ]
        self.assertTrue( any( 'exposed_vulva<-exposed_penis' in message
                              for message in config._collect_validation_warnings() ) )
        betaconfig.detector_backend['retinanet_v2']['class_suppression'] = { TARGET: [ BOTH ] }
        errors = config._collect_validation_errors()
        self.assertTrue( any( 'retinanet_v2' in error and 'variants' in error and '320n' in error
                              and 'omit' in error for error in errors ) )

    def test_thresholds_do_not_replace_admission_or_profile_validation( self ):
        self.backend['item_overrides'][OTHER]['min_prob'] = betaconfig.global_min_prob
        errors = config._collect_validation_errors()
        self.assertTrue( any( OTHER in error and 'global_min_prob' in error for error in errors ) )
        self.backend['item_overrides'][OTHER]['min_prob'] = 0.4
        self.backend['profiles']['variants']['scene']['item_overrides'][OTHER] = { 'min_prob': 0.6 }
        errors = config._collect_validation_errors()
        self.assertTrue( any( OTHER in error and 'profiles' in error and 'min_prob' in error for error in errors ) )
        self.assertEqual( example()[1:], track.apply_class_suppression( example() )[0] )

    def test_invalid_even_when_inactive( self ):
        self.backend['model_variant'] = '640m'
        for change in ( dict( margin=0 ), dict( variants='320n' ), dict( variants=[ '320n', '320n' ] ),
                        dict( variants=[ [] ] ), dict( require_unique_match='yes' ),
                        dict( condition='margin' ), dict( min_iou=float( 'nan' ) ) ):
            self.rules[TARGET] = [ dict( BOTH, **change ) ]
            errors = config._collect_validation_errors()
            self.assertTrue( any( TARGET in error and 'class_suppression' in error for error in errors ), change )
        self.rules[TARGET] = [ BOTH, MARGIN ]
        self.assertTrue( any( 'more than one' in error for error in config._collect_validation_errors() ) )

    def test_explicit_margin_accepts_equal_scores_and_retunes_like_implicit_margin( self ):
        rule = dict( MARGIN, condition='margin' )
        target, other = example()
        tied = dict( other, score=target['score'] )
        self.assertEqual( [ tied ], track.apply_class_suppression( [ target, tied ], { TARGET: rule } )[0] )
        self.assertEqual( example(), track.apply_class_suppression( example(), { TARGET: rule } )[0] )
        row = dict( pair=TARGET + '<-' + OTHER, suggested_min_iou=0.3, suggested_margin=0.2 )
        proposed = ab_experiments.proposed_rules( { TARGET: [ rule ] }, [ row ] )
        self.assertEqual( [ dict( rule, min_iou=0.3, margin=0.2 ) ], proposed[TARGET] )

    def test_pasted_analysis_cannot_retune_or_erase_a_scoped_sibling( self ):
        thresholds = ( { 0.05: (225,775,29), 0.10: (26,775,3), 0.20: (6,775,1), 0.30: (4,775,1) },
                       -0.112, { 0.00: (203,775,26), 0.05: (139,775,18), 0.10: (93,775,12) } )
        text = '\n'.join( _make_block( TARGET, label, 55444, 775, 0.036, *thresholds )
                          for label in ( OTHER, 'exposed_buttocks' ) )
        self.backend['model_variant'] = '640m'
        output = io.StringIO()
        with mock.patch( 'sys.argv', [ 'derive' ] ), mock.patch( 'sys.stdin', io.StringIO( text ) ), \
                mock.patch( 'sys.stdout', output ):
            dsr.main()
        result = ast.literal_eval( output.getvalue().split( '===\n' )[-1] )
        self.assertEqual( 2, len( result[TARGET] ) )
        preserved, proposed = result[TARGET]
        self.assertEqual( BOTH, preserved )
        self.assertEqual( 'exposed_buttocks', proposed['suppressed_by'] )
        self.assertIn( 'margin', proposed )

    def test_analysis_preserves_custom_rules_even_on_another_variant( self ):
        pair = TARGET + '<-' + OTHER
        for rule in ( BOTH, dict( MARGIN, variants=[ '320n' ] ), dict( MARGIN, require_unique_match=True ) ):
            self.rules[TARGET] = [ rule ]
            for variant in ( '320n', '640m' ):
                model = types.SimpleNamespace( backend_name='nudenet_v3', variant=variant )
                result = betabench._bench_suppression_one(
                    types.SimpleNamespace( min_samples=1 ), _quiet_logger(), model, example() )
                self.assertNotIn( pair, [ row['pair'] for row in result['suppression'] ] )
                if variant == '320n':
                    row, = [ row for row in result['suppression_impact'] if row['rule'] == pair ]
                    self.assertEqual( rule, row['suggested'] )
                    self.assertEqual( int( rule == BOTH ), row['removed'] )
            suggestion = dict( pair=pair, suggested_min_iou=0.3, suggested_margin=0.2 )
            self.assertEqual( self.rules, ab_experiments.proposed_rules( self.rules, [ suggestion ] ) )
            report = pairs.ConfigurationReport( pairs.betaconst.classes, { TARGET, OTHER } )
            report.add( example() )
            with mock.patch( 'builtins.print' ) as output:
                report.print()
            self.assertTrue( any( 'IoU >= 0.5: 1 pairs' in call.args[0] for call in output.call_args_list if call.args ) )
