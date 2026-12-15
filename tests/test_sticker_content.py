"""Path-based sticker identities and pixels across asset changes."""

from contextvars import Context
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

import cv2
import numpy as np

import betaconfig
import betaconst
import betatv
import betautils_cache_paths as cache
import betautils_censor as censor
import betautils_config as config
import betautils_photo as photo
import betautils_preview as preview
import betautils_stickers as stickers
import betautils_track as track
from tests import config_harness as harness


LABEL = 'exposed_breast'


class TestStickerContent( unittest.TestCase ):

    def setUp( self ):
        self.enterContext( harness.shipped() )
        self.folder = Path( self.enterContext( tempfile.TemporaryDirectory() ) )
        self.frame = np.full( ( 64, 64, 3 ), 80, dtype=np.uint8 )
        self.raw = preview.raw_detections( [ dict( label=LABEL, x=16, y=16, w=32, h=32 ) ], 64, 64 )
        self.addCleanup( censor.clear_processed_sticker_cache )
        censor.clear_processed_sticker_cache()

    def png( self, name, value, *, channels=3, dtype=np.uint8 ):
        path = self.folder / name
        path.parent.mkdir( parents=True, exist_ok=True )
        shape = ( 12, 12, channels ) if channels > 1 else ( 12, 12 )
        pixels = np.empty( shape, dtype=dtype )
        pixels[...] = value
        self.assertTrue( cv2.imwrite( str( path ), pixels, [ cv2.IMWRITE_PNG_COMPRESSION, 0 ] ) )
        return str( path )

    def pixel( self, style, seed=0.0 ):
        rendered = censor.sticker_image( self.frame.copy(), 16, 16, 32, 32, style, sticker_seed=seed )
        return tuple( rendered[32, 32] )

    def use_style( self, style ):
        betaconfig.items_to_censor = [ LABEL ]
        betaconfig.default_censor_style = style
        betaconfig.item_overrides = {}
        config.invalidate_config_caches()

    def test_same_length_replacement_updates_key_and_both_caches( self ):
        path = self.png( 'explicit.png', 24 )
        style = { 'type': 'sticker', 'images': [ path ] }
        before = stickers.style_identity( style )
        info = os.stat( path )
        self.assertEqual( self.pixel( style ), ( 24, 24, 24 ) )
        self.assertTrue( censor._processed_stickers )

        self.png( 'explicit.png', 172 )
        os.utime( path, ns=( info.st_atime_ns, info.st_mtime_ns ) )
        self.assertEqual( os.stat( path ).st_size, info.st_size )
        self.assertEqual( os.stat( path ).st_mtime_ns, info.st_mtime_ns )
        self.assertNotEqual( stickers.style_identity( style ), before )
        self.assertEqual( tuple( censor._load_stickers( style )[0][0, 0] ), ( 172, 172, 172, 255 ) )
        for _ in range( 2 ):
            self.assertEqual( self.pixel( style ), ( 172, 172, 172 ) )

    def test_explicit_order_and_sorted_folder_membership_both_count( self ):
        first = self.png( 'first.png', 25 )
        second = self.png( 'second.png', 50 )
        last = self.png( 'pack[1]/z.png', 200 )
        style = { 'type': 'sticker', 'dir': str( self.folder / 'pack[1]' ), 'images': [ first, second ] }
        reversed_style = dict( style, images=[ second, first ] )
        self.assertEqual( self.pixel( style, 0.1 ), ( 25, 25, 25 ) )
        self.assertEqual( self.pixel( reversed_style, 0.1 ), ( 50, 50, 50 ) )
        self.assertEqual( self.pixel( reversed_style, 0.5 ), ( 25, 25, 25 ) )
        self.assertEqual( self.pixel( style, 0.99 ), ( 200, 200, 200 ) )
        self.assertNotEqual( stickers.style_identity( style ), stickers.style_identity( reversed_style ) )

        before = stickers.style_identity( style )
        self.png( 'pack[1]/a.png', 150 )
        added = stickers.style_identity( style )
        self.assertNotEqual( before, added )
        self.assertEqual( self.pixel( style, 0.55 ), ( 150, 150, 150 ) )
        self.assertEqual( self.pixel( style, 0.99 ), ( 200, 200, 200 ) )
        self.png( 'pack[1]/a.png', 175 )
        replaced = stickers.style_identity( style )
        self.assertNotEqual( added, replaced )
        self.assertEqual( self.pixel( style, 0.55 ), ( 175, 175, 175 ) )
        os.remove( last )
        self.assertNotEqual( replaced, stickers.style_identity( style ) )
        self.assertEqual( self.pixel( style, 0.99 ), ( 175, 175, 175 ) )

    def test_missing_invalid_and_unreadable_asset_warn_and_recover( self ):
        path = self.png( 'asset.png', 120 )
        style = { 'type': 'sticker', 'images': [ path ] }
        good = stickers.style_identity( style )
        self.assertEqual( self.pixel( style ), ( 120, 120, 120 ) )
        saved = Path( path ).read_bytes()
        os.remove( path )
        with mock.patch.object( config, 'warn_once' ) as warn:
            self.assertNotEqual( good, stickers.style_identity( style ) )
            self.assertEqual( self.pixel( style ), ( 0, 0, 0 ) )
            self.assertTrue( any( path in args[0] and 'unreadable' in args[0] for args, _ in warn.call_args_list ) )
            self.assertTrue( any( 'falling back to a bar' in args[0] for args, _ in warn.call_args_list ) )

        Path( path ).write_bytes( b'invalid png' )
        self.assertEqual( self.pixel( style ), ( 0, 0, 0 ) )
        Path( path ).write_bytes( saved )
        real_open = open

        def deny_asset( filename, *args, **kwargs ):
            if filename == path:
                raise PermissionError( filename )
            return real_open( filename, *args, **kwargs )

        with mock.patch( 'builtins.open', side_effect=deny_asset ):
            self.assertNotEqual( good, stickers.style_identity( style ) )
            self.assertEqual( self.pixel( style ), ( 0, 0, 0 ) )
        self.assertEqual( good, stickers.style_identity( style ) )
        self.assertEqual( self.pixel( style ), ( 120, 120, 120 ) )

    def test_greyscale_transparent_and_opaque_pngs( self ):
        cases = (
            ( 'grey8.png', 160, 1, np.uint8, ( 160, 160, 160 ) ),
            ( 'grey16.png', 160 * 257, 1, np.uint16, ( 160, 160, 160 ) ),
            ( 'rgb16.png', ( 20 * 257, 100 * 257, 160 * 257 ), 3, np.uint16, ( 20, 100, 160 ) ),
            ( 'clear16.png', ( 110 * 257, 200 * 257, 240 * 257, 0 ), 4, np.uint16, ( 80, 80, 80 ) ),
            ( 'alpha16.png', ( 110 * 257, 200 * 257, 240 * 257, 32768 ), 4, np.uint16, ( 95, 140, 160 ) ),
            ( 'alpha8.png', ( 110, 200, 240, 128 ), 4, np.uint8, ( 95, 140, 160 ) ),
        )
        for name, value, channels, dtype, expected in cases:
            with self.subTest( name=name ):
                style = { 'type': 'sticker', 'images': [ self.png( name, value, channels=channels, dtype=dtype ) ] }
                self.assertEqual( self.pixel( style ), expected )

    def test_config_validation_reports_invalid_paths_before_sticker_io( self ):
        for field, value in ( ( 'images', None ), ( 'images', [ {} ] ), ( 'dir', [] ) ):
            with self.subTest( field=field, value=value ):
                self.use_style( { 'type': 'sticker', field: value } )
                with self.assertRaises( SystemExit ) as result:
                    config.validate_config()
                self.assertEqual( result.exception.code, 1 )
                problems = config._collect_validation_errors()
                self.assertIn( ( 'config.bad_type', "default_censor_style['%s']"%( field, ) ),
                               [ ( problem.code, problem.params.get( 'path' ) ) for problem in problems ] )

    def test_effective_styles_stay_configured_and_json_safe( self ):
        normal = [ { 'type': 'bar' }, { 'type': 'sticker', 'images': [ self.png( 'normal.png', 24 ) ] } ]
        overridden = { 'type': 'sticker', 'images': [ self.png( 'reverse.png', 172 ) ] }
        self.use_style( normal )

        def read_styles():
            return ( config.get_label_settings( LABEL )['censor_style'],
                     config.get_parts_to_blur()[LABEL]['censor_style'] )

        in_operation = stickers.snapshot_path_stickers( read_styles )
        reverse = { 'enabled': True, 'censor': { 'labels': [ LABEL ] } }
        reverse_override = { 'enabled': True, 'censor': { 'labels': [ LABEL ], 'overrides': {
            LABEL: { 'censor_style': overridden } } } }
        with mock.patch.object( stickers, '_snapshot_paths', side_effect=AssertionError( 'settings read a sticker' ) ):
            for block, expected in ( ( {}, normal ), ( reverse, normal ), ( reverse_override, overridden ) ):
                betaconfig.reverse = block
                config.invalidate_config_caches()
                for read in ( read_styles, in_operation ):
                    settings, table = read()
                    self.assertEqual( settings, expected )
                    self.assertEqual( json.loads( json.dumps( table ) ), expected )

    def test_data_root_move_preserves_key_and_observes_different_asset( self ):
        logical = '../resources/stickers/pack/a.png'
        first = self.folder / 'first'
        second = self.folder / 'second'
        self.png( 'first/resources/stickers/pack/a.png', 24 )
        self.png( 'second/resources/stickers/pack/a.png', 24 )
        style = { 'type': 'sticker', 'images': [ logical ], 'dir': '../resources/stickers/pack/' }
        self.use_style( style )
        with harness.environment( BETASUITE_DATA_ROOT=str( first ) ):
            before = cache.censor_key()
            self.assertEqual( self.pixel( style ), ( 24, 24, 24 ) )
        with harness.environment( BETASUITE_DATA_ROOT=str( second ) ):
            self.assertEqual( cache.censor_key(), before )
            self.assertEqual( self.pixel( style ), ( 24, 24, 24 ) )
            self.png( 'second/resources/stickers/pack/a.png', 172 )
            self.assertNotEqual( cache.censor_key(), before )
            self.assertEqual( self.pixel( style ), ( 172, 172, 172 ) )
            self.assertEqual( config.label_view( LABEL )['censor_style']['value'], style )
            self.assertEqual( betaconfig.default_censor_style, style )

    def test_preview_photo_and_video_use_current_style_variants( self ):
        path = self.png( 'look.png', 24 )
        style = { 'type': 'sticker', 'images': [ path ], 'weight': 2 }
        unused = { 'type': 'bar', 'weight': 0 }
        self.use_style( [ unused, style ] )
        cache_folder = str( self.folder / 'previews' )

        def outputs():
            looked = preview.preview( self.frame, self.raw, [ LABEL ], cache_dir=cache_folder )
            photo_path = photo.output_path( str( self.folder ), 'photo', '.png', photo.pixel_hash( self.frame ) )
            photo_boxes = preview.resolve( self.frame, self.raw, None, 0 )
            photo_pixels = photo.render( self.frame.copy(), [ self.raw ], photo_boxes, 64, 64 )
            video_boxes, _ = track.prepare_boxes_for_render( self.raw, 64, 64, style_seed='sticker' )
            video_pixels = censor.censor_img_for_boxes( self.frame.copy(), video_boxes )
            return looked, photo_path, photo_pixels, video_pixels

        before, before_path, before_photo, before_video = outputs()
        self.assertFalse( before['cached'] )
        self.assertTrue( outputs()[0]['cached'] )
        self.png( 'look.png', 172 )
        after, after_path, after_photo, after_video = outputs()
        self.assertFalse( after['cached'] )
        self.assertNotEqual( before['key'], after['key'] )
        self.assertNotEqual( before_path, after_path )
        for entry, picture, frame, value in ( ( before, before_photo, before_video, 24 ),
                                                ( after, after_photo, after_video, 172 ) ):
            for image in ( cv2.imread( entry['path'] ), picture, frame ):
                np.testing.assert_array_equal( image[32, 32], [ value ] * 3 )
        self.assertTrue( outputs()[0]['cached'] )

    def test_resolved_style_keeps_its_key_and_pixels_without_render_io( self ):
        path = self.png( 'pack/a.png', 24 )
        style = { 'type': 'sticker', 'dir': str( self.folder / 'pack' ), 'images': [ path ] }
        resolved = censor.resolve_censor_style( stickers.with_library( style, LABEL ) )
        identity = stickers.style_identity( resolved )
        self.assertEqual( self.pixel( resolved ), ( 24, 24, 24 ) )
        self.png( 'pack/a.png', 172 )
        replacement = censor.resolve_censor_style( stickers.with_library( style, LABEL ) )
        self.assertNotEqual( stickers.style_identity( replacement ), identity )
        with mock.patch( 'builtins.open', side_effect=AssertionError( 'render reads sticker bytes' ) ), \
                mock.patch( 'glob.glob', side_effect=AssertionError( 'render scans sticker folder' ) ):
            self.assertEqual( stickers.style_identity( resolved ), identity )
            self.assertEqual( self.pixel( resolved ), ( 24, 24, 24 ) )
            self.assertEqual( self.pixel( replacement ), ( 172, 172, 172 ) )

    def test_photo_uses_the_sticker_snapshot_that_named_the_output( self ):
        self.use_style( { 'type': 'sticker', 'images': [ self.png( 'look.png', 24 ) ] } )
        self.assertTrue( cv2.imwrite( str( self.folder / 'photo.png' ), self.frame ) )
        output = self.folder / 'output'
        output.mkdir()
        pixel_hash = photo.pixel_hash( self.frame )
        before = photo.output_path( str( output ), 'photo', '.png', pixel_hash )

        def detect( *_ ):
            self.png( 'look.png', 172 )
            return [ self.raw ], 0

        def run():
            return photo.process_one_photo( str( self.folder ), 'photo.png', str( output ),
                                            0, 1, None, mock.Mock() )

        with mock.patch.object( photo, 'raw_boxes_for_all_sizes', side_effect=detect ):
            self.assertEqual( run(), 'processed' )
        after = photo.output_path( str( output ), 'photo', '.png', pixel_hash )
        self.assertNotEqual( before, after )
        with mock.patch.object( photo, 'raw_boxes_for_all_sizes', return_value=( [ self.raw ], 0 ) ):
            self.assertEqual( run(), 'processed' )
            self.assertEqual( run(), 'skipped' )
        for path, value in ( ( before, 24 ), ( after, 172 ) ):
            np.testing.assert_array_equal( cv2.imread( path )[32, 32], [ value ] * 3 )

    def test_preview_key_and_boxes_share_the_same_sticker_snapshot( self ):
        self.use_style( { 'type': 'sticker', 'images': [ self.png( 'look.png', 24 ) ] } )

        def run( directory ):
            return preview.preview( self.frame, self.raw, [ LABEL ], cache_dir=str( self.folder / directory ) )

        before = run( 'before' )
        key = preview.preview_key

        def replace_before_key( *args, **kwargs ):
            self.png( 'look.png', 172 )
            return key( *args, **kwargs )

        with mock.patch.object( preview, 'preview_key', side_effect=replace_before_key ):
            during = run( 'during' )
        after = run( 'during' )
        self.assertEqual( during['key'], before['key'] )
        self.assertNotEqual( after['key'], before['key'] )
        for entry, value in ( ( during, 24 ), ( after, 172 ) ):
            np.testing.assert_array_equal( cv2.imread( entry['path'] )[32, 32], [ value ] * 3 )

    def test_reverse_preview_uses_the_snapshot_of_the_effective_override( self ):
        normal = { 'type': 'sticker', 'images': [ self.png( 'normal.png', 50 ) ] }
        asset = Path( self.png( 'reverse.png', 24 ) )
        override = { 'type': 'sticker', 'images': [ str( asset ) ] }
        self.use_style( normal )
        betaconfig.reverse = { 'enabled': True, 'frame_style': { 'type': 'bar', 'color': ( 0, 0, 0 ) },
                               'censor': { 'labels': [ LABEL ], 'overrides': { LABEL: { 'censor_style': override } } } }

        def run( directory ):
            return preview.preview( self.frame, self.raw, [ LABEL ], cache_dir=str( self.folder / directory ),
                                     mode=preview.REVERSE, frame=preview.FRAME_ON )

        initial = json.loads( json.dumps( cache.censor_identity() ) )
        initial_key = cache.censor_key()
        before = run( 'before' )
        key = preview.preview_key

        def replace_before_key( *args, **kwargs ):
            self.png( 'reverse.png', 172 )
            return key( *args, **kwargs )

        with mock.patch.object( preview, 'preview_key', side_effect=replace_before_key ):
            during = run( 'during' )
        after = run( 'during' )
        final = json.loads( json.dumps( cache.censor_identity() ) )
        style = final['labels'][LABEL]['censor_style']
        self.assertEqual( style, dict( override, path_contents={
            'images': [ hashlib.sha256( asset.read_bytes() ).hexdigest() ], 'dir': [] } ) )
        self.assertNotEqual( final, initial )
        self.assertNotEqual( cache.censor_key(), initial_key )
        self.assertEqual( during['key'], before['key'] )
        self.assertNotEqual( after['key'], before['key'] )
        for entry, value in ( ( during, 24 ), ( after, 172 ) ):
            pixels = cv2.imread( entry['path'] )
            np.testing.assert_array_equal( pixels[32, 32], [ value ] * 3 )
            np.testing.assert_array_equal( pixels[0, 0], [ 0 ] * 3 )

    def test_video_uses_the_named_sticker_snapshot_even_after_a_shot_cut( self ):
        self.use_style( [ { 'type': 'bar', 'weight': 0 },
                         { 'type': 'sticker', 'images': [ self.png( 'look.png', 24 ) ] } ] )
        betaconfig.move_completed_sources = False
        betaconfig.force_structure_profile = 'quick_cut'
        profile = betaconfig.detector_backend['nudenet_v3']['profiles']['variants']['quick_cut']
        profile['item_overrides'][LABEL]['style_min_dwell_seconds'] = 0
        ( self.folder / 'clip.mp4' ).write_bytes( b'synthetic source' )
        source = mock.Mock( width=64, height=64, vid_fps=10, num_frames=30, transcoded=False )
        scan = mock.Mock()
        scan.result.return_value = [ 0.03 ]
        detections = [ self.raw[0], dict( self.raw[0], t=1 / profile['video_censor_fps'] ) ]
        rendered = []

        def detect( *_ ):
            self.png( 'look.png', 172 )
            return detections

        def render( _source, boxes, _intermediate, final, *_args, **_kwargs ):
            # Render workers start with no snapshot scope of their own.
            worker = Context()
            with mock.patch( 'builtins.open', side_effect=AssertionError( 'render worker reads sticker bytes' ) ):
                pixels = [ worker.run( self.pixel, box['censor_style'], box['censor_sticker_seed'] )
                           for box in boxes ]
            rendered.append( ( final, pixels ) )
            return {}

        def run():
            return betatv.process_one_video( str( self.folder ), 'clip.mp4', str( self.folder ),
                                             0, 1, None, False, None, 'fast', mock.Mock() )

        observer = mock.Mock()
        with mock.patch.object( betatv.bu_video, 'open_video_source', return_value=source ), \
                mock.patch.object( betatv.bu_video, 'BackgroundShotCutScan', return_value=scan ), \
                mock.patch.object( betatv, 'detect_boxes_for_video', side_effect=detect ), \
                mock.patch.object( betatv.bu_render, 'render_video', side_effect=render ), \
                track.tracking_observer( observer ):
            self.assertEqual( run(), 'processed' )
            self.assertEqual( run(), 'processed' )
        self.assertEqual( observer.on_independent_style_resolve.call_count, 4 )
        ( before, old_pixels ), ( after, new_pixels ) = rendered
        self.assertNotEqual( before, after )
        self.assertEqual( old_pixels, [ ( 24, 24, 24 ) ] * 2 )
        self.assertEqual( new_pixels, [ ( 172, 172, 172 ) ] * 2 )

    @unittest.skipUnless( shutil.which( 'ffmpeg' ), 'ffmpeg is needed to encode the resume fixture' )
    def test_real_video_resume_only_reuses_chunks_for_the_same_sticker_content( self ):
        from tests.test_betatv_end_to_end import _build_clip

        asset = Path( self.png( 'look.png', 24 ) )
        original = asset.read_bytes()
        self.use_style( { 'type': 'sticker', 'images': [ str( asset ) ] } )
        betaconfig.move_completed_sources = False
        betaconfig.force_structure_profile = 'quick_cut'
        betaconfig.render_workers = 1
        betaconfig.render_chunk_seconds = 1
        betaconfig.render_verify_frame_counts = True
        betaconfig.encode_crf = 0
        _build_clip( str( self.folder / 'clip.mp4' ), seconds=2, width=64, height=64, with_audio=False )
        detections = [ dict( self.raw[0], t=index / 10 ) for index in range( 20 ) ]
        renderer = betatv.bu_render
        real_render = renderer.render_video
        trials = []
        completed = []

        def render( source, boxes, intermediate, final, *args, **kwargs ):
            trials.append( ( intermediate, final ) )
            result = real_render( source, boxes, intermediate, final, *args, **kwargs )
            completed.append( result )
            return result

        def interrupt_after_one( plans, render_one, *_args, **_kwargs ):
            self.assertEqual( len( plans ), 2 )
            self.assertEqual( render_one( plans[0] ), 10 )
            raise betatv.bu_signals.Interrupted()

        def run():
            return betatv.process_one_video( str( self.folder ), 'clip.mp4', str( self.folder ),
                                             0, 1, None, False, None, 'ultrafast', mock.Mock() )

        records = self.folder / 'keys'
        with mock.patch.object( betaconst, 'run_key_dir', str( records ) ), \
                mock.patch.object( betatv, 'detect_boxes_for_video', return_value=detections ), \
                mock.patch.object( renderer, 'render_video', side_effect=render ):
            old_key = cache.censor_key()
            json.dumps( cache.censor_identity() )
            with mock.patch.object( renderer, 'run_chunks', side_effect=interrupt_after_one ):
                with self.assertRaises( betatv.bu_signals.Interrupted ):
                    run()
            intermediate, final = trials[0]
            chunk = Path( cache.chunk_path_for( intermediate, 0 ) )
            self.assertTrue( chunk.is_file() )
            meta = Path( str( chunk ) + '.meta.json' )
            self.assertEqual( json.loads( meta.read_text( encoding='utf-8' ) ), {
                'index': 0, 'start_frame': 0, 'end_frame': 10, 'expected_frames': 10,
                'frames_written': 10, 'ended_at_eof': False } )
            self.assertFalse( Path( final ).exists() )

            self.png( 'look.png', 172 )
            new_key = cache.censor_key()
            self.assertNotEqual( new_key, old_key )
            self.assertEqual( run(), 'processed' )
            self.assertEqual( completed[0]['chunks_reused'], 0 )
            self.assertTrue( chunk.exists() )

            replacement = asset.read_bytes()
            asset.write_bytes( original )
            self.assertEqual( run(), 'processed' )
            self.assertEqual( completed[1]['chunks_reused'], 1 )
            self.assertEqual( trials[0], trials[2] )

        for key, path, content, value in ( ( old_key, final, original, 24 ),
                                            ( new_key, trials[1][1], replacement, 172 ) ):
            self.assertIn( '-c%s-'%( key, ), Path( path ).name )
            record = json.loads( ( records / ('censor-%s.json'%( key, )) ).read_text( encoding='utf-8' ) )
            self.assertEqual( record['identity']['labels'][LABEL]['censor_style'], {
                'type': 'sticker', 'images': [ str( asset ) ],
                'path_contents': { 'images': [ hashlib.sha256( content ).hexdigest() ], 'dir': [] } } )
            video = cv2.VideoCapture( path )
            try:
                for frame_index in range( 20 ):
                    ok, frame = video.read()
                    self.assertTrue( ok, path )
                    # The BGR to YUV and back conversion rounds channel values.
                    np.testing.assert_allclose( frame[32, 32], [ value ] * 3, atol=5, rtol=0,
                                                err_msg='frame %d'%( frame_index, ) )
                self.assertFalse( video.read()[0] )
            finally:
                video.release()
