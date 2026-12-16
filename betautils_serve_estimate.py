"""
betautils_serve_estimate.py - job.estimate: how long a job would take,
before it is submitted.

The estimate is made from the timings of earlier processed runs in the
catalog's history (betautils_estimate), matched to what this job would
run with: the settings with the job's overrides on top, read the way a
run reads them (ConfigStore.evaluate). Each file is probed for its
length, frame rate and size; a file the catalog knows is checked for
detections already cached at the job's settings, which cost no
detection time.

While a job is queued, running or paused, the live settings are that
job's, so an estimate cannot evaluate overrides. It then uses the
saved settings captured when the queue became busy or after a settings
restart, with only the preview overrides (preview_mode_enabled,
preview_max_seconds) applied on top.

Also answered: look_seen, whether any earlier run used the look this
job would render (its censor key), so the app can suggest a preview
the first time a look is used.

THE PROBE
    With no comparable run (a new machine, a new model), the estimate
    would be empty. So when a rate is missing and the queue is idle,
    job.estimate starts a probe (betautils_estimate_probe) on one of the
    files and answers probing: true; jobs submitted meanwhile wait for
    it, and the job.probed event says when it has ended. Its rates are
    kept for this engine's life, per settings, and fill in only where
    the history has none (basis probe). A file a probe could not measure
    is not tried again for the same settings.
"""

import copy
import os
import threading

import betautils_estimate as bu_estimate
import betautils_protocol as bu_proto
import betautils_serve_config as bu_serve_config


def _bad_params( field, reason ):
    return bu_proto.ProtocolError( 'command.bad_params', { 'field': field, 'reason': reason } )


def checked_files( data ):
    """data['files'] as job.submit checks it: absolute paths to existing files."""
    files = data.get( 'files' )
    if not isinstance( files, list ):
        raise _bad_params( 'files', bu_proto.REASON_MISSING if files is None else bu_proto.REASON_TYPE )
    if not files:
        raise _bad_params( 'files', bu_proto.REASON_VALUE )
    for index, path in enumerate( files ):
        if not isinstance( path, str ) or not path:
            raise _bad_params( 'files', bu_proto.REASON_TYPE )
        if not os.path.isabs( path ):
            raise _bad_params( 'files', bu_proto.REASON_VALUE )
        if not os.path.isfile( path ):
            raise bu_proto.ProtocolError( 'job.no_such_file', { 'index': index } )
    return files


def context():
    """What an estimate needs from the live settings: read inside the run's view of them."""
    import betaconfig
    import betaconst
    import betautils_cache_paths as bu_cache
    import betautils_detector as bu_detector
    import betautils_estimate_probe as bu_probe
    import betautils_hash as bu_hash
    from betautils_structure_profile import ProfileRules

    backend = bu_detector.selected_backend_name()
    sizes = list( bu_detector.get_picture_sizes( backend ) )
    rules = copy.deepcopy( ProfileRules.current( backend ) )
    rates = { rules.sample_fps( name ) for name in rules.variants }
    rates.add( rules.base_fps )
    # Compute the runtime keys without recording extra run-key entries for an estimate.
    detection_keys = { fps: { size: bu_hash.dictionary_hash( bu_cache.detection_identity( backend, size, fps ),
                                                           betaconst.detection_key_len ) for size in sizes }
                       for fps in rates }
    video_keys = bu_cache.video_censor_keys( backend )
    declared = rules.declared( None )
    return {
        'identity': bu_estimate.identity(),
        'probe_fingerprint': bu_probe.fingerprint(),
        'preview': betaconfig.preview_mode_enabled,
        'preview_max': betaconfig.preview_max_seconds,
        'preview_start': betaconfig.preview_start_seconds,
        'preview_random': betaconfig.preview_random_slice,
        'encode_preset': getattr( betaconfig, 'encode_preset', 'fast' ),
        'preview_encode_preset': betaconfig.preview_encode_preset,
        'sample_fps': rules.base_fps,
        'profile_rules': rules,
        'scan_enabled': betaconfig.shot_cut_detection_enabled,
        'scan_threshold': betaconfig.shot_cut_threshold,
        'sizes': sizes,
        # The worker can have different model weights or NMS settings
        # by the time the catalog is read. Pin every size in this view.
        'detection_keys': detection_keys[rules.base_fps],
        'video_detection_keys': detection_keys,
        'backend': backend,
        'min_prob': bu_detector.global_min_prob(),
        'censor_key': video_keys[declared[0] if declared is not None else None],
        'video_censor_keys': video_keys,
        'photo_censor_key': bu_cache.photo_censor_key(),
    }


def _with_preview_overrides( base, overrides ):
    import betautils_settings as bu_settings
    out = dict( base )
    # A busy queue accepts only the run bar's mode and length. Keep
    # start and randomness from the saved snapshot, never the worker.
    for setting, key in ( ( 'preview_mode_enabled', 'preview' ), ( 'preview_max_seconds', 'preview_max' ) ):
        if ( setting, ) in overrides:
            value = overrides[( setting, )]
            errors = bu_settings.check_value( setting, value, bu_settings.find( setting ) )
            if errors:
                raise bu_serve_config._invalid( errors )
            out[key] = value
    identity = dict( base['identity'] )
    if out['preview'] != base['preview']:
        # The encode preset follows the preview switch, as betatv resolves it.
        preset_key = 'preview_encode_preset' if out['preview'] else 'encode_preset'
        identity['preset'] = base[preset_key]
    out['identity'] = identity
    return out


def _number( value ):
    try:
        number = float( value )
    except ( TypeError, ValueError ):
        return None
    return number if number > 0 else None


def _fps( text ):
    if not text:
        return None
    if '/' in text:
        top, _, bottom = text.partition( '/' )
        top, bottom = _number( top ), _number( bottom )
        return top / bottom if top and bottom else None
    return _number( text )


def stream_facts( path, probe=None ):
    """Video duration, fps, dimensions and frame count when available, or None."""
    import betautils_video as bu_video
    info = ( probe or bu_video.probe_stream_info )( path )
    fps = _fps( info.get( 'avg_frame_rate' ) )
    width, height = _number( info.get( 'width' ) ), _number( info.get( 'height' ) )
    duration = _number( info.get( 'duration' ) )
    frames = _number( info.get( 'nb_frames' ) )
    if duration is None and fps and frames:
        duration = frames / fps
    if duration is None:
        duration = _number( bu_video.probe_duration_seconds( path ) )
    if not ( fps and width and height and duration ):
        return None
    facts = { 'duration': duration, 'fps': fps, 'width': width, 'height': height }
    if frames:
        facts['frames'] = frames
    return facts


def _preview_frames( facts ):
    # The runner resolves slices from decoded frame count and FPS.
    # A rounded container duration can shift an end-clamped start.
    return facts.get( 'frames', facts['duration'] * facts['fps'] )


def _scan_window( facts, ctx ):
    """Resolve the exact scan start and bound, with an unknown start for random previews."""
    import betautils_video as bu_video
    if not ctx['preview']:
        return 0.0, None
    fps = facts['fps']
    frames = _preview_frames( facts )
    limit = ctx['preview_max']
    start = ctx.get( 'preview_start' )
    random_slice = ctx.get( 'preview_random' )
    if start is None and random_slice is not False and frames / fps > limit:
        # A missing setting cannot establish a fixed start. Shorter clips
        # have only one possible start even with randomness.
        return None, limit
    offset, unlimited = bu_video.resolve_preview_slice( fps, frames, True, limit, start )
    return offset, None if unlimited else limit


def _video_window( facts, ctx ):
    """Return the duration and cache suffix without drawing a random preview."""
    import betautils_video as bu_video
    if not ctx['preview']:
        return facts['duration'], ''
    fps = facts['fps']
    frames = _preview_frames( facts )
    duration = frames / fps
    offset, bound = _scan_window( facts, ctx )
    window_seconds = bu_estimate.window_seconds( duration, bound is not None, bound )
    if offset is None:
        return window_seconds, None
    suffix = bu_video.preview_suffix_for_slice( fps, frames, True, bound, offset, bound is None )
    return window_seconds, suffix


def cache_state( digest, facts, ctx ):
    """Look up a known cadence for a full video or fixed preview."""
    return _video_cache_state( digest, _video_window( facts, ctx )[1], ctx, ctx['sample_fps'] )


def _video_cache_state( digest, suffix, ctx, sample_fps ):
    if digest is None or suffix is None or not sample_fps:
        return bu_estimate.FRESH
    import betautils_cache_paths as bu_cache
    import betautils_hash as bu_hash
    keys = ( ctx['video_detection_keys'][sample_fps] if 'video_detection_keys' in ctx
             else ctx.get( 'detection_keys', {} ) )
    paths = [ bu_cache.box_hash_path_for( digest, size, sample_fps, ctx['min_prob'], ctx['backend'],
                                          suffix, keys.get( size ) )
              for size in ctx['sizes'] ]
    if paths and all( os.path.exists( path ) for path in paths ):
        return bu_estimate.CACHED
    if any( os.path.exists( path ) or bu_hash.has_checkpoint( path ) for path in paths ):
        return bu_estimate.PARTIAL
    return bu_estimate.FRESH


def _declared_profile( path, digest, ctx, types ):
    """Use the same saved decision for detection cost and render history."""
    import betautils_catalog_types as bu_types

    rules = ctx.get( 'profile_rules' )
    if rules is None:
        return None
    declared = ( types.declared( path, digest, rules=rules ) if types is not None
                 else bu_types.declared_for( path, rules=rules ) )
    return declared[0] if declared is not None else None


def _sample_rate( path, digest, facts, duration, suffix, ctx, types ):
    """Cadence for an exact window, or the highest possible rate if it still needs a scan."""
    declared = _declared_profile( path, digest, ctx, types )
    return _rate_for_profile( declared, digest, facts, duration, suffix, ctx )


def _rate_for_profile( declared, digest, facts, duration, suffix, ctx ):
    import betautils_detector as bu_detector

    rules = ctx.get( 'profile_rules' )
    if rules is None:
        return ctx['sample_fps'], True
    if declared is not None:
        return rules.sample_fps( declared ), True
    if not ctx['scan_enabled']:
        return rules.sample_fps( rules.measured( None )[0] ), True
    rates = rules.automatic_rates()
    if len( rates ) == 1:
        return max( rates ), True

    if digest is not None and suffix is not None:
        import betautils_cache_paths as bu_cache
        import betautils_video as bu_video

        offset, bound = _scan_window( facts, ctx )
        scan_path = bu_cache.shot_cut_path_for( digest, rules.base_fps, ctx['scan_threshold'], suffix, bound,
                                              preview_offset_seconds=offset )
        cuts = bu_video.read_shot_cut_cache( scan_path )
        if cuts is not None:
            signals = bu_detector.structure_signals( cuts, duration )
            profile, _ = rules.measured( signals.cuts_per_min, signals.short_shot_fraction )
            return rules.sample_fps( profile ), True
    return max( rates ), False


def photo_cache_state( pixel_hash, ctx ):
    """Whether a photo's detections at every size are on disk already."""
    if pixel_hash is None:
        return bu_estimate.FRESH
    import betautils_cache_paths as bu_cache
    keys = ctx.get( 'detection_keys', {} )
    paths = [ bu_cache.pic_hash_path_for( pixel_hash, size, ctx['min_prob'], ctx['backend'], keys.get( size ) )
              for size in ctx['sizes'] ]
    if paths and all( os.path.exists( path ) for path in paths ):
        return bu_estimate.CACHED
    if any( os.path.exists( path ) for path in paths ):
        return bu_estimate.PARTIAL
    return bu_estimate.FRESH


def read_photo( path ):
    """( pixel hash, width, height ) of a photo the catalog has not decoded, or None."""
    import betautils_catalog_scan as bu_scan
    try:
        return bu_scan.default_photo_reader( path )
    except Exception:   # an unreadable photo has no estimate, never a failed command
        return None


def _photo_row( path, ctx, measured, photo_of ):
    facts = photo_of( path ) or read_photo( path )
    if not facts or not facts[1] or not facts[2]:
        return None, None
    detect_cache = photo_cache_state( facts[0], ctx )
    work = bu_estimate.photo_work( facts[1], facts[2], len( ctx['sizes'] ), detect_cache )
    return bu_estimate.file_seconds( work, measured ), detect_cache


def answer( files, ctx, timings, hash_of, censor_seen, probe=None, probed=None, photo_of=None, *, types=None,
            probe_plan=None ):
    """
    job.estimate's result, from a settings context and the history's
    timings. probed: rates a probe measured for this context, used only
    where the history has none. photo_of( path ): the catalog's
    ( pixel hash, width, height ) for a photo, or None to decode it here.
    """
    import betautils_catalog_index as bu_index
    photo_of = photo_of or ( lambda path: None )
    measured = bu_estimate.rates( timings, ctx['identity'] )
    from_probe = False
    for rate in ( 'detect', 'render' ):
        if measured[rate] is None and probed and probed.get( rate ):
            measured[rate] = probed[rate]
            from_probe = True
    photo_measured = bu_estimate.photo_rates( timings, ctx['identity'] )
    for rate in ( 'detect', 'render' ):
        if photo_measured[rate] is None and measured[rate] is not None:
            photo_measured[rate] = measured[rate]   # the probe's, as a video's would be
    kinds = set()
    look_keys = set()
    if measured['detect_runs'] or measured['render_runs']:
        basis = 'history'
    else:
        basis = 'probe' if from_probe else 'none'
    rows = []
    total = 0.0
    known = True
    for path in files:
        if bu_index.is_photo_name( os.path.basename( path ) ):
            kinds.add( bu_index.PHOTO )
            seconds, detect_cache = _photo_row( path, ctx, photo_measured, photo_of )
            if probe_plan is not None and detect_cache is not None:
                _need_rates( probe_plan, photo_measured, detect_cache )
            rows.append( { 'seconds': round( seconds, 1 ) if seconds is not None else None,
                           'detect_cache': detect_cache } )
            if seconds is None:
                known = False
            else:
                total += seconds
            continue
        kinds.add( bu_index.VIDEO )
        digest = hash_of( path )
        declared = _declared_profile( path, digest, ctx, types )
        look_keys.add( ctx['video_censor_keys'][declared] if 'video_censor_keys' in ctx else ctx['censor_key'] )
        facts = stream_facts( path, probe )
        if facts is None:
            rows.append( { 'seconds': None, 'detect_cache': None } )
            known = False
            continue
        duration, suffix = _video_window( facts, ctx )
        sample_fps, exact = _rate_for_profile( declared, digest, facts, duration, suffix, ctx )
        detect_cache = _video_cache_state( digest, suffix, ctx, sample_fps ) if exact else bu_estimate.FRESH
        if probe_plan is not None:
            probe_plan['videos'][path] = ( sample_fps, digest )
            _need_rates( probe_plan, measured, detect_cache )
        work = { 'seconds': duration,
                 'fps': facts['fps'], 'width': facts['width'], 'height': facts['height'],
                 'sample_fps': sample_fps or 0, 'sizes': len( ctx['sizes'] ), 'detect_cache': detect_cache }
        seconds = bu_estimate.file_seconds( work, measured )
        rows.append( { 'seconds': round( seconds, 1 ) if seconds is not None else None,
                       'detect_cache': detect_cache } )
        if seconds is None:
            known = False
        else:
            total += seconds
    if bu_index.PHOTO in kinds:
        look_keys.add( ctx.get( 'photo_censor_key', ctx['censor_key'] ) )
    return {
        'files': rows,
        'seconds': round( total, 1 ) if known else None,
        'basis': basis,
        'runs': { 'detect': measured['detect_runs'], 'render': measured['render_runs'] },
        'look_seen': all( censor_seen( key ) for key in look_keys ),
        'probing': False,
        'missing': [ rate for rate in ( 'detect', 'render' )
                     if ( bu_index.VIDEO in kinds and measured[rate] is None )
                     or ( bu_index.PHOTO in kinds and photo_measured[rate] is None ) ],
    }


def _need_rates( plan, measured, detect_cache ):
    if measured['render'] is None:
        plan['missing'].add( 'render' )
    if measured['detect'] is None and detect_cache != bu_estimate.CACHED:
        plan['missing'].add( 'detect' )


# --- the probe -------------------------------------------------------------------

PROBED = {}           # identity key -> { detect, render }, measured this session
_TRIED = set()        # ( identity key, path, content hash, rate ) a probe has been tried on
_PROBE_LOCK = threading.Lock()


def _key( ctx ):
    import json
    return json.dumps( ( ctx['identity'], ctx.get( 'probe_fingerprint' ) ), sort_keys=True )


def probed_for( ctx ):
    with _PROBE_LOCK:
        return PROBED.get( _key( ctx ) )


def maybe_probe( server, jobs, files, ctx, hash_of, result, measure=None, *, plan=None, settings=None ):
    """
    Start a probe when the estimate lacks a rate no probe has given yet
    for these settings, the queue is idle and no command-line run holds
    the library. The first file not tried yet is measured. Sets
    result['probing']. job.probed { ok } says when it has ended; asking
    again then gives the measured estimate.

    A prepared plan limits the candidates to readable videos and supplies
    their cadences, hashes and missing rates. Settings carry the same
    evaluated config into the child, including any request overrides.
    """
    if jobs.probing:
        result['probing'] = True
        return
    if result['seconds'] is not None:
        return
    missing = plan['missing'] if plan is not None else result['missing']
    if not missing:
        return
    import betautils_catalog_index as bu_index

    # Photo estimates can borrow a video's timings, but only videos are measured.
    videos = [ path for path in files if not bu_index.is_photo_name( os.path.basename( path ) ) ]
    if not videos:
        return
    key = _key( ctx )
    with _PROBE_LOCK:
        remaining = set( missing ) - PROBED.get( key, {} ).keys()
        if not remaining:
            return
        for path in videos:
            if plan is not None:
                if path not in plan['videos']:
                    continue
                sample_fps, digest = plan['videos'][path]
            else:
                sample_fps, digest = ctx['sample_fps'], hash_of( path )
            needed = tuple( rate for rate in sorted( remaining ) if ( key, path, digest, rate ) not in _TRIED )
            if needed:
                break
        else:
            return
    import betautils_runlock as bu_runlock
    if bu_runlock.library_held():
        return
    if settings is None:
        with bu_serve_config.config_access( server ):
            if jobs.busy:
                return
            store = bu_serve_config.store()
            evaluation = store.evaluate( store.text() )
            if not evaluation.ok:
                return
            settings = evaluation.values
    import betautils_estimate_probe as bu_probe
    measure = measure or bu_probe.measure_in_child
    cancel = threading.Event()
    measured = False

    def work( _session ):
        nonlocal measured
        with _PROBE_LOCK:
            _TRIED.update( ( key, path, digest, rate ) for rate in needed )
        rates = measure( path, digest, dict( ctx, sample_fps=sample_fps ), settings, needed, server._logger, cancel )
        rates = { rate: rates[rate] for rate in needed if rates.get( rate ) }
        if rates and not cancel.is_set():
            with _PROBE_LOCK:
                PROBED[key] = dict( PROBED.get( key, {} ), **rates )
            measured = True
            server._logger.info( "estimate probe: detect %s sampled frames/s, render %s pixel-frames/s"%(
                rates.get( 'detect' ), rates.get( 'render' ) ) )

    def done( ok ):
        server.send_event( 'job.probed', { 'ok': ok and measured } )

    # The child owns its model. Loading the queue's live model here would
    # measure the saved selection when the request supplied a draft one.
    result['probing'] = jobs.start_probe( work, done, load_session=lambda: None, cancel=cancel )


def _catalog_digest( catalog, path ):
    """The catalog hash is usable only while the file still matches that observation."""
    import betautils_catalog_index as bu_index

    rows = catalog.store.read( 'SELECT hash, size, mtime_ns, dev, ino FROM locations WHERE path = ?',
                               ( bu_index.norm( path ), ) )
    if rows:
        try:
            if bu_index._row_stat( rows[0] ) == bu_index.Stat.of( os.stat( path ) ):
                return rows[0]['hash']
        except OSError:
            pass
    return None


def job_estimate( server, data ):
    """
    data: { files: [ absolute path ], overrides?: { dotted path: value } }
    result: { files: [ { seconds, detect_cache } ], seconds, basis, runs, look_seen }
    """
    import betautils_serve_catalog as bu_serve_catalog
    import betautils_serve_job as bu_serve_job
    files = checked_files( data )
    overrides = bu_serve_config._overrides( data )
    jobs = bu_serve_job.queue_for( server )
    with bu_serve_config.config_access( server ):
        busy_context = jobs.estimate_context_if_busy()
        if busy_context is not None:
            ctx = _with_preview_overrides( busy_context, overrides )
        else:
            store = bu_serve_config.store()
            evaluation = store.evaluate( store.text(), overrides )
            if not evaluation.ok:
                raise bu_serve_config._invalid( evaluation.errors )
            with store.evaluation_applied( evaluation ):
                ctx = context()

    catalog = bu_serve_catalog._open_quietly( server )
    types = None
    if catalog is None:
        timings, hash_of, censor_seen = [], ( lambda path: None ), ( lambda key: False )
        photo_of = None
    else:
        timings = bu_estimate.comparable_rows( catalog.store )
        types = catalog.run_types()

        def hash_of( path ):
            return _catalog_digest( catalog, path )

        def photo_of( path ):
            return catalog.index.photo_facts_at( path ) if hash_of( path ) is not None else None

        def censor_seen( key ):
            return bool( key ) and bool( catalog.store.read( 'SELECT 1 FROM runs WHERE censor_key = ? LIMIT 1',
                                                             ( key, ) ) )
    plan = { 'videos': {}, 'missing': set() }
    result = answer( files, ctx, timings, hash_of, censor_seen, probed=probed_for( ctx ), photo_of=photo_of,
                     types=types, probe_plan=plan if busy_context is None else None )
    if busy_context is None:
        maybe_probe( server, jobs, files, ctx, hash_of, result, plan=plan, settings=evaluation.values )
    else:
        result['probing'] = jobs.probing
    return result


HANDLERS = {
    'job.estimate': job_estimate,
}
