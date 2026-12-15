"""
betautils_still.py - from one still image's detections to censorable boxes.

Photos and look previews use the filters and box conversion that feed
video tracking. Each surviving box gets its look as a new track would,
including pairing, per-style area safety and strength scaled to the box.
"""

import betautils_reverse as bu_reverse
import betautils_track as bu_track


def still_boxes( all_raw_boxes, img_w, img_h, parts_to_blur=None, backend_name=None, rng=None ):
    """
    Censorable boxes, looks resolved, for one image.

    Args:
        all_raw_boxes: Lists of raw detections, one list per detection
            size (a photo is detected at several sizes).
        img_w, img_h: Image size in pixels.
        parts_to_blur: The per-label settings table; default the run's
            (bu_config.get_parts_to_blur).
        backend_name: Backend whose per-label settings apply; default the
            selected one.
        rng: A random.Random for every random pick; default the shared
            generator. A preview passes a seeded one.

    Returns:
        A list of box dicts ready for censor_img_for_boxes.
    """
    # Keep every size and label together until promotion and suppression
    # have seen their evidence, including labels with no selected look.
    raw = [ box for group in all_raw_boxes for box in group ]
    boxes, _stats = bu_track.prepare_tracking_inputs(
        raw, img_w, img_h, backend_name, parts_to_blur=parts_to_blur, rng=rng )
    # A still has no established track for a continuation-only hit.
    boxes = bu_track.select_tracking_inputs( boxes, lambda box: not box['provisional'] )
    return bu_track.resolve_still_styles( boxes, backend_name, rng )


def frame_alpha( raw, boxes, width, height, backend_name=None, rendered_labels=None, *, stats=None ):
    """Apply the video trigger filters without introducing a time axis."""
    candidates = bu_track.trigger_candidates( raw, width, height, backend_name, rendered_labels )
    return bu_reverse.frame_alpha_for_still( candidates, boxes, stats=stats )
