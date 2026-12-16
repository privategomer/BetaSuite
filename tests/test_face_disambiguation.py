"""Synthetic face candidates through decoding, shared suppression and selection."""

import math
import random
import tempfile
import types
import unittest
from unittest import mock

import numpy as np

import betaconfig
import betautils_cache_paths as cache
import betautils_config as config
import betautils_detector as detector
import betautils_photo as photo
import betautils_preview as preview
import betautils_reverse as reverse
import betautils_still as still
import betautils_track as track
import betautils_tuning as tuning
from detectors import nudenet_v3
from tools.analysis import analyze_score_distribution as scores, analyze_suppression_pairs as pairs
from tools.tuning import ab_experiments
from tests import config_harness as harness
from tests.test_structure_bench import betabench, _quiet_logger


FEMALE = 'face_femme'
MALE = 'face_masc'
PAIR = 'face_femme<-face_masc'


def face( label, score, width=100, x=0 ):
    return dict( class_id=label, score=score, x=x, y=10, w=width, h=100, t=0.0, size=640 )


class _FaceCase( unittest.TestCase ):

    def setUp( self ):
        self.enterContext( harness.shipped() )
        self.backend = betaconfig.detector_backend['nudenet_v3']
        self.backend['model_variant'] = '640m'
        betaconfig.items_to_censor = [ FEMALE ]
        config.invalidate_config_caches()
        self.image = np.random.default_rng( 21 ).integers( 0, 256, ( 120, 480, 3 ), dtype=np.uint8 )
        self.female = face( FEMALE, 0.8 )

    def use_prior_overlap( self ):
        self.backend['class_suppression'][FEMALE][0]['min_iou'] = 0.95
        config.invalidate_config_caches()
        self.assertEqual( 0.95, config.face_threshold_rule( detector.get_class_suppression() )['min_iou'] )


class TestShippedFaceOverlap( _FaceCase ):

    def setUp( self ):
        super().setUp()
        self.pair = [ self.female, face( MALE, 0.24, 97.3 ) ]

    def test_pair_boundary_and_ambiguous_matches( self ):
        rules = detector.get_class_suppression()
        self.assertEqual( 0.975, config.face_threshold_rule( rules )['min_iou'] )
        self.assertEqual( { FEMALE: 0.30, MALE: 0.14 }, config.suppression_thresholds( rules ) )
        for width, score in ( ( 97.5, 0.145 ), ( 97.7, 0.18 ), ( 99.4, 0.148 ) ):
            male = face( MALE, score, width )
            for raw in ( [ self.female, male ], [ male, self.female ] ):
                with self.subTest( width=width, first=raw[0]['class_id'] ):
                    self.assertEqual( [ face( MALE, score, width ) ], track.apply_class_suppression( raw )[0] )
                    for extra in raw:
                        tied = raw + [ dict( extra ) ]
                        self.assertEqual( ( tied, {} ), track.apply_class_suppression( tied ) )
        male = face( MALE, 0.24, 97.5 )
        for other in ( dict( male, w=97.499 ), dict( male, t=0.000001 ), dict( male, score=0.14 ) ):
            raw = [ self.female, other ]
            self.assertEqual( ( raw, {} ), track.apply_class_suppression( raw ) )
        raw = [ dict( self.female, score=0.30 ), male ]
        self.assertEqual( ( raw, {} ), track.apply_class_suppression( raw ) )

    def test_near_match_keeps_each_selected_face_across_media( self ):
        strong = [ face( FEMALE, 0.79, x=110 ), face( MALE, 0.18, 97.7, 110 ),
                   face( FEMALE, 0.84, x=220 ), face( MALE, 0.148, 99.4, 220 ) ]
        for selection in ( [ FEMALE ], [ MALE ], [ FEMALE, MALE ], [] ):
            betaconfig.items_to_censor = selection
            config.invalidate_config_caches()
            counts = { PAIR: { 'total': 2, 'renderable': 2 if FEMALE in selection else 0 } }
            for raw, indices, suppressed in ( ( self.pair, [ 0, 1 ], {} ),
                                               ( self.pair + strong, [ 0, 1, 3, 5 ], counts ) ):
                with self.subTest( selection=selection, detections=len( raw ) ):
                    expected = [ ( raw[i]['class_id'], raw[i]['score'], raw[i]['x'] )
                                 for i in indices if raw[i]['class_id'] in selection ]
                    video, stats = track.prepare_tracking_inputs( raw, 480, 120, rng=random.Random( 9 ) )
                    self.assertEqual( suppressed, stats['suppression_counts'] )
                    for boxes in ( video, still.still_boxes( [ raw ], 480, 120, rng=random.Random( 9 ) ),
                                   preview.resolve( self.image, raw, selection, 9 ) ):
                        self.assertEqual( expected, [ ( b['label'], b['score'], b['x'] ) for b in boxes ] )

    def test_female_only_interpolation_survives_near_matches_on_both_sides( self ):
        # Suppressing both endpoints also erased coverage between samples.
        rows = [ dict( box, t=t ) for t in ( 1.0, 1.4 ) for box in self.pair ]

        def render():
            return track.prepare_boxes_for_render( rows, 480, 120, sample_fps=10, style_seed=11 )[0]

        active = [ b for b in render() if b['start'] <= 1.2 < b['end'] ]
        self.assertEqual( [ FEMALE ] * 3, [ b['label'] for b in active ] )
        for box in active:
            self.assertTrue( box['interpolated'] )
            self.assertEqual( ( 0, 10, 100, 100 ), ( box['x'], box['y'], box['w'], box['h'] ) )
        self.use_prior_overlap()
        self.assertEqual( [], render() )

    def test_reverse_trigger_and_render_caches_follow_overlap_override( self ):
        betaconfig.reverse.update( enabled=True, censor={ 'labels': [] }, trigger={ 'labels': [ FEMALE ] } )
        folder = self.enterContext( tempfile.TemporaryDirectory() )

        def draw():
            return preview.preview( self.image, self.pair, [], mode='reverse', cache_dir=folder )

        def check_activation( times, alpha ):
            triggers = track.trigger_detection_times( self.pair, 480, 120 )
            self.assertEqual( times, triggers )
            plan = reverse.render_plan_for_detections( triggers, 10, [] )
            self.assertEqual( alpha, plan.frame_alpha( 0.0 ) )
            self.assertEqual( alpha, still.frame_alpha( self.pair, [], 480, 120 ) )
            result = photo.render( self.image.copy(), [ self.pair ], [], 480, 120 )
            np.testing.assert_array_equal( result, preview.render( self.image, [], self.pair, mode='reverse' ) )
            self.assertEqual( bool( alpha ), bool( np.any( self.image != result ) ) )
            first = draw()
            self.assertFalse( first['cached'] )
            self.assertTrue( draw()['cached'] )
            return first['key']

        before = harness.keys()
        photo_key = cache.photo_censor_key()
        video_key = cache.video_censor_key()
        preview_key = check_activation( [ 0.0 ], 1.0 )
        self.use_prior_overlap()
        after = harness.keys()
        self.assertEqual( [ 'censor' ], [ name for name in before if before[name] != after[name] ] )
        self.assertNotEqual( photo_key, cache.photo_censor_key() )
        self.assertNotEqual( video_key, cache.video_censor_key() )
        self.assertNotEqual( preview_key, check_activation( [], 0.0 ) )


class TestFaceDecisions( _FaceCase ):

    def setUp( self ):
        super().setUp()
        # Keep the original boundary and four-face cases as explicit override controls.
        self.use_prior_overlap()
        self.male = face( MALE, 0.145, 95 )
        self.raw = [ self.female, self.male ]

    def decode( self, scores ):
        output = np.zeros( ( 1, 22, len( scores ) ), dtype=np.float32 )
        for index, ( label, score ) in enumerate( scores ):
            output[0, :4, index] = [ 30 + index * 50, 80, 40, 40 ]
            output[0, 4 + nudenet_v3._LABEL_BY_INDEX.index( label ), index] = score
        session = mock.Mock()
        session.get_inputs.return_value = [ types.SimpleNamespace( name='pixels' ) ]
        session.run.return_value = [ output ]
        return nudenet_v3.raw_boxes_for_img( self.image, 640, session, 0.0 )

    def test_one_strict_floor_at_extraction_and_nms_for_every_label( self ):
        self.assertEqual( 0.12, betaconfig.global_min_prob )
        for variant in ( '320n', '640m' ):
            for mode in ( 'agnostic', 'per_class' ):
                self.backend.update( nms_mode=mode, model_variant=variant, nms_iou=0.4500004 )
                for floor in ( 0, 0.09, 0.12, 0.1200004, 0.143, 0.21 ):
                    betaconfig.global_min_prob = floor
                    at = np.float32( floor )
                    below = np.nextafter( at, np.float32( -1 ) )
                    above = np.nextafter( at, np.float32( 1 ) )
                    scores = [ ( label, score ) for label in ( MALE, FEMALE, 'exposed_feet' )
                               for score in ( below, at, above ) ]
                    dnn = nudenet_v3.cv2.dnn
                    with ( self.subTest( variant=variant, mode=mode, floor=floor ),
                           mock.patch.object( nudenet_v3, '_run_nms', wraps=nudenet_v3._run_nms ) as nms,
                           mock.patch.object( dnn, 'NMSBoxes', wraps=dnn.NMSBoxes ) as native ):
                        boxes = self.decode( scores )
                        expected = [ MALE, FEMALE, 'exposed_feet' ]
                        self.assertEqual( expected, [ box['class_id'] for box in boxes ] )
                        self.assertEqual( [ float( above ) ] * 3, [ box['score'] for box in boxes ] )
                        self.assertEqual( expected, [ nudenet_v3._LABEL_BY_INDEX[i] for i in nms.call_args.args[2] ] )
                        self.assertEqual( floor, nms.call_args.args[3] )
                        self.assertEqual( 3 if mode == 'per_class' else 1, native.call_count )
                        for call in native.call_args_list:
                            self.assertEqual( ( floor, self.backend['nms_iou'] ), call.args[2:] )

    def test_low_scores_reach_their_own_label_gates( self ):
        scores = [ ( MALE, 0.135 ), ( FEMALE, 0.135 ), ( MALE, 0.145 ), ( FEMALE, 0.149 ),
                   ( 'exposed_feet', 0.149 ), ( 'exposed_feet', 0.151 ) ]
        betaconfig.global_min_prob = 0.13
        boxes = self.decode( scores )
        self.assertEqual( [ label for label, _ in scores ], [ box['class_id'] for box in boxes ] )
        betaconfig.items_to_censor = [ MALE, FEMALE, 'exposed_feet' ]
        config.invalidate_config_caches()
        ready, _ = track.prepare_tracking_inputs( boxes, 480, 120, rng=random.Random( 9 ) )
        self.assertEqual( [ MALE ], [ box['label'] for box in ready ] )

    def test_four_independent_predictions_keep_two_uncontested_and_two_competing_faces( self ):
        raw = []
        for index, ( female, male, width ) in enumerate( (
                ( 0.91, 0.001, 100 ), ( 0.84, 0.145, 99 ),
                ( 0.86, 0.002, 100 ), ( 0.79, 0.19, 97 ) ) ):
            raw.extend( [ face( FEMALE, female, x=index * 110 ), face( MALE, male, width, index * 110 ) ] )
        for selection, indices in ( ( [ FEMALE ], [ 0, 4 ] ), ( [ MALE ], [ 3, 7 ] ),
                                    ( [ FEMALE, MALE ], [ 0, 3, 4, 7 ] ), ( [], [] ) ):
            with self.subTest( selection=selection ):
                betaconfig.items_to_censor = selection
                config.invalidate_config_caches()
                video, stats = track.prepare_tracking_inputs( raw, 480, 120, rng=random.Random( 9 ) )
                expected = [ ( raw[i]['class_id'], raw[i]['score'], raw[i]['x'], raw[i]['w'] ) for i in indices ]
                for boxes in ( video, still.still_boxes( [ raw ], 480, 120, rng=random.Random( 9 ) ),
                               preview.resolve( self.image, raw, selection, 9 ) ):
                    self.assertEqual( expected, [ ( b['label'], b['score'], b['x'], b['w'] ) for b in boxes ] )
                self.assertEqual( { 'total': 2, 'renderable': 2 if FEMALE in selection else 0 },
                                  stats['suppression_counts'][PAIR] )

    def test_strict_thresholds_and_inclusive_overlap( self ):
        for index, threshold in enumerate( ( 0.30, 0.14 ) ):
            for direction in ( -1, 0, 1 ):
                raw = list( self.raw )
                score = math.nextafter( threshold, threshold + direction )
                raw[index] = dict( raw[index], score=score )
                with self.subTest( index=index, score=score ):
                    survivors, _ = track.apply_class_suppression( raw )
                    self.assertEqual( raw[1:] if direction > 0 else raw, survivors )
        for other in ( dict( self.male, w=94 ), dict( self.male, t=0.000001 ) ):
            raw = [ self.female, other ]
            self.assertEqual( raw, track.apply_class_suppression( raw )[0] )

    def test_unique_in_both_directions_among_eligible_candidates_only( self ):
        for extra in self.raw:
            raw = self.raw + [ dict( extra ) ]
            self.assertEqual( ( raw, {} ), track.apply_class_suppression( raw ) )
            for ineligible in ( dict( extra, score=0.1 ), dict( extra, x=80 ), dict( extra, t=1.0 ) ):
                survivors, _ = track.apply_class_suppression( self.raw + [ ineligible ] )
                self.assertEqual( [ self.male, ineligible ], survivors )

    def test_unrendered_suppressor_retains_identity_and_no_style_draw( self ):
        observer = mock.Mock()
        with track.tracking_observer( observer ):
            survivors, _ = track.filter_raw_detections( self.raw, 480, 120, [ FEMALE ] )
        self.assertEqual( [ self.male ], survivors )
        self.assertIs( self.male, survivors[0] )
        observer.on_suppressed.assert_called_once_with( self.female, PAIR, self.male )
        rng = random.Random( 11 )
        state = rng.getstate()
        self.assertEqual( [], track.prepare_tracking_inputs( self.raw, 480, 120, rng=rng )[0] )
        self.assertEqual( state, rng.getstate() )

    def test_reverse_trigger_and_warm_preview_follow_effective_thresholds( self ):
        betaconfig.reverse.update( enabled=True, censor={ 'labels': [] }, trigger={ 'labels': [ FEMALE ] } )
        config.invalidate_config_caches()
        with tempfile.TemporaryDirectory() as folder:
            def draw():
                return preview.preview( self.image, self.raw, [], mode='reverse', cache_dir=folder )
            self.assertEqual( [], track.trigger_detection_times( self.raw, 480, 120 ) )
            clear = draw()
            self.assertFalse( clear['cached'] )
            self.assertTrue( draw()['cached'] )
            self.backend['variants']['640m']['item_overrides'][MALE] = { 'min_prob': 0.2 }
            config.invalidate_config_caches()
            self.assertEqual( [ 0.0 ], track.trigger_detection_times( self.raw, 480, 120 ) )
            self.assertNotEqual( clear['key'], draw()['key'] )
            betaconfig.reverse['trigger'] = { 'labels': [ MALE ] }
            self.assertEqual( [], track.trigger_detection_times( self.raw, 480, 120 ) )

    def test_male_trigger_reads_the_surviving_score( self ):
        betaconfig.reverse.update( enabled=True, censor={ 'labels': [] }, trigger={ 'labels': [ MALE ] } )
        for score, expected in ( ( 0.145, [] ), ( 0.30, [] ), ( 0.31, [ 0.0 ] ) ):
            raw = [ self.female, dict( self.male, score=score ) ]
            self.assertEqual( expected, track.trigger_detection_times( raw, 480, 120 ) )

    def test_unselected_thresholds_key_only_rendering( self ):
        betaconfig.reverse.update( enabled=True, censor={ 'labels': [] }, trigger={ 'labels': [ FEMALE ] } )
        for label in ( MALE, FEMALE ):
            before = harness.keys()
            self.backend['variants']['640m']['item_overrides'][label] = { 'min_prob': 0.9 }
            after = harness.keys()
            self.assertEqual( [ 'censor' ], [ name for name in before if before[name] != after[name] ] )

    def test_selected_female_uses_unselected_male_override_in_both_render_keys( self ):
        before = harness.keys()
        photo_before = cache.photo_censor_key()
        self.backend['variants']['640m']['item_overrides'][MALE]['min_prob'] = 0.16
        after = harness.keys()
        self.assertNotEqual( photo_before, cache.photo_censor_key() )
        self.assertNotEqual( before['censor'], after['censor'] )
        self.assertEqual( before['detection'], after['detection'] )
        self.assertEqual( self.raw, track.apply_class_suppression( self.raw )[0] )

    def test_effective_thresholds_and_suppression_by_variant( self ):
        self.assertEqual( 0.14, config.label_view( MALE )['min_prob']['value'] )
        self.assertEqual( 0.30, config.label_view( FEMALE )['min_prob']['value'] )
        with harness.environment( BETASUITE_DETECTOR_VARIANT_OVERRIDE='320n' ):
            self.assertNotIn( FEMALE, detector.get_class_suppression() )
            self.assertEqual( 0.35, config.label_view( MALE )['min_prob']['value'] )
            self.assertEqual( self.raw, track.apply_class_suppression( self.raw )[0] )
        self.assertNotIn( FEMALE, detector.get_class_suppression( 'retinanet_v2' ) )

    def test_only_the_shared_floor_is_keyed_for_either_variant( self ):
        for variant in ( '320n', '640m' ):
            with harness.environment( BETASUITE_DETECTOR_VARIANT_OVERRIDE=variant ):
                identity = cache.detection_identity()
                self.assertEqual( betaconfig.global_min_prob, identity['global_min_prob'] )
                self.assertEqual( { 'model_variant', 'model_path', 'model_sha256', 'nms_iou', 'nms_mode' },
                                  set( identity['backend_tunables'] ) )

    def test_margin_gate_still_allows_one_suppressor_to_remove_two_tied_boxes( self ):
        rule = { FEMALE: { 'suppressed_by': MALE, 'margin': 0, 'min_iou': 0.95 } }
        male = dict( self.male, score=self.female['score'] )
        self.assertEqual( [ male ], track.apply_class_suppression( [ self.female ] * 2 + [ male ], rule )[0] )
        self.assertEqual( self.raw, track.apply_class_suppression( self.raw, rule )[0] )

    def test_reject_mixed_unknown_and_misplaced_conditions_even_on_inactive_variant( self ):
        self.backend['model_variant'] = '320n'
        for changes in ( dict( margin=0 ), dict( condition='typo' ), dict( suppressed_by='exposed_feet' ) ):
            rule = dict( condition='640m_face_thresholds', suppressed_by=MALE, min_iou=0.95 )
            rule.update( changes )
            self.backend['class_suppression'] = { FEMALE: [ rule ] }
            errors = []
            config._validate_class_suppression( errors, detector.supported_labels( 'nudenet_v3' ) )
            self.assertTrue( errors, changes )

    def test_variant_floor_validation( self ):
        self.backend['variants']['640m']['item_overrides'][MALE]['min_prob'] = betaconfig.global_min_prob
        errors = config._collect_validation_errors()
        self.assertTrue( any( 'face_masc' in error and 'global_min_prob' in error for error in errors ) )

    def test_reverse_override_applies_to_the_face_rule( self ):
        betaconfig.reverse.update( enabled=True, windows={ MALE: { 'min_prob': 0.2 } } )
        self.assertEqual( self.raw, track.apply_class_suppression( self.raw )[0] )
        betaconfig.reverse['windows'][MALE]['min_prob'] = 0.14
        self.assertEqual( [ self.male ], track.apply_class_suppression( self.raw )[0] )

    def test_replay_uses_cache_variant_and_restores_the_selected_model( self ):
        self.backend['model_variant'] = '320n'
        betaconfig.items_to_censor = [ FEMALE, MALE ]
        with mock.patch.object( cache, 'configuration_variant_of_cache_filename', return_value='640m' ), \
             mock.patch.object( tuning, 'replay_tracking_context', return_value={} ):
            boxes, _ = tuning.replay_tracking_inputs( 'hash', 'video', [ 'cache' ], self.raw,
                                                      480, 120, 'nudenet_v3' )
        self.assertEqual( [ MALE ], [ box['label'] for box in boxes ] )
        self.assertEqual( '320n', detector.selected_variant_name() )
        self.assertEqual( 0.35, config.get_parts_to_blur()[MALE]['min_prob'] )

    def test_cached_face_pair_and_score_thresholds_are_visible_for_both_models( self ):
        for variant in ( '320n', '640m' ):
            self.backend['model_variant'] = variant
            self.assertEqual( 1, pairs.pairs_to_check().count( ( FEMALE, MALE ) ) )
        files = [ ( '320n', self.raw ), ( '640m', self.raw ) ]
        with mock.patch( 'sys.argv', [ 'report' ] ), mock.patch( 'builtins.print' ), \
             mock.patch.object( scores, 'load_cache_dir', side_effect=[ files, [] ] ), \
             mock.patch.object( scores, 'backend_of_cache_filename', return_value='nudenet_v3' ), \
             mock.patch.object( cache, 'configuration_label_of_cache_filename', side_effect=str ), \
             mock.patch.object( cache, 'configuration_variant_of_cache_filename', side_effect=str ), \
             mock.patch.object( scores, 'print_report_for_backend' ) as report:
            scores.main()
        thresholds = report.call_args.kwargs['thresholds_by_backend_label']
        self.assertEqual( 0.14, thresholds['640m'][MALE] )
        self.assertEqual( 0.35, thresholds['320n'][MALE] )
        self.assertEqual( 0.5, scores.fraction_rejected( [ 0.14, 0.145 ], 0.14 ) )

    def test_analysis_keeps_inactive_condition_and_reads_configured_overlap( self ):
        self.backend['model_variant'] = '320n'
        self.backend['class_suppression'][FEMALE][0]['min_iou'] = 0.97
        current = ab_experiments.SuppressionExperiment().current( 'nudenet_v3' )
        self.assertEqual( self.backend['class_suppression'], current )
        self.assertNotIn( FEMALE, detector.get_class_suppression() )
        with mock.patch( 'builtins.print' ) as output:
            report = pairs.ConfigurationReport( pairs.betaconst.classes, { FEMALE, MALE } )
            report.add( self.raw )
            report.print()
        self.assertTrue( any( 'IoU >= 0.97: 0 pairs' in call.args[0] for call in output.call_args_list if call.args ) )

    def test_margin_proposals_preserve_the_threshold_rule( self ):
        rules = detector.get_class_suppression()
        for suggested in ( None, 0.8 ):
            rows = [ dict( pair=PAIR, suggested_min_iou=suggested, suggested_margin=0.1 ) ]
            self.assertEqual( rules, ab_experiments.proposed_rules( rules, rows ) )

    def test_bench_counts_threshold_rule_without_proposing_a_margin( self ):
        args = types.SimpleNamespace( min_samples=1 )
        self.backend['model_variant'] = '320n'
        for selected in ( 'nudenet_v3', 'retinanet_v2' ):
            betaconfig.detector_backend['selected'] = selected
            model = types.SimpleNamespace( backend_name='nudenet_v3', variant='640m' )
            result = betabench._bench_suppression_one( args, _quiet_logger(), model, self.raw )
            row, = [ row for row in result['suppression_impact'] if row['rule'] == PAIR ]
            self.assertEqual( 1, row['removed'] )
            self.assertEqual( '640m_face_thresholds', row['condition'] )
            self.assertIsNone( row['margin'] )
            self.assertEqual( 1, row['removed_suggested'] )
            self.assertEqual( '320n', detector.selected_variant_name( 'nudenet_v3' ) )
