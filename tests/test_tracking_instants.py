"""Track detections by sample time, including samples under render padding."""

import unittest

import betautils_track as bu_track
from betautils_config_store import ConfigStore
from tests.test_track_pipeline import censorable_box


BREAST = 'exposed_breast'
VULVA = 'exposed_vulva'
FACE = 'face_masc'
FPS = 18
STEP = 1 / FPS


def hit( label, time, score ):
    return { 'class_id': label, 't': time, 'score': score,
             'x': 10, 'y': 10, 'w': 20, 'h': 20, 'size': 320 }


class TestTrackingInstants( unittest.TestCase ):

    def setUp( self ):
        self.store = ConfigStore( path=None )

    def config( self, text ):
        evaluated = self.store.evaluate( text )
        self.assertTrue( evaluated.ok, evaluated.errors )
        return self.store.evaluation_applied( evaluated )

    def render( self, raw, fps=FPS, cuts=None, seed=5 ):
        return bu_track.prepare_boxes_for_render(
            raw, 160, 120, shot_cut_times=cuts, profile_name='quick_cut',
            sample_fps=fps, style_seed=seed )

    def test_distinct_instants_confirm_the_default_labels( self ):
        for label in ( BREAST, VULVA ):
            for reverse in ( False, True ):
                config = f'items_to_censor = [{label!r}]\n'
                if reverse:
                    settings = { 'enabled': True, 'censor': {'labels': []}, 'windows': {label: {}} }
                    config += f'reverse = {settings!r}\n'
                with self.config( config ):
                    for fps in ( FPS, 60 ):
                        for offset in ( 0, .001, 1, 100.125 ):
                            times = [ offset, offset + 1 / fps ]
                            raw = [ hit( label, time, .28 ) for time in times ]
                            for rows in ( raw, raw[::-1] ):
                                with self.subTest( label=label, reverse=reverse, fps=fps,
                                                   offset=offset, reordered=rows is not raw ):
                                    boxes, stats = self.render( rows, fps )
                                    self.assertEqual( [ box['t'] for box in boxes ], times )
                                    self.assertEqual( stats['tracks'], 1 )
                                    self.assertEqual( stats['dropped_unconfirmed'], 0 )
                                    self.assertEqual( stats['interpolated'], 0 )

    def test_simultaneous_weak_hits_cannot_confirm_each_other( self ):
        with self.config( f'items_to_censor = [{BREAST!r}]\n' ):
            raw = [ hit( BREAST, 0, .28 ), dict( hit( BREAST, 0, .28 ), x=13 ) ]
            boxes, stats = self.render( raw )
        self.assertEqual( boxes, [] )
        self.assertEqual( stats['censorable_boxes'], 2 )
        self.assertEqual( stats['dropped_unconfirmed'], 2 )

    def test_a_cut_at_or_before_the_second_hit_prevents_confirmation( self ):
        with self.config( f'items_to_censor = [{BREAST!r}]\n' ):
            for cut in ( 0, STEP / 2, STEP ):
                with self.subTest( cut=cut ):
                    raw = [ hit( BREAST, STEP, .28 ), hit( BREAST, 0, .28 ) ]
                    boxes, stats = self.render( raw, cuts=[cut] )
                    self.assertEqual( [ box['t'] for box in boxes ], [0, STEP] if cut == 0 else [] )
                    self.assertEqual( stats['dropped_unconfirmed'], 0 if cut == 0 else 2 )

    def test_hysteresis_continues_only_after_an_established_hit( self ):
        config = (
            f'items_to_censor = [{FACE!r}]\n'
            "detector_backend = {'nudenet_v3': {'item_overrides': "
            "{'face_masc': {'min_prob': .28, 'min_prob_continue': .13}}}}\n"
        )
        with self.config( config ):
            for scores, expected in ( ( (.85, .16), [0, STEP] ), ( (.16, .85), [STEP] ) ):
                with self.subTest( scores=scores ):
                    rows = [ hit( FACE, STEP, scores[1] ), hit( FACE, 0, scores[0] ) ]
                    boxes, stats = self.render( rows )
                    self.assertEqual( [ box['t'] for box in boxes ], expected )
                    self.assertEqual( stats['tracks'], 1 )
                    self.assertEqual( stats['dropped_provisional'], 2 - len( expected ) )

    def test_same_instant_competes_for_one_track_even_with_different_bounds( self ):
        with self.config( f'items_to_censor = [{BREAST!r}]\n' ):
            anchor = censorable_box( BREAST, 1, score=.93, time_safety=0 )
            farther = censorable_box( BREAST, 1 + STEP, x=104, time_safety=.1, provisional=True )
            nearer = censorable_box( BREAST, 1 + STEP, x=101, time_safety=.02, provisional=True )
            boxes, stats = bu_track.smooth_boxes( [ farther, anchor, nearer ], sample_fps=FPS )
        self.assertEqual( len( boxes ), 2 )
        self.assertIs( boxes[0], anchor )
        self.assertIs( boxes[1], nearer )
        self.assertEqual( stats['dropped_provisional'], 1 )

    def test_pruning_preserves_a_later_match_with_an_earlier_padded_start( self ):
        with self.config( f'items_to_censor = [{FACE!r}]\n' ):
            anchor = censorable_box( FACE, 1, time_safety=0 )
            other = censorable_box( FACE, 2, x=500, time_safety=0 )
            continuation = censorable_box( FACE, 2.1, time_safety=2, provisional=True )
            boxes, stats = bu_track.smooth_boxes( [ other, continuation, anchor ], sample_fps=FPS )
        self.assertEqual( boxes, [ anchor, continuation, other ] )
        self.assertEqual( stats['tracks'], 2 )
        self.assertEqual( stats['dropped_provisional'], 0 )

    def test_coalescing_tracks_preserves_unrelated_seeded_styles( self ):
        config = (
            f'items_to_censor = [{FACE!r}, {BREAST!r}]\n'
            "item_overrides = {'face_masc': {'censor_style': "
            "[{'type': 'bar', 'color': (0, 0, 0)}, {'type': 'bar', 'color': (255, 255, 255)}]}}\n"
        )
        later = [ dict( hit( FACE, 3, .93 ), x=100 ),
                  dict( hit( BREAST, 3, .93 ), x=30 ),
                  dict( hit( BREAST, 3 + STEP, .93 ), x=30 ) ]
        with self.config( config ):
            for first, second, pattern, strength in (
                ( 0, STEP, 'hex', 50 ),
                ( STEP, 0, 'mosaic', 40 ),
            ):
                with self.subTest( first=first ):
                    rows = [ hit( FACE, first, .93 ), hit( FACE, second, .93 ), *later ]
                    boxes, stats = self.render( rows, seed=2 )
                    self.assertEqual( stats['tracks'], 3 )
                    self.assertEqual( [ box['t'] for box in boxes ], [0, STEP, 3, 3, 3 + STEP] )
                    # These are the seeded rolls of the independent tracks
                    # from before the first two face hits could continue.
                    self.assertEqual( boxes[2]['censor_style']['color'], (0, 0, 0) )
                    self.assertEqual( boxes[2]['censor_sticker_seed'], 0.7346722184778247 )
                    for box in boxes[3:]:
                        style = box['censor_style']
                        self.assertEqual( ( style['type'], style['pattern'], style['strength'] ),
                                          ( 'pixel', pattern, strength ) )
                        self.assertEqual( box['censor_sticker_seed'], 0.7486674065482367 )

    def test_legacy_boxes_use_start_for_grouping_and_cut_checks( self ):
        with self.config( f'items_to_censor = [{BREAST!r}]\n' ):
            for cut in ( None, 1 + STEP ):
                with self.subTest( cut=cut ):
                    first = censorable_box( BREAST, 1, score=.28, time_safety=0 )
                    duplicate = censorable_box( BREAST, 1, score=.28, time_safety=0, x=105 )
                    last = censorable_box( BREAST, 1 + STEP, score=.28, time_safety=0 )
                    raw = [ last, first, duplicate ]
                    for box in raw:
                        del box['t']
                    boxes, stats = bu_track.smooth_boxes(
                        raw, shot_cut_times=[cut] if cut else None, sample_fps=FPS )
                    self.assertEqual( boxes, [first, last] if cut is None else [] )
                    self.assertEqual( stats['dropped_unconfirmed'], 1 if cut is None else 3 )
                    self.assertTrue( all( 't' not in box for box in raw ) )
