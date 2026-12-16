"""A suppression winner must survive when the proposed rules could erase a whole loop."""

import json
import subprocess
import sys
from pathlib import Path

import betaconfig
import betautils_config as config
from tests import config_harness as harness
from tests.test_serve_config import _ConfigEngineTest
from tests.test_suppression_rules import BOTH, MARGIN, OTHER, PREFIX, RULES, TARGET


REVERSE = dict( BOTH, suppressed_by=TARGET )


class TestSuppressionConflicts( _ConfigEngineTest ):

    def conflict( self, engine, values, variants, *, dry_run=False ):
        before = self.text()
        result = engine.request( 'config.set', { 'values': values, 'dry_run': dry_run } )
        self.assertError( result, 'config.invalid' )
        self.assertEqual( before, self.text() )
        problem, = result['error']['params']['problems']
        self.assertEqual( 'config.suppression_conflict', problem['code'] )
        self.assertEqual( variants, problem['params']['variants'] )
        return problem['params']['cycle']

    def test_inactive_variant_and_backend_and_legacy_scope( self ):
        engine = self.engine()
        inactive = { PREFIX + 'model_variant': '640m', RULES: { OTHER: [ REVERSE ] } }
        self.conflict( engine, inactive, [ '320n' ], dry_run=True )
        self.conflict( engine, { **inactive, 'detector_backend.selected': 'retinanet_v2' }, [ '320n' ] )
        faces = { 'face_masc': dict( BOTH, suppressed_by='face_femme', variants=[ '640m' ] ) }
        values = { PREFIX + 'model_variant': '320n', RULES: faces }
        cycle = self.conflict( engine, values, [ '640m' ] )
        self.assertEqual( '640m_face_thresholds', cycle[f'{RULES}.face_femme.0']['condition'] )
        self.assertEqual( faces['face_masc'], cycle[f'{RULES}.face_masc'] )
        faces['face_masc']['variants'] = [ '320n' ]
        result = engine.request( 'config.set', { 'values': values } )
        self.assertTrue( result['ok'], result )
        self.assertTrue( result['data']['written'] )

    def test_ties_thresholds_and_longer_loops_in_either_order( self ):
        engine = self.engine()
        third = 'exposed_belly'
        tie = dict( MARGIN, suppressed_by=TARGET )
        for rules, variants in (
            ( { TARGET: MARGIN, OTHER: tie }, [ '320n', '640m' ] ),
            ( { TARGET: BOTH, OTHER: REVERSE }, [ '320n' ] ),
            ( { TARGET: MARGIN, OTHER: dict( tie, suppressed_by=third ), third: tie }, [ '320n', '640m' ] ),
            ( { TARGET: [ dict( MARGIN, suppressed_by='exposed_feet' ), dict( MARGIN, margin=0.2 ) ],
                OTHER: dict( tie, suppressed_by=third, margin=0.1 ), third: REVERSE }, [ '320n' ] ),
        ):
            reverse_order = { key: value[::-1] if isinstance( value, list ) else value
                              for key, value in reversed( rules.items() ) }
            for ordered in ( rules, reverse_order ):
                with self.subTest( ordered=ordered ):
                    cycle = self.conflict( engine, { RULES: ordered }, variants )
                    self.assertEqual( len( rules ), len( cycle ) )
                    self.assertEqual( set( rules ), { rule['suppressed_by'] for rule in cycle.values() } )
        retina = 'detector_backend.retinanet_v2.class_suppression'
        cycle = self.conflict( engine, { retina: { TARGET: MARGIN, OTHER: tie } }, [] )
        self.assertEqual( { f'{retina}.{TARGET}', f'{retina}.{OTHER}' }, set( cycle ) )

    def test_only_jointly_possible_score_differences_are_conflicts( self ):
        engine = self.engine()
        other = dict( MARGIN, suppressed_by=TARGET )
        third = 'exposed_belly'
        for rules in (
            { TARGET: dict( MARGIN, margin=0.1 ), OTHER: dict( other, margin=0.2 ) },
            { TARGET: MARGIN, OTHER: dict( other, margin=1e-20 ) },
            { TARGET: BOTH, OTHER: dict( REVERSE, variants=[ '640m' ] ) },
            { TARGET: dict( MARGIN, margin=0.4 ), OTHER: dict( other, suppressed_by=third, margin=0.5 ),
              third: REVERSE },
            { TARGET: BOTH, third: dict( BOTH, suppressed_by='exposed_feet' ) },
        ):
            with self.subTest( rules=rules ):
                result = engine.request( 'config.set', { 'values': { RULES: rules } } )
                self.assertTrue( result['ok'], result )

        # A score of 1 leaves room for at most 0.5 on the other side.
        # The matching cutoff belongs to the inactive variant.
        cutoff = PREFIX + f'variants.320n.item_overrides.{TARGET}.min_prob'
        values = { PREFIX + 'model_variant': '640m', cutoff: 0.5,
                   RULES: { TARGET: dict( MARGIN, margin=0.5 ), OTHER: REVERSE } }
        result = engine.request( 'config.set', { 'values': values } )
        self.assertTrue( result['ok'], result )
        self.conflict( engine, { cutoff: 0.49 }, [ '320n' ] )

    def test_normal_winner_and_reverse_trigger_follow_valid_variant_rules( self ):
        engine = self.engine()
        values = { 'items_to_censor': [ TARGET, OTHER ], PREFIX + 'model_variant': '320n',
                   RULES: { TARGET: dict( MARGIN, variants=[ '640m' ] ), OTHER: REVERSE } }
        for changes, winner, times in (
            ( values, TARGET, [] ),
            ( { 'reverse.enabled': True, 'reverse.trigger.labels': [ OTHER ] }, TARGET, [] ),
            ( { PREFIX + 'model_variant': '640m' }, OTHER, [ 1.0, 1.1 ] ),
        ):
            result = engine.request( 'config.set', { 'values': changes } )
            self.assertTrue( result['ok'], result )
            self.assert_winner( winner, times )

    def test_invalid_fields_cannot_enter_cycle_detection( self ):
        engine = self.engine()
        for rule in ( None, dict( REVERSE, variants=[ [] ] ), dict( REVERSE, condition={} ),
                      dict( REVERSE, suppressed_by=[] ), dict( MARGIN, margin={}, suppressed_by=TARGET ) ):
            with self.subTest( rule=rule ):
                result = engine.request( 'config.set', { 'values': { RULES: { OTHER: [ rule ] } } } )
                self.assertError( result, 'config.invalid' )
                self.assertIsNone( self.text() )

    def test_mixed_unknown_keys_in_local_rule_report_the_invalid_fields( self ):
        with harness.shipped():
            rules = betaconfig.detector_backend['nudenet_v3']['class_suppression']
            rules[OTHER] = [ { **REVERSE, 'unknown': 1, 2: False } ]
            error, = config._collect_validation_errors()
            self.assertEqual( 'class_suppression.unknown_keys', error.params['rule'] )
            self.assertEqual( f'{RULES}.{OTHER}.0', error.params['path'] )

    def test_saved_conflict_is_located_on_the_setting_and_can_be_repaired( self ):
        backend = { 'nudenet_v3': { 'class_suppression': { OTHER: [ REVERSE ] } } }
        text = f"detector_backend = {backend!r}\n"
        Path( self.local ).write_text( text, encoding='utf-8' )
        engine = self.engine()
        row, = engine.request( 'config.get', { 'paths': [ RULES ] } )['data']['settings']
        problem, = row['problems']
        self.assertEqual( 'config.suppression_conflict', problem['code'] )
        self.assertEqual( RULES, problem['params']['path'] )
        self.assertEqual( text, self.text() )
        repaired = engine.request( 'config.set', { 'values': { RULES: { OTHER: [] } } } )
        self.assertTrue( repaired['ok'], repaired )
        self.assertNotIn( 'problems', engine.request( 'config.get', { 'paths': [ RULES ] } )['data']['settings'][0] )

    def test_shared_validation_names_the_rules_scope_and_repair( self ):
        with harness.shipped():
            rules = betaconfig.detector_backend['nudenet_v3']['class_suppression']
            rules[OTHER] = [ REVERSE ]
            error, = config._collect_validation_errors()
            for detail in ( f'{RULES}.{TARGET}.1', f'{RULES}.{OTHER}.0', '0.081', 'both_above_threshold',
                            '320n', 'Remove one rule' ):
                self.assertIn( detail, error )

    def test_reverse_rule_cannot_erase_shipped_winner_or_triggers_after_restart( self ):
        engine = self.engine()
        initial = { 'items_to_censor': [ TARGET, OTHER ], PREFIX + 'model_variant': '320n',
                    'reverse.enabled': True, 'reverse.censor.labels': [ TARGET, OTHER ],
                    'reverse.empty_frame': 'passthrough' }
        saved = engine.request( 'config.set', { 'values': initial } )
        self.assertTrue( saved['ok'], saved )
        before = self.text()

        def read_rules():
            return engine.request( 'config.get', { 'paths': [ RULES ] } )['data']['settings'][0]['value']

        shipped = read_rules()
        self.assertEqual( dict( suppressed_by=OTHER, margin=0.081, min_iou=0.425 ), shipped[TARGET][1] )
        request = { 'values': { RULES: { OTHER: [ REVERSE ] } } }
        result = engine.request( 'config.set', request )
        self.assertError( result, 'config.invalid' )
        problem, = result['error']['params']['problems']
        self.assertEqual( 'config.suppression_conflict', problem['code'] )
        self.assertEqual( dict( path=RULES, variants=[ '320n' ],
                                cycle={ f'{RULES}.{TARGET}.1': shipped[TARGET][1],
                                        f'{RULES}.{OTHER}.0': REVERSE } ), problem['params'] )
        self.assertEqual( before, self.text() )
        self.assertEqual( shipped, read_rules() )
        self.assertTrue( engine.request( 'shutdown' )['ok'] )
        self.assertEqual( 0, engine.wait() )
        engine = self.engine()
        self.assertEqual( shipped, read_rules() )
        self.assert_winner( OTHER, [ 1.0, 1.1 ] )

        # Removing the shipped direction makes the lower scoring winner valid.
        request['values'][RULES][TARGET] = []
        accepted = engine.request( 'config.set', request )
        self.assertTrue( accepted['ok'], accepted )
        self.assert_winner( TARGET, [ 1.0, 1.1 ] )

    def assert_winner( self, expected, times ):
        # A fresh consumer reads the same file as the engine.
        script = """
import json
import random
import sys
import betautils_still as still
import betautils_track as track

rows = json.loads(sys.argv[1])
for pair in (rows, rows[::-1]):
    survivors, _ = track.apply_class_suppression(pair)
    boxes = still.still_boxes([pair], 320, 240, rng=random.Random(1))
    video = pair + [dict(box, t=1.1) for box in pair]
    moving, _ = track.prepare_boxes_for_render(video, 320, 240, sample_fps=10, style_seed=1)
    times = track.trigger_detection_times(video, 320, 240)
    print(json.dumps([survivors, [b['label'] for b in boxes], [b['label'] for b in moving], times]))
"""
        rows = [ dict( class_id=label, score=score, t=1.0, x=36, y=36, w=80, h=80, size=320 )
                 for label, score in ( ( TARGET, 0.60 ), ( OTHER, 0.90 ) ) ]
        winner = next( row for row in rows if row['class_id'] == expected )
        output = subprocess.check_output( [ sys.executable, '-c', script, json.dumps( rows ) ], text=True )
        decision = [ [ winner ], [ expected ], [ expected, expected ], times ]
        self.assertEqual( [ decision, decision ], [ json.loads( line ) for line in output.splitlines()[-2:] ] )
