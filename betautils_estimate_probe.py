"""
betautils_estimate_probe.py - a short measurement of this machine's
detect and render speed, for the first estimate before any run.

With no comparable run in the history, job.estimate has nothing to go
on. The probe measures the two rates an estimate needs on a few seconds
of the chosen file, through the code a run uses:

  detect   the selected detector on the frames a run would sample, at
           every detection size, in its batch size; decode included,
           model loading not. The first batch is not timed: it pays the
           runtime's one-off warm-up, which a whole run spreads thin
  render   betautils_render.render_video with no boxes on a short and a
           long slice, into a scratch folder that is removed afterwards.
           The rate is the long slice's extra frames over its extra time,
           so the encoder's start-up, which a short slice is mostly made
           of, drops out

Nothing is written to the caches, the history, the stats or the output
folder. The rates are rougher than a run's (censoring nothing skips drawing, and
a few seconds are one sample), so they stand in only until the first
real run gives the history its own.
"""

import json
import marshal
import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

PROBE_SECONDS = 3.0
PROBE_TIMEOUT_SECONDS = 60
PROBE_POLL_SECONDS = 0.1


def fingerprint():
    """Settings that distinguish probe measurements within one engine lifetime."""
    import betaconfig
    import betaconst
    import betautils_cache_paths as bu_cache
    import betautils_detector as bu_detector
    import betautils_models as bu_models
    import betautils_paths as bu_paths

    path = bu_models.detector_path_in_use()
    model_stat = None
    if path:
        try:
            stat = os.stat( bu_paths.resolve( path ) )
            model_stat = ( stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns )
        except OSError:
            pass
    encode = bu_cache.encode_identity()
    del encode['preset']  # Already in the timing identity and replaced by Busy preview overrides.
    return {
        'model_path': path,
        'model_stat': model_stat,
        'detector': bu_detector.get_detection_identity(),
        'min_prob': getattr( betaconfig, 'global_min_prob', betaconst.global_min_prob ),
        'cuda_device_id': getattr( betaconfig, 'cuda_device_id', 0 ),
        'encode': encode,
        'render_workers': getattr( betaconfig, 'render_workers', 0 ),
        'render_decode_threads': getattr( betaconfig, 'render_decode_threads', None ),
    }


def slice_for( duration, seconds=PROBE_SECONDS ):
    """( offset, length ) of the slice to probe: a tenth of the way in, never past the end."""
    duration = max( 0.0, float( duration or 0 ) )
    length = min( seconds, duration )
    offset = min( duration * 0.1, max( 0.0, duration - length ) )
    return offset, length


def detect_rate( source, session, sizes, sample_fps, batch_size, offset, length, detector, clock=time.perf_counter ):
    """Sampled frames per second over every size after the first batch, or None when nothing was timed."""
    import betautils_video as bu_video
    frames = 0
    started = None

    def run( batch, times, size ):
        nonlocal frames, started
        detector.raw_boxes_for_imgs( batch, size, session, times )
        if started is None:
            started = clock()       # the warm-up batch ends here; the timing starts
        else:
            frames += len( batch )

    for size in sizes:
        batch, times = [], []
        for _index, timestamp, frame in bu_video.iter_sampled_frames(
                source.cap, source.vid_fps, sample_fps, offset_seconds=offset,
                num_frames=source.num_frames, max_seconds=length ):
            batch.append( frame )
            times.append( timestamp )
            if len( batch ) >= batch_size:
                run( batch, times, size )
                batch, times = [], []
        if batch:
            run( batch, times, size )
    if not frames:
        return None
    elapsed = clock() - started
    return frames / elapsed if elapsed > 0 else None


# The short slice's share of the long one.
SHORT_SLICE = 1.0 / 3.0


def render_rate( source, preset, offset, length, logger, clock=time.perf_counter, render=None ):
    """Pixel-frames per second for a render with nothing to censor, start-up taken out, or None."""
    import betautils_render as bu_render
    render = render or bu_render.render_video
    folder = tempfile.mkdtemp( prefix='betasuite-probe-' )
    fps = float( source.vid_fps or 0 )
    pixels = int( source.width or 0 ) * int( source.height or 0 )

    def timed( name, seconds ):
        started = clock()
        render( source, [], os.path.join( folder, name + '.mkv' ), os.path.join( folder, name + '.mp4' ), preset,
                True, False, offset, seconds, logger )
        return clock() - started, int( round( seconds * fps ) )

    try:
        short_time, short_frames = timed( 'short', length * SHORT_SLICE )
        long_time, long_frames = timed( 'long', length )
    finally:
        shutil.rmtree( folder, ignore_errors=True )
    if not pixels or not long_frames:
        return None
    if long_frames > short_frames and long_time > short_time:
        return ( long_frames - short_frames ) * pixels / ( long_time - short_time )
    # The two did not differ the right way (a noisy machine): the long one alone.
    return long_frames * pixels / long_time if long_time > 0 else None


def probe( path, file_hash, session, ctx, logger, *, needed=( 'detect', 'render' ) ):
    """
    { detect, render } rates measured on path, with the settings context
    job.estimate uses (betautils_serve_estimate.context). Either is None
    when it could not be measured.
    """
    import betautils_detector as bu_detector
    import betautils_video as bu_video
    source = bu_video.open_video_source( path, file_hash, logger )
    try:
        duration = source.num_frames / source.vid_fps if source.vid_fps else 0
        offset, length = slice_for( duration )
        if length <= 0:
            return { 'detect': None, 'render': None }
        detect = render = None
        identity = ctx['identity']
        if 'detect' in needed:
            detect = detect_rate( source, session, identity['sizes'], ctx['sample_fps'],
                                  max( 1, identity['nn_batch_size'] ), offset, length,
                                  bu_detector.get_detector( identity['backend'] ) )
        if 'render' in needed:
            render = render_rate( source, identity['preset'], offset, length, logger )
        return { 'detect': detect, 'render': render }
    finally:
        source.release()


def measure_in_child( path, digest, ctx, settings, needed, logger, cancel ):
    """Measure in a child so applying settings and loading a model cannot affect the server."""
    if cancel.is_set():
        return {}
    command = [ sys.executable, '-B' ]
    if sys.flags.ignore_environment:
        command.append( '-E' )
    command.append( os.path.abspath( __file__ ) )
    measurement = { key: ctx[key] for key in ( 'identity', 'probe_fingerprint', 'sample_fps' ) }
    try:
        with tempfile.TemporaryDirectory( prefix='betasuite-estimate-' ) as scratch, \
                tempfile.TemporaryFile( dir=scratch ) as request:
            # A file handle is also cancellable if the child never reaches its first read.
            marshal.dump( ( path, digest, measurement, settings, tuple( needed ), scratch ), request )
            request.seek( 0 )
            with subprocess.Popen(
                    command, stdin=request, env=dict( os.environ, BETASUITE_LOCAL_CONFIG='none' ),
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=os.name != 'nt',
                    creationflags=getattr( subprocess, 'CREATE_NO_WINDOW', 0 ),
            ) as child:
                raw = _read_child( child, cancel )
                if raw is None:
                    return {}
                if child.returncode:
                    logger.warning( 'estimate probe worker exited with status %d', child.returncode )
                    return {}
                return _parse_rates( raw, needed )
    except ( OSError, subprocess.SubprocessError, ValueError, TypeError, OverflowError ) as error:
        # Exceptions and child output can contain the source path or configuration.
        logger.warning( 'estimate probe worker unavailable (%s)', type( error ).__name__ )
        return {}


def _read_child( child, cancel ):
    deadline = time.monotonic() + PROBE_TIMEOUT_SECONDS
    try:
        while not cancel.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired( child.args, PROBE_TIMEOUT_SECONDS )
            try:
                return child.communicate( timeout=min( remaining, PROBE_POLL_SECONDS ) )[0]
            except subprocess.TimeoutExpired:
                continue
        return None
    finally:
        if child.returncode is None:
            _stop_child( child )


def _stop_child( child ):
    """Stop the worker and any encoder or decoder it started before cleaning scratch."""
    if os.name == 'nt':
        try:
            subprocess.run( [ 'taskkill', '/T', '/F', '/PID', str( child.pid ) ],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            timeout=2, creationflags=getattr( subprocess, 'CREATE_NO_WINDOW', 0 ) )
        except ( OSError, subprocess.SubprocessError ):
            pass
        child.kill()
    else:
        try:
            os.killpg( child.pid, signal.SIGKILL )
        except ProcessLookupError:
            pass
    child.wait()


def _parse_rates( raw, needed ):
    import betautils_protocol as bu_proto

    rates = json.loads( raw, parse_constant=bu_proto._reject_constant )
    if not isinstance( rates, dict ) or rates.keys() != { 'detect', 'render' }:
        raise ValueError( 'invalid probe reply' )
    usable = {}
    for name, value in rates.items():
        if value is None:
            continue
        if ( name not in needed or type( value ) not in ( int, float )
                or not math.isfinite( value ) or value <= 0 ):
            raise ValueError( 'invalid probe rate' )
        usable[name] = value
    return usable


def _checked_session( ctx ):
    import betautils_catalog_index as bu_index
    import betautils_detector as bu_detector
    import betautils_hash as bu_hash
    import betautils_paths as bu_paths

    expected = ctx['probe_fingerprint']
    model = expected['model_path']
    if not model:
        raise RuntimeError( 'no weights configured for the estimate probe' )
    path = bu_paths.resolve( model )
    before = bu_index.Stat.of( os.stat( path ) )
    if bu_hash.sha256_for_file( path, use_memo=False ) != expected['detector'].get( 'model_sha256' ):
        raise RuntimeError( 'weights differ from the estimate settings' )
    session = bu_detector.get_detector( ctx['identity']['backend'] ).get_session()
    if before != bu_index.Stat.of( os.stat( path ) ):
        raise RuntimeError( 'weights changed while loading the estimate session' )
    if ( 'CUDAExecutionProvider' in session.get_providers() ) != ctx['identity']['gpu']:
        raise RuntimeError( 'the estimate session is using a different execution provider' )
    return session


def _worker( path, digest, ctx, settings, needed, scratch ):
    import betaconfig
    import betaconst
    import betautils_config_store as bu_store
    import betautils_estimate as bu_estimate
    import betautils_log as bu_log

    bu_store.ConfigStore._restore( vars( betaconfig ), settings )
    if bu_estimate.identity() != ctx['identity'] or fingerprint() != ctx['probe_fingerprint']:
        raise RuntimeError( 'effective probe settings differ from the estimate settings' )
    # Any render or decode fallback belongs to this measurement alone.
    tempfile.tempdir = scratch
    betaconst.transcode_cache_dir = scratch
    betaconfig.logging_enabled = False
    session = _checked_session( ctx ) if 'detect' in needed else None
    # Decode fallbacks are isolated in this child's scratch space, so an
    # unindexed source never needs a full file hash just to measure a slice.
    return probe( path, digest or 'estimate', session, ctx, bu_log.get_logger(), needed=needed )


if __name__ == '__main__':
    from betautils_serve import isolate_stdio

    request_stream, reply_stream, _ = isolate_stdio()
    with request_stream, reply_stream:
        rates = _worker( *marshal.load( request_stream ) )
        reply_stream.write( json.dumps( rates, allow_nan=False ).encode( 'utf-8' ) )
