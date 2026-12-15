"""Profile timing on retained video boxes and their display consumers."""

import unittest

import betautils_render as render
import betautils_reverse as reverse
import betautils_track as track
from betautils_config_store import ConfigStore


COVERED = 'covered_vulva'
VULVA = 'exposed_vulva'
BREAST = 'exposed_breast'
FACE = 'face_masc'
FPS = 16
STEP = 1 / FPS


def hit( label, t, x=10, score=.93 ):
    return { 'class_id': label, 't': t, 'score': score,
             'x': x, 'y': 10, 'w': 20, 'h': 20, 'size': 320 }


class TestProfileBoxTiming( unittest.TestCase ):

    def setUp( self ):
        self.store = ConfigStore( path=None )

    def config( self, labels, backend=None, reverse_block=None, *, item_overrides=None ):
        source = f'items_to_censor = {labels!r}\n'
        if backend is not None:
            source += f"detector_backend = {{'nudenet_v3': {backend!r}}}\n"
        if reverse_block is not None:
            source += f'reverse = {reverse_block!r}\n'
        if item_overrides is not None:
            source += f'item_overrides = {item_overrides!r}\n'
        evaluated = self.store.evaluate( source )
        self.assertTrue( evaluated.ok, evaluated.errors )
        return self.store.evaluation_applied( evaluated )

    def video( self, raw, profile='quick_cut', cuts=None ):
        return track.prepare_boxes_for_render(
            raw, 160, 120, shot_cut_times=cuts, profile_name=profile,
            sample_fps=FPS, style_seed=5 )

    def assert_times_and_padding( self, boxes, times, half_padding ):
        self.assertEqual( [ box['t'] for box in boxes ], times )
        for box in boxes:
            self.assertAlmostEqual( box['end'] - box['t'], half_padding )
            self.assertAlmostEqual( box['t'] - box['start'], min( half_padding, box['t'] ) )

    def test_shipped_profiles_time_both_real_and_interpolated_boxes( self ):
        for label, base_half_padding in ( ( COVERED, .08 ), ( VULVA, .08 ), ( BREAST, .085 ) ):
            with self.config( [label] ):
                for profile in ( None, 'scene', 'compilation', 'quick_cut' ):
                    for start in ( 0, 1 ):
                        with self.subTest( label=label, profile=profile, start=start ):
                            raw = [ hit( label, start + 2*STEP ), hit( label, start ) ]
                            boxes, stats = self.video( raw, profile )
                            self.assertEqual( [ False, True, False ],
                                              [ box.get( 'interpolated', False ) for box in boxes ] )
                            expected = .03 if profile == 'quick_cut' else base_half_padding
                            self.assert_times_and_padding( boxes, [ start, start + STEP, start + 2*STEP ], expected )
                            self.assertEqual( ( 1, 1, 0 ), ( stats['tracks'], stats['interpolated'],
                                              stats['dropped_unconfirmed'] ) )

    def test_custom_profile_and_reverse_precedence_are_per_label( self ):
        labels = [ COVERED, VULVA, BREAST ]
        timing = { COVERED: 0, VULVA: .125, BREAST: .25 }
        profile = { label: { 'time_safety': value } for label, value in timing.items() }
        backend = { 'profiles': { 'variants': { 'quick_cut': { 'item_overrides': profile } } } }
        raw = [ hit( label, t, x ) for t in ( 1, 1 + 2*STEP )
                for label, x in zip( labels, ( 10, 65, 120 ) ) ]
        for role in ( 'normal', 'show', 'censor' ):
            for explicit in ( False, True ):
                with self.subTest( role=role, explicit=explicit ):
                    entries = { label: {} for label in labels }
                    expected = [ 0, .0625, .125 ]
                    if explicit:
                        entries[COVERED] = { 'time_safety': .375 }
                        entries[BREAST] = { 'time_safety': 0 }
                        if role != 'normal':
                            expected = [ .1875, .0625, 0 ]
                    block = dict( enabled=role != 'normal', windows={}, censor={ 'labels': [] } )
                    if role != 'censor':
                        block['windows'] = entries
                    else:
                        block['censor'] = { 'labels': labels, 'overrides': entries }
                    with self.config( labels, backend, block ):
                        boxes, stats = self.video( raw )
                    self.assertEqual( 3, stats['tracks'] )
                    self.assertEqual( sorted( box['start'] for box in boxes ), [ box['start'] for box in boxes ] )
                    for label, half_padding in zip( labels, expected ):
                        rows = [ box for box in boxes if box['label'] == label ]
                        self.assert_times_and_padding( rows, [ 1, 1 + STEP, 1 + 2*STEP ], half_padding )
                        self.assertEqual( [ role == 'show' ] * 3,
                                          [ reverse.is_show_style( box['censor_style'] ) for box in rows ] )

    def test_new_display_width_cannot_prune_or_join_tracks( self ):
        for width, gap, kept in ( ( .06, .3125, True ), ( .5, .4375, False ) ):
            with self.subTest( width=width, gap=gap ):
                backend = { 'profiles': { 'variants': { 'quick_cut': {
                    'item_overrides': { COVERED: { 'time_safety': width } } } } } }
                raw = [ hit( COVERED, t, score=.45 ) for t in ( 1 + gap, 1 ) ]
                with self.config( [COVERED], backend ):
                    boxes, stats = self.video( raw )
                self.assert_times_and_padding( boxes, [1, 1 + gap] if kept else [], width/2 )
                self.assertEqual( int( kept ), stats['tracks'] )
                self.assertEqual( 0, stats['interpolated'] )
                self.assertEqual( 0 if kept else 2, stats['dropped_unconfirmed'] )

    def test_zero_padded_hits_still_match_by_their_actual_instants_and_respect_cuts( self ):
        backend = { 'profiles': { 'variants': { 'quick_cut': {
            'item_overrides': { BREAST: { 'time_safety': 0 } } } } } }
        with self.config( [BREAST], backend ):
            hits = [ hit( BREAST, STEP, score=.28 ), hit( BREAST, 0, score=.28 ) ]
            for cut in ( 0, STEP/2, STEP ):
                with self.subTest( cut=cut ):
                    boxes, stats = self.video( hits, cuts=[cut] )
                    self.assert_times_and_padding( boxes, [0, STEP] if cut == 0 else [], 0 )
                    self.assertEqual( int( cut == 0 ), stats['tracks'] )
            same_frame = [ hits[1], dict( hits[1], x=14 ) ]
            boxes, stats = self.video( same_frame )
            self.assertEqual( [], boxes )
            self.assertEqual( 2, stats['dropped_unconfirmed'] )

    def test_smooth_keeps_prepared_bounds_without_a_profile_timing_override_or_sample_time( self ):
        with self.config( [BREAST] ), track.seeded_styles( 5 ):
            for profile, has_time in ( ( 'scene', True ), ( 'quick_cut', False ) ):
                with self.subTest( profile=profile ):
                    samples, _ = track.prepare_tracking_inputs( [hit( BREAST, 1 )], 160, 120 )
                    samples[0].update( start=.75, end=1.25 )
                    if not has_time:
                        del samples[0]['t']
                    boxes, _ = track.smooth_boxes( samples, profile_name=profile, sample_fps=FPS )
                    self.assertEqual( [ (.75, 1.25) ], [ ( box['start'], box['end'] ) for box in boxes ] )

    def test_style_donation_and_unrelated_draws_survive_shorter_display_padding( self ):
        # Matching reach is tighter than style pairing. The second breast
        # starts its own track just within the padded donor age and just
        # outside the age it would have with the new display windows.
        timing = { BREAST: { 'track_max_gap': .8, 'paired_style_max_age': .25,
                             'match_distance_multiplier': 1, 'style_min_dwell_seconds': 0 } }
        backend = { 'profiles': { 'variants': {
            'scene': { 'item_overrides': timing },
            'quick_cut': { 'item_overrides': timing } } } }
        looks = { FACE: { 'censor_style': [ { 'type': 'bar', 'color': (0, 0, 0) },
                                             { 'type': 'bar', 'color': (255, 255, 255) } ] } }
        raw = [ hit( BREAST, 1 ), hit( BREAST, 1.375, x=38 ), hit( FACE, 2, x=90 ) ]
        with self.config( [BREAST, FACE], backend, item_overrides=looks ):
            scene, _ = self.video( raw, 'scene' )
            short, stats = self.video( raw )
            replay, _ = self.video( raw )
        self.assertEqual( 3, stats['tracks'] )
        self.assertEqual( short, replay )
        self.assertEqual( (255, 255, 255), scene[-1]['censor_style']['color'] )
        self.assertEqual( scene[-1], short[-1] )
        self.assertEqual( short[0]['censor_sticker_seed'], short[1]['censor_sticker_seed'] )
        for long_box, short_box in zip( scene[:2], short[:2] ):
            self.assertEqual( { k: v for k, v in long_box.items() if k not in ('start', 'end') },
                              { k: v for k, v in short_box.items() if k not in ('start', 'end') } )
        self.assert_times_and_padding( short[:2], [1, 1.375], .03 )

    def test_reverse_hold_and_fade_use_the_retained_display_spans( self ):
        for role, last_full in ( ( 'show', 1.25 ), ( 'censor', 1.0625 ) ):
            with self.subTest( role=role ):
                if role == 'show':
                    block = { 'windows': { BREAST: { 'activates_background': True } },
                              'censor': { 'labels': [] } }
                else:
                    block = { 'censor': { 'labels': [BREAST] } }
                block.update( enabled=True, fade_seconds=.125,
                              trigger={ 'labels': [FACE], 'hold_seconds': .1875 } )
                profile = { 'item_overrides': { BREAST: { 'time_safety': .125 } } }
                backend = { 'profiles': { 'variants': { 'quick_cut': profile } } }
                raw = [ hit( BREAST, 1 ) ]
                with self.config( [BREAST], backend, block ):
                    boxes, _ = self.video( raw )
                    times = track.trigger_detection_times( raw, 160, 120 )
                    self.assertEqual( [], times )
                    plan = reverse.render_plan_for_detections( times, FPS, boxes )
                self.assertEqual( [ (.9375, last_full) ], plan.timeline.intervals )
                for t, alpha in ( (.8125, 0), (.875, .5), (.9375, 1), (1, 1),
                                  (last_full, 1), (last_full + .0625, .5), (last_full + .125, 0) ):
                    self.assertEqual( alpha, plan.frame_alpha( t ) )

    def test_chunk_restart_uses_the_new_profile_bounds( self ):
        raw = [ hit( BREAST, 1 ), hit( BREAST, 1 + 2*STEP ) ]
        with self.config( [BREAST] ):
            boxes, _ = self.video( raw )
        for t, live_times, pending_times in (
            ( .96, [], [1, 1.0625, 1.125] ),
            ( 1, [1], [1.0625, 1.125] ),
            ( 1.0625, [1.0625], [1.125] ),
            ( 1.15625, [], [] ),
        ):
            with self.subTest( time=t ):
                live, pending = render.boxes_for_chunk( boxes, t )
                self.assertEqual( live_times, [ box['t'] for box in live ] )
                self.assertEqual( pending_times, [ box['t'] for box in pending ] )
