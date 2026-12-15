"""
betautils_video.py - Video decoding, frame sampling, shot-cut detection,
and the hardware-decode fallback ladder.

Everything that talks to a cv2.VideoCapture or to ffprobe lives here, so
betatv.py, betastare.py and the tooling all decode the same way.

THE SAMPLING RULE
-----------------
BetaSuite never processes every frame. It samples at
betaconfig.video_censor_fps and maps sample index -> video frame index
with sample_frame_index() below. That mapping is the contract: detection,
shot-cut detection, checkpoints and every analysis tool must agree on
which frames a sample corresponds to, or timestamps stop lining up.

HOW THOSE FRAMES ARE FETCHED
----------------------------
Sequentially, with cap.grab() for frames we skip and cap.retrieve() only
for frames we keep. Never with a seek per sample.

A seek is not a cheap operation on a long-GOP stream: ffmpeg seeks to the
nearest keyframe and decodes forward from there, so asking for every
third frame can cost more than decoding all of them. Measured on
1280x720 H.264 at the x264 default GOP of 250, sampling 9fps out of 25:

    seek per sample     173.7 ms/sample
    grab + retrieve       4.4 ms/sample

grab() also skips the colour conversion and the numpy allocation that
read() performs, so the frames we throw away cost almost nothing.

The earlier detection loop seeked once per sample. This module's
docstring said not to, and the shot-cut scanner said not to; the
detection loop did it anyway. Both now go through
iter_sampled_frames().
"""

import io
import math
import os
import shutil
import subprocess
import tempfile
import threading
import time
import zlib

import cv2

import betaconfig
import betaconst
import betautils_cache_paths as bu_cache
import betautils_detector as bu_detector
import betautils_hash as bu_hash
import betautils_log as bu_log
import betautils_signals as bu_signals


# ---------------------------------------------------------------------------
# Sample <-> frame mapping
# ---------------------------------------------------------------------------

def sample_time( sample_index, offset_seconds, sample_fps ):
    """
    Timestamp, in seconds, of one sample.

    Args:
        sample_index: 0-based sample number.
        offset_seconds: Where sampling starts (a preview slice offset;
            0.0 for a full run).
        sample_fps: betaconfig.video_censor_fps.

    Returns:
        The sample's timestamp in seconds.
    """
    return offset_seconds + sample_index / sample_fps


def sample_frame_index( sample_index, offset_seconds, vid_fps, sample_fps ):
    """
    Nominal video frame index for one sample.

    Sample 0 rounds the offset to the nearest frame; every later sample
    floors its own timestamp. That asymmetry is inherited from the
    earlier loop and is preserved deliberately: changing it would shift
    every sampled frame by up to one frame, which would invalidate every
    cached detection and every tuning number derived from one. For an
    offset of 0 the two agree anyway. The iterator keeps the first
    decoded frame buffered if a later nominal index is earlier.

    Args:
        sample_index: 0-based sample number.
        offset_seconds: Where sampling starts.
        vid_fps: The video's real frame rate.
        sample_fps: betaconfig.video_censor_fps.

    Returns:
        A 0-based video frame index.
    """
    if sample_index == 0:
        return int( round( offset_seconds * vid_fps ) )
    return int( math.floor( sample_time( sample_index, offset_seconds, sample_fps ) * vid_fps ) )


def sample_progress_total( vid_fps, sample_fps, offset_seconds=0.0,
                           num_frames=None, max_seconds=None, start_sample_index=0 ):
    """Scheduled sample total, including any samples already checkpointed.

    The iterator can finish earlier on decoder EOF or failure. Without a
    known frame or time bound there is no scheduled total.
    """
    if ( not vid_fps or not math.isfinite( vid_fps ) or vid_fps <= 0
         or not sample_fps or not math.isfinite( sample_fps ) or sample_fps <= 0 ):
        return None
    end_seconds = None if max_seconds is None else offset_seconds + max_seconds
    frame_bounded = num_frames is not None and num_frames < math.inf
    time_bounded = end_seconds is not None and end_seconds < math.inf
    if not frame_bounded and not time_bounded:
        return None

    def stops_at( index ):
        return ( frame_bounded and sample_frame_index( index, offset_seconds, vid_fps, sample_fps ) >= num_frames
                 or time_bounded and sample_time( index, offset_seconds, sample_fps ) >= end_seconds )

    # Sample zero rounds, so it can hit the frame limit even when sample
    # one (which floors) would be in range. The iterator stops immediately.
    if stops_at( start_sample_index ):
        return start_sample_index

    # From sample one onward both stop checks are monotone. Search using
    # the actual float operations, since inverting either limit can shift
    # the boundary at an exact timestamp or frame. No decoding is needed.
    lower = start_sample_index
    upper = lower + 1
    while not stops_at( upper ):
        lower, upper = upper, start_sample_index + 2 * ( upper - start_sample_index )
    while upper - lower > 1:
        middle = ( lower + upper ) // 2
        if stops_at( middle ):
            upper = middle
        else:
            lower = middle
    return upper


_prefetch_context = threading.local()


def iter_sampled_frames( cap, vid_fps, sample_fps, offset_seconds=0.0,
                         num_frames=None, max_seconds=None, start_sample_index=0,
                         *, check_stop=None ):
    """
    Yield (sample_index, timestamp, frame) for each sampled frame.

    Seek once to the original preview boundary. On resume, grab past
    already processed frames without retrieving or yielding them.

    Stopping conditions, in the same order the earlier loop applied them:
      - the next sample's frame index reaches num_frames
      - the next sample's timestamp reaches offset_seconds + max_seconds
      - the decoder runs out of frames

    Args:
        cap: An open cv2.VideoCapture. Repositioned as a side effect.
        vid_fps: The video's real frame rate.
        sample_fps: Samples per second to take.
        offset_seconds: Where sampling starts.
        num_frames: Total frames in the file, or None for "until EOF".
        max_seconds: Stop this many seconds after offset_seconds, or None.
        start_sample_index: First sample to yield; > 0 resumes a
            checkpointed pass without re-detecting what it already has.
        check_stop: Raise on a stop during resume. Defaults to the
            shared signal check.

    Yields:
        (sample_index, timestamp_seconds, frame) with frame a BGR uint8
        numpy array.
    """
    if not vid_fps or vid_fps <= 0:
        raise ValueError( "vid_fps must be positive to sample a video, got %r"%(vid_fps,) )
    if not sample_fps or sample_fps <= 0:
        raise ValueError( "sample_fps must be positive, got %r"%(sample_fps,) )

    sample_index = start_sample_index
    target_frame = sample_frame_index( sample_index, offset_seconds, vid_fps, sample_fps )
    next_position = target_frame
    last_checkpoint_frame = None
    producer_stop = getattr( _prefetch_context, 'stop', None )
    if start_sample_index > 0:
        if check_stop is None:
            check_stop = bu_signals.check
        check_stop()
        first_frame = sample_frame_index( 0, offset_seconds, vid_fps, sample_fps )
        # A later OpenCV seek can report success but land on different
        # pixels for variable frame rates. Only the cold seek and grab
        # sequence is reproducible from a sample index alone.
        if num_frames is None or first_frame < num_frames:
            next_position = first_frame
            # A cold pass still has the rounded-up first frame buffered.
            target_frame = max( first_frame, target_frame )
            previous_frame = sample_frame_index( start_sample_index - 1, offset_seconds, vid_fps, sample_fps )
            last_checkpoint_frame = max( first_frame, previous_frame )

    while True:
        if num_frames is not None and target_frame >= num_frames:
            return
        timestamp = sample_time( sample_index, offset_seconds, sample_fps )
        if max_seconds is not None and timestamp >= offset_seconds + max_seconds:
            return
        if sample_index == start_sample_index:
            positioned = cap.set( cv2.CAP_PROP_POS_FRAMES, next_position )
            if start_sample_index > 0 and positioned is False:
                raise RuntimeError( "Could not seek to the start of the checkpointed video window" )

        # Advance to the target. When sample_fps exceeds the video's own
        # frame rate, consecutive samples can share the buffered frame.
        # This also covers a target behind the rounded preview start.
        while next_position <= target_frame:
            grabbed = cap.grab()
            if producer_stop is not None and producer_stop.is_set():
                return
            if start_sample_index > 0:
                check_stop()
            if not grabbed:
                # EOF after the last processed frame is legitimate. Any
                # earlier would publish a partial checkpoint as complete.
                if last_checkpoint_frame is not None and next_position <= last_checkpoint_frame:
                    raise RuntimeError( "Decoder ended before the last checkpointed frame" )
                return
            next_position += 1

        retrieved, frame = cap.retrieve()
        if not retrieved or frame is None:
            if start_sample_index > 0:
                check_stop()
                raise RuntimeError( "Could not retrieve a sampled frame while resuming" )
            return

        yield sample_index, timestamp, frame
        sample_index += 1
        target_frame = sample_frame_index( sample_index, offset_seconds, vid_fps, sample_fps )


# ---------------------------------------------------------------------------
# Shot-cut detection
# ---------------------------------------------------------------------------

def detect_shot_cuts( cap, vid_fps, sample_fps, threshold=None, max_seconds=None ):
    """
    Find hard-cut timestamps, so tracking never smooths a box across a
    scene change.

    Why this exists: smooth_boxes assumes continuous single-scene
    footage. On quick-cut compilation material, without this, a tracked
    box can glide from one person in one shot to an unrelated person in
    the next, because they happened to be close in time and screen
    position.

    Method: a 3-channel BGR histogram per sampled frame, compared with
    the Bhattacharyya distance (0 identical, 1 maximally different).
    Histograms rather than pixel differences because ordinary camera
    motion inside one continuous shot moves pixels a lot and the colour
    distribution very little.

    Detection logic, each part of which fixes a real failure of a
    simpler earlier version:
      - A candidate is raised when a sample differs from BOTH of the two
        preceding samples. Comparing only against the immediate
        predecessor cannot catch a clean cut between two shots that each
        have zero internal variance, because a single transition
        produces only one flagged pair.
      - The candidate is then held one more sample and confirmed unless
        that next sample reverts to the PRE-CUT state, which is how a
        one-frame flash or compression spike is rejected.
      - Confirmation compares against the pre-cut state, not the
        candidate's own state. Comparing against the candidate scored
        zero cuts on real quick-cut footage: after one cut the next
        sample is very often the start of the NEXT cut rather than a
        continuation, so it differs from the candidate too and was
        wrongly discarded as a spike.

    A slow dissolve legitimately produces a short cluster of consecutive
    cut timestamps rather than one. That is fine: a track spanning the
    cluster is correctly reset either way.

    Frames are fetched with grab/retrieve, so the ~65% of frames between
    samples are never decoded or converted.

    Args:
        cap: An open cv2.VideoCapture positioned at the start of the
            range to scan. Consumed sequentially as a side effect, so
            callers that need their own read position preserved should
            pass a capture opened just for this.
        vid_fps: The video's real frame rate.
        sample_fps: Samples per second. Pass betaconfig.video_censor_fps
            so cut timestamps land on the same grid as detections.
        threshold: Bhattacharyya distance a pair must meet. Higher means
            fewer, more confident cuts. None uses the current configured
            shot_cut_threshold.
        max_seconds: Stop scanning after this many seconds from the
            capture's current position, or None to scan to EOF. A
            preview run passes its window here; previously a 20-second
            preview of a two-hour file still paid for a two-hour scan.

    Returns:
        A sorted list of cut timestamps in seconds. Each is the
        timestamp of the sample that OPENS the new shot.
    """
    if threshold is None:
        threshold = betaconfig.shot_cut_threshold
    step_frames = max( 1, round( vid_fps / sample_fps ) )
    max_frames = None if max_seconds is None else int( math.ceil( max_seconds * vid_fps ) )

    def _bgr_histogram( frame ):
        hist = cv2.calcHist( [frame], [0, 1, 2], None, [32, 32, 32],
                             [0, 256, 0, 256, 0, 256] )
        cv2.normalize( hist, hist, 0, 1, cv2.NORM_MINMAX )
        return hist.flatten()

    cut_times = []
    prev_hist = None
    prev_prev_hist = None
    pending_cut_frame_idx = None
    pending_cut_pre_hist = None

    frame_idx = 0
    sample_idx = 0
    next_sample_frame = 0

    while True:
        if max_frames is not None and frame_idx >= max_frames:
            break
        if not cap.grab():
            break
        if frame_idx == next_sample_frame:
            # A full scan of a long file takes minutes. Without this a
            # Ctrl-C waited for it to finish, and when the scan runs on a
            # background thread alongside detection nothing else would
            # ever stop it.
            bu_signals.check()
            retrieved, frame = cap.retrieve()
            if not retrieved or frame is None:
                break
            hist = _bgr_histogram( frame )

            # Resolve a pending candidate against THIS sample. A cut is
            # confirmed unless this sample has reverted to the pre-cut
            # state, which is what a one-frame flash or compression
            # spike looks like.
            if pending_cut_frame_idx is not None:
                distance_to_pre_cut = cv2.compareHist(
                    pending_cut_pre_hist, hist, cv2.HISTCMP_BHATTACHARYYA )
                if distance_to_pre_cut >= threshold:
                    cut_times.append( round( pending_cut_frame_idx / vid_fps, 3 ) )
                pending_cut_frame_idx = None
                pending_cut_pre_hist = None

            # This sample is then evaluated as its own candidate,
            # REGARDLESS of whether it just resolved one.
            #
            # This used to be an `elif`, and that cost most of the cuts
            # on quick-cut footage. The sample after a cut is very often
            # the start of the NEXT cut rather than a continuation, so
            # consuming it purely as a confirmation threw the next cut
            # away. Simulated against alternating one-sample shots the
            # old logic found 5 of 11 real cuts, and reported each one a
            # sample late; on real footage two compilation files scored
            # ZERO cuts across 10 and 15 minutes while showing 4-5
            # simultaneous tracked subjects. Those files are exactly the
            # ones where a censor box was seen floating across a cut,
            # because with no cut timestamps nothing ever forced a track
            # reset.
            #
            # With the candidate evaluated every sample, the same
            # simulation finds 10 of 11, and slow-cut footage becomes
            # exact rather than one sample late. The flash rejection is
            # unchanged: it still compares against the pre-cut state.
            if prev_hist is not None and prev_prev_hist is not None:
                distance_prev = cv2.compareHist( prev_hist, hist, cv2.HISTCMP_BHATTACHARYYA )
                distance_prev_prev = cv2.compareHist( prev_prev_hist, hist, cv2.HISTCMP_BHATTACHARYYA )
                if distance_prev >= threshold and distance_prev_prev >= threshold:
                    pending_cut_frame_idx = frame_idx
                    pending_cut_pre_hist = prev_prev_hist

            prev_prev_hist = prev_hist
            prev_hist = hist
            sample_idx += 1
            next_sample_frame = sample_idx * step_frames
        frame_idx += 1

    # A candidate still pending at EOF has no following sample to
    # confirm it against. Accept it: the alternative is silently losing
    # a real cut that happens to land on the last sampled frame, and a
    # spurious reset at the very end of a file costs nothing.
    if pending_cut_frame_idx is not None:
        cut_times.append( round( pending_cut_frame_idx / vid_fps, 3 ) )

    return cut_times


# ---------------------------------------------------------------------------
# Preview slice resolution
# ---------------------------------------------------------------------------

def resolve_preview_slice( vid_fps, num_frames, preview_mode_enabled,
                           preview_max_seconds, explicit_start, random_slice=False ):
    """
    Where in one video a preview render starts.

    One shared implementation so betatv.py and every tool that needs to
    predict a preview run's cache/output filename compute the same
    offset. They each used to keep a copy, and the copies drifted: a
    video shorter than preview_start_seconds falls back to the whole
    file with a '-preview+all' suffix, which neither copy modelled, so
    short videos silently never matched the cache the tools expected.

    Args:
        vid_fps: The video's frame rate.
        num_frames: The video's total frame count.
        preview_mode_enabled: Whether preview mode is on at all.
        preview_max_seconds: Length of the preview window.
        explicit_start: betaconfig.preview_start_seconds, or None.
        random_slice: betaconfig.preview_random_slice. Only consulted
            when explicit_start is None.

    Returns:
        A (preview_offset_seconds, preview_window_unlimited) pair.
        preview_window_unlimited is True when the requested start is
        past the end of this video, meaning it is processed in full
        instead of as a slice.
    """
    preview_offset_seconds = 0.0
    preview_window_unlimited = False
    if preview_mode_enabled and vid_fps:
        video_duration_seconds = num_frames / vid_fps
        latest_possible_start = max( 0.0, video_duration_seconds - preview_max_seconds )
        if explicit_start is not None and explicit_start >= video_duration_seconds:
            preview_window_unlimited = True
            preview_offset_seconds = 0.0
        elif explicit_start is not None:
            preview_offset_seconds = min( max( 0.0, explicit_start ), latest_possible_start )
        elif random_slice and latest_possible_start > 0:
            import random
            preview_offset_seconds = random.uniform( 0.0, latest_possible_start )
    return preview_offset_seconds, preview_window_unlimited


def preview_suffix_for_slice( vid_fps, num_frames, preview_mode_enabled, preview_max_seconds,
                              preview_offset_seconds, preview_window_unlimited ):
    """
    The preview suffix betatv.py writes for a slice resolve_preview_slice
    chose: a slice past the end of the file is the whole file, so it has
    no length. One implementation for betatv.py and every tool that
    predicts its cache or output names, for the reason
    resolve_preview_slice gives.
    """
    duration_seconds = ( num_frames / vid_fps ) if vid_fps else None
    preview_seconds = None if preview_window_unlimited else preview_max_seconds
    return bu_cache.preview_cache_suffix( preview_mode_enabled, preview_offset_seconds,
                                          preview_seconds, duration_seconds )


def preview_cache_suffix( preview_mode_enabled, preview_offset_seconds, preview_seconds,
                          duration_seconds ):
    """Deprecated alias. The real implementation lives in betautils_cache_paths."""
    return bu_cache.preview_cache_suffix( preview_mode_enabled, preview_offset_seconds,
                                          preview_seconds, duration_seconds )


# ---------------------------------------------------------------------------
# ffprobe helpers
# ---------------------------------------------------------------------------

def probe_video_ok( filepath, timeout=120 ):
    """
    Cheap sanity check that a rendered file is a real, openable video.

    Reads the container header only. NOT a frame-accurate integrity
    check: that needs ffprobe -count_frames, which forces a full decode
    and is far too slow to run after every render chunk. It catches the
    failure this actually guards against - a file left truncated because
    the process writing it was killed - but it cannot notice a chunk
    that is valid and simply short. Frame-count verification for that
    case lives in betautils_render.

    Returns:
        True if ffprobe reports a video stream, False on any failure.
    """
    command = [ "ffprobe", '-v', 'error', '-select_streams', 'v:0',
                '-show_entries', 'stream=codec_type', '-of', 'csv=p=0', filepath ]
    try:
        result = subprocess.run( command, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout )
    except Exception:
        return False
    if result.returncode != 0:
        return False
    return b'video' in result.stdout


def video_file_has_audio( filepath, timeout=120 ):
    """
    Whether a media file has an audio stream, as ffprobe reports it.

    Any probe failure (ffprobe missing, a timeout, a non-zero exit)
    answers False: the file then renders without audio rather than
    failing outright.

    Returns:
        True if ffprobe lists an audio stream, False otherwise.
    """
    command = [ "ffprobe", '-v', 'error',
                '-show_entries', 'stream=index,codec_type', '-of', 'csv=p=0', filepath ]
    try:
        result = subprocess.run( command, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout )
    except Exception:
        return False
    if result.returncode != 0:
        return False
    return 'audio' in result.stdout.decode( 'UTF-8', errors='replace' )


def _regular_packets( rows, fps, count ):
    """Require a complete presentation grid, including reordered B frames."""
    # Keep one rolling word of future ordinals. Reordering beyond it
    # falls back to sequential decoding without allocating per frame.
    pending = 0
    next_index = 0
    rows = iter( rows )
    for row in rows:
        kind, *fields = row.strip().split( b',' )
        if kind == b'stream':
            codec, start, frames = fields
            return ( codec in ( b'h264', b'hevc' ) and float( start ) == 0
                     and int( frames ) == count == next_index and next( rows, None ) is None )
        if kind != b'packet':
            return False
        timestamp, flags = fields
        if not flags or flags.strip( b'K_' ):
            return False
        seconds = float( timestamp )
        index = round( seconds * fps )
        offset = index - next_index
        # ffprobe prints pts_time to microseconds. Each presentation
        # instant must identify exactly one ordinal on OpenCV's clock.
        if ( index >= count or not 0 <= offset < 64 or pending & ( 1 << offset )
             or abs( seconds - index / fps ) > 0.000001 ):
            return False
        pending |= 1 << offset
        while pending & 1:
            next_index += 1
            pending >>= 1
    return False


def has_regular_frame_times( source, timeout=120 ):
    """Bound the optional seek optimization. Unknown timing needs forward decode.

    Average and nominal rates can agree across a cadence change. Check
    every packet once on the actual decode path. Limit both the number
    of rows and the time spent reading the file, even for bad metadata.
    """
    count = int( source.num_frames )
    if count <= 0:
        return False
    command = [ 'ffprobe', '-v', 'error', '-select_streams', 'v:0',
                '-read_intervals', '%+#' + str( count + 1 ),
                '-show_entries', 'packet=pts_time,flags:stream=codec_name,start_time,nb_frames',
                '-of', 'csv=p=1', source.decode_path ]
    regular = False

    def inspect( stream ):
        nonlocal regular
        try:
            rows = iter( lambda: stream.readline( io.DEFAULT_BUFFER_SIZE ), b'' )
            regular = _regular_packets( rows, source.vid_fps, count )
        except ( OSError, ValueError, OverflowError ):
            pass

    bu_signals.check()
    deadline = time.monotonic() + timeout
    try:
        # Keep even a blocked pipe read cancellable. Probe diagnostics
        # mixed into the rows invalidate the grid.
        with subprocess.Popen( command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT ) as process:
            reader = None
            try:
                reader = threading.Thread( target=inspect, args=( process.stdout, ), name='packet-times' )
                reader.start()
                while process.poll() is None:
                    bu_signals.check()
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or ( not reader.is_alive() and not regular ):
                        return False
                    try:
                        process.wait( timeout=min( remaining, 0.1 ) )
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                if process.poll() is None:
                    process.kill()
                if reader is not None and reader.ident is not None:
                    reader.join()
            bu_signals.check()
            return process.returncode == 0 and regular
    except ( OSError, RuntimeError, subprocess.SubprocessError ):
        return False


def probe_stream_info( filepath, timeout=120, *, container_duration=False ):
    """
    Codec, dimensions, frame rate and duration for a video's first stream.

    Used by the benchmark harness to report what a measurement was taken
    against, and by the render verifier.
    With container_duration=True, read duration from the container timeline.

    Returns:
        A dict with 'codec', 'width', 'height', 'avg_frame_rate',
        'nb_frames' and 'duration' where ffprobe reports them, or {} on
        any failure.
    """
    entries = 'stream=codec_name,width,height,avg_frame_rate,nb_frames'
    entries += ':format=duration' if container_duration else ',duration'
    command = [ "ffprobe", '-v', 'error', '-select_streams', 'v:0',
                '-show_entries', entries,
                '-of', 'default=noprint_wrappers=1:nokey=0', filepath ]
    try:
        result = subprocess.run( command, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, text=True )
    except Exception:
        return {}
    if result.returncode != 0:
        return {}
    info = {}
    for line in result.stdout.splitlines():
        if '=' in line:
            key, value = line.split( '=', 1 )
            info[key.strip()] = value.strip()
    return info


# ---------------------------------------------------------------------------
# Opening a capture, with the hardware-decode fallback ladder
# ---------------------------------------------------------------------------
#
# Rather than maintaining a list of "known bad" codecs, this detects the
# actual failure at runtime - a read that comes back with no frame - and
# retries that one file with progressively more invasive fallbacks. That
# is more robust than sniffing a codec name: the real problem is "this
# box's decoder cannot handle this particular stream", not the codec
# label, so it also catches a future codec/file combination without
# being told about it.
#
# It is deliberately narrow. Genuine bitstream corruption usually still
# produces *a* frame through ffmpeg's error concealment, so this ladder
# will not fire for - and is not meant to fix - that case.

def _hw_accel_prop_available():
    """Whether this cv2 build exposes the per-capture hwaccel override."""
    return hasattr( cv2, 'CAP_PROP_HW_ACCELERATION' ) and hasattr( cv2, 'VIDEO_ACCELERATION_NONE' )


def _reopen_with_hwaccel_prop_none( cap, path ):
    """
    Reopen with OpenCV's own per-capture hwaccel override forced off.

    Scoped to this one VideoCapture, so it cannot affect any other
    file's decode path. Returns False untouched when the build lacks the
    property, so the caller moves on rather than treating "not
    available" as "failed".
    """
    if not _hw_accel_prop_available():
        return False
    cap.release()
    cap.open( path, cv2.CAP_FFMPEG, [ cv2.CAP_PROP_HW_ACCELERATION, cv2.VIDEO_ACCELERATION_NONE ] )
    return cap.isOpened()


def _reopen_with_hwaccel_env_none( cap, path ):
    """
    Reopen with hwaccel disabled through ffmpeg's own option parser.

    A different mechanism from the property above: this string is read
    by avformat directly rather than going through OpenCV's videoio
    abstraction, and the two do not behave identically on every
    platform/codec combination. The variable is set immediately before
    the reopen and restored immediately after, so it cannot leak into
    another file's open.
    """
    cap.release()
    previous = os.environ.get( 'OPENCV_FFMPEG_CAPTURE_OPTIONS' )
    os.environ['OPENCV_FFMPEG_CAPTURE_OPTIONS'] = 'hwaccel;none'
    try:
        cap.open( path )
    finally:
        if previous is None:
            os.environ.pop( 'OPENCV_FFMPEG_CAPTURE_OPTIONS', None )
        else:
            os.environ['OPENCV_FFMPEG_CAPTURE_OPTIONS'] = previous
    return cap.isOpened()


def _transcode_to_h264( source_path, file_hash, logger, timeout=3600 ):
    """
    Transcode a file to H.264 with the system ffmpeg, and cache the result.

    The last-resort fallback, and the only one confirmed to work on real
    hardware: OpenCV here is linked against its own bundled ffmpeg whose
    AV1 hwaccel negotiation fails regardless of either hwaccel-disabling
    flag above (both produced byte-identical failures). The system ffmpeg
    binary decodes the same file cleanly, so this sidesteps OpenCV's
    decoder entirely rather than trying to persuade it.

    The transcoded copy is kept under
    ../output/cache/transcode_cache/<file_hash>.mp4 so resumes and
    re-runs reuse it. There is no automatic eviction.

    Returns:
        The transcoded path on success, or None.
    """
    ffmpeg_bin = shutil.which( 'ffmpeg' )
    if not ffmpeg_bin:
        logger.warning( "no system ffmpeg on PATH - cannot transcode %s as a decode fallback"%(
            source_path ) )
        return None

    transcoded_path = bu_cache.transcode_path_for( file_hash )
    if os.path.exists( transcoded_path ) and os.path.getsize( transcoded_path ) > 0:
        logger.info( "reusing cached transcode: %s"%(transcoded_path) )
        return transcoded_path

    logger.warning( "transcoding %s to H.264 via system ffmpeg as a decode fallback - "
                    "this can take a while on a long video"%(source_path) )
    try:
        result = subprocess.run(
            [ ffmpeg_bin, '-y', '-i', source_path, '-c:v', 'libx264',
              '-preset', 'veryfast', '-crf', '18', '-c:a', 'copy', transcoded_path ],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, text=True )
    except subprocess.TimeoutExpired:
        logger.warning( "system ffmpeg transcode timed out after %ds for %s"%(timeout, source_path) )
        _remove_quietly( transcoded_path )
        return None

    if result.returncode != 0 or not os.path.exists( transcoded_path ) \
            or os.path.getsize( transcoded_path ) == 0:
        logger.warning( "system ffmpeg transcode failed for %s (exit %s): %s"%(
            source_path, result.returncode, ( result.stderr or '' )[-2000:] ) )
        _remove_quietly( transcoded_path )
        return None

    logger.info( "transcode complete: %s"%(transcoded_path) )
    return transcoded_path


def _remove_quietly( path ):
    """Delete a path, ignoring the case where it is already gone."""
    try:
        if os.path.exists( path ):
            os.remove( path )
    except OSError:
        pass


class VideoSource:
    """
    An openable, decodable view of one source video.

    Holds both paths on purpose. After a transcode fallback these differ,
    and confusing them is a real bug this class exists to prevent:
    previously the transcode repointed only the main capture, so the
    shot-cut scanner still opened the original AV1 file that OpenCV had
    just proven it could not decode, got no frames, and silently cached
    an empty cut list for the whole video.

    Attributes:
        original_path: The user's file. Use this, and only this, as the
            audio source for the final mux.
        decode_path: The file every cv2.VideoCapture should be opened
            on. Equal to original_path unless a transcode was needed.
        vid_fps: Frame rate of decode_path.
        num_frames: Frame count of decode_path. Re-read after a
            transcode, because a re-encode can shift the count by a
            frame or two and the render chunk planner needs the real
            number - planning past the end used to truncate the output
            silently.
        width, height: Frame dimensions, from a decoded frame rather
            than container metadata.
        transcoded: Whether a transcode fallback was used.
    """

    def __init__( self, original_path, decode_path, cap, vid_fps, num_frames,
                  width, height, transcoded ):
        self.original_path = original_path
        self.decode_path = decode_path
        self.cap = cap
        self.vid_fps = vid_fps
        self.num_frames = num_frames
        self.width = width
        self.height = height
        self.transcoded = transcoded

    def open_capture( self, threads=None ):
        """
        A fresh, independent cv2.VideoCapture on decode_path.

        Used by anything that needs its own read position - the
        shot-cut scan, and each worker in a parallel render.

        threads, when given, is the decoder's thread count; None leaves
        OpenCV's own choice (one per core). See open_capture_with_threads.
        """
        return open_capture_with_threads( self.decode_path, threads )

    def release( self ):
        """Release the primary capture."""
        if self.cap is not None:
            self.cap.release()

    def __enter__( self ):
        return self

    def __exit__( self, exc_type, exc, tb ):
        self.release()
        return False


class VideoOpenError( RuntimeError ):
    """Raised when no decode strategy can produce a frame from a file."""


def capture_threads_supported():
    """Whether this OpenCV takes a decoder thread count at open time (4.6+)."""
    return hasattr( cv2, 'CAP_PROP_N_THREADS' )


def open_capture_with_threads( path, threads=None ):
    """
    cv2.VideoCapture on path, with `threads` decoder threads.

    WHY. OpenCV's FFmpeg backend gives every capture one decoder thread
    per core, and frame threading keeps a decoded frame in flight per
    thread. One capture, that is the fastest choice. Eight render workers
    on a 16-core machine are eight captures, so 128 decoder threads and
    128 4K frames in flight, competing for the same 16 cores: the memory
    grows with the worker count while the throughput does not. Giving
    each worker its share of the cores bounds both. Measured per machine
    by tools/bench/tune_machine.py, set by render_decode_threads.

    threads None (or an OpenCV without CAP_PROP_N_THREADS) opens it the
    way it always was. A capture the parameter fails to open is retried
    without it, so the setting can make decoding slower but never stop it.
    """
    if not threads or not capture_threads_supported():
        return cv2.VideoCapture( path )
    capture = cv2.VideoCapture( path, cv2.CAP_FFMPEG,
                                [ cv2.CAP_PROP_N_THREADS, int( threads ) ] )
    if capture.isOpened():
        return capture
    capture.release()
    return cv2.VideoCapture( path )


class _PrefetchEnd( object ):
    """Marks the end of a prefetched sequence, carrying the producer's error."""

    def __init__( self, error=None ):
        self.error = error


class Prefetched( object ):
    """
    Iterate `iterable` on a background thread, `depth` items ahead.

    WHY. Detection used to decode a batch, then run the model on it, then
    decode the next: the GPU waited on the decoder and the decoder waited
    on the GPU, so a sampled frame cost decode + inference. OpenCV's
    decode and onnxruntime's run both release the GIL, so a decoder
    thread that keeps `depth` frames ready makes that max( decode,
    inference ) instead.

    Order and content are unchanged: the consumer gets exactly the items
    the iterable yields, in the same order, and an exception the iterable
    raises is re-raised in the consumer at the same point in the sequence.

    close() (or leaving a `with` block) stops the producer and joins it.
    Call it before releasing anything the iterable reads from: the
    detection loop releases its VideoCapture right after, and a decoder
    thread still inside grab() on a released capture is a crash.
    """

    def __init__( self, iterable, depth ):
        import queue
        self._queue = queue.Queue( maxsize=max( 1, int( depth ) ) )
        self._stop = threading.Event()
        self._finished = False
        self._thread = threading.Thread( target=self._produce, args=( iter( iterable ), ),
                                         name='betaprefetch', daemon=True )
        self._thread.start()

    def _put( self, item ):
        import queue
        while not self._stop.is_set():
            try:
                self._queue.put( item, timeout=0.1 )
                return True
            except queue.Full:
                continue
        return False

    def _produce( self, iterator ):
        # close() can arrive while next() is still replaying the prefix.
        # Each producer owns its thread and only sees its own stop event.
        _prefetch_context.stop = self._stop
        try:
            for item in iterator:
                if not self._put( item ):
                    return
        except BaseException as err:   # handed to the consumer, raised there
            self._put( _PrefetchEnd( err ) )
            return
        self._put( _PrefetchEnd() )

    def __iter__( self ):
        return self

    def __next__( self ):
        if self._finished:
            raise StopIteration
        item = self._queue.get()
        if isinstance( item, _PrefetchEnd ):
            self._finished = True
            self._thread.join()
            if item.error is not None:
                raise item.error
            raise StopIteration
        return item

    def close( self ):
        """Stop the producer and wait for it. Safe to call more than once."""
        import queue
        self._finished = True
        self._stop.set()
        while self._thread.is_alive():
            try:
                self._queue.get( timeout=0.05 )
            except queue.Empty:
                pass
        self._thread.join()

    def __enter__( self ):
        return self

    def __exit__( self, exc_type, exc, tb ):
        self.close()
        return False


def prefetched( iterable, depth ):
    """
    `iterable` decoded `depth` items ahead on a thread, or `iterable`
    itself when depth is 0/None. Either way the result has close().
    """
    if not depth or depth <= 0:
        return _Unprefetched( iterable )
    return Prefetched( iterable, depth )


class _Unprefetched( object ):
    """The same interface as Prefetched, doing nothing extra."""

    def __init__( self, iterable ):
        self._iterator = iter( iterable )

    def __iter__( self ):
        return self._iterator

    def close( self ):
        close = getattr( self._iterator, 'close', None )
        if close is not None:
            close()

    def __enter__( self ):
        return self

    def __exit__( self, exc_type, exc, tb ):
        self.close()
        return False


def open_video_source( path, file_hash, logger=None ):
    """
    Open a video for decoding, applying the hardware-decode fallback
    ladder if the first read produces no frame.

    Args:
        path: The user's source video.
        file_hash: Content hash, used as the transcode cache key.
        logger: Optional logger.

    Returns:
        A VideoSource positioned at frame 0.

    Raises:
        VideoOpenError: the file is not an openable video, or no
            strategy could decode a frame from it.
    """
    logger = logger or bu_log.get_logger()

    cap = cv2.VideoCapture( path )
    if not cap.isOpened():
        cap.release()
        raise VideoOpenError( "not an openable video: %s"%(path) )

    # fps and frame count are container metadata; reading them does not
    # consume a frame, so it is safe before the first read.
    vid_fps = cap.get( cv2.CAP_PROP_FPS )
    num_frames = cap.get( cv2.CAP_PROP_FRAME_COUNT )

    retrieved, frame = cap.read()
    decode_path = path
    transcoded = False

    if not retrieved or frame is None:
        logger.warning( "hardware-accelerated read produced no frame for %s - "
                        "trying software-decode fallbacks"%(path) )
        strategies = [
            ( "CAP_PROP_HW_ACCELERATION=NONE",
              lambda: _reopen_with_hwaccel_prop_none( cap, path ) ),
            ( "OPENCV_FFMPEG_CAPTURE_OPTIONS=hwaccel;none",
              lambda: _reopen_with_hwaccel_env_none( cap, path ) ),
        ]
        for description, strategy in strategies:
            if not strategy():
                logger.debug( "decode fallback unusable: %s"%(description) )
                continue
            retrieved, frame = cap.read()
            if retrieved and frame is not None:
                logger.info( "decode succeeded for %s using %s"%(path, description) )
                break
            logger.debug( "decode fallback did not help: %s"%(description) )

        if not retrieved or frame is None:
            transcoded_path = _transcode_to_h264( path, file_hash, logger )
            if transcoded_path:
                cap.release()
                cap = cv2.VideoCapture( transcoded_path )
                retrieved, frame = cap.read()
                if retrieved and frame is not None:
                    decode_path = transcoded_path
                    transcoded = True
                    # The re-encode can shift the frame count; the chunk
                    # planner must use the real one.
                    vid_fps = cap.get( cv2.CAP_PROP_FPS ) or vid_fps
                    num_frames = cap.get( cv2.CAP_PROP_FRAME_COUNT ) or num_frames
                    logger.info( "decoding %s via transcoded copy %s (%.0f frames @ %.3f fps)"%(
                        path, transcoded_path, num_frames, vid_fps ) )

    if not retrieved or frame is None:
        cap.release()
        raise VideoOpenError(
            "could not decode any frame from %s - hardware decode, both software-decode "
            "fallbacks, and a system-ffmpeg transcode all failed. The file may be corrupt "
            "or in a genuinely unsupported format."%(path) )

    height, width = frame.shape[:2]
    return VideoSource( path, decode_path, cap, vid_fps, num_frames, width, height, transcoded )


def merge_cut_bursts( cuts, window, max_span=None, keep='last' ):
    """
    Cuts with each short burst collapsed to one cut.

    A fade, dissolve or white flash changes the picture over several
    consecutive samples, and the histogram scan flags a cut at each, so
    one transition arrives as a burst: 10.0, 10.1, 10.2, 10.3. Each cut
    ends every live track, and each sliver between them is too short for
    a new track to reach min_track_hits, so the censor can blink off for
    the length of the burst plus a confirmation.

    A burst is a run of cuts each less than `window` seconds after the
    one before. A burst spanning at most max_span seconds, first cut to
    last, becomes one cut: its last (keep='last', old tracks carry
    through the transition) or its first (keep='first', new tracks start
    confirming during it). A longer run is left alone, because a long
    chain of cuts that close together is genuine rapid-fire editing, and
    merging it would let a track carry across real cuts onto someone
    else. max_span None merges every burst.

    Args:
        cuts: Cut times in seconds, any order.
        window: The largest gap, in seconds, that still joins two cuts.
        max_span: The longest burst merged, or None for no limit.
        keep: 'last' or 'first'.

    Returns:
        A sorted list of cut times.
    """
    if keep not in ( 'last', 'first' ):
        raise ValueError( "keep must be 'last' or 'first', not %r"%( keep, ) )
    ordered = sorted( cuts or [] )
    merged = []
    group = []

    # Cut times are sample times (k / fps), so a nominal 0.6s span can
    # come out as 0.6000000000000001; compare with a tolerance far below
    # one sample.
    tolerance = 1e-6

    def flush():
        if len( group ) == 1 or ( max_span is not None
                                  and group[-1] - group[0] > max_span + tolerance ):
            merged.extend( group )
        elif group:
            merged.append( group[-1] if keep == 'last' else group[0] )

    for cut in ordered:
        if group and cut - group[-1] >= window - tolerance:
            flush()
            group = []
        group.append( cut )
    if group:
        flush()
    return merged


def cut_bursts( cuts, window ):
    """Runs of two or more cuts each less than `window` seconds after the one before."""
    bursts = []
    group = []
    for cut in sorted( cuts or [] ):
        if group and cut - group[-1] >= window - 1e-6:
            if len( group ) > 1:
                bursts.append( group )
            group = []
        group.append( cut )
    if len( group ) > 1:
        bursts.append( group )
    return bursts


def absolute_cut_times( shot_cut_times, offset_seconds ):
    """
    Cut times on the detection timeline, from a scan's own timeline.

    detect_shot_cuts counts frames from wherever its capture starts, so
    a scan of a preview slice at offset X reports a cut 3s into the
    slice as 3.0. Detections are stamped offset + index / fps
    (sample_time), so the same moment is X + 3.0 there. Tracking was
    handed the scan's times unchanged: every cut of an offset slice
    landed before the slice's first detection, no cut ever fell between
    two detections, and tracking matched across every cut as if there
    were none. Offset-0 runs, every full run among them, were unaffected.

    The scan's own timeline is kept for the cache and for the structure
    measures, which are spans within the window and want it to start at
    zero. This converts only at the hand-off to tracking.

    Returns:
        A new list, or None when shot_cut_times is None.
    """
    if shot_cut_times is None:
        return None
    if not offset_seconds:
        return list( shot_cut_times )
    return [ round( float( t ) + float( offset_seconds ), 3 ) for t in shot_cut_times ]


_DURATION_CACHE = {}


def probe_duration_seconds( path ):
    """
    A video's length in seconds, the way betatv measures it.

    Frame count over frame rate from OpenCV, which is what
    open_video_source reads and therefore what betatv's own structure
    window is built from. An offline tool computing the window any other
    way would measure a different denominator for the same file.

    Returns:
        Seconds, or None when the file cannot be read.
    """
    if path in _DURATION_CACHE:
        return _DURATION_CACHE[path]
    capture = cv2.VideoCapture( path )
    try:
        vid_fps = capture.get( cv2.CAP_PROP_FPS )
        num_frames = capture.get( cv2.CAP_PROP_FRAME_COUNT )
    finally:
        capture.release()
    duration = ( num_frames / vid_fps ) if vid_fps and num_frames and num_frames > 0 else None
    _DURATION_CACHE[path] = duration
    return duration


class CachedShotCuts( object ):
    """A cut list read from cache, with the window that scan covered."""
    __slots__ = ( 'cuts', 'scanned_seconds', 'offset_seconds', 'cache_path', 'is_whole_file' )

    def __init__( self, cuts, scanned_seconds, offset_seconds, cache_path, is_whole_file ):
        # cuts are on the scan's own timeline, starting at the window's
        # start; see absolute_cut_times before handing them to tracking.
        self.cuts = cuts
        self.scanned_seconds = scanned_seconds
        self.offset_seconds = offset_seconds
        self.cache_path = cache_path
        self.is_whole_file = is_whole_file


_SHOT_CUT_CACHE_ERRORS = ( OSError, EOFError, ValueError, OverflowError, RecursionError, zlib.error )


def _read_shot_cut_cache( path ):
    """Read numeric scan timestamps, rejecting corrupt data before profile selection."""
    cuts = bu_hash.read_json( path )
    if not isinstance( cuts, list ) or any(
        type( cut ) not in ( int, float ) or not math.isfinite( cut ) or cut < 0 for cut in cuts
    ):
        raise ValueError( 'expected a list of finite, nonnegative cut timestamps' )
    return sorted( float( cut ) for cut in cuts )


def read_shot_cut_cache( path, logger=None ):
    """Read a scan by exact path, or return None when it is missing or unusable."""
    try:
        return _read_shot_cut_cache( path )
    except FileNotFoundError:
        return None
    except _SHOT_CUT_CACHE_ERRORS as err:
        if logger is not None:
            logger.warning( "unreadable shot-cut cache %s (%s)"%(path, err) )
        return None


def _write_shot_cut_cache( cuts, path ):
    """Publish a complete scan even when workers scan duplicate sources concurrently."""
    folder = os.path.dirname( path )
    os.makedirs( folder, exist_ok=True )
    fd, temporary = tempfile.mkstemp( prefix='.shot-cut-', dir=folder )
    os.close( fd )
    try:
        bu_hash.write_json( cuts, temporary )
        delays = iter( ( 0.01, 0.02, 0.04, 0.08 ) )
        while True:
            try:
                os.replace( temporary, path )
                break
            except OSError as err:
                # Windows can block replacement while a reader holds the destination open.
                if getattr( err, 'winerror', None ) not in ( 5, 32 ):
                    raise
                if read_shot_cut_cache( path ) is not None:
                    break  # A competing writer already published a usable scan.
                delay = next( delays, None )
                if delay is None:
                    raise
                time.sleep( delay )
    finally:
        _remove_quietly( temporary )


def _scan_matches_suffix( suffix, offset, bound, duration_seconds ):
    """Check that an archived scan's exact window agrees with its replay suffix."""
    if not suffix:
        return offset == 0.0 and bound is None
    preview = bu_cache.parse_preview_suffix( suffix )
    if preview is None or offset != preview['offset_seconds']:
        return False
    if preview['to_end']:
        if bound is None:
            return True
        return bu_cache.preview_cache_suffix( True, offset, bound, duration_seconds ).endswith( '+all' )
    return not preview['length_known'] or bound == preview['preview_seconds']


def cached_shot_cuts( file_hash, sample_fps, threshold, duration_seconds,
                      prefer_preview_suffix=None, *, require_preview_suffix=False ):
    """
    The best cached shot-cut scan for one video, for tools that read
    what a run already wrote rather than scanning themselves.

    Best is a whole-file scan when one exists; see shot_cut_caches_for.
    The window comes from the cache's own filename and the video's
    duration through scanned_window_seconds, the same denominator betatv
    uses, never from the spread of anything detected.

    Args:
        file_hash: Content hash of the source video.
        sample_fps: The cadence the scan ran at (betaconfig.video_censor_fps),
            or None for a scan at any cadence (see shot_cut_caches_for).
        threshold: betaconfig.shot_cut_threshold.
        duration_seconds: From probe_duration_seconds, or None. None
            leaves the window unknown, so the cuts read back unmeasured.
        prefer_preview_suffix: When given, a scan of exactly that slice
            wins over the default order, so a replay of a slice's
            detections measures the window that slice's run measured.
            A suffix shared by different windows leaves the scan unknown.
        require_preview_suffix: Use only the requested suffix.

    Returns:
        A CachedShotCuts, or None when no readable cache exists. None
        means "never scanned", which callers must not read as zero cuts.
    """
    candidates = bu_cache.shot_cut_caches_for( file_hash, sample_fps, threshold )
    if prefer_preview_suffix is not None:
        preferred = [ c for c in candidates if c[1]['preview_suffix'] == prefer_preview_suffix ]
        windows = { (scan['offset_seconds'], scan['max_seconds']) for _, scan in preferred }
        if len( windows ) > 1:
            return None
        if require_preview_suffix and preferred:
            offset, bound = next( iter( windows ) )
            if not _scan_matches_suffix( prefer_preview_suffix, offset, bound, duration_seconds ):
                return None
        candidates = ( preferred if require_preview_suffix else
                       preferred + [ c for c in candidates if c[1]['preview_suffix'] != prefer_preview_suffix ] )
    for path, parsed in candidates:
        cuts = read_shot_cut_cache( path )
        if cuts is None:
            continue
        window = bu_detector.scanned_window_seconds(
            duration_seconds, parsed['offset_seconds'], parsed['max_seconds'] )
        whole = parsed['max_seconds'] is None and parsed['offset_seconds'] == 0
        return CachedShotCuts( cuts, window, parsed['offset_seconds'], path, whole )
    return None


class BackgroundShotCutScan( object ):
    """
    shot_cuts_for_source on a worker thread, joined with result().

    Detection never reads shot cuts; only tracking does, after detection
    finishes. So when the profile, and with it the sample rate, is known
    before the scan (declared by --profile, a path pattern or a source
    folder), the scan can run alongside detection instead of in front of
    it. On a 35-minute file the scan alone took 4m38s before detection
    started. The result is the same list either way, from the same
    function with the same cache; only the timing moves.

    A thread rather than a process: decoding and calcHist release the
    GIL, the capture is the scan's own, and a thread needs no pickling.
    Daemon so a hard exit cannot hang on it; the cache write is atomic,
    so dying mid-scan leaves nothing half-written. A Ctrl-C reaches the
    scan through bu_signals.check() in detect_shot_cuts.
    """

    def __init__( self, *args, **kwargs ):
        self._args = args
        self._kwargs = kwargs
        self._cuts = None
        self._error = None
        self._thread = threading.Thread(
            target=self._run, name='shot-cut-scan', daemon=True )
        self._thread.start()

    def _run( self ):
        try:
            self._cuts = shot_cuts_for_source( *self._args, **self._kwargs )
        except BaseException as err:                       # noqa: BLE001
            # Re-raised in the caller's thread by result(), including
            # Interrupted, so a stop requested mid-scan still stops the run.
            self._error = err

    def result( self ):
        """Wait for the scan and return what shot_cuts_for_source returned."""
        self._thread.join()
        if self._error is not None:
            raise self._error
        return self._cuts

    def wait( self ):
        """Wait for the scan to end, whatever its result, without raising."""
        self._thread.join()


def shot_cuts_for_source( source, file_hash, sample_fps, threshold,
                          preview_offset_seconds=0.0, preview_max_seconds=None,
                          preview_suffix='', enabled=None, logger=None ):
    """
    Shot-cut timestamps for one video, cached on disk.

    Scans with an independent capture on source.decode_path, so a full
    sequential scan never disturbs the caller's own read position, and
    so a transcoded file is scanned through the copy that actually
    decodes.

    Args:
        source: A VideoSource.
        file_hash: Content hash of the source video.
        sample_fps: betaconfig.video_censor_fps.
        threshold: betaconfig.shot_cut_threshold.
        preview_offset_seconds: Where a preview slice starts.
        preview_max_seconds: Preview window length, or None for the
            whole file.
        preview_suffix: Cache-key suffix from
            betautils_cache_paths.preview_cache_suffix.
        enabled: None uses the current configured shot_cut_detection_enabled.
            False returns None without opening a capture or reading the cache.
        logger: Optional logger.

    Returns:
        A sorted list of cut timestamps in seconds, [] when the scan
        found none, or None when scanning is disabled. Disabled used to
        return [] as well, which made "never looked" indistinguishable
        from "looked and found no cuts" for every caller downstream.
    """
    if enabled is None:
        enabled = betaconfig.shot_cut_detection_enabled
    if not enabled:
        return None

    logger = logger or bu_log.get_logger()
    cache_path = bu_cache.shot_cut_path_for(
        file_hash, sample_fps, threshold, preview_suffix, preview_max_seconds,
        preview_offset_seconds=preview_offset_seconds )
    cuts = read_shot_cut_cache( cache_path, logger )
    if cuts is not None:
        logger.debug( "shot cuts for %s at threshold %r: %d from cache"%(file_hash, threshold, len( cuts )) )
        return cuts

    scan_cap = source.open_capture()
    try:
        if preview_offset_seconds:
            scan_cap.set( cv2.CAP_PROP_POS_FRAMES,
                          int( round( preview_offset_seconds * source.vid_fps ) ) )
        cut_times = detect_shot_cuts( scan_cap, source.vid_fps, sample_fps,
                                      threshold, preview_max_seconds )
    finally:
        scan_cap.release()

    logger.info( "shot-cut scan for %s at threshold %r: %d cut(s)"%(
        os.path.basename( source.original_path ), threshold, len( cut_times ) ) )
    _write_shot_cut_cache( cut_times, cache_path )
    return cut_times


SCAN_WORKER_PATHS = ( 'shot_cut_dir', 'transcode_cache_dir', 'file_hash_cache_path' )


def scan_whole_file_in_worker( path, file_hash, fps, threshold, const_paths=None,
                               max_seconds=None, enabled=None ):
    """
    A whole-file shot-cut scan for a worker process, written to betatv's
    own cache. Lives here rather than in betabench so a process pool can
    pickle it by module name.

    The cache path is exactly the one betatv's full run computes (no
    preview bound, no suffix, the global sample rate), so this is work the
    real run would otherwise do itself, serially, in front of detection.
    Done here it is done once, ahead of time, across all cores.

    const_paths carries the parent's cache paths into the worker. Under a
    spawn start method (macOS, Windows) the child re-imports betaconst
    and would otherwise write wherever the defaults point, which is not
    where a parent with overridden paths will look.

    max_seconds bounds the scan for measurement (betabench concurrency);
    None, the default, scans the whole file.
    enabled carries the parent's setting through spawn.

    Returns (path, cut_count or None, seconds, error or None).
    """
    if enabled is None:
        enabled = betaconfig.shot_cut_detection_enabled
    if not enabled:
        return ( path, None, 0.0, None )
    for name, value in ( const_paths or {} ).items():
        setattr( betaconst, name, value )
    worker_logger = bu_log.silent_logger( 'betasuite.scan-worker' )
    started = time.perf_counter()
    try:
        source = open_video_source( path, file_hash, worker_logger )
        try:
            cuts = shot_cuts_for_source( source, file_hash, fps, threshold,
                                         preview_max_seconds=max_seconds,
                                         enabled=enabled, logger=worker_logger )
        finally:
            source.cap.release()
        return ( path, len( cuts ), time.perf_counter() - started, None )
    except Exception as err:                               # noqa: BLE001
        return ( path, None, time.perf_counter() - started, repr( err ) )
