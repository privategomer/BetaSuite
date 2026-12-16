#!/usr/bin/env python3
"""
betabench.py - BetaSuite's measurement harness.

One script for every "we should measure that before deciding" question.
Each subcommand answers a specific configuration question with numbers
from YOUR hardware and YOUR footage, and prints the setting it suggests.

    decode       Is per-sample seeking really slower than sequential
                 grab/retrieve on this box, for these files? Decides how
                 much the detection-stage work is worth.
    detect       What does one sampled frame actually cost, per backend,
                 per variant, per picture size, split into decode /
                 preprocess / inference / postprocess? Decides
                 picture_sizes, model_variant and nn_batch_size.
    render       What does one censored box cost per frame, per style?
                 Decides censor_style weights and
                 blur_fast_approximation.
    geometry     What box areas and aspect ratios does each label
                 actually produce? Suggests min/max_area_fraction and
                 min/max_aspect_ratio for the geometry sanity filter.
    suppression  For each overlapping cross-label pair, what are the IoU
                 and score-margin distributions? Suggests class_suppression
                 min_iou and margin.
    dedup        When several picture sizes are configured, how much do
                 their detections overlap? Suggests
                 cross_size_dedup['iou_threshold'].
    hysteresis   What does each label's score distribution look like?
                 Suggests min_prob and min_prob_continue.
    structure    Per source file, not pooled: how fast does it cut, how
                 many subjects are on screen, where do they sit in frame?
                 Recommends a source folder per file, in uncensored_vids/
                 and in the staging tree (resources/source/), and with
                 --write-move-script writes the safe moves as a script.
    concurrency  How much running the shot-cut scan alongside detection
                 saves on this machine, and how many structure-scan
                 workers to use. Throwaway caches; nothing real touched.
    structure-scan
                 Whole-file shot-cut scans for every source file not yet
                 scanned, in parallel on the CPU, written to the cache the
                 next real run reads. --geometry-slices N also runs
                 detection (no render) on N slices spread through each
                 file, which is what split-screen is recognised from.
    encode       Render encode speed and quality per encoder: the current
                 x264 settings, faster x264 presets, and NVENC when the GPU
                 has it, through the real chunk encode command with the
                 real worker count. Recommends the fastest encoder that
                 matches the current quality. Not part of 'all'.
    reverse      What would reverse mode cost to render here, before it
                 is built? Times each candidate frame style and the window
                 blends on real frames, runs the real render pipeline with
                 and without a triggered frame layer, and weights the
                 difference by how much of each file's runtime a trigger
                 would hold on. Not part of 'all'.
    persons      Each person-segmentation model and size (reverse mode's
                 person windows) on real frames: ms per frame per batch
                 size, people found, preview images with the masks
                 drawn, and agreement with the person model in use
                 (outlines matched, attribution, windows shown). Not
                 part of 'all'.
    cache        The cache-only ones: structure, geometry, hysteresis,
                 suppression, dedup. No model, no timing; what the
                 analysis hub runs every time.
    hardware     The timing ones: render, decode, detect. Worth re-running
                 when the machine, drivers or encoder settings change.
    all          cache, then hardware.

RUNNING IT
    python3 tools/bench/betabench.py all
    python3 tools/bench/betabench.py decode --video ../resources/uncensored_vids/clip.mp4
    python3 tools/bench/betabench.py detect --backends nudenet_v3 --sizes 320 640
    python3 tools/bench/betabench.py suppression --backend nudenet_v3
    python3 tools/bench/betabench.py encode --seconds 30
    python3 tools/bench/betabench.py reverse --seconds 10
    python3 tools/bench/betabench.py persons --person-variants n s m small
    python3 tools/bench/betabench.py structure --videos-per-folder 1
    python3 tools/bench/betabench.py structure-scan --first-videos 3

    Single command, no setup. Any step that needs a decision from you
    stops and asks (pass --yes to accept the defaults and never prompt,
    which is what an unattended run wants).

OUTPUT
    Everything - including anything a subprocess writes - goes to
        ../output/benchmarks/<timestamp>/betabench.log
    at --log-level (default debug), and to your terminal at
    --console-level (default info), so the file keeps the detail while
    the console stays readable. Machine-readable results are written
    alongside it as results.json.

    geometry / suppression / dedup / hysteresis read the detection
    caches a real run already produced, and structure reads those plus
    the shot-cut caches. They do not run the model, so
    they are fast and they describe exactly what your last real run saw.
    Run betatv.py first if the cache is empty.
"""

import argparse
from array import array
import json
import math
import glob
import os
import statistics
import sys
import time

# tools/bench/../.. so 'import betaconfig' resolves however this is invoked.
sys.path.insert( 0, os.path.dirname( os.path.dirname( os.path.dirname(
    os.path.abspath( __file__ ) ) ) ) )

import betaconfig
import betaconst
import betautils_cache_paths as bu_cache
import betautils_config as bu_config
import betautils_paths as bu_paths
import betautils_detections as bu_detections
import betautils_detector as bu_detector
import betautils_hash as bu_hash
import betautils_log as bu_log
from betautils_retention import retained_lines
import betautils_render as bu_render
import betautils_track as bu_track
import betautils_tuning as bu_tuning
import betautils_video as bu_video


# One level vocabulary for the whole project: betautils_log's.
TRACE = bu_log.TRACE
LEVEL_NAMES = bu_log.LEVEL_NAMES

CORE_DIR = os.path.dirname( os.path.dirname( os.path.dirname( os.path.abspath( __file__ ) ) ) )


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def build_logger( run_dir, log_level_name, console_level_name ):
    """
    A logger writing everything to run_dir/betabench.log and a filtered
    view to the terminal. Built by betautils_log, so it is trace-capable
    and can be handed to the render path.

    Args:
        run_dir: This run's own output directory.
        log_level_name: Level for the file.
        console_level_name: Level for the terminal.

    Returns:
        A configured logger.
    """
    return bu_log.tool_logger( 'betabench', os.path.join( run_dir, 'betabench.log' ),
                               LEVEL_NAMES[ log_level_name ], LEVEL_NAMES[ console_level_name ] )


def confirm( logger, question, assume_yes ):
    """
    Ask the operator a yes/no question, unless --yes was passed.

    Every phase that needs a decision routes through here rather than
    assuming one, so an interactive run never surprises you and an
    unattended run never blocks.
    """
    if assume_yes:
        logger.info( "%s [auto-yes]"%(question) )
        return True
    logger.info( question )
    try:
        answer = input( "  [y/N] " ).strip().lower()
    except EOFError:
        return False
    return answer in ( 'y', 'yes' )


# ---------------------------------------------------------------------------
# Small stats helpers
# ---------------------------------------------------------------------------

def describe( values ):
    """
    Summarise a list of numbers.

    Returns:
        A dict with n, min, p1, p25, median, p75, p99, max and mean, or
        {'n': 0} for an empty list.
    """
    if not values:
        return { 'n': 0 }
    ordered = sorted( values )
    return {
        'n': len( ordered ),
        'min': ordered[0],
        'p1': bu_cache.percentile( ordered, 0.01 ),
        'p25': bu_cache.percentile( ordered, 0.25 ),
        'median': statistics.median( ordered ),
        'p75': bu_cache.percentile( ordered, 0.75 ),
        'p99': bu_cache.percentile( ordered, 0.99 ),
        'max': ordered[-1],
        'mean': statistics.fmean( ordered ),
    }


def format_describe( summary, unit='', fmt='%.4f' ):
    """One-line rendering of describe()'s output."""
    if not summary.get( 'n' ):
        return 'no samples'
    parts = [ 'n=%d'%(summary['n']) ]
    for key in ( 'p1', 'p25', 'median', 'p75', 'p99', 'max' ):
        parts.append( '%s=%s%s'%(key, fmt%(summary[key]), unit) )
    return ' '.join( parts )


def find_sample_videos( limit ):
    """
    Full paths of up to `limit` videos under betaconst.video_path_uncensored:
    os.walk order, names sorted within each folder, only names ending in
    one of VIDEO_EXTENSIONS (case-insensitive).
    """
    found = []
    for root, _dirs, names in os.walk( betaconst.video_path_uncensored ):
        for name in sorted( names ):
            if name.lower().endswith( VIDEO_EXTENSIONS ):
                found.append( os.path.join( root, name ) )
    return found[ :limit ]


def load_cached_detections( backend_name, logger, preview_suffix=None, picture_sizes=None,
                            configuration=None ):
    """
    Every cached raw detection for one backend, across every video.

    Reads the detection caches a real run already wrote, so this is fast
    and describes exactly what that run saw. Falls back to preview
    caches when no full-run cache exists.

    Args:
        backend_name: Which backend's caches to read.
        logger: The bench logger.
        preview_suffix: Force a specific preview suffix, or None to try
            real caches first.
        picture_sizes: Sizes to read, or None to resolve this backend's
            own. Pass explicitly to analyse caches written at a size the
            backend is no longer configured for - e.g. reading a
            nudenet_v3 640m run's caches while the config has been
            switched back to 320n.

        configuration: A bu_cache.CachedConfiguration. When given, only
            that configuration's caches are read: its videos, its
            detection key and its preview suffix. Without it a preview
            configuration re-read the real caches, so 'all' printed every
            cache-reading section twice under two labels with identical
            numbers.

    Returns:
        A (detections, file_count) pair. detections is a
        betautils_detections.VideoCache (iterate it for (file_hash,
        records) per video; .detections is the count), or [] when
        nothing was found. The measurement bodies also accept a plain
        list of '_file_hash'-tagged dicts.
    """
    picture_sizes = bu_cache.resolve_picture_sizes( picture_sizes, backend_name )
    fps = betaconfig.video_censor_fps
    min_prob = bu_detector.global_min_prob()
    if configuration is not None:
        # The newest run of each video at every rate the configuration
        # covers, and one slice per video for a preview configuration.
        videos, _rates = bu_cache.videos_across_sample_rates(
            configuration, min_prob, rates=getattr( configuration, 'sample_rates', None ) or None )
        return _read_cached_detections( videos, logger, backend_name )

    # discover_full_run_videos returns a (result, preview_used_for)
    # pair. Unpacking it is not optional: a bare tuple is always truthy
    # and has no .items(), so treating it as the dict alone turned "no
    # caches yet" into an AttributeError and never produced the
    # intended warning.
    discovered, _preview_used_for = bu_cache.discover_full_run_videos(
        picture_sizes, fps, min_prob, backend_name, include_preview=True )
    if not discovered:
        logger.warning( "no detection caches found for backend=%s at picture_sizes=%s fps=%s "
                        "min_prob=%.3f - run betatv.py first (a --preview run is enough to get "
                        "started)"%(backend_name, picture_sizes, fps, min_prob) )
        return [], 0

    return _read_cached_detections( discovered, logger, backend_name )


def _read_cached_detections( discovered, logger, backend_name ):
    """
    {file_hash: [cache_path, ...]} as a betautils_detections.VideoCache,
    already parsed (so the count is known) but served one video at a time.

    It used to return one list of every detection in the configuration:
    7.3 million dicts on a 56-video library, 3.7 GB before any measurement
    ran, and the analysis hub ran several such processes at once until
    the kernel killed them. Each record still carries '_file_hash' (box
    geometry is in its own video's pixels, and "the same instant" only
    means something within one video), but only one video's dicts exist
    at a time; the rest stay compact.
    """
    videos = bu_detections.VideoCache( discovered, logger )
    count = videos.prime()
    logger.debug( "loaded %d cached detection(s) across %d video(s) for backend=%s"%(
        count, len( discovered ), backend_name ) )
    return videos, len( discovered )


class _ListVideos:
    """A plain list of tagged detections, served the way a VideoCache is."""

    def __init__( self, raw_boxes ):
        self._by_video = {}
        for raw in raw_boxes:
            self._by_video.setdefault( raw.get( '_file_hash' ), [] ).append( raw )
        self.detections = len( raw_boxes )

    @property
    def file_hashes( self ):
        return list( self._by_video )

    def __iter__( self ):
        return iter( self._by_video.items() )


def _videos_of( raw_boxes ):
    """What a measurement body iterates: a VideoCache as is, a list grouped by video."""
    return raw_boxes if isinstance( raw_boxes, ( bu_detections.VideoCache, _ListVideos ) ) else _ListVideos( raw_boxes )


def _detection_count( raw_boxes ):
    return raw_boxes.detections if hasattr( raw_boxes, 'detections' ) else len( raw_boxes )


# ---------------------------------------------------------------------------
# decode: seek vs sequential
# ---------------------------------------------------------------------------

def bench_decode( args, logger ):
    """
    Measure per-sample seeking against sequential grab/retrieve.

    This is the measurement behind BetaSuite's single largest
    performance change. The detection loop used to seek to each sampled
    frame; it now decodes sequentially and skips unwanted frames with
    grab(). On a long-GOP stream a seek makes the decoder restart from
    the previous keyframe, so asking for every third frame can cost more
    than decoding all of them - but how much more depends entirely on
    the build of OpenCV, the codec, and the GOP length, which is why
    this measures rather than assumes.

    Reports the per-sample cost of each strategy and the speedup.
    """
    import cv2

    videos = ( [ args.video ] if args.video else find_sample_videos( args.max_videos or 3 ) )
    if not videos:
        logger.error( "no videos found under %s - pass --video PATH"%(betaconst.video_path_uncensored) )
        return {}

    sample_fps = args.sample_fps or betaconfig.video_censor_fps
    results = []

    for path in videos:
        info = bu_video.probe_stream_info( path )
        logger.info( "decode: %s (%s %sx%s)"%(
            os.path.basename( path ), info.get( 'codec_name', '?' ),
            info.get( 'width', '?' ), info.get( 'height', '?' ) ) )

        capture = cv2.VideoCapture( path )
        vid_fps = capture.get( cv2.CAP_PROP_FPS )
        num_frames = capture.get( cv2.CAP_PROP_FRAME_COUNT )
        capture.release()
        if not vid_fps:
            logger.warning( "  unreadable frame rate, skipping" )
            continue

        limit_seconds = args.seconds
        limit_frames = min( num_frames, limit_seconds * vid_fps )

        # Strategy A: one seek per sample, the earlier behaviour.
        capture = cv2.VideoCapture( path )
        started = time.perf_counter()
        seek_samples = 0
        try:
            sample_index = 0
            while True:
                target = bu_video.sample_frame_index( sample_index, 0.0, vid_fps, sample_fps )
                if target >= limit_frames:
                    break
                capture.set( cv2.CAP_PROP_POS_FRAMES, target )
                retrieved, _frame = capture.read()
                if not retrieved:
                    break
                seek_samples += 1
                sample_index += 1
        finally:
            capture.release()
        seek_seconds = time.perf_counter() - started

        # Strategy B: sequential grab, retrieve only on samples.
        capture = cv2.VideoCapture( path )
        started = time.perf_counter()
        sequential_samples = 0
        try:
            for _index, _t, _frame in bu_video.iter_sampled_frames(
                    capture, vid_fps, sample_fps, 0.0, limit_frames, limit_seconds ):
                sequential_samples += 1
        finally:
            capture.release()
        sequential_seconds = time.perf_counter() - started

        seek_ms = 1000 * seek_seconds / max( seek_samples, 1 )
        sequential_ms = 1000 * sequential_seconds / max( sequential_samples, 1 )
        speedup = seek_ms / sequential_ms if sequential_ms else float( 'inf' )

        logger.info( "  seek-per-sample   %7.2fs  %4d samples  %7.2f ms/sample"%(
            seek_seconds, seek_samples, seek_ms ) )
        logger.info( "  grab+retrieve     %7.2fs  %4d samples  %7.2f ms/sample"%(
            sequential_seconds, sequential_samples, sequential_ms ) )
        logger.info( "  sequential is %.1fx faster here"%(speedup) )

        results.append( {
            'video': os.path.basename( path ),
            'codec': info.get( 'codec_name' ),
            'vid_fps': vid_fps,
            'sample_fps': sample_fps,
            'seek_ms_per_sample': round( seek_ms, 3 ),
            'sequential_ms_per_sample': round( sequential_ms, 3 ),
            'speedup': round( speedup, 2 ),
        } )

    if results:
        speedups = [ r['speedup'] for r in results ]
        logger.info( "" )
        logger.info( "VERDICT: sequential decoding is %.1fx faster on median across %d file(s). "
                     "BetaSuite already uses it everywhere; this confirms it on your hardware."%(
            statistics.median( speedups ), len( results ) ) )
    return { 'decode': results }


# ---------------------------------------------------------------------------
# detect: per-stage detection cost
# ---------------------------------------------------------------------------

def bench_detect( args, logger ):
    """
    Measure what one sampled frame costs, split by stage.

    Runs the real adapter on real frames, so the numbers include this
    box's actual execution provider. The postprocess column is what the
    vectorised anchor decode replaced - at a 1280 blob the Python loop it
    replaced was roughly 97ms per frame on its own.

    Reports, per backend / variant / size: decode, preprocess+inference
    (one batched call), postprocess, and the implied throughput. Use it
    to choose picture_sizes, model_variant and nn_batch_size.
    """
    import cv2

    videos = ( [ args.video ] if args.video else find_sample_videos( 1 ) )
    if not videos:
        logger.error( "no videos found under %s - pass --video PATH"%(betaconst.video_path_uncensored) )
        return {}
    path = videos[0]

    backends = args.backends or bu_detector.registered_backend_names()
    results = []

    for backend_name in backends:
        module = bu_detector.get_detector( backend_name )
        # Default to EVERY variant this backend declares, not just the
        # one config has selected. Measuring only the selected variant
        # is how a 640m export goes unmeasured beside a 320n run: the
        # question "which variant should I use" cannot be answered by a
        # sweep that only ran one of them.
        variants = args.variants or bu_detector.variant_names( backend_name ) or [ None ]
        for variant in variants:
            if variant:
                os.environ[ bu_detector._VARIANT_OVERRIDE_ENV_VAR ] = variant
            elif bu_detector._VARIANT_OVERRIDE_ENV_VAR in os.environ:
                del os.environ[ bu_detector._VARIANT_OVERRIDE_ENV_VAR ]

            try:
                session = module.get_session()
            except Exception as err:
                logger.warning( "cannot load %s%s: %s"%(
                    backend_name, ' (%s)'%(variant) if variant else '', err ) )
                continue

            # Each variant is timed at ITS OWN native size by default.
            # Pairing every variant with every size mostly measures
            # configurations nobody should run - a 320n export fed a
            # 640 blob is slower AND less accurate - so the useful
            # default sweep is one size per variant.
            native_size = bu_detector.native_size_for_variant( backend_name, variant ) if variant else None
            if args.sizes:
                sizes = args.sizes
            elif native_size:
                sizes = [ native_size ]
            else:
                sizes = bu_detector.get_picture_sizes( backend_name )
            batch_sizes = args.batch_sizes or [ bu_detector.get_nn_batch_size( backend_name ) ]

            for size in sizes:
                for batch_size in batch_sizes:
                    label = "%s%s size=%d batch=%d"%(
                        backend_name, '/%s'%(variant) if variant else '', size, batch_size )
                    logger.info( "detect: %s" % label )

                    capture = cv2.VideoCapture( path )
                    vid_fps = capture.get( cv2.CAP_PROP_FPS ) or 30.0
                    frames = []
                    timestamps = []
                    decode_started = time.perf_counter()
                    try:
                        for index, timestamp, frame in bu_video.iter_sampled_frames(
                                capture, vid_fps, betaconfig.video_censor_fps,
                                max_seconds=args.seconds ):
                            frames.append( frame )
                            timestamps.append( timestamp )
                            if len( frames ) >= args.max_frames:
                                break
                    finally:
                        capture.release()
                    decode_seconds = time.perf_counter() - decode_started

                    if not frames:
                        logger.warning( "  no frames decoded, skipping" )
                        continue

                    # Warm-up: the first inference pays graph/kernel init.
                    module.raw_boxes_for_imgs( frames[:1], size, session, timestamps[:1] )

                    detect_started = time.perf_counter()
                    detections = 0
                    for start in range( 0, len( frames ), batch_size ):
                        batch = frames[ start : start+batch_size ]
                        batch_times = timestamps[ start : start+batch_size ]
                        detections += len( module.raw_boxes_for_imgs(
                            batch, size, session, batch_times ) )
                    detect_seconds = time.perf_counter() - detect_started

                    frame_count = len( frames )
                    decode_ms = 1000 * decode_seconds / frame_count
                    detect_ms = 1000 * detect_seconds / frame_count
                    total_ms = decode_ms + detect_ms

                    logger.info( "  decode %6.2f ms/frame   detect %7.2f ms/frame   "
                                 "total %7.2f ms/frame   %5.1f frames/s   %d detection(s)"%(
                        decode_ms, detect_ms, total_ms, 1000/total_ms if total_ms else 0, detections ) )
                    logger.info( "  providers: %s"%(bu_detector.session_provider_summary( session )) )

                    results.append( {
                        'backend': backend_name,
                        'variant': variant,
                        'size': size,
                        'batch_size': batch_size,
                        'frames': frame_count,
                        'decode_ms_per_frame': round( decode_ms, 3 ),
                        'detect_ms_per_frame': round( detect_ms, 3 ),
                        'total_ms_per_frame': round( total_ms, 3 ),
                        'detections': detections,
                        'providers': bu_detector.session_provider_summary( session ),
                    } )

    os.environ.pop( bu_detector._VARIANT_OVERRIDE_ENV_VAR, None )

    if results:
        logger.info( "" )
        best = min( results, key=lambda row: row['total_ms_per_frame'] )
        logger.info( "FASTEST: %s%s at size %d, batch %d - %.2f ms/frame"%(
            best['backend'], '/%s'%(best['variant']) if best['variant'] else '',
            best['size'], best['batch_size'], best['total_ms_per_frame'] ) )
        logger.info( "Speed is only half the decision: check detections-per-frame too, and look at "
                     "real output before choosing. A configuration that is fast because it detects "
                     "nothing is not the one you want." )
        if any( 'CUDA' not in ( row['providers'] or '' ) for row in results ) \
                and getattr( betaconfig, 'gpu_enabled', 0 ):
            logger.warning( "gpu_enabled is set but at least one session ran without "
                            "CUDAExecutionProvider - those rows are CPU numbers." )
    return { 'detect': results }


# ---------------------------------------------------------------------------
# render: per-style censoring cost
# ---------------------------------------------------------------------------

def bench_render( args, logger ):
    """
    Measure what one censored box costs per frame, per configured style.

    Every style variant in betaconfig gets timed at a few representative
    box sizes on synthetic image data, so the answer does not depend on
    having particular footage to hand. Use it to see which style
    variants are expensive before weighting them heavily, and to confirm
    what blur_fast_approximation buys on this box.
    """
    import numpy as np
    import betautils_censor as bu_censor

    rng = np.random.default_rng( 0 )

    styles = []
    default_style = getattr( betaconfig, 'default_censor_style', None )
    if default_style:
        entries = default_style if isinstance( default_style, list ) else [ default_style ]
        styles.extend( ( 'default_censor_style', entry ) for entry in entries )
    # BOTH override tiers, because a per-label censor_style can live in
    # either. Reading only the shared betaconfig.item_overrides made this
    # table silently omit every style configured inside
    # detector_backend[<backend>]['item_overrides'] - it happened to be
    # complete only because the styles in use sat in the shared tier.
    # An omitted style is an un-measured render cost, which is the one
    # thing this subcommand exists to report.
    override_tiers = [ ( 'item_overrides', getattr( betaconfig, 'item_overrides', {} ) ) ]
    for backend_name in bu_detector.registered_backend_names():
        backend_overrides = bu_detector.get_backend_config( backend_name ).get( 'item_overrides' )
        if backend_overrides:
            override_tiers.append(
                ( "detector_backend[%r]"%(backend_name,), backend_overrides ) )

    seen_styles = set()
    for tier_name, overrides in override_tiers:
        for label, override in overrides.items():
            configured = override.get( 'censor_style' )
            if not configured:
                continue
            entries = configured if isinstance( configured, list ) else [ configured ]
            for entry in entries:
                # One label can appear in both tiers; the resolved value
                # is what renders, so do not time the same (label, style)
                # twice just because two tiers mention it.
                fingerprint = ( label, repr( sorted( entry.items() ) ) )
                if fingerprint in seen_styles:
                    continue
                seen_styles.add( fingerprint )
                styles.append( ( label, entry ) )

    # Collapse style entries that cost the same to render.
    #
    # Render cost depends on what the pixel work is (type, method/pattern,
    # strength, feather, shape) and how big the box is. It does NOT depend
    # on width_area_safety / height_area_safety / weight: area safety
    # resizes the box, and box size is already swept separately below, so
    # two entries differing only in padding are the same measurement taken
    # twice. exposed_breast alone carries 33 entries whose distinct render
    # costs number about a third of that, and every duplicate is a full
    # trials x repeats burst - the single largest cost in this subcommand.
    #
    # The collapsed-away entries are counted and reported, so a reader can
    # see the table covers fewer rows than betaconfig has styles, and why.
    def _cost_key( owner, style ):
        return (
            style.get( 'type' ),
            style.get( 'pattern' ) or style.get( 'method' ) or '',
            style.get( 'strength' ),
            round( float( style.get( 'feather', 0 ) ), 4 ),
            bu_censor.resolve_censor_shape(
                style, getattr( betaconfig, 'default_censor_shape', 'box' ) ),
            # A sticker's cost is dominated by which directory it loads
            # from, not by its padding, so keep that in the key.
            style.get( 'dir' ),
            # Bars draw a filled span whose cost scales with thickness.
            style.get( 'thickness' ),
            owner,
        )

    deduped, seen, collapsed = [], set(), 0
    for owner, style in styles:
        key = _cost_key( owner, style )
        if key in seen:
            collapsed += 1
            continue
        seen.add( key )
        deduped.append( ( owner, style ) )
    if collapsed:
        logger.info( "%d of %d configured style entries collapse onto %d distinct render "
                     "costs (entries differing only in area safety or weight render "
                     "identically); timing the distinct ones."%(
                         collapsed, len( styles ), len( deduped ) ) )
    styles = deduped

    box_sizes = args.box_sizes or [ 120, 240, 400 ]
    repeats = args.repeats
    results = []

    # Frames are sized to the box rather than to 1920x1080.
    #
    # Every renderer in betautils_censor takes explicit x/y/w/h and only
    # touches the box plus its feather ring, so the surrounding pixels
    # contribute nothing to the measurement - but frame.copy() before each
    # timed burst copies all of them. At 1080p that is 6.2MB per burst,
    # and across the whole subcommand it was over 100GB of memcpy timing
    # nothing. The frame here is the box plus a generous margin, which
    # measures the same per-box cost with ~20x less copying.
    #
    # The margin must clear the feather ring and any style that draws
    # outside the box (a bar spans wider than its box). MARGIN_FACTOR is
    # deliberately loose: an undersized frame would clip the render and
    # silently understate the cost, which is a worse failure than copying
    # a few more pixels than strictly needed.
    MARGIN_FACTOR = 1.5
    MIN_MARGIN_PX = 64
    frame_cache = {}

    def _frame_for( box_size, feather ):
        margin = max( MIN_MARGIN_PX,
                      int( box_size * ( MARGIN_FACTOR - 1.0 + float( feather or 0 ) ) ) )
        side = box_size + 2 * margin
        if side not in frame_cache:
            frame_cache[side] = rng.integers( 0, 255, ( side, side, 3 ), dtype=np.uint8 )
        return frame_cache[side], margin

    for owner, style in styles:
        shape = bu_censor.resolve_censor_shape(
            style, getattr( betaconfig, 'default_censor_shape', 'box' ) )
        feather = style.get( 'feather', 0 )
        for box_size in box_sizes:
            frame, margin = _frame_for( box_size, feather )
            box = {
                'x': margin, 'y': margin, 'w': box_size, 'h': box_size,
                'censor_style': style, 'censor_shape': shape,
                'censor_sticker_seed': 0.5, 'label': owner,
                'score': 0.9, 'start': 0.0, 'end': 1.0,
            }
            bu_censor.clear_mask_cache()
            bu_censor.clear_processed_sticker_cache()
            # One untimed call so the shape-mask and sticker caches are
            # warm; a per-frame cost with a cold cache is not the cost a
            # real render pays after the first frame. A sticker's cached
            # planes hold while its track's size holds, which the render
            # keeps steady over render_motion_size_window_seconds.
            bu_censor.censor_image( frame.copy(), box )

            # Several independent trials, reported as their MEDIAN.
            # One timed burst is not enough on a machine doing anything
            # else: the first version of this took a single mean of 20
            # repeats and reported 0.27 and 1.12 ms for two identical
            # configurations in the same run, a 4x spread that made
            # every small difference in the table unreadable. The median
            # of several trials is stable; the spread is printed so a
            # difference smaller than the noise can be recognised as
            # one rather than acted on.
            trials = []
            for _trial in range( max( 1, args.trials ) ):
                working = frame.copy()
                started = time.perf_counter()
                for _ in range( repeats ):
                    bu_censor.censor_image( working, box )
                trials.append( 1000 * ( time.perf_counter() - started ) / repeats )
            trials.sort()
            elapsed_ms = statistics.median( trials )
            spread = ( trials[-1] / trials[0] ) if trials[0] > 0 else 0.0

            descriptor = "%s/%s"%(style['type'], style.get( 'pattern' ) or style.get( 'method' ) or '')
            logger.debug( "render: %-18s %-14s %3dpx feather=%.2f -> %6.2f ms/box/frame "
                          "(median of %d, %.2f-%.2f)"%(
                              owner, descriptor, box_size, feather, elapsed_ms,
                              len( trials ), trials[0], trials[-1] ) )
            results.append( {
                'owner': owner,
                'type': style['type'],
                'variant': descriptor,
                'strength': style.get( 'strength' ),
                'box_size': box_size,
                'feather': feather,
                'ms_per_box_per_frame': round( elapsed_ms, 3 ),
                'ms_min': round( trials[0], 3 ),
                'ms_max': round( trials[-1], 3 ),
                'trials': len( trials ),
                'spread': round( spread, 2 ),
            } )

    if results:
        logger.info( "" )
        logger.info( "Per-box cost at each size, worst first (ms per box per rendered frame):" )
        for row in sorted( results, key=lambda r: -r['ms_per_box_per_frame'] )[:12]:
            logger.info( "  %-18s %-14s %3dpx  %6.2f ms   (%.2f-%.2f over %d trial(s))"%(
                row['owner'], row['variant'], row['box_size'], row['ms_per_box_per_frame'],
                row['ms_min'], row['ms_max'], row['trials'] ) )

        worst_spread = max( row['spread'] for row in results )
        if worst_spread > 1.5:
            logger.info( "" )
            logger.info( "measurement noise: the widest per-configuration spread was %.1fx. Treat any "
                         "difference smaller than that as noise, and raise --trials or --repeats "
                         "before acting on a close call."%(worst_spread) )
        worst = max( results, key=lambda r: r['ms_per_box_per_frame'] )
        fps = betaconfig.video_censor_fps
        logger.info( "" )
        logger.info( "At a 30fps source, a single live box of the worst style above adds roughly "
                     "%.1fs of render time per second of video."%(worst['ms_per_box_per_frame']*30/1000) )
        logger.info( "blur_fast_approximation is currently %s."%(
            'ON' if getattr( betaconfig, 'blur_fast_approximation', True ) else 'OFF' ) )
        logger.info( "Re-run with --no-blur-approximation to see what it is saving. (fps=%s)"%(fps) )
    return { 'render': results }


# ---------------------------------------------------------------------------
# geometry: suggest the sanity filter's bounds
# ---------------------------------------------------------------------------

def _frame_areas_for( file_hashes, args, logger ):
    """
    The real frame area behind each cached detection.

    Box coordinates are in their source video's native pixels, so an
    area expressed as a fraction of the frame is only meaningful against
    THAT video's frame. This used to assume 1920x1080 for everything and
    warn about it, which quietly mis-scales every number from a video
    that is not 1920x1080 - and a portrait phone clip at 1080x1920 has
    the same pixel count, so even the warning would not have caught it:
    the area fractions come out right and the aspect bounds come out
    inverted.

    Analogy: the detections are measurements in inches; the frame size
    is the ruler. Using one ruler for footage shot on several is how a
    label ends up with an area bound that rejects real detections.

    Resolves each cached file_hash back to its source video and reads
    the real dimensions once per video. Falls back to --frame-width /
    --frame-height, then to 1920x1080, for a video that can no longer be
    found, and says how many boxes that affected.

    Args:
        file_hashes: The source videos' hashes (None for untagged boxes).

    Returns:
        A ( {file_hash: frame_area}, fallback_area ) pair.
    """
    import cv2

    fallback_width = args.frame_width or 1920
    fallback_height = args.frame_height or 1080
    fallback_area = float( fallback_width * fallback_height )

    file_hashes = set( file_hashes )
    file_hashes.discard( None )
    if not file_hashes:
        logger.warning( "cached detections carry no source video tag; assuming %dx%d for every "
                        "area fraction"%(fallback_width, fallback_height) )
        return {}, fallback_area

    hash_to_path = bu_cache.build_hash_to_video_path( file_hashes )
    areas = {}
    for file_hash in sorted( file_hashes ):
        path = hash_to_path.get( file_hash )
        if not path:
            continue
        capture = cv2.VideoCapture( path )
        width = int( capture.get( cv2.CAP_PROP_FRAME_WIDTH ) )
        height = int( capture.get( cv2.CAP_PROP_FRAME_HEIGHT ) )
        capture.release()
        if width and height:
            areas[file_hash] = float( width * height )
            logger.debug( "frame size for %s: %dx%d"%(file_hash, width, height) )

    missing = len( file_hashes ) - len( areas )
    if missing:
        logger.warning( "%d of %d source video(s) could not be measured (moved or deleted); their "
                        "detections fall back to %dx%d"%(
                            missing, len( file_hashes ), fallback_width, fallback_height ) )
    distinct = len( set( areas.values() ) )
    if distinct > 1:
        logger.info( "source videos span %d distinct frame sizes; area fractions are computed "
                     "against each video's own frame, not a single assumed one"%(distinct) )
    return areas, fallback_area


def _bench_geometry_one( args, logger, config, raw_boxes ):
    """
    Per-label box area and aspect-ratio distributions from cached
    detections, with suggested geometry-filter bounds.

    WHAT THE GEOMETRY FILTER IS FOR
        A detector occasionally latches onto the wrong thing at the
        wrong scale, confidently. An 'exposed_vulva' box covering 40% of
        a 1080p frame is the model having found a torso; a six-pixel box
        is noise. Confidence cannot separate those from real detections,
        because these misfires are often confident. Shape can.

        Think of it as a coin sorter. Confidence asks "does this look
        like a coin?". The geometry filter asks "is it coin-sized?" -
        a different question, and a cheap one, that catches things
        the first question waves through.

    WHAT THE SUGGESTION MEANS
        Bounds are proposed at the 1st and 99th percentile of what your
        own footage produced, widened by a safety factor. That keeps
        roughly the middle 98% of real detections and clips only the
        extreme tails. Nothing is written for you: read the numbers,
        look at what sits outside them, then set the values by hand.

        These are suggestions from ONE sample of footage. Framing
        changes the distribution - close-up material and wide-shot
        material legitimately produce different box areas for the same
        label - so a bound derived from one library is not a universal
        constant.
    """
    backend_name = config.backend_name
    videos = _videos_of( raw_boxes )

    frame_areas, fallback_area = _frame_areas_for( videos.file_hashes, args, logger )

    # array('d'): 8 bytes a value where a list of floats costs 32.
    by_label = {}
    for file_hash, records in videos:
        frame_area = frame_areas.get( file_hash, fallback_area )
        for raw in records:
            entry = by_label.setdefault( raw['class_id'], { 'area': array( 'd' ), 'aspect': array( 'd' ) } )
            entry['area'].append( ( raw['w'] * raw['h'] ) / frame_area )
            if raw['h']:
                entry['aspect'].append( raw['w'] / raw['h'] )

    censored_labels = set( getattr( betaconfig, 'items_to_censor', [] ) )
    results = []
    logger.info( "" )
    logger.info( "Geometry distributions (area as a fraction of each detection's own source frame):" )

    for label in sorted( by_label ):
        area_summary = describe( by_label[label]['area'] )
        aspect_summary = describe( by_label[label]['aspect'] )
        marker = '*' if label in censored_labels else ' '
        logger.info( "%s %-18s area   %s"%(marker, label, format_describe( area_summary, fmt='%.5f' )) )
        logger.info( "  %-18s aspect %s"%('', format_describe( aspect_summary, fmt='%.2f' )) )

        suggestion = {}
        if area_summary['n'] >= args.min_samples:
            suggestion['min_area_fraction'] = round( area_summary['p1'] / args.widen, 6 )
            suggestion['max_area_fraction'] = round( min( 1.0, area_summary['p99'] * args.widen ), 6 )
            suggestion['min_aspect_ratio'] = round( aspect_summary['p1'] / args.widen, 3 )
            suggestion['max_aspect_ratio'] = round( aspect_summary['p99'] * args.widen, 3 )
        results.append( {
            'label': label, 'censored': label in censored_labels,
            'area': area_summary, 'aspect': aspect_summary, 'suggested': suggestion,
        } )

    logger.info( "" )
    logger.info( "Suggested geometry-filter bounds (p1/p99 widened by %.2fx), for the labels you "
                 "actually censor. Paste into detector_backend[%r]['item_overrides'][<label>]:"%(
        args.widen, backend_name ) )
    for row in results:
        if row['censored'] and row['suggested']:
            logger.info( "    '%s': {"%(row['label']) )
            for key, value in row['suggested'].items():
                logger.info( "        '%s': %s,"%(key, value) )
            logger.info( "    }," )
    logger.info( "" )
    logger.info( "Sanity-check before using these: a bound that rejects a detection you WANT is "
                 "worse than no bound at all. Start with max_area_fraction only - the "
                 "'model found a torso' case is the one this reliably catches." )
    return { 'geometry': results }


# ---------------------------------------------------------------------------
# suppression: suggest class_suppression thresholds
# ---------------------------------------------------------------------------

IOU_BIN_WIDTH = 0.05

# A same-spot cluster has to be this big to count, as a share of a
# pair's overlapping detections, and in absolute terms.
SAME_SPOT_MIN_SHARE = 0.03
SAME_SPOT_MIN_COUNT = 30

# The IoU below which a suppression is counted as firing on two things
# side by side, for the impact table.
ADJACENT_IOU = 0.20
# A same-spot pair whose suppressor wins less often than this would
# almost never fire; the bench notes it and never offers it as an addition.
ADDITION_MIN_WIN_RATE = 0.2


def iou_valley( ious ):
    """
    The IoU between a pair's two overlap populations, or None.

    Cross-label overlaps are usually two populations: a large low-IoU
    cluster of two different body parts side by side (a face next to a
    breast, a belly under one) and, when the model confuses the labels,
    a high-IoU cluster of one patch reported twice. A suppression rule
    exists only for the second, so its min_iou belongs in the trough
    between them. Returns the centre of the emptiest 0.05-wide bin
    between the low peak (below 0.30) and the high peak (0.50 and up),
    when the high cluster holds at least 3% of the overlaps (and 30 of
    them) and the trough is at most half the smaller peak. None means
    there is no same-spot cluster to separate: the overlaps are
    adjacency, and a rule on this pair mostly removes real detections.
    """
    if not ious:
        return None
    bins = int( round( 1.0 / IOU_BIN_WIDTH ) )
    counts = [ 0 ] * bins
    for value in ious:
        counts[ min( bins - 1, max( 0, int( value / IOU_BIN_WIDTH ) ) ) ] += 1
    low_end = int( round( 0.30 / IOU_BIN_WIDTH ) )
    high_start = int( round( 0.50 / IOU_BIN_WIDTH ) )
    high_mass = sum( counts[ high_start: ] )
    if high_mass < max( SAME_SPOT_MIN_COUNT, SAME_SPOT_MIN_SHARE * len( ious ) ):
        return None
    low_peak = max( range( low_end ), key=lambda i: counts[i] )
    high_peak = max( range( high_start, bins ), key=lambda i: counts[i] )
    between = range( low_peak + 1, high_peak )
    if not between:
        return None
    trough = min( between, key=lambda i: ( counts[i], -i ) )
    if counts[trough] > 0.5 * min( counts[low_peak], counts[high_peak] ):
        return None
    return round( ( trough + 0.5 ) * IOU_BIN_WIDTH, 3 )


def suggest_suppression_rule( ious, margins ):
    """
    (min_iou, margin, same_spot_count, win_rate) for one pair, or None.

    min_iou is the valley between the adjacency and same-spot clusters,
    and margin the median score lead among same-spot pairs the
    suppressor wins, so both describe the overlaps the rule is for.
    None when there is no same-spot cluster.

    This replaces min_iou = the 25th percentile of all overlaps, which
    sits inside the adjacency cluster by construction: the rules derived
    that way fired on a face beside a breast as readily as on a face
    mistaken for one.
    """
    valley = iou_valley( ious )
    if valley is None:
        return None
    same_spot = [ margin for iou, margin in zip( ious, margins ) if iou >= valley ]
    wins = [ margin for margin in same_spot if margin > 0 ]
    margin = round( statistics.median( wins ), 3 ) if wins else 0.0
    return valley, margin, len( same_spot ), ( len( wins ) / len( same_spot ) if same_spot else 0.0 )


class _SuppressionHits:
    """Measure the production decision, including its first-match attribution."""

    def __init__( self, parts ):
        self.parts = parts
        self.adjacent = {}

    def on_suppressed( self, raw, key, other ):
        settings = self.parts.get( raw['class_id'] )
        if ( settings and raw['score'] > settings['min_prob']
             and bu_track.intersection_over_union( raw, other ) < ADJACENT_IOU ):
            self.adjacent[key] = self.adjacent.get( key, 0 ) + 1


def _suppression_renderable_counts( raw_boxes, rule_sets, parts_to_blur, hits, backend_name ):
    """
    {name: {'L<-S': renderable detections removed}} for each named rule
    set, from the production function, per video, in ONE pass over the
    videos (each pass rebuilds every video's dicts). An empty rule set
    gets {} without being run.
    """
    totals = { name: {} for name in rule_sets }
    active = { name: rules for name, rules in rule_sets.items() if rules }
    if not active:
        return totals
    for _file_hash, boxes in _videos_of( raw_boxes ):
        for name, rules in active.items():
            with bu_track.tracking_observer( hits if name == 'now' else None ):
                _surviving, counts = bu_track.apply_class_suppression(
                    boxes, rules, parts_to_blur, backend_name=backend_name )
            for key, entry in counts.items():
                totals[name][key] = totals[name].get( key, 0 ) + entry['renderable']
    return totals


def _suppression_pairs_in( records, by_instant, censored_labels, pair_data ):
    """Collect same-instant cross-label overlaps for margin suggestions."""
    for indices in by_instant.values():
        if len( indices ) < 2:
            continue
        for i in indices:
            subject = records[i]
            if subject['class_id'] not in censored_labels:
                continue
            for j in indices:
                if i == j:
                    continue
                other = records[j]
                if other['class_id'] == subject['class_id']:
                    continue
                iou = bu_track.intersection_over_union( subject, other )
                if iou <= 0:
                    continue
                margin = other['score'] - subject['score']
                key = '%s<-%s'%(subject['class_id'], other['class_id'])
                entry = pair_data.setdefault( key, { 'iou': [], 'margin': [] } )
                entry['iou'].append( iou )
                entry['margin'].append( margin )


def _bench_suppression_one( args, logger, config, raw_boxes ):
    with bu_tuning.replay_variant( config.backend_name, getattr( config, 'variant', None ) ):
        return _measure_suppression( args, logger, config.backend_name, raw_boxes )


def _measure_suppression( args, logger, backend_name, raw_boxes ):
    """
    WHAT THIS MEASURES
        For every ordered label pair seen overlapping at the same instant
        IN THE SAME VIDEO, the IoU and score-difference distributions.
        min_iou is proposed at the valley between the adjacency and
        same-spot clusters (see iou_valley); a pair with no same-spot
        cluster gets no suggestion. Then each configured rule is run
        through the production suppression function, as configured and
        as suggested, counting the renderable detections it removes and
        how many of those sat side by side (IoU < 0.20) with the
        detection that suppressed them.

        Pairs used to be formed across videos: grouping was by timestamp
        alone, so every video's boxes at t=12.0s met every other video's.
        On 56 videos that was 6.3M "overlaps" for exposed_breast<-face_femme
        against 49k real ones, and every suggestion was fitted to them.
    """
    parts_to_blur = bu_config.get_parts_to_blur( backend_name )
    censored_labels = set( parts_to_blur )
    configured = bu_detector.get_class_suppression( backend_name ) or {}
    refused = set( bu_detector.get_class_suppression_refused( backend_name ) )
    pair_data = {}
    videos = _videos_of( raw_boxes )

    fixed = bu_detector.fixed_suppression_pairs( backend_name )
    for file_hash, records in videos:
        by_instant = {}
        for index, raw in enumerate( records ):
            by_instant.setdefault( raw['t'], [] ).append( index )
        _suppression_pairs_in( records, by_instant, censored_labels, pair_data )

    results = []
    suggested_rules = {}
    win_rates = {}
    logger.info( "" )
    logger.info( "Cross-label overlaps at the same instant in the same video, censored labels only:" )
    for key in sorted( pair_data, key=lambda k: -len( pair_data[k]['iou'] ) ):
        ious, margins = pair_data[key]['iou'], pair_data[key]['margin']
        iou_summary = describe( ious )
        if iou_summary['n'] < args.min_samples:
            continue
        label, suppressor = key.split( '<-' )
        win_rate = sum( 1 for m in margins if m > 0 ) / iou_summary['n']
        if key in fixed:
            logger.info( "  %s has custom matching or variant scope, excluded from margin proposals"%key )
            continue
        suggestion = suggest_suppression_rule( ious, margins )
        logger.info( "  %-40s n=%-7d iou p25=%.3f median=%.3f p75=%.3f   suppressor wins %.0f%%"%(
            key, iou_summary['n'], iou_summary['p25'], iou_summary['median'],
            iou_summary['p75'], 100*win_rate ) )
        row = { 'pair': key, 'iou': iou_summary, 'margin': describe( margins ),
                'suppressor_win_rate': round( win_rate, 4 ),
                'suggested_min_iou': None, 'suggested_margin': None }
        if suggestion is None:
            logger.info( "      no same-spot cluster: these overlaps are two things side by side, so a "
                         "rule here would mostly remove real detections" )
        else:
            min_iou, margin, same_spot, same_spot_wins = suggestion
            row.update( suggested_min_iou=min_iou, suggested_margin=margin,
                        same_spot_pairs=same_spot, same_spot_win_rate=round( same_spot_wins, 4 ) )
            logger.info( "      same-spot cluster above IoU %.3f: %d overlap(s), suppressor wins %.0f%%"%(
                min_iou, same_spot, 100*same_spot_wins ) )
            logger.info( "      suggested: { 'suppressed_by': '%s', 'min_iou': %s, 'margin': %s }"%(
                suppressor, min_iou, margin ) )
            if same_spot_wins < ADDITION_MIN_WIN_RATE:
                logger.info( "      NOTE: even on the same spot the suppressor rarely wins, so this "
                             "rule would almost never fire. Consider leaving the pair out." )
            if key in bu_detector.UNSAFE_SUPPRESSION_PAIRS:
                logger.info( "      refused, built in: never proposed as an addition (%s)"%(
                    bu_detector.UNSAFE_SUPPRESSION_PAIRS[key], ) )
            elif key in refused:
                logger.info( "      refused in class_suppression_refused: never proposed as an addition" )
            suggested_rules.setdefault( label, [] ).append(
                { 'suppressed_by': suppressor, 'min_iou': min_iou, 'margin': margin } )
            win_rates[key] = same_spot_wins
        results.append( row )

    impact = _log_suppression_impact( logger, videos, configured, suggested_rules,
                                      parts_to_blur, backend_name, refused, win_rates )
    logger.info( "" )
    logger.info( "These are starting points, not answers. A suppression rule removes real "
                 "detections when it is wrong, so change one pair at a time and look at the output." )
    return { 'suppression': results, 'suppression_impact': impact }


def _log_suppression_impact( logger, raw_boxes, configured, suggested_rules,
                             parts_to_blur, backend_name, refused=(), win_rates=None ):
    """
    What each configured rule removes now, and with the suggestion in its
    place; then what each suggested pair that is not configured (and not
    refused) would remove if added, which is what the suppression A/B
    proposes adding.
    """
    if not configured and not suggested_rules:
        return []
    proposed = {}
    for label, rules in configured.items():
        for rule in ( [ rules ] if isinstance( rules, dict ) else rules ):
            match = [ r for r in suggested_rules.get( label, [] )
                      if r['suppressed_by'] == rule['suppressed_by'] ]
            if not bu_detector.supports_margin_proposal( rule ):
                proposed.setdefault( label, [] ).append( rule )
            elif match:
                proposed.setdefault( label, [] ).append( match[0] )
    additions = {}
    for label, rules in sorted( suggested_rules.items() ):
        named = { rule['suppressed_by'] for rule in
                  ( [ configured.get( label ) ] if isinstance( configured.get( label ), dict )
                    else configured.get( label ) or [] ) }
        for rule in rules:
            key = '%s<-%s'%( label, rule['suppressed_by'] )
            if ( rule['suppressed_by'] not in named and key not in refused
                 and ( win_rates or {} ).get( key, 1.0 ) >= ADDITION_MIN_WIN_RATE ):
                additions.setdefault( label, [] ).append( rule )
    hits = _SuppressionHits( parts_to_blur )
    counts = _suppression_renderable_counts(
        raw_boxes, { 'now': configured, 'after': proposed, 'added': additions }, parts_to_blur, hits, backend_name )
    now, after, added_counts = counts['now'], counts['after'], counts['added']
    logger.info( "" )
    logger.info( "What the configured rules remove (renderable detections, production function):" )
    logger.info( "  %-34s %-20s %9s %10s   %-20s %9s"%(
        'rule', 'configured', 'removed', 'side-by-side', 'suggested', 'removed' ) )
    rows = []
    for label, rules in sorted( configured.items() ):
        for rule in ( [ rules ] if isinstance( rules, dict ) else rules ):
            key = '%s<-%s'%( label, rule['suppressed_by'] )
            adjacent = hits.adjacent.get( key, 0 )
            if not bu_detector.supports_margin_proposal( rule ):
                resolved = bu_detector.suppression_rule( rule )
                logger.info( "  %s: %s, %d removed, retained in proposal"%(
                    key, resolved, now.get( key, 0 ) ) )
                rows.append( { 'rule': key, 'condition': rule.get( 'condition', resolved['condition'] ),
                               'min_iou': rule['min_iou'], 'margin': rule.get( 'margin' ),
                               'require_unique_match': resolved['require_unique_match'],
                               'variants': resolved.get( 'variants' ),
                               'removed': now.get( key, 0 ), 'side_by_side': adjacent,
                               'suggested': rule, 'removed_suggested': after.get( key, 0 ) } )
                continue
            match = [ r for r in proposed.get( label, [] ) if r['suppressed_by'] == rule['suppressed_by'] ]
            suggested_text = ( 'iou %.3f m %.3f'%( match[0]['min_iou'], match[0]['margin'] )
                               if match else 'leave out' )
            removed_after = after.get( key, 0 ) if match else 0
            share = ( '%d%%'%( round( 100.0 * adjacent / now[key] ) ) if now.get( key ) else '-' )
            logger.info( "  %-34s %-20s %9d %10s   %-20s %9d"%(
                key, 'iou %.3f m %.3f'%( rule.get( 'min_iou', 0.3 ), rule.get( 'margin', 0.0 ) ),
                now.get( key, 0 ), share, suggested_text, removed_after ) )
            rows.append( { 'rule': key, 'min_iou': rule.get( 'min_iou' ), 'margin': rule.get( 'margin' ),
                           'removed': now.get( key, 0 ), 'side_by_side': adjacent,
                           'suggested': match[0] if match else None, 'removed_suggested': removed_after } )
    for label, rules in sorted( additions.items() ):
        for rule in rules:
            key = '%s<-%s'%( label, rule['suppressed_by'] )
            logger.info( "  %-34s %-20s %9s %10s   %-20s %9d"%(
                key, 'not configured', '-', '-',
                'iou %.3f m %.3f'%( rule['min_iou'], rule['margin'] ), added_counts.get( key, 0 ) ) )
            rows.append( { 'rule': key, 'min_iou': None, 'margin': None, 'removed': 0,
                           'side_by_side': 0, 'suggested': rule,
                           'removed_suggested': added_counts.get( key, 0 ), 'configured': False } )
    logger.info( "  side-by-side: share of a rule's removals where the suppressor overlapped by "
                 "IoU < %.2f, i.e. two things next to each other rather than one thing named "
                 "twice. A removal there leaves a real detection uncensored for that sample."%(
                     ADJACENT_IOU, ) )
    if additions:
        logger.info( "  not configured: a same-spot pair with no rule yet; its last column is what "
                     "adding the suggested rule would remove. The suppression A/B proposes these "
                     "as additions, except the built-in unsafe pairs; class_suppression_refused keeps "
                     "a pair of your own out for good." )
    return rows


# ---------------------------------------------------------------------------
# dedup: suggest cross_size_dedup['iou_threshold']
# ---------------------------------------------------------------------------

def _cross_size_ious_in( records, by_instant, by_label ):
    """One video's same-label IoUs between detections from different sizes, into by_label."""
    for indices in by_instant.values():
        for position, i in enumerate( indices ):
            for j in indices[ position+1 : ]:
                first, second = records[i], records[j]
                if first['class_id'] != second['class_id']:
                    continue
                if first.get( 'size', 0 ) == second.get( 'size', 0 ):
                    continue
                by_label.setdefault( first['class_id'], [] ).append(
                    bu_track.intersection_over_union( first, second ) )


def _bench_dedup_one( args, logger, config, raw_boxes ):
    """
    How much detections from different picture sizes overlap.

    Only meaningful with more than one entry in picture_sizes. With one
    size, cross-size dedup is a no-op by construction and there is
    nothing to tune.

    Reports, per label, the IoU distribution between same-label
    detections at the same instant that came from DIFFERENT sizes. A
    clean bimodal split - a cluster near 1.0 (the same object seen
    twice) and a cluster near 0 (genuinely different objects) - means
    any threshold in the valley works. Overlapping clusters mean the
    sizes disagree about geometry and the threshold matters.
    """
    backend_name = config.backend_name
    picture_sizes = config.picture_sizes
    if len( picture_sizes ) < 2:
        logger.info( "picture_sizes for %s is %s - only one size, so cross-size dedup is a no-op "
                     "and there is nothing to tune here."%(config.label, picture_sizes) )
        return {}

    by_label = {}
    for _file_hash, records in _videos_of( raw_boxes ):
        by_instant = {}
        for index, raw in enumerate( records ):
            by_instant.setdefault( raw['t'], [] ).append( index )
        _cross_size_ious_in( records, by_instant, by_label )

    results = []
    logger.info( "" )
    logger.info( "Cross-size same-label IoU, per label:" )
    for label in sorted( by_label ):
        summary = describe( by_label[label] )
        strong = sum( 1 for value in by_label[label] if value >= 0.6 )
        logger.info( "  %-18s %s   %.0f%% at IoU>=0.60"%(
            label, format_describe( summary, fmt='%.3f' ), 100*strong/max( summary['n'], 1 ) ) )
        results.append( { 'label': label, 'iou': summary, 'fraction_above_0_6': strong/max( summary['n'], 1 ) } )

    logger.info( "" )
    logger.info( "Current cross_size_dedup['iou_threshold'] is %s. Raise it if real, distinct "
                 "detections are being merged; lower it if duplicates survive."%(
        getattr( betaconfig, 'cross_size_dedup', {} ).get( 'iou_threshold', 0.60 ) ) )
    return { 'dedup': results }


# ---------------------------------------------------------------------------
# hysteresis: suggest min_prob / min_prob_continue
# ---------------------------------------------------------------------------

def _bench_hysteresis_one( args, logger, config, raw_boxes ):
    """
    Per-label score distributions, with suggested min_prob and
    min_prob_continue.

    WHAT SCORE HYSTERESIS IS
        One threshold makes a flickering decision. A detection sitting
        near min_prob crosses it back and forth frame to frame, so the
        censor blinks even though the thing being censored never went
        anywhere.

        A thermostat has the same problem and the same fix: it starts
        heating at one temperature and stops at a slightly different
        one, so it does not chatter on and off around a single set
        point. min_prob is the temperature that starts the track;
        min_prob_continue is the lower one that keeps it going. A
        detection below min_prob can extend a track that already
        exists, but can never begin one.

    THE SUGGESTION
        min_prob at the 25th percentile of observed scores, and
        min_prob_continue midway between that and global_min_prob. Both
        must stay above global_min_prob, which is a hard floor applied
        before either of them is ever consulted.
    """
    backend_name = config.backend_name

    global_min_prob = bu_detector.global_min_prob()
    censored_labels = set( getattr( betaconfig, 'items_to_censor', [] ) )

    by_label = {}
    for _file_hash, records in _videos_of( raw_boxes ):
        for raw in records:
            by_label.setdefault( raw['class_id'], array( 'd' ) ).append( raw['score'] )

    results = []
    logger.info( "" )
    logger.info( "Score distributions (global_min_prob = %.3f is already applied):"%(global_min_prob) )
    for label in sorted( by_label ):
        summary = describe( by_label[label] )
        marker = '*' if label in censored_labels else ' '
        logger.info( "%s %-18s %s"%(marker, label, format_describe( summary, fmt='%.3f' )) )

        suggestion = {}
        if label in censored_labels and summary['n'] >= args.min_samples:
            suggested_min_prob = round( max( global_min_prob + 0.01, summary['p25'] ), 3 )
            suggested_continue = round(
                max( global_min_prob + 0.005,
                     global_min_prob + ( suggested_min_prob - global_min_prob ) / 2 ), 3 )
            suggestion = { 'min_prob': suggested_min_prob,
                           'min_prob_continue': suggested_continue }
        results.append( { 'label': label, 'scores': summary, 'suggested': suggestion } )

    logger.info( "" )
    logger.info( "Suggested, for detector_backend[%r]['item_overrides']:"%(backend_name) )
    for row in results:
        if row['suggested']:
            logger.info( "    '%s': { 'min_prob': %s, 'min_prob_continue': %s },"%(
                row['label'], row['suggested']['min_prob'], row['suggested']['min_prob_continue'] ) )
    logger.info( "" )
    logger.info( "A min_prob at the 25th percentile discards the least confident quarter of what "
                 "the model reported for that label. Whether that is right depends on whether that "
                 "quarter was noise or was real - look at output at two or three candidate values "
                 "before committing." )
    return { 'hysteresis': results }



# ---------------------------------------------------------------------------
# Per-configuration dispatch
# ---------------------------------------------------------------------------

def _per_configuration( kind, body ):
    """
    Turn a single-configuration measurement into one that covers them all.

    Every cache-reading subcommand used to measure exactly one backend:
    whichever betaconfig had selected, at whichever size that backend
    was configured for. That is one configuration out of however many
    have actually been run, and the others went unmeasured in silence -
    which is how a full 640m run sat on disk for a day with nobody
    looking at it.

    This wraps a body that measures ONE configuration so the subcommand
    measures every configuration found on disk, each under its own
    heading, with its results tagged by configuration label so a results
    file can never be read as if two variants were one.

    Args:
        kind: The results-dict key this subcommand writes.
        body: f( args, logger, config, raw_boxes ) -> results dict.

    Returns:
        A f( args, logger ) suitable for the SUBCOMMANDS table.
    """
    def run( args, logger ):
        # --variants is forwarded here, not just declared. Without it
        # the flag parsed cleanly and was then ignored, so a run narrowed
        # to one variant still reported on every variant on disk while
        # the header claimed the filter had been applied. A silently
        # wrong report is worse than a crash, because nothing prompts
        # anyone to re-read it.
        configurations = bu_cache.configurations_to_analyse(
            args.sizes,
            backend_names=[ args.backend ] if args.backend else None,
            variant_names=getattr( args, 'variants', None ),
            # Every rate on disk unless --sample-fps names one, and
            # preview slices only for a setup with no real run: one
            # preview group, never a section per 20-second slice.
            fps=args.sample_fps,
            include_preview='fallback',
            logger=logger )
        extra = {}
        loaded_any = False
        for config in configurations:
            logger.info( "" )
            logger.info( "-" * 72 )
            logger.info( "  configuration: %s"%(config.label) )
            logger.info( "-" * 72 )
            raw_boxes, file_count = load_cached_detections(
                config.backend_name, logger, picture_sizes=config.picture_sizes,
                configuration=config )
            if not _detection_count( raw_boxes ):
                continue
            loaded_any = True
            logger.info( "loaded %d cached detection(s) across %d video(s) for %s"%(
                _detection_count( raw_boxes ), file_count, config.label ) )
            produced = body( args, logger, config, raw_boxes ) or {}
            for result_key, rows in produced.items():
                if not isinstance( rows, list ):
                    continue
                for row in rows:
                    if isinstance( row, dict ):
                        row = dict( row )
                        row['configuration'] = config.label
                        row['backend'] = config.backend_name
                        row['variant'] = config.variant
                        row['size'] = config.size
                    extra.setdefault( result_key, [] ).append( row )
        merged = extra.pop( kind, [] )
        # Only a missing cache is a problem. A measurement that read the
        # caches and found nothing to report (dedup with one picture
        # size, say) said why itself; repeating "no cached detections"
        # after it sent people looking for caches that were there.
        if not loaded_any:
            logger.warning( "no cached detections found for any configuration - run betatv.py first "
                            "(a --preview run is enough to get started)" )
        elif not merged:
            logger.info( "%s: nothing to report for these caches (see above for why)"%( kind, ) )
        return dict( extra, **{ kind: merged } )
    run.__name__ = 'bench_' + kind
    run.__doc__ = body.__doc__
    return run


# --- Folder recommendation -------------------------------------------------
# The structure bench already measures everything needed to say which
# source folder a file belongs in (see profile_by_source_dir in
# CONFIG_REFERENCE.md). These are the boundaries it applies.
#
# The split-screen signature. Panes coexist rather than cut, so a
# split-screen file is invisible to every timing measure and shows up
# spatially instead: several boxes live at once, split evenly between the
# screen halves and staying there. Read off a 9-file sample, where split
# files ran p90 simultaneous 5-9 with left-half near 0.50 and the one
# non-split file with high simultaneity sat at left-half 0.13. A sample
# that small makes these a starting point, not a tuned setting.
SPLIT_MIN_P90_SIMULTANEOUS = 5
SPLIT_LEFT_HALF_RANGE = ( 0.40, 0.60 )

# The compilation boundary: footage that spends most of its runtime in
# shots of a few seconds. Measured by DURATION, never by counting shots.
# A median shot length gets this backwards on real footage: a scene with
# one flurry of twenty 0.1s false cuts in it has a 0.1s median while
# 93% of its runtime is a single long take, and a genuinely fast-cutting
# file measured a LONGER 0.50s median. Ranked by median those two come
# out in the wrong order; ranked by duration share they separate by 5x.
COMPILATION_SHOT_SECONDS = 10.0
# 0.375, from a survey of 176 whole-file scans: no file sat
# between 34.6% and 40.6% of runtime in sub-10s shots, so this is the
# middle of the one empty stretch below the compilation files. Below it
# the files read as scenes (the nearest, 34.6%); above it, as
# compilations (the nearest, 40.6%). It is where the measurement
# has a gap, not a separation of kinds: the sub-30s share below does not
# split them either, and the files near the line are the ones to look at.
COMPILATION_MIN_RUNTIME_FRACTION = 0.375

# Reported beside the sub-10s share, never used to decide. A compilation
# built from clips longer than 10s hides from the sub-10s share, so the
# survey also reports the share of runtime in sub-30s shots. On the same
# survey it did not separate compilations from scenes: the 18 files kept
# as compilations ran 82% to 100%, but 79 scene-folder files ran 0% to
# 100% (median 31%) and 23 of them sat at 67% or more. It is here for a
# person to read; a rule needs more evidence than this.
COMPILATION_LONG_SHOT_SECONDS = 30.0


def _quick_cut_threshold( backend_name=None ):
    """
    The configured short-shot share at which quick_cut takes over.

    Read from betaconfig rather than restated here, so this bench cannot
    recommend a folder the app would then disagree with. Returns
    (threshold, profile_name), or (None, None) when no auto-selectable
    variant sets one.
    """
    profiles = bu_detector.get_profiles( backend_name )
    if profiles.get( 'match_on' ) != 'short_shot_fraction':
        return ( None, None )
    best = ( None, None )
    for name, variant in ( profiles.get( 'variants' ) or {} ).items():
        if variant.get( 'manual_only' ):
            continue
        threshold = variant.get( 'min_short_shot_fraction' )
        if threshold is None:
            continue
        if best[0] is None or threshold < best[0]:
            best = ( threshold, name )
    return best


def _folder_for_profile( profile_name ):
    """
    The folder that maps to a profile, or None.

    Inverts betaconfig.profile_by_source_dir so this reports the folder
    the user actually configured rather than a name invented here. With
    several folders mapping to one profile the shallowest is reported,
    because that is where a new file of that kind would normally go.
    """
    mapping = getattr( betaconfig, 'profile_by_source_dir', None ) or {}
    candidates = [ key for key, name in mapping.items() if name == profile_name ]
    if not candidates:
        return None
    return sorted( candidates, key=lambda key: (
        len( bu_detector._dir_key_parts( key ) ), key ) )[0]


def _write_move_script( path, moves, logger, held_back=None ):
    """
    Write a reviewable shell script that sorts the source tree.

    A script rather than doing the moves here, for two reasons: this
    bench's job is to measure, and the recommendations include a
    compilation boundary read off a small sample. Someone should read
    the reasons before 70 files move.

    Every move is `mv -n`, which never overwrites. The script checks
    each source still exists, counts what it did, and is safe to re-run:
    a second run finds the files already moved and does nothing.

    `held_back` is the moves _move_verdict listed for review. They are in
    the script too, in their own section, but a plain run only reports
    them: `--include-held-back` is what makes them. Each carries the
    reason it was held back, so the script says what the flag overrides.

    Paths in the script are relative to the script's own folder, which it
    resolves at run time, so it works from any working directory and
    needs no copying next to the videos. The default home is the survey's
    folder under output/, beside its logs. Before moving anything it
    checks that each source tree is where the script expects; if the
    script was copied somewhere those paths no longer reach, it stops with
    a message rather than reporting seventy files "not found".
    """
    held_back = held_back or []
    script_dir = os.path.dirname( os.path.abspath( path ) )

    def rel( target ):
        try:
            return os.path.relpath( target, script_dir ).replace( os.sep, '/' )
        except ValueError:
            # Another drive (Windows): no relative path exists.
            return str( target )

    # The tree roots, read back off each destination (tree root + folder),
    # are what the guard checks; they exist whatever has been moved.
    roots = set()
    for move in list( moves ) + list( held_back ):
        folder = str( move.get( 'to' ) or '' ).strip( '/' )
        dest = os.path.normpath( move['dest_dir'] )
        depth = len( [ part for part in folder.replace( '\\', '/' ).split( '/' ) if part ] )
        root = dest
        for _ in range( depth or 1 ):
            root = os.path.dirname( root )
        roots.add( root )
    guard_lines = []
    if roots:
        guard_lines = [
            '# Guard: every source tree must be reachable from this script\'s folder.',
            'for tree in ' + ' '.join( _shell_quote( rel( root ) ) for root in sorted( roots ) ) + '; do',
            '    if [[ ! -d "$HERE/$tree" ]]; then',
            '        echo "stopping, nothing moved: $HERE/$tree does not exist." >&2',
            '        echo "This script finds the videos relative to its own folder. Run it where betabench wrote it, or re-run betabench structure --write-move-script to write a fresh one here." >&2',
            '        exit 3',
            '    fi',
            'done',
            '',
        ]
    lines = [
        '#!/bin/bash',
        '# Generated by betabench structure. Sorts source videos into the',
        '# folders betaconfig.profile_by_source_dir maps to profiles.',
        '#',
        '# READ THE REASONS BELOW FIRST. The compilation/scene boundary is a',
        '# heuristic read off a small sample, and split-screen is detected',
        '# from box geometry, not from anything infallible.',
        '#',
        '# Every move is `mv -n`: it will not overwrite an existing file.',
        '# Safe to re-run; already-moved files are skipped.',
        '#',
        '# Paths are relative to this script\'s own folder, so it runs from any',
        '# directory. Keep it where betabench wrote it (beside the survey logs',
        '# under output/); if it is moved, it stops before touching anything.',
        '#',
        '# usage: moves.sh [--include-held-back]',
        '#   Moves the first section. The HELD BACK section, if there is one,',
        '#   is only reported until you pass --include-held-back: those moves',
        '#   rest on judgments the measurement cannot see (a folder you chose,',
        '#   a lower sample rate, a slice instead of the whole file).',
        '',
        'set -uo pipefail',
        'moved=0; skipped=0; held=0; include_held_back=0',
        '',
        'for arg in "$@"; do',
        '    case "$arg" in',
        '        --include-held-back|-a) include_held_back=1 ;;',
        '        -h|--help) echo "usage: $0 [--include-held-back]"; exit 0 ;;',
        '        *) echo "unknown argument: $arg" >&2; echo "usage: $0 [--include-held-back]" >&2; exit 2 ;;',
        '    esac',
        'done',
        '',
        'HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"',
        '',
    ] + guard_lines + [
        'move_one() {',
        '    local src="$1" dest_dir="$2"',
        '    local abs_src="$HERE/$src" abs_dest="$HERE/$dest_dir"',
        '    if [[ ! -f "$abs_src" ]]; then',
        '        echo "skip (not found): $src"; skipped=$((skipped+1)); return',
        '    fi',
        '    if [[ -e "$abs_dest/${abs_src##*/}" ]]; then',
        '        echo "skip (target exists): $src"; skipped=$((skipped+1)); return',
        '    fi',
        '    mkdir -p "$abs_dest" || return',
        '    if mv -n "$abs_src" "$abs_dest"/; then',
        '        if [[ -f "$abs_src" ]]; then',
        '            echo "skip (target exists): $src"; skipped=$((skipped+1))',
        '        else',
        '            echo "moved: $src -> $dest_dir/"; moved=$((moved+1))',
        '        fi',
        '    else',
        '        echo "FAILED: $src"; skipped=$((skipped+1))',
        '    fi',
        '}',
        '',
        'move_held() {',
        '    local src="$1" dest_dir="$2" reason="$3"',
        '    if [[ "$include_held_back" -eq 1 ]]; then',
        '        move_one "$src" "$dest_dir"',
        '    elif [[ -f "$HERE/$src" ]]; then',
        '        echo "held back: $src ($reason)"; held=$((held+1))',
        '    fi',
        '}',
        '',
    ]
    for move in moves:
        lines.append( '# %s'%( move['why'], ) )
        lines.append( 'move_one %s %s'%(
            _shell_quote( rel( move['source_path'] ) ),
            _shell_quote( rel( move['dest_dir'] ) ) ) )
        lines.append( '' )
    if held_back:
        lines += [
            '# ---- HELD BACK ------------------------------------------------',
            '# Not made unless you pass --include-held-back. The reason each',
            '# one was held back is on the line under its measurement.',
            '',
        ]
        for move in held_back:
            reason = move.get( 'held_back' ) or 'held back for review'
            lines.append( '# %s'%( move['why'], ) )
            lines.append( '# held back: %s'%( reason, ) )
            lines.append( 'move_held %s %s %s'%(
                _shell_quote( rel( move['source_path'] ) ),
                _shell_quote( rel( move['dest_dir'] ) ),
                _shell_quote( reason ) ) )
            lines.append( '' )
    lines += [
        'echo',
        'echo "moved $moved file(s), skipped $skipped"',
        'if [[ "$held" -gt 0 ]]; then',
        '    echo "held back $held move(s); read their reasons in this script, then re-run with --include-held-back to make them too"',
        'fi',
        'echo "Re-run betabench structure afterwards to confirm each file"',
        'echo "now sits where its measured structure puts it."',
        '',
    ]
    os.makedirs( script_dir, exist_ok=True )
    with open( path, 'w', newline='\n' ) as handle:
        handle.write( '\n'.join( lines ) )
    os.chmod( path, 0o755 )
    logger.info( "move script written to %s (%d move(s), %d held back behind "
                 "--include-held-back). Read it, then run it."%(
                     path, len( moves ), len( held_back ) ) )


def _shell_quote( text ):
    """Single-quote a path for the generated script, safely."""
    return "'" + str( text ).replace( "'", "'\\''" ) + "'"


# --- Source tree survey ----------------------------------------------------
# structure works per SOURCE FILE, enumerated from disk, not per detection
# cache. It used to iterate the caches of one detection configuration at
# the global sample rate, so every file a profile had sampled at another
# rate was invisible: 8 of 56 files in one survey, exactly the 8 the app
# had measured as quick_cut. Starting from the files also lets it say
# which ones were never measured instead of silently omitting them.

VIDEO_EXTENSIONS = ( '.mp4', '.mkv', '.avi', '.mov', '.webm', '.m4v' )

# Below this many sampled frames holding a censored box, the spatial
# signals are noise: the file that started this had boxes in ONE frame.
# A judgment call, not a tuned value: one 20s slice at 9 fps is 180
# samples, and 30 is a sixth of that.
SPLIT_MIN_FRAMES_WITH_BOXES = 30


def _source_trees():
    """
    (label, root) for every tree a source video can sit in.

    The working tree betatv processes, then the staging tree
    (video_path_source_backup). The same folder names mean the same
    profiles in both, so a file can be sorted while it waits in staging
    and keep its profile when it is moved across.
    """
    trees = [ ( 'uncensored_vids', betaconst.video_path_uncensored ) ]
    staging = getattr( betaconst, 'video_path_source_backup', None )
    if staging and ( os.path.realpath( staging )
                     != os.path.realpath( betaconst.video_path_uncensored ) ):
        trees.append( ( 'source', staging ) )
    return trees


def _source_videos():
    """Every video file in every source tree, with where it sits."""
    found = []
    for tree_label, root in _source_trees():
        if not os.path.isdir( root ):
            continue
        for dirpath, dirnames, filenames in os.walk( root ):
            dirnames.sort()
            for name in sorted( filenames ):
                if not name.lower().endswith( VIDEO_EXTENSIONS ):
                    continue
                path = os.path.join( dirpath, name )
                relative = os.path.relpath( dirpath, root )
                found.append( {
                    'path': path,
                    'name': name,
                    'tree': tree_label,
                    'tree_root': root,
                    # Original case, for display and for building moves;
                    # the folder RULE is matched case-insensitively.
                    'current_folder': ( '(root)' if relative in ( '.', '' )
                                        else relative.replace( os.sep, '/' ) ),
                } )
    return found


def select_source_videos( sources, first=None, per_folder=None ):
    """
    A predictable subset of `sources`, or all of them.

    first       the first N by file name, case-insensitive, across every
                folder and tree; the full path breaks ties.
    per_folder  the first N by file name from each directory. A directory
                is a tree plus its folder, so uncensored_vids/scene and
                source/scene are two directories, the same way moves keep
                to their own tree.

    Predictable on purpose: a random sample would make two runs, or a
    run and its re-run after a fix, measure different files, and their
    numbers could not be compared. Names, never mtimes, because moving a
    file between folders changes its mtime on some filesystems.
    """
    if first and per_folder:
        raise ValueError( "choose one of first or per_folder, not both" )
    by_name = lambda source: ( source['name'].casefold(), source['path'] )
    if first:
        return sorted( sources, key=by_name )[ :first ]
    if per_folder:
        groups = {}
        for source in sources:
            groups.setdefault( ( source['tree'], source['current_folder'] ), [] ).append( source )
        picked = []
        for _directory, members in groups.items():
            picked.extend( sorted( members, key=by_name )[ :per_folder ] )
        return picked
    return list( sources )


_LAST_LOGGED_SUBSET = [ None ]


def selected_source_videos( args, logger=None ):
    """
    The source videos this run measures: --first-videos or
    --videos-per-folder applied to every source tree, else all of them.

    Logged once per distinct subset at info, naming every file, so a run
    on a subset says exactly which files it measured.
    """
    first = getattr( args, 'first_videos', None )
    per_folder = getattr( args, 'videos_per_folder', None )
    every = _source_videos()
    chosen = select_source_videos( every, first, per_folder )
    if logger is not None and ( first or per_folder ):
        names = tuple( source['path'] for source in chosen )
        if _LAST_LOGGED_SUBSET[0] != names:
            _LAST_LOGGED_SUBSET[0] = names
            rule = ( "the first %d by name"%( first, ) if first
                     else "the first %d by name in each folder"%( per_folder, ) )
            logger.info( "video subset: %s, %d of %d file(s):"%( rule, len( chosen ), len( every ) ) )
            for source in chosen:
                logger.info( "  %s/%s/%s"%( source['tree'], source['current_folder'], source['name'] ) )
    return chosen


def _censored_boxes_by_hash( file_hashes, labels, backend_name=None, variant_names=None ):
    """
    Censored-label boxes per file, from ONE detection configuration each.

    Any configuration will do for geometry, at any sample rate, preview
    slices included: where boxes sit does not depend on how often they
    were sampled. Mixing configurations would not do: two picture sizes
    or two backends see the same frame, and their boxes would count as
    two simultaneous subjects. So per file this keeps the configuration
    that saw the most distinct sampled frames, with every slice of it.

    backend_name and variant_names narrow which configurations count,
    for --backend and --variants. They used to be honoured through the
    per-configuration loop this replaced, and a flag that parses and is
    then ignored is worse than no flag.

    Returns:
        {file_hash: (boxes, configuration_label)}
    """
    groups = {}
    for path in glob.glob( os.path.join( bu_cache.VID_HASH_DIR, '*.gz' ) ):
        parsed = bu_cache.parse_any_cache_name( path )
        if not parsed or parsed['file_hash'] not in file_hashes:
            continue
        if backend_name and parsed['backend'] != backend_name:
            continue
        if variant_names and bu_cache.configuration_variant_of_cache_filename(
                path ) not in variant_names:
            continue
        key = ( parsed['file_hash'], parsed['backend'], parsed['size'],
                parsed['fps'], parsed['min_prob'], parsed['detection_key'] )
        groups.setdefault( key, [] ).append( path )

    best = {}
    for key, paths in groups.items():
        boxes = []
        for path in paths:
            try:
                boxes.extend( b for b in bu_hash.read_json( path )
                              if b.get( 'class_id' ) in labels )
            except Exception:                              # noqa: BLE001
                continue
        frames = len( { round( float( b.get( 't', 0 ) ), 3 ) for b in boxes } )
        file_hash = key[0]
        if file_hash not in best or frames > best[file_hash][0]:
            label = '%s @%d %gfps'%( key[1], key[2], key[3] )
            best[file_hash] = ( frames, boxes, label )
    return { file_hash: ( boxes, label ) for file_hash, ( _f, boxes, label ) in best.items() }


def _geometry_of( boxes, frame_width, frame_height ):
    """Spatial structure of one file's censored boxes. See bench_structure."""
    import statistics

    per_frame = {}
    for box in boxes:
        key = round( float( box.get( 't', 0 ) ), 3 )
        per_frame[key] = per_frame.get( key, 0 ) + 1
    counts = sorted( per_frame.values() )
    xs = [ float( b.get( 'x', 0 ) ) + float( b.get( 'w', 0 ) ) / 2 for b in boxes ]
    left_half = None
    if frame_width and xs:
        left_half = sum( 1 for x in xs if x < frame_width / 2 ) / len( xs )
    area_fraction = None
    if frame_width and frame_height and boxes:
        area_fraction = statistics.median(
            float( b.get( 'w', 0 ) ) * float( b.get( 'h', 0 ) ) for b in boxes
        ) / float( frame_width * frame_height )
    return {
        'detections': len( boxes ),
        'frames_with_boxes': len( counts ),
        'median_simultaneous': statistics.median( counts ) if counts else 0,
        'p90_simultaneous': counts[int( 0.9 * ( len( counts ) - 1 ) )] if counts else 0,
        'left_half_fraction': round( left_half, 3 ) if left_half is not None else None,
        'median_area_fraction': round( area_fraction, 5 ) if area_fraction else None,
    }


def _measure_source( source, file_hash, boxes, geometry_label, fps, threshold ):
    """One row: timing from the best cached cut scan, geometry from boxes."""
    duration = bu_video.probe_duration_seconds( source['path'] )
    cached = ( bu_video.cached_shot_cuts( file_hash, fps, threshold, duration )
               if betaconfig.shot_cut_detection_enabled else None )
    if cached is None:
        signals = bu_detector.structure_signals( None, None )
        mid_fraction = None
        long_fraction = None
        evidence = None
    else:
        signals = bu_detector.structure_signals( cached.cuts, cached.scanned_seconds )
        mid_fraction = ( bu_detector.short_shot_fraction_for(
                             cached.cuts, cached.scanned_seconds, COMPILATION_SHOT_SECONDS )
                         if signals.is_measured else None )
        long_fraction = ( bu_detector.short_shot_fraction_for(
                              cached.cuts, cached.scanned_seconds, COMPILATION_LONG_SHOT_SECONDS )
                          if signals.is_measured else None )
        evidence = ( 'whole file' if cached.is_whole_file
                     else 'slice' ) if signals.is_measured else None
    width, height = bu_tuning.frame_size_for_video( source['path'] )
    row = {
        'file_hash': file_hash,
        'source': source['name'],
        'source_path': source['path'],
        'tree': source['tree'],
        'tree_root': source['tree_root'],
        'current_folder': source['current_folder'],
        'duration_seconds': round( duration, 1 ) if duration else None,
        'scanned_seconds': ( round( signals.scanned_seconds, 1 )
                             if signals.scanned_seconds is not None else None ),
        'timing_evidence': evidence,
        'cuts': signals.cut_count,
        'cuts_per_min': ( round( signals.cuts_per_min, 1 )
                          if signals.cuts_per_min is not None else None ),
        'median_shot_seconds': ( round( signals.median_shot_seconds, 2 )
                                 if signals.median_shot_seconds is not None else None ),
        'short_shot_fraction': ( round( signals.short_shot_fraction, 4 )
                                 if signals.short_shot_fraction is not None else None ),
        'mid_shot_fraction': round( mid_fraction, 4 ) if mid_fraction is not None else None,
        'sub30_shot_fraction': round( long_fraction, 4 ) if long_fraction is not None else None,
        'geometry_configuration': geometry_label,
    }
    row.update( _geometry_of( boxes, width, height ) )
    return row


def bench_structure( args, logger ):
    """
    Describe each source video's STRUCTURE, per file, and say which
    source folder it belongs in.

    What this reports, per file:
      scanned, evidence              how much footage the timing numbers
                                     rest on, and whether it was the
                                     whole file or a slice
      cuts/min, <1s, <10s            how fast the footage cuts, as shares
                                     of RUNTIME
      frames, p90, L-half            how many sampled frames held a
                                     censored box, how many boxes share a
                                     frame, which half of the screen
                                     they sit in
      belongs in                     the recommended folder

    Timing comes from shot-cut caches, preferring a whole-file scan
    (betabench structure-scan writes them, and the next real run reuses
    them). Geometry comes from whatever detection caches exist.

    Nothing here changes config or moves a file. --write-move-script
    writes a reviewable script. The moves that pass every safety rule in
    _move_verdict are made by it; the rest are listed for review and sit
    in the script's HELD BACK section, made only when it is run with
    --include-held-back.
    """
    fps = betaconfig.video_censor_fps
    threshold = betaconfig.shot_cut_threshold
    labels = set( getattr( betaconfig, 'items_to_censor', [] ) )

    sources = selected_source_videos( args, logger )
    if not sources:
        logger.warning( "no source videos under %s"%(
            ' or '.join( root for _l, root in _source_trees() ), ) )
        return {}
    logger.info( "found %d source video(s) across %s"%(
        len( sources ), ', '.join( label for label, _r in _source_trees() ) ) )

    started = time.perf_counter()
    for source in sources:
        try:
            source['file_hash'] = bu_hash.md5_for_file( source['path'], 16 )
        except OSError as err:
            logger.warning( "cannot read %s: %s"%( source['path'], err ) )
            source['file_hash'] = None
    bu_hash.flush_file_hash_memo()
    logger.debug( "hashed %d file(s) in %.1fs"%( len( sources ), time.perf_counter() - started ) )

    hashes = { s['file_hash'] for s in sources if s['file_hash'] }
    boxes_by_hash = _censored_boxes_by_hash(
        hashes, labels, getattr( args, 'backend', None ), getattr( args, 'variants', None ) )

    rows = []
    for source in sources:
        if not source['file_hash']:
            continue
        boxes, geometry_label = boxes_by_hash.get( source['file_hash'], ( [], None ) )
        rows.append( _measure_source( source, source['file_hash'], boxes,
                                      geometry_label, fps, threshold ) )

    quick_threshold, quick_profile = _quick_cut_threshold( getattr( args, 'backend', None ) )
    for row in rows:
        profile, why = _recommend_profile( row, quick_threshold, quick_profile )
        row['recommended_profile'] = profile
        row['recommended_reason'] = why
        row['recommended_folder'] = _folder_for_profile( profile ) if profile else None

    _log_structure_table( rows, logger )
    _report_folder_moves( args, rows, logger, quick_threshold, quick_profile )
    return { 'structure': rows }


def _log_structure_table( rows, logger ):
    def pct( value ):
        return '%.0f%%'%( 100 * value ) if value is not None else 'n/a'

    logger.info( "" )
    logger.info( "Per-file structure (censored labels only):" )
    logger.info( "  %-32s %-15s %7s %-6s %7s %5s %5s %5s %6s %5s %6s  %s"%(
        'source', 'folder', 'scanned', 'from', 'cuts/m', '<1s', '<10s', '<30s',
        'frames', 'p90', 'L-half', 'belongs in' ) )
    for row in rows:
        logger.info( "  %-32s %-15s %7s %-6s %7s %5s %5s %5s %6d %5s %6s  %s"%(
            row['source'][:32],
            ( row['current_folder'] if row['tree'] == 'uncensored_vids'
              else 'src:' + row['current_folder'] )[:15],
            ( '%.0fs'%row['scanned_seconds'] if row['scanned_seconds'] is not None else 'n/a' ),
            { 'whole file': 'whole', 'slice': 'slice', None: '-' }[row['timing_evidence']],
            '%.1f'%row['cuts_per_min'] if row['cuts_per_min'] is not None else 'n/a',
            pct( row['short_shot_fraction'] ), pct( row['mid_shot_fraction'] ),
            pct( row.get( 'sub30_shot_fraction' ) ),
            row['frames_with_boxes'], row['p90_simultaneous'],
            '%.2f'%row['left_half_fraction'] if row['left_half_fraction'] is not None else 'n/a',
            row['recommended_profile'] or '?' ) )

    unscanned = [ r for r in rows if r['timing_evidence'] is None ]
    sliced = [ r for r in rows if r['timing_evidence'] == 'slice' ]
    logger.info( "" )
    if unscanned:
        logger.info( "%d file(s) have no shot-cut scan at all, so nothing can be said about "
                     "their timing: run 'betabench structure-scan'"%( len( unscanned ), ) )
    if sliced:
        logger.info( "%d file(s) are measured from a preview slice only. A slice from the "
                     "start of a file mostly measures its intro; 'betabench structure-scan' "
                     "measures the whole file, and the next real run reuses that scan"%(
                         len( sliced ), ) )
    logger.info( "reading this: 'scanned' is the footage the timing numbers rest on. '<1s', "
                 "'<10s' and '<30s' are shares of RUNTIME in shots shorter than that, never "
                 "shares of shots; '<30s' is reported for you to read and decides nothing. 'frames' is how many sampled frames held a censored box; 'p90' "
                 "is how many boxes share a frame at the 90th percentile; 'L-half' near 0.50 "
                 "with a high p90 is the split-screen signature." )


def _recommend_profile( row, quick_threshold, quick_profile ):
    """
    Which profile a measured file's structure puts it in, and why.

    Order matters. Split-screen is tested first because its failure mode
    is spatial, not temporal: a generous match radius merges two panes'
    subjects into one track and drags a censor across the divider, and
    that happens whatever the cut rate. A split-screen compilation is
    still a split-screen problem first.

    Returns (profile_name, reason). profile_name is None when nothing
    was measured: "never scanned" is not "no cuts", and recommending
    'scene' for it used to send unmeasured files out of their folders.
    """
    p90 = row.get( 'p90_simultaneous' ) or 0
    left = row.get( 'left_half_fraction' )
    frames = row.get( 'frames_with_boxes' )
    low, high = SPLIT_LEFT_HALF_RANGE
    if ( p90 >= SPLIT_MIN_P90_SIMULTANEOUS
         and left is not None and low <= left <= high
         and ( frames is None or frames >= SPLIT_MIN_FRAMES_WITH_BOXES ) ):
        return ( 'split_screen',
                 '%d boxes live at once, %.0f%% of them in the left half, across %s '
                 'sampled frames: subjects sit on both sides and stay there'%(
                     p90, 100 * left, frames if frames is not None else 'an unknown number of' ) )

    short = row.get( 'short_shot_fraction' )
    mid = row.get( 'mid_shot_fraction' )
    scanned = row.get( 'scanned_seconds' )
    over = ' over %.0fs scanned'%( scanned, ) if scanned else ''

    if short is None:
        return ( None, 'shot cuts never scanned' )

    if ( quick_threshold is not None and quick_profile
         and short >= quick_threshold ):
        return ( quick_profile,
                 '%.0f%% of runtime in sub-%gs shots%s, at or over the '
                 'configured %.0f%%'%( 100 * short, bu_detector.SHORT_SHOT_SECONDS, over,
                                       100 * quick_threshold ) )

    if mid is not None and mid >= COMPILATION_MIN_RUNTIME_FRACTION:
        return ( 'compilation',
                 '%.0f%% of runtime in sub-%gs shots%s, at or over this '
                 'bench\'s %.0f%%'%( 100 * mid, COMPILATION_SHOT_SECONDS, over,
                                     100 * COMPILATION_MIN_RUNTIME_FRACTION ) )

    return ( 'scene', 'only %.0f%% of runtime in sub-%gs shots%s'%(
        100 * ( mid or 0.0 ), COMPILATION_SHOT_SECONDS, over ) )


def _profile_of_folder( row ):
    """The profile the file's CURRENT folder declares, or None."""
    return bu_detector.source_dir_rule( row['source_path'],
                                        uncensored_root=row['tree_root'] )[0]


def _move_verdict( row ):
    """
    Whether a recommended move goes in the script, or is listed for review.

    Returns ('script' | 'review', why). Every rule protects either the
    user's own judgment or the detections:

      1. Timing evidence from a slice is review-only. The survey that
         prompted this ran on 20-second slices from the start of each
         file and moved files on what their intros looked like.
      2. Never script a move that lowers the sample rate. Fewer samples
         means fewer detections on the shortest shots, which is the one
         direction this tool must never push automatically.
      3. A file in a manual_only profile's folder (compilation,
         split-screen) is there because someone judged it. Timing cannot
         see either distinction, so timing alone does not override it,
         unless the move raises the sample rate (rule 2's mirror).
      4. Only the tree root and mapped folders are scripted. An unmapped
         folder (favorites/, completed/) is your own
         organisation; the move is listed, not performed.
    """
    destination = row['recommended_profile']
    current = _profile_of_folder( row )
    destination_fps = bu_detector.get_profile_sample_fps( destination )
    current_fps = bu_detector.get_profile_sample_fps( current )
    variants = bu_detector.get_profiles().get( 'variants' ) or {}
    spatial = destination == 'split_screen'

    if not spatial and row.get( 'timing_evidence' ) != 'whole file':
        return ( 'review', 'timing from a preview slice; run structure-scan for the whole file' )
    if current and destination_fps < current_fps:
        return ( 'review', 'would lower sampling from %g to %g fps'%( current_fps, destination_fps ) )
    if ( current and ( variants.get( current ) or {} ).get( 'manual_only' )
         and not spatial and destination_fps <= current_fps ):
        return ( 'review', '%s/ is a judgment timing cannot see; not overridden'%(
            row['current_folder'], ) )
    if current is None and row['current_folder'] != '(root)':
        return ( 'review', '%s/ is not a mapped folder; move by hand or map it'%(
            row['current_folder'], ) )
    return ( 'script', '' )


def _report_folder_moves( args, rows, logger, quick_threshold, quick_profile ):
    """
    What sorting the source trees would change, and optionally a script.

    A move stays inside the tree the file is in: a file waiting in the
    staging tree is sorted there, not pulled into the working tree. Only
    moves that pass _move_verdict are scripted; the others go in the
    script's HELD BACK section.
    """
    logger.info( "" )
    if not getattr( betaconfig, 'profile_by_source_dir', None ):
        logger.info( "profile_by_source_dir is empty, so no folder maps to a profile and "
                     "sorting these files would change nothing. See CONFIG_REFERENCE.md -> "
                     "'The source folder convention'." )
        return

    scripted, review = [], []
    for row in rows:
        folder = row.get( 'recommended_folder' )
        if not folder or row['current_folder'].lower() == folder.lower():
            continue
        # Already in a folder that declares the recommended profile, even
        # if it is not the folder that would be suggested for a new file
        # (a nested 'compilation/split-screen' key, say).
        if _profile_of_folder( row ) == row['recommended_profile']:
            continue
        verdict, why_not = _move_verdict( row )
        move = {
            'source': row['source'],
            'source_path': row['source_path'],
            'dest_dir': os.path.join( row['tree_root'], folder ),
            'from': row['current_folder'],
            'to': folder,
            'tree': row['tree'],
            'why': '%s: %s'%( row['source'], row['recommended_reason'] ),
            'held_back': why_not,
        }
        ( scripted if verdict == 'script' else review ).append( move )

    def where( move ):
        prefix = '' if move['tree'] == 'uncensored_vids' else 'source:'
        return '%s%s/ -> %s%s/'%( prefix, move['from'], prefix, move['to'] )

    logger.info( "=== source folder: %d move(s) to script, %d to review ==="%(
        len( scripted ), len( review ) ) )
    for move in scripted:
        logger.info( "  %-40s %s"%( where( move ), move['source'] ) )
        logger.debug( "      %s"%( move['why'], ) )
    if review:
        logger.info( "" )
        logger.info( "held back (in the script, made only with --include-held-back):" )
        for move in review:
            logger.info( "  %-40s %s"%( where( move ), move['source'] ) )
            logger.info( "      %s; held back: %s"%( move['why'], move['held_back'] ) )

    if quick_threshold is not None:
        logger.info( "" )
        logger.info( "quick-cut boundary: %.0f%% of runtime in sub-%gs shots, read from "
                     "betaconfig (profile %r), so this cannot contradict what the app "
                     "would select"%( 100 * quick_threshold,
                                      bu_detector.SHORT_SHOT_SECONDS, quick_profile ) )
    logger.info( "compilation boundary: %.0f%% of runtime in sub-%gs shots. THIS BENCH'S "
                 "heuristic, not a tuned app setting, because 'compilation' is manual_only "
                 "and has no configured threshold"%(
                     100 * COMPILATION_MIN_RUNTIME_FRACTION, COMPILATION_SHOT_SECONDS ) )
    logger.info( "split-screen: p90 simultaneous >= %d with left-half share in %.2f-%.2f "
                 "over at least %d sampled frames. Read off a 9-file sample, so verify a "
                 "file before trusting it"%(
                     SPLIT_MIN_P90_SIMULTANEOUS, SPLIT_LEFT_HALF_RANGE[0],
                     SPLIT_LEFT_HALF_RANGE[1], SPLIT_MIN_FRAMES_WITH_BOXES ) )

    target = getattr( args, 'write_move_script', None )
    if target and ( scripted or review ):
        _write_move_script( target, scripted, logger, held_back=review )
    elif target:
        logger.info( "no recommended moves, so no script was written" )
    elif scripted or review:
        logger.info( "" )
        logger.info( "re-run with --write-move-script PATH to get a reviewable script "
                     "that performs these moves with mv -n; the held-back ones are in it "
                     "too, made only with --include-held-back" )


# --- structure-scan --------------------------------------------------------

def _default_scan_workers():
    """
    Parallel whole-file scans to run: one per core, at most 4.

    Measured on a 2-core box with 1080p H.264: 2 workers finished four
    40-second clips 1.36x faster than 1, so OpenCV's own decode threading
    leaves cores idle and parallel files win. The cap of 4 is a judgment
    call, not a measurement: it keeps a spinning disk from seeking itself
    to death on several multi-GB files at once. structure_scan_workers
    (set in betaconfig_local.py, measured by `concurrency`) replaces the
    guess; --workers overrides both.
    """
    configured = getattr( betaconfig, 'structure_scan_workers', 0 )
    if configured:
        return max( 1, int( configured ) )
    return max( 1, min( 4, os.cpu_count() or 1 ) )


def bench_structure_scan( args, logger ):
    """
    Whole-file shot-cut scans for every source video not yet scanned.

    CPU only, files in parallel, no detection. Writes the cache betatv's
    full run reads, so nothing here is wasted: the real run finds its scan
    already done. Then, with --geometry-slices N, runs detection (no
    render) on N short slices spread through each file, which is what
    gives split-screen something to be recognised from.
    """
    import concurrent.futures

    fps = betaconfig.video_censor_fps
    threshold = betaconfig.shot_cut_threshold
    scan_enabled = betaconfig.shot_cut_detection_enabled
    slices = getattr( args, 'geometry_slices', 0 ) or 0
    if not scan_enabled:
        logger.info( "whole-file shot-cut scans disabled by shot_cut_detection_enabled" )
        if not slices:
            return { 'structure_scan': [] }
    sources = selected_source_videos( args, logger )
    pending = []
    for source in sources:
        try:
            file_hash = bu_hash.md5_for_file( source['path'], 16 )
        except OSError as err:
            logger.warning( "cannot read %s: %s"%( source['path'], err ) )
            continue
        source['file_hash'] = file_hash
        if not scan_enabled:
            continue
        scan_path = bu_cache.shot_cut_path_for( file_hash, fps, threshold )
        if bu_video.read_shot_cut_cache( scan_path, logger ) is not None:
            logger.debug( "already scanned: %s"%( source['name'], ) )
            continue
        pending.append( source )
    bu_hash.flush_file_hash_memo()

    workers = getattr( args, 'workers', None ) or _default_scan_workers()
    logger.info( "%d of %d source video(s) need a whole-file shot-cut scan; %d worker(s)"%(
        len( pending ), len( sources ), workers ) )
    results = []
    if pending:
        started = time.perf_counter()
        with concurrent.futures.ProcessPoolExecutor( max_workers=workers ) as pool:
            const_paths = { name: getattr( betaconst, name )
                            for name in bu_video.SCAN_WORKER_PATHS }
            futures = { pool.submit( bu_video.scan_whole_file_in_worker, s['path'],
                                     s['file_hash'], fps, threshold, const_paths, enabled=scan_enabled ): s
                        for s in pending }
            for done_count, future in enumerate( concurrent.futures.as_completed( futures ), 1 ):
                path, cut_count, seconds, error = future.result()
                name = os.path.basename( path )
                if error:
                    logger.warning( "[%d/%d] scan failed for %s: %s"%(
                        done_count, len( pending ), name, error ) )
                else:
                    logger.info( "[%d/%d] %s: %d cut(s) in %.0fs"%(
                        done_count, len( pending ), name, cut_count, seconds ) )
                results.append( { 'path': path, 'cuts': cut_count,
                                  'seconds': round( seconds, 1 ), 'error': error } )
        logger.info( "whole-file scans finished in %.0fs"%( time.perf_counter() - started, ) )

    if slices > 0:
        _detect_geometry_slices( args, logger, [ s for s in sources if s.get( 'file_hash' ) ],
                                 slices )
    return { 'structure_scan': results }


def geometry_slice_offsets( duration_seconds, slice_seconds, count ):
    """
    Where N geometry slices start: evenly spread, never at the very start.

    Fractions (i + 1) / (N + 1) of the room left for a slice, so 3 slices
    sit at 25%, 50% and 75%. The start is avoided on purpose: intros and
    title cards are the least representative footage in a file, and a
    survey made only of first-20-second slices was what this replaced.

    Returns:
        A sorted list of distinct offsets in seconds, one decimal place
        (the precision the preview cache suffix records), or [0.0] for a
        file too short to slice.
    """
    if not duration_seconds or duration_seconds <= slice_seconds or count <= 0:
        return [ 0.0 ]
    room = duration_seconds - slice_seconds
    return sorted( { round( room * ( i + 1 ) / ( count + 1 ), 1 ) for i in range( count ) } )


def _detect_geometry_slices( args, logger, sources, count ):
    """
    Detection, no render, on short slices spread through each file.

    Writes the same detection caches a --preview run at that offset
    would, through betatv's own detection function, so a later preview
    of the same slice reuses them. Rendering is skipped entirely: it is
    most of a preview run's cost and contributes nothing to geometry.
    """
    import betatv

    slice_seconds = getattr( args, 'slice_seconds', None ) or 20.0
    detector = bu_detector.get_detector()
    session = detector.get_session()
    picture_sizes = bu_detector.get_picture_sizes()
    fps = betaconfig.video_censor_fps
    started = time.perf_counter()
    logger.info( "geometry: %d slice(s) of %gs per file, detection only"%( count, slice_seconds ) )
    for index, source in enumerate( sources, 1 ):
        try:
            video = bu_video.open_video_source( source['path'], source['file_hash'], logger )
        except bu_video.VideoOpenError as err:
            logger.warning( "cannot open %s: %s"%( source['name'], err ) )
            continue
        try:
            duration = ( video.num_frames / video.vid_fps ) if video.vid_fps else None
            offsets = geometry_slice_offsets( duration, slice_seconds, count )
            for offset in offsets:
                bounded = slice_seconds if duration and duration > slice_seconds else None
                betatv.detect_boxes_for_video(
                    video, source['name'], session, source['file_hash'], picture_sizes,
                    bu_cache.preview_cache_suffix( True, offset, bounded, duration ), offset, bounded,
                    logger, fps )
            logger.info( "[%d/%d] %s: slices at %s"%( index, len( sources ), source['name'],
                                                     ', '.join( '%.0fs'%o for o in offsets ) ) )
        finally:
            video.cap.release()
    logger.info( "geometry slices finished in %.0fs"%( time.perf_counter() - started, ) )


# --- concurrency -----------------------------------------------------------

class _ThrowawayCaches( object ):
    """
    Point every cache this bench writes at a temp directory, and back.

    A timing that hits a warm cache measures a file read. Each
    measurement here therefore starts from an empty cache of its own,
    and the real caches are never read or written.
    """

    _NAMES = ( 'shot_cut_dir', 'vid_hash_dir', 'transcode_cache_dir' )

    def __enter__( self ):
        import tempfile
        self.root = tempfile.mkdtemp( prefix='betabench-concurrency-' )
        self._saved = { name: getattr( betaconst, name ) for name in self._NAMES }
        self._saved_vid = bu_cache.VID_HASH_DIR
        self.reset()
        return self

    def reset( self ):
        """Empty caches for the next measurement."""
        import shutil
        for name in self._NAMES:
            path = os.path.join( self.root, name )
            shutil.rmtree( path, ignore_errors=True )
            os.makedirs( path, exist_ok=True )
            setattr( betaconst, name, path )
        bu_cache.VID_HASH_DIR = betaconst.vid_hash_dir

    def __exit__( self, *exc ):
        import shutil
        for name, value in self._saved.items():
            setattr( betaconst, name, value )
        bu_cache.VID_HASH_DIR = self._saved_vid
        shutil.rmtree( self.root, ignore_errors=True )
        return False


def _time_overlap_once( source, name, file_hash, session, sizes, fps, threshold,
                        seconds, caches, logger ):
    """(scan, detect, both) wall seconds over the first `seconds` of one file."""
    import betatv

    def scan():
        bu_video.shot_cuts_for_source( source, file_hash, fps, threshold, 0.0, seconds,
                                       logger=logger )

    def detect():
        betatv.detect_boxes_for_video( source, name, session, file_hash, sizes,
                                       '', 0.0, seconds, logger, fps )

    caches.reset()
    started = time.perf_counter()
    scan()
    scan_seconds = time.perf_counter() - started

    caches.reset()
    started = time.perf_counter()
    detect()
    detect_seconds = time.perf_counter() - started

    caches.reset()
    started = time.perf_counter()
    background = bu_video.BackgroundShotCutScan( source, file_hash, fps, threshold, 0.0,
                                                 seconds, logger=logger )
    detect()
    background.result()
    both_seconds = time.perf_counter() - started
    return scan_seconds, detect_seconds, both_seconds


def _measure_overlap( args, logger, video_path, caches ):
    """Scan alone, detection alone, and both at once, on one file."""
    import statistics

    seconds = args.seconds
    fps = betaconfig.video_censor_fps
    threshold = betaconfig.shot_cut_threshold
    file_hash = bu_hash.md5_for_file( video_path, 16 )
    source = bu_video.open_video_source( video_path, file_hash, logger )
    detector = bu_detector.get_detector()
    session = detector.get_session()
    sizes = bu_detector.get_picture_sizes()
    name = os.path.basename( video_path )
    try:
        logger.info( "overlap: %s, first %gs, %d trial(s) after a warm-up"%(
            name, seconds, args.trials ) )
        # Warm-up: the first pass reads the file from disk, every later
        # one from the page cache. Discard it so the trials compare like
        # with like.
        _time_overlap_once( source, name, file_hash, session, sizes, fps, threshold,
                            seconds, caches, logger )
        trials = [ _time_overlap_once( source, name, file_hash, session, sizes, fps,
                                       threshold, seconds, caches, logger )
                   for _ in range( max( 1, args.trials ) ) ]
    finally:
        source.cap.release()

    scan_s = statistics.median( t[0] for t in trials )
    detect_s = statistics.median( t[1] for t in trials )
    both_s = statistics.median( t[2] for t in trials )
    serial_s = scan_s + detect_s
    saved_s = serial_s - both_s
    logger.info( "  scan alone        %7.2fs"%( scan_s, ) )
    logger.info( "  detection alone   %7.2fs"%( detect_s, ) )
    logger.info( "  one after other   %7.2fs   (what a measured-profile file pays)"%( serial_s, ) )
    logger.info( "  at the same time  %7.2fs   (what a declared-profile file pays)"%( both_s, ) )
    logger.info( "  saved             %7.2fs   %.0f%% of the serial time; detection ran %.0f%% "
                 "slower while the scan competed for the CPU"%(
                     saved_s, 100.0 * saved_s / serial_s if serial_s else 0.0,
                     100.0 * ( both_s - detect_s ) / detect_s if detect_s else 0.0 ) )
    if both_s > serial_s:
        logger.warning( "  overlapping was SLOWER than running them in turn on this machine; "
                        "the CPU is the bottleneck, not the GPU" )
    return { 'video': name, 'seconds': seconds, 'trials': len( trials ),
             'scan_seconds': round( scan_s, 3 ), 'detect_seconds': round( detect_s, 3 ),
             'serial_seconds': round( serial_s, 3 ), 'overlapped_seconds': round( both_s, 3 ),
             'saved_seconds': round( saved_s, 3 ) }


def _scan_worker_counts( cores, files ):
    """
    (tested, untested): the worker counts worth timing, split by whether
    these files can show them.

    A pool of N workers handed fewer than N files only ever runs as many
    processes as there are files, so timing 8 workers on 3 files times 3
    workers again and any difference is noise. Those counts are reported
    as untested rather than measured.
    """
    wanted = sorted( { 1, 2, 4, min( cores, 8 ), _default_scan_workers() } )
    wanted = [ n for n in wanted if n <= max( cores, 1 ) ] or [ 1 ]
    tested = [ n for n in wanted if n <= max( files, 1 ) ]
    untested = [ n for n in wanted if n > max( files, 1 ) ]
    return tested, untested


def _scan_bench_file_count( args, cores ):
    """
    Files the worker measurement uses: --max-videos, else two per worker
    at the largest count. Two each keeps one slow file from setting the
    wall time on its own while the other workers sit idle.
    """
    if args.max_videos:
        return max( 1, args.max_videos )
    wanted, _ = _scan_worker_counts( cores, files=1 << 30 )
    return 2 * max( wanted )


def _run_scan_pool( workers, video_paths, hashes, fps, threshold, seconds, caches ):
    """Wall seconds and errors for one pass of every file at `workers`."""
    import concurrent.futures

    caches.reset()
    const_paths = { name: getattr( betaconst, name ) for name in bu_video.SCAN_WORKER_PATHS }
    count = len( video_paths )
    started = time.perf_counter()
    with concurrent.futures.ProcessPoolExecutor( max_workers=workers ) as pool:
        results = list( pool.map( bu_video.scan_whole_file_in_worker, video_paths, hashes,
                                  [ fps ] * count, [ threshold ] * count,
                                  [ const_paths ] * count, [ seconds ] * count,
                                  [ betaconfig.shot_cut_detection_enabled ] * count ) )
    wall = time.perf_counter() - started
    return wall, [ r[3] for r in results if r[3] ]


def _measure_scan_workers( args, logger, video_paths, caches ):
    """structure-scan throughput at several worker counts, on the same files."""
    seconds = args.seconds
    fps = betaconfig.video_censor_fps
    threshold = betaconfig.shot_cut_threshold
    hashes = [ bu_hash.md5_for_file( path, 16 ) for path in video_paths ]
    cores = os.cpu_count() or 1
    counts, untested = _scan_worker_counts( cores, len( video_paths ) )
    logger.info( "" )
    logger.info( "scan workers: %d file(s), first %gs of each, %d core(s), worker counts %s"%(
        len( video_paths ), seconds, cores, counts ) )
    if untested:
        logger.warning( "  %d file(s) cannot show more than %d worker(s), so %s went unmeasured; "
                        "pass --max-videos %d to measure them"%(
                            len( video_paths ), len( video_paths ), untested, 2 * max( untested ) ) )

    # Warm-up pass, discarded: it pulls exactly the bytes the timed
    # passes read into the page cache, so the first count does not pay
    # the disk for the rest. Reading whole files instead would read
    # gigabytes the --seconds window never touches.
    _run_scan_pool( max( counts ), video_paths, hashes, fps, threshold, seconds, caches )

    rows = []
    for workers in counts:
        wall, errors = _run_scan_pool( workers, video_paths, hashes, fps, threshold, seconds,
                                       caches )
        rows.append( { 'workers': workers, 'wall_seconds': round( wall, 3 ), 'errors': errors } )
    base = rows[0]['wall_seconds'] or 1e-9
    best = min( rows, key=lambda r: r['wall_seconds'] )
    # Fewest workers within 5% of the fastest: a near-tie is noise, and
    # fewer workers leave more for whatever else is running.
    choice = min( ( r for r in rows if r['wall_seconds'] <= best['wall_seconds'] * 1.05 ),
                  key=lambda r: r['workers'] )
    for row in rows:
        logger.info( "  %2d worker(s)  %7.2fs   %.2fx vs 1%s"%(
            row['workers'], row['wall_seconds'], base / row['wall_seconds'],
            '   <- use this' if row is choice else '' ) )
        for error in row['errors']:
            logger.warning( "    scan failed: %s"%( error, ) )
    logger.info( "  default is %d; to use the measured best, `python tools/setup/local_config.py "
                 "set structure_scan_workers=%d` (or pass --workers %d to structure-scan once)"%(
                     _default_scan_workers(), choice['workers'], choice['workers'] ) )
    if untested and choice['workers'] == max( counts ):
        logger.info( "  the fastest count was the largest one measured, so more workers may be "
                     "faster still" )
    return { 'files': len( video_paths ), 'seconds': seconds, 'rows': rows,
             'recommended_workers': choice['workers'], 'untested_workers': untested }


def bench_concurrency( args, logger ):
    """
    How much the two concurrency changes save on THIS machine.

      overlap       the shot-cut scan alone, detection alone, and both at
                    once, on the first --seconds of one file (--video, or
                    the first source video). Needs the model and the GPU.
      scan workers  structure-scan's throughput at 1, 2, 4 and more
                    worker processes, on --max-videos files (default:
                    two per worker at the largest count). A count above
                    the number of files is reported as unmeasured.

    Every measurement starts from an empty throwaway cache, after a
    warm-up pass, so no timing is a cache hit and nothing real is read
    or written. --trials repeats the overlap measurement (median kept).
    """
    if not betaconfig.shot_cut_detection_enabled:
        logger.info( "shot-cut concurrency measurements disabled by shot_cut_detection_enabled" )
        return { 'concurrency': {} }
    sources = [ s['path'] for s in selected_source_videos( args, logger ) ]
    if not sources and not args.video:
        logger.warning( "no source videos found" )
        return {}
    results = {}
    with _ThrowawayCaches() as caches:
        try:
            results['overlap'] = _measure_overlap( args, logger, args.video or sources[0], caches )
        except FileNotFoundError as err:
            logger.warning( "overlap skipped: %s"%( err, ) )
        wanted = _scan_bench_file_count( args, os.cpu_count() or 1 )
        paths = sources[ : wanted ] if sources else [ args.video ]
        results['scan_workers'] = _measure_scan_workers( args, logger, paths, caches )
    return { 'concurrency': results }


bench_geometry    = _per_configuration( 'geometry',    _bench_geometry_one )
bench_suppression = _per_configuration( 'suppression', _bench_suppression_one )
bench_dedup       = _per_configuration( 'dedup',       _bench_dedup_one )
bench_hysteresis  = _per_configuration( 'hysteresis',  _bench_hysteresis_one )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

# --- encode ----------------------------------------------------------------

# How far below the current encoder a candidate's SSIM and PSNR may fall,
# in dB, and still count as the same quality. A quarter of a dB is below
# what a viewer can pick out; the encoders under test differ by more
# than that when they differ at all.
ENCODE_QUALITY_TOLERANCE_DB = 0.25

# NVENC's quality scale does not line up with x264's CRF number for
# number, so several cq values are tried and the measurement picks.
DEFAULT_NVENC_CQ = ( 17, 19, 21, 23 )
DEFAULT_NVENC_PRESET = 'p5'


def parse_encoder_spec( spec ):
    """'codec:preset:quality', e.g. 'h264_nvenc:p5:19', as a candidate dict."""
    parts = spec.split( ':' )
    if len( parts ) != 3 or not all( parts ):
        raise ValueError( "encoder spec %r is not codec:preset:quality"%( spec, ) )
    codec, preset, quality = parts
    number = float( quality )
    return { 'codec': codec, 'preset': preset,
             'quality': int( number ) if number.is_integer() else number }


def _baseline_encoder():
    """The encoder the real render uses now, from betaconfig."""
    return { 'codec': getattr( betaconfig, 'encode_video_codec', 'libx264' ),
             'preset': getattr( betaconfig, 'encode_preset', 'fast' ),
             'quality': getattr( betaconfig, 'encode_crf', 17 ) }


def _same_encoder( a, b ):
    return ( a['codec'], str( a['preset'] ), float( a['quality'] ) ) == \
           ( b['codec'], str( b['preset'] ), float( b['quality'] ) )


def encoder_candidates( specs, nvenc_usable ):
    """
    The encoders to time, current one first.

    The current encoder always leads, because every other row is judged
    against it. Without --encoders: two faster x264 presets at the same
    CRF (the CPU-only option), then NVENC at several cq values when this
    machine can open an NVENC session.
    """
    baseline = _baseline_encoder()
    if specs:
        chosen = [ parse_encoder_spec( spec ) for spec in specs ]
    else:
        chosen = []
        if baseline['codec'] == 'libx264':
            chosen += [ { 'codec': 'libx264', 'preset': preset, 'quality': baseline['quality'] }
                        for preset in ( 'faster', 'veryfast' ) if preset != baseline['preset'] ]
        if nvenc_usable:
            chosen += [ { 'codec': 'h264_nvenc', 'preset': DEFAULT_NVENC_PRESET, 'quality': cq }
                        for cq in DEFAULT_NVENC_CQ ]
            chosen.append( { 'codec': 'h264_nvenc', 'preset': 'p7', 'quality': 19 } )
    rest = [ c for c in chosen if not _same_encoder( c, baseline ) ]
    if not nvenc_usable:
        rest = [ c for c in rest if c['codec'] not in bu_render.NVENC_CODECS ]
    return [ baseline ] + rest


def _ffmpeg_lists_encoder( name ):
    import subprocess
    try:
        listing = subprocess.run( [ 'ffmpeg', '-hide_banner', '-encoders' ],
                                  capture_output=True, text=True, timeout=30 ).stdout
    except ( OSError, subprocess.SubprocessError ):
        return False
    return any( line.split()[1:2] == [ name ] for line in listing.splitlines() if line.strip() )


# Moved to betautils_render, which needs it for real renders too; this
# name stays so the encode bench and its tests read the same function.
ffmpeg_error_line = bu_render.ffmpeg_error_line


def probe_nvenc_sessions( wanted ):
    """
    (sessions, reason): how many NVENC encodes run at once here, up to
    `wanted`, and why the rest did not.

    ffmpeg can list h264_nvenc without a GPU or driver that supports it,
    and consumer drivers cap concurrent sessions, so this opens `wanted`
    real encodes at the same time. -re paces each at real time, so all
    of them are open together rather than finishing one by one.
    """
    import subprocess
    if not _ffmpeg_lists_encoder( 'h264_nvenc' ):
        return 0, "this ffmpeg was built without h264_nvenc"
    command = [ 'ffmpeg', '-hide_banner', '-loglevel', 'error', '-re',
                '-f', 'lavfi', '-i', 'testsrc2=size=640x360:rate=30',
                '-frames:v', '45', '-c:v', 'h264_nvenc', '-f', 'null', '-' ]
    processes = [ subprocess.Popen( command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE )
                  for _ in range( max( 1, wanted ) ) ]
    reasons = []
    opened = 0
    for process in processes:
        _out, err = process.communicate()
        if process.returncode == 0:
            opened += 1
        else:
            reasons.append( ffmpeg_error_line( err.decode( 'utf-8', 'replace' ), 'h264_nvenc' )
                            or "exit %d"%( process.returncode, ) )
    return opened, ( reasons[0] if reasons else None )


def _pick_encode_video( args, logger ):
    """
    --video, else the source video with the most pixels per frame, from
    the --first-videos / --videos-per-folder subset when one is given.
    """
    import cv2
    if args.video:
        return args.video
    best = None
    for source in selected_source_videos( args, logger ):
        capture = cv2.VideoCapture( source['path'] )
        try:
            pixels = ( int( capture.get( cv2.CAP_PROP_FRAME_WIDTH ) )
                       * int( capture.get( cv2.CAP_PROP_FRAME_HEIGHT ) ) )
        finally:
            capture.release()
        if pixels and ( best is None or pixels > best[0] ):
            best = ( pixels, source['path'] )
    return best[1] if best else None


def encode_segments( total_frames, fps, seconds, workers ):
    """
    (start_frame, frame_count) for each worker: one --seconds window
    each, back to back from a quarter of the way in, the way the real
    render hands each worker its own chunk. Pulled earlier, then
    shortened, when the file is too short for all of them.
    """
    per_worker = max( 1, int( round( seconds * fps ) ) )
    workers = max( 1, workers )
    needed = per_worker * workers
    if needed > total_frames:
        per_worker = max( 1, total_frames // workers )
        needed = per_worker * workers
    start = min( int( total_frames * 0.25 ), max( 0, total_frames - needed ) )
    return [ ( start + index * per_worker, per_worker ) for index in range( workers ) ]


def _run_segments( video_path, segments, width, height, fps, candidate, threads, out_dir,
                   frame_transform=None, decoder_threads=None ):
    """
    Wall seconds and per-segment results for one pass: each segment on
    its own thread, decoding with OpenCV and, when `candidate` is given,
    piping raw frames into the real render's chunk encode command.
    candidate None times decoding alone. frame_transform, when given, is
    applied to each decoded frame before it is encoded, on the worker's
    own thread, the way the real render composites its censor.
    decoder_threads sets each segment's decoder thread count, as
    render_decode_threads does for a real render; None is OpenCV's own.
    """
    import subprocess
    import cv2
    from concurrent.futures import ThreadPoolExecutor

    def one( indexed ):
        index, ( start, count ) = indexed
        result = { 'index': index, 'start': start, 'frames': 0, 'path': None, 'error': None }
        capture = bu_video.open_capture_with_threads( video_path, decoder_threads )
        process = None
        stderr = None
        try:
            capture.set( cv2.CAP_PROP_POS_FRAMES, start )
            if candidate is not None:
                result['path'] = os.path.join( out_dir, 'segment%02d.mkv'%( index, ) )
                command = bu_render._chunk_encode_command(
                    result['path'], width, height, fps, candidate['preset'], threads,
                    codec=candidate['codec'], quality=candidate['quality'] )
                stderr = open( result['path'] + '.stderr', 'wb' )
                process = subprocess.Popen( command, stdin=subprocess.PIPE, stderr=stderr )
            while result['frames'] < count:
                ok, frame = capture.read()
                if not ok or frame is None:
                    break
                if frame_transform is not None:
                    frame = frame_transform( frame )
                if process is not None:
                    process.stdin.write( memoryview( frame ) if frame.flags['C_CONTIGUOUS']
                                         else frame.tobytes() )
                result['frames'] += 1
        except ( BrokenPipeError, OSError ) as err:
            result['error'] = repr( err )
        finally:
            capture.release()
            if process is not None:
                try:
                    process.stdin.close()
                except OSError:
                    pass
                process.wait()
                stderr.close()
                if process.returncode != 0:
                    with open( result['path'] + '.stderr', 'rb' ) as handle:
                        text = handle.read().decode( 'utf-8', 'replace' )
                    result['error'] = ( ffmpeg_error_line( text, candidate['codec'] )
                                        or "ffmpeg exited %d"%( process.returncode, ) )
        if result['error'] is None and result['frames'] < count:
            result['error'] = "decoded %d of %d frames"%( result['frames'], count )
        return result

    started = time.perf_counter()
    with ThreadPoolExecutor( max_workers=len( segments ) ) as pool:
        results = list( pool.map( one, enumerate( segments ) ) )
    return time.perf_counter() - started, results


def _luma( frame ):
    import cv2
    return cv2.cvtColor( frame, cv2.COLOR_BGR2YCrCb )[:, :, 0].astype( 'float32' )


def frame_quality( reference, distorted ):
    """
    (mse, ssim) of two BGR frames, on luma, which is where encoders
    spend their bits and where viewers see loss. SSIM is the standard
    11x11 Gaussian form (Wang et al. 2004).
    """
    import cv2
    a = _luma( reference )
    b = _luma( distorted )
    mse = float( ( ( a - b ) ** 2 ).mean() )
    c1 = ( 0.01 * 255 ) ** 2
    c2 = ( 0.03 * 255 ) ** 2
    blur = lambda image: cv2.GaussianBlur( image, ( 11, 11 ), 1.5 )
    mu_a, mu_b = blur( a ), blur( b )
    var_a = blur( a * a ) - mu_a * mu_a
    var_b = blur( b * b ) - mu_b * mu_b
    cov = blur( a * b ) - mu_a * mu_b
    ssim_map = ( ( 2 * mu_a * mu_b + c1 ) * ( 2 * cov + c2 ) ) / \
               ( ( mu_a * mu_a + mu_b * mu_b + c1 ) * ( var_a + var_b + c2 ) )
    return mse, float( ssim_map.mean() )


def psnr_db( mse ):
    """PSNR in dB for 8-bit video; identical frames report 100."""
    return 100.0 if mse <= 1e-10 else 10.0 * math.log10( 255.0 ** 2 / mse )


def ssim_db( ssim ):
    """SSIM as dB, -10*log10(1 - SSIM), so 0.99 and 0.999 read as 20 and 30."""
    return 100.0 if ssim >= 1.0 - 1e-10 else -10.0 * math.log10( 1.0 - ssim )


def _measure_encode_quality( video_path, segment_results, stride ):
    """
    (psnr_db, ssim_db, frames_out) of a pass's encoded segments against
    the source frames they were made from, every `stride`-th frame.
    """
    import cv2
    from concurrent.futures import ThreadPoolExecutor

    def one( result ):
        source = cv2.VideoCapture( video_path )
        encoded = cv2.VideoCapture( result['path'] )
        scores = []
        frames_out = 0
        try:
            source.set( cv2.CAP_PROP_POS_FRAMES, result['start'] )
            for index in range( result['frames'] ):
                if not encoded.grab():
                    break
                frames_out += 1
                if not source.grab():
                    break
                if index % stride == 0:
                    _ok, reference = source.retrieve()
                    _ok, distorted = encoded.retrieve()
                    scores.append( frame_quality( reference, distorted ) )
            while encoded.grab():
                frames_out += 1
        finally:
            source.release()
            encoded.release()
        return scores, frames_out

    with ThreadPoolExecutor( max_workers=len( segment_results ) ) as pool:
        per_segment = list( pool.map( one, segment_results ) )
    scores = [ score for segment, _count in per_segment for score in segment ]
    frames_out = sum( count for _segment, count in per_segment )
    if not scores:
        return None, None, frames_out
    mean_mse = statistics.fmean( mse for mse, _ssim in scores )
    mean_ssim = statistics.fmean( ssim for _mse, ssim in scores )
    return psnr_db( mean_mse ), ssim_db( mean_ssim ), frames_out


# How much faster than the current encoder a candidate must be to count
# as faster. On an RTX 3070 Laptop h264_nvenc p1 and p5 both rendered 4K at 39.1
# fr/s, and p1 was recommended for a speed difference in the third digit
# while writing 25% bigger files.
ENCODE_SPEED_NOISE = 0.03
# How much smaller a candidate's output must be to recommend it at the
# same speed and quality.
ENCODE_SIZE_GAIN = 0.10


def choose_encoder( rows, tolerance_db=ENCODE_QUALITY_TOLERANCE_DB, speed_noise=ENCODE_SPEED_NOISE,
                    size_gain=ENCODE_SIZE_GAIN ):
    """
    The encoder to recommend, judged against the current one (rows[0]).

    Only rows whose SSIM and PSNR are both within tolerance_db of the
    current encoder's take part. Of those, one that renders more than
    speed_noise faster wins, the fastest of them, a near tie going to
    the smaller output. Failing that, one as fast within speed_noise
    whose output is more than size_gain smaller. Otherwise the current
    encoder: a difference inside the noise is not a reason to switch.
    None when the current encoder itself failed, since nothing can be
    judged.
    """
    baseline = rows[0]
    if baseline.get( 'error' ) or baseline.get( 'ssim_db' ) is None:
        return None
    eligible = [ row for row in rows
                 if not row.get( 'error' ) and row.get( 'ssim_db' ) is not None
                 and row['ssim_db'] >= baseline['ssim_db'] - tolerance_db
                 and row['psnr_db'] >= baseline['psnr_db'] - tolerance_db ]
    faster = [ row for row in eligible if row['fps'] > baseline['fps'] * ( 1.0 + speed_noise ) ]
    if faster:
        best = max( row['fps'] for row in faster )
        return min( ( row for row in faster if row['fps'] >= best * ( 1.0 - speed_noise ) ),
                    key=lambda row: row['bytes'] )
    smaller = [ row for row in eligible if row is not baseline
                and row['fps'] >= baseline['fps'] * ( 1.0 - speed_noise )
                and row['bytes'] < baseline['bytes'] * ( 1.0 - size_gain ) ]
    if smaller:
        return min( smaller, key=lambda row: row['bytes'] )
    return baseline


def real_render_fps( width, height ):
    """
    (median frames/s, runs) of past full renders at this resolution, from
    the stats log. Only renders that built every chunk count; a resumed
    render's time covers part of the file.
    """
    path = bu_paths.resolve( getattr( betaconfig, 'stats_path', None ) or _default_stats_path() )
    rates = []
    try:
        for line in retained_lines( path ):
            try:
                record = json.loads( line )
            except ValueError:
                continue
            if ( record.get( 'video_width' ) == width and record.get( 'video_height' ) == height
                 and not record.get( 'preview_mode' )
                 and ( record.get( 'encode_seconds' ) or 0 ) > 0
                 and ( record.get( 'render_frames_written' ) or 0 ) > 0
                 and not record.get( 'render_chunks_reused' ) ):
                rates.append( record['render_frames_written'] / record['encode_seconds'] )
    except OSError:
        return None, 0
    return ( statistics.median( rates ) if rates else None ), len( rates )


def _default_stats_path():
    import betautils_log
    return betautils_log.DEFAULT_STATS_PATH


def predicted_render_fps( real_fps, baseline_fps, candidate_fps ):
    """
    A real render's frames/s with the candidate encoder in place of the
    current one.

    A real render frame costs what this bench measures (decode and
    encode) plus what it leaves out (compositing the censor, the Python
    loop). The bench's own baseline row tells how much of the real cost
    is decode and encode, so the rest is 1/real - 1/baseline per frame,
    assumed the same whichever encoder runs. That assumption flatters a
    CPU encoder swapped for another CPU encoder less than it flatters
    NVENC, which also hands the compositing the cores x264 was using,
    so for NVENC this is if anything conservative.
    """
    if not ( real_fps and baseline_fps and candidate_fps ):
        return None
    rest = max( 0.0, 1.0 / real_fps - 1.0 / baseline_fps )
    return 1.0 / ( rest + 1.0 / candidate_fps )


def _encoder_label( candidate ):
    return "%s %s q%s"%( candidate['codec'], candidate['preset'], candidate['quality'] )


def bench_encode( args, logger ):
    """
    How fast each encoder renders here, and at what quality.

    Decodes the same stretch of one video (--video, else the source with
    the most pixels per frame) and pipes it through the real render's
    chunk encode command once per encoder: the current one from
    betaconfig, faster x264 presets, and NVENC at several cq values when
    this machine can open NVENC sessions. Runs the real render's worker
    count, each worker on its own --seconds window. Every output is then
    compared frame by frame with the source (SSIM and PSNR on luma).

    The recommendation is the fastest encoder whose quality is within
    a quarter of a dB of the current one on both measures. Decoding
    alone is timed too, as the ceiling no encoder can beat, and past
    real renders at this resolution, from the stats log, turn the
    measured speedup into an estimate for a real render, which also
    composites the censor.
    """
    import shutil
    import tempfile
    import cv2

    video_path = _pick_encode_video( args, logger )
    if not video_path:
        logger.warning( "no source videos found; pass --video" )
        return {}
    capture = cv2.VideoCapture( video_path )
    try:
        width = int( capture.get( cv2.CAP_PROP_FRAME_WIDTH ) )
        height = int( capture.get( cv2.CAP_PROP_FRAME_HEIGHT ) )
        fps = capture.get( cv2.CAP_PROP_FPS ) or 30.0
        total_frames = int( capture.get( cv2.CAP_PROP_FRAME_COUNT ) )
    finally:
        capture.release()
    if not ( width and height and total_frames ):
        raise RuntimeError( "cannot read %s"%( video_path, ) )

    # The real render's count at this frame size, memory cap included,
    # or the bench would run more 4K workers than a render ever does.
    workers = args.workers or bu_render.plan_worker_count(
        1 << 30, width, height, bu_render.available_memory_bytes(), logger )[0]
    threads = bu_render._encoder_threads( workers )
    segments = encode_segments( total_frames, fps, args.seconds, workers )
    stride = max( 1, args.quality_stride )
    logger.info( "encode: %s, %dx%d at %.3g fps"%( os.path.basename( video_path ), width, height, fps ) )
    logger.info( "  %d worker(s) like the real render, %d encoder thread(s) each, %d frames per "
                 "worker from %.0fs in; quality on every %s frame"%(
                     len( segments ), threads, segments[0][1], segments[0][0] / fps,
                     'single' if stride == 1 else '%dth'%( stride, ) ) )

    nvenc_sessions, nvenc_reason = probe_nvenc_sessions( len( segments ) )
    if nvenc_sessions == 0:
        logger.info( "  NVENC unavailable: %s"%( nvenc_reason, ) )
    elif nvenc_sessions < len( segments ):
        logger.warning( "  NVENC opened only %d of %d sessions at once (%s); NVENC rows run %d "
                        "worker(s), and a real NVENC render would need render_workers = %d"%(
                            nvenc_sessions, len( segments ), nvenc_reason, nvenc_sessions,
                            nvenc_sessions ) )
    else:
        logger.info( "  NVENC: %d concurrent sessions opened"%( nvenc_sessions, ) )

    candidates = encoder_candidates( args.encoders, nvenc_sessions > 0 )
    scratch = tempfile.mkdtemp( prefix='betabench-encode-',
                                dir=betaconst.benchmark_dir if os.path.isdir( betaconst.benchmark_dir )
                                else None )
    rows = []
    try:
        decode_wall, decoded = _run_segments( video_path, segments, width, height, fps,
                                              None, threads, scratch )
        decode_frames = sum( r['frames'] for r in decoded )
        decode_fps = decode_frames / decode_wall if decode_wall else 0.0

        for candidate in candidates:
            is_nvenc = candidate['codec'] in bu_render.NVENC_CODECS
            run_segments = segments[ : nvenc_sessions ] if is_nvenc else segments
            out_dir = os.path.join( scratch, 'run%02d'%( len( rows ), ) )
            os.makedirs( out_dir )
            logger.debug( "encode: timing %s on %d worker(s)"%(
                _encoder_label( candidate ), len( run_segments ) ) )
            wall, results = _run_segments( video_path, run_segments, width, height, fps,
                                           candidate, threads, out_dir )
            frames = sum( r['frames'] for r in results )
            errors = [ r['error'] for r in results if r['error'] ]
            row = dict( candidate, workers=len( run_segments ), frames=frames,
                        seconds=round( wall, 3 ), fps=( frames / wall if wall else 0.0 ),
                        video_seconds=frames / fps, error=( errors[0] if errors else None ),
                        bytes=0, psnr_db=None, ssim_db=None )
            if not errors:
                row['bytes'] = sum( os.path.getsize( r['path'] ) for r in results )
                row['psnr_db'], row['ssim_db'], frames_out = _measure_encode_quality(
                    video_path, results, stride )
                if frames_out != frames:
                    row['error'] = "encoded %d frames from %d"%( frames_out, frames )
            rows.append( row )
            shutil.rmtree( out_dir, ignore_errors=True )
    finally:
        shutil.rmtree( scratch, ignore_errors=True )

    choice = choose_encoder( rows )
    baseline = rows[0]
    real_fps, real_runs = real_render_fps( width, height )
    _log_encode_table( logger, rows, choice, decode_fps )
    result = { 'video': video_path, 'width': width, 'height': height, 'fps': fps,
               'workers': len( segments ), 'encoder_threads': threads,
               'frames_per_worker': segments[0][1], 'nvenc_sessions': nvenc_sessions,
               'nvenc_unavailable_reason': nvenc_reason if nvenc_sessions == 0 else None,
               'decode_fps': round( decode_fps, 2 ), 'rows': rows,
               'recommended': choice, 'real_render_fps': real_fps, 'real_render_runs': real_runs,
               'predicted_render_fps': None }

    if choice is None:
        logger.warning( "  the current encoder failed, so nothing could be judged against it" )
        return { 'encode': result }
    if real_fps:
        predicted = predicted_render_fps( real_fps, baseline['fps'], choice['fps'] )
        result['predicted_render_fps'] = predicted
        logger.info( "" )
        logger.info( "  your real %dx%d renders: %.1f fr/s (median of %d run(s), with censoring)"%(
            width, height, real_fps, real_runs ) )
        if choice is not baseline and predicted:
            logger.info( "  with %s: about %.1f fr/s, %.0f%% less render time (estimate: the "
                         "censor compositing the bench leaves out is assumed unchanged)"%(
                             _encoder_label( choice ), predicted,
                             100.0 * ( 1.0 - real_fps / predicted ) ) )
    else:
        logger.info( "  no past full render at %dx%d in the stats log, so no real-render estimate"%(
            width, height ) )

    logger.info( "" )
    if choice is baseline:
        logger.info( "  keep the current encoder: nothing faster matched its quality" )
    else:
        logger.info( "  to switch, set in betaconfig_local.py (tools/setup/local_config.py set NAME=VALUE):" )
        logger.info( "    encode_video_codec = '%s'"%( choice['codec'], ) )
        logger.info( "    encode_preset = '%s'"%( choice['preset'], ) )
        logger.info( "    encode_crf = %s%s"%( choice['quality'],
                     "   (NVENC reads it as -cq)" if choice['codec'] in bu_render.NVENC_CODECS else '' ) )
        if choice['codec'] in bu_render.NVENC_CODECS:
            if nvenc_sessions < len( segments ):
                logger.info( "    render_workers = %d"%( nvenc_sessions, ) )
            logger.info( "  preview_encode_preset needs no change: x264 preset names are "
                         "translated for NVENC" )
    return { 'encode': result }


def _log_encode_table( logger, rows, choice, decode_fps ):
    baseline = rows[0]
    baseline_ok = not baseline.get( 'error' ) and baseline.get( 'ssim_db' ) is not None
    logger.info( "" )
    logger.info( "  %-26s %4s %7s %7s %6s %8s %8s  %s"%(
        'encoder', 'wkrs', 'fr/s', 'vs now', 'Mb/s', 'SSIM dB', 'PSNR dB', 'verdict' ) )
    logger.info( "  %-26s %4d %7.1f %7s %6s %8s %8s  %s"%(
        'decode only', baseline['workers'], decode_fps, '', '', '', '',
        'the ceiling: no encoder renders faster than this' ) )
    for row in rows:
        label = _encoder_label( row )
        if row.get( 'error' ):
            logger.warning( "  %-26s %4d %7s %7s %6s %8s %8s  failed: %s"%(
                label, row['workers'], '', '', '', '', '', row['error'] ) )
            continue
        speed = '%.2fx'%( row['fps'] / baseline['fps'], ) if baseline_ok else ''
        megabits_per_second = ( 8.0 * row['bytes'] / 1e6 / row['video_seconds']
                                if row.get( 'video_seconds' ) else 0.0 )
        if row is baseline:
            verdict = 'current config'
        elif row is choice:
            verdict = ( 'as good, faster  <- use this'
                        if row['fps'] > baseline['fps'] * ( 1.0 + ENCODE_SPEED_NOISE )
                        else 'as good and as fast, smaller files  <- use this' )
        elif baseline_ok and abs( row['fps'] - baseline['fps'] ) <= baseline['fps'] * ENCODE_SPEED_NOISE \
                and not ( row['ssim_db'] < baseline['ssim_db'] - ENCODE_QUALITY_TOLERANCE_DB
                          or row['psnr_db'] < baseline['psnr_db'] - ENCODE_QUALITY_TOLERANCE_DB ):
            verdict = 'as good, no faster'
        elif baseline_ok and ( row['ssim_db'] < baseline['ssim_db'] - ENCODE_QUALITY_TOLERANCE_DB
                               or row['psnr_db'] < baseline['psnr_db'] - ENCODE_QUALITY_TOLERANCE_DB ):
            verdict = 'lower quality (%+.2f dB SSIM, %+.2f dB PSNR)'%(
                row['ssim_db'] - baseline['ssim_db'], row['psnr_db'] - baseline['psnr_db'] )
        else:
            verdict = 'as good, not the fastest'
        logger.info( "  %-26s %4d %7.1f %7s %6.1f %8.2f %8.2f  %s"%(
            label, row['workers'], row['fps'], speed, megabits_per_second,
            row['ssim_db'], row['psnr_db'], verdict ) )


# ---------------------------------------------------------------------------
# reverse: what reverse mode would cost to render, before it is built
# ---------------------------------------------------------------------------
#
# Phase 0 of the reverse-mode plan. Reverse mode obscures the whole frame with a frame style
# while a trigger is live, then restores "windows" over the detections.
# Today a frame with no censored box costs almost nothing to render; in
# reverse mode every triggered frame pays for a full-frame censor. Whether
# that is affordable, and which frame style to default to, are questions
# about THIS machine and THIS footage, so they are measured here rather
# than argued from a cloud box's numbers.
#
# The compositor below is a prototype of the plan's design, not app code.
# It exists so the cost of the design can be known before it is written.

# strength is a percent of the frame's shorter side under
# censor_scale_strategy 'feature'. The first entry is the shipped frame
# style (blur 7, about a 76 px kernel at 1080p, dimmed 40%) and is what the
# pipeline rows use; 7 without dim shows what the dimming costs, and 20 is
# the earlier default, about a 216 px kernel. Pixel strength 20 would mean 216 px
# blocks, a 9x5 grid at 1080p, which nobody would choose for a frame; 4 is
# about 43 px blocks. Block cost barely depends on block size, so the
# choice affects the look, not this measurement.
REVERSE_FRAME_STYLES = (
    { 'type': 'blur',  'method': 'triple_box', 'strength': 7, 'dim': 0.4 },
    { 'type': 'blur',  'method': 'triple_box', 'strength': 7 },
    { 'type': 'blur',  'method': 'triple_box', 'strength': 20 },
    { 'type': 'blur',  'method': 'box',        'strength': 20 },
    { 'type': 'blur',  'method': 'gaussian',   'strength': 20 },
    { 'type': 'pixel', 'pattern': 'mosaic',    'strength': 4 },
    { 'type': 'pixel', 'pattern': 'hex',       'strength': 4 },
    { 'type': 'bar' },
)
REVERSE_PIPELINE_STYLE = REVERSE_FRAME_STYLES[0]

# Window sizes as a fraction of frame area: exposed_breast p50 and p99
# from a full 56-video run.
REVERSE_WINDOW_AREA_FRACTIONS = ( ( 'p50', 0.0105 ), ( 'p99', 0.1031 ) )
REVERSE_WINDOW_SHAPE = 'ellipse'
REVERSE_WINDOW_FEATHER = 0.3
REVERSE_CENSORED_WINDOW_STYLE = { 'type': 'pixel', 'pattern': 'mosaic', 'strength': 30 }

# One call slower than this is timed once rather than in repeated trials.
# An exact Gaussian over a whole frame can take seconds per call, and a
# trials x repeats burst of it would hold the run for many minutes to
# confirm a number that is already disqualifying.
REVERSE_SLOW_CALL_MS = 250.0

REVERSE_SUMMARY_BEGIN = "=== reverse mode cost: summary ==="
REVERSE_SUMMARY_END = "=== end of reverse mode summary ==="


def reverse_window_rects( width, height, area_fraction, count ):
    """
    `count` same-sized windows, side by side across the middle of the frame.

    Each window keeps the frame's aspect ratio and covers area_fraction of
    it. Positions are fixed: the cost of a blend depends on the window's
    size, not on where it sits.
    """
    side = math.sqrt( area_fraction )
    w = max( 2, int( width * side ) )
    h = max( 2, int( height * side ) )
    y = max( 0, ( height - h ) // 2 )
    step = width // ( count + 1 )
    return [ ( max( 0, min( width - w, step * ( index + 1 ) - w // 2 ) ), y, w, h )
             for index in range( count ) ]


def reverse_blend_window( out, shown, rect, shape, feather ):
    """
    Blend `shown` into `out` over one window, through the window's alpha.

    `shown` is either the original frame (a show window) or a buffer the
    same size holding the censored original (a censored window). The alpha
    is applied ONCE here: rendering the style with its own shape mask and
    then blending again would leave a ring of clear original at a feathered
    edge, which in reverse mode is a reveal.
    """
    import numpy as np
    import betautils_censor as bu_censor
    x, y, w, h = rect
    alpha = bu_censor._alpha_for( shape, w, h, feather )
    under = out[ y:y+h, x:x+w ].astype( np.float32 )
    over = shown[ y:y+h, x:x+w ].astype( np.float32 )
    out[ y:y+h, x:x+w ] = ( alpha*over + ( 1.0 - alpha )*under ).astype( out.dtype )
    return out


def reverse_composite( frame, frame_style, show_rects ):
    """
    One triggered frame as the plan describes it: frame style over the
    whole frame, then each show window restored from the original.
    Returns a new array; `frame` is not modified.
    """
    import betautils_censor as bu_censor
    height, width = frame.shape[:2]
    out = frame.copy()
    bu_censor.obscure_full_frame( out, frame_style )
    for rect in show_rects:
        reverse_blend_window( out, frame, rect, REVERSE_WINDOW_SHAPE, REVERSE_WINDOW_FEATHER )
    return out


def _style_label( style ):
    variant = style.get( 'pattern' ) or style.get( 'method' ) or 'solid'
    strength = style.get( 'strength' )
    return "%s/%s%s%s"%( style['type'], variant, '' if strength is None else ' s%g'%( strength, ),
                         ' dim %g'%( style['dim'], ) if style.get( 'dim' ) else '' )


def _time_call_ms( call, trials, repeats ):
    """
    (median, min, max, trials actually run) in ms per call.

    Times one call first. Past REVERSE_SLOW_CALL_MS that single call is
    the answer, so a disqualifying number does not cost minutes to repeat.
    """
    started = time.perf_counter()
    call()
    first_ms = 1000.0 * ( time.perf_counter() - started )
    if first_ms > REVERSE_SLOW_CALL_MS:
        return first_ms, first_ms, first_ms, 1
    samples = []
    for _trial in range( max( 1, trials ) ):
        started = time.perf_counter()
        for _ in range( max( 1, repeats ) ):
            call()
        samples.append( 1000.0 * ( time.perf_counter() - started ) / max( 1, repeats ) )
    samples.sort()
    return statistics.median( samples ), samples[0], samples[-1], len( samples )


def _sample_frames( video_path, count ):
    """`count` decoded frames spread from 20% to 80% of the file."""
    import cv2
    capture = cv2.VideoCapture( video_path )
    frames = []
    try:
        total = int( capture.get( cv2.CAP_PROP_FRAME_COUNT ) )
        for index in range( count ):
            position = int( total * ( 0.2 + 0.6 * index / max( 1, count - 1 ) ) )
            capture.set( cv2.CAP_PROP_POS_FRAMES, position )
            ok, frame = capture.read()
            if ok and frame is not None:
                frames.append( frame )
    finally:
        capture.release()
    return frames


def _reverse_op_costs( frames, args, logger ):
    """
    Part 1: per-frame cost of each piece of the compositor, on real frames.

    Single-threaded OpenCV: render workers are threads in one process and
    share OpenCV's pool, so with every worker busy an op gets about one
    core. Timing it with every core free would understate it. Part 2 runs
    the real concurrency and is the number to trust for wall clock.
    """
    import cv2
    import numpy as np
    import betautils_censor as bu_censor

    height, width = frames[0].shape[:2]
    rows = []
    previous_threads = cv2.getNumThreads()
    cv2.setNumThreads( 1 )
    try:
        def record( name, call ):
            median_ms, low_ms, high_ms, trials = _time_call_ms( call, args.trials, args.repeats )
            rows.append( { 'op': name, 'ms_per_frame': round( median_ms, 3 ),
                           'ms_min': round( low_ms, 3 ), 'ms_max': round( high_ms, 3 ),
                           'trials': trials } )
            logger.debug( "reverse: %-34s %8.2f ms (%.2f-%.2f, %d trial(s))"%(
                name, median_ms, low_ms, high_ms, trials ) )

        frame = frames[0]
        record( "copy original (needed by every window)", lambda: frame.copy() )

        for style in REVERSE_FRAME_STYLES:
            working = frame.copy()
            record( "frame layer: %s"%( _style_label( style ), ),
                    lambda style=style, working=working: bu_censor.obscure_full_frame( working, style ) )

        blurred = frame.copy()
        bu_censor.obscure_full_frame( blurred, REVERSE_PIPELINE_STYLE )
        for size_label, area_fraction in REVERSE_WINDOW_AREA_FRACTIONS:
            rects = reverse_window_rects( width, height, area_fraction, 2 )
            working = blurred.copy()
            record( "2 show windows, %s size"%( size_label, ),
                    lambda rects=rects, working=working: [
                        reverse_blend_window( working, frame, rect, REVERSE_WINDOW_SHAPE,
                                              REVERSE_WINDOW_FEATHER ) for rect in rects ] )

            rect = rects[0]
            x, y, w, h = rect
            censored = frame.copy()
            region_box = { 'x': x, 'y': y, 'w': w, 'h': h,
                           'censor_style': REVERSE_CENSORED_WINDOW_STYLE, 'censor_shape': 'box',
                           'censor_sticker_seed': 0.5, 'label': 'reverse_window',
                           'score': 1.0, 'start': 0.0, 'end': 1.0 }

            def censored_window( rect=rect, region_box=region_box, working=working,
                                 censored=censored ):
                bu_censor.censor_image( censored, region_box )
                reverse_blend_window( working, censored, rect, REVERSE_WINDOW_SHAPE,
                                      REVERSE_WINDOW_FEATHER )
            record( "1 censored window, %s size"%( size_label, ), censored_window )

        other = frames[-1]
        output = np.empty_like( frame )
        record( "fade: scalar blend of two frames",
                lambda: cv2.addWeighted( frame, 0.5, other, 0.5, 0.0, dst=output ) )

        show_rects = reverse_window_rects( width, height, REVERSE_WINDOW_AREA_FRACTIONS[0][1], 2 )
        record( "whole triggered frame (pipeline pass)",
                lambda: reverse_composite( frame, REVERSE_PIPELINE_STYLE, show_rects ) )
    finally:
        cv2.setNumThreads( previous_threads )
    return rows


def _merged_seconds( intervals, limit ):
    """Total length of the union of (start, end) intervals, clipped to [0, limit]."""
    total = 0.0
    current_start = current_end = None
    for start, end in sorted( intervals ):
        start, end = max( 0.0, start ), min( limit, end )
        if end <= start:
            continue
        if current_end is None or start > current_end:
            if current_end is not None:
                total += current_end - current_start
            current_start, current_end = start, end
        else:
            current_end = max( current_end, end )
    if current_end is not None:
        total += current_end - current_start
    return total


def trigger_seconds( sample_times, sample_fps, hold_seconds, duration_seconds ):
    """
    Seconds a trigger would be live, given the times it fired.

    Each firing covers its own sample period plus the hold. The union is
    taken, so overlapping holds are not double counted.
    """
    period = 1.0 / sample_fps if sample_fps else 0.0
    return _merged_seconds( [ ( t, t + period + hold_seconds ) for t in sample_times ],
                            duration_seconds )


def _reverse_trigger_share( args, logger ):
    """
    Part 3: how much of each file's RUNTIME a trigger would hold on.

    The decision is denominated in render seconds per file, so this is
    weighted by duration (seconds triggered / seconds of video), never by
    counting detections. Untriggered frames under passthrough cost what
    they cost today, so this share is the multiplier on Part 2's cost.

    Uses whole-file detection caches of the selected backend only. A
    preview slice cannot say what share of the FILE is triggered, and two
    backends' boxes for one file would double count. Raw detections stand
    in for the trigger's post-suppression ones; the labels are
    items_to_censor, standing in for the window labels that do not exist
    yet. Both are approximations and are logged as such.
    """
    labels = set( getattr( betaconfig, 'items_to_censor', [] ) )
    backend_name = getattr( args, 'backend', None ) or bu_detector.selected_backend_name()
    floor = bu_detector.global_min_prob()
    if args.trigger_min_prob < floor:
        logger.warning( "trigger min_prob %.2f is below the cache floor global_min_prob %.2f; "
                        "detections under %.2f were never cached, so the share is a floor"%(
                            args.trigger_min_prob, floor, floor ) )

    sources = selected_source_videos( args, logger )
    path_by_hash = {}
    for source in sources:
        try:
            path_by_hash[ bu_hash.md5_for_file( source['path'], 16 ) ] = source['path']
        except OSError as err:
            logger.warning( "cannot read %s: %s"%( source['path'], err ) )
    bu_hash.flush_file_hash_memo()

    groups = {}
    for path in glob.glob( os.path.join( bu_cache.VID_HASH_DIR, '*.gz' ) ):
        parsed = bu_cache.parse_any_cache_name( path )
        if ( not parsed or parsed['preview_suffix'] or parsed['backend'] != backend_name
                or parsed['file_hash'] not in path_by_hash ):
            continue
        key = ( parsed['file_hash'], parsed['size'], parsed['fps'], parsed['detection_key'] )
        groups.setdefault( key, [] ).append( path )

    # One configuration per file: the finest sample rate, since a sparser
    # one undercounts short triggers. Ties go to the larger picture size.
    chosen = {}
    for key in groups:
        file_hash, size, fps, _detection_key = key
        if file_hash not in chosen or ( fps, size ) > chosen[file_hash][1:3]:
            chosen[file_hash] = ( key, fps, size )

    rows = []
    for file_hash, ( key, fps, size ) in sorted( chosen.items() ):
        duration = bu_video.probe_duration_seconds( path_by_hash[file_hash] )
        if not duration:
            continue
        times = set()
        for path in groups[key]:
            try:
                for box in bu_hash.read_json( path ):
                    if ( box.get( 'class_id' ) in labels
                            and float( box.get( 'score', 0.0 ) ) >= args.trigger_min_prob ):
                        times.add( round( float( box.get( 't', 0.0 ) ), 4 ) )
            except Exception as err:                       # noqa: BLE001
                logger.debug( "reverse: skipping unreadable cache %s: %r"%( path, err ) )
        covered = trigger_seconds( times, fps, args.trigger_hold, duration )
        rows.append( { 'file_hash': file_hash,
                       'source': os.path.basename( path_by_hash[file_hash] ),
                       'duration_seconds': round( duration, 1 ),
                       'triggered_seconds': round( covered, 1 ),
                       'share': round( covered / duration, 4 ),
                       'cache_configuration': '%s @%d %gfps'%( backend_name, size, fps ) } )

    total_duration = sum( row['duration_seconds'] for row in rows )
    total_triggered = sum( row['triggered_seconds'] for row in rows )
    return {
        'backend': backend_name,
        'labels': sorted( labels ),
        'trigger_min_prob': args.trigger_min_prob,
        'trigger_hold_seconds': args.trigger_hold,
        'files_with_whole_file_cache': len( rows ),
        'source_files': len( path_by_hash ),
        'duration_seconds': round( total_duration, 1 ),
        'triggered_seconds': round( total_triggered, 1 ),
        'share_by_duration': ( total_triggered / total_duration ) if total_duration else None,
        'share_per_file': describe( [ row['share'] for row in rows ] ),
        'files': rows,
    }


def bench_reverse( args, logger ):
    """
    What reverse mode would cost to render on this machine, and how much
    of the library it would apply to.

      Part 1  per-frame cost of each compositor piece on real frames: each
              candidate frame style through the real renderers, window
              blends at typical and large sizes, a censored window, the
              fade blend.
      Part 2  the real render pipeline twice over the same footage (decode,
              composite, the real chunk encode command, the real worker
              count): as today with no censor, then with the frame layer and
              two show windows on every frame. The difference is what a
              triggered frame costs; the size difference is what blurring
              does to the encode.
      Part 3  the share of each file's runtime a trigger would hold on,
              from whole-file detection caches, weighted by duration.

    The three combine into the number the decision needs: how much longer
    a whole render takes in reverse mode. Nothing real is touched; encodes
    go to a scratch directory that is removed afterwards.
    """
    import shutil
    import tempfile
    import cv2

    video_path = _pick_encode_video( args, logger )
    if not video_path:
        logger.warning( "no source videos found; pass --video" )
        return {}
    capture = cv2.VideoCapture( video_path )
    try:
        width = int( capture.get( cv2.CAP_PROP_FRAME_WIDTH ) )
        height = int( capture.get( cv2.CAP_PROP_FRAME_HEIGHT ) )
        fps = capture.get( cv2.CAP_PROP_FPS ) or 30.0
        total_frames = int( capture.get( cv2.CAP_PROP_FRAME_COUNT ) )
    finally:
        capture.release()
    if not ( width and height and total_frames ):
        raise RuntimeError( "cannot read %s"%( video_path, ) )

    logger.info( "reverse: %s, %dx%d at %.3g fps (the source with the most pixels per frame, "
                 "so the worst case; --video to pick another)"%(
                     os.path.basename( video_path ), width, height, fps ) )
    result = { 'video': video_path, 'width': width, 'height': height, 'fps': fps }

    # --- Part 1 ---
    frames = _sample_frames( video_path, 6 )
    if not frames:
        raise RuntimeError( "decoded no frames from %s"%( video_path, ) )
    logger.info( "" )
    logger.info( "part 1: compositor pieces, single-threaded, %d real frame(s), median of %d "
                 "trial(s) x %d repeat(s)"%( len( frames ), args.trials, args.repeats ) )
    op_rows = _reverse_op_costs( frames, args, logger )
    for row in op_rows:
        logger.info( "  %-40s %9.2f ms%s"%(
            row['op'], row['ms_per_frame'],
            '   (one call: too slow to repeat)' if row['trials'] == 1 else
            '   (%.2f-%.2f)'%( row['ms_min'], row['ms_max'] ) ) )
    result['ops'] = op_rows
    del frames

    # --- Part 2 ---
    # The real render's count at this frame size, memory cap included,
    # or the bench would run more 4K workers than a render ever does.
    workers = args.workers or bu_render.plan_worker_count(
        1 << 30, width, height, bu_render.available_memory_bytes(), logger )[0]
    threads = bu_render._encoder_threads( workers )
    segments = encode_segments( total_frames, fps, args.seconds, workers )
    encoder = _baseline_encoder()
    show_rects = reverse_window_rects( width, height, REVERSE_WINDOW_AREA_FRACTIONS[0][1], 2 )
    logger.info( "" )
    logger.info( "part 2: real pipeline, %d worker(s), %d encoder thread(s) each, %d frames per "
                 "worker from %.0fs in, %s"%(
                     len( segments ), threads, segments[0][1], segments[0][0] / fps,
                     _encoder_label( encoder ) ) )
    scratch = tempfile.mkdtemp( prefix='betabench-reverse-',
                                dir=betaconst.benchmark_dir if os.path.isdir( betaconst.benchmark_dir )
                                else None )
    passes = []
    try:
        for name, transform in (
                ( 'today (no censor)', None ),
                ( 'reverse, every frame triggered',
                  lambda frame: reverse_composite( frame, REVERSE_PIPELINE_STYLE, show_rects ) ) ):
            out_dir = os.path.join( scratch, 'pass%d'%( len( passes ), ) )
            os.makedirs( out_dir )
            wall, results = _run_segments( video_path, segments, width, height, fps,
                                           encoder, threads, out_dir, frame_transform=transform )
            frames_done = sum( r['frames'] for r in results )
            errors = [ r['error'] for r in results if r['error'] ]
            passes.append( { 'pass': name, 'frames': frames_done, 'seconds': round( wall, 3 ),
                             'fps': ( frames_done / wall ) if wall else 0.0,
                             'bytes': ( sum( os.path.getsize( r['path'] ) for r in results )
                                        if not errors else None ),
                             'error': errors[0] if errors else None } )
            shutil.rmtree( out_dir, ignore_errors=True )
    finally:
        shutil.rmtree( scratch, ignore_errors=True )
    for row in passes:
        if row['error']:
            logger.warning( "  %-32s failed: %s"%( row['pass'], row['error'] ) )
        else:
            logger.info( "  %-32s %7.1f fr/s  %8.1f MB  (%d frames in %.1fs)"%(
                row['pass'], row['fps'], row['bytes'] / 1e6, row['frames'], row['seconds'] ) )
    result['pipeline'] = { 'workers': len( segments ), 'encoder_threads': threads,
                           'frames_per_worker': segments[0][1], 'encoder': encoder,
                           'frame_style': REVERSE_PIPELINE_STYLE, 'passes': passes }

    # --- Part 3 ---
    logger.info( "" )
    logger.info( "part 3: share of runtime a trigger would hold on (min_prob %.2f, hold %.2fs)"%(
        args.trigger_min_prob, args.trigger_hold ) )
    share = _reverse_trigger_share( args, logger )
    result['trigger_share'] = share
    if share['files_with_whole_file_cache']:
        logger.info( "  %d of %d source file(s) have a whole-file %s cache; %.1f%% of their "
                     "%s of runtime would be triggered"%(
                         share['files_with_whole_file_cache'], share['source_files'],
                         share['backend'], 100.0 * share['share_by_duration'],
                         _hours_minutes( share['duration_seconds'] ) ) )
        logger.info( "  per file: %s"%( format_describe( share['share_per_file'], fmt='%.2f' ), ) )
        for row in sorted( share['files'], key=lambda r: -r['share'] ):
            logger.debug( "  %5.1f%%  %7.1fs of %7.1fs  %s"%(
                100.0 * row['share'], row['triggered_seconds'], row['duration_seconds'],
                row['source'] ) )
    else:
        logger.info( "  no whole-file %s detection caches for these sources, so no share; "
                     "run betatv.py on the library first"%( share['backend'], ) )

    _log_reverse_summary( logger, result, width, height )
    return { 'reverse': result }


def _hours_minutes( seconds ):
    """'2h 05m', '7m 30s' or '20s': runtime at a readable precision."""
    seconds = int( round( seconds ) )
    if seconds >= 3600:
        return "%dh %02dm"%( seconds // 3600, ( seconds % 3600 ) // 60 )
    if seconds >= 60:
        return "%dm %02ds"%( seconds // 60, seconds % 60 )
    return "%ds"%( seconds, )


def predicted_reverse_slowdown( today_fps, triggered_fps, real_fps, share ):
    """
    Fraction by which a whole render gets longer in reverse mode.

    A triggered frame costs 1/triggered_fps - 1/today_fps more than today
    (both measured on the same footage and workers). Under passthrough an
    untriggered frame costs what it does today. So the extra time is
    share x that difference per frame, against a real render's 1/real_fps
    per frame, or the bench's own baseline when no real render at this
    resolution is on record.

    Negative means reverse mode renders FASTER, and is reported as such
    rather than floored at zero: a blurred frame can cost less to encode
    than it cost to blur, and flooring would hide exactly that finding.

    Slightly pessimistic: a reverse render no longer draws today's per-box
    censors, and that saving is not credited.
    """
    if not ( today_fps and triggered_fps and share is not None ):
        return None
    extra_per_frame = 1.0 / triggered_fps - 1.0 / today_fps
    per_frame_now = 1.0 / ( real_fps or today_fps )
    return share * extra_per_frame / per_frame_now


def _log_reverse_summary( logger, result, width, height ):
    """The handful of numbers the plan's open choices rest on."""
    passes = result['pipeline']['passes']
    today, triggered = passes[0], passes[1]
    share = result['trigger_share'].get( 'share_by_duration' )
    real_fps, real_runs = real_render_fps( width, height )
    ops = { row['op']: row for row in result['ops'] }

    logger.info( "" )
    logger.info( REVERSE_SUMMARY_BEGIN )
    logger.info( "timed on: %s, %dx%d; %d render worker(s)"%(
        os.path.basename( result['video'] ), width, height, result['pipeline']['workers'] ) )
    frame_layers = [ row for row in result['ops'] if row['op'].startswith( 'frame layer' ) ]
    cheapest = min( frame_layers, key=lambda r: r['ms_per_frame'] )
    logger.info( "frame styles, ms per frame on one core:" )
    for row in frame_layers:
        note = ( '   cheapest' if row is cheapest
                 else '   too slow for a frame style' if row['ms_per_frame'] > REVERSE_SLOW_CALL_MS
                 else '' )
        logger.info( "  %-28s %9.2f%s"%( row['op'][ len( 'frame layer: ' ): ], row['ms_per_frame'],
                                         note ) )
    whole = ops.get( 'whole triggered frame (pipeline pass)' )
    if whole:
        logger.info( "whole triggered frame (%s + 2 typical windows): %.2f ms on one core"%(
            _style_label( REVERSE_PIPELINE_STYLE ), whole['ms_per_frame'] ) )

    if today['error'] or triggered['error']:
        logger.info( "pipeline failed, so no wall-clock estimate; see the log" )
    else:
        logger.info( "pipeline: today %.1f fr/s, every frame triggered %.1f fr/s (%+.0f%% render "
                     "time on fully triggered footage)"%(
                         today['fps'], triggered['fps'],
                         100.0 * ( today['fps'] / triggered['fps'] - 1.0 ) ) )
        logger.info( "encoded size, triggered vs today: %.2fx"%(
            triggered['bytes'] / today['bytes'] if today['bytes'] else float( 'nan' ) ) )
        slowdown = predicted_reverse_slowdown( today['fps'], triggered['fps'], real_fps, share )
        if slowdown is None:
            logger.info( "whole-render estimate: needs part 3's trigger share, which had no "
                         "whole-file caches to read" )
        else:
            basis = ( "your real %dx%d renders (%.1f fr/s, %d run(s))"%(
                          width, height, real_fps, real_runs ) if real_fps
                      else "this bench's own baseline (no real render at this size on record)" )
            logger.info( "whole-render estimate at %.1f%% triggered: about %+.1f%% render time, "
                         "against %s"%( 100.0 * share, 100.0 * slowdown, basis ) )
        if triggered['fps'] > today['fps']:
            logger.info( "triggered frames rendered FASTER than untouched ones: the encoder saves "
                         "more on a blurred frame than the blur costs. Footage-dependent; noisy, "
                         "detailed sources show it most" )
    logger.info( "approximations: trigger share uses raw detections of items_to_censor at the "
                 "trigger's min_prob, standing in for post-suppression window labels; windows "
                 "are fixed-size and fixed-position" )
    logger.info( REVERSE_SUMMARY_END )


# ---------------------------------------------------------------------------
# persons: person-segmentation models for reverse mode's person windows
# ---------------------------------------------------------------------------

PERSON_PREVIEW_FRAMES = 4


def _person_preview( frame, people ):
    """The frame with each person's mask tinted and its box and score drawn."""
    import cv2
    import numpy as np
    out = frame.copy()
    for person in people:
        mx, my, mw, mh = ( int( round( v ) ) for v in person['mask_box'] )
        x0, y0 = max( 0, mx ), max( 0, my )
        x1, y1 = min( out.shape[1], mx + mw ), min( out.shape[0], my + mh )
        if x1 <= x0 or y1 <= y0:
            continue
        mask = cv2.resize( person['mask'], ( mw, mh ), interpolation=cv2.INTER_LINEAR )
        inside = mask[ y0 - my:y1 - my, x0 - mx:x1 - mx ] >= 128
        region = out[ y0:y1, x0:x1 ]
        tint = np.zeros_like( region )
        tint[:] = ( 0, 200, 0 )
        region[inside] = ( 0.5 * region[inside] + 0.5 * tint[inside] ).astype( np.uint8 )
        x, y, w, h = ( int( round( person[key] ) ) for key in ( 'x', 'y', 'w', 'h' ) )
        cv2.rectangle( out, ( x, y ), ( x + w, y + h ), ( 0, 255, 255 ), 2 )
        cv2.putText( out, '%.2f'%( person['score'], ), ( x + 4, y + 24 ), cv2.FONT_HERSHEY_SIMPLEX,
                     0.8, ( 0, 255, 255 ), 2 )
    return out


def _person_frame_mask( person, frame_h, frame_w ):
    """A person's mask as a frame-sized boolean array."""
    import cv2
    import numpy as np
    import betautils_person as bu_person
    out = np.zeros( ( frame_h, frame_w ), dtype=bool )
    mx, my, mw, mh = ( int( round( v ) ) for v in person['mask_box'] )
    x0, y0 = max( 0, mx ), max( 0, my )
    x1, y1 = min( frame_w, mx + mw ), min( frame_h, my + mh )
    if mw <= 0 or mh <= 0 or x1 <= x0 or y1 <= y0:
        return out
    mask = cv2.resize( bu_person.mask_of( person ), ( mw, mh ), interpolation=cv2.INTER_LINEAR )
    out[ y0:y1, x0:x1 ] = mask[ y0 - my:y1 - my, x0 - mx:x1 - mx ] >= bu_person.INSIDE
    return out


def _window_frame_mask( window, frame_h, frame_w ):
    """A still's window (x, y, w, h, alpha) or None, as a frame-sized boolean array."""
    import numpy as np
    out = np.zeros( ( frame_h, frame_w ), dtype=bool )
    if window is None:
        return out
    x, y, w, h, alpha = window
    out[ y:y + h, x:x + w ] = alpha >= 128
    return out


def _mask_iou( a, b ):
    """Intersection over union of two boolean masks; None when both are empty."""
    import numpy as np
    union = int( np.logical_or( a, b ).sum() )
    if not union:
        return None
    return int( np.logical_and( a, b ).sum() ) / float( union )


def _match_people( reference, candidate, min_iou ):
    """
    One-to-one matching of two models' people on one frame, by mask IoU,
    best pair first (greedy: a frame holds a handful of people, and the
    best-first order is what a person would pick by eye).

    Args:
        reference, candidate: lists of frame-sized boolean masks.
        min_iou: a pair below this is not the same person.

    Returns:
        ( [ ( ref_index, cand_index, iou ), ... ], unmatched reference
        indexes, unmatched candidate indexes )
    """
    pairs = []
    for ref_index, ref_mask in enumerate( reference ):
        for cand_index, cand_mask in enumerate( candidate ):
            overlap = _mask_iou( ref_mask, cand_mask ) or 0.0
            if overlap >= min_iou:
                pairs.append( ( overlap, ref_index, cand_index ) )
    pairs.sort( reverse=True )
    used_ref, used_cand, matched = set(), set(), []
    for overlap, ref_index, cand_index in pairs:
        if ref_index in used_ref or cand_index in used_cand:
            continue
        used_ref.add( ref_index )
        used_cand.add( cand_index )
        matched.append( ( ref_index, cand_index, overlap ) )
    return ( matched,
             [ index for index in range( len( reference ) ) if index not in used_ref ],
             [ index for index in range( len( candidate ) ) if index not in used_cand ] )


def _still_attribution( people, evidence ):
    """
    How one frame's outlines are attributed, the way a photo is (no
    tracks): Counter of outlines, outlines_<male|female|mixed|no_evidence>
    and outlines_shown (male outlines the backstop kept).
    """
    import collections
    import betautils_person as bu_person
    import betautils_reverse as bu_reverse
    settings = bu_reverse.settings()['person_windows']
    male_labels, female_labels = set( settings['male_labels'] ), set( settings['female_labels'] )
    tally = collections.Counter()
    for male, female, _points in bu_person._sample_evidence( people, evidence, male_labels, female_labels ):
        tally['outlines'] += 1
        if male and not female:
            tally['outlines_male'] += 1
        elif male and female:
            tally['outlines_mixed'] += 1
        elif female:
            tally['outlines_female'] += 1
        else:
            tally['outlines_no_evidence'] += 1
    tally['outlines_shown'] += len( bu_person.male_people_in_still( people, evidence )['show'] )
    return tally


COMPARISON_COUNTS = ( 'outlines', 'outlines_male', 'outlines_female', 'outlines_mixed',
                      'outlines_no_evidence', 'outlines_shown', 'matched', 'reference_only',
                      'model_only', 'reference_only_with_parts', 'model_only_with_parts',
                      'frames_man_shown', 'frames_window_lost', 'frames_window_gained' )


def compare_person_models( frames, raw_by_frame, people_by_model, reference, min_iou=0.5 ):
    """
    Each model's people and windows against the reference model's, frame
    by frame.

    Args:
        frames: the BGR frames (only their shapes are read).
        raw_by_frame: the detector's raw boxes per frame, every picture size.
        people_by_model: { 'backend:variant': [ people per frame ] }.
        reference: the key in people_by_model the others are compared to.
        min_iou: mask IoU at which two outlines are the same person.

    Returns:
        one row per model: people, matched / reference-only / model-only
        outlines and their median mask IoU, attribution counts, frames
        with a man shown, and how the shown windows compare with the
        reference's (median window IoU where either shows a man; frames
        where only the reference shows one, and only this model).
    """
    import collections
    import betautils_person as bu_person
    shapes = [ frame.shape[:2] for frame in frames ]
    evidence_by_frame = []
    for ( frame_h, frame_w ), raw in zip( shapes, raw_by_frame ):
        grouped = bu_person.evidence_detections( raw, frame_w, frame_h )
        evidence_by_frame.append( [ box for group in grouped.values() for box in group ] )

    def windows_of( key ):
        return [ _window_frame_mask( bu_person.window_mask_for_still( people, raw, frame_w, frame_h ),
                                     frame_h, frame_w )
                 for people, raw, ( frame_h, frame_w ) in zip( people_by_model[key], raw_by_frame, shapes ) ]

    import betautils_reverse as bu_reverse
    part_floor = bu_reverse.settings()['person_windows']['evidence_min_prob']
    reference_windows = windows_of( reference )
    rows = []
    for key in sorted( people_by_model ):
        tally = collections.Counter()
        matched_ious, window_ious = [], []
        candidate_windows = reference_windows if key == reference else windows_of( key )
        for index, ( frame_h, frame_w ) in enumerate( shapes ):
            people = people_by_model[key][index]
            tally.update( _still_attribution( people, evidence_by_frame[index] ) )
            ref_masks = [ _person_frame_mask( p, frame_h, frame_w ) for p in people_by_model[reference][index] ]
            masks = [ _person_frame_mask( p, frame_h, frame_w ) for p in people ]
            matched, ref_only, own_only = _match_people( ref_masks, masks, min_iou )
            tally['matched'] += len( matched )
            tally['reference_only'] += len( ref_only )
            tally['model_only'] += len( own_only )
            # An outline only one model found is likely a real person when
            # the body part detector found a part inside it, and likely a
            # false one when it did not.
            parts = [ bu_person._centre( box ) for box in raw_by_frame[index] if box['score'] >= part_floor ]
            tally['reference_only_with_parts'] += sum(
                any( bu_person._inside_mask( people_by_model[reference][index][i], x, y ) for x, y in parts )
                for i in ref_only )
            tally['model_only_with_parts'] += sum(
                any( bu_person._inside_mask( people[i], x, y ) for x, y in parts ) for i in own_only )
            matched_ious.extend( overlap for _r, _c, overlap in matched )
            ref_shown, own_shown = reference_windows[index].any(), candidate_windows[index].any()
            tally['frames_man_shown'] += int( own_shown )
            tally['frames_window_lost'] += int( ref_shown and not own_shown )
            tally['frames_window_gained'] += int( own_shown and not ref_shown )
            overlap = _mask_iou( reference_windows[index], candidate_windows[index] )
            if overlap is not None:
                window_ious.append( overlap )
        counts = dict.fromkeys( COMPARISON_COUNTS, 0 )
        counts.update( tally )
        row = dict( counts, model=key, frames=len( shapes ),
                    people=tally['matched'] + tally['model_only'],
                    median_person_iou=statistics.median( matched_ious ) if matched_ious else None,
                    median_window_iou=statistics.median( window_ious ) if window_ious else None )
        rows.append( row )
    return rows


def bench_persons( args, logger ):
    """
    Each person-segmentation model and size on real frames: speed per
    frame at each batch size, people found, and preview images with the
    masks drawn, so a size is chosen on this machine and this footage.

    Every registered backend is listed; one whose decoder is not written
    yet is reported as skipped, and a variant whose model file is missing
    is skipped with the setup step that creates it. --person-variants
    applies to every backend, and each backend skips the names that are
    not its own sizes, so 's small' measures YOLO11 s beside RF-DETR small.

    Then every measured model is compared with a reference (default: the
    person model in use; --person-reference backend:variant) on the same
    frames: which outlines match, how each is attributed from the
    detector's own boxes on that frame (as a photo is: no tracks), and
    whether the shown windows agree. Speed alone cannot choose a default:
    a faster model that loses men's windows changes what the user sees.
    """
    import cv2
    import betautils_person as bu_person

    videos = selected_source_videos( args, logger )
    if args.video:
        videos = [ { 'path': args.video } ]
    if not videos:
        logger.warning( "no source videos found; pass --video" )
        return {}
    videos = videos[ :( args.max_videos or 3 ) ]
    per_video = max( 1, min( 40, args.max_frames // len( videos ) ) )
    frames = []
    for source in videos:
        frames.extend( _sample_frames( source['path'], per_video ) )
    if not frames:
        raise RuntimeError( "decoded no frames from %s"%( [ v['path'] for v in videos ], ) )
    logger.info( "persons: %d frame(s) from %d video(s), %d trial(s) per batch size"%(
        len( frames ), len( videos ), args.trials ) )

    preview_dir = os.path.join( args.run_dir, 'person_previews' )
    batch_sizes = args.batch_sizes or [ 1, 4 ]
    rows = []
    people_by_model = {}
    reference = getattr( args, 'person_reference', None ) or '%s:%s'%(
        bu_person.selected_backend_name(),
        bu_person.resolve_config().get( 'model_variant' ) )
    for backend in ( args.person_backends or bu_person.registered_backend_names() ):
        if not bu_person.is_implemented( backend ):
            logger.info( "  %-12s skipped: not implemented yet"%( backend, ) )
            rows.append( { 'backend': backend, 'skipped': 'not implemented' } )
            continue
        segmenter = bu_person.get_segmenter( backend )
        own_variants = bu_person.variant_names( backend )
        for variant in ( args.person_variants or own_variants ):
            if variant not in own_variants:
                logger.info( "  %s %s skipped: not one of its sizes (%s)"%(
                    backend, variant, ', '.join( own_variants ) ) )
                rows.append( { 'backend': backend, 'variant': variant, 'skipped': 'unknown variant' } )
                continue
            previous = os.environ.get( bu_person.VARIANT_OVERRIDE_ENV_VAR )
            os.environ[ bu_person.VARIANT_OVERRIDE_ENV_VAR ] = variant
            try:
                config = bu_person.get_backend_config( backend )
                resolved = segmenter.resolve_config( config )
                if not os.path.exists( bu_paths.resolve( resolved['model_path'] ) ):
                    logger.warning( "  %s %s skipped: %s is missing (setup exports it: "
                                    "tools/setup/fetch_models.py)"%( backend, variant, resolved['model_path'] ) )
                    rows.append( { 'backend': backend, 'variant': variant, 'skipped': 'model missing' } )
                    continue
                session = segmenter.get_session( config, logger )
                provider = bu_detector.session_provider_summary( session )
                segmenter.persons_for_imgs( frames[:1], session, [ 0.0 ], config )   # warm-up
                for batch in batch_sizes:
                    trials = []
                    found = 0
                    for _trial in range( args.trials ):
                        found = 0
                        started = time.perf_counter()
                        for start in range( 0, len( frames ), batch ):
                            chunk = frames[ start:start + batch ]
                            found += len( segmenter.persons_for_imgs(
                                chunk, session, [ 0.0 ] * len( chunk ), config ) )
                        trials.append( ( time.perf_counter() - started ) * 1000.0 / len( frames ) )
                    row = { 'backend': backend, 'variant': variant, 'batch_size': batch,
                            'provider': provider, 'ms_per_frame': statistics.median( trials ),
                            'ms_min': min( trials ), 'ms_max': max( trials ),
                            'people': found, 'frames': len( frames ) }
                    rows.append( row )
                    logger.info( "  %-12s %-3s batch %-2d %8.2f ms/frame (%.2f-%.2f)  %4d people  [%s]"%(
                        backend, variant, batch, row['ms_per_frame'], row['ms_min'], row['ms_max'],
                        found, provider ) )
                per_frame = [ segmenter.persons_for_imgs( [ frame ], session, [ 0.0 ], config )
                              for frame in frames ]
                people_by_model[ '%s:%s'%( backend, variant ) ] = per_frame
                out_dir = os.path.join( preview_dir, '%s-%s'%( backend, variant ) )
                os.makedirs( out_dir, exist_ok=True )
                step = max( 1, len( frames ) // PERSON_PREVIEW_FRAMES )
                for index in range( 0, len( frames ), step )[ :PERSON_PREVIEW_FRAMES ]:
                    cv2.imwrite( os.path.join( out_dir, 'frame%03d.jpg'%( index, ) ),
                                 _person_preview( frames[index], per_frame[index] ) )
            finally:
                if previous is None:
                    os.environ.pop( bu_person.VARIANT_OVERRIDE_ENV_VAR, None )
                else:
                    os.environ[ bu_person.VARIANT_OVERRIDE_ENV_VAR ] = previous

    timed = [ row for row in rows if 'ms_per_frame' in row ]
    logger.info( "" )
    logger.info( "=== person models: summary ===" )
    sample_fps = args.sample_fps or betaconfig.video_censor_fps
    for row in timed:
        logger.info( "%-12s %-3s batch %-2d %7.2f ms/frame = %5.1f s per hour of video at %g fps"%(
            row['backend'], row['variant'], row['batch_size'], row['ms_per_frame'],
            row['ms_per_frame'] * sample_fps * 3.6, sample_fps ) )
    if timed:
        logger.info( "mask previews: %s (compare sizes on the same frames)"%( preview_dir, ) )
    logger.info( "=== end of person models summary ===" )

    comparison = []
    if reference not in people_by_model:
        if people_by_model:
            logger.warning( "persons: reference %s was not measured, so no comparison "
                            "(measured: %s)"%( reference, ', '.join( sorted( people_by_model ) ) ) )
    else:
        detector = bu_detector.get_detector()
        try:
            detector_session = detector.get_session()
        except FileNotFoundError as err:
            logger.warning( "persons: no comparison, the detector is needed for attribution: %s"%( err, ) )
            return { 'persons': { 'rows': rows, 'preview_dir': preview_dir if timed else None,
                                  'reference': None, 'comparison': [] } }
        raw_by_frame = []
        for frame in frames:
            raw = []
            for size in bu_detector.get_picture_sizes():
                raw.extend( detector.raw_boxes_for_img( frame, size, detector_session, 0.0 ) )
            raw_by_frame.append( raw )
        comparison = compare_person_models( frames, raw_by_frame, people_by_model, reference )
        logger.info( "" )
        logger.info( "=== person models against %s (%d frames, detector %s) ==="%(
            reference, len( frames ), bu_detector.selected_backend_name() ) )
        logger.info( "%-18s %6s %7s %9s %9s %6s | %5s %6s %5s %5s %5s | %6s %5s %5s %6s"%(
            'model', 'people', 'matched', 'ref-only', 'own-only', 'p-iou',
            'male', 'female', 'mixed', 'none', 'shown',
            'frames', 'lost', 'gained', 'w-iou' ) )
        for row in comparison:
            logger.info( "%-18s %6d %7d %9s %9s %6s | %5d %6d %5d %5d %5d | %6d %5d %5d %6s"%(
                row['model'], row['people'], row['matched'],
                '%d/%d'%( row['reference_only_with_parts'], row['reference_only'] ),
                '%d/%d'%( row['model_only_with_parts'], row['model_only'] ),
                '-' if row['median_person_iou'] is None else '%.2f'%( row['median_person_iou'], ),
                row['outlines_male'], row['outlines_female'], row['outlines_mixed'],
                row['outlines_no_evidence'], row['outlines_shown'],
                row['frames_man_shown'], row['frames_window_lost'], row['frames_window_gained'],
                '-' if row['median_window_iou'] is None else '%.2f'%( row['median_window_iou'], ) ) )
        logger.info( "people: outlines found; matched/ref-only/own-only: against the reference "
                     "by mask IoU >= 0.5, as with-a-body-part/all; male..shown: attribution as for a photo; frames: frames "
                     "with a man shown; lost/gained: frames where only the reference / only this "
                     "model shows one; w-iou: median IoU of the shown windows" )
        logger.info( "=== end of person models comparison ===" )
    return { 'persons': { 'rows': rows, 'preview_dir': preview_dir if timed else None,
                          'reference': reference if comparison else None,
                          'comparison': comparison } }



SUBCOMMANDS = {
    'decode': bench_decode,
    'detect': bench_detect,
    'render': bench_render,
    'geometry': bench_geometry,
    'suppression': bench_suppression,
    'dedup': bench_dedup,
    'hysteresis': bench_hysteresis,
    'structure': bench_structure,
    'structure-scan': bench_structure_scan,
    'concurrency': bench_concurrency,
    'encode': bench_encode,
    'reverse': bench_reverse,
    'persons': bench_persons,
}

# Everything 'all' runs, in a sensible order: cheap cache reads first,
# then the measurements that actually load a model.
CACHE_ORDER = [ 'structure', 'geometry', 'hysteresis', 'suppression', 'dedup' ]
HARDWARE_ORDER = [ 'render', 'decode', 'detect' ]
ALL_ORDER = CACHE_ORDER + HARDWARE_ORDER
GROUPS = { 'all': ALL_ORDER, 'cache': CACHE_ORDER, 'hardware': HARDWARE_ORDER }


def _positive_int( text ):
    value = int( text )
    if value < 1:
        raise argparse.ArgumentTypeError( "must be 1 or more, got %s"%( text, ) )
    return value


def build_parser():
    """The full CLI. One parser, flags shared across subcommands."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter )
    parser.add_argument( 'command', choices=sorted( SUBCOMMANDS.keys() ) + sorted( GROUPS ),
        help="which measurement to run" )

    parser.add_argument( '--yes', action='store_true',
        help="accept every default and never prompt - what an unattended run wants" )
    parser.add_argument( '--log-level', choices=sorted( LEVEL_NAMES ), default='trace',
        help="level for the LOG FILE (default: trace, so the file keeps everything)" )
    parser.add_argument( '--console-level', choices=sorted( LEVEL_NAMES ), default='info',
        help="level for the TERMINAL (default: info)" )
    parser.add_argument( '--out-dir', default=None,
        help="where to write this run's log and results (default: ../output/benchmarks/<timestamp>)" )

    parser.add_argument( '--backend', default=None,
        help="backend to analyse (default: the selected one)" )
    parser.add_argument( '--backends', nargs='+', default=None,
        help="backends to measure, for 'detect' (default: every registered one)" )
    parser.add_argument( '--variants', nargs='+', default=None,
        help="model variants to measure, for 'detect'. Defaults to EVERY variant each backend "
             "declares, each at its own native size, so no variant goes unmeasured just because "
             "config has another one selected (e.g. --variants 320n 640m to narrow it)" )
    parser.add_argument( '--sizes', type=int, nargs='+', default=None,
        help="picture sizes to measure, for 'detect'" )
    parser.add_argument( '--batch-sizes', type=int, nargs='+', default=None,
        help="nn_batch_size values to measure, for 'detect'" )

    parser.add_argument( '--video', default=None,
        help="a specific video to measure against (default: the first found)" )
    subset = parser.add_mutually_exclusive_group()
    subset.add_argument( '--first-videos', type=_positive_int, default=None, metavar='N',
        help="measure only the first N source videos by file name (case-insensitive), across "
             "every folder and both source trees. For structure, structure-scan, concurrency, "
             "encode and reverse. The chosen files are listed in the log" )
    subset.add_argument( '--videos-per-folder', type=_positive_int, default=None, metavar='N',
        help="measure only the first N source videos by file name in each directory "
             "(uncensored_vids/scene and source/scene count as two). Same subcommands as "
             "--first-videos" )
    parser.add_argument( '--max-videos', type=int, default=None,
        help="how many videos 'decode' and 'concurrency' (scan workers) measure (default: 3 "
             "for decode; for concurrency, two per worker at the largest worker count)" )
    parser.add_argument( '--seconds', type=float, default=30.0,
        help="seconds of video to measure, for 'decode' and 'concurrency', and per worker for "
             "'encode' (default: 30; try 120 for a steadier concurrency number)" )
    parser.add_argument( '--max-frames', type=int, default=120,
        help="cap on sampled frames per measurement, for 'detect' (default: 120)" )
    parser.add_argument( '--write-move-script', default=None, metavar='PATH',
        help="structure only: write a reviewable shell script that sorts the source "
             "videos into the folders profile_by_source_dir maps to profiles. Every "
             "move is 'mv -n', which never overwrites, and the script is safe to "
             "re-run. Moves the safety rules hold back are in it too, in their own "
             "section, and are made only when the script is run with "
             "--include-held-back. Paths in it are relative to the script's own "
             "folder, so keep it where it is written (beside the logs under the "
             "output folder); it stops without moving anything if its source "
             "trees are not where it expects. Nothing is moved by betabench "
             "itself" )
    parser.add_argument( '--workers', type=int, default=None,
        help="structure-scan: whole-file scans to run in parallel (default: one per CPU core, "
             "at most 4). encode: render workers (default: the real render's count)" )
    parser.add_argument( '--encoders', nargs='+', default=None, metavar='CODEC:PRESET:QUALITY',
        help="encode only: encoders to compare against the current one, e.g. libx264:faster:17 "
             "h264_nvenc:p5:19 (default: two faster x264 presets, and NVENC at cq 17-23 when "
             "this machine can open NVENC sessions)" )
    parser.add_argument( '--quality-stride', type=int, default=5,
        help="encode only: compare every Nth frame with the source for SSIM and PSNR "
             "(default: 5)" )
    parser.add_argument( '--geometry-slices', type=int, default=0,
        help="structure-scan only: after the timing scans, run detection (no render) on this "
             "many short slices spread through each file, for split-screen geometry. Needs "
             "the model; 3 puts slices at 25%%, 50%% and 75%% (default: 0, off)" )
    parser.add_argument( '--slice-seconds', type=float, default=20.0,
        help="structure-scan only: length of each geometry slice (default: 20)" )
    parser.add_argument( '--sample-fps', type=float, default=None,
        help="sampling rate to measure at (default: betaconfig.video_censor_fps). For the "
             "subcommands that read detection caches, only caches sampled at this rate "
             "(default: every rate on disk, newest run per video)" )

    parser.add_argument( '--box-sizes', type=int, nargs='+', default=None,
        help="box sizes to measure, for 'render' (default: 120 240 400)" )
    parser.add_argument( '--repeats', type=int, default=20,
        help="timed repetitions per trial, for 'render' (default: 20)" )
    parser.add_argument( '--trials', type=int, default=3,
        help="independent trials per style, for 'render'; the reported number is their median "
             "and the spread across them is printed, because a single burst on a busy machine "
             "varies by several times. 3 is enough to reject a one-off outlier, which is all "
             "this needs for the usual 'which styles are expensive' question; raise it to 7+ "
             "when two styles are close enough that the printed spread hides the difference. "
             "Also the overlap trials for 'concurrency' (default: 3)" )
    parser.add_argument( '--trigger-min-prob', type=float, default=0.30,
        help="reverse only: the trigger's min_prob when measuring how much of each file a "
             "trigger would hold on (default: 0.30, the plan's proposal)" )
    parser.add_argument( '--trigger-hold', type=float, default=0.5,
        help="reverse only: seconds the trigger holds after its last firing (default: 0.5)" )
    parser.add_argument( '--person-backends', nargs='+', default=None,
        help="persons only: person backends to measure (default: every registered one; "
             "unimplemented ones are listed as skipped)" )
    parser.add_argument( '--person-variants', nargs='+', default=None,
        help="persons only: model sizes to measure, e.g. n s m small (default: every one "
             "each backend declares; a backend skips the names that are not its sizes)" )
    parser.add_argument( '--person-reference', default=None, metavar='BACKEND:VARIANT',
        help="persons only: the model the others are compared with, e.g. yolo11_seg:s "
             "(default: the person model in use)" )
    parser.add_argument( '--no-blur-approximation', action='store_true',
        help="force blur_fast_approximation off for this measurement" )

    parser.add_argument( '--frame-width', type=int, default=None,
        help="source frame width, for 'geometry' area fractions" )
    parser.add_argument( '--frame-height', type=int, default=None,
        help="source frame height, for 'geometry' area fractions" )
    parser.add_argument( '--min-samples', type=int, default=30,
        help="minimum observations before a suggestion is offered (default: 30)" )
    parser.add_argument( '--widen', type=float, default=1.25,
        help="safety factor applied to suggested geometry bounds (default: 1.25)" )

    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()

    run_dir = args.out_dir or os.path.join(
        betaconst.benchmark_dir, time.strftime( '%Y%m%d_%H%M%S' ) )
    logger = build_logger( run_dir, args.log_level, args.console_level )
    args.run_dir = run_dir

    if args.no_blur_approximation:
        betaconfig.blur_fast_approximation = False
        bu_config.invalidate_config_caches()

    logger.info( "betabench: command=%s" % args.command )
    logger.info( "output directory: %s"%(os.path.abspath( run_dir )) )
    logger.debug( "backend=%s picture_sizes=%s video_censor_fps=%s global_min_prob=%s"%(
        bu_detector.selected_backend_name(), bu_detector.get_picture_sizes(),
        betaconfig.video_censor_fps,
        bu_detector.global_min_prob() ) )

    commands = GROUPS.get( args.command, [ args.command ] )
    results = { 'run': { 'command': args.command, 'started': time.time() } }
    failed = []

    for index, name in enumerate( commands ):
        if args.command in GROUPS and name in ( 'detect', ) and index > 0:
            if not confirm( logger, "Next: '%s'. It loads every model and runs real inference, "
                                    "which takes a few minutes. Continue?"%(name), args.yes ):
                logger.info( "skipped '%s' at your request"%(name) )
                continue
        logger.info( "" )
        logger.info( "=" * 72 )
        logger.info( "  %s"%(name.upper()) )
        logger.info( "=" * 72 )
        try:
            results.update( SUBCOMMANDS[name]( args, logger ) or {} )
        except KeyboardInterrupt:
            logger.warning( "interrupted during '%s'"%(name) )
            failed.append( name )
            break
        except Exception as err:
            logger.error( "'%s' failed: %r"%(name, err) )
            logger.debug( "failure detail", exc_info=True )
            failed.append( name )

    results['run']['finished'] = time.time()
    results['run']['failed'] = failed
    results_path = os.path.join( run_dir, 'results.json' )
    bu_hash.write_json_plain( results, results_path )
    logger.info( "" )
    logger.info( "results written to %s"%(os.path.abspath( results_path )) )
    logger.info( "full log at       %s"%(os.path.abspath( os.path.join( run_dir, 'betabench.log' ) )) )
    # Non-zero when anything failed. It always returned 0, so a harness
    # wrapping it reported a failed subcommand as finished: the survey's
    # geometry phase "succeeded" in 0 seconds with no model on disk.
    if failed:
        logger.error( "failed: %s"%( ', '.join( failed ), ) )
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit( main() )
