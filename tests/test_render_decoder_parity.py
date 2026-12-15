"""Compare compositor inputs with one uninterrupted decode of the same window."""

import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

import cv2

import betaconfig
import betautils_censor as censor
import betautils_log as log
import betautils_render as render
import betautils_signals as signals
import betautils_video as video
from tests import config_harness


class TestPacketGrid( unittest.TestCase ):
    def test_only_a_complete_grid_allows_seeking( self ):
        def regular( times ):
            packets = [ b'packet,%s,___'%time for time in times ]
            return video._regular_packets( packets + [ b'stream,h264,0,4' ], 10, 4 )

        self.assertTrue( regular( [ b'0', b'0.3', b'0.1', b'0.2' ] ) )
        # Same endpoints, count and average rate, different cadence.
        self.assertFalse( regular( [ b'0', b'0.1', b'0.21', b'0.3' ] ) )
        self.assertFalse( regular( [ b'0', b'0.2', b'0.2', b'0.3', b'0.1' ] ) )
        self.assertFalse( regular( [ b'0', b'0.1', b'0.2' ] ) )
        packets = [ b'packet,0,K__', b'packet,0.1,___' ]
        for invalid in ( b'stream,h264,0,3', b'stream,h264,0.1,2', b'stream,unknown,0,2' ):
            self.assertFalse( video._regular_packets( packets + [ invalid ], 10, 2 ) )
        self.assertFalse( video._regular_packets( [ b'packet,0,_D_', b'stream,h264,0,1' ], 10, 1 ) )

    def test_probe_limits_and_failure( self ):
        source = mock.Mock( decode_path='decoded.mp4', num_frames=0, vid_fps=10 )
        with mock.patch.object( subprocess, 'Popen', side_effect=OSError ) as launch:
            self.assertFalse( video.has_regular_frame_times( source ) )
            launch.assert_not_called()
            source.num_frames = 100
            self.assertFalse( video.has_regular_frame_times( source ) )
            self.assertEqual( launch.call_args.args[0][-1], source.decode_path )
            self.assertIn( '%+#101', launch.call_args.args[0] )

    def test_timeout_and_stop_reap_the_probe( self ):
        source = mock.Mock( decode_path='decoded.mp4', num_frames=100, vid_fps=10 )
        for stop in ( False, True ):
            with self.subTest( stop=stop ), mock.patch.object( subprocess, 'Popen' ) as launch, \
                 mock.patch.object( video.time, 'monotonic', side_effect=[ 0, 0, 121 ] ), \
                 mock.patch.object( signals, 'check' ) as check:
                process = launch.return_value.__enter__.return_value
                process.poll.return_value = None
                # Only killing the child unblocks this read.
                killed = threading.Event()
                process.stdout.readline.side_effect = lambda size: b'' if killed.wait( 5 ) else b'error'
                process.kill.side_effect = killed.set
                process.wait.side_effect = [ subprocess.TimeoutExpired( 'ffprobe', 0.1 ),
                                             AssertionError( "waited past the deadline" ) ]
                if stop:
                    check.side_effect = [ None, None, signals.Interrupted() ]
                    with self.assertRaises( signals.Interrupted ):
                        video.has_regular_frame_times( source )
                else:
                    self.assertFalse( video.has_regular_frame_times( source ) )
                process.wait.assert_called_once_with( timeout=0.1 )
                process.kill.assert_called_once()
                launch.return_value.__exit__.assert_called_once()

    def test_reader_start_failure_reaps_the_probe( self ):
        source = mock.Mock( decode_path='decoded.mp4', num_frames=100, vid_fps=10 )
        with mock.patch.object( subprocess, 'Popen' ) as launch, \
             mock.patch.object( threading.Thread, 'start', side_effect=RuntimeError ):
            process = launch.return_value.__enter__.return_value
            process.poll.return_value = None
            self.assertFalse( video.has_regular_frame_times( source ) )
            process.kill.assert_called_once()
            launch.return_value.__exit__.assert_called_once()


class TestDecoderOwnership( unittest.TestCase ):
    def test_many_chunks_walk_each_prefix_at_most_once_per_worker( self ):
        source = mock.Mock()
        captures = [ mock.Mock(), mock.Mock() ]
        source.open_capture.side_effect = captures
        pool = render._RenderDecoders( 2, seek=False )
        try:
            for pair in range( 100 ):
                running = []
                # The later worker both starts and returns its cursor first.
                for index in ( 2 * pair + 1, 2 * pair ):
                    plan = render.ChunkPlan( index, index * 3, index * 3 + 3, 'chunk', False )
                    cap, grabbed = render._position_capture( source, plan, 1, pool, log.get_logger() )
                    self.assertFalse( grabbed )
                    for _ in range( plan.expected_frames ):
                        cap.read()
                    running.append( ( plan.end_frame, cap ) )
                self.assertIsNot( running[0][1], running[1][1] )
                for end, cap in running:
                    pool.put( end, cap )
        finally:
            pool.close()
        self.assertEqual( source.open_capture.call_count, 2 )
        for cap in captures:
            cap.set.assert_called_once_with( cv2.CAP_PROP_POS_FRAMES, 0 )
            self.assertLessEqual( cap.grab.call_count + cap.read.call_count, 600 )
            cap.release.assert_called_once()

    def test_worker_start_failure_releases_governor_slot( self ):
        runtime = mock.Mock()
        with mock.patch.object( threading.Thread, 'start', side_effect=RuntimeError ):
            with self.assertRaises( RuntimeError ):
                render.run_chunks( [ 0 ], mock.Mock(), 1, runtime=runtime )
        runtime.render_started.return_value.release.assert_called_once()
        runtime.render_ended.assert_called_once()

    def test_seek_checks_the_grabbed_timestamp( self ):
        cap = mock.Mock()
        cap.set.return_value = cap.grab.return_value = True
        for milliseconds, valid in ( ( 2000, True ), ( 1950, False ), ( float( 'nan' ), False ) ):
            cap.reset_mock()
            cap.get.return_value = milliseconds
            self.assertEqual( render._grab_at_time( cap, 40, 20 ), valid )
            self.assertEqual( cap.method_calls, [
                mock.call.set( cv2.CAP_PROP_POS_FRAMES, 40 ), mock.call.grab(),
                mock.call.get( cv2.CAP_PROP_POS_MSEC ) ] )


@unittest.skipUnless( shutil.which( 'ffmpeg' ), "needs ffmpeg" )
class TestRenderPixels( unittest.TestCase ):
    def setUp( self ):
        self.root = Path( self.enterContext( tempfile.TemporaryDirectory() ) )
        self.enterContext( config_harness.shipped() )
        self.enterContext( mock.patch.multiple(
            betaconfig, render_decode_threads=1, ffmpeg_max_retries=0, render_workers=2 ) )
        self.enterContext( mock.patch.object( render, '_encoder_threads', return_value=1 ) )
        self.enterContext( mock.patch.object( render, 'available_memory_bytes', return_value=None ) )

    def source( self, transition=None, seconds=12, rate=20 ):
        path = str( self.root / 'source.mp4' )
        filters = []
        if transition == 'slow_tail':
            filters = [ '-vf', "select='lt(n,107)+gte(n,107)*not(mod(n,2))'", '-fps_mode', 'vfr' ]
        elif transition:
            filters = [ '-vf', "select='lt(n,%d)*not(mod(n,3))+gte(n,%d)'"%(transition, transition),
                        '-fps_mode', 'vfr', '-bf', '0' ]
        subprocess.run(
            [ 'ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i',
              'testsrc2=size=96x64:rate=%d:duration=%d'%(rate, seconds),
              '-f', 'lavfi', '-i', 'sine=duration=%d'%seconds, *filters,
              '-c:v', 'libx264', '-g', '8', '-threads', '1', '-c:a', 'aac', path ], check=True )
        return self.enterContext( video.open_video_source( path, 'synthetic' ) )

    def check_render( self, source, name, *, resume=(), offset=0 ):
        intermediate = str( self.root / ( name + '.mkv' ) )
        final = str( self.root / ( name + '.mp4' ) )
        window = ( bool( offset ), False, offset, 2 )
        plans = render.plan_chunks( intermediate, source.vid_fps, source.num_frames, *window )
        expected = {}
        cap = source.open_capture( 1 )
        try:
            self.assertTrue( cap.set( cv2.CAP_PROP_POS_FRAMES, plans[0].start_frame ) )
            for plan in plans:
                expected[plan.index] = []
                for _ in range( plan.expected_frames ):
                    ok, frame = cap.read()
                    self.assertTrue( ok )
                    expected[plan.index].append( hashlib.sha256( frame ).digest() )
        finally:
            cap.release()

        local = threading.local()
        observed = {}
        real_chunk = render.render_one_chunk

        def chunk( plan, *args, **kwargs ):
            local.frames = observed[plan.index] = []
            return real_chunk( plan, *args, **kwargs )

        def observe( frame, boxes ):
            local.frames.append( hashlib.sha256( frame ).digest() )
            return frame

        with mock.patch.object( censor, 'censor_img_for_boxes', observe ), \
             mock.patch.object( render, 'render_one_chunk', chunk ):
            for index in resume:
                chunk( plans[index], source, [], 'ultrafast', 1, 0, 0, None, log.get_logger(),
                       decoder_threads=1 )
                self.assertEqual( observed.pop( index ), expected.pop( index ) )
            stats = render.render_video( source, [], intermediate, final, 'ultrafast', *window )
        self.assertEqual( stats['chunks_reused'], len( resume ) )
        self.assertEqual( stats['frames_written'], sum( map( len, expected.values() ) ) )
        self.assertEqual( observed.keys(), expected.keys() )
        for index in expected:
            self.assertEqual( observed[index], expected[index], 'pixels in chunk %d'%index )
        self.assertTrue( video.video_file_has_audio( final ) )
        self.assertEqual( int( video.probe_stream_info( final )['nb_frames'] ),
                          sum( plan.expected_frames for plan in plans ) )
        return stats

    def test_off_center_transition_parallel_and_sparse_resume( self ):
        source = self.source( 81 )
        betaconfig.render_chunk_seconds = 2
        with mock.patch.object( source, 'open_capture', wraps=source.open_capture ) as opened, \
             mock.patch.object( video, 'has_regular_frame_times', wraps=video.has_regular_frame_times ) as probe:
            self.assertEqual( self.check_render( source, 'cold' )['render_workers'], 2 )
            # One reference capture plus at most one cursor per worker.
            self.assertLessEqual( opened.call_count, 3 )
            probe.assert_called_once_with( source )
        self.check_render( source, 'resume', resume=( 0, 2 ) )

    def test_default_automatic_split( self ):
        source = self.source( 400, 40 )
        self.assertGreater( self.check_render( source, 'automatic' )['chunks'], 1 )

    def test_slower_tail_preserves_the_last_frames( self ):
        source = self.source( 'slow_tail', seconds=15, rate=24 )
        betaconfig.render_chunk_seconds = 3
        self.assertEqual( self.check_render( source, 'slower' )['frames_written'], 233 )

    def test_original_preview_seek_and_disabled_chunking( self ):
        source = self.source( 120 )
        with mock.patch.object( video, 'has_regular_frame_times' ) as probe:
            self.check_render( source, 'preview', offset=4 )
            betaconfig.render_chunk_seconds = 0
            self.assertEqual( self.check_render( source, 'whole' )['chunks'], 1 )
            probe.assert_not_called()

    def test_constant_rate_with_short_final_chunk( self ):
        source = self.source( seconds=13 )
        betaconfig.render_chunk_seconds = 2
        verified = []
        grab = render._grab_at_time

        def seek( cap, start, fps ):
            result = grab( cap, start, fps )
            verified.append( result )
            return result

        with mock.patch.object( render, '_grab_at_time', seek ):
            self.assertEqual( self.check_render( source, 'constant', resume=( 0, ) )['chunks'], 7 )
            self.assertTrue( verified )
            self.assertTrue( all( verified ) )

    def test_successful_seek_with_wrong_pixels_falls_back_before_compositing( self ):
        source = self.source( 120 )
        betaconfig.render_chunk_seconds = 3
        betaconfig.render_workers = 1
        with mock.patch.object( video, 'has_regular_frame_times', return_value=True ), \
             mock.patch.object( render, '_grab_at_time', wraps=render._grab_at_time ) as seek:
            self.check_render( source, 'fallback', resume=( 0, 2 ) )
            seek.assert_called_once()

    def test_prefix_failure_retry_and_stop( self ):
        source = self.source( 81 )
        plan = render.ChunkPlan( 1, 50, 60, str( self.root / 'retry.mkv' ), False )
        cap = source.open_capture( 1 )
        self.addCleanup( cap.release )
        self.addCleanup( signals.clear )
        cap.set( cv2.CAP_PROP_POS_FRAMES, 0 )
        for _ in range( 50 ):
            self.assertTrue( cap.grab() )
        expected = [ hashlib.sha256( cap.read()[1] ).digest() for _ in range( 10 ) ]
        observed = []

        def observe( frame, boxes ):
            observed.append( hashlib.sha256( frame ).digest() )
            return frame

        def attempt():
            return render.render_one_chunk( plan, source, [], 'ultrafast', 1, 1, 0, None,
                                            log.get_logger(), decoder_threads=1 )

        with mock.patch.object( censor, 'censor_img_for_boxes', observe ):
            stopped = mock.Mock()
            stopped.grab.side_effect = signals.request_interrupt
            with mock.patch.object( source, 'open_capture', return_value=stopped ) as opened, \
                 mock.patch.object( render.time, 'sleep' ) as backoff:
                with self.assertRaises( signals.Interrupted ):
                    attempt()
                backoff.assert_not_called()
                opened.assert_called_once()
                stopped.grab.assert_called_once()
                stopped.release.assert_called_once()
                self.assertFalse( Path( plan.path ).exists() )
            signals.clear()
            failed = mock.Mock()
            failed.grab.side_effect = [ True, False ]
            with mock.patch.object( source, 'open_capture', side_effect=[ failed, cap ] ) as opened:
                self.assertEqual( attempt(), 10 )
                self.assertEqual( opened.call_count, 2 )
                self.assertEqual( failed.grab.call_count, 2 )
                failed.release.assert_called_once()
                self.assertEqual( observed, expected )
                self.assertTrue( render.chunk_is_complete( plan ) )
