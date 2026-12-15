"""
betautils_photo.py - censor one photo: the per-file pipeline for stills.

The photo sibling of betatv.process_one_video, with the same contract,
so the job runner (betautils_job.Runner) takes either: an outcome
('processed', 'skipped', 'failed' or 'out_of_space'), the reporter's
decisions and output paths, and one run record per file for the stats
log, the catalog's history and the performance index. betastare (the
command line) and the app's jobs both come through here, so the two
never censor a photo differently.

    process_one_photo()
      -> pixel_hash()               output names and detection caches
      -> output_paths()             the name carries the detection and
                                    censor keys, so an existing output is
                                    exactly this run's result
      -> raw_boxes_for_all_sizes()  detect at every picture size, each
                                    size cached per image
      -> bu_still.still_boxes()     looks resolved as a video's first
                                    frame would resolve them
      -> render()                   the normal render, or reverse mode's
                                    compositor

A photo's catalog identity is its file hash, as a video's is. Its output
names and detection caches keep the hash of the decoded pixels they have
always used. The catalog keeps both hashes (betautils_catalog_index).
"""

import hashlib
import os
import time

import cv2

import betaconfig
import betaconst
import betautils_cache_paths as bu_cache
import betautils_catalog_index as bu_index
import betautils_censor as bu_censor
import betautils_config as bu_config
import betautils_detector as bu_detector
import betautils_estimate as bu_estimate
import betautils_hash as bu_hash
import betautils_person as bu_person
import betautils_reverse as bu_reverse
import betautils_run_record as bu_run_record
import betautils_signals as bu_signals
import betautils_stickers as bu_stickers
import betautils_still as bu_still


KIND = 'photo'

# What the catalog, the job runner and the file pickers treat as a photo
# (the catalog owns the list). Every one is read by OpenCV's imread.
IMAGE_EXTENSIONS = bu_index.IMAGE_EXTENSIONS
is_photo_name = bu_index.is_photo_name


def pixel_hash( image ):
    """
    The last 16 hex characters of the decoded pixels' MD5. Photo output
    names and detection caches depend on this exact value. Hashed through
    the array's own buffer (imread gives a contiguous one): tobytes()
    would copy the whole decoded photo first, about 72 MB at 24 megapixels.
    """
    return hashlib.md5( memoryview( image ) ).hexdigest()[16:32]


def output_paths( censored_folder, stem, suffix, image_hash ):
    """Use the same keys for skip checks, the output name and the catalog record."""
    detection = bu_cache.detection_key()
    censor = bu_cache.photo_censor_key()
    final = bu_cache.picture_output_path( censored_folder, stem, suffix, image_hash,
                                          bu_detector.get_picture_sizes(), detection, censor,
                                          bu_cache.output_mode_marker() )
    return { 'final': final, 'detection_key': detection, 'censor_key': censor,
             'encode_key': None, 'pixel_hash': image_hash }


def output_path( censored_folder, stem, suffix, image_hash ):
    """Where one photo's censored copy goes."""
    return output_paths( censored_folder, stem, suffix, image_hash )['final']


def output_folder_for( path ):
    """
    Where a chosen photo's output goes: its folder's mirror under the
    censored pictures folder when it sits under the pictures input folder,
    as betastare has always done, else that folder itself.
    """
    root = os.path.abspath( betaconst.picture_path_uncensored )
    folder = os.path.dirname( os.path.abspath( path ) )
    try:
        relative = os.path.relpath( folder, root )
    except ValueError:
        # Windows: the file is on another drive than the input folder.
        return betaconst.picture_path_censored
    if relative == os.curdir or relative.split( os.sep )[0] == os.pardir or os.path.isabs( relative ):
        return betaconst.picture_path_censored
    return os.path.join( betaconst.picture_path_censored, relative )


def raw_boxes_for_size( image, size, session, image_hash ):
    """
    Raw detections for one image at one picture size, cached.

    Returns:
        ( raw_boxes, used_neural_net ): used_neural_net is False when the
        detections came from the cache.
    """
    global_min_prob = getattr( betaconfig, 'global_min_prob', betaconst.global_min_prob )
    backend_name = bu_detector.selected_backend_name()
    # The backend is part of the path so a switched backend is never
    # served another model's detections. This is the one shared path
    # builder; never a local copy of its formula.
    path = bu_cache.pic_hash_path_for( image_hash, size, global_min_prob, backend_name )
    if os.path.exists( path ):
        return bu_hash.read_json( path ), False

    raw_boxes = bu_detector.get_detector().raw_boxes_for_img( image, size, session, 0 )
    bu_hash.write_json( raw_boxes, path )
    return raw_boxes, True


def raw_boxes_for_all_sizes( image, session, image_hash, logger=None ):
    """
    Raw detections for one image at every picture size, in order.

    Returns:
        ( all_raw_boxes, fresh_sizes ): one list per size and the count
        that required inference. The last size alone can hide a partial hit.
    """
    all_raw_boxes = []
    fresh_sizes = 0
    for size in bu_detector.get_picture_sizes():
        raw_boxes, used_neural_net = raw_boxes_for_size( image, size, session, image_hash )
        fresh_sizes += int( used_neural_net )
        all_raw_boxes.append( raw_boxes )

    if betaconfig.debug_mode & 1 and logger is not None:
        logger.debug( "raw detections: %r"%( all_raw_boxes, ) )
    return all_raw_boxes, fresh_sizes


def render( image, all_raw_boxes, boxes, img_w, img_h, stats=None ):
    """Censor one image: reverse mode's compositor, or the normal render."""
    if not bu_reverse.enabled():
        return bu_censor.censor_img_for_boxes( image, boxes )

    flat = [ raw_box for raw_boxes in all_raw_boxes for raw_box in raw_boxes ]
    frame_alpha = bu_still.frame_alpha( flat, boxes, img_w, img_h, stats=stats )
    window_mask = None
    if frame_alpha > 0 and bu_reverse.person_windows_enabled():
        people = bu_person.persons_for_imgs( [ image ], [ 0.0 ] )
        window_mask = bu_person.window_mask_for_still( people, flat, img_w, img_h )
    return bu_censor.censor_img_reverse( image, boxes, frame_alpha,
                                         bu_reverse.settings()['frame_style'], window_mask )


def _write( path, image ):
    """Write the output through a temporary name, so an interrupted write never looks finished."""
    stem, suffix = os.path.splitext( path )
    partial = '%s.partial%s'%( stem, suffix )
    if not cv2.imwrite( partial, image ):
        raise OSError( "could not write %s"%( partial, ) )
    os.replace( partial, path )


@bu_stickers.snapshot_path_stickers
def process_one_photo( root, fname, censored_folder, file_index, total_files, session, logger,
                       reporter=None ):
    """
    Detect and censor one photo into censored_folder.

    One bad file never stops the run: any failure is logged and recorded,
    and the walk moves on. A deliberate stop (bu_signals.Interrupted)
    still propagates.

    Args:
        root: The folder holding the file.
        fname: The file's name.
        censored_folder: Where its output goes.
        file_index: 0-based index in the run, for the N/total progress lines.
        total_files: Files in the run.
        session: The detector session.
        logger: Where progress goes.
        reporter: A betautils_job.FileReporter, or None.

    Returns:
        'processed', 'skipped', 'failed', or 'out_of_space' for a failure
        because a disk filled.
    """
    import betautils_job as bu_job
    import betatv
    reporter = reporter or bu_job.NULL_REPORTER
    path = os.path.join( root, fname )
    number = file_index + 1
    recorder = reporter.recorder or bu_run_record.log_recorder( logger=logger )
    run = recorder.start( path, job=reporter.job_id )
    started_at = time.perf_counter()
    try:
        try:
            run.hash = bu_hash.md5_for_file( path, 16 )
        except OSError as err:
            logger.debug( "skipping %d/%d (%s): %s"%( number, total_files, err, fname ) )
            reporter.decision( 'source.unreadable', exception_type=type( err ).__name__ )
            recorder.record( run.end( 'skipped', 'source.unreadable' ) )
            return 'skipped'

        # Direct per-file calls also need the dispatch guard. Keep the
        # source hash so the catalog can show a refused run.
        reason = bu_config.nothing_to_render_reason()
        if reason:
            logger.warning( "failed %d/%d: %s: %s", number, total_files, reason, fname )
            run.stage = reporter.stage
            recorder.record( run.end( 'failed', 'job.nothing_to_render' ) )
            reporter.error( 'job.nothing_to_render' )
            return 'failed'

        stem, suffix = os.path.splitext( fname )
        image = cv2.imread( path )
        if image is None:
            logger.debug( "skipping %d/%d (not an image): %s"%( number, total_files, fname ) )
            reporter.decision( 'source.not_photo' )
            recorder.record( run.end( 'skipped', 'source.not_photo' ) )
            return 'skipped'

        img_h, img_w = image.shape[:2]
        image_hash = pixel_hash( image )
        paths = output_paths( censored_folder, stem, suffix, image_hash )
        out_path = paths['final']
        reporter.output_paths( paths )
        run.set_paths( paths )
        hashed_at = time.perf_counter()

        if os.path.exists( out_path ):
            logger.info( "skipping %d/%d (output exists): %s"%( number, total_files, fname ) )
            reporter.decision( 'output.present', output=out_path )
            recorder.record( run.end( 'skipped', 'output.present' ) )
            return 'skipped'

        all_raw_boxes, fresh_sizes = raw_boxes_for_all_sizes( image, session, image_hash, logger )
        detected_at = time.perf_counter()

        boxes = bu_still.still_boxes( all_raw_boxes, img_w, img_h )
        stats = {}
        image = render( image, all_raw_boxes, boxes, img_w, img_h, stats )
        rendered_at = time.perf_counter()

        _write( out_path, image )
        written_at = time.perf_counter()

        logger.info( "processed %d/%d (nn=%d) hash=%.3fs detect=%.3fs render=%.3fs write=%.3fs "
                     "total=%.3fs: %s"%(
            number, total_files, bool( fresh_sizes ),
            hashed_at - started_at, detected_at - hashed_at, rendered_at - detected_at,
            written_at - rendered_at, written_at - started_at, fname ) )
        sizes = bu_detector.get_picture_sizes()
        run.timing = timing_for( detected_at - hashed_at, written_at - detected_at, written_at - started_at,
                                 fresh_sizes, sizes, img_w, img_h )
        recorder.record( run.end( 'processed' ) )
        bu_job.report_reverse_result( reporter, logger, fname, stats )
        return 'processed'
    except bu_signals.Interrupted:
        raise
    except Exception as err:
        logger.warning( "failed %d/%d: %s (%r)"%( number, total_files, fname, err ) )
        logger.debug( "failure detail", exc_info=True )
        out_of_space = betatv.is_out_of_space( err )
        try:
            run.error_type = type( err ).__name__
            run.stage = reporter.stage
            recorder.record( run.end( 'out_of_space' if out_of_space else 'failed',
                                      'disk.full' if out_of_space else 'file.failed' ) )
        except Exception as record_err:
            logger.warning( "could not record the failure of %s: %r"%( fname, record_err ) )
        if out_of_space:
            return 'out_of_space'
        reporter.error( 'file.failed', exception_type=type( err ).__name__, stage=reporter.stage )
        return 'failed'


def timing_for( detect_seconds, render_seconds, total_seconds, fresh_sizes, sizes, width, height ):
    """
    A processed photo's timing, in the shape betautils_estimate reads: one
    frame detected at every size and one frame rendered, marked as a
    photo so a photo's rates never mix with a video's.
    """
    state = bu_estimate.CACHED
    if fresh_sizes:
        state = bu_estimate.FRESH if fresh_sizes == len( sizes ) else bu_estimate.PARTIAL
    timing = bu_estimate.timing_for(
        detect_seconds, render_seconds, total_seconds,
        state, 1.0, 1.0, sizes, width, height, 1.0,
        bu_estimate.identity() )
    timing['kind'] = KIND
    return timing
