"""
betautils_reverse.py - reverse mode's settings and its trigger timeline.

Reverse mode obscures the whole frame with a frame style while a
trigger is live, except two kinds of region:

  - windows: labels left uncensored (style type 'show', the original
    pixels), e.g. faces
  - censored labels: items_to_censor by default, each keeping its
    normal-mode look (a breast's mosaic/hex list stays its own instead
    of becoming the frame style), with optional reverse-only overrides

Activation comes from qualifying detections and retained boxes. A
per-label choice overrides both sources without changing which regions
get their own look. A visible activating window adds the configured hold.

This module owns the settings and the time axis only. The compositor
lives in betautils_censor (censor_img_reverse) beside every other
renderer, and the per-label resolution of a window's settings lives in
betautils_detector.get_item_overrides, the one place every label's
settings are resolved. This module depends on betaconfig and the
settings registry, which are independent of the processing stages.

The design, its error economics and the phase 0 cost measurements are in
CONFIG_REFERENCE.md -> "Reverse mode".
"""

import bisect
from copy import deepcopy

import betaconfig
import betautils_settings as bu_settings


# Keys that decide how a region LOOKS. A window never inherits these from
# the label's normal-mode settings (a window is always shown, never a
# sticker), while a censored label inherits them on purpose. Every other
# key (confidence, padding, tracking) is inherited from wherever it is
# set, for both.
LOOK_KEYS = frozenset( { 'censor_style', 'censor_shape' } )

# What a window renders as: the original pixels.
SHOW_STYLE = { 'type': 'show' }

EMPTY_FRAME_POLICIES = ( 'passthrough', 'obscure' )

# The nested blocks settings() fills key by key, so a config that sets
# one key keeps the defaults of the rest.
_NESTED = ( 'trigger', 'censor', 'person_windows' )
_REQUIRED_FLOORS = { 'trigger': 'min_prob', 'person_windows': 'evidence_min_prob' }
_MISSING = object()
_DEFAULTS = bu_settings.processor_defaults( 'reverse' )
for _name, _key in _REQUIRED_FLOORS.items():
    _DEFAULTS.setdefault( _name, {} ).setdefault( _key, _MISSING )
DEFAULTS = deepcopy( _DEFAULTS )  # Used by config validation.


def raw_block():
    """betaconfig.reverse as configured, or {} when it is absent or not a dict."""
    block = getattr( betaconfig, 'reverse', None )
    return block if isinstance( block, dict ) else {}


def settings():
    """
    The reverse block with every default filled in.

    Nested blocks are filled key by key, so setting only the trigger's
    min_prob keeps the default hold. Copy fallback values to keep the
    shipped defaults isolated from callers.
    """
    block = raw_block()
    resolved = { key: block[key] if key in block else deepcopy( default ) for key, default in _DEFAULTS.items()
                 if key not in _NESTED }
    for name in _NESTED:
        nested = block.get( name )
        nested = nested if isinstance( nested, dict ) else {}
        values = {}
        for key, default in _DEFAULTS[name].items():
            if key in nested:
                values[key] = nested[key]
            elif default is _MISSING:
                raise bu_settings.missing_processor_tuning( f'reverse.{name}.{key}' )
            else:
                values[key] = deepcopy( default )
        resolved[name] = values
    windows = resolved.get( 'windows' )
    resolved['windows'] = dict( windows ) if isinstance( windows, dict ) else {}
    overrides = resolved['censor'].get( 'overrides' )
    resolved['censor']['overrides'] = dict( overrides ) if isinstance( overrides, dict ) else {}
    return resolved


def enabled():
    """Whether reverse mode is on for this run."""
    return bool( raw_block().get( 'enabled', _DEFAULTS['enabled'] ) )


def person_windows_enabled():
    """Whether reverse mode is on AND whole male bodies are windowed from person masks."""
    return enabled() and bool( settings()['person_windows']['enabled'] )


def window_labels():
    """The labels that get a window, sorted, or [] when reverse mode is off."""
    if not enabled():
        return []
    return sorted( settings()['windows'] )


def window_entry( label ):
    """
    One label's window entry while reverse mode is on, else None.

    None means "no window for this label", which is different from {},
    a window with every setting inherited.
    """
    if not enabled():
        return None
    entry = settings()['windows'].get( label )
    if entry is None:
        return None
    return dict( entry ) if isinstance( entry, dict ) else {}


def censor_labels():
    """
    The labels censored independently of frame activation, sorted, or [] when
    reverse mode is off. censor['labels'] None means items_to_censor.
    """
    if not enabled():
        return []
    configured = settings()['censor']['labels']
    if configured is None:
        configured = getattr( betaconfig, 'items_to_censor', [] )
    return sorted( set( configured ) )


def censor_override( label ):
    """
    One censored label's reverse-only overrides while reverse mode is on
    ({} when it has none), else None. None also for a label that is not
    censored in reverse mode.
    """
    if label not in censor_labels():
        return None
    entry = settings()['censor']['overrides'].get( label )
    return dict( entry ) if isinstance( entry, dict ) else {}


def rendered_labels():
    """Every label reverse mode renders, windows and censored, sorted; [] while off."""
    return sorted( set( window_labels() ) | set( censor_labels() ) )


def _trigger_overrides():
    trigger = raw_block().get( 'trigger' )
    choices = trigger.get( 'overrides' ) if isinstance( trigger, dict ) else None
    return choices if isinstance( choices, dict ) else {}


def _listed_labels():
    configured = settings()['trigger']['labels']
    return set( censor_labels() if configured is None else configured )


def trigger_labels():
    """Qualifying detections can trigger even if tracking rejects the box."""
    labels = _listed_labels()
    for label, on in _trigger_overrides().items():
        if on:
            labels.add( label )
        else:
            labels.discard( label )
    return labels


def activating_censor_labels():
    """Legacy censors hold the effect over their span even outside the detection list."""
    choices = _trigger_overrides()
    return { label for label in censor_labels() if choices.get( label, True ) }


def activating_window_labels():
    """Legacy windows require explicit opt-in to activate through visibility."""
    if not enabled():
        return set()
    choices = _trigger_overrides()
    return { label for label, entry in settings()['windows'].items()
             if isinstance( entry, dict ) and choices.get( label, entry.get( 'activates_background' ) ) is True }


def activation_labels():
    """All potential activation sources, before detector and profile eligibility."""
    return trigger_labels() | activating_censor_labels() | activating_window_labels()


def is_show_style( style ):
    """True for a resolved style that shows the original pixels."""
    return isinstance( style, dict ) and style.get( 'type' ) == 'show'


# ---------------------------------------------------------------------------
# Trigger timeline
# ---------------------------------------------------------------------------

def merge_intervals( intervals ):
    """Sorted, non-overlapping (start, end) tuples, merged where they touch."""
    merged = []
    for start, end in sorted( intervals ):
        if merged and start <= merged[-1][1]:
            if end > merged[-1][1]:
                merged[-1][1] = end
        else:
            merged.append( [ start, end ] )
    return [ ( start, end ) for start, end in merged ]


def trigger_intervals( detection_times, lead_seconds, hold_seconds ):
    """
    Merge trigger detections into sorted, non-overlapping on-intervals.

    Each detection at time t holds the trigger on over
    [t - lead_seconds, t + hold_seconds].

    The lead is one sample interval, passed in by the caller. Detection
    only looks every 1/fps seconds, so the target can be on screen for
    up to one interval before the first detection that sees it; without
    the lead the frame style would come on (and its fade complete) only
    at that first detection, leaving the gap clear. A clear frame with
    the target in it is reverse mode's largest reveal, so the trigger
    errs early. The lead also joins consecutive samples into one
    interval whatever hold is set to.

    Args:
        detection_times: Times in seconds, any order.
        lead_seconds: How far before each detection the trigger starts.
        hold_seconds: How long after each detection it stays on.

    Returns:
        A list of (start, end) tuples, sorted, merged where they touch.
    """
    return merge_intervals( ( max( 0.0, time_seconds - lead_seconds ), time_seconds + hold_seconds )
                            for time_seconds in detection_times )


def censored_box_spans( boxes ):
    """Retained triggering censors bridge detection gaps, even beyond the hold."""
    labels = activating_censor_labels()
    return [ ( box['start'], box['end'] ) for box in boxes if box.get( 'label' ) in labels ]


class TriggerTimeline:
    """
    The frame style's opacity at any time, 0 (clear) to 1 (obscured).

    Look-ahead fade: betatv renders offline and knows the future, so a
    fade-in FINISHES by an interval's start rather than beginning there,
    and a fade-out begins only once the interval ends. The trigger is
    therefore fully on for the whole of every interval, and the fades
    only ever add obscuring outside them, never remove it inside.

    Read with a bisect per frame rather than a stateful cursor: render
    chunks start anywhere and retry from their start, and a stateless
    lookup cannot go stale across either.
    """

    def __init__( self, intervals, fade_seconds, always_on=False ):
        self.intervals = list( intervals )
        self.fade_seconds = max( 0.0, float( fade_seconds or 0.0 ) )
        self.always_on = bool( always_on )
        self._starts = [ start for start, _end in self.intervals ]

    def alpha_at( self, time_seconds ):
        """The frame style's opacity at time_seconds."""
        if self.always_on:
            return 1.0
        if not self.intervals:
            return 0.0
        index = bisect.bisect_right( self._starts, time_seconds ) - 1
        if index >= 0 and time_seconds <= self.intervals[index][1]:
            return 1.0
        if self.fade_seconds <= 0:
            return 0.0
        alpha = 0.0
        if index >= 0:
            since_end = time_seconds - self.intervals[index][1]
            if since_end < self.fade_seconds:
                alpha = max( alpha, 1.0 - since_end / self.fade_seconds )
        if index + 1 < len( self.intervals ):
            until_start = self.intervals[index + 1][0] - time_seconds
            if until_start < self.fade_seconds:
                alpha = max( alpha, 1.0 - until_start / self.fade_seconds )
        return alpha

    def triggered_seconds( self ):
        """Total time the trigger holds fully on, fades excluded."""
        return sum( end - start for start, end in self.intervals )


def timeline_for_detections( detection_times, sample_fps, box_spans=() ):
    """
    The run's TriggerTimeline from its trigger detection times.

    Args:
        detection_times: Times of every detection that qualifies as a
            trigger (labels and min_prob already applied).
        sample_fps: The rate those detections were sampled at; sets the
            lead before each one.
        box_spans: Fully resolved spans from retained render boxes.
    """
    resolved = settings()
    lead = 1.0 / sample_fps if sample_fps else 0.0
    intervals = merge_intervals(
        trigger_intervals( detection_times, lead, resolved['trigger']['hold_seconds'] )
        + list( box_spans ) )
    return TriggerTimeline( intervals, resolved['fade_seconds'],
                            always_on=( resolved['empty_frame'] == 'obscure' ) )


class ReverseRender:
    """
    What the renderer needs for a reverse-mode video: when, with what,
    and (with person windows on) which pixels belong to male bodies.
    """

    __slots__ = ( 'timeline', 'frame_style', 'window_masks' )

    def __init__( self, timeline, frame_style, window_masks=None ):
        self.timeline = timeline
        self.frame_style = dict( frame_style )
        # Anything with mask_at(t, frame_w, frame_h); see
        # betautils_person.PersonMaskTimeline. None: no person windows.
        self.window_masks = window_masks

    def frame_alpha( self, time_seconds ):
        return self.timeline.alpha_at( time_seconds )

    def window_mask( self, time_seconds, frame_w, frame_h ):
        """(x, y, w, h, alpha) of the person windows at this time, or None."""
        if self.window_masks is None:
            return None
        return self.window_masks.mask_at( time_seconds, frame_w, frame_h )


def _activating_windows( boxes ):
    """Only retained Show boxes can activate a window, including through a track gap."""
    labels = activating_window_labels()
    if not labels:
        return []
    return [ box for box in boxes if box.get( 'label' ) in labels and is_show_style( box.get( 'censor_style' ) ) ]


def render_plan_for_detections( detection_times, sample_fps, boxes=(), *, stats=None ):
    """
    A ReverseRender for one video, from its trigger detection times and
    its final render boxes. A Show window may continue through a gap
    or be dropped with its track. Start the hold at its visible end.
    """
    resolved = settings()
    hold = resolved['trigger']['hold_seconds']
    spans = censored_box_spans( boxes )
    windows = _activating_windows( boxes )
    if stats is not None:
        stats['reverse_censored_boxes'] = len( spans )
        stats['reverse_activating_windows'] = len( windows )
    spans.extend( ( box['start'], box['end'] + hold ) for box in windows )
    timeline = timeline_for_detections( detection_times, sample_fps, spans )
    if stats is not None:
        stats['reverse_trigger_intervals'] = len( timeline.intervals )
    return ReverseRender( timeline, resolved['frame_style'] )


def qualifying_triggers( candidates ):
    """The trigger has its own strict floor, independent of visible boxes and person votes."""
    labels = trigger_labels()
    min_prob = settings()['trigger']['min_prob']
    return ( raw for raw in candidates if raw['class_id'] in labels and raw['score'] > min_prob )


def frame_alpha_for_still( candidates, boxes=(), *, stats=None ):
    """A photo has one instant. Measure it before applying the empty-frame policy."""
    triggered = bool( censored_box_spans( boxes ) or _activating_windows( boxes )
                      or any( qualifying_triggers( candidates ) ) )
    if stats is not None:
        stats['reverse_trigger_intervals'] = int( triggered )
    return 1.0 if triggered or settings()['empty_frame'] == 'obscure' else 0.0


def identity():
    """
    Everything in the reverse block that changes rendered output, for
    the censor key. None while reverse mode is off, so turning the
    feature into the code left every existing render's key unchanged.
    """
    if not enabled():
        return None
    resolved = settings()
    # Encode the effective sources in the legacy shape. Always-on frames
    # still measure activation, but a change to the override cannot affect pixels.
    passthrough = resolved['empty_frame'] == 'passthrough'
    active = activating_window_labels() if passthrough else set()
    for label, entry in resolved['windows'].items():
        if isinstance( entry, dict ):
            window = dict( entry )
            window.pop( 'activates_background', None )
            if label in active:
                window['activates_background'] = True
            resolved['windows'][label] = window
    resolved['trigger']['resolved_labels'] = sorted( trigger_labels() if passthrough else _listed_labels() )
    resolved['censor']['resolved_labels'] = censor_labels()
    if passthrough:
        independent = set( censor_labels() ) - activating_censor_labels()
        if independent:
            resolved['censor']['independent'] = sorted( independent )
    return resolved
