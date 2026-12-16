"""
betautils_cache_paths.py - THE single source of truth for every cache
path, output filename, and cache key in BetaSuite.

Nothing else in this codebase may construct one of these names. Not
betatv.py, not betastare.py, not a tool under tools/, not a test. They
all call in here.

WHY THIS RULE EXISTS
--------------------
Path formulas were once re-implemented independently in up to six
standalone tools. They drifted, and the drift caused real bugs twice:
once when the detector backend name was missing from one copy of a glob
(corrupting the file_hash it parsed back out, so every video looked
"not found"), and once when a video shorter than preview_start_seconds
fell back to a whole-file preview suffix that two tools' hand-copied
formulas did not model. Both were invisible until someone noticed a
result that made no sense.

tests/test_cache_path_duplicates_stay_in_sync.py is the regression guard.

CACHE KEY MODEL
------------------------
Output is produced by three independent stages. Each has its own key, so
changing one stage's settings invalidates exactly that stage and no
more. All three appear in the final output filename.

  detection key  "d<6 hex>"   what raw detections come out of the model
      backend, model variant/path, detection size, sample fps,
      global_min_prob, and the backend's own detection-affecting
      tunables (nudenet_v3: nms_iou / nms_mode).
      Deliberately NOT nn_batch_size: batching changes how many frames
      per inference call, never the detections themselves. That claim is
      enforced by tests/test_batch_size_invariance.py rather than
      asserted in a comment.

  censor key     "c<6 hex>"   what those detections turn into on screen
      parts_to_blur (styles, per-label min_prob and safety margins),
      every tracking/smoothing/suppression tunable resolved for the
      active backend, the censor-overlap and censor-scale strategies,
      the geometry sanity filter, cross-size dedup, and the debug
      overlay flag. Videos also key the profile decision, tracking
      semantics and the cadence of an enabled shot scan.

  encode key     "e<4 hex>"   how the finished frames are compressed
      codec, CRF, preset, container.

Previously the output filename embedded only a narrow "censor hash"
that deliberately excluded tracking settings, so re-running with a
changed track_max_gap silently overwrote the previous output. That was a
documented footgun; it is now simply fixed. Every setting that changes
the bytes of the output is in one of the three keys.

Each key's full expansion is written to
../output/cache/run_keys/<kind>-<key>.json the first time it is used, so
a filename can always be decoded back into the config that produced it.
"""

import glob
import math
import os
import re
import stat
import statistics

import betaconst
import betaconfig
import betautils_hash as bu_hash
import betautils_detector as bu_detector
import betautils_reverse as bu_reverse
import betautils_settings as bu_settings


# Legacy aliases, kept because tools import them by name.
VID_HASH_DIR = betaconst.vid_hash_dir
PIC_HASH_DIR = betaconst.pic_hash_dir


# ---------------------------------------------------------------------------
# Preview slice suffix
# ---------------------------------------------------------------------------

def preview_cache_suffix( preview_mode_enabled, preview_offset_seconds, preview_seconds,
                          duration_seconds ):
    """
    Build the filename tail for a preview slice: '' for a real run, else
    '-preview', then '@<offset>s' when the slice does not start at 0,
    then '+<length>s', or '+all' when the slice runs to the end of the
    file.

        -preview+20.0s    -preview@600.0s+20.0s    -preview+all

    The length is in the name because a cache, scan or render of a
    20-second slice must never be served to a 60-second one: the rest of
    that slice would have no detections, so nothing there would be
    censored, and in reverse mode nothing there would be shown. Names
    without a length (written before it was added) are still read by the
    analysis tools, and never by a run.

    A slice that reaches the end of the file is '+all' whatever length
    was asked for, because every such request reads the same frames: a
    20- and a 60-second preview of a 15-second clip share one cache, and
    so do they and a start past the end (the whole-file fallback).

    Args:
        preview_mode_enabled: Whether preview mode is on at all.
        preview_offset_seconds: The resolved slice offset in seconds.
        preview_seconds: The slice length in seconds, or None for a
            slice that runs to the end of the file.
        duration_seconds: The file's length in seconds, or None when it
            is not known (the name then carries the length as asked).

    Both are required so no caller can build a name without them by
    leaving them out: the old two-argument form is exactly how a name
    without a length was built.

    Returns:
        The suffix string.
    """
    if not preview_mode_enabled:
        return ''
    offset = float( preview_offset_seconds or 0.0 )
    seconds = float( preview_seconds ) if preview_seconds is not None else None
    to_end = seconds is None
    if duration_seconds is not None and seconds is not None:
        # Subtract the larger operand to avoid rounding a short window up to EOF.
        larger, smaller = ( offset, seconds ) if offset > seconds else ( seconds, offset )
        to_end = smaller >= duration_seconds - larger
    start = f'@{offset!r}s' if offset else ''
    length = '+all' if to_end else f'+{seconds!r}s'
    return '-preview' + start + length


_FILENAME_NUMBER = r'[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?'
_PREVIEW_PATTERN = (
    rf'-preview(?:@(?P<offset>{_FILENAME_NUMBER})s)?'
    rf'(?:\+(?:(?P<seconds>{_FILENAME_NUMBER})s|(?P<all>all)))?' )
_PREVIEW_SUFFIX = re.compile( _PREVIEW_PATTERN )
_PREVIEW_OUTPUT_TAIL = re.compile( _PREVIEW_PATTERN + r'(?=-|\Z)' )


def parse_preview_suffix( suffix, *, output_tail=False ):
    """
    Pull a preview suffix apart: the inverse of preview_cache_suffix.
    An output tail can also carry a mode marker or a user label.

    Returns:
        None for '' or anything that is not a preview suffix, else a dict
        with offset_seconds, preview_seconds (None when the slice runs to
        the end or the length is unknown), to_end and length_known
        (False for a name written before lengths were added).
    """
    match = ( _PREVIEW_OUTPUT_TAIL.match( suffix or '' ) if output_tail else
              _PREVIEW_SUFFIX.fullmatch( suffix or '' ) )
    if not match:
        return None
    offset = float( match.group( 'offset' ) or 0.0 )
    seconds = match.group( 'seconds' )
    length = float( seconds ) if seconds is not None else None
    if not math.isfinite( offset ) or ( length is not None and not math.isfinite( length ) ):
        return None
    return {
        'offset_seconds': offset,
        'preview_seconds': length,
        'to_end': bool( match.group( 'all' ) ),
        'length_known': bool( seconds or match.group( 'all' ) ),
    }


def longest_preview_suffix( suffixes ):
    """
    The one preview slice to read when a video has several, or None.

    Slices at more than one offset are different parts of the video, so
    None: blending them into one "video" is worse than not reporting on
    it. At one offset the slices overlap and the longest holds every
    other one, so it is the most data, not a guess. A slice to the end
    beats any length, and a name without a length (from before lengths
    were added) loses to any name with one, since what it covers is not
    known: it ranks as length 0.
    """
    parsed = [ ( suffix, parse_preview_suffix( suffix ) ) for suffix in suffixes ]
    parsed = [ item for item in parsed if item[1] is not None ]
    if not parsed or len( { info['offset_seconds'] for _s, info in parsed } ) != 1:
        return None

    def rank( item ):
        info = item[1]
        return ( info['to_end'], info['preview_seconds'] or 0.0, item[0] )
    return max( parsed, key=rank )[0]


# ---------------------------------------------------------------------------
# Run-key manifests
# ---------------------------------------------------------------------------

_recorded_run_keys = set()


def record_run_key( kind, key, identity ):
    """
    Write a key's full expansion to ../output/cache/run_keys/ so an
    output filename can be decoded months later.

    Best-effort and idempotent per process: a failure here never affects
    a run. Costs one small file write the first time each key is seen.

    Args:
        kind: 'detection' | 'censor' | 'encode' | 'person'.
        key: The short hex key as it appears in filenames.
        identity: The dict the key was hashed from.
    """
    path = os.path.join( betaconst.run_key_dir, '%s-%s.json'%(kind, key) )
    # Deduplicated on the resolved PATH, not on kind+key: the cache root
    # can be redirected (a test harness, a tool pointed at another tree),
    # and a key recorded into one directory says nothing about another.
    if path in _recorded_run_keys:
        return
    _recorded_run_keys.add( path )
    if os.path.exists( path ):
        return
    try:
        bu_hash.write_json_plain( { 'kind': kind, 'key': key, 'identity': identity }, path )
    except Exception:
        pass


def _keyed( kind, identity, length ):
    """Hash an identity dict, record its expansion, and return the key."""
    key = bu_hash.dictionary_hash( identity, length )
    record_run_key( kind, key, identity )
    return key


# ---------------------------------------------------------------------------
# Detection identity / key
# ---------------------------------------------------------------------------

def detection_identity( backend_name=None, size=None, fps=None, min_prob=None ):
    """
    Everything that determines which raw detections come out of the model.

    Args:
        backend_name: Backend to resolve for. Defaults to the selected one.
        size: Detection size. Defaults to the backend's first configured
            picture size.
        fps: Sample rate. Defaults to betaconfig.video_censor_fps.
        min_prob: Global confidence floor. Defaults to the configured one.

    Returns:
        A JSON-serialisable dict.
    """
    backend_name = backend_name or bu_detector.selected_backend_name()
    if size is None:
        sizes = bu_detector.get_picture_sizes( backend_name )
        size = sizes[0] if sizes else 0
    if fps is None:
        fps = getattr( betaconfig, 'video_censor_fps', None )
    if min_prob is None:
        min_prob = bu_detector.global_min_prob()
    identity = {
        'box_version':     betaconst.picture_saved_box_version,
        'backend':         backend_name,
        'size':            size,
        'sample_fps':      fps,
        'global_min_prob': float( min_prob ),
        'backend_tunables': bu_detector.get_detection_identity( backend_name ),
    }
    # Even a shipped value could previously match a rounded override.
    # NudeNet already changes schema by dropping its backend floor.
    if backend_name == 'retinanet_v2':
        identity['threshold_precision'] = 'exact'
    return identity


def detection_key( backend_name=None, size=None, fps=None, min_prob=None ):
    """Short key for detection_identity(). See this module's docstring."""
    identity = detection_identity( backend_name, size, fps, min_prob )
    return _keyed( 'detection', identity, betaconst.detection_key_len )


# ---------------------------------------------------------------------------
# Censor identity / key
# ---------------------------------------------------------------------------

def _profiles_identity( backend_name ):
    """
    The structure-profile block for one backend, or None when it has none.

    Returned as-is rather than summarised. The values are already plain
    JSON types, and a summary would have to be kept in step with every
    future profile key by hand - the exact maintenance burden that let
    profiles go missing from the censor key in the first place.

    Args:
        backend_name: Backend to read the profiles block from.

    Returns:
        The profiles dict, or None when the backend defines none.
    """
    backend = getattr( betaconfig, 'detector_backend', {} ).get( backend_name, {} )
    return backend.get( 'profiles' ) or None


def _suppression_identity( backend ):
    """Key the selected decision, preserving the original shape of existing render keys."""
    import betautils_config as bu_config
    rules = bu_detector.get_class_suppression( backend )
    historical = None
    if backend == 'nudenet_v3' and bu_detector.selected_variant_name( backend ) == '640m':
        historical = bu_config.face_threshold_rule( rules )
    result = {}
    for label, entries in rules.items():
        decisions = []
        for stored in entries if isinstance( entries, list ) else [ entries ]:
            rule = bu_detector.suppression_rule( stored )
            rule.pop( 'variants', None )
            if label == 'face_femme' and stored is historical:
                rule['condition'] = bu_settings.FACE_THRESHOLD_CONDITION
                del rule['require_unique_match']
            else:
                if rule['condition'] == bu_settings.DEFAULT_SUPPRESSION_CONDITION:
                    del rule['condition']
                if not rule['require_unique_match']:
                    del rule['require_unique_match']
            decisions.append( rule )
        result[label] = decisions if isinstance( entries, list ) else decisions[0]
    return result


def censor_identity( backend_name=None, catalog_profile=None ):
    """Config-wide identity for drafts, including order lost to sorted dictionary hashes."""
    identity = _censor_settings( backend_name )
    # Older chunks can group hits by padded start instead of sample time.
    # Upgrade reporting and video reuse must agree that these expire.
    identity['video_tracking_version'] = 2
    patterns = identity['profile_by_path_pattern']
    if isinstance( patterns, dict ) and len( patterns ) > 1:
        identity['path_pattern_order'] = list( patterns )
    _include_profile_ties( identity )
    if catalog_profile:
        identity['catalog_profile'] = catalog_profile
    return identity


def _include_profile_ties( identity ):
    # The first automatic variant at a given threshold wins a tie.
    # Ignore manual profiles and the order between different thresholds.
    profiles = identity['profiles'] or {}
    if ( not isinstance( profiles, dict ) or not identity['default_profile_enabled']
         or not identity['shot_cut_detection_enabled'] ):
        return
    match_on = profiles.get( 'match_on', 'cuts_per_min' )
    variants = profiles.get( 'variants' )
    if not isinstance( match_on, str ) or not isinstance( variants, dict ):
        return  # Invalid drafts still need their validation diagnostics.
    threshold = bu_detector.PROFILE_THRESHOLD_KEYS.get( match_on )
    groups = {}
    for name, variant in variants.items():
        if isinstance( variant, dict ) and not variant.get( 'manual_only' ):
            value = variant.get( threshold, 0 )
            if isinstance( value, ( int, float ) ):
                groups.setdefault( value, [] ).append( name )
    ties = sorted( names for names in groups.values() if len( names ) > 1 )
    if ties:
        identity['profile_ties'] = ties


def _censor_settings( backend_name=None ):
    """
    Everything that changes rendered output for a FIXED set of detections.

    Resolved against a specific backend AND variant, because per-label
    tracking settings (track_max_gap, min_prob, interpolation,
    hysteresis, ...) resolve through both tiers. The variant is named
    explicitly in the identity rather than left implicit in the resolved
    values: two variants that happen to agree on every setting today
    should still not share a censor key, or a later change to one would
    silently invalidate the other's rendered output too.

    Returns:
        A JSON-serialisable dict.
    """
    import betautils_config as bu_config  # deferred: bu_config imports bu_detector

    backend_name = backend_name or bu_detector.selected_backend_name()
    variant_name = bu_detector.selected_variant_name( backend_name )

    import betautils_stickers as bu_stickers

    per_label = {}
    parts = bu_config.get_parts_to_blur( backend_name )
    # Include every diagnostic label's resolved tuning, even when that
    # label is absent from the normal selection.
    for label in sorted( parts ):
        settings = bu_config.get_label_settings( label, backend_name )
        settings['censor_style'] = bu_stickers.style_identity( settings['censor_style'] )
        per_label[label] = settings

    identity = {
        'labels':                   per_label,
        'variant':                  variant_name,
        'class_suppression':        _suppression_identity( backend_name ),
        'class_promotion':          bu_detector.get_class_promotion( backend_name ),
        'censor_overlap_strategy':  getattr( betaconfig, 'censor_overlap_strategy', {} ),
        'censor_scale_strategy':    getattr( betaconfig, 'censor_scale_strategy', 'feature' ),
        'type_default_shapes':      getattr( betaconfig, 'type_default_shapes', {} ),
        'default_censor_shape':     getattr( betaconfig, 'default_censor_shape', 'box' ),
        'default_censor_style':     getattr( betaconfig, 'default_censor_style', {} ),
        'blur_fast_approximation':  getattr( betaconfig, 'blur_fast_approximation', True ),
        'blur_approximation_min_kernel': getattr( betaconfig, 'blur_approximation_min_kernel', 21 ),
        'blur_edge_margin':         bool( getattr( betaconfig, 'blur_edge_margin', True ) ),
        # Motion interpolation changes the rendered rectangle on most
        # frames, so it belongs here rather than in the encode key.
        'render_motion_interpolation': bool( getattr(
            betaconfig, 'render_motion_interpolation', True ) ),
        'render_motion_max_span_seconds': getattr(
            betaconfig, 'render_motion_max_span_seconds', None ),
        'render_motion_collapse_max_growth': getattr(
            betaconfig, 'render_motion_collapse_max_growth', 1.15 ),
        'render_motion_size_window_seconds': getattr(
            betaconfig, 'render_motion_size_window_seconds', 0.25 ),
        'cross_size_dedup':         getattr( betaconfig, 'cross_size_dedup', {} ),

        # The global default_* fallbacks, keyed DIRECTLY rather than only
        # through per_label above.
        #
        # per_label captures each censored label's RESOLVED value, which
        # covers a default only while some censored label still falls
        # through to it. Once every censored label sets the setting
        # explicitly - which a tuned config naturally ends up doing - the
        # default is shadowed everywhere and changing it moves nothing in
        # the key, so a run with a new default silently reuses the old
        # render and reports it as the new result. Caught by
        # tests/test_censor_key_coverage.py on a real tuned config, where
        # all three censored labels pinned position_smoothing.
        'global_defaults': _global_defaults_identity(),
        'watermark':                bool( getattr( betaconfig, 'enable_betasuite_watermark', False ) ),
        'debug_overlay':            bool( getattr( betaconfig, 'debug_mode', 0 ) & 1 ),

        # Shot cuts feed tracking, not detection, so they change rendered
        # output for a fixed set of detections and belong here rather
        # than in the detection key. They have their own separate cache
        # key for the scan results, which is why their absence here went
        # unnoticed: lowering shot_cut_threshold correctly rescanned and
        # found more cuts, then reused a rendered file produced from the
        # old ones.
        'shot_cut_detection_enabled': betaconfig.shot_cut_detection_enabled,
        'shot_cut_threshold':         betaconfig.shot_cut_threshold,

        # Structure profiles override the per-label timing values above
        # AFTER they are resolved, so the 'labels' entry does not reflect
        # them. The whole profiles block is included rather than the
        # profile this run selects, because which one is selected depends
        # on the video and the key must describe the configuration, not
        # one file's outcome.
        'profiles':                  _profiles_identity( backend_name ),
        'default_style_min_dwell_seconds': getattr(
            betaconfig, 'default_style_min_dwell_seconds', 0.0 ),
        'default_profile_enabled':   bool( getattr( betaconfig, 'default_profile_enabled', True ) ),
        # Which profile is FORCED, if any. The whole profiles block above
        # covers what each profile does; this covers which one applies,
        # and --profile changes that without touching the block.
        'force_structure_profile':   getattr( betaconfig, 'force_structure_profile', None ),
        'profile_by_path_pattern':   getattr( betaconfig, 'profile_by_path_pattern', None ),
        'profile_by_source_dir':     getattr( betaconfig, 'profile_by_source_dir', None ),
    }
    # Merging bursts of cuts changes which cuts tracking stops at. Keyed
    # only while it is on, so adding the setting left every existing
    # render's key, and so every finished output, valid; any change to
    # it once on moves the key.
    import betautils_track as bu_track   # deferred: bu_track imports bu_config
    cut_bursts = bu_track.cut_burst_settings()
    if cut_bursts:
        identity['shot_cut_bursts'] = cut_bursts
    # Reverse mode: the whole block (frame style, trigger, fade, empty
    # frames, every window entry). Each window's RESOLVED settings are
    # already in 'labels', since get_parts_to_blur follows the windows
    # while reverse is on. Keyed only while it is on, for the same reason
    # as cut bursts: existing renders keep their names.
    reverse = bu_reverse.identity()
    if reverse is not None:
        identity['reverse'] = reverse
        if bu_reverse.person_windows_enabled():
            import betautils_person as bu_person   # deferred: keeps cv2 out of this import graph
            identity['person_model'] = bu_person.identity()
    # An unselected label can still suppress a selected box, trigger
    # reverse mode or cast a person vote. Its geometry changes those
    # decisions even though its look never appears in the output.
    evidence = _evidence_geometry( backend_name, per_label, identity['class_suppression'], reverse )
    if evidence:
        identity['evidence_geometry'] = evidence
    thresholds = bu_config.suppression_thresholds( identity['class_suppression'], backend_name )
    if thresholds:
        identity['suppression_thresholds'] = thresholds
    # A face gate can move another label's weighted padding. Expire
    # affected renders and paused chunks together, keeping raw detections.
    history = bu_track.face_style_history( backend_name, parts, identity['class_suppression'] )
    if history:
        identity['face_style_order'] = dict( version=1, **history )
    # Dict hashes sort keys, but the first matching promotion wins.
    promotions = identity['class_promotion']
    if isinstance( promotions, dict ) and len( promotions ) > 1:
        identity['promotion_order'] = list( promotions )
    # A feathered circle or ellipse is drawn differently since the mask
    # fix (see betautils_censor._alpha_for), with no config change to show
    # for it, so a render made before it would be reused as current. Keyed
    # only while a style that the fix touches is in use, so every config
    # without one keeps its key and its finished output.
    if censor_uses_feathered_shape( per_label ):
        identity['feathered_shape_mask'] = 2
    # The watermark and the debug overlay are drawn differently since the
    # clean-room rewrite of their drawing, with no config change to show
    # for it, so a render or a paused job's chunks made before it would be
    # reused or mixed with new ones. Keyed only while either is on, so
    # every other config keeps its key and its finished output.
    if identity['watermark'] or identity['debug_overlay']:
        identity['overlay_layout'] = 2
    if identity['debug_overlay']:
        # Earlier diagnostic renders and chunks used synthetic tuning
        # even though 'labels' already recorded the configured values.
        identity['debug_resolved_tuning'] = 1
    return identity


def _evidence_geometry( backend, rendered, suppression, reverse ):
    labels = set( rendered )
    if reverse:
        labels.update( reverse['trigger']['resolved_labels'] )
        people = reverse['person_windows']
        if people['enabled']:
            # ConfigStore also computes keys for invalid drafts. Leave
            # malformed values to the registry's setting diagnostics.
            for key in ( 'male_labels', 'female_labels' ):
                if isinstance( people[key], ( list, tuple ) ):
                    labels.update( item for item in people[key] if isinstance( item, str ) )
    # Suppression compares the original candidates in one pass. A
    # suppressor of a suppressor cannot restore a suppressed detection.
    if isinstance( suppression, dict ):
        for label in tuple( labels ):
            rules = suppression.get( label, [] )
            for rule in rules if isinstance( rules, list ) else [ rules ]:
                if isinstance( rule, dict ) and isinstance( rule.get( 'suppressed_by' ), str ):
                    labels.add( rule['suppressed_by'] )
    evidence = {}
    for label in labels.difference( rendered ):
        overrides = bu_detector.get_item_overrides( label, backend )
        # The global defaults are already keyed separately.
        geometry = { key: overrides[key] for key in bu_settings.GEOMETRY_FIELDS if key in overrides }
        if geometry:
            evidence[label] = geometry
    return evidence


def _defaults_keyed_once_changed():
    """
    { name: the value the code used before betaconfig.py listed it }.

    These were read with a code fallback, then listed in betaconfig.py at
    that same value so they can be overridden. Every default_* name is
    keyed, so listing them moved the censor key and would have
    re-rendered every finished output with nothing about it changed. Each
    is keyed only once it differs from that value.
    """
    import betautils_track as bu_track   # deferred: bu_track imports bu_config
    return { 'default_confirm_score': None,
             'default_size_smoothing': None,
             'default_geometry_action': bu_track.DEFAULT_GEOMETRY_ACTION }


def _global_defaults_identity():
    """Every default_* setting in betaconfig, as censor_identity keys it."""
    unchanged = _defaults_keyed_once_changed()
    keyed = {}
    for name in sorted( dir( betaconfig ) ):
        if not name.startswith( 'default_' ) or callable( getattr( betaconfig, name ) ):
            continue
        value = getattr( betaconfig, name )
        if name in unchanged and value == unchanged[name]:
            continue
        keyed[name] = value
    return keyed


def censor_uses_feathered_shape( per_label ):
    """
    Whether any blur or pixel style in these resolved label settings is a
    circle or ellipse with a feather, the one case the feather mask fix
    changed. Bars and stickers are not: a bar is a box, and a sticker's
    feather softens its own silhouette.

    Args:
        per_label: {label: resolved settings}, as get_label_settings returns.
    """
    import betautils_censor as bu_censor   # deferred: keeps cv2 out of this import graph
    for settings in per_label.values():
        styles = settings.get( 'censor_style' )
        if isinstance( styles, dict ):
            styles = [ styles ]
        for style in styles or ():
            if style.get( 'type' ) not in ( 'blur', 'pixel' ) or not style.get( 'feather' ):
                continue
            shape = bu_censor.resolve_censor_shape( style, settings.get( 'censor_shape', 'box' ) )
            if shape in ( 'circle', 'ellipse' ):
                return True
    return False


def censor_key( backend_name=None, catalog_profile=None ):
    """Video key for callers with a pin or global settings but no source path."""
    if catalog_profile is None:
        declared = bu_detector.declared_profile_selection( backend_name=backend_name )
        catalog_profile = declared[0] if declared is not None else None
    return video_censor_key( catalog_profile, backend_name )


def video_censor_identity( backend_name=None ):
    """Video settings shared by automatic selection and every declared choice."""
    identity = censor_identity( backend_name )
    # A draft has no source. At runtime the winning declaration alone
    # captures the effect of reordering otherwise identical patterns.
    identity.pop( 'path_pattern_order', None )
    if identity['shot_cut_detection_enabled']:
        # Detection can use a profile rate even when the scan rate changes.
        identity['shot_cut_fps'] = float( betaconfig.video_censor_fps )
    return identity


def _video_selection( identity, declared_profile ):
    # An automatic choice is determined by the keyed source, slice, scan
    # and profile rules. Keep it predictable before a single-rate scan.
    if declared_profile is None:
        return identity
    # A copy may have a different winning rule even with identical bytes
    # and settings. Once resolved, losing rules cannot change this render.
    selected = dict( identity, declared_profile=declared_profile )
    del selected['force_structure_profile'], selected['profile_by_path_pattern'], selected['profile_by_source_dir']
    selected.pop( 'profile_ties', None )
    selected.pop( 'default_profile_enabled' )
    selected['profiles'] = identity['profiles']['variants'][declared_profile]
    return selected


def video_censor_key( declared_profile=None, backend_name=None ):
    """Render and resume key for one profile selection."""
    identity = _video_selection( video_censor_identity( backend_name ), declared_profile )
    return _keyed( 'censor', identity, betaconst.censor_key_len )


def video_censor_keys( backend_name=None ):
    """Freeze all possible video look keys for an estimate without writing manifests."""
    identity = video_censor_identity( backend_name )
    variants = ( identity['profiles'] or {} ).get( 'variants' ) or {}
    return { name: bu_hash.dictionary_hash( _video_selection( identity, name ), betaconst.censor_key_len )
             for name in ( None, *variants ) }


def photo_censor_key( backend_name=None ):
    """Exclude outputs made before photos used the video filters, keeping raw caches and video keys."""
    identity = _censor_settings( backend_name )
    identity['photo_frame_filters'] = 1
    return _keyed( 'censor', identity, betaconst.censor_key_len )


def get_censor_hash():
    """
    Backwards-compatible alias for censor_key().

    Pre-2.1 this lived in betautils_hash and covered a deliberately
    narrow slice of settings. It now covers everything that changes
    rendered output; the name is kept so older tooling keeps resolving.
    """
    return censor_key()


# ---------------------------------------------------------------------------
# Encode identity / key
# ---------------------------------------------------------------------------

def encode_identity( preview_mode_enabled=None ):
    """
    Everything that changes the compression of the finished video.

    Separate from the censor key on purpose: re-encoding at a different
    preset produces different bytes but identical censoring, so it gets
    its own short key rather than invalidating detection or render work.
    """
    if preview_mode_enabled is None:
        preview_mode_enabled = betaconfig.preview_mode_enabled
    preset = ( betaconfig.preview_encode_preset
               if preview_mode_enabled
               else getattr( betaconfig, 'encode_preset', 'fast' ) )
    return {
        'codec':     getattr( betaconfig, 'encode_video_codec', 'libx264' ),
        'crf':       getattr( betaconfig, 'encode_crf', 17 ),
        'preset':    preset,
        'container': getattr( betaconfig, 'render_chunk_container', 'mkv' ),
    }


def encode_key( preview_mode_enabled=None ):
    """Short key for encode_identity()."""
    identity = encode_identity( preview_mode_enabled )
    return _keyed( 'encode', identity, betaconst.encode_key_len )


# ---------------------------------------------------------------------------
# Cache paths
# ---------------------------------------------------------------------------

def box_hash_path_for( file_hash, size, fps, min_prob, backend_name,
                       preview_suffix='', det_key=None ):
    """
    Detection cache path for one (file, size, fps, backend, settings).

    backend_name is a required positional arg and is never silently read
    from the current config, so a caller can always pin exactly which
    backend's cache it means - that was the bug in one of the old
    duplicate copies.

    size / fps / min_prob stay spelled out in the filename even though
    det_key also covers them, because humans and glob-based discovery
    both read them directly.

    Args:
        file_hash: Content hash of the source video.
        size: A picture_sizes entry.
        fps: betaconfig.video_censor_fps for the run that produced it.
        min_prob: global_min_prob for that run.
        backend_name: Detector backend that produced it.
        preview_suffix: From preview_cache_suffix(); '' for a real run.
        det_key: Detection key. None resolves it from the CURRENT config
            for backend_name, which is what every in-run caller wants.

    Returns:
        The cache path.
    """
    if det_key is None:
        det_key = detection_key( backend_name, size, fps, min_prob )
    return os.path.join( VID_HASH_DIR, '%s-%s-%s-%d-%g-%.3f-d%s%s.gz'%(
        file_hash, backend_name, betaconst.picture_saved_box_version,
        size, fps, min_prob, det_key, preview_suffix ) )


def person_cache_path_for( file_hash, fps, backend_name, person_identity, preview_suffix='' ):
    """
    Person-mask cache path for one (file, sample rate, person model).

    Beside the detection caches, keyed separately: the person pass and
    detection are independent, so retuning either leaves the other's
    cache valid.
    """
    # The wider key keeps both masks and checkpoints out of the old namespace.
    # Even a rate formerly spelled "10" could have held masks from 10.00004.
    key = _keyed( 'person', person_identity, betaconst.person_cache_key_len )
    rate = repr( fps ).removesuffix( '.0' )
    return os.path.join( VID_HASH_DIR, '%s-person-%s-%s-p%s%s.npz'%(
        file_hash, backend_name, rate, key, preview_suffix ) )


def pic_hash_path_for( image_hash, size, min_prob, backend_name, det_key=None ):
    """
    Still-image sibling of box_hash_path_for.

    No fps and no preview suffix: a still has neither a frame rate nor a
    slice.
    """
    if det_key is None:
        det_key = detection_key( backend_name, size, None, min_prob )
    return os.path.join( PIC_HASH_DIR, '%s-%s-%s-%d-%.3f-d%s.gz'%(
        image_hash, backend_name, betaconst.picture_saved_box_version,
        size, min_prob, det_key ) )


def shot_cut_path_for( file_hash, fps, threshold, preview_suffix='',
                       preview_max_seconds=None, *, preview_offset_seconds=None ):
    """
    Shot-cut cache path.

    Shot cuts depend on the sampling cadence and the Bhattacharyya
    threshold only, never on picture_sizes / global_min_prob / backend,
    so this is its own cache rather than folded into the detection one.

    The numbers round-trip at full precision. The preview suffix is kept
    for replay lookup. A caller with only a suffix can use the offset
    recorded there. Archived suffixes may carry rounded values.
    """
    fps = _shot_cut_number( fps, 'sample_fps', positive=True )
    prefix = _shot_cut_prefix( file_hash, fps, threshold )
    if preview_offset_seconds is None:
        preview = parse_preview_suffix( preview_suffix )
        preview_offset_seconds = preview['offset_seconds'] if preview is not None else 0.0
    offset = _shot_cut_number( preview_offset_seconds, 'preview_offset_seconds' )
    bound = ( '' if preview_max_seconds is None else
              f"-max{_shot_cut_number( preview_max_seconds, 'preview_max_seconds' )!r}s" )
    return f'{prefix}at{offset!r}{bound}{preview_suffix}.gz'


def _shot_cut_number( value, name, *, positive=False, upper=math.inf ):
    try:
        number = float( value ) if type( value ) in ( int, float ) else math.nan
    except OverflowError:
        number = math.inf
    if not math.isfinite( number ) or number < 0 or number > upper or ( positive and number == 0 ):
        minimum = '(0' if positive else '[0'
        maximum = 'infinity)' if math.isinf( upper ) else f'{upper}]'
        raise ValueError( f'{name}={value!r} must be a finite number in {minimum}, {maximum}' )
    return number or 0.0  # Signed zero makes the same cut decision.


_SHOT_CUT_VERSION = 2
_SHOT_CUT_MARKER = f'sc{_SHOT_CUT_VERSION}'


def _shot_cut_prefix( file_hash, fps, threshold ):
    prefix = os.path.join( betaconst.shot_cut_dir, f'{file_hash}-{_SHOT_CUT_MARKER}-' )
    if fps is None:
        return prefix
    return ( f"{prefix}{_shot_cut_number( fps, 'sample_fps', positive=True )!r}"
             f"-t{_shot_cut_number( threshold, 'shot_cut_threshold', upper=1 )!r}-" )


_SHOT_CUT_TAIL = (
    rf'(?:-max(?P<max>{_FILENAME_NUMBER})s)?'
    rf'(?P<preview>{_PREVIEW_PATTERN})?\.gz' )
_SHOT_CUT_NAME = re.compile(
    rf'(?P<hash>[0-9a-f]+)-{_SHOT_CUT_MARKER}-(?P<fps>{_FILENAME_NUMBER})-t(?P<threshold>{_FILENAME_NUMBER})'
    rf'-at(?P<scan_offset>{_FILENAME_NUMBER})' + _SHOT_CUT_TAIL )
_LEGACY_SHOT_CUT_NAME = re.compile(
    rf'(?P<hash>[0-9a-f]+)-(?P<fps>{_FILENAME_NUMBER})-(?P<threshold>[0-9]+\.[0-9]{{3}})'
    + _SHOT_CUT_TAIL )


def parse_shot_cut_path( path ):
    """
    Inspect a current or archived shot-cut filename.

    In version 1 the threshold and offset describe the rounded values
    printed in the name. Only version 2 establishes exact provenance
    for automatic lookup. Invalid or foreign filenames return None.
    """
    base = os.path.basename( path )
    match = _SHOT_CUT_NAME.fullmatch( base )
    legacy = match is None
    if legacy:
        match = _LEGACY_SHOT_CUT_NAME.fullmatch( base )
    if not match:
        return None
    fields = match.groupdict()
    if fields['preview'] and parse_preview_suffix( fields['preview'] ) is None:
        return None
    try:
        fps = _shot_cut_number( float( fields['fps'] ), 'sample_fps', positive=True )
        threshold = _shot_cut_number( float( fields['threshold'] ), 'shot_cut_threshold', upper=1 )
        offset = _shot_cut_number( float( fields.get( 'scan_offset' ) or fields['offset'] or 0 ),
                                   'preview_offset_seconds' )
        bound = ( None if fields['max'] is None else
                  _shot_cut_number( float( fields['max'] ), 'preview_max_seconds' ) )
    except ValueError:
        return None
    return {
        'file_hash': fields['hash'],
        'fps': fps,
        'threshold': threshold,
        'max_seconds': bound,
        'preview_suffix': fields['preview'] or '',
        'offset_seconds': offset,
        'version': 1 if legacy else _SHOT_CUT_VERSION,
    }


def discover_shot_cut_caches( threshold, *, file_hash=None, fps=None ):
    """Current scans at an exact threshold, newest first, optionally limited by hash and cadence."""
    threshold = _shot_cut_number( threshold, 'shot_cut_threshold', upper=1 )
    if file_hash is None:
        directory = glob.escape( betaconst.shot_cut_dir )
        pattern = os.path.join( directory, f'*-{_SHOT_CUT_MARKER}-*.gz' )
    else:
        pattern = glob.escape( _shot_cut_prefix( file_hash, fps, threshold ) ) + '*.gz'
    found = []
    for path in glob.glob( pattern ):
        parsed = parse_shot_cut_path( path )
        if not parsed or parsed['version'] != _SHOT_CUT_VERSION or parsed['threshold'] != threshold:
            continue
        if file_hash is not None and parsed['file_hash'] != file_hash:
            continue
        if fps is not None and parsed['fps'] != fps:
            continue
        try:
            info = os.stat( path )
        except OSError:
            continue  # The entry may have disappeared since discovery.
        if stat.S_ISREG( info.st_mode ):
            found.append( ( -info.st_mtime_ns, path, parsed ) )
    found.sort( key=lambda item: item[ :2 ] )
    return [ ( path, parsed ) for _, path, parsed in found ]


def shot_cut_caches_for( file_hash, fps, threshold ):
    """
    Every shot-cut cache on disk for one video at one cadence, best first.

    Best means a whole-file scan, then previews newest first. A whole
    file is the only window that can say what the file IS; a 20-second
    slice from the start mostly measures the intro.

    fps None takes a scan at any cadence, newest first within each
    group: a replay of a run made before the configured rate changed
    needs the cuts that run scanned.

    Returns:
        A list of (path, parsed) pairs, parsed as parse_shot_cut_path.
    """
    found = discover_shot_cut_caches( threshold, file_hash=file_hash, fps=fps )
    found.sort( key=lambda item: item[1]['max_seconds'] is not None or item[1]['offset_seconds'] != 0 )
    return found


def transcode_path_for( file_hash ):
    """
    Cache path for a system-ffmpeg transcode fallback (see betatv.py).

    Kept rather than deleted after use, same "disk is cheaper than
    compute" principle as the detection caches. There is no automatic
    eviction; clear the directory by hand if it grows.
    """
    os.makedirs( betaconst.transcode_cache_dir, exist_ok=True )
    return os.path.join( betaconst.transcode_cache_dir, '%s.mp4'%(file_hash) )


_LOOK_PREVIEW_NAME = re.compile( r'^[0-9a-f]{64}\.png$' )


def look_preview_path( key, cache_dir=None ):
    """
    Cache path of one look preview (betautils_preview), named by its
    sha256 key. Kept under a size cap there, oldest first.
    """
    folder = cache_dir or betaconst.look_preview_dir
    os.makedirs( folder, exist_ok=True )
    return os.path.join( folder, '%s.png'%( key, ) )


def is_look_preview_name( name ):
    """Whether a file name is one look_preview_path makes."""
    return bool( _LOOK_PREVIEW_NAME.match( name ) )


# ---------------------------------------------------------------------------
# Output paths
# ---------------------------------------------------------------------------

def output_mode_marker():
    """
    '-reverse' for a reverse-mode render, '' otherwise. The censor key
    already keeps the two apart; this is so a person can tell them apart
    in a directory listing.
    """
    return '-reverse' if bu_reverse.enabled() else ''


def video_output_basename( stem, file_hash, sizes, fps, det_key, cen_key,
                           enc_key, preview_suffix='', output_label='', mode_marker='' ):
    """
    Build the identifying stem of a censored video's filename.

    Format:
        <stem>-<file_hash>-<sizes>-<fps>-d<det>-c<cen>-e<enc><preview><mode><label>

    <mode> is output_mode_marker(): '-reverse' for reverse mode.

    Reading one of these tells you: which source file (hash), at what
    detection sizes and sample rate, under which detection settings
    (d), which censor/tracking settings (c), and which encode settings
    (e). Every one of those is a genuine input to the bytes on disk, so
    two runs that differ in any of them can never collide.

    output_label is a human-readable tail for a sweep that renders one
    source many times, e.g. '-gaussian-s120'. It is COSMETIC: the keys
    above already guarantee uniqueness, and the label exists only so a
    directory of sweep output can be read without decoding hex. It is
    appended to the OUTPUT name only and never reaches a cache path, so
    two labelled runs that differ in nothing else still share their
    cached detections.

    Labels are sanitised rather than trusted, because they end up in a
    filename: anything outside [A-Za-z0-9._-] becomes '-'.
    """
    sizes_text = "+".join( str( size ) for size in sizes )
    base = '%s-%s-%s-%g-d%s-c%s-e%s%s%s'%(
        stem, file_hash, sizes_text, fps, det_key, cen_key, enc_key, preview_suffix, mode_marker )
    return base + sanitise_output_label( output_label )


_VIDEO_OUTPUT_NAME = re.compile(
    r'^(?P<stem>.*)-(?P<hash>[0-9a-f]{16})-(?P<sizes>[0-9]+(?:\+[0-9]+)*)-(?P<fps>[0-9.e+-]+?)'
    r'-d(?P<detection_key>[0-9a-f]+)-c(?P<censor_key>[0-9a-f]+)-e(?P<encode_key>[0-9a-f]+)(?P<tail>.*)$' )


def parse_video_output_basename( base ):
    """
    The fields video_output_basename put into a name, or None.

    `base` is a final output's file name without its '.mp4'. Returns a
    dict with stem, hash, sizes (list of ints), fps (text, as %g wrote
    it), the three keys, preview (True for a preview slice) and tail
    (preview, mode and label, as written). The rightmost hash-shaped
    field is the source hash, so a stem that itself looks like a name
    still parses. Used by the catalog to say which outputs a source has.
    """
    match = _VIDEO_OUTPUT_NAME.match( base )
    if match is None:
        return None
    fields = match.groupdict()
    fields['sizes'] = [ int( size ) for size in fields['sizes'].split( '+' ) ]
    fields['preview'] = fields['tail'].startswith( '-preview' )
    return fields


def sanitise_output_label( label ):
    """
    A filename-safe form of a cosmetic output label, or '' for none.

    Kept next to the basename builder rather than in the caller so every
    entry point that accepts a label agrees on what one may contain.
    """
    if not label:
        return ''
    cleaned = ''.join( character if ( character.isalnum() or character in '._-' )
                       else '-' for character in str( label ) )
    cleaned = cleaned.strip( '-' )
    if not cleaned:
        return ''
    return '-' + cleaned


def video_output_paths( censored_folder, stem, file_hash, sizes, fps,
                        det_key, cen_key, enc_key, preview_suffix='',
                        chunk_container='mkv', output_label='', mode_marker='' ):
    """
    Final and intermediate paths for one censored video.

    Returns:
        A (final_mp4, intermediate_video) pair. The intermediate holds
        the already-censored, already-H.264 video with no audio; the
        final adds the source audio by stream copy. Both live in
        censored_folder.
    """
    base = video_output_basename( stem, file_hash, sizes, fps, det_key,
                                  cen_key, enc_key, preview_suffix, output_label, mode_marker )
    if preview_suffix:
        # Keep the exact slice in the name even when a long source stem would
        # push the chunk metadata's atomic write past a 255-byte component.
        reserve = len( os.fsencode( f'.video.part0000.{chunk_container}.meta.json.tmp' ) )
        if len( os.fsencode( base ) ) + reserve > 255:
            tail = base[len( stem ):]
            stem_key = '-' + bu_hash.dictionary_hash( stem, 16 )
            budget = 255 - reserve - len( os.fsencode( stem_key + tail ) )
            if budget >= 0:
                while len( os.fsencode( stem ) ) > budget:
                    stem = stem[:-1]
                base = stem + stem_key + tail
    final_path = os.path.join( censored_folder, base + '.mp4' )
    intermediate_path = os.path.join( censored_folder, base + '.video.' + chunk_container )
    return final_path, intermediate_path


def picture_output_path( censored_folder, stem, suffix, image_hash, sizes,
                         det_key, cen_key, mode_marker='' ):
    """
    Output path for one censored still image (betastare.py).

    No encode key: a still is written by cv2.imwrite with no configurable
    codec settings.
    """
    sizes_text = "+".join( str( size ) for size in sizes )
    return os.path.join( censored_folder, '%s-%s-%s-d%s-c%s%s%s'%(
        stem, image_hash, sizes_text, det_key, cen_key, mode_marker, suffix ) )


_PICTURE_OUTPUT_NAME = re.compile(
    r'^(?P<stem>.*)-(?P<hash>[0-9a-f]{16})-(?P<sizes>[0-9]+(?:\+[0-9]+)*)'
    r'-d(?P<detection_key>[0-9a-f]+)-c(?P<censor_key>[0-9a-f]+)(?P<tail>.*)$' )


def parse_picture_output_basename( base ):
    """
    The fields picture_output_path put into a name, or None.

    `base` is the output's file name without its extension. Returns a
    dict with stem, hash (the decoded pixels' hash, not the file's),
    sizes (list of ints), the detection and censor keys, encode_key None,
    preview False and tail (the mode marker, as written).
    """
    match = _PICTURE_OUTPUT_NAME.match( base )
    if match is None:
        return None
    fields = match.groupdict()
    fields['sizes'] = [ int( size ) for size in fields['sizes'].split( '+' ) ]
    fields['encode_key'] = None
    fields['preview'] = False
    return fields


def chunk_path_for( intermediate_path, chunk_index ):
    """Path for render chunk `chunk_index` of intermediate_path."""
    base, ext = os.path.splitext( intermediate_path )
    return '%s.part%04d%s'%(base, chunk_index, ext)


def partial_outputs( final_path ):
    """
    Every file an unfinished render of final_path can leave beside it:
    render chunks and their metadata and temps, the intermediate, its
    concat list and temp, and the final's temp: base.video.* and
    base.tmp.<ext>, where base is the final's name, carrying the source
    hash and the three cache keys. A complete final is not listed.
    """
    import glob
    base, _ext = os.path.splitext( final_path )
    # Only the shapes a render writes (video_output_paths, chunk_path_for,
    # temp_sibling), not base + '.*': an output label may start with '.',
    # which would make a labelled final of the same source match.
    found = set( glob.glob( glob.escape( base ) + '.video.*' ) )
    found.add( temp_sibling( final_path ) )
    return sorted( path for path in found if os.path.exists( path ) )


def temp_sibling( path ):
    """
    A '.tmp'-marked sibling of path that keeps path's extension.

    The marker goes BEFORE the extension, not after: ffmpeg picks its
    muxer from the extension, and a name ending '.mkv.tmp' makes it fail
    to pick one at all.
    """
    base, ext = os.path.splitext( path )
    return '%s.tmp%s'%(base, ext)


# ---------------------------------------------------------------------------
# Cache discovery
# ---------------------------------------------------------------------------

def cache_name_stem( backend_name, size, fps, min_prob ):
    """
    The fixed middle of a detection cache filename, between the source
    file_hash and the detection key.

    Every discovery glob and every parse below is built from this one
    string, so a change to the filename format cannot leave a matcher
    behind. One of the real bugs this module exists to prevent was
    exactly that: a glob that had not been updated when the backend name
    joined the name.

    Returns:
        A string beginning and ending with '-'.
    """
    return '-%s-%s-%d-%g-%.3f-d'%(
        backend_name, betaconst.picture_saved_box_version, size, fps, min_prob )


def parse_cache_name( filename, backend_name, size, fps, min_prob ):
    """
    Pull a detection cache filename apart.

    Args:
        filename: A basename, with or without directories stripped.
        backend_name, size, fps, min_prob: What it should belong to.

    Returns:
        A (file_hash, detection_key, preview_suffix) tuple, or None when
        the name does not belong to this (backend, size, fps, min_prob).

    Note:
        The stem is located rather than merely tested for containment,
        so a file_hash that happens to contain the stem as a substring
        cannot cause a misparse.
    """
    name = os.path.basename( filename )
    if not name.endswith( '.gz' ):
        return None
    stem = cache_name_stem( backend_name, size, fps, min_prob )
    index = name.find( stem )
    if index <= 0:
        return None
    file_hash = name[:index]
    remainder = name[ index + len( stem ) : -len( '.gz' ) ]
    if not remainder:
        return None
    if '-' in remainder:
        detection_key, preview_suffix = remainder.split( '-', 1 )
        preview_suffix = '-' + preview_suffix
        if not preview_suffix.startswith( '-preview' ):
            return None
    else:
        detection_key, preview_suffix = remainder, ''
    if not detection_key:
        return None
    return file_hash, detection_key, preview_suffix


def _cache_glob( backend_name, size, fps, min_prob ):
    """Glob matching every detection cache for these parameters, any key."""
    return os.path.join( VID_HASH_DIR,
                         '*' + cache_name_stem( backend_name, size, fps, min_prob ) + '*.gz' )


def _file_hash_from_cache_path( path ):
    """
    Recover the source file_hash from a detection cache filename.

    Everything before the first '-'. Only unambiguous because the
    backend name is in the name; matching a looser pattern can return a
    filename whose leading segment is not a hash at all, which is
    precisely the bug this module was created to fix.
    """
    return os.path.basename( path ).split( '-', 1 )[0]


class CachedConfiguration:
    """
    One model setup that actually produced detections on this disk.

    A "configuration" is the unit every analysis tool should reason
    about: one backend, at one detection size, under one detection key.
    Two variants of the same backend (nudenet_v3 at 320n and at 640m)
    are two configurations and must never be pooled, because their
    detections come from different weights.

    Attributes:
        backend_name: The backend that wrote these caches.
        size: The detection size.
        detection_key: The short key covering every setting that
            changes raw detections, variant included.
        variant: The model variant name when the run-key manifest for
            this key is still on disk, otherwise None. Filenames carry
            the size but not the variant, so this is recovered rather
            than parsed.
        identity: The full detection identity dict from that manifest,
            or {} when it could not be read.
        preview_suffix: '' for a real run, or the preview suffix these
            caches were written under.
        file_hashes: The source videos covered.
    """

    __slots__ = ( 'backend_name', 'picture_sizes', 'detection_key', 'variant',
                  'identity', 'preview_suffix', 'file_hashes', 'detection_keys',
                  'sample_rates' )

    def __init__( self, backend_name, picture_sizes, detection_key=None, variant=None,
                  identity=None, preview_suffix='', file_hashes=(), detection_keys=None,
                  sample_rates=() ):
        self.backend_name = backend_name
        self.picture_sizes = list( picture_sizes )
        self.detection_key = detection_key
        self.variant = variant
        self.identity = identity or {}
        self.preview_suffix = preview_suffix
        self.file_hashes = sorted( file_hashes )
        # Every detection key and sample rate this configuration covers.
        # One run can hold several: a profile samples at its own rate,
        # and changing a detection setting starts a new key.
        if detection_keys is None:
            detection_keys = [ detection_key ] if detection_key else []
        self.detection_keys = sorted( detection_keys )
        self.sample_rates = sorted( sample_rates )

    @property
    def size( self ):
        """The first (usually only) detection size."""
        return self.picture_sizes[0] if self.picture_sizes else 0

    @property
    def label( self ):
        """
        A short human label, e.g. 'nudenet_v3/640m @640'.

        The variant is included when known because "nudenet_v3" alone is
        ambiguous the moment a second variant has been run, and an
        ambiguous label on a comparison table is how two models' numbers
        get read as one model's.
        """
        parts = self.backend_name
        if self.variant:
            parts += '/' + self.variant
        parts += ' @%s'%( self.picture_sizes[0] if len( self.picture_sizes ) == 1
                          else '+'.join( str(s) for s in self.picture_sizes ) )
        if self.preview_suffix:
            parts += ' [PREVIEW]'
        return parts

    @property
    def sort_key( self ):
        return ( self.backend_name, self.picture_sizes, self.variant or '', self.preview_suffix )

    def __repr__( self ):
        return '<CachedConfiguration %s key=%s videos=%d>'%(
            self.label, self.detection_key, len( self.file_hashes ) )


def _identity_for_detection_key( detection_key ):
    """
    The recorded identity behind a detection key, or {}.

    betautils_cache_paths writes one of these per key the first time it
    is used (see record_run_key), precisely so a filename can be decoded
    later. Reading it back is how a tool learns which model VARIANT
    produced a cache, since the filename carries only the size.
    """
    path = os.path.join( betaconst.run_key_dir, 'detection-%s.json'%(detection_key) )
    try:
        payload = bu_hash.read_json_plain( path )
    except Exception:
        return {}
    if not isinstance( payload, dict ):
        return {}
    identity = payload.get( 'identity' )
    return identity if isinstance( identity, dict ) else {}


def _variant_from_identity( identity ):
    """Pull the model variant out of a detection identity, if it names one."""
    tunables = identity.get( 'backend_tunables' )
    if not isinstance( tunables, dict ):
        return None
    for key in ( 'model_variant', 'variant' ):
        value = tunables.get( key )
        if isinstance( value, str ) and value:
            return value
    return None


def discover_cached_configurations( fps=None, min_prob=None, include_preview=False,
                                    backend_names=None ):
    """
    Every model configuration that has actually written detections here.

    This is the answer to "which models and variants should I analyse?"
    and it is deliberately derived from DISK rather than from config.
    Asking betaconfig gives you the one configuration that happens to be
    selected right now, which is how an overnight run of three
    configurations got analysed as one: the 640m caches were sitting on
    disk, complete, and every tool looked past them because config said
    320n. Disk cannot forget a run that happened.

    Analogy: config is today's shopping list; the cache directory is the
    pantry. To find out what you have, look in the pantry.

    Grouping is by (backend, size, detection_key). Two entries with the
    same backend and different sizes are different variants or different
    settings, and are never merged. A backend genuinely configured with
    several sizes at once is the one case this splits where a caller may
    want them combined - pass explicit sizes to discover_full_run_videos
    for that, which every tool still exposes as --picture-sizes.

    Args:
        fps: Sample rate to match. Defaults to betaconfig.video_censor_fps.
        min_prob: Confidence floor to match. Defaults to the configured one.
        include_preview: Include preview-slice caches as their own
            configurations. Off by default: preview totals describe a
            few seconds and do not belong beside a real run's.
        backend_names: Restrict to these backends. Defaults to every
            registered one.

    Returns:
        A list of CachedConfiguration, sorted by backend then size.
    """
    if fps is None:
        fps = getattr( betaconfig, 'video_censor_fps', None )
    if min_prob is None:
        min_prob = bu_detector.global_min_prob()
    names = backend_names or bu_detector.registered_backend_names()

    # {(backend, size, key, preview): set(file_hash)}
    found = {}
    for path in glob.glob( os.path.join( VID_HASH_DIR, '*.gz' ) ):
        name = os.path.basename( path )
        for backend_name in names:
            size = _size_in_cache_name( name, backend_name, fps, min_prob )
            if size is None:
                continue
            parsed = parse_cache_name( name, backend_name, size, fps, min_prob )
            if not parsed:
                continue
            file_hash, detection_key, preview_suffix = parsed
            if preview_suffix and not include_preview:
                continue
            bucket = ( backend_name, size, detection_key, preview_suffix )
            found.setdefault( bucket, set() ).add( file_hash )
            break

    configurations = []
    for ( backend_name, size, detection_key, preview_suffix ), hashes in found.items():
        identity = _identity_for_detection_key( detection_key )
        configurations.append( CachedConfiguration(
            backend_name=backend_name,
            picture_sizes=[ size ],
            detection_key=detection_key,
            variant=_variant_from_identity( identity ),
            identity=identity,
            preview_suffix=preview_suffix,
            file_hashes=hashes,
            sample_rates=[ float( fps ) ] if fps is not None else () ) )

    configurations.sort( key=lambda config: config.sort_key )
    return configurations


# The preview_suffix of a configuration that groups every preview slice.
PREVIEW_ANY = '-preview*'


def all_detection_caches( backend_names=None, min_prob=None, include_preview=False ):
    """
    [(parsed, path)] for every detection cache of these backends, any rate.

    parsed is parse_any_cache_name's dict. Only caches at min_prob
    (default: the configured global_min_prob) are listed, since a
    different floor is a different set of raw detections.
    """
    if min_prob is None:
        min_prob = bu_detector.global_min_prob()
    names = set( backend_names or bu_detector.registered_backend_names() )
    found = []
    for path in glob.glob( os.path.join( VID_HASH_DIR, '*.gz' ) ):
        parsed = parse_any_cache_name( path )
        if not parsed or parsed['backend'] not in names:
            continue
        if parsed['box_version'] != betaconst.picture_saved_box_version:
            continue
        if abs( parsed['min_prob'] - float( min_prob ) ) > 5e-4:
            continue
        if parsed['preview_suffix'] and not include_preview:
            continue
        found.append( ( parsed, path ) )
    return found


def sample_rates_on_disk( backend_names=None, min_prob=None, include_preview=False ):
    """Every sample rate these backends have detection caches at, sorted."""
    return sorted( set( parsed['fps'] for parsed, _path in all_detection_caches(
        backend_names, min_prob, include_preview ) ) )


def merge_configurations( configurations ):
    """
    One configuration per model setup, however many rates and keys it ran at.

    discover_cached_configurations reports one entry per (rate, detection
    key). A single real run can hold several of those: a profile samples
    at its own rate (quick_cut at 18 while the rest sample at 9), and
    changing a detection setting between batches starts a new key. Read
    per rate, a tool saw only the files detected at the configured rate
    and skipped the rest, and once the configured rate moved it skipped
    the whole library.

    Entries merge when backend, sizes and model variant match. Without a
    recorded variant two keys cannot be told apart, so those stay
    separate rather than risk pooling two models. Every preview slice of
    one setup becomes one preview configuration (PREVIEW_ANY), never one
    per slice.
    """
    groups = {}
    order = []
    for config in configurations:
        variant = getattr( config, 'variant', None )
        identity_part = ( 'variant', variant ) if variant else (
            'key', getattr( config, 'detection_key', None ) )
        group = ( config.backend_name, tuple( config.picture_sizes ), identity_part,
                  bool( getattr( config, 'preview_suffix', '' ) ) )
        if group not in groups:
            groups[group] = []
            order.append( group )
        groups[group].append( config )
    merged = []
    for group in order:
        members = groups[group]
        first = members[0]
        if len( members ) == 1:
            # Nothing to merge: hand back what discovery found, unchanged.
            merged.append( first )
            continue
        keys = sorted( set( key for member in members for key in member.detection_keys ) )
        suffixes = set( member.preview_suffix for member in members )
        if not group[3]:
            suffix = ''
        elif len( suffixes ) == 1:
            suffix = suffixes.pop()
        else:
            suffix = PREVIEW_ANY
        hashes = set()
        rates = set()
        for member in members:
            hashes.update( member.file_hashes )
            rates.update( member.sample_rates )
        merged.append( CachedConfiguration(
            backend_name=first.backend_name,
            picture_sizes=first.picture_sizes,
            detection_key=keys[0] if len( keys ) == 1 else None,
            variant=first.variant,
            identity=first.identity,
            preview_suffix=suffix,
            file_hashes=hashes,
            detection_keys=keys,
            sample_rates=rates ) )
    merged.sort( key=lambda config: ( config.backend_name, list( config.picture_sizes ),
                                      getattr( config, 'variant', None ) or '',
                                      getattr( config, 'preview_suffix', '' ) ) )
    return merged


def cache_paths_for_configuration( configuration, fps, min_prob ):
    """
    {file_hash: [cache_path per size]} for exactly one CachedConfiguration.

    Only that configuration's videos, detection key and preview suffix,
    and only videos with a cache at every one of its sizes.
    discover_full_run_videos answers a different question (the best
    cache per video for a backend), which is why a preview configuration
    read through it got the real caches instead of its own.
    """
    wanted = set( configuration.file_hashes )
    by_hash = {}
    for size in configuration.picture_sizes:
        for path in glob.glob( _cache_glob( configuration.backend_name, size, fps, min_prob ) ):
            parsed = parse_cache_name( path, configuration.backend_name, size, fps, min_prob )
            if not parsed:
                continue
            file_hash, detection_key, preview_suffix = parsed
            if file_hash not in wanted or preview_suffix != configuration.preview_suffix:
                continue
            if configuration.detection_key and detection_key != configuration.detection_key:
                continue
            by_hash.setdefault( file_hash, {} )[size] = path
    return { file_hash: [ paths[size] for size in configuration.picture_sizes ]
             for file_hash, paths in sorted( by_hash.items() )
             if len( paths ) == len( configuration.picture_sizes ) }


def videos_across_sample_rates( configuration, min_prob=None, rates=None ):
    """
    {file_hash: cache_paths} for one configuration, newest run per video.

    Covers every sample rate and detection key the configuration holds:
    a profile can set its own video_censor_fps (quick_cut samples at 18),
    and the rate is in the cache name and the detection key, so a
    per-rate lookup saw only the videos detected at that rate: 48 of 56
    in one library, with every quick-cut video missing. Changing the
    configured rate after a run hid the whole run the same way. A video
    cached at two rates or under two keys keeps its newest complete set,
    which is what its last run used.

    Matching: same backend and sizes; the same model variant when the
    configuration names one, else one of its detection keys when it has
    any, else any key (an explicit --picture-sizes request, which names
    a shape rather than a run). Real caches for a real configuration;
    preview slices for a preview one, one slice per video.

    Args:
        configuration: A CachedConfiguration.
        min_prob: Confidence floor. Defaults to the configured one.
        rates: Restrict to these sample rates. Default: every rate.

    Returns:
        ({file_hash: [cache_path per size]}, sorted rates that had videos).
    """
    sizes = list( configuration.picture_sizes )
    single_key = getattr( configuration, 'detection_key', None )
    keys = set( getattr( configuration, 'detection_keys', None ) or (
        [ single_key ] if single_key else [] ) )
    preview = getattr( configuration, 'preview_suffix', '' )
    wanted_variant = getattr( configuration, 'variant', None )
    variant_of_key = {}

    def variant_for( key ):
        if key not in variant_of_key:
            variant_of_key[key] = _variant_from_identity( _identity_for_detection_key( key ) )
        return variant_of_key[key]

    groups = {}
    for parsed, path in all_detection_caches(
            [ configuration.backend_name ], min_prob, include_preview=bool( preview ) ):
        if parsed['size'] not in sizes:
            continue
        if rates is not None and not any( abs( parsed['fps'] - float( rate ) ) < 1e-9
                                          for rate in rates ):
            continue
        suffix = parsed['preview_suffix']
        if bool( suffix ) != bool( preview ):
            continue
        if preview and preview != PREVIEW_ANY and suffix != preview:
            continue
        key = parsed['detection_key']
        if wanted_variant:
            if variant_for( key ) != wanted_variant:
                continue
        elif keys and key not in keys:
            continue
        group = ( parsed['file_hash'], parsed['fps'], key, suffix )
        groups.setdefault( group, {} )[ parsed['size'] ] = path

    chosen = {}
    for ( file_hash, fps, _key, _suffix ), by_size in groups.items():
        if len( by_size ) != len( sizes ):
            continue
        paths = [ by_size[size] for size in sizes ]
        newest = max( os.path.getmtime( path ) for path in paths )
        if file_hash not in chosen or newest > chosen[file_hash][0]:
            chosen[file_hash] = ( newest, paths, fps )
    return ( { file_hash: paths for file_hash, ( _newest, paths, _fps ) in sorted( chosen.items() ) },
             sorted( set( fps for _newest, _paths, fps in chosen.values() ) ) )


def videos_for_configuration( configuration, fps=None, min_prob=None, include_preview=False ):
    """
    The videos a replaying tool should read for one configuration.

    By default the newest real run of every video, whatever rate it was
    sampled at (videos_across_sample_rates). fps narrows to one rate.
    include_preview keeps the older per-rate lookup, which falls back to
    a preview slice for a video with no real cache, at fps or the
    configured rate.

    Returns:
        (videos, preview_used_for, rates): videos is {file_hash:
        [cache_path per size]}, preview_used_for {file_hash:
        preview_suffix} for preview-backed entries, rates the sample
        rates the videos came from.
    """
    if min_prob is None:
        min_prob = bu_detector.global_min_prob()
    if include_preview:
        rate = fps if fps is not None else betaconfig.video_censor_fps
        videos, preview_used_for = discover_full_run_videos(
            configuration.picture_sizes, rate, min_prob, configuration.backend_name,
            include_preview=True )
        return videos, preview_used_for, ( [ float( rate ) ] if videos else [] )
    videos, rates = videos_across_sample_rates(
        configuration, min_prob, rates=None if fps is None else [ fps ] )
    return videos, {}, rates


def _size_in_cache_name( name, backend_name, fps, min_prob ):
    """
    Recover the detection size from a cache filename, or None.

    The size is the one field of the stem a discovery pass does not know
    in advance, so it is read back out rather than guessed at from
    config. Built from cache_name_stem's own format so a change to the
    filename layout cannot leave this behind.
    """
    prefix = '-%s-%s-'%( backend_name, betaconst.picture_saved_box_version )
    index = name.find( prefix )
    if index <= 0:
        return None
    remainder = name[ index + len( prefix ) : ]
    size_text = remainder.split( '-', 1 )[0]
    if not size_text.isdigit():
        return None
    size = int( size_text )
    # Confirm by rebuilding the full stem: this rejects a name whose fps
    # or min_prob belong to a different run, which a prefix match alone
    # would happily accept.
    if cache_name_stem( backend_name, size, fps, min_prob ) not in name:
        return None
    return size


def parse_any_cache_name( name ):
    """
    Pull a detection cache filename apart without knowing its run parameters.

    parse_cache_name is the strict form: you tell it which (backend,
    size, fps, min_prob) the file should belong to and it confirms.
    This is the loose form, for a caller walking a whole cache directory
    that does not know in advance what it will find - which is exactly
    the position every "report on everything on disk" tool is in.

    Args:
        name: A cache filename, with or without directories.

    Returns:
        A dict with file_hash, backend, box_version, size, fps,
        min_prob, detection_key and preview_suffix, or None when the
        name is not a detection cache this codebase wrote.
    """
    base = os.path.basename( name )
    if not base.endswith( '.gz' ):
        return None
    parts = base[ : -len( '.gz' ) ].split( '-' )
    if len( parts ) < 7:
        return None
    file_hash, backend, box_version, size, fps, min_prob, detection_key = parts[:7]
    if not size.isdigit() or not box_version.isdigit():
        return None
    if not detection_key.startswith( 'd' ) or len( detection_key ) < 2:
        return None
    try:
        fps_value = float( fps )
        min_prob_value = float( min_prob )
    except ValueError:
        return None
    preview_suffix = '-' + '-'.join( parts[7:] ) if len( parts ) > 7 else ''
    if preview_suffix and not preview_suffix.startswith( '-preview' ):
        return None
    return {
        'file_hash': file_hash,
        'backend': backend,
        'box_version': int( box_version ),
        'size': int( size ),
        'fps': fps_value,
        'min_prob': min_prob_value,
        'detection_key': detection_key[1:],
        'preview_suffix': preview_suffix,
    }


def configuration_label_of_cache_filename( name ):
    """
    Which model configuration wrote this cache file, as a short label.

    Why this exists, concretely: analyze_suppression_pairs and
    analyze_score_distribution grouped their reports by
    backend_of_cache_filename alone. The night nudenet_v3 was run at
    both 320n and 640m, that grouping put fourteen cache files from two
    different sets of model weights into one section headed
    "nudenet_v3", and every number under that heading described a blend
    belonging to neither variant. The size and the detection key are
    right there in the filename; ignoring them was the bug.

    Returns:
        A label like 'nudenet_v3/640m @640', or 'unknown/legacy' for a
        file written before this naming existed.
    """
    parsed = parse_any_cache_name( name )
    if not parsed or parsed['backend'] not in bu_detector.registered_backend_names():
        return 'unknown/legacy'
    identity = _identity_for_detection_key( parsed['detection_key'] )
    return CachedConfiguration(
        backend_name=parsed['backend'],
        picture_sizes=[ parsed['size'] ],
        detection_key=parsed['detection_key'],
        variant=_variant_from_identity( identity ),
        identity=identity,
        preview_suffix=parsed['preview_suffix'] ).label


def configuration_variant_of_cache_filename( name ):
    """
    Which model variant ('320n', '640m', ...) wrote this cache file, or
    None when the filename or its run key cannot say.
    """
    parsed = parse_any_cache_name( name )
    if not parsed:
        return None
    return _variant_from_identity( _identity_for_detection_key( parsed['detection_key'] ) )


def backend_of_cache_filename( name ):
    """
    Which backend produced a cache file, read from its own filename.

    The backend name is the second '-'-delimited field of every cache
    filename this module writes. It is matched against the registered
    backend list rather than trusted by position, so the answer stays
    correct if the filename format grows a field, and so some other
    field that happens to look like a name cannot be mistaken for one.

    Args:
        name: A cache file's basename.

    Returns:
        The backend name, or 'unknown/legacy' for a file written before
        backend tagging existed. Returning a sentinel rather than
        guessing matters: silently attributing an old cache to
        whichever backend happens to be selected is how a comparison
        ends up reporting one model's detections under another's name.
    """
    parts = os.path.basename( name ).split( '-' )
    if len( parts ) >= 2 and parts[1] in bu_detector.registered_backend_names():
        return parts[1]
    return 'unknown/legacy'


def is_preview_cache_filename( name ):
    """True for a cache written by a preview-slice run."""
    return '-preview' in os.path.basename( name )


def iter_cache_files( directory, include_preview=False ):
    """
    Yield (filename, raw_boxes) for every readable cache in a directory.

    Size- and backend-agnostic on purpose: the callers that use this
    (score distribution, suppression pairs) want everything on disk and
    group it themselves by backend_of_cache_filename. An unreadable or
    empty file is skipped rather than raised on, because one truncated
    cache should not cost you the report on the other two hundred.

    Args:
        directory: A cache directory (VID_HASH_DIR / PIC_HASH_DIR).
        include_preview: Whether to include preview-slice caches.

    Yields:
        (basename, list_of_raw_box_dicts) pairs, filename-sorted.
    """
    if not os.path.isdir( directory ):
        return
    for path in sorted( glob.glob( os.path.join( directory, '*.gz' ) ) ):
        name = os.path.basename( path )
        if not include_preview and is_preview_cache_filename( name ):
            continue
        try:
            boxes = bu_hash.read_json( path )
        except Exception:
            continue
        if boxes:
            yield ( name, boxes )


def iter_newest_cache_files( directory, include_preview=False ):
    """
    iter_cache_files, keeping each video's newest run per configuration.

    A video re-run at another sample rate or detection key leaves its
    older cache on disk, and reading every file counted that video once
    per run: on a large library the pooled tools read 326 files for 182
    videos while the replaying tools, through videos_across_sample_rates,
    read one run each. The same footage weighed two or three times in
    the score, geometry and confusion-pair numbers and once everywhere
    else. Grouped by configuration, video, size and preview slice, newest
    by modification time, as videos_across_sample_rates picks. A file
    whose name this module cannot parse (a picture cache, a legacy name)
    is kept, as before.
    """
    if not os.path.isdir( directory ):
        return
    newest = {}
    kept = set()
    for path in glob.glob( os.path.join( directory, '*.gz' ) ):
        name = os.path.basename( path )
        if not include_preview and is_preview_cache_filename( name ):
            continue
        parsed = parse_any_cache_name( name )
        if not parsed:
            kept.add( name )
            continue
        group = ( configuration_label_of_cache_filename( name ), parsed['file_hash'],
                  parsed['size'], parsed['preview_suffix'] )
        try:
            modified = os.path.getmtime( path )
        except OSError:
            continue
        if group not in newest or modified > newest[group][0]:
            newest[group] = ( modified, name )
    kept.update( name for _modified, name in newest.values() )
    for name, boxes in iter_cache_files( directory, include_preview ):
        if name in kept:
            yield ( name, boxes )


def configurations_to_analyse( requested_sizes=None, backend_names=None, fps=None,
                               min_prob=None, include_preview=False, logger=None,
                               variant_names=None ):
    """
    The configurations a tool should report on, in one place.

    Every analysis and tuning tool calls this instead of deciding for
    itself, so "which models and variants did this cover?" has exactly
    one answer across the suite and a new variant is picked up without
    anyone remembering to pass a flag.

    Three modes, in precedence order:

      1. Explicit sizes given (--picture-sizes): one configuration per
         requested backend at exactly those sizes. This is the escape
         hatch for inspecting a configuration that is not on disk in the
         expected shape, and for a backend deliberately run at several
         sizes at once.
      2. Caches found on disk: one configuration per (backend, size,
         detection key), labelled with the model variant recovered from
         its run-key manifest. This is the default and the reason a
         640m run cannot go unanalysed just because config now says
         320n.
      3. Nothing on disk: fall back to each requested backend's
         currently configured sizes, so a tool run before any detections
         exist still prints a sensible "no caches for X" rather than
         nothing at all.

    Args:
        requested_sizes: Explicit sizes, or None/empty to discover.
        backend_names: Restrict to these backends. Defaults to all registered.
        fps: Only caches sampled at this rate. Default None: every rate
            on disk, merged into one configuration per model setup (see
            merge_configurations), so a profile's own rate and a run made
            before the configured rate changed are both covered.
        min_prob: Confidence floor to match. Defaults to the configured one.
        include_preview: Whether preview-slice caches count: False, True
            (one preview configuration per setup beside the real ones),
            or 'fallback' (a preview configuration only for a setup with
            no real caches at all).
        logger: Optional logger for a one-line summary of what was found.
        variant_names: Restrict to these model variants (e.g. ['640m']).
            Defaults to every variant found.

            Backend alone cannot express "just 640m": 320n and 640m are
            both nudenet_v3, so --backends nudenet_v3 still analyses
            both. Once a backend and variant are settled, re-analysing
            the ones you are no longer tuning costs real time - the
            retinanet replays alone were ~11 minutes of a 15-minute
            auto_tune run - and it pads every report with columns you
            have to read past. This is the narrowing knob; it changes
            nothing about what is on disk, so widening it again later
            needs no re-run.

    Returns:
        A list of CachedConfiguration.
    """
    names = list( backend_names or bu_detector.registered_backend_names() )
    wanted_variants = { str( v ) for v in variant_names } if variant_names else None

    def _keep( configuration ):
        if wanted_variants is None:
            return True
        # A backend with no variant concept (retinanet_v2) has
        # variant None. Naming variants is an explicit request for
        # specific ones, so an unnamed backend is filtered out rather
        # than silently kept.
        return str( configuration.variant ) in wanted_variants

    if requested_sizes:
        configurations = [
            CachedConfiguration( backend_name=name, picture_sizes=list( requested_sizes ) )
            for name in sorted( names ) ]
        # Explicit sizes name a shape rather than a cache on disk, so
        # there is no recovered variant to filter on.
        if logger:
            logger.debug( "picture sizes given explicitly; analysing %s"%(
                ", ".join( config.label for config in configurations ) ) )
        return configurations

    with_preview = bool( include_preview )
    if fps is not None:
        discovered = discover_cached_configurations(
            fps=fps, min_prob=min_prob, include_preview=with_preview, backend_names=names )
    else:
        # Every rate on disk, not just the configured one: a profile
        # samples at its own rate, and the configured rate may have
        # moved since the run being analysed.
        discovered = []
        for rate in sample_rates_on_disk( names, min_prob, with_preview ):
            discovered.extend( discover_cached_configurations(
                fps=rate, min_prob=min_prob, include_preview=with_preview, backend_names=names ) )
        if not discovered:
            discovered = discover_cached_configurations(
                fps=None, min_prob=min_prob, include_preview=with_preview, backend_names=names )
    discovered = merge_configurations( discovered )
    if include_preview == 'fallback':
        real = set( ( config.backend_name, tuple( config.picture_sizes ), config.variant )
                    for config in discovered if not config.preview_suffix )
        discovered = [ config for config in discovered if not config.preview_suffix
                       or ( config.backend_name, tuple( config.picture_sizes ), config.variant )
                       not in real ]
    if discovered:
        if wanted_variants is not None:
            kept = [ config for config in discovered if _keep( config ) ]
            if logger:
                skipped = [ config.label for config in discovered if config not in kept ]
                if skipped:
                    logger.debug( "variant filter %s skipped: %s"%(
                        sorted( wanted_variants ), ", ".join( skipped ) ) )
            if not kept:
                # Return nothing rather than falling through to the
                # "no caches on disk" fallback below. That fallback
                # lists every configured backend, so a typo in
                # --variants would silently analyse EVERYTHING while the
                # header claimed a filter was applied - output that
                # looks right and answers a different question. An empty
                # result is loud and correct: caches exist, none matched.
                if logger:
                    logger.warning( "no cached configuration matched variant(s) %s; "
                                    "found %s on disk"%(
                                        sorted( wanted_variants ),
                                        ", ".join( c.label for c in discovered ) ) )
                return []
            discovered = kept
        if logger:
            logger.debug( "discovered %d cached configuration(s): %s"%(
                len( discovered ), ", ".join( config.label for config in discovered ) ) )
        return discovered

    fallback = [
        CachedConfiguration( backend_name=name,
                             picture_sizes=list( bu_detector.get_picture_sizes( name ) ) )
        for name in sorted( names ) ]
    if logger:
        logger.debug( "no caches on disk; falling back to configured sizes: %s"%(
            ", ".join( config.label for config in fallback ) ) )
    return fallback


def describe_configurations( configurations ):
    """A one-line summary of a configuration list, for a log or header."""
    if not configurations:
        return "(none)"
    return ", ".join( config.label for config in configurations )


def resolve_picture_sizes( requested, backend_name ):
    """
    Decide which picture_sizes a tool should look for, per backend.

    Every analysis and tuning tool used to default its --picture-sizes
    flag to betaconfig.picture_sizes. That was correct when one
    shared list governed every backend. It is wrong now:
    picture_sizes resolves per backend (a backend's own block, then
    detector_backend['defaults'], then the adapter's native sizes, then
    the shared list), so nudenet_v3 runs at 320 or 640 while the shared
    list still reads [1280]. A tool defaulting to the shared list looks
    for caches at a size that backend never wrote and reports "no
    detection caches found" for a backend that has a full set of them.

    Analogy: the shared list is the address on an old envelope. The
    backend moved; mail still sent to the old address comes back marked
    "no such video", even though the backend is right there.

    Args:
        requested: What the user passed on the command line, or None /
            empty when they passed nothing. An explicit value always
            wins - a tool must stay able to inspect caches from a
            configuration that is no longer the current one.
        backend_name: The backend whose caches are being looked for.
            Never defaulted here; the caller is iterating backends and
            knows which one it is on.

    Returns:
        A list of ints.
    """
    if requested:
        return list( requested )
    return list( bu_detector.get_picture_sizes( backend_name ) )


def discover_full_run_videos( picture_sizes, fps, min_prob, backend_name,
                              include_preview=False ):
    """
    Find every file_hash with a complete set of detection caches.

    "Complete" means one cache per entry in picture_sizes at this fps
    and min_prob, produced by this backend: footage a real run actually
    finished, which is what the analysis tools want to reason about.

    backend_name is baked into the glob rather than left to a leading
    '*', so this never blends two backends' caches and never hands back
    a path that belongs to a different backend than the one asked for.

    Args:
        picture_sizes: Sizes that must ALL be present.
        fps: Sample rate to match.
        min_prob: global_min_prob to match.
        backend_name: Backend to match. Never defaulted - pin it.
        include_preview: When True, a file_hash with no real cache is
            still included if it has a complete set of preview caches at
            exactly one preview offset (the longest slice there, see
            longest_preview_suffix). A real cache always wins over a
            preview one for the same file_hash, because a real run is
            strictly better data. A file_hash with preview caches at
            more than one offset is skipped rather than guessed at:
            blending two different slices into one "video" is worse than
            not reporting on it.

    Returns:
        A (result, preview_used_for) pair. result is
        {file_hash: [cache_path per size]}; preview_used_for is
        {file_hash: preview_suffix} for entries that came from preview
        caches, so a caller can print the caveat.
    """
    per_size_real = []
    per_size_preview = []   # [{file_hash: {preview_suffix: path}}, ...]

    for size in picture_sizes:
        real_paths = {}
        preview_paths = {}
        for path in glob.glob( _cache_glob( backend_name, size, fps, min_prob ) ):
            parsed = parse_cache_name( path, backend_name, size, fps, min_prob )
            if parsed is None:
                continue
            file_hash, _detection_key, preview_suffix = parsed
            if preview_suffix:
                if include_preview:
                    preview_paths.setdefault( file_hash, {} )[ preview_suffix ] = path
            else:
                real_paths[file_hash] = path
        per_size_real.append( real_paths )
        per_size_preview.append( preview_paths )

    if not per_size_real:
        return {}, {}

    result = {}
    common_real = set.intersection( *[ set( paths ) for paths in per_size_real ] )
    for file_hash in sorted( common_real ):
        result[file_hash] = [ paths[file_hash] for paths in per_size_real ]

    preview_used_for = {}
    if include_preview:
        candidates = set.intersection( *[ set( paths ) for paths in per_size_preview ] ) \
            if per_size_preview else set()
        candidates -= common_real
        for file_hash in sorted( candidates ):
            shared_suffixes = set.intersection(
                *[ set( paths[file_hash] ) for paths in per_size_preview ] )
            preview_suffix = longest_preview_suffix( shared_suffixes )
            if preview_suffix is None:
                import betautils_log as bu_log
                if not shared_suffixes:
                    bu_log.get_logger().info(
                        "%s has preview caches for backend=%s but not of the same slice across "
                        "every picture size - skipping (re-run with one consistent "
                        "--preview-start-seconds and --preview-seconds)"%(file_hash, backend_name) )
                else:
                    bu_log.get_logger().info(
                        "%s has preview caches at more than one offset for backend=%s (%s) - "
                        "skipping rather than guessing which you meant"%(
                            file_hash, backend_name, sorted( shared_suffixes ) ) )
                continue
            result[file_hash] = [ paths[file_hash][preview_suffix] for paths in per_size_preview ]
            preview_used_for[file_hash] = preview_suffix

    return result, preview_used_for


def _walk_and_hash_for( target_hashes, remaining, found, search_dir ):
    """Hash every file under search_dir until every target hash is located."""
    if not os.path.isdir( search_dir ):
        return
    for root, _dirs, file_names in os.walk( search_dir ):
        for file_name in file_names:
            if not remaining:
                return
            path = os.path.join( root, file_name )
            try:
                file_hash = bu_hash.md5_for_file( path, 16 )
            except OSError:
                continue
            if file_hash in remaining:
                found[file_hash] = path
                remaining.discard( file_hash )


def build_hash_to_video_path( target_hashes ):
    """
    Map each target file_hash back to the source video that produced it.

    Searches betaconst.video_path_uncensored first, then falls back to
    betaconst.video_path_source_backup, so analysis still works against
    footage that has since been archived out of the working directory.

    Args:
        target_hashes: Iterable of file hashes to locate.

    Returns:
        {file_hash: path} for every hash found. Missing hashes are simply
        absent.
    """
    remaining = set( target_hashes )
    found = {}
    for search_dir in ( betaconst.video_path_uncensored, betaconst.video_path_source_backup ):
        if not remaining:
            break
        _walk_and_hash_for( target_hashes, remaining, found, search_dir )
    # Persist what was hashed. Only betatv and betastare used to flush the
    # memo, so betabench, auto_tune and every analyzer re-read each
    # archived file in full on every run, and run_all_analysis.sh paid
    # that once per analyzer.
    bu_hash.flush_file_hash_memo()
    return found


def load_cached_raw_boxes( file_hash, picture_sizes, fps, min_prob, backend_name,
                           preview_suffix='', *, require_exact_fps=False ):
    """
    Load and flatten every size's cached raw boxes for one video.

    Resolves the exact path for the CURRENT settings first, and falls
    back to any cache matching the same (backend, size, fps, min_prob)
    with a different detection key - which means an older run under
    different detection tunables. That fallback is deliberate for
    analysis tooling, which wants to read whatever is on disk, and is
    why missing_sizes is returned: a caller that needs to know it got a
    partial or mismatched picture can say so.

    With require_exact_fps, fallback caches must record the requested
    sample rate in their run key. The rounded filename can match another rate.

    Returns:
        A (raw_boxes, missing_sizes) pair.
    """
    raw_boxes = []
    missing_sizes = []
    for size in picture_sizes:
        path = box_hash_path_for( file_hash, size, fps, min_prob, backend_name, preview_suffix )
        if not os.path.exists( path ):
            path = None
            for candidate in sorted( glob.glob( _cache_glob( backend_name, size, fps, min_prob ) ) ):
                parsed = parse_cache_name( candidate, backend_name, size, fps, min_prob )
                if not parsed or parsed[0] != file_hash or parsed[2] != preview_suffix:
                    continue
                if require_exact_fps and _identity_for_detection_key( parsed[1] ).get( 'sample_fps' ) != fps:
                    continue
                path = candidate
                break
        if path is None:
            missing_sizes.append( size )
            continue
        raw_boxes.extend( bu_hash.read_json( path ) )
    return raw_boxes, missing_sizes


# ---------------------------------------------------------------------------
# Shared stat formatting (used by every analysis tool's output)
# ---------------------------------------------------------------------------

def fmt_stats( values, fmt='%.1f', include_min=False ):
    """
    Format a list of numbers as every analysis tool's report line.

    One implementation, so two tools never disagree about what a
    "median" column means. Output shape:

        n=42  median=1.3  mean=1.6  p90=2.8  max=5.1

    Args:
        values: A list of numbers. Empty returns "n=0".
        fmt: Per-number format, e.g. '%.1fms' to bake in a unit.
        include_min: Also report the minimum, right after n. Some tools
            historically printed it and some did not; the flag preserves
            both rather than silently changing one tool's output.

    Returns:
        A single-line summary string.
    """
    if not values:
        return "n=0"
    values = sorted( values )
    count = len( values )
    mean = statistics.mean( values )
    median = statistics.median( values )
    p90 = values[ min( count-1, int( count*0.9 ) ) ]
    if include_min:
        template = "n=%%d  min=%s  median=%s  mean=%s  p90=%s  max=%s"%(fmt, fmt, fmt, fmt, fmt)
        return template%(count, values[0], median, mean, p90, values[-1])
    template = "n=%%d  median=%s  mean=%s  p90=%s  max=%s"%(fmt, fmt, fmt, fmt)
    return template%(count, median, mean, p90, values[-1])


def fmt_ms_stats( values_ms ):
    """fmt_stats for millisecond timings, with min included."""
    return fmt_stats( values_ms, fmt='%.1fms', include_min=True )


def percentile( values, fraction ):
    """
    Nearest-rank percentile of a list of numbers.

    Args:
        values: A non-empty list of numbers.
        fraction: 0.0 - 1.0.

    Returns:
        The value at that rank, or None for an empty list.
    """
    if not values:
        return None
    ordered = sorted( values )
    index = min( len( ordered ) - 1, max( 0, int( round( fraction * ( len( ordered ) - 1 ) ) ) ) )
    return ordered[index]
