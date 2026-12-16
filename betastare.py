"""
betastare.py - Entry point for censoring still images.

Censors every photo under betaconst.picture_path_uncensored into the
mirrored folder under betaconst.picture_path_censored, as one job through
betautils_job, the same path the app's jobs take. Each photo goes through
betautils_photo.process_one_photo. A photo whose output already exists is
skipped: the output name carries the image's content hash and the
detection and censor keys, so an existing output is exactly the one this
run would write. Each run is kept in the library catalog's history.

    main()
      -> _parse_cli_args_and_validate_config()   CLI args, config checks
      -> job_files()                             every photo, in order
      -> betautils_job.Runner.run()              one file at a time
          -> betautils_photo.process_one_photo()
"""

import os

import betaconfig
import betaconst
import betautils_cli as bu_cli
import betautils_config as bu_config
import betautils_detector as bu_detector
import betautils_job as bu_job
import betautils_log as bu_log
import betautils_photo as bu_photo
import betautils_reverse as bu_reverse
import betautils_run_record as bu_run_record
import betautils_runlock as bu_runlock
import betautils_signals as bu_signals


# ---------------------------------------------------------------------------
# Startup
# ---------------------------------------------------------------------------

def _parse_cli_args_and_validate_config():
    """
    Parse CLI flags, apply them over betaconfig, and validate.

    Fail-fast: a wrong configuration, or one with nothing to censor,
    exits here before any model is loaded.

    Side effects:
        Mutates betaconfig with the CLI overrides; may SystemExit on a
        bad config or when nothing is chosen to render.
    """
    parser = bu_cli.build_arg_parser( "BetaStare: censor photos",
                                      include_preview=False, include_logging=False )
    args = parser.parse_args()
    bu_cli.ensure_censor_selection( args )
    bu_cli.apply_cli_overrides( betaconfig, args )

    logger = bu_log.get_logger()
    bu_log.prepare_stats( logger )
    bu_log.log_data_layout( logger )
    logger.info( "pictures: put them in %s; results go to %s"%(
        betaconst.picture_path_uncensored, betaconst.picture_path_censored ) )

    bu_config.validate_config()
    bu_config.exit_if_nothing_to_render( bu_log.get_logger() )


# ---------------------------------------------------------------------------
# Per file
# ---------------------------------------------------------------------------

def _process_one_file( root, fname, censored_folder, file_index, total_files, session, logger ):
    """
    Censor one file into censored_folder (betautils_photo.process_one_photo).

    Args:
        file_index: 1-based, for the N/total progress lines.
    """
    return bu_photo.process_one_photo( root, fname, censored_folder, file_index - 1, total_files, session,
                                       logger )


def job_files( logger ):
    """
    Every photo under betaconst.picture_path_uncensored, in run order, as
    betautils_job.JobFile( path, output folder ). The output tree mirrors
    the input. A file that is not a photo by its name is left out.
    """
    files = []
    for root, _dirs, names in os.walk( betaconst.picture_path_uncensored ):
        output_folder = root.replace( betaconst.picture_path_uncensored,
                                      betaconst.picture_path_censored, 1 )
        os.makedirs( output_folder, exist_ok=True )
        logger.info( "scanning %s (%d file(s))"%( root, len( names ) ) )
        for name in sorted( names ):
            if bu_photo.is_photo_name( name ):
                files.append( bu_job.JobFile( os.path.join( root, name ), output_folder ) )
            else:
                logger.debug( "skipping (not a photo by its name): %s"%( name, ) )
    return files


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    """
    Censor everything in betaconst.picture_path_uncensored, as one job
    (betautils_job), the same path the engine's job.submit takes.

    Returns:
        A process exit code: 0 for a clean finish, 1 for a run stopped by
        a full disk, bu_runlock.EXIT_LOCKED when another run holds the
        library's run lock, 130 for a user stop (the conventional 128 +
        SIGINT).
    """
    _parse_cli_args_and_validate_config()
    logger = bu_log.get_logger()

    try:
        run_lock = bu_runlock.acquire_library( 'betastare', logger=logger )
    except bu_runlock.RunLocked as locked:
        logger.error( locked.message() )
        return bu_runlock.EXIT_LOCKED

    bu_signals.install_handler( logger )

    exit_code = 0
    job = None
    catalog = None
    try:
        # Inside the try: a model that cannot be read here must not keep the lock.
        logger.info( "BetaStare starting: backend=%s picture_sizes=%s"%(
            bu_detector.selected_backend_name(), bu_detector.get_picture_sizes() ) )
        bu_config.log_suppression_rules( logger )
        if bu_reverse.enabled():
            logger.info( "REVERSE MODE: windows (uncensored) %s, censored %s, trigger labels %s, activating windows %s, activating censors %s"%(
                bu_reverse.window_labels(), bu_reverse.censor_labels(),
                sorted( bu_reverse.trigger_labels() ), sorted( bu_reverse.activating_window_labels() ),
                sorted( bu_reverse.activating_censor_labels() ) ) )
        # The library catalog keeps each photo's run in its history, as the
        # app's jobs do; a catalog that cannot be opened never stops the run.
        import betautils_catalog_history as bu_history
        import betautils_serve_perf as bu_serve_perf
        catalog = bu_history.CliHistory.open( logger )
        sinks = [ bu_run_record.StatsLogSink(), bu_run_record.FailureLogSink() ]
        if catalog is not None:
            sinks.append( catalog.sink )
        sinks.append( bu_serve_perf.sink() )
        recorder = bu_run_record.RunRecorder( sinks, program='betastare', logger=logger )
        job = bu_job.Job( 'cli', job_files( logger ) )
        state = bu_job.Runner( logger, recorder=recorder,
                               types=catalog.run_types() if catalog is not None else None ).run( job )
        if state == bu_job.STOPPED and job.code == 'disk.full':
            exit_code = 1
    except bu_signals.Interrupted:
        logger.warning( "run stopped by user" )
        exit_code = 130
    finally:
        # However the run ends, the lock goes back, so the next run does
        # not report it left behind.
        run_lock.release()
        if catalog is not None:
            catalog.close()
    return exit_code


if __name__ == '__main__':
    raise SystemExit( bu_runlock.run_profile_writer( main ) )
