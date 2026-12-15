"""
betautils_render.py - Turning censorable boxes into a finished video.

The render is the slowest stage on a long video, so its shape matters:

  CHUNKED     The frame range is split into fixed-length chunks
              (betaconfig.render_chunk_seconds). A single continuous
              ffmpeg pipe cannot be resumed if it is killed - you cannot
              append more encoded frames onto a truncated file and get
              something valid - so each chunk is rendered to its own
              file and only promoted to its trusted name once ffmpeg
              exits 0, the output passes a container check, and the
              frame count matches. A restart then trusts "does this
              chunk exist" and picks up from the first missing one.

  PARALLEL    Each worker reconstructs its own live/pending box state,
              has exclusive use of a decoder and runs its own ffmpeg.
              Where seeking is unreliable, workers pass forward-only
              decoders on to later chunks.
              cv2 decoding, numpy compositing and ffmpeg encoding all
              release the GIL, so threads are the right primitive here -
              no pickling of box lists, and one shared sticker and
              shape-mask cache.

  ONE ENCODE  Chunks are encoded directly as H.264 and concatenated by
              stream copy; audio is muxed by stream copy too. Previously
              the pipeline wrote mpeg4 -qscale 1 chunks, concatenated
              them, and then re-encoded the entire video to H.264 - a
              whole extra encode of every output, and two generations of
              lossy compression instead of one.

THREAD SAFETY REQUIREMENT
    Parallel workers share the box list. betautils_censor.censor_img_for_boxes
    therefore must not mutate it, and does not. tests/test_render_pipeline.py
    asserts that, because the moment it does, a parallel render starts
    producing chunk-order-dependent output.
"""

import collections
import math
import bisect
import os
import re
import signal
import subprocess
import threading
import time

import cv2

import betaconfig
import betautils_cache_paths as bu_cache
import betautils_censor as bu_censor
from betautils_config import NVENC_CODECS
import betautils_governor_run as bu_gov_run
import betautils_hash as bu_hash
import betautils_log as bu_log
import betautils_signals as bu_signals
import betautils_video as bu_video


class RenderError( RuntimeError ):
    """Raised when a chunk, a concat, or the final mux cannot be produced."""


class ChunkPlan:
    """One chunk's frame range and output paths."""

    __slots__ = ( 'index', 'start_frame', 'end_frame', 'path', 'meta_path', 'is_last' )

    def __init__( self, index, start_frame, end_frame, path, is_last ):
        self.index = index
        self.start_frame = start_frame
        self.end_frame = end_frame
        self.path = path
        self.meta_path = path + '.meta.json'
        self.is_last = is_last

    @property
    def expected_frames( self ):
        return self.end_frame - self.start_frame

    def __repr__( self ):
        return "ChunkPlan(%d, frames %d..%d)"%(self.index, self.start_frame, self.end_frame)


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------

def plan_chunks( intermediate_path, vid_fps, num_frames, preview_mode_enabled,
                 preview_window_unlimited, preview_offset_seconds, preview_max_seconds ):
    """
    Work out the frame range to render and how it splits into chunks.

    Args:
        intermediate_path: The path chunks are named relative to.
        vid_fps: Frame rate of the file being decoded.
        num_frames: Frame count of the file being decoded. Must come
            from the file actually being decoded - after a transcode
            fallback that is the transcoded copy, whose count can differ
            from the original's by a frame or two. Planning past the real
            end is how a render silently truncates.
        preview_mode_enabled: Whether preview mode is on.
        preview_window_unlimited: Whether this file's preview is really
            the whole file.
        preview_offset_seconds: Where the preview slice starts.
        preview_max_seconds: Preview window length.

    Returns:
        A list of ChunkPlan, at least one, covering the whole range.
    """
    num_frames = int( num_frames )
    start_frame = 0
    end_frame = num_frames
    if preview_mode_enabled and not preview_window_unlimited:
        start_frame = int( round( preview_offset_seconds * vid_fps ) )
        end_frame = min( num_frames,
                         start_frame + int( math.ceil( preview_max_seconds * vid_fps ) ) )
    span_frames = max( 0, end_frame - start_frame )

    render_chunk_seconds = getattr( betaconfig, 'render_chunk_seconds', 600 )
    if preview_mode_enabled or not render_chunk_seconds or render_chunk_seconds <= 0:
        chunk_frames = max( 1, span_frames )
    else:
        chunk_frames = max( 1, int( round( render_chunk_seconds * vid_fps ) ) )
        chunk_frames = _chunk_frames_for_parallelism( chunk_frames, span_frames, vid_fps )
    chunk_count = max( 1, int( math.ceil( span_frames / chunk_frames ) ) ) if span_frames else 1

    plans = []
    for index in range( chunk_count ):
        chunk_start = start_frame + index * chunk_frames
        chunk_end = min( start_frame + ( index + 1 ) * chunk_frames, end_frame )
        plans.append( ChunkPlan(
            index, chunk_start, chunk_end,
            bu_cache.chunk_path_for( intermediate_path, index ),
            is_last=( index == chunk_count - 1 ) ) )
    return plans


def _available_workers():
    """
    The worker ceiling this machine would use given ENOUGH chunks.

    resolve_worker_count clamps to the chunk count, which is the right
    answer once chunks exist but useless for deciding how many to make.
    """
    configured = getattr( betaconfig, 'render_workers', 0 )
    if configured and configured > 0:
        return max( 1, int( configured ) )
    cpu_count = os.cpu_count() or 1
    return max( 1, min( cpu_count // 2 or 1, 8 ) )


def _chunk_frames_for_parallelism( chunk_frames, span_frames, vid_fps,
                                   min_chunk_seconds=15.0 ):
    """
    Shrink the chunk length when a fixed one would starve the workers.

    THE BUG THIS FIXES
    ------------------
    Chunk length was render_chunk_seconds flat, so chunk COUNT fell out
    of the video's duration alone - and workers are capped at the chunk
    count. On a 6-worker box with render_chunk_seconds=180 a 74s video
    got 1 chunk and therefore 1 worker; a 210s video got 2. Measured
    across a real 10-file run, 4 files rendered at 1-4 workers instead of
    6 for no reason but arithmetic: 22.9 minutes, 10.3% of render time
    and 7.1% of the whole run's wall clock, spent single-threading work
    the machine had cores for.

    Each split adds a concat entry and an ffmpeg startup. On irregular
    streams a new worker must also decode up to its first chunk.

    min_chunk_seconds keeps that from going silly on a very short clip:
    below it, per-chunk ffmpeg startup and the concat would start to cost
    more than the parallelism wins.

    Args:
        chunk_frames: The length render_chunk_seconds asked for.
        span_frames: Total frames to render.
        vid_fps: Frame rate, to convert the floor into frames.
        min_chunk_seconds: Shortest chunk worth making.

    Returns:
        A chunk length in frames, never longer than asked for.
    """
    workers = _available_workers()
    if workers <= 1 or span_frames <= 0:
        return chunk_frames
    # Already enough chunks to fill every worker.
    if span_frames > chunk_frames * workers:
        return chunk_frames
    floor_frames = max( 1, int( round( min_chunk_seconds * vid_fps ) ) )
    wanted = max( 1, int( math.ceil( span_frames / workers ) ) )
    return max( floor_frames, min( chunk_frames, wanted ) )


def resolve_worker_count( chunk_count ):
    """
    How many chunks to render at once.

    betaconfig.render_workers of 0 means auto: one worker per two CPUs,
    clamped to [1, 8] and never more than there are chunks. Two CPUs per
    worker because each worker runs both a Python compositing loop and
    an x264 encoder, and oversubscribing them makes every chunk slower
    without finishing any sooner.

    Args:
        chunk_count: How many chunks this render has.

    Returns:
        A positive int.
    """
    configured = getattr( betaconfig, 'render_workers', 0 )
    if configured and configured > 0:
        return max( 1, min( int( configured ), chunk_count ) )
    cpu_count = os.cpu_count() or 1
    return max( 1, min( cpu_count // 2 or 1, 8, chunk_count ) )


def available_memory_bytes( meminfo_path='/proc/meminfo' ):
    """
    Memory a new process can have without swapping (Linux MemAvailable),
    or None where that cannot be read (other platforms, or a kernel
    without the field). Swap is deliberately not counted: a render
    pushed into swap crawls, and 4 GiB of swap did not stop the
    out-of-memory kills described in memory_worker_cap anyway.
    """
    try:
        with open( meminfo_path, 'r', encoding='ascii' ) as handle:
            for line in handle:
                if line.startswith( 'MemAvailable:' ):
                    return int( line.split()[1] ) * 1024
    except ( OSError, ValueError, IndexError ):
        return None
    return None


def memory_worker_cap( frame_width, frame_height, available_bytes ):
    """
    ( cap, per_worker_bytes ): how many render workers fit in memory at
    this frame size, or ( None, None ) when the cap does not apply.

    WHY THIS EXISTS. Worker count came from CPU count alone. A 16-CPU
    laptop with 15 GiB of RAM (Ryzen 9 5900HS, RTX 3070 Laptop) got 8
    workers for a 4096x2160 file, and the kernel's out-of-memory killer killed betatv
    twice, about 25 frames per worker into the render (python held 5.4
    and 4.2 GB; the GPU driver also failed an allocation and one chunk
    encoder segfaulted). The 1080p file before it rendered fine with
    the same 8. Every worker holds its own decoder, frames in flight
    and ffmpeg encoder, all of which grow with the pixel count.

    The cost model is render_worker_mb_per_megapixel times the frame's
    megapixels per worker, plus render_memory_reserve_mb kept free for
    everything else on the machine. UNCERTAIN: the shipped 200 MB per
    megapixel is a lower bound read off those two kills (8 workers at
    8.85 MP exhausted roughly 14 GiB, so at least ~1.75 GiB each), not a
    measurement of one worker. Raise it if a render is still killed;
    a run's stats row records what the cap saw so it can be tuned.

    Option not taken: watching free memory and starting workers one at
    a time. It adapts to any encoder, but free memory moves for reasons
    that have nothing to do with the render, and a gate that guesses
    wrong stalls or overcommits silently. A fixed per-pixel cost is
    wrong in a way the log states.

    Args:
        frame_width, frame_height: The source frame size in pixels.
        available_bytes: available_memory_bytes(), or None if unknown.
    """
    mb_per_megapixel = getattr( betaconfig, 'render_worker_mb_per_megapixel', 200 )
    if not mb_per_megapixel or available_bytes is None or not ( frame_width and frame_height ):
        return None, None
    reserve_bytes = getattr( betaconfig, 'render_memory_reserve_mb', 2048 ) * 1024 * 1024
    megapixels = frame_width * frame_height / 1e6
    per_worker_bytes = int( mb_per_megapixel * megapixels * 1024 * 1024 )
    usable_bytes = available_bytes - reserve_bytes
    return max( 1, usable_bytes // max( 1, per_worker_bytes ) ), per_worker_bytes


def plan_worker_count( chunk_count, frame_width, frame_height, available_bytes, logger ):
    """
    The render's worker count: the CPU-based count from
    resolve_worker_count, lowered to what memory holds at this frame
    size. The cap applies to an explicit render_workers too, with a
    warning, because the alternative is a SIGKILL that leaves nothing
    in the log.

    Returns:
        ( worker_count, memory_cap_or_None ).
    """
    by_cpu = resolve_worker_count( chunk_count )
    cap, per_worker_bytes = memory_worker_cap( frame_width, frame_height, available_bytes )
    if cap is None:
        logger.debug( "render: no memory cap on workers (%s)"%(
            "MemAvailable unknown on this platform" if available_bytes is None
            else "render_worker_mb_per_megapixel is off" ) )
        return by_cpu, None
    detail = ( "%.1f GiB available, %.1f GiB kept in reserve, about %.1f GiB per worker at %dx%d"%(
        available_bytes / 2**30, getattr( betaconfig, 'render_memory_reserve_mb', 2048 ) / 1024,
        per_worker_bytes / 2**30, frame_width, frame_height ) )
    if cap >= by_cpu:
        logger.debug( "render: memory allows %d worker(s), more than the %d used (%s)"%(
            cap, by_cpu, detail ) )
        return by_cpu, cap
    if getattr( betaconfig, 'render_workers', 0 ):
        logger.warning( "render: render_workers asks for %d but memory holds %d; using %d (%s)"%(
            by_cpu, cap, cap, detail ) )
    else:
        logger.info( "render: memory caps workers at %d of %d (%s)"%( cap, by_cpu, detail ) )
    return cap, cap


def _encoder_threads( worker_count ):
    """x264 threads per worker, so N workers do not oversubscribe the box."""
    cpu_count = os.cpu_count() or 1
    return max( 1, cpu_count // max( 1, worker_count ) )


def decode_threads( worker_count ):
    """
    Decoder threads per render worker, from render_decode_threads: None
    leaves OpenCV's own (one per core, for every worker), 0 shares the
    cores out (cores / workers), a number is used as given. Returns None
    for OpenCV's own. See betautils_video.open_capture_with_threads.
    """
    configured = getattr( betaconfig, 'render_decode_threads', None )
    if configured is None:
        return None
    if configured == 0:
        return _encoder_threads( worker_count )
    return max( 1, int( configured ) )


# ---------------------------------------------------------------------------
# Box windowing
# ---------------------------------------------------------------------------

def track_key( box ):
    """
    The key that identifies one tracked OBJECT across samples.

    Both parts are required. _track_id restarts from 0 for every label,
    so id 0 means "the first breast track" and "the first covered_vulva
    track" at the same time - on a real cache one id carried two boxes
    at 150 separate instants, a breast at (571,42) and a covered_vulva at
    (617,446). Interpolating between those two would slide a censor
    across the body.
    """
    return ( box.get( 'label' ), box.get( '_track_id' ) )


def build_motion_index( boxes ):
    """
    Per-object timelines, so a frame between two samples can be
    interpolated instead of holding the earlier sample's geometry.

    WHY THIS EXISTS
    ---------------
    Detection samples at video_censor_fps; the render writes every source
    frame. On a 60fps source sampled at 9fps that is 6.67 output frames
    per sample, so each box position is held for ~6.7 frames and then
    jumps. Measured on a real 640m cache (longest breast track, 152
    samples) the jump between consecutive samples was 5.1px median,
    10.4px p90, 14.1px max - an edge teleporting five pixels nine times a
    second, frozen in between.

    That is the flicker that survived every blur change, and it could
    not have been fixed by any of them: strength, method and the edge
    margin all change what FILLS the box, while this moves the box's
    boundary. position_smoothing could not fix it either, because it
    smooths between SAMPLES, not between output frames - it makes the
    jump smaller without making it less sudden.

    Args:
        boxes: Every renderable box, sorted by 'start'. Not mutated.

    Returns:
        {track_key: [box, ...]} with each timeline sorted by 't'. Objects
        with a single sample are omitted: there is nothing to interpolate
        between, and leaving them out keeps the per-frame lookup small.
    """
    grouped = {}
    for box in boxes:
        if box.get( 't' ) is None:
            continue
        grouped.setdefault( track_key( box ), [] ).append( box )

    timelines = {}
    for key, entries in grouped.items():
        if len( entries ) < 2:
            continue
        entries.sort( key=lambda entry: entry['t'] )
        # The timestamps are kept as their own list so the per-frame
        # lookup can bisect them directly. Rebuilding that list inside
        # the frame loop would make the render O(boxes) per box per
        # frame, which on a long video is the whole cost of the pass.
        timelines[key] = ( [ entry['t'] for entry in entries ], entries )
    return timelines


def _interpolated_geometry( earlier, later, current_time ):
    """
    Linearly blended x/y/w/h between two samples of one object.

    Returns None when the two samples are not adjacent in time in a way
    worth blending - see interpolate_boxes_for_frame for the rules.
    """
    span = later['t'] - earlier['t']
    if span <= 0:
        return None
    fraction = ( current_time - earlier['t'] ) / span
    if fraction <= 0:
        return None
    if fraction > 1:
        # Past the later sample there is nothing to blend toward, so the
        # caller holds what it has rather than extrapolating along a path
        # no detector confirmed.
        return None
    # Note the guard above is > 1, not >= 1. fraction == 1 means this frame
    # lands exactly on the later sample, and the right answer there is the
    # later sample's geometry. Bailing out instead snapped the rectangle
    # back to the EARLIER position on that one frame - a full-interval jump
    # backwards, once per sample, which is the flicker signature this
    # function exists to remove.
    blended = dict( earlier )
    for key in ( 'x', 'y', 'w', 'h' ):
        blended[key] = int( round( earlier[key]
                                   + fraction * ( later[key] - earlier[key] ) ) )
    # Clamp exactly as tracking does, so a blend can never push the box
    # past the frame and hand censor_image a mask wider than its region.
    width = earlier.get( '_vid_w' )
    height = earlier.get( '_vid_h' )
    if width and height:
        blended['x'] = max( 0, min( blended['x'], width - 1 ) )
        blended['y'] = max( 0, min( blended['y'], height - 1 ) )
        blended['w'] = max( 1, min( blended['w'], width - blended['x'] ) )
        blended['h'] = max( 1, min( blended['h'], height - blended['y'] ) )
    blended['_motion_interpolated'] = True
    return blended


def interpolate_boxes_for_frame( live_boxes, timelines, current_time, max_span,
                                 max_collapse_growth=1.15, size_window=None ):
    """
    Replace each live box with its geometry AT this frame's time.

    The style, seed and reference size all come from the EARLIER sample,
    so nothing about the censor's appearance changes mid-slide: only the
    rectangle moves. A style that changed here would be the flicker this
    is meant to remove.

    Rules, each of which exists to avoid inventing motion:
      - Only between two real samples of the SAME object, identified by
        (label, _track_id).
      - Only when the two samples are at most max_span apart. Across a
        longer hole the object genuinely was not seen, and sliding
        through it would draw a censor along a path nobody detected.
      - Never extrapolated. Before the first sample or after the last,
        the box holds, which is the old behaviour.

    Args:
        live_boxes: Boxes live at current_time.
        timelines: From build_motion_index.
        current_time: This frame's timestamp in seconds.
        max_span: Longest sample-to-sample gap to blend across, seconds.
        max_collapse_growth: Collapse two live samples of one object into
            one box when their union is no more than this multiple of the
            larger box. 1.0 disables the collapse.
        size_window: Hold each track's rectangle at the largest size it
            was sampled at within this many seconds either side, or for
            the whole track when 0. None disables size stabilisation.
            See _stabilise_sizes for what it costs and buys.

    Returns:
        A new list. NOT the same length as the input: overlapping samples
        of one object are collapsed to a single box when they are close
        enough. Boxes that cannot be interpolated are passed through
        unchanged (the same dict object), so nothing here is mutated.
    """
    if not timelines:
        return live_boxes

    # One box per tracked object per frame, and that one is the blend.
    #
    # This is the part that actually removes the pulsing. time_safety
    # makes each box live for LONGER than the sampling interval (0.17s
    # against 0.111s here, 153% coverage), so for a majority of output
    # frames TWO consecutive samples of the same object are live at once.
    # Measured on a real cache: 66 of 120 frames had two live. The blur
    # overlap strategy then unions them, and the rendered rectangle grows
    # and shrinks as the overlap comes and goes - 78x86, 78x87, 77x86,
    # 79x91 on consecutive frames, oscillating at the sample rate.
    #
    # That is the flicker. Drawing only the interpolated geometry of the
    # latest sample at or before this frame gives one rectangle that
    # moves smoothly instead of two that overlap intermittently.
    #
    # Coverage IS reduced, and the first version of this comment claimed
    # otherwise on the strength of a one-track slice. Measured properly,
    # with real pixel masks over a 120fps/9fps cache at growth 1.15: 561k
    # pixels the old behaviour censored go uncovered, 34% of them inside
    # the nearest real detection rather than union margin, up to 4012px on
    # one frame. The collapse is not free. render_motion_size_window is
    # what pays it back - see _stabilise_sizes.
    #
    # It is also worse while the object is moving fast.
    #
    # When two live samples nearly coincide, their union is a couple of
    # pixels wider than either and collapsing to one loses nothing. When
    # the object is moving fast they straddle the motion, and the union
    # covers the whole swept path. That extra area is a real safety
    # margin: if the blend is even slightly behind the subject, the union
    # still covered her. Measured worst case on a real cache, collapsing
    # unconditionally gave up 8265px on one fast-motion frame.
    #
    # So collapse only where it is free. Pulsing is what the eye notices
    # on a near-still subject; during fast motion the motion itself masks
    # it, which is exactly where the margin is kept instead.
    grouped = {}
    passthrough = []
    for box in live_boxes:
        key = track_key( box )
        if key not in timelines or box.get( 't' ) is None:
            passthrough.append( box )
            continue
        grouped.setdefault( key, [] ).append( box )

    collapsed = []
    for key, group in grouped.items():
        if len( group ) == 1:
            collapsed.append( group[0] )
            continue
        union_x0 = min( entry['x'] for entry in group )
        union_y0 = min( entry['y'] for entry in group )
        union_x1 = max( entry['x'] + entry['w'] for entry in group )
        union_y1 = max( entry['y'] + entry['h'] for entry in group )
        union_area = ( union_x1 - union_x0 ) * ( union_y1 - union_y0 )
        largest = max( entry['w'] * entry['h'] for entry in group )
        if largest > 0 and union_area <= largest * max_collapse_growth:
            # The survivor must be the latest sample AT OR BEFORE this
            # frame, not simply the latest in the group. time_safety makes
            # a sample live before its own timestamp, so the newest live
            # sample is usually still in the future, and the blend loop
            # below skips anything with t >= current_time. Keeping that one
            # therefore froze the rectangle at the future sample's
            # position: x went 100, 101, 105, 105, 105, 105 across six
            # frames - the area oscillation gone but a 4px positional jump
            # and a five-frame freeze put in its place, which is the
            # teleporting this function exists to remove.
            eligible = [ entry for entry in group if entry['t'] <= current_time ]
            collapsed.append( max( eligible or group,
                                   key=lambda entry: entry['t'] ) )
        else:
            collapsed.extend( group )
    live_boxes = passthrough + collapsed

    output = []
    for box in live_boxes:
        timeline = timelines.get( track_key( box ) )
        sample_time = box.get( 't' )
        if not timeline or sample_time is None or sample_time >= current_time:
            output.append( box )
            continue
        times, entries = timeline
        # The next real sample of this object after the one being shown.
        # bisect_right skips every entry sharing this timestamp, which is
        # what we want: two boxes at one instant are two objects, not a
        # step in time.
        index = bisect.bisect_right( times, sample_time )
        later = entries[index] if index < len( entries ) else None
        if later is None or later['t'] - sample_time > max_span:
            output.append( box )
            continue
        blended = _interpolated_geometry( box, later, current_time )
        output.append( blended if blended is not None else box )

    if size_window is not None:
        output = _stabilise_sizes( output, timelines, size_window )
    return output


def _stabilise_sizes( live_boxes, timelines, size_window ):
    """
    Hold each track's rectangle at a constant size, centred where the
    interpolation put it.

    WHY, AND WHAT IT COSTS
    ----------------------
    Sliding the box and collapsing overlaps removes most of the pulsing,
    but not all of it, and the collapse pays for what it removes: the
    union of two live samples covers area that one interpolated box does
    not. Measured on a real 120fps/9fps cache, at
    render_motion_collapse_max_growth 1.15, 561k pixels that the old
    behaviour censored went uncovered, and 34% of those were inside the
    nearest real detection rather than union margin - up to 4012px on one
    frame. That is a coverage regression, not a cosmetic change.

    Holding a track's size at the largest it was sampled at fixes both
    ends at once, because the box is then never smaller than any sample
    in range. size_window bounds how far in time that maximum is taken
    from, and it is a straight dial between coverage and censored area.
    Measured over the whole slice, against the old held behaviour:

        size_window   lost detected px   worst frame   area p99   area
        None (off)              531339          4055        151    -1.7%
        0.25s                   352260          2521        126    -0.0%
        0.5s                    298985          2521         80    +1.3%
        1.0s                    219475          2488         72    +4.0%
        2.0s                    153016          2111         68    +7.4%
        0 (whole track)          48652          2089          0   +20.2%

    0.25s is the default because it buys a third of the lost coverage
    back for no measurable extra area. The whole track is the best
    coverage on offer and the only setting that takes the residual size
    pulse to zero, but 20% more blurred area is a judgement about the
    footage rather than a number, so it is opt-in.

    A window also matters for a subject that genuinely changes size - one
    approaching the camera - where a whole-track maximum would hold the
    largest size for the entire track.
    """
    stabilised = []
    for box in live_boxes:
        key = track_key( box )
        timeline = timelines.get( key )
        sample_time = box.get( 't' )
        if timeline is None or sample_time is None:
            stabilised.append( box )
            continue
        # Every box gets its own size guarantee, including both boxes of a
        # track the collapse declined to merge. An earlier version skipped
        # a track after its first box, so on exactly the fast-motion frames
        # where two survive - where coverage matters most - the second one
        # kept whatever size its sample had.
        times, entries = timeline
        if size_window <= 0:
            selected = entries
        else:
            low = bisect.bisect_left( times, sample_time - size_window )
            high = bisect.bisect_right( times, sample_time + size_window )
            selected = entries[low:high] or entries
        width = max( entry['w'] for entry in selected )
        height = max( entry['h'] for entry in selected )
        if width <= box['w'] and height <= box['h']:
            stabilised.append( box )
            continue
        # Grow around the interpolated centre, so the box tracks the
        # subject's position while its size stays put.
        centre_x = box['x'] + box['w']/2.0
        centre_y = box['y'] + box['h']/2.0
        grown = dict( box )
        grown['w'] = width
        grown['h'] = height
        grown['x'] = int( round( centre_x - width/2.0 ) )
        grown['y'] = int( round( centre_y - height/2.0 ) )
        frame_w = box.get( '_vid_w' )
        frame_h = box.get( '_vid_h' )
        if frame_w and frame_h:
            grown['x'] = max( 0, min( grown['x'], frame_w - 1 ) )
            grown['y'] = max( 0, min( grown['y'], frame_h - 1 ) )
            grown['w'] = max( 1, min( grown['w'], frame_w - grown['x'] ) )
            grown['h'] = max( 1, min( grown['h'], frame_h - grown['y'] ) )
        grown['_motion_size_stabilised'] = True
        stabilised.append( grown )
    return stabilised


def boxes_for_chunk( boxes, chunk_start_time ):
    """
    Split the box list into "already live" and "starts later" at a time.

    A censored region with a long time_safety or interpolation tail can
    span a chunk boundary, so a chunk cannot assume it starts with
    nothing live. Both ends of a box's interval are inclusive here.

    Args:
        boxes: Every box for the video, sorted by 'start' ascending.
        chunk_start_time: The frame time to partition at, in seconds.

    Returns:
        A (live, pending) pair. Neither list is mutated by the renderer;
        both are views onto the caller's box dicts, shared read-only
        across workers.
    """
    live = []
    pending = []
    for box in boxes:
        if box['start'] > chunk_start_time:
            pending.append( box )
        elif box['end'] >= chunk_start_time:
            live.append( box )
    return live, pending


# ---------------------------------------------------------------------------
# Chunk rendering
# ---------------------------------------------------------------------------

def _ffmpeg_prints_errors_only():
    """
    Whether render ffmpeg runs at -loglevel error, so anything it prints
    is an error. debug_mode bit 1 turns that off and ffmpeg prints its
    normal chatter, which is not worth a warning.
    """
    return not ( getattr( betaconfig, 'debug_mode', 0 ) & 1 )


def _ffmpeg_base_command():
    """The ffmpeg prefix every render command shares."""
    if not _ffmpeg_prints_errors_only():
        return [ 'ffmpeg', '-y' ]
    return [ 'ffmpeg', '-y', '-loglevel', 'error' ]


def ffmpeg_error_line( text, keyword=None ):
    """
    The line of ffmpeg's stderr that says what went wrong: the first one
    naming `keyword` (usually the encoder), else the first line. ffmpeg's
    LAST line is usually a generic consequence ("Nothing was written into
    output file") rather than the cause ("Cannot load libcuda.so.1").

    Lived in betabench until the render needed it too; betabench now
    imports it from here.
    """
    lines = [ line.strip() for line in text.strip().splitlines() if line.strip() ]
    if keyword:
        for line in lines:
            if keyword.lower() in line.lower():
                return line
    return lines[0] if lines else None


_STDERR_LINE_BREAK = re.compile( rb'[\r\n]' )


class FfmpegStderr:
    """
    One ffmpeg process's stderr, drained on a thread, with its first and
    last lines kept.

    Render ffmpeg used to inherit the terminal's stderr, so its reason for
    failing never reached betasuite.log. Two 4K files in one run
    each lost one chunk to an encoder that quit within seconds, three
    attempts running, and all the log could say was BrokenPipeError: the
    encoder's own message went to a terminal nobody kept.

    Drained on a thread rather than read after wait(): a pipe nobody
    reads blocks ffmpeg once the OS buffer fills (64 KB on Linux), and the
    chunk writer, blocked on ffmpeg's stdin, would wait forever. A temp
    file beside the output (what betabench does for its throwaway
    encodes) was the other option, rejected because a killed run would
    leave it in the output folder for resume and cleanup to trip over.

    Bounded: with debug_mode bit 1 ffmpeg prints a progress line twice a
    second for the whole encode, so only the first HEAD_LINES (where the
    cause usually is) and the last TAIL_LINES are kept, and \\r counts as
    a line break because the progress line rewrites itself with it.
    """
    HEAD_LINES = 10
    TAIL_LINES = 30
    MAX_LINE_BYTES = 4096

    def __init__( self, stream ):
        self._head = []
        self._tail = collections.deque( maxlen=self.TAIL_LINES )
        self.line_count = 0
        self._thread = threading.Thread( target=self._drain, args=( stream, ),
                                         name='ffmpeg-stderr', daemon=True )
        self._thread.start()

    def _keep( self, raw ):
        line = raw.decode( 'utf-8', 'replace' ).strip()
        if not line:
            return
        self.line_count += 1
        if len( self._head ) < self.HEAD_LINES:
            self._head.append( line )
        else:
            self._tail.append( line )

    def _drain( self, stream ):
        pending = b''
        try:
            while True:
                block = stream.read1( 65536 )
                if not block:
                    break
                pending += block
                parts = _STDERR_LINE_BREAK.split( pending )
                pending = parts.pop()
                for part in parts:
                    self._keep( part )
                # A line with no break past MAX_LINE_BYTES keeps its start
                # and drops the rest: ffmpeg never writes one, so this is
                # only a bound on memory, not a case worth reassembling.
                if len( pending ) > self.MAX_LINE_BYTES:
                    self._keep( pending[:self.MAX_LINE_BYTES] )
                    pending = b''
            if pending:
                self._keep( pending )
        except ( OSError, ValueError ):
            pass
        finally:
            try:
                stream.close()
            except OSError:
                pass

    def finish( self, timeout_seconds=10.0 ):
        """
        Wait for the drain to reach end of stream. Call once the process
        has exited; safe to call more than once.
        """
        self._thread.join( timeout_seconds )
        return self

    def lines( self ):
        """The kept lines in order, with a marker where some were dropped."""
        dropped = self.line_count - len( self._head ) - len( self._tail )
        middle = [ '... %d line(s) not kept ...'%( dropped, ) ] if dropped > 0 else []
        return self._head + middle + list( self._tail )

    def error_line( self, keyword=None ):
        """The kept line that best says what went wrong; see ffmpeg_error_line."""
        return ffmpeg_error_line( '\n'.join( self._head + list( self._tail ) ), keyword )


_CRASH_SIGNALS = frozenset( getattr( signal, name ) for name in
                            ( 'SIGSEGV', 'SIGBUS', 'SIGILL', 'SIGFPE', 'SIGABRT' )
                            if hasattr( signal, name ) )


def describe_exit_status( returncode ):
    """
    How a process ended, in words: 'exited 1', 'crashed (SIGSEGV)',
    'was killed (SIGKILL)'.

    A negative returncode is a signal, and printing it as "exited -11"
    hid the one fact that mattered in a 4K out-of-memory render: a chunk encoder
    segfaulted when the GPU driver ran out of host memory, and ffmpeg
    prints nothing when it segfaults, so the signal is the whole story.
    """
    if returncode is not None and returncode < 0:
        number = -returncode
        try:
            name = signal.Signals( number ).name
        except ValueError:
            name = "signal %d"%( number, )
        if number in _CRASH_SIGNALS:
            return "crashed (%s)"%( name, )
        return "was killed (%s)"%( name, )
    return "exited %d"%( returncode, )


def describe_ffmpeg_failure( returncode, captured_stderr, keyword=None ):
    """'ffmpeg exited N: <the line that says why>', or just how it ended when ffmpeg said nothing."""
    line = captured_stderr.error_line( keyword ) if captured_stderr is not None else None
    reason = "ffmpeg %s"%( describe_exit_status( returncode ), )
    return "%s: %s"%( reason, line ) if line else reason


def _command_codec( command ):
    """The encoder a command actually asks for (the value after -c:v), or None."""
    for index, argument in enumerate( command[:-1] ):
        if argument == '-c:v':
            return command[index + 1]
    return None


def _log_ffmpeg_stderr( logger, what, returncode, captured_stderr ):
    """
    Put what ffmpeg printed into the log file.

    Everything kept goes in at debug, success or failure. A FAILURE's
    reason is already carried by the retry warning and the RenderError,
    so it gets no second warning here. A SUCCESS that printed anything at
    -loglevel error is degraded but proceeding, which is a warning; under
    debug_mode the same output is ordinary chatter and stays at debug.
    """
    lines = captured_stderr.lines()
    if not lines:
        return
    logger.debug( "%s: ffmpeg exited %d, stderr (%d line(s)):\n  %s"%(
        what, returncode, captured_stderr.line_count, '\n  '.join( lines ) ) )
    if returncode == 0 and _ffmpeg_prints_errors_only():
        logger.warning( "%s: ffmpeg succeeded but reported: %s"%(
            what, captured_stderr.error_line() ) )


def _run_ffmpeg( command ):
    """
    Run an ffmpeg command that needs no stdin to completion.

    Returns:
        ( returncode, FfmpegStderr, first video packet count or None ).
    """
    with subprocess.Popen( command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE ) as process:
        captured_stderr = FfmpegStderr( process.stderr )
        frames = final_count = None
        try:
            # Mux progress arrives periodically. Only the final record
            # is authoritative, even if the process exits successfully.
            for line in process.stdout:
                bu_signals.check()
                key, _, value = line.strip().partition( b'=' )
                if key == b'frame' and value.isdigit():
                    frames = int( value )
                elif key == b'progress':
                    if value == b'end':
                        final_count = frames
                    frames = None
            process.wait()
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            captured_stderr.finish()
        return process.returncode, captured_stderr, final_count


# x264 preset names mapped onto NVENC's p1 (fastest) to p7 (best), so a
# preset written for x264, including preview's 'ultrafast', still means
# something to NVENC instead of failing the encode.
X264_TO_NVENC_PRESET = {
    'ultrafast': 'p1', 'superfast': 'p1', 'veryfast': 'p1', 'faster': 'p2',
    'fast': 'p3', 'medium': 'p4', 'slow': 'p5', 'slower': 'p6',
    'veryslow': 'p7', 'placebo': 'p7',
}


def encoder_options( codec, quality, preset, threads ):
    """
    The codec arguments of one chunk encode.

    x264 takes quality as CRF and its thread count as -threads. NVENC has
    no CRF: handed -crf it ignores it without an error and encodes at its
    default bitrate. Its quality therefore goes in as constant quality
    (-cq) with the bitrate cap off (-b:v 0), the nearest NVENC
    equivalent. The two scales do not line up number for number;
    `betabench encode` measures which cq matches a given crf. NVENC
    encodes on the GPU, so -threads does not apply to it.

    Args:
        codec: ffmpeg encoder name, e.g. 'libx264' or 'h264_nvenc'.
        quality: CRF for x264, cq for NVENC. Lower is better.
        preset: The encoder's preset; x264 names are translated for NVENC.
        threads: Encoder threads, for CPU encoders.

    Returns:
        A list of ffmpeg arguments.
    """
    if codec in NVENC_CODECS:
        return [ '-c:v', codec,
                 '-preset', X264_TO_NVENC_PRESET.get( str( preset ), str( preset ) ),
                 '-rc', 'vbr', '-cq', str( quality ), '-b:v', '0' ]
    return [ '-c:v', codec,
             '-crf', str( quality ),
             '-preset', str( preset ),
             '-threads', str( threads ) ]


def _chunk_encode_command( tmp_path, vid_w, vid_h, vid_fps, preset, encoder_threads,
                           codec=None, quality=None ):
    """
    The ffmpeg command that encodes raw BGR frames from stdin into one chunk.

    Every chunk pads both dimensions up to even numbers here, at encode
    time, so all chunks share one set of stream parameters and their
    concatenation can be stream-copied instead of re-encoded.

    Args:
        tmp_path: Where the chunk is written.
        vid_w, vid_h: Frame size of the raw input.
        vid_fps: Frame rate of the raw input.
        preset: Encoder preset.
        encoder_threads: Encoder threads, for CPU encoders.
        codec: ffmpeg encoder; default betaconfig.encode_video_codec.
            `betabench encode` passes its own to time other encoders
            through this same command.
        quality: CRF (or NVENC cq); default betaconfig.encode_crf.

    Returns:
        A list of ffmpeg arguments.
    """
    if codec is None:
        codec = getattr( betaconfig, 'encode_video_codec', 'libx264' )
    if quality is None:
        quality = getattr( betaconfig, 'encode_crf', 17 )
    return ( _ffmpeg_base_command()
             + [ '-f', 'rawvideo', '-vcodec', 'rawvideo',
                 '-s', '%dx%d' % ( vid_w, vid_h ),
                 '-pix_fmt', 'bgr24',
                 '-r', '%.6f' % vid_fps,
                 '-i', '-',
                 '-an' ]
             + encoder_options( codec, quality, preset, encoder_threads )
             + [ '-pix_fmt', 'yuv420p',
                 '-vf', 'pad=ceil(iw/2)*2:ceil(ih/2)*2',
                 tmp_path ] )


def _write_chunk_metadata( plan, frames_written, ended_at_eof=False ):
    """
    Record a completed chunk's real frame count beside it.

    ended_at_eof marks a last chunk that was accepted short because the
    file really ended there, so a resume can honour that verdict instead
    of re-rendering the chunk to reach it again.
    """
    bu_hash.write_json_plain( {
        'index': plan.index,
        'start_frame': plan.start_frame,
        'end_frame': plan.end_frame,
        'expected_frames': plan.expected_frames,
        'frames_written': frames_written,
        'ended_at_eof': bool( ended_at_eof ),
    }, plan.meta_path )


def eof_shortfall_tolerance( vid_fps ):
    """
    Frames a last chunk may come up short and still be routine.

    OpenCV derives an MKV's frame count from its duration, and the
    duration includes the stream's start offset, so a file that starts at
    0.067s over-reports by about two frames. One second's worth covers
    that rounding with room to spare; a bigger gap is not explained by it.
    """
    return max( 1, int( math.ceil( vid_fps or 0 ) ) )


def chunk_is_complete( plan, verify_frame_counts=True ):
    """
    Whether a previous run already produced a trustworthy chunk.

    Checks three things, because the container check alone cannot see
    the failure that matters most: a chunk whose decode died halfway is
    a perfectly valid video file that is simply too short, and previously
    it was promoted, trusted on resume, and silently truncated the
    output.

    Args:
        plan: The ChunkPlan to check.
        verify_frame_counts: When False, only the container check runs.
            betaconfig.render_verify_frame_counts.

    Returns:
        True when the chunk can be reused as-is.
    """
    if not os.path.exists( plan.path ):
        return False
    if not bu_video.probe_video_ok( plan.path ):
        return False
    if not verify_frame_counts:
        return True
    if not os.path.exists( plan.meta_path ):
        # Written by an older build, or the metadata was lost. Re-render
        # rather than trust a count nobody recorded.
        return False
    try:
        metadata = bu_hash.read_json_plain( plan.meta_path )
    except Exception:
        return False
    written = metadata.get( 'frames_written' )
    expected = metadata.get( 'expected_frames' )
    if written == expected:
        return True
    # A last chunk accepted short at the real end of the file. Before this
    # was recorded, every resume re-rendered that chunk only to accept the
    # same shortfall again. Only the last chunk, only when the verdict was
    # recorded, and only for the plan it was recorded against.
    return bool( plan.is_last and metadata.get( 'ended_at_eof' )
                 and expected == plan.expected_frames
                 and isinstance( written, int ) and 0 < written < expected )


def _motion_settings( source ):
    """
    Whether to interpolate box geometry between samples, and how far.

    Default span is two sampling intervals: long enough to cover the
    normal sample-to-sample step plus one missed detection, short enough
    that a real absence is held rather than slid through.
    """
    enabled = getattr( betaconfig, 'render_motion_interpolation', True )
    sample_fps = getattr( betaconfig, 'video_censor_fps', 9 ) or 9
    span = getattr( betaconfig, 'render_motion_max_span_seconds', None )
    if span is None:
        span = 2.0 / sample_fps
    growth = getattr( betaconfig, 'render_motion_collapse_max_growth', 1.15 )
    # Default 0.25s, which on a real 120fps/9fps cache cut the detected
    # pixels the collapse gave up by 34% (528k -> 350k) and worst-frame
    # loss by 38% (4055 -> 2521px) for -0.1% area - free, within
    # measurement noise. Larger windows keep buying coverage but start
    # charging for it, up to the whole track (0) at 51k lost and +20.1%
    # area. That last one is the best coverage available here, but 20% more
    # blurred area is a judgement about the footage, not a number, so it is
    # a setting rather than the default. See _stabilise_sizes.
    window = getattr( betaconfig, 'render_motion_size_window_seconds', 0.25 )
    return ( bool( enabled ), float( span ), float( growth ),
             None if window is None else float( window ) )


def chunk_failure_reason( returncode, frames_written, write_error, captured_stderr, codec ):
    """
    Why one chunk attempt failed, or None when it did not.

    BUG FIX: when the encoder quits mid-chunk, the next frame write raises
    BrokenPipeError, and that consequence used to be the whole report.
    One 4K AV1 file logged "render chunk 5 failed after 3
    attempt(s): BrokenPipeError(32, 'Broken pipe')" while ffmpeg's exit
    status went unread and its message went to the terminal. An encoder
    that exited non-zero is the cause, so its exit code and the line
    naming the encoder lead. A frame-loop error other than the broken
    pipe is kept beside it, because then two separate things went wrong.

    Args:
        returncode: The encoder's exit status, None if it never started.
        frames_written: Frames handed to the encoder before the end.
        write_error: The exception the frame loop raised, or None.
        captured_stderr: The encoder's FfmpegStderr, or None.
        codec: The encoder the command asked for, to find its own line.
    """
    if returncode not in ( None, 0 ):
        reason = "ffmpeg %s after %d frame(s) written"%( describe_exit_status( returncode ),
                                                          frames_written )
        line = captured_stderr.error_line( codec ) if captured_stderr is not None else None
        if line:
            reason += ": " + line
        if write_error is not None and not isinstance( write_error, BrokenPipeError ):
            reason += "; the frame loop also raised %r"%( write_error, )
        return reason
    if write_error is not None:
        return repr( write_error )
    return None


class _RenderDecoders:
    """One exclusive cursor per active worker, including out-of-order starts.

    Take the nearest idle predecessor. Each forward cursor traverses
    the source at most once in a successful run, regardless of chunk
    count. A failed attempt discards its cursor and can replay the prefix.
    """

    def __init__( self, workers, seek ):
        self.idle = [ ( 0, None ) ] * workers
        self.seek = seek
        self.lock = threading.Lock()

    def take( self, start ):
        with self.lock:
            index = max( range( len( self.idle ) ),
                         key=lambda i: self.idle[i][0] if self.idle[i][0] <= start else -1 )
            position, capture = self.idle.pop( index )
        if position > start:
            capture.release()
            return 0, None
        return position, capture

    def put( self, position, capture ):
        with self.lock:
            self.idle.append( ( position, capture ) )

    def close( self ):
        for _, capture in self.idle:
            if capture is not None:
                capture.release()


def _grab_at_time( capture, start, fps ):
    # POS_FRAMES echoes the request even after a wrong seek. Verify
    # the actual presentation time after decoding instead.
    try:
        return ( capture.set( cv2.CAP_PROP_POS_FRAMES, start ) and capture.grab()
                 and abs( capture.get( cv2.CAP_PROP_POS_MSEC ) - start * 1000 / fps ) <= 0.001 )
    except cv2.error:
        return False


def _position_capture( source, plan, decoder_threads, decoders, logger ):
    """Return an exclusive capture and whether its first frame is already grabbed."""
    start = plan.start_frame
    position, capture = decoders.take( start ) if decoders else ( 0, None )
    try:
        bu_signals.check()
        if plan.index and position < start and decoders and decoders.seek:
            if capture is None:
                capture = source.open_capture( decoder_threads )
            if _grab_at_time( capture, start, source.vid_fps ):
                bu_signals.check()
                return capture, True
            decoders.seek = False
            logger.warning( "render: could not verify seek to frame %d, replaying from origin"%start )
            capture.release()
            capture = None
        if capture is None:
            # A preview is one chunk. Its original seek defines the
            # window, just as it does for detection and sampling resume.
            capture = source.open_capture( decoder_threads )
            position = start if plan.index == 0 else 0
            if capture.set( cv2.CAP_PROP_POS_FRAMES, position ) is False:
                raise RenderError( "Could not seek to the render window origin" )
        for index in range( position, start ):
            bu_signals.check()
            grabbed = capture.grab()
            bu_signals.check()
            if not grabbed:
                raise RenderError( "Decoder stopped at frame %d before chunk start %d"%(index, start) )
        return capture, False
    except BaseException:
        if capture is not None:
            capture.release()
        raise


def render_one_chunk( plan, source, boxes, preset, encoder_threads, max_retries,
                      retry_backoff, progress, logger, motion_timelines=None, reverse=None,
                      decoder_threads=None, decoders=None ):
    """
    Render one chunk to its own file, retrying on failure.

    Uses one VideoCapture exclusively until the last read.

    Args:
        plan: The ChunkPlan to render.
        source: A betautils_video.VideoSource.
        boxes: Every box for the video, sorted by 'start'. Read-only.
        preset: x264 preset for this run.
        encoder_threads: -threads for this chunk's encoder.
        max_retries: Additional attempts after the first.
        retry_backoff: Seconds between attempts.
        progress: A bu_log.ProgressReporter, or None.
        logger: The shared logger.
        motion_timelines: A prebuilt build_motion_index result covering
            the whole video, shared read-only across workers. None means
            build it here, which every worker would then do redundantly
            over the same box list - correct, just wasteful.
        reverse: A betautils_reverse.ReverseRender for a reverse-mode
            video, or None for normal mode. Read-only, shared.
        decoder_threads: This chunk's decoder thread count, or None for
            OpenCV's own (decode_threads()).
        decoders: The render's cursor pool. Standalone calls replay
            from the window origin.

    Returns:
        The number of frames written.

    Raises:
        RenderError: every attempt failed, or the chunk came out short
            in a position where short means a decode failure.
    """
    tmp_path = bu_cache.temp_sibling( plan.path )
    # Seed from the previous source frame so the loop expires old boxes
    # before admitting newly reached starts, even for windows that fit
    # entirely between frames. Use frame zero when there is no predecessor.
    seed_time = max( 0, plan.start_frame - 1 ) / source.vid_fps
    base_live, base_pending = boxes_for_chunk( boxes, seed_time )
    ( motion_enabled, motion_max_span, motion_collapse_growth,
      motion_size_window ) = _motion_settings( source )
    # Outside the retry loop and outside the frame loop. Measured 35ms over
    # 65k boxes - small, but every chunk and every worker would otherwise
    # redo it over the same immutable list.
    if motion_timelines is None:
        motion_timelines = build_motion_index( boxes ) if motion_enabled else {}
    elif not motion_enabled:
        motion_timelines = {}

    last_error = None
    for attempt in range( 1 + max( 0, max_retries ) ):
        if attempt > 0:
            logger.warning( "render chunk %d: retry %d/%d after %s"%(
                plan.index, attempt, max_retries, last_error ) )
            time.sleep( retry_backoff )

        capture = None
        process = None
        captured_stderr = None
        command = None
        frames_written = 0
        write_error = None
        try:
            capture, grabbed = _position_capture( source, plan, decoder_threads, decoders, logger )
            command = _chunk_encode_command(
                tmp_path, source.width, source.height, source.vid_fps, preset, encoder_threads )
            logger.trace( "render chunk %d command: %s"%(plan.index, ' '.join( command )) )
            process = subprocess.Popen( command, stdin=subprocess.PIPE, stderr=subprocess.PIPE,
                                        **bu_gov_run.child_popen_kwargs() )
            captured_stderr = FfmpegStderr( process.stderr )

            live_boxes = list( base_live )
            pending_boxes = base_pending
            pending_cursor = 0
            frame_index = plan.start_frame

            while frame_index < plan.end_frame:
                bu_signals.check()
                if grabbed:
                    retrieved, frame = capture.retrieve()
                    grabbed = False
                else:
                    retrieved, frame = capture.read()
                if not retrieved or frame is None:
                    break
                current_time = frame_index / source.vid_fps

                if live_boxes:
                    live_boxes = [ box for box in live_boxes if box['end'] >= current_time ]
                # An index cursor rather than pending.pop(0): popping the
                # head of a list is O(n), which on a long video with many
                # boxes made this loop quadratic in the box count.
                while ( pending_cursor < len( pending_boxes )
                        and pending_boxes[pending_cursor]['start'] <= current_time ):
                    live_boxes.append( pending_boxes[pending_cursor] )
                    pending_cursor += 1

                # Slide each box to where it actually is at THIS frame,
                # rather than holding the last sample's rectangle until
                # the next sample replaces it.
                frame_boxes = ( interpolate_boxes_for_frame(
                                    live_boxes, motion_timelines, current_time, motion_max_span,
                                    motion_collapse_growth, motion_size_window )
                                if motion_enabled else live_boxes )
                if reverse is None:
                    frame = bu_censor.censor_img_for_boxes( frame, frame_boxes )
                else:
                    frame_alpha = reverse.frame_alpha( current_time )
                    # Person windows only matter where the frame style is on.
                    window_mask = ( reverse.window_mask( current_time, frame.shape[1], frame.shape[0] )
                                    if frame_alpha > 0 else None )
                    frame = bu_censor.censor_img_reverse(
                        frame, frame_boxes, frame_alpha, reverse.frame_style, window_mask )
                # memoryview avoids copying the whole frame just to hand
                # its bytes to the pipe. Frames from cv2 are contiguous.
                process.stdin.write( memoryview( frame ) if frame.flags['C_CONTIGUOUS']
                                     else frame.tobytes() )
                frames_written += 1
                frame_index += 1
                if progress is not None:
                    progress.advance()
        except bu_signals.Interrupted:
            # Never retried, and never reported as a chunk failure: the
            # user asked to stop, and the already-promoted chunks are
            # what the next run resumes from.
            if process is not None:
                try:
                    process.stdin.close()
                except Exception:
                    pass
                process.wait()
            _remove_quietly( tmp_path )
            raise
        except Exception as err:
            write_error = err
        finally:
            if decoders and capture is not None and frames_written == plan.expected_frames:
                decoders.put( plan.end_frame, capture )
            else:
                if capture is not None:
                    capture.release()
                if decoders:
                    decoders.put( 0, None )
            if process is not None:
                try:
                    process.stdin.close()
                except Exception:
                    pass
                process.wait()
            if captured_stderr is not None:
                captured_stderr.finish()

        returncode = process.returncode if process is not None else None
        if captured_stderr is not None:
            _log_ffmpeg_stderr( logger, "render chunk %d attempt %d"%( plan.index, attempt + 1 ),
                                returncode, captured_stderr )
        failure = chunk_failure_reason( returncode, frames_written, write_error, captured_stderr,
                                        _command_codec( command ) if command else None )
        if failure is not None:
            last_error = failure
            continue
        if not bu_video.probe_video_ok( tmp_path ):
            last_error = "chunk failed the container sanity check"
            continue

        ended_at_eof = False
        if frames_written < plan.expected_frames:
            shortfall = plan.expected_frames - frames_written
            if plan.is_last:
                # The very last chunk may legitimately come up short:
                # container metadata over-reports the frame count on some
                # files (every MKV with a non-zero start time). Accept it,
                # because the file really ends there, and record it. A
                # small gap is routine and goes to the log file; a gap
                # rounding cannot explain is a warning, because a decoder
                # that died near the end looks the same from here.
                ended_at_eof = True
                if shortfall <= eof_shortfall_tolerance( source.vid_fps ):
                    logger.debug( "render chunk %d (last): file ended %d frame(s) before the "
                        "container's estimate (%d of %d), the usual MKV start-offset rounding"%(
                            plan.index, shortfall, frames_written, plan.expected_frames ) )
                else:
                    logger.warning( "render chunk %d (last): decoder stopped %d frame(s) (%.1fs) "
                        "before the container's estimate (%d of %d), more than metadata rounding "
                        "explains. If the source plays past that point, check the end of the output."%(
                            plan.index, shortfall, shortfall / ( source.vid_fps or 1.0 ),
                            frames_written, plan.expected_frames ) )
            else:
                last_error = ( "chunk is %d frame(s) short (%d of %d) and is not the last chunk, so the "
                               "decoder failed mid-file rather than reaching EOF"%(
                                   shortfall, frames_written, plan.expected_frames ) )
                continue

        os.replace( tmp_path, plan.path )  # atomic promote: only now is it trusted
        _write_chunk_metadata( plan, frames_written, ended_at_eof )
        logger.debug( "render chunk %d complete: %d frame(s)"%(plan.index, frames_written) )
        return frames_written

    raise RenderError( "render chunk %d failed after %d attempt(s): %s"%(
        plan.index, max_retries+1, last_error ) )


# ---------------------------------------------------------------------------
# Concatenation
# ---------------------------------------------------------------------------

def concat_chunks( plans, intermediate_path, max_retries, retry_backoff, logger ):
    """
    Concatenate every rendered chunk into the intermediate video.

    Stream copy via ffmpeg's concat demuxer - no re-encode, because the
    chunks are already the final codec at the final settings.

    Args:
        plans: Every ChunkPlan, in order.
        intermediate_path: Where the concatenated video goes.
        max_retries: Additional attempts after the first.
        retry_backoff: Seconds between attempts.
        logger: The shared logger.

    Side effects:
        On success, removes every chunk file, its metadata sidecar, and
        the temporary concat list.

    Raises:
        RenderError: every attempt failed.
    """
    if len( plans ) == 1:
        os.replace( plans[0].path, intermediate_path )
        _remove_quietly( plans[0].meta_path )
        return

    concat_list_path = intermediate_path + '.concat.txt'
    with open( concat_list_path, 'w', encoding='UTF-8' ) as list_file:
        for plan in plans:
            list_file.write( "file '%s'\n"%(os.path.abspath( plan.path )) )

    tmp_path = bu_cache.temp_sibling( intermediate_path )
    command = _ffmpeg_base_command() + [
        '-f', 'concat', '-safe', '0', '-i', concat_list_path, '-c', 'copy', tmp_path ]

    last_error = None
    for attempt in range( 1 + max( 0, max_retries ) ):
        if attempt > 0:
            logger.warning( "chunk concat: retry %d/%d after %s"%(attempt, max_retries, last_error) )
            time.sleep( retry_backoff )
        returncode, captured_stderr, _ = _run_ffmpeg( command )
        _log_ffmpeg_stderr( logger, "chunk concat attempt %d"%( attempt + 1, ),
                            returncode, captured_stderr )
        if returncode != 0:
            last_error = describe_ffmpeg_failure( returncode, captured_stderr )
            continue
        if not bu_video.probe_video_ok( tmp_path ):
            last_error = "concatenated output failed the container sanity check"
            continue
        os.replace( tmp_path, intermediate_path )
        _remove_quietly( concat_list_path )
        for plan in plans:
            _remove_quietly( plan.path )
            _remove_quietly( plan.meta_path )
        return

    raise RenderError( "chunk concatenation failed after %d attempt(s): %s"%(
        max_retries+1, last_error ) )


def _remove_quietly( path ):
    """Delete a path, ignoring the case where it is already gone."""
    try:
        if os.path.exists( path ):
            os.remove( path )
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Audio mux
# ---------------------------------------------------------------------------

def _mux_command( intermediate, original, tmp_path, audio_args, offset, duration ):
    command = _ffmpeg_base_command() + [ '-progress', 'pipe:1', '-i', intermediate ]
    if audio_args:
        if offset > 0:
            command += [ '-ss', '%.6f'%offset ]
        if duration is not None:
            command += [ '-t', duration ]
        command += [ '-i', original ]

    # Matroska usually has no frame count. FFmpeg reports progress for
    # its first video output, so count every rendered packet by copying
    # to a null sink in the same pass, independent of the MP4 cut-off.
    video = [ '-map', '0:v:0', '-c:v', 'copy' ]
    command += video + [ '-f', 'null', '-' ] + video
    if audio_args:
        command += [ '-map', '1:a:0' ] + audio_args
        if duration is None:
            command += [ '-shortest' ]
        elif offset > 0 and 'copy' in audio_args:
            # Seeking may return only pre-roll. Drop packets ending
            # before the slice, but keep one straddling its start.
            command += [ '-bsf:a', "noise=drop='lte(pts+duration,0)'" ]
    return command + [ tmp_path ]


def _mux_attempt( intermediate, original, tmp_path, audio_args, offset, logger, label ):
    """Return an error unless the MP4 indexes the entire stream copy."""
    duration = None
    while True:
        bu_signals.check()
        command = _mux_command( intermediate, original, tmp_path, audio_args, offset, duration )
        logger.trace( "final mux command: %s"%(' '.join( command )) )
        returncode, stderr, rendered = _run_ffmpeg( command )
        _log_ffmpeg_stderr( logger, label, returncode, stderr )
        bu_signals.check()
        if returncode != 0:
            return describe_ffmpeg_failure( returncode, stderr )
        if not rendered:
            return "could not verify the rendered video packet count"
        actual = bu_video.probe_stream_info( tmp_path ).get( 'nb_frames' )
        if actual == str( rendered ):
            return None
        error = "final video has %s frames, expected %d"%(actual or 'unknown', rendered)
        if not audio_args or duration is not None:
            return error

        # Preserve the existing packet boundary when -shortest works.
        # A short soundtrack can end that mux early. Limit only the
        # audio input on recovery, keeping the same codec and seek.
        duration = bu_video.probe_stream_info( intermediate, container_duration=True ).get( 'duration' )
        if not duration or duration == 'N/A':
            return error + ", rendered duration unavailable"
        logger.warning( "%s, limiting audio to the rendered %s seconds"%(error, duration) )


def mux_audio( intermediate_path, original_path, final_path, max_retries,
               retry_backoff, logger, preview_offset_seconds=0.0 ):
    """
    Add the source file's audio without re-encoding the rendered video.
    Keep the intermediate until the MP4 contains every video packet.

    Tries `-c:a copy` first. If the source's audio codec cannot live in
    an MP4 (Vorbis or Opus in a Matroska source, say), ffmpeg fails and
    this retries with AAC. Re-encoding the audio is a real quality
    decision, so it is logged rather than done silently.

    Args:
        intermediate_path: The rendered, audio-less video.
        original_path: The user's source file, the audio source. NEVER
            a transcoded copy - the transcode exists to work around a
            video-decode problem and has no bearing on the audio.
        final_path: The .mp4 to produce.
        max_retries: Additional attempts per audio strategy.
        retry_backoff: Seconds between attempts.
        logger: The shared logger.
        preview_offset_seconds: Where the rendered video starts within
            the source. MUST be seeked to on the audio input, or the
            audio starts from 0:00 while the video starts mid-file - a
            preview slice at 80s played the file's opening 30s of audio
            against video from 80s in, an 80-second desync. 0 for a
            normal full run, where the two already start together.

    Side effects:
        On success, removes intermediate_path.

    Raises:
        RenderError: no strategy produced a valid output.
    """
    has_audio = bu_video.video_file_has_audio( original_path )
    tmp_path = bu_cache.temp_sibling( final_path )

    if has_audio:
        audio_strategies = [
            ( 'copy', [ '-c:a', 'copy' ] ),
            ( 'aac',  [ '-c:a', 'aac', '-b:a', '192k' ] ),
        ]
    else:
        audio_strategies = [ ( 'none', [] ) ]

    last_error = None
    for strategy_name, audio_args in audio_strategies:
        for attempt in range( 1 + max( 0, max_retries ) ):
            if attempt > 0:
                logger.warning( "final mux (%s): retry %d/%d after %s"%(
                    strategy_name, attempt, max_retries, last_error ) )
                bu_signals.wait( retry_backoff )
            try:
                label = "final mux (%s) attempt %d"%( strategy_name, attempt + 1 )
                last_error = _mux_attempt( intermediate_path, original_path, tmp_path, audio_args,
                                           preview_offset_seconds, logger, label )
                bu_signals.check()
                if last_error:
                    continue
                os.replace( tmp_path, final_path )
            finally:
                _remove_quietly( tmp_path )
            _remove_quietly( intermediate_path )
            if strategy_name == 'aac':
                logger.warning( "source audio could not be copied into MP4 and was re-encoded to AAC "
                                "for %s"%(os.path.basename( final_path )) )
            return

        logger.warning( "final mux with '-c:a %s' failed: %s"%(strategy_name, last_error) )

    raise RenderError( "final mux failed for %s: %s"%(final_path, last_error) )


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def run_chunks( plans, render_plan, worker_count, logger=None, runtime=None, wanted=None, available_mb=None ):
    """
    render_plan( plan ) for every plan, at most worker_count at once, in
    plan order. Returns their results in plan order.

    Each chunk runs on a new thread, and the resource governor decides
    as each one starts: its gate can hold the next chunk back (fewer
    workers under memory pressure or on battery, never fewer than one,
    so the render never stalls), and the chunk thread, with the ffmpeg
    it starts, runs at the priority the governor says. A chunk already
    running is never stopped or slowed, so its output is the same
    whatever the governor decides. A stop (betautils_signals) raised by
    any chunk, or while waiting, starts no more chunks, waits for the
    running ones and is raised again here, as the pool's map did.
    wanted and available_mb: when memory planned fewer workers than the
    processor allows, how many it allows and the free memory seen, so the
    governor can say why the render runs narrower.
    """
    runtime = runtime or bu_gov_run.active()
    gate = runtime.render_started( worker_count, wanted=wanted, available_mb=available_mb )
    results = [ 0 ] * len( plans )
    stops = []
    threads = []

    def run( index, plan ):
        try:
            bu_gov_run.set_thread_priority( runtime.decision().priority )
            results[index] = render_plan( plan )
        except BaseException as err:   # a stop; render_plan keeps every other failure itself
            stops.append( err )
        finally:
            gate.release()

    try:
        for index, plan in enumerate( plans ):
            if stops:
                break
            try:
                gate.acquire( should_stop=bu_signals.check )
            except bu_signals.Interrupted as err:
                stops.append( err )
                break
            try:
                bu_signals.check()
                thread = threading.Thread( target=run, args=( index, plan ), name='betarender-%d'%( index, ),
                                           daemon=True )
                thread.start()
            except BaseException:
                gate.release()
                raise
            threads.append( thread )
    finally:
        # Even if a later worker cannot start, return every borrowed
        # decoder before render_video closes the pool.
        for thread in threads:
            thread.join()
        runtime.render_ended()
    if stops:
        raise stops[0]
    return results


def render_video( source, boxes, intermediate_path, final_path, preset,
                  preview_mode_enabled, preview_window_unlimited,
                  preview_offset_seconds, preview_max_seconds, logger=None, reverse=None ):
    """
    Render, concatenate and mux one video, resuming whatever a previous
    run already finished.

    Args:
        source: A betautils_video.VideoSource.
        boxes: Every renderable box, sorted by 'start'. Not mutated.
        intermediate_path: Where the audio-less render goes.
        final_path: The .mp4 to produce.
        preset: x264 preset for this run.
        preview_mode_enabled: Whether preview mode is on.
        preview_window_unlimited: Whether this file's preview is really
            the whole file.
        preview_offset_seconds: Where the preview slice starts.
        preview_max_seconds: Preview window length.
        logger: Optional logger.
        reverse: A betautils_reverse.ReverseRender, or None for normal
            mode.

    Returns:
        A stats dict with 'chunks', 'chunks_rendered', 'chunks_reused',
        'frames_written', 'render_workers', 'memory_available_mb' and
        'memory_worker_cap' (None when no cap applied).

    Raises:
        RenderError: the render could not be completed.
    """
    logger = logger or bu_log.get_logger()
    max_retries = getattr( betaconfig, 'ffmpeg_max_retries', 2 )
    retry_backoff = getattr( betaconfig, 'ffmpeg_retry_backoff_seconds', 5 )
    verify_frame_counts = getattr( betaconfig, 'render_verify_frame_counts', True )

    if os.path.exists( final_path ) and bu_video.probe_video_ok( final_path ):
        logger.info( "final output already present and valid, nothing to render: %s"%(final_path) )
        return { 'chunks': 0, 'chunks_rendered': 0, 'chunks_reused': 0,
                 'frames_written': 0, 'render_workers': 0,
                 'memory_available_mb': None, 'memory_worker_cap': None }

    plans = plan_chunks( intermediate_path, source.vid_fps, source.num_frames,
                         preview_mode_enabled, preview_window_unlimited,
                         preview_offset_seconds, preview_max_seconds )

    if not ( os.path.exists( intermediate_path ) and bu_video.probe_video_ok( intermediate_path ) ):
        outstanding = [ plan for plan in plans
                        if not chunk_is_complete( plan, verify_frame_counts ) ]
        reused = len( plans ) - len( outstanding )
        if reused:
            logger.info( "render: reusing %d of %d chunk(s) from a previous run"%(reused, len( plans )) )

        memory_available = available_memory_bytes()
        worker_count, memory_cap = plan_worker_count(
            max( 1, len( outstanding ) ), source.width, source.height, memory_available, logger )
        encoder_threads = _encoder_threads( worker_count )
        decoder_threads = decode_threads( worker_count )
        total_frames = sum( plan.expected_frames for plan in outstanding )

        logger.info( "render: %d chunk(s) to build, %d worker(s), %d encoder thread(s) and %s "
                     "decoder thread(s) each, %d frame(s) total"%(
                         len( outstanding ), worker_count, encoder_threads,
                         decoder_threads if decoder_threads else "OpenCV's default",
                         total_frames ) )

        frames_written = 0
        if outstanding:
            progress = bu_log.ProgressReporter( "render", total=total_frames )
            failures = []
            failures_lock = threading.Lock()

            # One index for the whole video, shared read-only by every
            # worker. Safe for the same reason the box list itself is:
            # nothing in the render path mutates these dicts.
            shared_timelines = ( build_motion_index( boxes )
                                 if getattr( betaconfig, 'render_motion_interpolation', True )
                                 else {} )

            def render_plan( plan ):
                try:
                    return render_one_chunk( plan, source, boxes, preset, encoder_threads,
                                             max_retries, retry_backoff, progress, logger,
                                             motion_timelines=shared_timelines, reverse=reverse,
                                             decoder_threads=decoder_threads, decoders=decoders )
                except Exception as err:
                    with failures_lock:
                        failures.append( err )
                    return 0

            by_cpu = resolve_worker_count( max( 1, len( outstanding ) ) )
            # A single continuous pass needs no packet inspection.
            seek = ( ( worker_count > 1 or reused > 0 )
                     and bu_video.has_regular_frame_times( source ) )
            logger.debug( "render: %s"%( "regular packet times, verifying chunk seeks" if seek else
                                         "decoding forward from the render window origin" ) )
            decoders = _RenderDecoders( worker_count, seek )
            try:
                results = run_chunks( outstanding, render_plan, worker_count, logger,
                                      wanted=by_cpu if by_cpu > worker_count else None,
                                      available_mb=( round( memory_available / 2**20 )
                                                     if memory_available is not None else None ) )
            finally:
                decoders.close()
            frames_written = sum( results )
            progress.finish( "%d chunk(s)"%(len( outstanding )) )

            if failures:
                raise RenderError( "%d render chunk(s) failed; first failure: %s"%(
                    len( failures ), failures[0] ) )

        concat_chunks( plans, intermediate_path, max_retries, retry_backoff, logger )
    else:
        logger.info( "render output already complete, skipping to the final mux" )
        reused = len( plans )
        worker_count = 0
        frames_written = 0
        memory_available = None
        memory_cap = None

    mux_audio( intermediate_path, source.original_path, final_path,
               max_retries, retry_backoff, logger,
               preview_offset_seconds=preview_offset_seconds )

    return {
        'chunks': len( plans ),
        'chunks_rendered': len( plans ) - reused,
        'chunks_reused': reused,
        'frames_written': frames_written,
        'render_workers': worker_count,
        # What the memory cap saw, so the per-megapixel estimate can be
        # checked against runs that did and did not run out.
        'memory_available_mb': ( round( memory_available / 2**20 )
                                 if memory_available is not None else None ),
        'memory_worker_cap': memory_cap,
    }
