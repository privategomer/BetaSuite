"""
test_frame_sampling.py - the sample <-> frame contract, and that the
fast decoder reads exactly the frames the old slow one did.

WHY THIS MATTERS MORE THAN A NORMAL PERFORMANCE TEST
    Replacing "seek to each sampled frame" with "decode sequentially and
    skip with grab()" is BetaSuite's single largest speedup. It is also
    the change with the most dangerous possible regression: if it lands
    on even slightly different frames, every cached detection, every
    tuned threshold and every shot-cut timestamp derived from the old
    behaviour silently stops describing reality.

    So the contract is not "roughly the same frames". It is exactly the
    same frames, and these tests assert that against a synthetic video
    whose frames are individually identifiable.
"""

import math
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from unittest import mock

import numpy as np

import betautils_video as bu_video


def _ffmpeg_available():
    return shutil.which( 'ffmpeg' ) is not None


def _reference_seek_sampling( capture, vid_fps, sample_fps, offset_seconds,
                              num_frames, max_seconds ):
    """
    The earlier detection loop, transcribed exactly.

    Kept here, in the test, as the thing the fast path must match. It
    seeks to each sampled frame in turn and reads one frame.

    Returns:
        A list of (sample_index, timestamp, frame_index) tuples, where
        frame_index is read back off the capture so the identity of the
        frame is what is compared, not just the count.
    """
    import cv2
    results = []
    capture.set( cv2.CAP_PROP_POS_FRAMES, int( round( offset_seconds * vid_fps ) ) )
    sample_index = 0
    timestamp = offset_seconds
    while True:
        position = int( capture.get( cv2.CAP_PROP_POS_FRAMES ) )
        retrieved, _frame = capture.read()
        if not retrieved:
            break
        results.append( ( sample_index, timestamp, position ) )
        sample_index += 1
        timestamp = offset_seconds + sample_index / sample_fps
        if max_seconds is not None and timestamp >= offset_seconds + max_seconds:
            break
        next_frame = int( timestamp * vid_fps )
        if num_frames is not None and next_frame >= num_frames:
            break
        capture.set( cv2.CAP_PROP_POS_FRAMES, next_frame )
    return results


class TestSampleFrameMapping( unittest.TestCase ):
    """The pure arithmetic, with no video involved."""

    def test_sample_zero_is_the_offset( self ):
        self.assertEqual( bu_video.sample_time( 0, 0.0, 9 ), 0.0 )
        self.assertEqual( bu_video.sample_time( 0, 12.5, 9 ), 12.5 )

    def test_sample_times_advance_by_one_over_sample_fps( self ):
        self.assertAlmostEqual( bu_video.sample_time( 1, 0.0, 9 ), 1/9 )
        self.assertAlmostEqual( bu_video.sample_time( 9, 0.0, 9 ), 1.0 )

    def test_sample_zero_rounds_and_later_samples_floor( self ):
        # An asymmetry inherited from the earlier loop and preserved
        # deliberately: changing it would shift every sampled frame by up
        # to one frame and invalidate every cached detection.
        self.assertEqual( bu_video.sample_frame_index( 0, 0.4, 10, 9 ), 4 )
        self.assertEqual( bu_video.sample_frame_index( 0, 0.46, 10, 9 ), 5 )
        # sample 1 at offset 0.46, 9fps sampling, 10fps video:
        # t = 0.46 + 1/9 = 0.5711..., floor(5.711) = 5
        self.assertEqual( bu_video.sample_frame_index( 1, 0.46, 10, 9 ), 5 )

    def test_offset_zero_makes_the_two_rules_agree( self ):
        for index in range( 20 ):
            expected = int( ( index/9 ) * 30 )
            self.assertEqual( bu_video.sample_frame_index( index, 0.0, 30, 9 ), expected )

    def test_frame_indices_are_monotonic( self ):
        previous = -1
        for index in range( 200 ):
            current = bu_video.sample_frame_index( index, 0.0, 29.97, 9 )
            self.assertGreaterEqual( current, previous )
            previous = current


class TestIterSampledFramesArguments( unittest.TestCase ):

    def test_rejects_a_non_positive_frame_rate( self ):
        with self.assertRaises( ValueError ):
            list( bu_video.iter_sampled_frames( None, 0, 9 ) )

    def test_rejects_a_non_positive_sample_rate( self ):
        with self.assertRaises( ValueError ):
            list( bu_video.iter_sampled_frames( None, 30, 0 ) )


class _SyntheticCapture:
    """Small indexed frames with an independent decoder EOF."""

    def __init__( self, frame_count ):
        self.frame_count = frame_count
        self.retrieved_positions = []

    def set( self, prop, position ):
        self.position = position - 1

    def grab( self ):
        self.position += 1
        return 0 <= self.position < self.frame_count

    def retrieve( self ):
        self.retrieved_positions.append( self.position )
        return True, np.full( ( 1, 1, 3 ), self.position, dtype=np.int32 )

    def release( self ):
        pass


class TestSamplingResume( unittest.TestCase ):

    @staticmethod
    def _decoder_trace( seek_frame, frames, eof_frame ):
        calls = [ mock.call.set( bu_video.cv2.CAP_PROP_POS_FRAMES, seek_frame ) ]
        position = seek_frame - 1
        for frame in frames:
            calls.extend( [ mock.call.grab() ] * ( frame - position ) )
            calls.append( mock.call.retrieve() )
            position = frame
        if eof_frame is not None:
            calls.extend( [ mock.call.grab() ] * ( eof_frame - position ) )
        return calls

    def test_every_split_keeps_frame_selection_and_progress( self ):
        # stop_frame is the first excluded target. Only decoder EOF needs a failed grab.
        for args, decoder_frames, expected_frames, total, stop_frame, decoder_eof in (
                ( ( 6, 18, 0.1, 4, 0.4 ), 4, [ 1, 1, 1, 1, 1, 2, 2, 2 ], 8, 3, False ),
                ( ( 4, 10, 0.14, 4, 0.43 ), 4, [ 1, 1, 1, 1, 2 ], 5, 2, False ),
                ( ( 10, 100, 0.46, 6, None ), 6, [ 5 ] * 14, 14, 6, False ),
                ( ( 30, 18, 0.1, 8, None ), 8, [ 3, 4, 6 ], 3, 8, False ),
                ( ( 6, 18, 0.1, 6, 0.4 ), 2, [ 1 ] * 5, 8, 2, True ),
                ( ( 6, 18, 0.1, None, None ), 2, [ 1 ] * 5, None, 2, True ) ):
            with self.subTest( args=args, decoder_frames=decoder_frames ):
                cold = [ ( index, timestamp, int( frame[0, 0, 0] ) ) for index, timestamp, frame
                         in bu_video.iter_sampled_frames( _SyntheticCapture( decoder_frames ), *args ) ]
                _vid_fps, sample_fps, offset, _frame_limit, _time_limit = args
                self.assertEqual( cold, [ ( index, offset + index / sample_fps, frame )
                                          for index, frame in enumerate( expected_frames ) ] )
                for split in range( len( cold ) + 1 ):
                    with self.subTest( split=split ):
                        decoder = _SyntheticCapture( decoder_frames )
                        capture = mock.Mock( wraps=decoder )
                        resumed = [ ( index, timestamp, int( frame[0, 0, 0] ) ) for index, timestamp, frame
                                    in bu_video.iter_sampled_frames( capture, *args, split ) ]
                        self.assertEqual( resumed, cold[split:] )
                        suffix_frames = expected_frames[split:]
                        self.assertEqual( decoder.retrieved_positions, suffix_frames )
                        self.assertEqual( capture.retrieve.call_count, len( resumed ) )
                        self.assertEqual( bu_video.sample_progress_total( *args, split ), total )
                        if suffix_frames or decoder_eof:
                            # Allow direct seek and replay from the original preview boundary.
                            first_target = suffix_frames[0] if suffix_frames else stop_frame
                            eof_frame = stop_frame if decoder_eof else None
                            expected_traces = [ self._decoder_trace( seek_frame, suffix_frames, eof_frame )
                                                for seek_frame in ( first_target, expected_frames[0] ) ]
                        else:
                            # Bounds can be checked before seeking. Neither ordering reads a frame.
                            expected_traces = [ [], self._decoder_trace( stop_frame, [], None ) ]
                        self.assertIn( capture.mock_calls, expected_traces )


class TestSampleProgressTotal( unittest.TestCase ):

    def test_total_matches_the_iterator( self ):
        # (video fps, sample fps, offset, frame limit, time limit, resume index, total)
        for case in (
                ( 30, 9, 0.0, 533, None, 0, 160 ),
                ( 30, 9, 0.0, 490, None, 0, 148 ),  # sample 147 floors to 489
                ( 29.97, 29.97, 0.0, 61, None, 0, 62 ),
                ( 23.976, 29.97, 0.0, 100, None, 0, 125 ),
                ( 10, 100, 0.46, 5, None, 0, 0 ),  # sample zero rounds out of range
                ( 10, 100, 0.46, 5, None, 1, 4 ),  # resume uses the floor rule
                ( 10, 100, 0.45, 5, None, 0, 5 ),  # round ties to even
                ( 10, 100, 0.46, 6, None, 0, 14 ),  # sample one can target an earlier frame
                ( 10, 3, 0.0, 100, math.nextafter( 1/3, math.inf ), 0, 2 ),
                ( 10, 9, 1.0, 100, math.nextafter( 1.0, math.inf ), 0, 9 ),
                ( 10, 6.5, 2.0, 23, 3.0, 1, 2 ),  # preview clipped by frame limit
                ( 10, 6.5, 2.0, 23, 3.0, 2, 2 ),  # checkpoint at the end
                ( 10, 6.5, 2.0, 23, 0.0, 0, 0 ),
                ( 10, 6.5, 2.0, 23, 1e-17, 0, 0 ),  # end rounds to the offset
                ( 10, 6.5, 0.0, 0, None, 0, 0 ),
                ( 10, 6.5, 0.0, None, 1.0, 0, 7 ),
        ):
            with self.subTest( case=case ):
                vid_fps, sample_fps, offset, frame_limit, time_limit, start, expected = case
                args = ( vid_fps, sample_fps, offset, frame_limit, time_limit, start )
                capture = _SyntheticCapture( 600 )
                actual = list( bu_video.iter_sampled_frames( capture, *args ) )
                self.assertEqual( start + len( actual ), expected )
                self.assertEqual( bu_video.sample_progress_total( *args ), expected )

    def test_unbounded_iterator_counts_until_decoder_eof( self ):
        self.assertIsNone( bu_video.sample_progress_total( 10, 10 ) )
        actual = list( bu_video.iter_sampled_frames( _SyntheticCapture( 3 ), 10, 10 ) )
        self.assertEqual( len( actual ), 3 )


class TestSamplePassProgress( unittest.TestCase ):

    def _exercise( self, run_kind, vid_fps, sample_fps, offset, frame_limit, time_limit,
                   decoder_frames, resume_at=None, *, scheduled_total=None ):
        import betaconfig
        import betatv
        import betautils_detector as bu_detector
        import betautils_governor_run as bu_gov_run
        import betautils_log as bu_log
        import betautils_person as bu_person
        import betautils_signals as bu_signals

        source = mock.Mock( vid_fps=vid_fps, num_frames=frame_limit )
        source.open_capture.side_effect = lambda: _SyntheticCapture( decoder_frames )
        reference = list( bu_video.iter_sampled_frames( source.open_capture(), vid_fps, sample_fps,
                                                       offset, frame_limit, time_limit ) )
        expected_times = [ timestamp for _index, timestamp, _frame in reference ]
        expected_frames = [ int( frame[0, 0, 0] ) for _index, _timestamp, frame in reference ]
        inferred_frames, progress_events = [], []

        def frame_ids( frames ):
            return [ int( frame[0, 0, 0] ) for frame in frames ]

        def mask_for_frame( frame_id ):
            return np.array( [ [ 255 ] + [ 255 * (( frame_id >> bit ) & 1) for bit in range( 10 ) ] ],
                             dtype=np.uint8 )

        def detect( frames, size, session, times ):
            ids = frame_ids( frames )
            inferred_frames.extend( ids )
            return [ { 't': timestamp, 'frame': frame_id } for timestamp, frame_id in zip( times, ids ) ]

        def segment( frames, times, session, backend ):
            ids = frame_ids( frames )
            inferred_frames.extend( ids )
            return [ { 't': timestamp, 'x': 0, 'y': 0, 'w': 1, 'h': 1, 'score': 1,
                       'mask_box': ( 0, 0, 1, 1 ), 'mask': mask_for_frame( frame_id ) }
                     for timestamp, frame_id in zip( times, ids ) ]

        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            def patch( *args, **kwargs ):
                return stack.enter_context( mock.patch.object( *args, **kwargs ) )

            reporter = bu_log.ProgressReporter
            patch( bu_log, 'ProgressReporter', side_effect=lambda label, total: reporter( label, total, min_interval=0 ) )
            patch( betaconfig, 'detection_prefetch_frames', 0 )
            patch( bu_gov_run, 'active' )
            previous_sink = bu_log.set_progress_sink(
                lambda _label, current, total, _rate: progress_events.append( ( current, total ) ) )
            stack.callback( bu_log.set_progress_sink, previous_sink )
            if run_kind == 'detection':
                model = mock.Mock( raw_boxes_for_imgs=detect )
                patch( bu_detector, 'get_detector', return_value=model )
                patch( bu_detector, 'get_nn_batch_size', return_value=3 )
                patch( betatv.bu_cache, 'box_hash_path_for', return_value=os.path.join( directory, 'boxes.json' ) )

                def run():
                    boxes = betatv.detect_boxes_for_size( source, 'clip', 320, None, 'hash', '',
                                                          offset, time_limit, mock.Mock(), sample_fps )
                    self.assertEqual( [ box['frame'] for box in boxes ], expected_frames )
                    return [ box['t'] for box in boxes ]
            else:
                patch( bu_person, 'identity', return_value='test' )
                patch( bu_person, 'get_session' )
                patch( bu_person, 'batch_size', return_value=3 )
                patch( bu_person, 'persons_for_imgs', side_effect=segment )
                patch( betatv.bu_cache, 'person_cache_path_for', return_value=os.path.join( directory, 'people.npz' ) )

                def run():
                    times, people = bu_person.persons_for_video( source, 'clip', 'hash', '',
                                                                offset, time_limit, mock.Mock(), sample_fps )
                    self.assertEqual( [ person['t'] for person in people ], expected_times )
                    for person, frame_id in zip( people, expected_frames ):
                        np.testing.assert_array_equal( bu_person.mask_of( person ), mask_for_frame( frame_id ) )
                    return times
            expected_total = scheduled_total
            if expected_total is None and ( frame_limit is not None or time_limit is not None ):
                expected_total = len( reference )
            if resume_at is not None:
                with mock.patch.object( bu_signals, 'check',
                                        side_effect=[ None ] * resume_at + [ bu_signals.Interrupted() ] ):
                    with self.assertRaises( bu_signals.Interrupted ):
                        run()
                self.assertEqual( progress_events[-1], ( resume_at, expected_total ) )
                progress_events.clear()
            self.assertEqual( run(), expected_times )
            self.assertEqual( inferred_frames, expected_frames )
            start = resume_at or 0
            expected_updates = list( range( start + 1, len( reference ) + 1 ) )
            if resume_at is not None:
                expected_updates.insert( 0, resume_at )
            expected_updates.append( len( reference ) )  # finish notification
            self.assertEqual( progress_events, [ ( done, expected_total ) for done in expected_updates ] )

    def test_full_preview_empty_and_unbounded_passes( self ):
        for run_kind in ( 'detection', 'segmentation' ):
            for case in ( ( 30, 9, 0.0, 533, None, 533 ), ( 10, 6.5, 2.0, 23, 3.0, 23 ),
                          ( 10, 100, 0.46, 5, 1.0, 5 ), ( 10, 9, 0.0, None, None, 13 ),
                          ( 23.976, 6.5, 0.25, None, 0.5, 25 ) ):
                with self.subTest( run_kind=run_kind, case=case ):
                    self._exercise( run_kind, *case )

    def test_resumed_full_and_preview_passes_keep_absolute_progress( self ):
        for run_kind in ( 'detection', 'segmentation' ):
            for case in ( ( 30, 9, 0.0, 533, None, 533, 3 ),
                          ( 10, 29.97, 0.25, 15, 1.5, 15, 10 ) ):
                with self.subTest( run_kind=run_kind, case=case ):
                    self._exercise( run_kind, *case )

    def test_early_decoder_eof_keeps_actual_done_and_scheduled_total( self ):
        for run_kind in ( 'detection', 'segmentation' ):
            with self.subTest( run_kind=run_kind ):
                self._exercise( run_kind, 10, 10, 0.0, 10, None, 3, scheduled_total=10 )

    def test_resumed_oversampled_pass_matches_detections_and_masks( self ):
        for run_kind in ( 'detection', 'segmentation' ):
            for split in range( 1, 8 ):
                with self.subTest( run_kind=run_kind, split=split ):
                    self._exercise( run_kind, 6, 18, 0.1, 4, 0.4, 4, split )


@unittest.skipUnless( _ffmpeg_available(), "ffmpeg is needed to build the test clip" )
class TestSamplingMatchesTheReferenceImplementation( unittest.TestCase ):
    """
    End-to-end equivalence against a real decoder.

    The clip has a long GOP on purpose: that is the case where seeking
    and sequential decoding behave most differently, and therefore the
    case where a mismatch would show up.
    """

    @classmethod
    def setUpClass( cls ):
        cls.tmpdir = tempfile.mkdtemp( prefix='betasuite-sampling-' )
        cls.path = os.path.join( cls.tmpdir, 'clip.mp4' )
        subprocess.run(
            [ 'ffmpeg', '-y', '-loglevel', 'error',
              '-f', 'lavfi', '-i', 'testsrc2=size=160x120:rate=25:duration=6',
              '-c:v', 'libx264', '-preset', 'ultrafast', '-g', '250',
              '-pix_fmt', 'yuv420p', cls.path ],
            check=True )

    @classmethod
    def tearDownClass( cls ):
        shutil.rmtree( cls.tmpdir, ignore_errors=True )

    def _compare( self, sample_fps, offset_seconds=0.0, max_seconds=None ):
        import cv2
        capture = cv2.VideoCapture( self.path )
        vid_fps = capture.get( cv2.CAP_PROP_FPS )
        num_frames = capture.get( cv2.CAP_PROP_FRAME_COUNT )
        reference = _reference_seek_sampling(
            capture, vid_fps, sample_fps, offset_seconds, num_frames, max_seconds )
        capture.release()

        capture = cv2.VideoCapture( self.path )
        fast = []
        for sample_index, timestamp, frame in bu_video.iter_sampled_frames(
                capture, vid_fps, sample_fps, offset_seconds, num_frames, max_seconds ):
            fast.append( ( sample_index, timestamp, frame ) )
        capture.release()

        self.assertEqual( len( fast ), len( reference ),
            "sampled a different number of frames than the reference implementation" )
        for ( fast_index, fast_time, _frame ), ( ref_index, ref_time, _pos ) in zip( fast, reference ):
            self.assertEqual( fast_index, ref_index )
            self.assertAlmostEqual( fast_time, ref_time, places=9 )
        return fast, reference

    def test_matches_at_the_default_sample_rate( self ):
        self._compare( sample_fps=9 )

    def test_matches_when_sampling_every_frame( self ):
        self._compare( sample_fps=25 )

    def test_matches_with_a_preview_offset( self ):
        self._compare( sample_fps=9, offset_seconds=2.0 )

    def test_matches_with_a_bounded_preview_window( self ):
        fast, _reference = self._compare( sample_fps=9, offset_seconds=1.0, max_seconds=2.0 )
        # The window is half-open on the right: every sample's timestamp
        # is strictly below offset + max_seconds.
        for _index, timestamp, _frame in fast:
            self.assertLess( timestamp, 1.0 + 2.0 + 1e-9 )

    def test_matches_when_sampling_faster_than_the_video_runs( self ):
        # Consecutive targets repeat here, and the fast path has to
        # re-deliver the buffered frame rather than advancing past it.
        self._compare( sample_fps=60 )

    def test_pixels_match_the_reference_frames( self ):
        import cv2
        capture = cv2.VideoCapture( self.path )
        vid_fps = capture.get( cv2.CAP_PROP_FPS )
        num_frames = capture.get( cv2.CAP_PROP_FRAME_COUNT )
        fast_frames = [ frame.copy() for _i, _t, frame in bu_video.iter_sampled_frames(
            capture, vid_fps, 9, 0.0, num_frames, 2.0 ) ]
        capture.release()

        capture = cv2.VideoCapture( self.path )
        reference_frames = []
        sample_index = 0
        while True:
            timestamp = sample_index / 9
            if timestamp >= 2.0:
                break
            target = bu_video.sample_frame_index( sample_index, 0.0, vid_fps, 9 )
            if target >= num_frames:
                break
            capture.set( cv2.CAP_PROP_POS_FRAMES, target )
            retrieved, frame = capture.read()
            if not retrieved:
                break
            reference_frames.append( frame.copy() )
            sample_index += 1
        capture.release()

        self.assertEqual( len( fast_frames ), len( reference_frames ) )
        for index, ( fast, reference ) in enumerate( zip( fast_frames, reference_frames ) ):
            self.assertTrue( np.array_equal( fast, reference ),
                "sample %d differs in pixels between sequential and seek decoding"%(index) )

    def test_resuming_from_a_checkpoint_lands_on_the_right_frame( self ):
        import cv2
        capture = cv2.VideoCapture( self.path )
        vid_fps = capture.get( cv2.CAP_PROP_FPS )
        num_frames = capture.get( cv2.CAP_PROP_FRAME_COUNT )
        whole = [ ( index, timestamp ) for index, timestamp, _frame
                  in bu_video.iter_sampled_frames( capture, vid_fps, 9, 0.0, num_frames ) ]
        capture.release()

        resume_at = 10
        capture = cv2.VideoCapture( self.path )
        resumed = [ ( index, timestamp ) for index, timestamp, _frame
                    in bu_video.iter_sampled_frames( capture, vid_fps, 9, 0.0, num_frames,
                                                     start_sample_index=resume_at ) ]
        capture.release()

        self.assertEqual( resumed, whole[resume_at:] )

    def _sampled_pixels( self, path, sample_fps, offset, duration, split ):
        capture = bu_video.open_capture_with_threads( path, 1 )
        try:
            vid_fps = capture.get( bu_video.cv2.CAP_PROP_FPS )
            return list( bu_video.iter_sampled_frames( capture, vid_fps, sample_fps, offset,
                                                       max_seconds=duration, start_sample_index=split ) )
        finally:
            capture.release()

    def test_oversampled_fractional_previews_resume_with_the_same_pixels( self ):
        for offset, duration, frame_count in ( ( 0.105, 0.08, 8 ), ( 5.945, None, 6 ) ):
            with self.subTest( offset=offset ):
                cold = self._sampled_pixels( self.path, 100, offset, duration, 0 )
                self.assertEqual( len( cold ), frame_count )
                np.testing.assert_array_equal( cold[0][2], cold[1][2] )
                for split in range( len( cold ) + 1 ):
                    with self.subTest( split=split ):
                        resumed = self._sampled_pixels( self.path, 100, offset, duration, split )
                        self.assertEqual( len( resumed ), len( cold ) - split )
                        for ( index, timestamp, frame ), ( want_index, want_time, want_frame ) in zip(
                                resumed, cold[split:] ):
                            self.assertEqual( ( index, timestamp ), ( want_index, want_time ) )
                            np.testing.assert_array_equal( frame, want_frame )


if __name__ == '__main__':
    unittest.main()
