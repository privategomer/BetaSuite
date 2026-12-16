"""Checkpoint replay through a decoder whose later seeks drift."""

import os
import tempfile
import threading
import unittest
from unittest import mock

import numpy as np

import betaconfig
import betatv
import betautils_cache_paths as cache
import betautils_detector as detector
import betautils_governor_run as governor
import betautils_hash as hashes
import betautils_person as person
import betautils_signals as signals
import betautils_video as video


class Capture:
    """A successful seek can land behind the requested frame."""

    def __init__( self, on_grab=None, count=12 ):
        self.on_grab = on_grab
        self.count = count
        self.position = 0
        self.seeks = []
        self.grabs = self.retrieves = 0
        self.released = False

    def set( self, prop, target ):
        self.seeks.append( ( prop, target ) )
        self.position = target if target < 6 else target - 2
        return True

    def grab( self ):
        self.grabs += 1
        self.position += 1
        if self.on_grab:
            self.on_grab()
        return self.position <= self.count

    def retrieve( self ):
        if self.grabs == 0:
            raise AssertionError( "No frame was grabbed before retrieval" )
        self.retrieves += 1
        return True, np.full( ( 1, 1, 3 ), self.position - 1, np.uint8 )

    def release( self ):
        self.released = True


class TestDecoderResume( unittest.TestCase ):

    def setUp( self ):
        signals.clear()
        self.addCleanup( signals.clear )

    def test_every_split_matches_the_original_preview( self ):
        # The last preview seeks to frame 8 but the decoder lands on frame 6.
        for offset, limit, duration, seek_frame, first_pixel in (
                ( 0.0, 12, None, 0, 0 ),
                ( 0.16, 12, None, 2, 2 ),
                ( 0.16, None, None, 2, 2 ),
                ( 0.16, None, 0.75, 2, 2 ),
                ( 0.76, 12, None, 8, 6 ) ):
            def sample( split ):
                cap = Capture()
                rows = [ ( index, t, int( frame.item( 0 ) ) ) for index, t, frame in
                         video.iter_sampled_frames( cap, 10, 40, offset, limit, duration, split ) ]
                self.assertEqual( cap.retrieves, len( rows ) )
                if rows:
                    self.assertEqual( cap.seeks, [ ( video.cv2.CAP_PROP_POS_FRAMES, seek_frame ) ] )
                elif limit or duration:
                    self.assertEqual( cap.grabs, 0 )
                return rows

            cold = sample( 0 )
            self.assertEqual( cold[0][2], first_pixel )
            self.assertEqual( cold[0][2], cold[1][2] )
            self.assertGreater( cold[-1][2], 6 )
            for split in range( len( cold ) + 1 ):
                with self.subTest( offset=offset, limit=limit, duration=duration, split=split ):
                    self.assertEqual( sample( split ), cold[split:] )

    def test_close_joins_the_producer_during_replay( self ):
        started = threading.Event()
        ready = threading.Event()

        def wait_for_close():
            started.set()
            self.assertTrue( ready.wait( 5 ) )
            self.assertTrue( stream._stop.wait( 5 ) )

        cap = Capture( wait_for_close )
        stream = video.prefetched( video.iter_sampled_frames( cap, 10, 10, start_sample_index=9 ), 2 )
        ready.set()
        try:
            self.assertTrue( started.wait( 5 ) )
        finally:
            stream.close()
        self.assertFalse( stream._thread.is_alive() )
        self.assertEqual( ( cap.grabs, cap.retrieves ), ( 1, 0 ) )

    def test_eof_before_an_already_processed_frame_is_a_replay_failure( self ):
        with self.assertRaisesRegex( RuntimeError, "checkpointed frame" ):
            list( video.iter_sampled_frames( Capture( count=8 ), 10, 10, start_sample_index=9 ) )
        self.assertEqual( list( video.iter_sampled_frames( Capture( count=9 ), 10, 10,
                                                          start_sample_index=9 ) ), [] )

    def test_decoder_failure_during_resume_cannot_signal_completion( self ):
        for method, failure in ( ( 'set', False ), ( 'retrieve', ( False, None ) ) ):
            cap = Capture()
            with self.subTest( method=method ), mock.patch.object( cap, method, return_value=failure ):
                with self.assertRaises( RuntimeError ):
                    list( video.iter_sampled_frames( cap, 10, 10, start_sample_index=9 ) )

    def test_a_pending_stop_prevents_replay( self ):
        cap = Capture()
        signals.request_stop( signals.PAUSE )
        with self.assertRaises( signals.Interrupted ) as raised:
            list( video.iter_sampled_frames( cap, 10, 10, start_sample_index=9 ) )
        self.assertEqual( raised.exception.reason, signals.PAUSE )
        self.assertEqual( cap.grabs, 0 )

    def test_interrupted_replay_preserves_the_checkpoint_and_infers_only_the_suffix( self ):
        for depth in ( 0, 2 ):
            for masks in ( False, True ):
                with self.subTest( depth=depth, masks=masks ), tempfile.TemporaryDirectory() as directory:
                    self.exercise_pass( directory, depth, masks )

    def exercise_pass( self, directory, depth, masks ):
        inferred = []
        stop = threading.Event()
        interrupted = Capture( stop.set if masks else signals.request_interrupt )
        resumed = Capture()
        source = mock.Mock( vid_fps=10, num_frames=12 )
        source.open_capture.side_effect = [ interrupted, resumed ]
        times = [ i / 10 for i in range( 8 ) ]

        def infer( frames, *args ):
            inferred.extend( int( frame.item( 0 ) ) for frame in frames )
            return []

        path = os.path.join( directory, 'people.npz' if masks else 'boxes.json' )
        if masks:
            checkpoint = person.checkpoint_path_for( path )
            person.save_cache( checkpoint, times, [], 8 )

            def run():
                with mock.patch.object( cache, 'person_cache_path_for', return_value=path ), \
                     mock.patch.object( person, 'identity', return_value='model' ), \
                     mock.patch.object( person, 'get_session' ), \
                     mock.patch.object( person, 'batch_size', return_value=3 ), \
                     mock.patch.object( person, 'persons_for_imgs', side_effect=infer ):
                    return person.persons_for_video( source, 'clip', 'hash', '', 0, None, mock.Mock(), 10, stop )
        else:
            boxes = [ { 't': t } for t in times ]
            hashes.write_checkpoint( boxes, 8, 0.8, path )

            def run():
                model = mock.Mock( raw_boxes_for_imgs=infer )
                with mock.patch.object( cache, 'box_hash_path_for', return_value=path ), \
                     mock.patch.object( detector, 'get_detector', return_value=model ), \
                     mock.patch.object( detector, 'get_nn_batch_size', return_value=3 ), \
                     mock.patch.object( governor, 'active' ):
                    return betatv.detect_boxes_for_size( source, 'clip', 320, None, 'hash', '', 0, None,
                                                         mock.Mock(), 10 )

        with mock.patch.object( betaconfig, 'detection_prefetch_frames', depth ):
            with self.assertRaises( person.Stopped if masks else signals.Interrupted ):
                run()
            signals.clear()
            stop.clear()
            self.assertTrue( interrupted.released )
            self.assertEqual( ( interrupted.grabs, interrupted.retrieves ), ( 1, 0 ) )
            self.assertFalse( os.path.exists( path ) )
            self.assertEqual( inferred, [] )
            if masks:
                self.assertEqual( person.load_checkpoint( checkpoint ), ( times, [], 8 ) )
                self.assertEqual( run(), ( [ i / 10 for i in range( 12 ) ], [] ) )
                self.assertFalse( os.path.exists( checkpoint ) )
            else:
                self.assertEqual( hashes.read_checkpoint( path )['next_frame'], 8 )
                self.assertEqual( run(), boxes )
                self.assertFalse( hashes.has_checkpoint( path ) )
            self.assertEqual( inferred, [ 8, 9, 10, 11 ] )
            self.assertEqual( resumed.seeks, [ ( video.cv2.CAP_PROP_POS_FRAMES, 0 ) ] )
            self.assertTrue( resumed.released )
            self.assertTrue( os.path.exists( path ) )
