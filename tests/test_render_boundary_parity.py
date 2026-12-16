"""Compare the live boxes and composited frames across render boundaries."""

import copy
import math
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import betaconfig
import betautils_censor as bu_censor
import betautils_log as bu_log
import betautils_render as bu_render
import betautils_reverse as bu_reverse
import betautils_video as bu_video
from tests import config_harness


def _box( name, start, end, *, t=None, track=None, x=8, style='pixel' ):
    return { 'name': name, 'start': start, 'end': end,
             't': start if t is None else t,
             'label': 'exposed_breast', '_track_id': name if track is None else track,
             'x': x, 'y': 8, 'w': 12, 'h': 12, 'censor_shape': 'box',
             'censor_style': { 'type': style, 'pattern': 'mosaic', 'strength': 8 } }


def _names( boxes ):
    return [ box['name'] for box in boxes ]


def _integer_windows():
    return [
        _box( 'first frame', 0, 0 ),
        _box( 'previous end', 0.5, 0.9375 ),
        _box( 'just before end', 0.5, math.nextafter( 1, 0 ) ),
        _box( 'exact end', 0.75, 1 ),
        _box( 'straddles', 0.875, 1.125 ),
        _box( 'previous instant', 0.9375, 0.9375 ),
        _box( 'between frames', 0.95, 0.96 ),
        _box( 'between instant', 0.98, 0.98 ),
        _box( 'exact instant', 1, 1 ),
        _box( 'exact start', 1, 1.13 ),
        _box( 'just after start', math.nextafter( 1, 2 ), 1.1 ),
        _box( 'last frame', 1.125, 1.125 ),
    ]


class TestBoxBoundary( unittest.TestCase ):
    def test_point_in_time_includes_both_endpoints_in_input_order( self ):
        boxes = _integer_windows()
        live, pending = bu_render.boxes_for_chunk( boxes, 1 )
        self.assertEqual( _names( live ), [ 'exact end', 'straddles', 'exact instant', 'exact start' ] )
        self.assertEqual( _names( pending ), [ 'just after start', 'last frame' ] )
        self.assertIs( live[0], boxes[3] )
        self.assertIs( pending[0], boxes[-2] )


@unittest.skipUnless( shutil.which( 'ffmpeg' ), "ffmpeg is needed for a real render" )
class TestRenderBoundaryParity( unittest.TestCase ):
    def setUp( self ):
        self.root = Path( self.enterContext( tempfile.TemporaryDirectory() ) )
        self.enterContext( config_harness.shipped() )
        self.enterContext( mock.patch.multiple(
            betaconfig, render_workers=1, render_decode_threads=1, ffmpeg_max_retries=0,
            render_motion_interpolation=False ) )
        self.enterContext( mock.patch.object( bu_render, '_encoder_threads', return_value=1 ) )
        self.logger = bu_log.get_logger()
        self.live = []
        self.composited = []

    def _source( self, rate, frames ):
        clip = self.root / 'source.mp4'
        subprocess.run(
            [ 'ffmpeg', '-y', '-loglevel', 'error', '-f', 'lavfi', '-i',
              'testsrc2=size=64x48:rate=%s'%rate, '-frames:v', str( frames ),
              '-c:v', 'libx264', '-preset', 'ultrafast', '-threads', '1', str( clip ) ],
            check=True )
        source = bu_video.open_video_source( str( clip ), 'boundary' )
        self.addCleanup( source.release )
        self.assertEqual( source.num_frames, frames )
        return source

    def _observe( self, reverse ):
        name = 'censor_img_reverse' if reverse else 'censor_img_for_boxes'
        composite = getattr( bu_censor, name )
        interpolate = bu_render.interpolate_boxes_for_frame

        def record_live( boxes, *args ):
            self.live.append( _names( boxes ) )
            return interpolate( boxes, *args )

        def record_composite( frame, boxes, *args ):
            if not betaconfig.render_motion_interpolation:
                self.live.append( _names( boxes ) )
            snapshot = copy.deepcopy( boxes )
            frame = composite( frame, boxes, *args )
            self.composited.append( ( snapshot, frame.tobytes() ) )
            return frame

        self.enterContext( mock.patch.object( bu_render, 'interpolate_boxes_for_frame', record_live ) )
        self.enterContext( mock.patch.object( bu_censor, name, record_composite ) )

    def _chunk( self, plan, source, boxes, reverse=None ):
        self.live.clear()
        self.composited.clear()
        written = bu_render.render_one_chunk(
            plan, source, boxes, 'ultrafast', 1, 0, 0, None, self.logger,
            reverse=reverse, decoder_threads=1 )
        self.assertEqual( written, plan.expected_frames )
        self.assertTrue( bu_render.chunk_is_complete( plan ) )
        self.assertEqual( len( self.live ), written )
        self.assertEqual( len( self.composited ), written )
        return list( self.live ), list( self.composited )

    def _every_split( self, source, boxes, reverse=None ):
        self._observe( reverse )
        saved_boxes = copy.deepcopy( boxes )
        end = int( source.num_frames )
        continuous = bu_render.ChunkPlan( 0, 0, end, str( self.root / 'continuous.mkv' ), True )
        live, composited = self._chunk( continuous, source, boxes, reverse )
        for start in range( 1, end ):
            with self.subTest( split_frame=start ):
                plan = bu_render.ChunkPlan(
                    1, start, end, str( self.root / ('split-%d.mkv'%start) ), True )
                split_live, split_composited = self._chunk( plan, source, boxes, reverse )
                self.assertEqual( split_live, live[start:] )
                self.assertTrue( split_composited == composited[start:], "compositor output differed" )
        self.assertEqual( boxes, saved_boxes )
        return live, composited

    def test_every_split_at_integer_source_rate( self ):
        source = self._source( '16', 19 )
        self.assertEqual( source.vid_fps, 16 )
        live, _ = self._every_split( source, _integer_windows() )
        self.assertEqual( live[0], [ 'first frame' ] )
        self.assertEqual( live[16], [ 'exact end', 'straddles', 'between frames',
                                      'between instant', 'exact instant', 'exact start' ] )
        self.assertEqual( live[17], [ 'straddles', 'exact start', 'just after start' ] )
        self.assertEqual( live[18], [ 'straddles', 'exact start', 'last frame' ] )

    def test_every_fractional_rate_split_with_reverse_and_motion( self ):
        source = self._source( '30000/1001', 10 )
        fps = source.vid_fps
        self.assertEqual( fps, 30000/1001 )
        before, current = 6/fps, 7/fps
        self.assertLess( current - 1/fps, before )
        self.assertGreater( 8/fps - 1/fps, current )
        boxes = [
            _box( 'earlier sample', 5/fps, current, track='moving', style='show' ),
            _box( 'previous instant', before, before ),
            _box( 'later sample', ( before + current )/2, 9/fps,
                  t=9/fps, track='moving', x=20, style='show' ),
            _box( 'just after previous', math.nextafter( current, 1 ),
                  math.nextafter( current, 1 ), x=40, style='show' ),
        ]
        betaconfig.render_motion_interpolation = True
        reverse = bu_reverse.ReverseRender(
            bu_reverse.TriggerTimeline( [], 0, always_on=True ),
            { 'type': 'bar', 'color': ( 0, 0, 0 ) } )
        live, composited = self._every_split( source, boxes, reverse )
        self.assertEqual( live[7], [ 'earlier sample', 'later sample' ] )
        self.assertEqual( live[8], [ 'later sample', 'just after previous' ] )
        self.assertTrue( composited[7][0][0]['_motion_interpolated'] )

    def test_preview_and_resumed_chunk_match_continuous_frames( self ):
        source = self._source( '16', 19 )
        boxes = _integer_windows()
        self._observe( None )
        continuous = bu_render.ChunkPlan( 0, 0, 19, str( self.root / 'continuous.mkv' ), True )
        live, composited = self._chunk( continuous, source, boxes )
        betaconfig.render_chunk_seconds = 1
        for preview in ( True, False ):
            with self.subTest( preview=preview ):
                stem = 'preview' if preview else 'resume'
                intermediate = str( self.root / ( stem + '.mkv' ) )
                final = str( self.root / ( stem + '.mp4' ) )
                offset = 1 if preview else 0
                if not preview:
                    first, second = bu_render.plan_chunks( intermediate, 16, 19, False, False, 0, 1 )
                    self.assertEqual( ( first.end_frame, second.start_frame ), ( 16, 16 ) )
                    self._chunk( first, source, boxes )
                self.live.clear()
                self.composited.clear()
                stats = bu_render.render_video(
                    source, boxes, intermediate, final, 'ultrafast', preview, False, offset, 1,
                    self.logger )
                self.assertEqual( stats['chunks_reused'], 0 if preview else 1 )
                self.assertEqual( stats['chunks_rendered'], 1 )
                self.assertEqual( stats['frames_written'], 3 )
                self.assertEqual( self.live, live[16:] )
                self.assertTrue( self.composited == composited[16:], "compositor output differed" )
                self.assertTrue( bu_video.probe_video_ok( final ) )
