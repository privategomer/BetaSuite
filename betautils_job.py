"""
betautils_job.py - a job: a list of files run through the pipeline one
after another, with per-job setting overrides, a state, and events.

betatv.py runs everything in the input folder as one job; the engine's
job commands (betautils_serve_job) run the files a client chose. Both go
through Runner, so the command line and the app cannot drift apart.

    Job            the files, the overrides, the state and the counts
    Runner.run()   run a job from its next file until it ends or pauses
    FileReporter   what the pipeline tells the job about one file

STATES
    queued -> running -> completed | cancelled | stopped
    running <-> paused
    queued, paused -> cancelled | stopped

    'stopped' carries a code: disk.full, config.invalid,
    model.load_failed, engine.stopping, engine.internal. TRANSITIONS is
    the whole table; set_state refuses anything else.

PAUSE, CANCEL AND THE CHECKPOINTS
    Both stop at the pipeline's next safe point (betautils_signals.check),
    the same one Ctrl-C uses. Detection has written its checkpoint and
    finished render chunks are on disk, so a paused file restarts from
    them when the job is resumed. Cancel then removes the file's partial
    outputs (render chunks, intermediate, temps); detection caches and
    checkpoints are cache, not output, and stay for a later run.

EVENTS
    emit( name, data ) gets every event; None (the command line) means
    none are built. Names and shapes are in protocol/v1/events/:
    job.state, job.file, job.progress, job.decision, job.error. A file's
    events come between its job.file 'started' and its outcome; a job's
    last event is its job.state for a final state, or 'paused'.
"""

import collections
import contextlib
import os
import shutil

import betaconfig

import betautils_cache_paths as bu_cache
import betautils_hash as bu_hash
import betautils_log as bu_log
import betautils_reverse as bu_reverse
import betautils_signals as bu_signals

QUEUED = 'queued'
RUNNING = 'running'
PAUSED = 'paused'
COMPLETED = 'completed'
CANCELLED = 'cancelled'
STOPPED = 'stopped'

STATES = ( QUEUED, RUNNING, PAUSED, COMPLETED, CANCELLED, STOPPED )
FINAL = frozenset( ( COMPLETED, CANCELLED, STOPPED ) )

TRANSITIONS = {
    QUEUED: frozenset( ( RUNNING, CANCELLED, STOPPED ) ),
    RUNNING: frozenset( ( PAUSED, COMPLETED, CANCELLED, STOPPED ) ),
    PAUSED: frozenset( ( RUNNING, CANCELLED, STOPPED ) ),
    COMPLETED: frozenset(),
    CANCELLED: frozenset(),
    STOPPED: frozenset(),
}

# A file's outcomes, as process_one_video returns them and job.file reports them.
OUTCOMES = ( 'processed', 'skipped', 'failed' )

# The stage a ProgressReporter label names: 'detect 640' is detect at size 640.
_STAGES = { 'detect': 'detect', 'persons': 'persons', 'render': 'render' }


JobFile = collections.namedtuple( 'JobFile', 'path censored_folder' )


class BadTransition( Exception ):
    """A state change TRANSITIONS does not allow."""

    def __init__( self, current, wanted ):
        super().__init__( "%s -> %s"%( current, wanted ) )
        self.current = current
        self.wanted = wanted


class JobStopped( Exception ):
    """Raised inside a run to stop the job with a code and params."""

    def __init__( self, code, params=None ):
        super().__init__( code )
        self.code = code
        self.params = dict( params or {} )


class Job:
    """
    Args:
        job_id: The job's id, a string.
        files: JobFile entries, in the order they run.
        overrides: { path tuple: value } set over the config while the
            job runs, for this job only.
    """

    def __init__( self, job_id, files, overrides=None ):
        self.id = job_id
        self.files = list( files )
        self.overrides = dict( overrides or {} )
        self.state = QUEUED
        self.next_index = 0
        self.counts = { outcome: 0 for outcome in OUTCOMES }
        self.code = None
        self.params = {}
        self.current = None        # the FileReporter of the file in progress or paused
        self.pause_requested = False
        self.resume_requested = False

    def counts_data( self ):
        data = { 'total': len( self.files ) }
        data.update( self.counts )
        return data

    def remaining_paths( self ):
        return [ entry.path for entry in self.files[self.next_index:] ]


def can_change( current, wanted ):
    return wanted in TRANSITIONS.get( current, () )


def output_folder_for( path ):
    """
    Where a chosen file's output goes: its folder's mirror under the
    output folder when it sits under the input folder, as the command
    line has always done, else the output folder itself. A photo uses the
    picture folders (betautils_photo.output_folder_for).
    """
    import betaconst
    import betautils_photo as bu_photo
    if bu_photo.is_photo_name( path ):
        return bu_photo.output_folder_for( path )
    root = os.path.abspath( betaconst.video_path_uncensored )
    folder = os.path.dirname( os.path.abspath( path ) )
    try:
        relative = os.path.relpath( folder, root )
    except ValueError:
        # Windows: the file is on another drive than the input folder.
        return betaconst.video_path_censored
    if relative == os.curdir:
        return betaconst.video_path_censored
    if relative.split( os.sep )[0] == os.pardir or os.path.isabs( relative ):
        return betaconst.video_path_censored
    return os.path.join( betaconst.video_path_censored, relative )


# --- What the pipeline reports about one file ---------------------------------

class NullReporter:
    """The reporter process_one_video uses when nobody is listening."""

    stage = 'prepare'
    paths = None
    # The betautils_run_record.RunRecorder this file's record goes to;
    # None means the stats and failure logs only.
    recorder = None
    # The betautils_catalog_types.RunTypes that knows the library's pins
    # and folder rules; None means the engine's own ladder alone.
    types = None
    job_id = None

    def decision( self, code, **params ):
        pass

    def error( self, code, **params ):
        pass

    def output_paths( self, paths ):
        pass


NULL_REPORTER = NullReporter()


def report_reverse_result( reporter, logger, fname, stats ):
    """Publish only measurements from a successfully completed reverse render."""
    count = stats.get( 'reverse_trigger_intervals' )
    if count is None:
        return
    policy = bu_reverse.settings()['empty_frame']
    if reporter is not NULL_REPORTER:
        reporter.reverse = { 'trigger_intervals': count, 'empty_frame': policy }
    if count == 0:
        effect = ( "The reverse.empty_frame setting (obscure) kept the whole-picture effect on."
                   if policy == 'obscure'
                   else "The whole-picture effect stayed off. Individual censors still apply." )
        logger.info( "reverse: 0 qualifying trigger intervals for %s. %s", fname, effect )
    else:
        logger.info( "reverse: %d qualifying trigger interval(s) for %s", count, fname )


class FileReporter( NullReporter ):
    """One file of a job: turns what the pipeline reports into events."""

    def __init__( self, emit, job_id, index, recorder=None, types=None ):
        self._emit = emit
        self.job_id = job_id
        self.index = index
        self.recorder = recorder
        self.types = types
        self.stage = 'prepare'
        self.paths = None
        self.reverse = None

    def decision( self, code, **params ):
        if self._emit is not None:
            self._emit( 'job.decision', { 'job': self.job_id, 'file': self.index,
                                          'code': code, 'params': params } )

    def error( self, code, **params ):
        if self._emit is not None:
            self._emit( 'job.error', { 'job': self.job_id, 'file': self.index,
                                       'code': code, 'params': params } )

    def output_paths( self, paths ):
        self.paths = paths

    def progress( self, label, done, total, rate ):
        """A ProgressReporter's counts (bu_log.set_progress_sink)."""
        parts = str( label ).split()
        stage = _STAGES.get( parts[0] if parts else '' )
        if stage is None:
            return
        self.stage = stage
        if self._emit is None:
            return
        data = { 'job': self.job_id, 'file': self.index, 'stage': stage,
                 'done': int( done ), 'total': int( total ) if total is not None else None,
                 'rate': round( float( rate ), 2 ) }
        if stage == 'detect' and len( parts ) > 1 and parts[1].isdigit():
            data['size'] = int( parts[1] )
        self._emit( 'job.progress', data )


def remove_partial_outputs( reporter, logger ):
    """Delete what an unfinished render of the reporter's file left. Returns how many."""
    if reporter is None or not reporter.paths:
        return 0
    removed = 0
    for path in bu_cache.partial_outputs( reporter.paths['final'] ):
        try:
            os.remove( path )
            removed += 1
        except OSError as err:
            logger.warning( "could not remove partial output %s: %s"%( path, err ) )
    if removed:
        logger.info( "removed %d partial output file(s) of %s"%(
            removed, os.path.basename( reporter.paths['final'] ) ) )
    return removed


def free_bytes( folder ):
    try:
        return shutil.disk_usage( folder ).free
    except OSError:
        return None


# --- The runner -----------------------------------------------------------------

class Runner:
    """
    Runs jobs through the pipeline.

    Args:
        logger: The shared logger.
        emit: emit( name, data ) for events, or None.
        state_lock: Optional lock shared with the queue's command handlers.
        pipeline: The module with the per-file pipeline (betatv). Looked
            up at call time, so a patched function is the one that runs.
        load_session: Callable returning the detector session; default
            the selected backend's get_session(). It may raise JobStopped.
        recorder: The betautils_run_record.RunRecorder each file's record
            goes to; None for the stats and failure logs only.
        types: The betautils_catalog_types.RunTypes with the library's
            pins and folder rules; None for the engine's ladder alone.
        governor: The betautils_governor_run.Runtime that paces the job
            while it runs; None runs at full speed always.
    """

    def __init__( self, logger, emit=None, pipeline=None, load_session=None, recorder=None, types=None,
                  governor=None, state_lock=None ):
        if pipeline is None:
            import betatv as pipeline
        self.logger = logger
        self.pipeline = pipeline
        self._emit = emit
        self._state_lock = state_lock if state_lock is not None else contextlib.nullcontext()
        self._load_session = load_session
        self.recorder = recorder
        self.types = types
        self.governor = governor

    # --- state and events ---

    def send( self, name, data ):
        if self._emit is not None:
            self._emit( name, data )

    def set_state( self, job, state, code=None, params=None ):
        """Change the job's state and report it. Raises BadTransition."""
        with self._state_lock:
            if not can_change( job.state, state ):
                raise BadTransition( job.state, state )
            job.state = state
            job.code = code
            job.params = dict( params or {} )
            data = { 'job': job.id, 'state': state, 'counts': job.counts_data() }
            if code is not None:
                data['code'] = code
                data['params'] = job.params
            self.send( 'job.state', data )

    def stop( self, job, code, params=None, file_index=None ):
        """End a job as 'stopped' with a code: a job.error, then the state."""
        error = { 'job': job.id, 'code': code, 'params': dict( params or {} ) }
        if file_index is not None:
            error['file'] = file_index
        self.send( 'job.error', error )
        self.set_state( job, STOPPED, code, params )

    def cancel_idle( self, job ):
        """Cancel a job that is queued or paused: nothing is running to stop."""
        if job.state == PAUSED:
            remove_partial_outputs( job.current, self.logger )
        self.set_state( job, CANCELLED )
        job.current = None

    # --- running ---

    def run( self, job, *, settings=None ):
        """
        Run a job from its next file until it ends or is paused.

        settings: Optional context installing the already validated settings,
            including job overrides. The CLI uses its existing live config.

        Returns:
            The job's state: completed, paused, cancelled or stopped.

        Raises:
            betautils_signals.Interrupted: Ctrl-C (reason 'interrupt'),
                after the job's own clean-up; the command line exits 130.
            Anything else the pipeline raises outside a file's own
                handling (a model that will not load, say), as the
                command line always has.
        """
        self.set_state( job, RUNNING )
        try:
            if settings is None and job.overrides:
                import betautils_config_store as bu_store
                settings = bu_store.overrides_applied( job.overrides )
            # Restore settings before publishing a pause or final state.
            # The queue can apply other changes as soon as that state arrives.
            with settings if settings is not None else contextlib.nullcontext():
                self._governed_files( job )
        except JobStopped as stop:
            self.stop( job, stop.code, stop.params,
                       job.current.index if job.current is not None and stop.code == 'disk.full' else None )
        except bu_signals.Interrupted as stop:
            if stop.reason == bu_signals.INTERRUPT:
                raise
            # One step: a cancel or shutdown asked for while this pause is
            # handled wins instead of being cleared unseen.
            reason = bu_signals.take( stop.reason )
            if reason == bu_signals.INTERRUPT:
                raise
            if reason == bu_signals.PAUSE:
                self.logger.info( "job %s paused at file %d of %d"%(
                    job.id, job.next_index + 1, len( job.files ) ) )
                self.set_state( job, PAUSED )
            elif reason == bu_signals.CANCEL:
                remove_partial_outputs( job.current, self.logger )
                job.current = None
                self.logger.info( "job %s cancelled"%( job.id, ) )
                self.set_state( job, CANCELLED )
            else:
                self.logger.info( "job %s stopped: the engine is stopping"%( job.id, ) )
                self.set_state( job, STOPPED, 'engine.stopping' )
        else:
            job.current = None
            self.set_state( job, COMPLETED )
        return job.state

    def _governed_files( self, job ):
        """_run_files with the governor attached, reading the settings the job runs with."""
        import betautils_governor_run as bu_gov_run
        with bu_gov_run.attached( self.governor, betaconfig ):
            self._run_files( job )

    def _fetch_person_model( self, job ):
        """
        Reverse mode's person model, fetched before the first file when
        person windows are on and the hosted model is not there yet
        (betautils_person.model_to_fetch). A pause or cancel stops the
        download, which the next run resumes; a download that fails stops
        the job with its models code (model.download_failed, ...).
        """
        import time
        import betautils_models as bu_models
        import betautils_person as bu_person
        row = bu_person.model_to_fetch()
        if row is None:
            return
        index = job.next_index
        self.send( 'job.decision', { 'job': job.id, 'file': index, 'code': 'person_model.fetch',
                                     'params': { 'model': row['id'], 'bytes': row['size'] } } )
        started = time.monotonic()

        def progress( done, total ):
            elapsed = max( 1e-6, time.monotonic() - started )
            self.send( 'job.progress', { 'job': job.id, 'file': index, 'stage': 'download',
                                         'done': int( done ), 'total': int( total ),
                                         'rate': round( done / elapsed, 2 ) } )
        try:
            bu_person.fetch_model( row, self.logger, progress if self._emit is not None else None,
                                   should_stop=bu_signals.interrupted )
        except bu_models.Stopped:
            bu_signals.check()
            raise
        except bu_models.ModelError as err:
            self.logger.warning( "person windows: the person model could not be fetched (%s)"%( err.code, ) )
            raise JobStopped( err.code, err.params )

    def _session( self ):
        if self._load_session is not None:
            return self._load_session()
        return self.pipeline.bu_detector.get_detector().get_session()

    def _run_files( self, job ):
        import betautils_photo as bu_photo
        pipeline = self.pipeline
        logger = self.logger
        pipeline._log_run_banner( logger )

        preview_mode_enabled = betaconfig.preview_mode_enabled
        preview_max_seconds = betaconfig.preview_max_seconds
        active_encode_preset = pipeline._resolve_active_encode_preset()

        run_marker = bu_log.RunMarker(
            bu_log.run_marker_path_for( bu_log.configured_stats_path() ),
            logger, boot_id=bu_log.current_boot_id() )
        run_marker.report_previous()
        run_marker.start()
        # Room for the failure record and the log if the disk fills.
        bu_log.ensure_reserve()
        try:
            # Inside the try, so a model that fails to load (or a stop
            # while it loads) still removes the run marker on the way out.
            bu_signals.check()    # a stop asked for before the model loads
            session = self._session()
            self._fetch_person_model( job )
            total = len( job.files )
            for index in range( job.next_index, total ):
                bu_signals.check()
                entry = job.files[index]
                folder, fname = os.path.split( entry.path )
                os.makedirs( entry.censored_folder, exist_ok=True )
                run_marker.now_processing( fname, preview_mode_enabled )
                reporter = FileReporter( self._emit, job.id, index, self.recorder, self.types )
                job.current = reporter
                self.send( 'job.file', { 'job': job.id, 'file': index, 'state': 'started' } )
                previous_sink = bu_log.set_progress_sink(
                    reporter.progress if self._emit is not None else None )
                governor = self.governor
                if governor is not None:
                    governor.start_file()
                try:
                    if bu_photo.is_photo_name( fname ):
                        # A photo has no preview slice and no encode: the
                        # whole photo is censored either way.
                        outcome = bu_photo.process_one_photo(
                            folder, fname, entry.censored_folder, index, total, session, logger,
                            reporter=reporter )
                    else:
                        outcome = pipeline.process_one_video(
                            folder, fname, entry.censored_folder, index, total, session,
                            preview_mode_enabled, preview_max_seconds, active_encode_preset,
                            logger, reporter=reporter )
                finally:
                    bu_log.set_progress_sink( previous_sink )
                    if governor is not None:
                        governor.end_file()
                if outcome == 'out_of_space':
                    job.counts['failed'] += 1
                    self.send( 'job.file', { 'job': job.id, 'file': index, 'state': 'failed' } )
                    self._disk_full( entry.censored_folder )
                job.counts[outcome] += 1
                data = { 'job': job.id, 'file': index, 'state': outcome }
                # A file skipped because its output is already there names
                # that output too: it is this job's result as much as a new one.
                # Paths are only set once the output name is known, so a
                # skip before that (not a video, unreadable) names none.
                if outcome in ( 'processed', 'skipped' ) and reporter.paths:
                    data['output'] = reporter.paths['final']
                if outcome == 'processed' and reporter.reverse is not None:
                    data['reverse'] = reporter.reverse
                self.send( 'job.file', data )
                job.next_index = index + 1
                job.current = None
        finally:
            bu_hash.flush_file_hash_memo()
            # Every ending this process can still act on removes the marker,
            # so one left behind means the run died without a chance to log.
            run_marker.finish()

    def _disk_full( self, folder ):
        # Stopping is the resumable choice: finished outputs are skipped
        # next time, the file that failed is rebuilt, and detections
        # already cached are not run again.
        note = self.pipeline._free_space_note( folder )
        self.logger.error( "stopping the run: a disk is full%s. Free some space and run again; finished "
                           "files are skipped and the one that failed is rebuilt."%(
                               " (%s)"%( note, ) if note else "" ) )
        raise JobStopped( 'disk.full', { 'free_bytes': free_bytes( folder ) } )
