"""Keep the looks of other labels when face eligibility changes."""

import os
import random
import tempfile
import unittest
from unittest import mock

import cv2
import numpy as np

import betaconfig
import betautils_cache_paths as cache
import betautils_censor as censor
import betautils_config as config
import betautils_config_store as store
import betautils_log as log
import betautils_preview as preview
import betautils_still as still
import betautils_track as track
import betautils_tuning as tuning
from tests import config_harness as harness
from tools.analysis import diagnose_style_variety as variety


FEMALE = 'face_femme'
MALE = 'face_masc'
FACES = { FEMALE, MALE }
WEIGHTED = 'exposed_breast'
STICKER = 'exposed_feet'
SIZE = ( 640, 240 )
SEED = 'source'


def raw( label, x, score=0.9, t=0.0 ):
    return dict( class_id=label, x=x, y=40, w=80, h=80, t=t, score=score, size=640 )


def video( rows ):
    return track.prepare_boxes_for_render( rows, *SIZE, shot_cut_times=[ 0.15, 0.21, 0.55 ],
                                           sample_fps=10, style_seed=SEED,
                                           logger=log.silent_logger( 'test.styles' ) )


def others( boxes ):
    return [ box for box in boxes if box['label'] not in FACES ]


class TestFaceStyles( unittest.TestCase ):

    def setUp( self ):
        self.enterContext( harness.shipped() )
        betaconfig.detector_backend['selected'] = 'nudenet_v3'
        self.backend = betaconfig.detector_backend['nudenet_v3']
        self.backend['model_variant'] = '640m'
        self.select( [ FEMALE, MALE ] )
        folder = self.enterContext( tempfile.TemporaryDirectory() )
        images = []
        for color in ( 72, 180, 233 ):
            path = os.path.join( folder, str( color ) + '.png' )
            self.assertTrue( cv2.imwrite( path, np.full( ( 8, 8, 3 ), color, np.uint8 ) ) )
            images.append( path )
        betaconfig.item_overrides[STICKER] = { 'censor_style': dict( type='sticker', images=images ) }
        self.rows = [ raw( MALE, 10, 0.22 ), raw( STICKER, 130 ), raw( WEIGHTED, 270 ) ]
        self.image = np.zeros( ( SIZE[1], SIZE[0], 3 ), np.uint8 )

    def select( self, faces ):
        betaconfig.items_to_censor = [ WEIGHTED, STICKER ] + faces
        config.invalidate_config_caches()

    def previous( self, run, rows ):
        # Restore the former settings at their actual tiers. Feed the
        # same production path the detections the old adapter retained.
        with harness.preserved(), mock.patch.object( track, 'face_style_history', return_value=None ):
            backend = betaconfig.detector_backend['nudenet_v3']
            overrides = backend['variants']['640m']['item_overrides']
            shipped = harness.shipped_values()['detector_backend']['nudenet_v3']
            if overrides[MALE]['min_prob'] == shipped['variants']['640m']['item_overrides'][MALE]['min_prob']:
                del overrides[MALE]['min_prob']
            rules = backend['class_suppression']
            rules[FEMALE] = [ rule for rule in rules[FEMALE] if 'condition' not in rule ]
            config.invalidate_config_caches()
            return run( [ row for row in rows if row['class_id'] != MALE or row['score'] > float( np.float32( 0.15 ) ) ] )

    def test_active_sticker_and_weighted_padding( self ):
        before, _ = self.previous( video, self.rows )
        after, _ = video( self.rows )

        def pixel( boxes ):
            box, = [ b for b in boxes if b['label'] == STICKER ]
            image = censor.sticker_image( self.image.copy(), 0, 0, 80, 80, box['censor_style'],
                                          sticker_seed=box['censor_sticker_seed'] )
            return image[40, 40, 0]

        self.assertEqual( 233, pixel( before ) )
        self.assertEqual( ( 72, 72 ), ( before[1]['w'], before[1]['h'] ) )
        self.assertEqual( pixel( before ), pixel( after ) )
        self.assertEqual( before, others( after ) )

    def test_selection_matrix_including_equal_counts_and_different_draw_order( self ):
        for faces in ( [], [ FEMALE ], [ MALE ], [ FEMALE, MALE ] ):
            self.select( faces )
            for score in ( 0.145, 0.22, 0.35, 0.81 ):
                rows = [ raw( FEMALE, 10 ), raw( STICKER, 140 ), raw( MALE, 10, score ),
                         raw( WEIGHTED, 280 ), raw( FEMALE, 460 ) ]
                with self.subTest( faces=faces, score=score ):
                    before, _ = self.previous( video, rows )
                    after, stats = video( rows )
                    self.assertEqual( others( before ), others( after ) )
                    self.assertEqual( set( faces ), { b['label'] for b in after } & FACES )
                    self.assertEqual( 2 + len( faces ), stats['tracks'] )
                    self.assertFalse( any( b['label'] == FEMALE and b['_raw_x'] == 10 for b in after ) )

    def test_interleaved_tracks_cuts_dwell_and_analysis( self ):
        betaconfig.item_overrides[FEMALE] = betaconfig.item_overrides[WEIGHTED]
        betaconfig.item_overrides[MALE] = betaconfig.item_overrides[WEIGHTED]
        self.backend['item_overrides'][FEMALE]['style_min_dwell_seconds'] = 0.4
        rows = []
        for t in ( 0.0, 0.1, 0.2, 0.3, 0.6, 0.7 ):
            rows.extend( [ raw( STICKER, 100, t=t ), raw( FEMALE, 10, t=t ),
                           raw( WEIGHTED, 250, t=t ), raw( MALE, 10, 0.21, t ),
                           raw( WEIGHTED, 350, t=t ), raw( FEMALE, 480, t=t ) ] )
        state = random.getstate()
        before, _ = self.previous( video, rows )
        with mock.patch.object( track, 'face_style_history', return_value=None ):
            corrected, _ = video( rows )
        observer = tuning.ReplayObserver()
        with track.tracking_observer( observer ):
            after, stats = video( rows )
        self.assertEqual( state, random.getstate() )
        self.assertEqual( stats['tracks'], observer.new_tracks )
        self.assertEqual( others( before ), others( after ) )
        self.assertEqual( [ b for b in corrected if b['label'] in FACES ],
                          [ b for b in after if b['label'] in FACES ] )
        self.assertEqual( [ b['label'] for b in corrected ], [ b['label'] for b in after ] )
        self.assertEqual( ( after, stats ), video( rows ) )
        context = dict( shot_cut_times=[ 0.15, 0.21, 0.55 ], profile_name=None, sample_fps=10 )
        replay, counts, _ = tuning.replay_rendered( SEED, None, [], rows, *SIZE, 'nudenet_v3',
                                                     tracking=context )
        self.assertEqual( ( after, stats ), ( replay, counts ) )

    def test_photos_and_authored_previews( self ):
        rows = preview.raw_detections( [ dict( row, label=row['class_id'] ) for row in
                                        [ raw( FEMALE, 10 ), *self.rows ] ], *SIZE )
        def photo( detections ):
            return still.still_boxes( [ detections ], *SIZE, rng=random.Random( 5 ) )

        before = self.previous( photo, rows )
        after = photo( rows )
        self.assertEqual( others( before ), others( after ) )
        labels = betaconfig.items_to_censor
        self.select( [] )
        self.assertEqual( after, preview.resolve( self.image, rows, labels, 5 ) )

    def test_reverse_and_custom_gates( self ):
        betaconfig.reverse.update( enabled=True, windows={ FEMALE: {} },
                                   censor={ 'labels': [ MALE, WEIGHTED, STICKER ],
                                            'overrides': { MALE: { 'min_prob': 0.20 } } } )
        config.invalidate_config_caches()
        rows = [ raw( FEMALE, 10 ), *self.rows ]
        before, _ = self.previous( video, rows )
        after, _ = video( rows )
        self.assertEqual( others( before ), others( after ) )
        self.assertEqual( [ MALE ], [ b['label'] for b in after if b['label'] in FACES ] )

    def test_explicit_reverse_gate_matching_the_variant_survives_backend_changes( self ):
        self.backend['item_overrides'][MALE]['min_prob'] = 0.45
        self.backend['variants']['640m']['item_overrides'][MALE]['min_prob'] = 0.25
        betaconfig.reverse.update( enabled=True, windows={ MALE: { 'min_prob': 0.14 } },
                                   censor={ 'labels': [ WEIGHTED, STICKER ] } )
        config.invalidate_config_caches()
        self.assertEqual( { 'version': 1, 'candidate_floor': 0.15 },
                          cache.censor_identity()['face_style_order'] )
        before, _ = self.previous( video, self.rows )
        self.assertEqual( before, video( self.rows )[0] )

    def test_explicit_variant_value_even_when_equal_to_shipped_keeps_its_draw( self ):
        self.select( [ MALE ] )
        path = ( 'detector_backend', 'nudenet_v3', 'variants', '640m', 'item_overrides', MALE, 'min_prob' )
        value = harness.get_path( path )
        with mock.patch.object( track, 'face_style_history', return_value=None ):
            reference, _ = video( self.rows )
        current = store.ConfigStore( path=None )
        local = current.edit( { path: value }, dry_run=True )[0]
        draft = current.evaluate( '', { path: value } )
        for applied in ( current.evaluation_applied( local ), current.evaluation_applied( draft ),
                         store.overrides_applied( { path: value } ) ):
            with self.subTest(), applied:
                self.assertNotIn( 'min_prob', cache.censor_identity()['face_style_order'] )
                self.assertEqual( reference, video( self.rows )[0] )
        self.assertIn( 'min_prob', cache.censor_identity()['face_style_order'] )

    def test_promoted_and_clamped_boxes_keep_their_own_draws( self ):
        label = 'exposed_vulva'
        betaconfig.items_to_censor.append( label )
        self.backend['item_overrides'][label]['max_area_fraction'] = 0.02
        rows = [ *self.rows, raw( 'covered_vulva', 400 ), raw( 'exposed_penis', 500 ) ]
        before, _ = self.previous( video, rows )
        after, stats = video( rows )
        self.assertEqual( 1, stats['promoted'] )
        promoted, = [ box for box in after if box['label'] == label ]
        self.assertLess( promoted['_raw_w'], 80 )
        self.assertEqual( others( before ), others( after ) )

    def test_equal_scores_and_duplicate_rows_keep_their_own_draws( self ):
        # The same object can occur twice at one size. The face tie
        # keeps both detections, even after the new male admission.
        duplicate = raw( STICKER, 130 )
        rows = [ raw( FEMALE, 10 ), raw( FEMALE, 10 ), *self.rows, duplicate, duplicate ]
        before, _ = self.previous( video, rows )
        after, stats = video( rows )
        self.assertEqual( {}, stats['suppression_counts'] )
        self.assertEqual( 2, sum( b['label'] == FEMALE for b in after ) )
        self.assertEqual( others( before ), others( after ) )

    def test_margin_can_still_remove_a_suppressed_face( self ):
        self.backend['class_suppression'][FEMALE].append(
            dict( suppressed_by='covered_feet', min_iou=0.9, margin=0.05 ) )
        rows = [ raw( FEMALE, 10, 0.8 ), *self.rows, raw( 'covered_feet', 10 ) ]
        before, _ = self.previous( video, rows )
        observer = mock.Mock()
        with track.tracking_observer( observer ):
            after, stats = video( rows )
        self.assertEqual( 1, observer.on_suppressed.call_count )
        self.assertEqual( { 'face_femme<-face_masc' }, set( stats['suppression_counts'] ) )
        self.assertEqual( others( before ), others( after ) )

    def test_earlier_continuation_excludes_only_the_archived_draw( self ):
        self.backend['item_overrides'][MALE]['min_prob_continue'] = 0.13
        for mode in ( 'per_class', 'agnostic' ):
            betaconfig.detector_backend['nudenet_v3']['nms_mode'] = mode
            for score in ( 0.145, float( np.float32( 0.15 ) ) ):
                with self.subTest( mode=mode, score=score ):
                    rows = [ raw( MALE, 10, score ), raw( STICKER, 130 ), raw( MALE, 420, 0.22 ),
                             raw( WEIGHTED, 280 ) ]
                    before, _ = self.previous( video, rows )
                    after, _ = video( rows )
                    self.assertEqual( mode, cache.detection_identity()['backend_tunables']['nms_mode'] )
                    self.assertEqual( others( before ), others( after ) )
                    self.assertEqual( [ ( score, 10, 80 ), ( 0.22, 420, 80 ) ],
                                      [ ( b['score'], b['_raw_x'], b['_raw_w'] ) for b in after if b['label'] == MALE ] )
                    inputs, counts = track.prepare_tracking_inputs( rows, *SIZE, rng=random.Random( 2 ) )
                    self.assertEqual( 4, counts['censorable_boxes'] )
                    self.assertEqual( [ 0.22 ], [ b['score'] for b in inputs.previous if b['label'] == MALE ] )

    def test_archived_float32_score_can_clear_an_explicit_label_threshold( self ):
        self.backend['variants']['640m']['item_overrides'][MALE]['min_prob'] = 0.15
        self.select( [ MALE ] )
        score = float( np.float32( 0.15 ) )
        rows = [ raw( MALE, 10, score ), self.rows[1], self.rows[2] ]
        before, _ = self.previous( video, rows )
        after, _ = video( rows )
        self.assertEqual( [ score ], [ b['score'] for b in after if b['label'] == MALE ] )
        self.assertEqual( before, others( after ) )

    def test_selection_and_render_keys_follow_the_effective_variant( self ):
        self.select( [] )
        self.assertNotIn( 'face_style_order', cache.censor_identity() )
        for faces in ( [ FEMALE ], [ MALE ], [ FEMALE, MALE ] ):
            self.select( faces )
            self.assertIn( 'face_style_order', cache.censor_identity() )
            with mock.patch.object( track, 'face_style_history', return_value=None ):
                old = harness.keys()
                old_photo = cache.photo_censor_key()
            new = harness.keys()
            self.assertEqual( [ 'censor' ], [ key for key in old if old[key] != new[key] ] )
            self.assertNotEqual( old_photo, cache.photo_censor_key() )
        for backend in ( 'retinanet_v2', 'nudenet_v3' ):
            betaconfig.detector_backend['selected'] = backend
            self.backend['model_variant'] = '320n'
            config.invalidate_config_caches()
            self.assertNotIn( 'face_style_order', cache.censor_identity() )
            with mock.patch.object( track, 'face_style_history', return_value=None ):
                reference = video( self.rows )
            self.assertEqual( reference, video( self.rows ) )

    def test_custom_variant_retains_its_threshold_and_the_old_backend_gate_is_keyed( self ):
        self.select( [ MALE ] )
        before = cache.censor_key()
        self.backend['item_overrides'][MALE]['min_prob'] = 0.19
        config.invalidate_config_caches()
        self.assertNotEqual( before, cache.censor_key() )
        self.assertEqual( 0.19, cache.censor_identity()['face_style_order']['min_prob'] )
        self.backend['variants']['640m']['item_overrides'][MALE]['min_prob'] = 0.2
        config.invalidate_config_caches()
        self.assertNotIn( 'face_style_order', cache.censor_identity() )
        before, _ = self.previous( video, self.rows )
        self.assertEqual( before, video( self.rows )[0] )

    def test_filtered_analysis( self ):
        rows = [ self.rows[0], self.rows[2] ]

        def analyze( detections ):
            with track.seeded_styles( SEED ), mock.patch.object( tuning, 'replay_tracking_context',
                                                                return_value={} ):
                boxes, _ = tuning.replay_tracking_inputs( SEED, None, [], detections, *SIZE,
                                                          'nudenet_v3', labels=[ WEIGHTED ] )
                return track.smooth_boxes( boxes )[0]

        self.assertEqual( self.previous( analyze, rows ), analyze( rows ) )

    def test_held_styles( self ):
        rows = [ self.rows[0], self.rows[2] ]
        with tuning._style_choice_held_fixed():
            held, _ = video( rows )
        self.assertEqual( max( betaconfig.item_overrides[WEIGHTED]['censor_style'],
                               key=lambda style: style['weight'] ), others( held )[0]['censor_style'] )

    def test_cut_opens_a_new_track_and_dwell_controls_the_next_draw( self ):
        self.backend['item_overrides'][WEIGHTED]['style_min_dwell_seconds'] = 0.4
        betaconfig.shot_cut_burst_window = 0
        rows = [ self.rows[0] ] + [ raw( WEIGHTED, 270, t=t ) for t in ( 0.0, 0.1, 0.2, 0.6 ) ]
        observer = mock.Mock()
        with track.tracking_observer( observer ):
            boxes, _ = video( rows )
        group = others( boxes )
        self.assertEqual( [ 0, 0, 1, 2 ], [ box['_track_id'] for box in group ] )
        self.assertEqual( [ 0.0, 0.6 ], [ call.args[1]['t'] for call in
                          observer.on_independent_style_resolve.call_args_list if call.args[0] == WEIGHTED ] )
        for field in ( 'censor_style', 'censor_sticker_seed' ):
            self.assertEqual( group[0][field], group[1][field] )
            self.assertEqual( group[0][field], group[2][field] )
        self.assertNotEqual( group[0]['censor_sticker_seed'], group[3]['censor_sticker_seed'] )
        self.assertEqual( others( self.previous( video, rows )[0] ), group )

    def test_diagnostic_counts_only_actual_rolls( self ):
        rows = [ raw( FEMALE, 10 ), self.rows[1], self.rows[2], self.rows[0] ]
        logger = mock.Mock()
        with track.seeded_styles( SEED ), mock.patch( 'sys.argv', [ 'diagnose' ] ), \
             mock.patch.object( variety, 'build_logger', return_value=logger ), \
             mock.patch.object( variety, 'find_shot_cut_caches', return_value=[] ), \
             mock.patch.object( variety, 'find_detection_caches', return_value=[ 'synthetic' ] ), \
             mock.patch.object( variety.bu_hash, 'read_json', return_value=rows ):
            variety.main()
        logger.info.assert_any_call( '      %s', 'style resolves WITHOUT cuts : 3' )
        logger.info.assert_any_call( '      %s', 'style resolves WITH    cuts : 3' )

    def test_no_discarded_tracking_after_the_last_nonface_draw( self ):
        # The new male is absent from the earlier sequence and the
        # suppressed female followed all other labels there.
        self.select( [ FEMALE ] )
        rows = [ *self.rows, raw( FEMALE, 10 ) ]
        with mock.patch.object( track, 'smooth_boxes', wraps=track.smooth_boxes ) as smooth:
            after, _ = video( rows )
        self.assertEqual( 1, smooth.call_count )
        self.assertEqual( others( self.previous( video, rows )[0] ), after )

    def test_unchanged_inputs_keep_the_single_pass( self ):
        rows = [ raw( MALE, 10, 0.8 ), *self.rows[1:] ]
        with mock.patch.object( track, 'smooth_boxes', wraps=track.smooth_boxes ) as smooth:
            after = video( rows )
        self.assertEqual( 1, smooth.call_count )
        with mock.patch.object( track, 'face_style_history', return_value=None ):
            self.assertEqual( video( rows ), after )
