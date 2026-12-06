"""
test_preview_reverse.py - preview.look in reverse mode draws exactly what
a photo comes out as in reverse mode.

For the same art, boxes and settings, a reverse preview equals what
betastare.py writes for a photo with those detections in reverse mode
(the detector stubbed to return the boxes), pixel for pixel: the default
reverse settings, a face window with another frame style, and an empty
frame kept obscured. Over the protocol, an entry in mode 'reverse' is
drawn with reverse mode on whatever the settings say, beside normal
entries in the order asked. Person windows are never drawn on art, and
a normal preview's cache key is what it was before modes.
"""

import hashlib
import json
import os
import unittest
from unittest import mock

import cv2
import numpy as np

import betautils_cache_paths as bu_cache
import betautils_config_store as bu_store
import betautils_detector as bu_detector
import betautils_local as bu_local
import betautils_person as bu_person
import betautils_preview as bu_preview

from tests.test_preview import FIGURE, _art, _CacheDir, photo_output
from tests.test_serve import _EngineTest

LABELS = [ 'exposed_breast', 'exposed_vulva' ]
PIXELATE = { 'type': 'pixel', 'pattern': 'square', 'strength': 18 }


def _reverse( **block ):
    """Settings overrides: these items_to_censor, reverse mode on with block's keys."""
    overrides = { ( 'items_to_censor', ): list( LABELS ), ( 'reverse', 'enabled' ): True }
    for key, value in block.items():
        overrides[( 'reverse', key )] = value
    return overrides


class ReverseEqualsPhotoTest( _CacheDir ):

    def check( self, overrides, art=FIGURE, seed=5, drawn=True ):
        _entry, image, raw = _art( *art )
        with bu_store.overrides_applied( overrides ):
            labels = bu_preview.default_labels()
            result = bu_preview.preview( image, raw, labels, seed, cache_dir=self.tmp, mode=bu_preview.REVERSE )
            photo = photo_output( self, image, raw, seed )
        preview = cv2.imread( result['path'], cv2.IMREAD_COLOR )
        self.assertEqual( preview.shape, photo.shape )
        self.assertTrue( np.array_equal( preview, photo ), 'reverse preview differs from the photo pipeline' )
        self.assertEqual( not np.array_equal( preview, image ), drawn )
        self.preview, self.image, self.boxes = preview, image, _entry['boxes']
        return labels

    def test_default_reverse_settings( self ):
        self.assertEqual( self.check( _reverse() ), sorted( LABELS ) )

    def test_a_face_window_and_another_frame_style( self ):
        labels = self.check( _reverse( windows={ 'face_femme': {} }, frame_style=PIXELATE ) )
        self.assertEqual( labels, sorted( LABELS + [ 'face_femme' ] ) )
        # The window shows the original pixels; the rest of the frame is obscured.
        [ face ] = [ box for box in self.boxes if box['label'] == 'face_femme' ]
        inner = ( slice( face['y'] + face['h'] // 4, face['y'] + 3 * face['h'] // 4 ),
                  slice( face['x'] + face['w'] // 4, face['x'] + 3 * face['w'] // 4 ) )
        self.assertTrue( np.array_equal( self.preview[inner], self.image[inner] ), 'the face window is not clear' )
        outside = np.ones( self.image.shape[:2], dtype=bool )
        for box in self.boxes:
            outside[box['y']:box['y'] + box['h'], box['x']:box['x'] + box['w']] = False
        self.assertFalse( np.array_equal( self.preview[outside], self.image[outside] ), 'no frame style' )

    def test_a_frame_with_nothing_to_trigger_stays_clear( self ):
        # Nothing reverse mode censors is on the figure, so there is no trigger.
        self.check( _reverse( censor={ 'labels': [ 'exposed_penis' ] } ), drawn=False )

    def test_frame_on_draws_the_frame_with_nothing_to_trigger_it( self ):
        _entry, image, raw = _art( *FIGURE )
        with bu_store.overrides_applied( _reverse( censor={ 'labels': [ 'exposed_penis' ] } ) ):
            auto = bu_preview.preview( image, raw, [], 0, cache_dir=self.tmp, mode=bu_preview.REVERSE )
            on = bu_preview.preview( image, raw, [], 0, cache_dir=self.tmp, mode=bu_preview.REVERSE,
                                     frame=bu_preview.FRAME_ON )
        with bu_store.overrides_applied( _reverse( censor={ 'labels': [ 'exposed_penis' ] },
                                                   empty_frame='obscure' ) ):
            obscured = bu_preview.preview( image, raw, [], 0, cache_dir=self.tmp, mode=bu_preview.REVERSE )
        read = lambda result: cv2.imread( result['path'], cv2.IMREAD_COLOR )
        self.assertTrue( np.array_equal( read( auto ), image ), 'nothing triggers: clear' )
        self.assertTrue( np.array_equal( read( on ), read( obscured ) ), 'frame on is the obscured frame' )
        self.assertNotEqual( on['key'], auto['key'] )
        with self.assertRaises( ValueError ):
            bu_preview.preview( image, raw, [], 0, cache_dir=self.tmp, frame=bu_preview.FRAME_ON )

    def test_an_empty_frame_kept_obscured( self ):
        self.check( _reverse( empty_frame='obscure', censor={ 'labels': [ 'exposed_feet' ] } ) )

    def test_person_windows_are_not_drawn_on_art( self ):
        _entry, image, raw = _art( *FIGURE )
        overrides = _reverse( person_windows={ 'enabled': True } )
        with mock.patch.object( bu_person, 'persons_for_imgs', side_effect=AssertionError( 'person model run' ) ):
            with bu_store.overrides_applied( overrides ):
                result = bu_preview.preview( image, raw, bu_preview.default_labels(), 1, cache_dir=self.tmp,
                                             mode=bu_preview.REVERSE )
        self.assertFalse( result['cached'] )

    def test_reverse_needs_reverse_mode_on( self ):
        _entry, image, raw = _art( *FIGURE )
        with self.assertRaises( ValueError ):
            bu_preview.render( image, [], raw, bu_preview.REVERSE )
        with self.assertRaises( ValueError ):
            bu_preview.preview( image, raw, LABELS, mode='sideways', cache_dir=self.tmp )

    def test_a_normal_key_has_no_mode_and_a_reverse_key_differs( self ):
        _entry, image, raw = _art( *FIGURE )
        with bu_store.overrides_applied( _reverse() ):
            boxes = bu_preview.resolve( image, raw, LABELS, 0 )
            normal = bu_preview.preview_key( image, boxes )
            self.assertEqual( bu_preview.preview_key( image, boxes, mode=bu_preview.NORMAL ), normal )
            # The key a normal preview had before modes: no mode in it.
            before = json.dumps( {
                'v': bu_preview.KEY_VERSION, 'image': hashlib.sha256( image.tobytes() ).hexdigest(),
                'shape': list( image.shape ), 'boxes': [ bu_preview._box_identity( box ) for box in boxes ],
                'render': bu_cache.censor_identity( bu_detector.selected_backend_name() ),
                'code': bu_preview._censor_source_hash() }, sort_keys=True, default=repr )
            self.assertEqual( normal, hashlib.sha256( before.encode( 'utf-8' ) ).hexdigest() )
            self.assertNotEqual( bu_preview.preview_key( image, boxes, mode=bu_preview.REVERSE ), normal )


class ReverseOverProtocolTest( _EngineTest ):

    def test_reverse_is_drawn_without_reverse_on_and_beside_normal_entries( self ):
        engine = self.start()
        self.hello( engine )
        art = { 'style': FIGURE[0], 'item': FIGURE[1] }
        result = engine.request( 'preview.look', {
            'previews': [ { 'art': art, 'seed': 2, 'mode': 'reverse' }, { 'art': art, 'seed': 2 },
                          { 'art': art, 'seed': 2, 'mode': 'normal' } ],
            'overrides': { 'items_to_censor': LABELS } } )
        self.assertTrue( result['ok'], result )
        reverse, normal, normal_again = result['data']['previews']
        self.assertEqual( [ entry['mode'] for entry in result['data']['previews'] ], [ 'reverse', 'normal', 'normal' ] )
        self.assertEqual( normal['key'], normal_again['key'] )
        self.assertNotEqual( reverse['key'], normal['key'] )
        _entry, image, raw = _art( *FIGURE )
        with bu_store.overrides_applied( _reverse() ):
            photo = photo_output( self, image, raw, 2 )
        self.assertTrue( np.array_equal( cv2.imread( reverse['path'], cv2.IMREAD_COLOR ), photo ) )
        with bu_store.overrides_applied( { ( 'items_to_censor', ): list( LABELS ) } ):
            plain = photo_output( self, image, raw, 2 )
        self.assertTrue( np.array_equal( cv2.imread( normal['path'], cv2.IMREAD_COLOR ), plain ) )

    def test_a_normal_entry_is_drawn_with_reverse_mode_off( self ):
        local = os.path.join( self.tmp, 'betaconfig_local.py' )
        saved = os.environ.get( bu_local.ENV_VAR )
        os.environ[bu_local.ENV_VAR] = local
        self.addCleanup( lambda: os.environ.__setitem__( bu_local.ENV_VAR, saved ) if saved is not None
                         else os.environ.pop( bu_local.ENV_VAR, None ) )
        engine = self.start()
        self.hello( engine )
        art = { 'style': FIGURE[0], 'item': FIGURE[1] }
        window = { 'reverse.windows.face_femme.censor_style': { 'type': 'show' } }
        normal = lambda overrides: engine.request( 'preview.look', { 'previews': [ { 'art': art, 'seed': 4 } ], 'overrides': overrides } )
        plain = normal( { 'items_to_censor': LABELS } )
        self.assertTrue( plain['ok'], plain )
        # A window's show style is no look a normal render can draw.
        on = normal( dict( window, items_to_censor=LABELS, **{ 'reverse.enabled': True } ) )
        self.assertTrue( on['ok'], on )
        self.assertEqual( plain['data']['previews'][0]['key'], on['data']['previews'][0]['key'] )
        # The same with reverse mode saved on and no overrides.
        written = engine.request( 'config.set', { 'values': dict( window, items_to_censor=LABELS, **{ 'reverse.enabled': True } ) } )
        self.assertTrue( written['ok'], written )
        stored = engine.request( 'preview.look', { 'previews': [ { 'art': art, 'seed': 4 } ] } )
        self.assertTrue( stored['ok'], stored )
        self.assertEqual( plain['data']['previews'][0]['key'], stored['data']['previews'][0]['key'] )
        _entry, image, raw = _art( *FIGURE )
        with bu_store.overrides_applied( { ( 'items_to_censor', ): list( LABELS ) } ):
            expected = photo_output( self, image, raw, 4 )
        self.assertTrue( np.array_equal( cv2.imread( stored['data']['previews'][0]['path'], cv2.IMREAD_COLOR ), expected ) )

    def test_resets_draw_as_if_the_local_config_lacked_them( self ):
        local = os.path.join( self.tmp, 'betaconfig_local.py' )
        saved = os.environ.get( bu_local.ENV_VAR )
        os.environ[bu_local.ENV_VAR] = local
        self.addCleanup( lambda: os.environ.__setitem__( bu_local.ENV_VAR, saved ) if saved is not None
                         else os.environ.pop( bu_local.ENV_VAR, None ) )
        engine = self.start()
        self.hello( engine )
        art = { 'style': FIGURE[0], 'item': FIGURE[1] }
        window = 'reverse.windows.face_femme.censor_style'
        looks = lambda **extra: engine.request( 'preview.look', dict( { 'previews': [ { 'art': art, 'seed': 3, 'mode': 'reverse' } ],
                                                                        'overrides': { 'items_to_censor': LABELS } }, **extra ) )
        # Nothing in the local config: a reset is no change.
        plain = looks()['data']['previews'][0]['key']
        self.assertEqual( plain, looks( resets=[ window ] )['data']['previews'][0]['key'] )
        written = engine.request( 'config.set', { 'values': { window: { 'type': 'show' } } } )
        self.assertTrue( written['ok'], written )
        with open( local, encoding='utf-8' ) as handle:
            text = handle.read()
        windowed = looks()['data']['previews'][0]['key']
        self.assertNotEqual( plain, windowed )
        reset = looks( resets=[ window ] )
        self.assertTrue( reset['ok'], reset )
        self.assertEqual( plain, reset['data']['previews'][0]['key'] )
        with open( local, encoding='utf-8' ) as handle:
            self.assertEqual( text, handle.read(), 'a preview never writes' )
        # A reset that leaves a config a run would refuse is refused, as an override is.
        refused = looks( resets=[ window ], overrides={ 'items_to_censor': LABELS, 'reverse.censor.labels': [ 'face_femme' ] } )
        self.assertTrue( refused['ok'], refused )
        clash = looks( overrides={ 'items_to_censor': LABELS, 'reverse.censor.labels': [ 'face_femme' ] } )
        self.assertError( clash, 'config.invalid' )
        for resets, reason in ( ( 'reverse', 'type' ), ( [ 'reverse..enabled' ], 'value' ) ):
            with self.subTest( resets=resets ):
                self.assertError( looks( resets=resets ), 'command.bad_params', { 'field': 'resets', 'reason': reason } )
        self.assertError( looks( resets=[ 'no_such_setting' ] ), 'config.unknown_key' )
        # A normal entry with resets and no overrides is drawn as after a real reset.
        normal = lambda **extra: engine.request( 'preview.look', dict( { 'previews': [ { 'art': art, 'seed': 3 } ] }, **extra ) )
        self.assertTrue( engine.request( 'config.set', { 'values': { 'items_to_censor': [ 'exposed_breast' ] } } )['ok'] )
        chosen = normal()['data']['previews'][0]['key']
        unset = normal( resets=[ 'items_to_censor' ] )
        self.assertTrue( unset['ok'], unset )
        self.assertNotEqual( chosen, unset['data']['previews'][0]['key'] )
        self.assertTrue( engine.request( 'config.reset', { 'paths': [ 'items_to_censor' ] } )['ok'] )
        self.assertEqual( normal()['data']['previews'][0]['key'], unset['data']['previews'][0]['key'] )

    def test_a_bad_mode_is_refused( self ):
        engine = self.start()
        self.hello( engine )
        art = { 'style': FIGURE[0], 'item': FIGURE[1] }
        for mode, reason in ( ( 'sideways', 'value' ), ( 3, 'type' ) ):
            with self.subTest( mode=mode ):
                result = engine.request( 'preview.look', { 'previews': [ { 'art': art, 'mode': mode } ] } )
                self.assertError( result, 'command.bad_params', { 'field': 'previews.0.mode', 'reason': reason } )
        for entry, reason in ( ( { 'frame': 'on' }, 'value' ), ( { 'mode': 'reverse', 'frame': 'off' }, 'value' ),
                               ( { 'mode': 'reverse', 'frame': 1 }, 'type' ) ):
            with self.subTest( entry=entry ):
                result = engine.request( 'preview.look', { 'previews': [ dict( entry, art=art ) ] } )
                self.assertError( result, 'command.bad_params', { 'field': 'previews.0.frame', 'reason': reason } )
        # Nothing reverse mode censors is on the figure: auto is clear, on is obscured.
        result = engine.request( 'preview.look', {
            'previews': [ { 'art': art, 'mode': 'reverse', 'labels': [] },
                          { 'art': art, 'mode': 'reverse', 'labels': [], 'frame': 'on' } ],
            'overrides': { 'reverse.censor.labels': [ 'exposed_penis' ] } } )
        self.assertTrue( result['ok'], result )
        auto, on = ( cv2.imread( entry['path'], cv2.IMREAD_COLOR ) for entry in result['data']['previews'] )
        _entry, image, _raw = _art( *FIGURE )
        self.assertTrue( np.array_equal( auto, image ) )
        self.assertFalse( np.array_equal( on, image ) )


if __name__ == '__main__':
    unittest.main()
