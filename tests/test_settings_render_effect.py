"""
test_settings_render_effect.py - a setting that moves no censor key
does not change what gets rendered, and one that moves no detection key
does not change what gets detected.

test_settings_cache_tags.py proves each entry moves exactly the keys it
declares. That cannot catch a tag missing because the KEY is missing a
setting: a setting that changes the output but neither its tag nor the
key says so moves nothing, and passes. This file looks at the output.

Censor stage: fixed synthetic detections and a shot cut go through the
real pipeline (prepare_boxes_for_render, the motion index,
interpolate_boxes_for_frame, censor_img_for_boxes) onto synthetic
frames, and the pixels are hashed. Detection stage: a stub model with
overlapping candidates at many scores, through each adapter's real
decode, NMS and floors. For every entry not tagged censor (detection),
changing it to its probe must leave that hash unchanged.

Reverse mode: the same clip plus person evidence, synthetic person masks
and a detection tail goes through reverse mode's real path (trigger
timeline, render plan, person windows, censor_img_reverse). Entries not
tagged censor must leave it unchanged too, and every reverse entry tagged
censor must change it, apart from a named list (TestReverseTagsShown).

This proves invariance on this input, not on all footage: a setting
whose effect this input never reaches would pass too. Entries tagged
censor whose change this input does not show are allowed, since keying
too much costs a re-render and never a wrong result.
"""

import copy
import hashlib
import unittest

import numpy as np

import betaconfig
import betautils_censor as bu_censor
import betautils_config as bu_config
import betautils_detector as bu_detector
import betautils_render as bu_render
import betautils_settings as bu_settings
import betautils_track as bu_track
import detectors.nudenet_v3 as nudenet_v3
import detectors.retinanet_v2 as retinanet_v2

from tests import config_harness as harness
from tests import test_settings_cache_tags as tags

WIDTH, HEIGHT = 96, 64
SAMPLE_FPS = 10
RENDER_FPS = 15
SECONDS = 3.0
SHOT_CUTS = [ 1.5 ]


def synthetic_detections():
    """Two breasts that pair, a vulva with a gap, an overlapping weaker label, all moving."""
    raw = []
    for index in range( int( SECONDS*SAMPLE_FPS ) ):
        t = index / SAMPLE_FPS
        drift = index*0.6
        raw.append( { 'x': 8 + drift, 'y': 10, 'w': 16, 'h': 14, 'class_id': 'exposed_breast',
                      'score': 0.55 + 0.04*( index % 5 ), 't': t, 'size': 320 } )
        if index % 4:
            raw.append( { 'x': 30 + drift, 'y': 11, 'w': 15, 'h': 13, 'class_id': 'exposed_breast',
                          'score': 0.45 + 0.05*( index % 3 ), 't': t, 'size': 320 } )
        if not 12 <= index <= 15:
            raw.append( { 'x': 50, 'y': 36 + ( index % 3 ), 'w': 18, 'h': 16, 'class_id': 'exposed_vulva',
                          'score': 0.62, 't': t, 'size': 320 } )
        raw.append( { 'x': 9 + drift, 'y': 10, 'w': 15, 'h': 14, 'class_id': 'covered_breast',
                      'score': 0.3, 't': t, 'size': 320 } )
    return raw


def _frame():
    y, x = np.mgrid[0:HEIGHT, 0:WIDTH]
    image = np.stack( [ ( x*7 + y*3 ) % 256, ( x*2 + y*11 ) % 256, ( x*13 ) % 256 ], axis=-1 )
    return image.astype( np.uint8 )


def censor_fingerprint():
    """The rendered pixels of the synthetic clip under the current config."""
    bu_config.invalidate_config_caches()
    boxes, _stats = bu_track.prepare_boxes_for_render(
        copy.deepcopy( synthetic_detections() ), WIDTH, HEIGHT, shot_cut_times=list( SHOT_CUTS ),
        style_seed='render-effect' )
    enabled, span, growth, window = bu_render._motion_settings( None )
    timelines = bu_render.build_motion_index( boxes ) if enabled else {}
    base = _frame()
    digest = hashlib.sha256()
    for frame_index in range( int( SECONDS*RENDER_FPS ) ):
        t = frame_index / RENDER_FPS
        live = [ box for box in boxes if box['start'] <= t <= box['end'] ]
        frame_boxes = ( bu_render.interpolate_boxes_for_frame( live, timelines, t, span, growth, window )
                        if enabled else live )
        digest.update( bu_censor.censor_img_for_boxes( base.copy(), frame_boxes ).tobytes() )
    return digest.hexdigest()


# Reverse mode renders past the last detection, so the trigger's hold,
# fade and empty-frame settings reach frames the clip leaves untriggered.
REVERSE_SECONDS = 4.5
# Every person is on screen at every sample unless a phase says otherwise.
MAN_BOX = ( 62, 0, 34, 64 )          # masculine face and chest every sample
WOMAN_BOX = ( 0, 30, 28, 34 )        # feminine face every sample
MIXED_MAN_BOX = ( 52, 32, 10, 24 )   # masculine face, and the vulva's centre inside
# A second man whose only evidence is a chest at 0.45, in the first half
# second. Then he moves so his box overlaps the first by IoU 0.35 (linked
# at track_iou 0.3, not at 0.4), leaves, and comes back 1.3 s later
# (linked at track_max_gap_seconds 1.5, not at 1.0).
CHEST_MAN_PHASES = ( ( 0.0, 0.5, ( 30, 40, 18, 24 ) ),
                     ( 0.6, 1.2, ( 38.7, 40, 18, 24 ) ),
                     ( 2.5, 3.0, ( 38.7, 40, 18, 24 ) ) )
# A vulva tail after the clip's last breast, scored between the trigger's
# min_prob and its probe, so the trigger's labels and floor decide how long
# the frame stays obscured.
VULVA_TAIL = ( 3.0, 3.5, 0.42 )


def _at( start, end ):
    return [ index / SAMPLE_FPS for index in range( int( REVERSE_SECONDS*SAMPLE_FPS ) )
             if start - 1e-9 <= index / SAMPLE_FPS <= end + 1e-9 ]


def reverse_detections():
    """The clip's detections plus person evidence and a vulva tail (see the boxes above)."""
    def raw( label, x, y, w, h, score, t ):
        return { 'x': x, 'y': y, 'w': w, 'h': h, 'class_id': label, 'score': score, 't': t, 'size': 320 }
    out = synthetic_detections()
    for index in range( int( SECONDS*SAMPLE_FPS ) ):
        t = index / SAMPLE_FPS
        out.append( raw( 'face_masc', 72, 4, 12, 12, 0.7, t ) )
        out.append( raw( 'exposed_chest', 68, 22, 22, 16, 0.5 + 0.03*( index % 4 ), t ) )
        out.append( raw( 'face_femme', 6, 34, 12, 12, 0.66, t ) )
        out.append( raw( 'face_masc', 54, 34, 6, 6, 0.7, t ) )
    for t in _at( *CHEST_MAN_PHASES[0][:2] ):
        out.append( raw( 'exposed_chest', 33, 44, 12, 10, 0.45, t ) )
    start, end, score = VULVA_TAIL
    for t in _at( start, end ):
        out.append( raw( 'exposed_vulva', 50, 37, 18, 16, score, t ) )
    return out


def synthetic_people():
    """( sample times, people ) as a person model would give them (see the boxes above)."""
    times = _at( 0.0, REVERSE_SECONDS )
    mask = np.full( ( 16, 16 ), 255, dtype=np.uint8 )
    mask[ :2, : ] = 0

    def person( box, t ):
        x, y, w, h = ( float( v ) for v in box )
        return { 't': t, 'x': x, 'y': y, 'w': w, 'h': h, 'score': 0.9, 'mask': mask, 'mask_box': ( x, y, w, h ) }
    people = [ person( box, t ) for t in times for box in ( MAN_BOX, WOMAN_BOX, MIXED_MAN_BOX ) ]
    for start, end, box in CHEST_MAN_PHASES:
        people.extend( person( box, t ) for t in _at( start, end ) )
    return times, people


def reverse_fingerprint():
    """
    The rendered pixels of the clip through reverse mode's real path:
    trigger timeline, render plan, person windows from synthetic masks
    (the person model's output is the one input stubbed), and
    censor_img_reverse, as betatv and betautils_render drive them.
    """
    import betautils_person as bu_person
    import betautils_reverse as bu_reverse
    bu_config.invalidate_config_caches()
    raw = reverse_detections()
    boxes, _stats = bu_track.prepare_boxes_for_render(
        copy.deepcopy( raw ), WIDTH, HEIGHT, shot_cut_times=list( SHOT_CUTS ), style_seed='render-effect' )
    trigger_times = bu_track.trigger_detection_times( copy.deepcopy( raw ), WIDTH, HEIGHT )
    plan = bu_reverse.render_plan_for_detections( trigger_times, SAMPLE_FPS, boxes )
    if bu_reverse.person_windows_enabled():
        sample_times, people = synthetic_people()
        plan.window_masks = bu_person.window_masks_for_video(
            sample_times, people, copy.deepcopy( raw ), WIDTH, HEIGHT, SAMPLE_FPS )
    enabled, span, growth, window = bu_render._motion_settings( None )
    timelines = bu_render.build_motion_index( boxes ) if enabled else {}
    base = _frame()
    digest = hashlib.sha256()
    for frame_index in range( int( REVERSE_SECONDS*RENDER_FPS ) ):
        t = frame_index / RENDER_FPS
        live = [ box for box in boxes if box['start'] <= t <= box['end'] ]
        frame_boxes = ( bu_render.interpolate_boxes_for_frame( live, timelines, t, span, growth, window )
                        if enabled else live )
        alpha = plan.frame_alpha( t )
        window_mask = plan.window_mask( t, WIDTH, HEIGHT ) if alpha > 0 else None
        digest.update( bu_censor.censor_img_reverse( base.copy(), frame_boxes, alpha, plan.frame_style,
                                                     window_mask ).tobytes() )
    return digest.hexdigest()


REVERSE_CONDITIONS = ( 'reverse_on', 'person_windows_on' )


def reverse_on():
    """Reverse mode and person windows on, over the shipped config."""
    betaconfig.reverse['enabled'] = True
    betaconfig.reverse['person_windows']['enabled'] = True
    bu_config.invalidate_config_caches()


def reverse_effect_of( entry, path, bindings, value=tags._MISSING ):
    """( before, after ) of the reverse render when this entry changes to its probe (or value), reverse mode on."""
    with harness.shipped():
        reverse_on()
        for condition in entry.when:
            tags.set_up( condition, bindings, True, path )
        before = reverse_fingerprint()
        try:
            current = harness.get_path( path )
        except ( KeyError, IndexError, TypeError ):
            current = tags._MISSING
        harness.set_path( path, tags.probe_for( entry, path, current, bindings ) if value is tags._MISSING
                          else value )
        after = reverse_fingerprint()
    return before, after


# Labels the reverse clip holds, in the order an entry's label is chosen.
REVERSE_CLIP_LABELS = ( 'exposed_breast', 'exposed_vulva', 'face_masc', 'face_femme', 'exposed_chest' )

# Censor-tagged reverse entries this render cannot show, and why. The
# person model's own settings change which masks it returns; here its
# output is the one stubbed input, so they are proven on the key side
# (test_settings_cache_tags) and by the person cache's identity tests.
# A censored label's reverse-only override goes through the same tracker
# chain as its normal per-label key (betautils_track: the override dict a
# label's tracker reads), and these keys' normal-mode twins do not show on
# this clip either (M2's list): the clip has no box that a stricter
# continuation floor, track rule, pairing tie or upper size bound changes.
CLIP_NEVER_REACHES = 'this clip never reaches it, nor its normal-mode twin'

REVERSE_NOT_SHOWN = {
    'person_backend.selected': 'the person model is stubbed',
    'person_backend.<person_backend>.model_variant': 'the person model is stubbed',
    'person_backend.<person_backend>.model_path': 'the person model is stubbed',
    'person_backend.yolo11_seg.picture_size': 'the person model is stubbed',
    'person_backend.<person_backend>.min_prob': 'the person model is stubbed',
    'person_backend.yolo11_seg.nms_iou': 'the person model is stubbed',
    'reverse.censor.overrides.<label>.min_prob_continue': CLIP_NEVER_REACHES,
    'reverse.censor.overrides.<label>.height_area_safety': CLIP_NEVER_REACHES,
    'reverse.censor.overrides.<label>.interpolation_enabled': CLIP_NEVER_REACHES,
    'reverse.censor.overrides.<label>.track_max_gap': CLIP_NEVER_REACHES,
    'reverse.censor.overrides.<label>.min_track_hits': CLIP_NEVER_REACHES,
    'reverse.censor.overrides.<label>.confirm_score': CLIP_NEVER_REACHES,
    'reverse.censor.overrides.<label>.paired_style_tiebreak_margin': CLIP_NEVER_REACHES,
    'reverse.censor.overrides.<label>.paired_style_max_age': CLIP_NEVER_REACHES,
    'reverse.censor.overrides.<label>.max_area_fraction': CLIP_NEVER_REACHES,
    'reverse.censor.overrides.<label>.geometry_action': CLIP_NEVER_REACHES,
}


def reverse_entries():
    """Censor-tagged entries that only act in reverse mode."""
    return [ entry for entry in bu_settings.REGISTRY
             if bu_settings.CENSOR in entry.moves and set( REVERSE_CONDITIONS ) & set( entry.when ) ]


# Numbers tried after the registry's own probe, inside each entry's bounds.
# The probes are small steps (a 0.03 safety is under a pixel on this
# clip's 16-pixel boxes); a tag only needs SOME change of the setting to
# change the render.
STRONG_NUMBERS = ( 0.0, 0.05, 0.25, 0.5, 0.9, 0.99, 2.0, 5.0, 50.0 )


def strong_probes( entry ):
    """Values beyond the registry's probe to try: every choice, both bools, a ladder of numbers."""
    if entry.kind == 'bool':
        return [ True, False ]
    if entry.kind == 'choice':
        return list( entry.choice_list() or [] )
    if entry.kind == 'geometry_action':
        return list( bu_track.GEOMETRY_ACTIONS )
    if entry.kind not in ( 'number', 'int' ):
        return []
    out = []
    for value in STRONG_NUMBERS:
        if entry.kind == 'int':
            value = int( round( value ) )
        low_ok = entry.minimum is None or ( value > entry.minimum if entry.min_open else value >= entry.minimum )
        high_ok = entry.maximum is None or ( value < entry.maximum if entry.max_open else value <= entry.maximum )
        if low_ok and high_ok and value not in out:
            out.append( value )
    return out


def reverse_shown( entry ):
    """
    Whether some change of this entry changes the reverse render: its
    registry probe first, then strong_probes, on instantiations whose
    label the clip holds, with the nudenet backend.
    """
    for path, bindings in tags.instantiations( entry ):
        if bindings.get( 'label', REVERSE_CLIP_LABELS[0] ) not in REVERSE_CLIP_LABELS:
            continue
        if bindings.get( 'backend', 'nudenet_v3' ) != 'nudenet_v3':
            continue
        before, after = reverse_effect_of( entry, path, bindings )
        if before != after:
            return True
        for value in strong_probes( entry ):
            before, after = reverse_effect_of( entry, path, bindings, value )
            if before != after:
                return True
    return False


class _NudeNetCandidates:
    """Several overlapping candidates per image at many scores, so floors and NMS matter."""

    def get_inputs( self ):
        class _Input:
            name = 'images'
        return [ _Input() ]

    def run( self, _output_names, feed ):
        blob = feed[ list( feed )[0] ]
        output = np.zeros( ( blob.shape[0], 22, 64 ), dtype=np.float32 )
        for index in range( blob.shape[0] ):
            seed = int( abs( float( blob[index].sum() ) ) ) % 7
            for anchor in range( 12 ):
                output[index, 0, anchor] = 100 + 6*( anchor % 4 ) + seed
                output[index, 1, anchor] = 120 + 5*( anchor // 4 )
                output[index, 2, anchor] = 40 + anchor
                output[index, 3, anchor] = 36 + anchor
                # Three overlapping candidates per class, so NMS has something to remove.
                output[index, 4 + ( anchor // 3 + seed ) % 18, anchor] = 0.08 + 0.075*anchor
        return [ output ]


class _RetinaNetCandidates:
    def get_inputs( self ):
        class _Input:
            name = 'input'
        return [ _Input() ]

    def run( self, _output_names, feed ):
        images = feed[ list( feed )[0] ]
        count = retinanet_v2.DETECTIONS_PER_IMAGE
        boxes = np.zeros( ( len( images ), count, 4 ), dtype=np.float32 )
        scores = np.zeros( ( len( images ), count ), dtype=np.float32 )
        classes = np.full( ( len( images ), count ), -1, dtype=np.int32 )
        for index, image in enumerate( images ):
            seed = int( abs( float( np.asarray( image ).sum() ) ) ) % 7
            for detection in range( 10 ):
                boxes[index][detection] = [ 10 + 3*detection + seed, 12 + detection, 50 + 3*detection, 60 ]
                scores[index][detection] = 0.08 + 0.09*detection
                classes[index][detection] = ( seed + detection ) % len( retinanet_v2._MODEL_CLASS_ORDER )
        return [ boxes, scores, classes ]


def detection_rows():
    """Each backend's raw detections for fixed frames under the current config."""
    bu_config.invalidate_config_caches()
    frames = [ np.full( ( 48, 64, 3 ), value, dtype=np.uint8 ) for value in ( 10, 70, 140, 210 ) ]
    stamps = [ index / SAMPLE_FPS for index in range( len( frames ) ) ]
    out = {}
    for name, module, session in ( ( 'nudenet_v3', nudenet_v3, _NudeNetCandidates() ),
                                   ( 'retinanet_v2', retinanet_v2, _RetinaNetCandidates() ) ):
        sizes = bu_detector.get_picture_sizes( name ) or [ 320 ]
        boxes = module.raw_boxes_for_imgs( frames, sizes[0], session, stamps )
        out[name] = sorted( ( round( box['x'], 3 ), round( box['y'], 3 ), round( box['w'], 3 ),
                              round( box['h'], 3 ), box['class_id'], round( float( box['score'] ), 4 ) )
                            for box in boxes )
    return out


def detection_fingerprint():
    return hashlib.sha256( repr( detection_rows() ).encode() ).hexdigest()


def effect_of( entry, path, bindings, fingerprint ):
    """( before, after ) of a fingerprint when this entry changes to its probe."""
    with harness.shipped():
        for condition in entry.when:
            tags.set_up( condition, bindings, True, path )
        before = fingerprint()
        try:
            current = harness.get_path( path )
        except ( KeyError, IndexError, TypeError ):
            current = tags._MISSING
        harness.set_path( path, tags.probe_for( entry, path, current, bindings ) )
        after = fingerprint()
    return before, after


class TestFingerprintsSeeChanges( unittest.TestCase ):
    """The fingerprints are not blind: a change that must show on this input does."""

    def test_the_censor_fingerprint_sees_a_look_change( self ):
        self.assertTrue( self.changed( censor_fingerprint, lambda: betaconfig.item_overrides['exposed_breast'].__setitem__(
            'censor_style', { 'type': 'bar', 'color': ( 255, 0, 0 ) } ) ) )

    def test_the_censor_fingerprint_sees_a_confidence_change( self ):
        def raise_the_floor():
            overrides = betaconfig.detector_backend['nudenet_v3']['item_overrides']
            overrides['exposed_vulva']['min_prob'] = 0.9
        self.assertTrue( self.changed( censor_fingerprint, raise_the_floor ) )

    def test_the_censor_fingerprint_sees_a_motion_change( self ):
        self.assertTrue( self.changed( censor_fingerprint,
                                       lambda: setattr( betaconfig, 'render_motion_interpolation', False ) ) )

    def test_the_detection_fingerprint_sees_the_global_floor_in_each_backend( self ):
        with harness.shipped():
            # Both cutoffs are above the backend candidate gates. Each
            # of the four frames has the same scores and overlaps.
            for floor, expected in (
                    ( 0.4, { 'nudenet_v3': [ 0.455, 0.605, 0.68, 0.905 ],
                             'retinanet_v2': [ 0.44, 0.53, 0.62, 0.71, 0.8, 0.89 ] } ),
                    ( 0.5, { 'nudenet_v3': [ 0.605, 0.68, 0.905 ],
                             'retinanet_v2': [ 0.53, 0.62, 0.71, 0.8, 0.89 ] } ) ):
                betaconfig.global_min_prob = floor
                rows = detection_rows()
                for backend, scores in expected.items():
                    with self.subTest( floor=floor, backend=backend ):
                        self.assertEqual( sorted( scores * 4 ), sorted( row[-1] for row in rows[backend] ) )

    def test_the_detection_fingerprint_sees_nudenet_nms_iou( self ):
        def lower_iou():
            betaconfig.detector_backend['nudenet_v3']['nms_iou'] = 0.05
        self.assertTrue( self.changed( detection_fingerprint, lower_iou ) )

    def test_the_detection_fingerprint_sees_nudenet_candidate_floor( self ):
        def raise_candidate_floor():
            betaconfig.detector_backend['nudenet_v3']['candidate_floor'] = 0.6
        self.assertTrue( self.changed( detection_fingerprint, raise_candidate_floor ) )

    def test_the_fingerprints_are_repeatable( self ):
        with harness.shipped():
            self.assertEqual( censor_fingerprint(), censor_fingerprint() )
            self.assertEqual( detection_fingerprint(), detection_fingerprint() )
            reverse_on()
            self.assertEqual( reverse_fingerprint(), reverse_fingerprint() )

    def test_the_reverse_fingerprint_sees_the_frame_style_and_the_person_windows( self ):
        def frame_style():
            reverse_on()
            betaconfig.reverse['frame_style'] = { 'type': 'bar', 'color': ( 0, 0, 255 ) }
        self.assertTrue( self.changed( reverse_fingerprint, frame_style ) )
        with harness.shipped():
            reverse_on()
            with_windows = reverse_fingerprint()
            betaconfig.reverse['person_windows']['enabled'] = False
            self.assertNotEqual( with_windows, reverse_fingerprint() )

    def changed( self, fingerprint, change ):
        with harness.shipped():
            if fingerprint is reverse_fingerprint:
                reverse_on()
            before = fingerprint()
            change()
            bu_config.invalidate_config_caches()
            after = fingerprint()
        return before != after


def one_per_backend( entry ):
    """One instantiation per backend (and person backend): the stage reads one label like another."""
    seen = set()
    for path, bindings in tags.instantiations( entry ):
        key = ( bindings.get( 'backend' ), bindings.get( 'person_backend' ) )
        if key not in seen:
            seen.add( key )
            yield path, bindings


class TestNoHiddenEffects( unittest.TestCase ):

    def check( self, stage, fingerprint ):
        changed = []
        for entry in bu_settings.REGISTRY:
            if stage in entry.moves:
                continue
            for path, bindings in one_per_backend( entry ):
                before, after = effect_of( entry, path, bindings, fingerprint )
                if before != after:
                    changed.append( '.'.join( path ) )
        return changed

    def test_no_setting_outside_the_censor_key_changes_the_render( self ):
        self.assertEqual( [], self.check( bu_settings.CENSOR, censor_fingerprint ) )

    def test_no_setting_outside_the_detection_key_changes_the_detections( self ):
        self.assertEqual( [], self.check( bu_settings.DETECTION, detection_fingerprint ) )

    def test_no_setting_outside_the_censor_key_changes_the_reverse_render( self ):
        changed = []
        for entry in bu_settings.REGISTRY:
            if bu_settings.CENSOR in entry.moves:
                continue
            for path, bindings in one_per_backend( entry ):
                before, after = reverse_effect_of( entry, path, bindings )
                if before != after:
                    changed.append( '.'.join( path ) )
        self.assertEqual( [], changed )


class TestReverseTagsShown( unittest.TestCase ):
    """
    Every reverse-mode entry tagged censor changes reverse mode's render,
    apart from the ones REVERSE_NOT_SHOWN names with a reason. A tag that
    stops showing, or one listed there that starts to, fails here, so the
    list cannot go stale.
    """

    def test_each_reverse_censor_tag_shows_on_the_reverse_render( self ):
        quiet = sorted( entry.dotted for entry in reverse_entries() if not reverse_shown( entry ) )
        self.assertEqual( quiet, sorted( REVERSE_NOT_SHOWN ) )

    def test_there_are_reverse_entries_to_prove( self ):
        self.assertGreaterEqual( len( reverse_entries() ), 70 )


def keyed_but_not_shown():
    """Entries tagged censor whose probe does not change this render: listed in the evidence, not failed."""
    quiet = []
    for entry in bu_settings.REGISTRY:
        if bu_settings.CENSOR not in entry.moves:
            continue
        if set( REVERSE_CONDITIONS ) & set( entry.when ):
            if not reverse_shown( entry ):
                quiet.append( entry.dotted + '  (reverse mode: %s)'%(
                    REVERSE_NOT_SHOWN.get( entry.dotted, 'not shown on the reverse clip' ), ) )
            continue
        # A label the synthetic clip has, and the selected backend, so a change can show.
        candidates = list( tags.instantiations( entry ) )
        path, bindings = next( ( ( p, b ) for p, b in candidates
                                 if b.get( 'label', 'exposed_breast' ) == 'exposed_breast'
                                 and b.get( 'backend', 'nudenet_v3' ) == 'nudenet_v3' ), candidates[0] )
        before, after = effect_of( entry, path, bindings, censor_fingerprint )
        if before == after:
            quiet.append( entry.dotted )
    return quiet


if __name__ == '__main__':
    unittest.main()
