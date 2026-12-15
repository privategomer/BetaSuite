"""Keep the rendered packets intact through the final audio mux."""

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import numpy as np

import betaconfig
import betautils_cache_paths as cache
import betautils_log as log
import betautils_render as render
import betautils_signals as signals
import betautils_video as video
from tests import config_harness


def _ffmpeg( *args ):
    return subprocess.check_output( [ 'ffmpeg', '-nostdin', '-y', '-v', 'error', *args ] )


def _packets( path, stream='v:0' ):
    raw = subprocess.check_output( [
        'ffprobe', '-v', 'error', '-select_streams', stream, '-show_data_hash', 'sha256',
        '-show_entries', 'packet=data_hash', '-of', 'json', path ] )
    return [ packet['data_hash'] for packet in json.loads( raw )['packets'] ]


@unittest.skipUnless( shutil.which( 'ffmpeg' ), 'needs ffmpeg' )
class TestMuxVideo( unittest.TestCase ):
    def setUp( self ):
        self.enterContext( config_harness.shipped() )
        self.root = Path( self.enterContext( tempfile.TemporaryDirectory() ) )
        self.middle = str( self.root / 'render.mkv' )
        self.final = self.root / 'result.mp4'
        self.tmp = Path( cache.temp_sibling( str( self.final ) ) )
        self.source = str( self.root / 'source.mp4' )

    def _inputs( self, duration, codec='aac' ):
        if codec == 'wmav2':
            self.source = str( self.root / 'source.mkv' )
        tone = r'aevalsrc=sin(2*PI*t*if(lt(t\,2)\,330\,880)):s=44100:d=%s'%duration
        audio = [ '-f', 'lavfi', '-i', tone, '-c:a', codec ] if duration else []
        _ffmpeg( '-f', 'lavfi', '-i', 'testsrc2=size=96x64:rate=10:duration=8', *audio,
                 '-c:v', 'libx264', '-threads', '1', self.source )
        _ffmpeg( '-f', 'lavfi', '-i', 'testsrc2=size=96x64:rate=24:duration=3',
                 '-c:v', 'libx264', '-threads', '1', '-bf', '3', self.middle )
        self.expected = _packets( self.middle )
        self.assertEqual( len( self.expected ), 72 )

    def _mux( self, offset=0, retries=0 ):
        render.mux_audio( self.middle, self.source, str( self.final ), retries, 0,
                          log.get_logger(), preview_offset_seconds=offset )
        self.assertEqual( _packets( self.final ), self.expected )
        self.assertFalse( Path( self.middle ).exists() )
        self.assertFalse( self.tmp.exists() )

    def test_full_and_preview_keep_the_last_packets_and_the_right_audio( self ):
        for seconds, offset, codec in ( ( 1, 0, 'aac' ), ( 8, 2.375, 'aac' ),
                                        ( 4, 2.375, 'aac' ), ( 4, 2.375, 'wmav2' ) ):
            with self.subTest( seconds=seconds, offset=offset, codec=codec ):
                self._inputs( seconds, codec )
                self._mux( offset )
                audio = _ffmpeg( '-i', self.final, '-map', '0:a:0', '-ar', '8000', '-ac', '1',
                                 '-f', 's16le', '-' )
                samples = np.frombuffer( audio, dtype='<i2' )
                self.assertAlmostEqual( len( samples ) / 8000, min( 3, seconds - offset ), delta=0.1 )
                spectrum = np.fft.rfft( samples[1600:5600] )
                self.assertEqual( 2 * np.argmax( abs( spectrum ) ), 880 if offset else 330 )
                if codec == 'aac':
                    self.assertIn( _packets( self.final, 'a:0' )[-1], _packets( self.source, 'a:0' ) )
                else:
                    self.assertEqual( subprocess.check_output( [
                        'ffprobe', '-v', 'error', '-select_streams', 'a:0', '-show_entries',
                        'stream=codec_name', '-of', 'csv=p=0', self.final ] ).strip(), b'aac' )

    def test_silent_source_and_preview_after_audio_end( self ):
        for seconds in ( 0, 1 ):
            with self.subTest( seconds=seconds ):
                self._inputs( seconds )
                self._mux( offset=3 )
                self.assertFalse( video.video_file_has_audio( self.final ) )

    def test_preview_keeps_the_audio_packet_crossing_its_start( self ):
        self._inputs( 2 )
        original = _packets( self.source, 'a:0' )
        self._mux( offset=1.99 )
        self.assertEqual( _packets( self.final, 'a:0' ), original[-2:] )

    def test_variable_rate_source_audio_ends_before_the_render( self ):
        _ffmpeg( '-f', 'lavfi', '-i', 'testsrc2=size=96x64:rate=20:duration=12',
                 '-f', 'lavfi', '-i', 'sine=duration=12', '-vf',
                 "select='lt(n,120)*not(mod(n,3))+gte(n,120)'", '-fps_mode', 'vfr',
                 '-c:v', 'libx264', '-g', '8', '-threads', '1', '-c:a', 'aac', self.source )
        mux = render.mux_audio

        def record( middle, *args, **kwargs ):
            self.expected = _packets( middle )
            mux( middle, *args, **kwargs )

        with video.open_video_source( self.source, 'synthetic' ) as source, \
                mock.patch.multiple( betaconfig, render_workers=1, render_decode_threads=1,
                                     ffmpeg_max_retries=0 ), \
                mock.patch.object( render, '_encoder_threads', return_value=1 ), \
                mock.patch.object( render, 'mux_audio', record ):
            stats = render.render_video( source, [], self.middle, str( self.final ), 'ultrafast',
                                         False, False, 0, 1 )
        self.assertEqual( stats['frames_written'], 160 )
        self.assertEqual( len( self.expected ), 160 )
        self.assertEqual( _packets( self.final ), self.expected )

    def test_playable_short_output_is_rejected_and_recoverable( self ):
        self._inputs( 8 )
        self.final.write_bytes( b'prior' )
        run = render._run_ffmpeg

        def truncate( command ):
            result = run( command[:-1] + [ '-frames:v', '21', command[-1] ] )
            self.assertEqual( len( _packets( self.tmp ) ), 21 )
            return result

        with mock.patch.object( render, '_run_ffmpeg', truncate ):
            with self.assertRaises( render.RenderError ):
                self._mux()
        self.assertEqual( self.final.read_bytes(), b'prior' )
        self.assertEqual( _packets( self.middle ), self.expected )
        self.assertFalse( self.tmp.exists() )
        self._mux()

    def test_retry_rechecks_the_new_file_and_bounds_long_audio( self ):
        run = render._run_ffmpeg

        def truncate_once( command ):
            commands.append( command )
            if len( commands ) == 1:
                command = command[:-1] + [ '-frames:v', '21', command[-1] ]
            return run( command )

        for seconds in ( 0, 8 ):
            with self.subTest( seconds=seconds ):
                self._inputs( seconds )
                commands = []
                with mock.patch.object( render, '_run_ffmpeg', truncate_once ):
                    self._mux( offset=2.375, retries=1 )
                self.assertEqual( len( commands ), 2 )
                if seconds:
                    self.assertAlmostEqual( float( video.probe_stream_info(
                        str( self.final ), container_duration=True )['duration'] ), 3, delta=0.03 )
                    self.assertTrue( video.video_file_has_audio( self.final ) )

    def test_cancel_before_promotion_preserves_the_intermediate( self ):
        self._inputs( 8 )
        self.addCleanup( signals.clear )

        def cancel_after( operation, *args ):
            result = operation( *args )
            signals.request_stop( signals.CANCEL )
            return result

        for stage in ( 'mux', 'probe' ):
            with self.subTest( stage=stage ):
                signals.clear()
                run = render._run_ffmpeg
                inspect = video.probe_stream_info
                with mock.patch.object( render, '_run_ffmpeg', wraps=run ) as mux, \
                        mock.patch.object( video, 'probe_stream_info', wraps=inspect ) as probe:
                    if stage == 'mux':
                        mux.side_effect = lambda command: cancel_after( run, command )
                    else:
                        probe.side_effect = lambda path: cancel_after( inspect, path )
                    with self.assertRaises( signals.Interrupted ):
                        self._mux()
                    self.assertEqual( probe.call_count, 0 if stage == 'mux' else 1 )
                self.assertFalse( self.final.exists() )
                self.assertFalse( self.tmp.exists() )
                self.assertEqual( _packets( self.middle ), self.expected )

    def test_missing_progress_cannot_verify_the_output( self ):
        self._inputs( 0 )
        run = render._run_ffmpeg

        def no_progress( command ):
            index = command.index( '-progress' )
            return run( command[:index] + command[index+2:] )

        with mock.patch.object( render, '_run_ffmpeg', no_progress ):
            with self.assertRaisesRegex( render.RenderError, 'packet count' ):
                self._mux()
        self.assertFalse( self.final.exists() )
        self.assertFalse( self.tmp.exists() )
        self.assertEqual( _packets( self.middle ), self.expected )
