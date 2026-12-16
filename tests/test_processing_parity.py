"""Processing decisions on identical synthetic detections, before video tracking."""

import copy
import os
import random
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

import betaconfig
import betaconst
import betautils_cache_paths as cache
import betautils_config as config
import betautils_config_store as store
import betautils_detector as detector
import betautils_hash as hashes
import betautils_person as person
import betautils_photo as photo
import betautils_preview as preview
import betautils_run_record as records
import betautils_serve_estimate as estimate
import betautils_still as still
import betautils_track as track
from tests import config_harness as harness
from tests.test_person_windows import _person, _raw
from tests.test_serve_changes import _PhotoChangesTest


class TestFrameDecisions( unittest.TestCase ):

    def setUp( self ):
        self.enterContext( harness.shipped() )
        self.tmp = self.enterContext( tempfile.TemporaryDirectory() )
        self.image = np.random.default_rng( 8 ).integers( 0, 256, ( 120, 160, 3 ), dtype=np.uint8 )
        self.backend = betaconfig.detector_backend['nudenet_v3']
        self.addCleanup( random.setstate, random.getstate() )

    def test_same_inputs_before_styles_and_tracking( self ):
        betaconfig.items_to_censor = [ 'exposed_breast', 'exposed_vulva', 'face_femme' ]
        self.backend['item_overrides']['exposed_vulva']['max_area_fraction'] = 0.02
        self.backend['item_overrides']['face_femme'] = { 'min_area_fraction': 0.01 }
        config.invalidate_config_caches()
        first = [
            _raw( 'exposed_breast', 8, 5, 20, 20, score=0.7 ),
            _raw( 'covered_breast', 8, 5, 20, 20, score=0.95 ),
            _raw( 'covered_vulva', 50, 60, 40, 40, score=0.8 ),
            _raw( 'face_femme', 100, 10, 2, 2 ),
            _raw( 'face_femme', 110, 30, 20, 20 ),
        ]
        second = [ dict( first[2], size=640, score=0.98 ),
                   dict( _raw( 'exposed_penis', 90, 85, 20, 20 ), size=640 ) ]
        raw = first + second
        before = copy.deepcopy( raw )
        random.seed( 23 )
        video, stats = track.prepare_tracking_inputs( raw, 160, 120 )
        self.assertEqual( ( 1, 1, 2, 1 ), ( stats['cross_size_deduped'], stats['promoted'],
                          stats['geometry_filtered'], stats['irrelevant_labels_dropped'] ) )
        self.assertEqual( [ 'face_femme', 'exposed_vulva' ], [ box['label'] for box in video ] )
        self.assertLess( video[1]['_raw_w'], 40 )
        self.assertEqual( 0.98, video[1]['score'] )
        # Compare the actual inputs to each style resolver, including its sticker draws.
        for path in ( 'photo', 'preview' ):
            with self.subTest( path=path ), mock.patch.object(
                    track, 'resolve_still_styles', side_effect=lambda boxes, *_: boxes ):
                observer = mock.Mock()
                with track.tracking_observer( observer ):
                    if path == 'photo':
                        boxes = still.still_boxes( [ first, second ], 160, 120, rng=random.Random( 23 ) )
                    else:
                        boxes = preview.resolve( self.image, raw, betaconfig.items_to_censor, 23 )
                self.assertEqual( video, boxes )
                observer.on_suppressed.assert_called_once_with(
                    first[0], 'exposed_breast<-covered_breast', first[1] )
                self.assertEqual( before, raw )
        self.assertEqual( [], preview.resolve( self.image, raw, [], 23 ) )

    def test_explicit_look_selection_controls_promotion_and_keeps_evidence( self ):
        betaconfig.items_to_censor = [ 'covered_vulva' ]
        raw = [ _raw( 'covered_vulva', 20, 20, 30, 30 ), _raw( 'exposed_penis', 90, 80, 12, 13 ) ]
        for label in ( 'exposed_vulva', 'covered_vulva' ):
            with self.subTest( label=label ):
                boxes = preview.resolve( self.image, raw, [ label ], 12 )
                self.assertEqual( [ label ], [ box['label'] for box in boxes ] )
        self.assertEqual( [], preview.resolve( self.image, raw[:1], [ 'exposed_vulva' ], 12 ) )

    def test_still_has_no_track_for_a_continuation_only_box( self ):
        betaconfig.items_to_censor = [ 'exposed_breast' ]
        self.backend['item_overrides']['exposed_breast'].update( min_prob=0.7, min_prob_continue=0.3 )
        config.invalidate_config_caches()
        raw = [ _raw( 'exposed_breast', 10, 20, 30, 30, score=0.7 ) ]
        candidates, _ = track.prepare_tracking_inputs( raw, 160, 120 )
        self.assertTrue( candidates[0]['provisional'] )
        self.assertEqual( [], still.still_boxes( [ raw ], 160, 120 ) )
        self.assertEqual( 1, len( still.still_boxes( [ [ dict( raw[0], score=0.71 ) ] ], 160, 120 ) ) )

    def test_trigger_only_detections_pass_the_video_filters_and_key_the_preview( self ):
        betaconfig.reverse.update( enabled=True, censor={ 'labels': [] },
                                   trigger={ 'labels': [ 'exposed_breast' ] } )
        self.backend['item_overrides']['exposed_breast'].update( min_area_fraction=0.01, min_prob=0.8 )
        config.invalidate_config_caches()
        raw = _raw( 'exposed_breast', 20, 20, 30, 30, score=0.31 )
        other = dict( raw, class_id='covered_breast', score=0.97 )
        observer = mock.Mock()
        for detections, active in ( ( [ raw, other ], False ), ( [ raw ], True ),
                                    ( [ dict( raw, w=2 ) ], False ), ( [ dict( raw, score=0.30 ) ], False ) ):
            with self.subTest( detections=detections ):
                with track.tracking_observer( observer ):
                    times = track.trigger_detection_times( detections, 160, 120 )
                    self.assertEqual( [ 0.0 ] if active else [], times )
                    rendered = photo.render( self.image.copy(), [ detections ], [], 160, 120 )
                self.assertEqual( active, np.any( rendered != self.image ) )
                primary = mock.Mock()
                with track.tracking_observer( primary ):
                    result = preview.preview( self.image, detections, [], mode='reverse', cache_dir=self.tmp )
                self.assertEqual( int( other in detections ), primary.on_suppressed.call_count )
                np.testing.assert_array_equal( rendered, cv2.imread( result['path'] ) )
        observer.on_suppressed.assert_not_called()
        forced = preview.preview( self.image, [], [], mode='reverse', frame='on', cache_dir=self.tmp )
        self.assertTrue( np.any( cv2.imread( forced['path'] ) != self.image ) )

    def test_preview_cache_distinguishes_trigger_with_identical_empty_render_boxes( self ):
        betaconfig.reverse.update( enabled=True, censor={ 'labels': [] }, trigger={ 'labels': [ 'face_femme' ] } )
        raw = [ _raw( 'face_femme', 12, 10, 20, 20 ) ]
        def draw( detections ):
            return preview.preview( self.image, detections, [], mode='reverse', cache_dir=self.tmp )
        clear, obscured = draw( [] ), draw( raw )
        self.assertFalse( clear['cached'] )
        self.assertFalse( obscured['cached'] )
        self.assertNotEqual( clear['key'], obscured['key'] )
        self.assertTrue( draw( raw )['cached'] )
        self.assertEqual( clear['key'], draw( [] )['key'] )
        np.testing.assert_array_equal( self.image, cv2.imread( clear['path'] ) )
        self.assertTrue( np.any( cv2.imread( obscured['path'] ) != self.image ) )

    def test_real_photo_mask_uses_independent_evidence_on_promoted_trigger( self ):
        betaconfig.reverse.update( enabled=True, censor={ 'labels': [] },
                                   trigger={ 'labels': [ 'exposed_vulva' ] },
                                   person_windows={ 'enabled': True } )
        self.backend['class_promotion']['exposed_vulva'][0]['require_rendered_target'] = False
        raw = [ _raw( 'covered_vulva', 90, 20, 20, 20 ), _raw( 'exposed_penis', 100, 70, 20, 20 ) ]
        people = [ _person( 0, 0, 60, 100 ) ]
        with mock.patch.object( person, 'persons_for_imgs', return_value=people ) as segment:
            for score, visible in ( ( 0.40, True ), ( 0.399, False ) ):
                with self.subTest( score=score ):
                    detections = raw + [ _raw( 'face_masc', 10, 20, 20, 20, score=score ) ]
                    self.assertEqual( [ 0.0 ], track.trigger_detection_times( detections, 160, 120 ) )
                    video = person.window_masks_for_video( [ 0.0 ], people, detections, 160, 120, 10 )
                    self.assertEqual( visible, video.mask_at( 0, 160, 120 ) is not None )
                    rendered = photo.render( self.image.copy(), [ detections ], [], 160, 120 )
                    self.assertTrue( np.any( rendered[:, 80:] != self.image[:, 80:] ) )
                    self.assertEqual( visible, np.array_equal( rendered[10:50, 10:40], self.image[10:50, 10:40] ) )
        self.assertEqual( 2, segment.call_count )


class TestEffectiveSettings( _PhotoChangesTest ):

    def test_automatic_preview_uses_the_runs_debug_boxes( self ):
        entry = { 'image': str( self.photo ), 'boxes': [
            dict( x=60, y=50, w=50, h=38, label='face_femme' ) ] }
        drawn, = self.ok( 'preview.look', { 'previews': [ entry ], 'overrides': { 'debug_mode': 1 } } )['previews']
        with store.overrides_applied( { ('debug_mode',): 1 } ):
            raw = preview.raw_detections( entry['boxes'], 256, 256 )
            boxes = still.still_boxes( [ raw ], 256, 256, rng=random.Random( 0 ) )
            self.assertEqual( 1, len( boxes ) )
            expected = photo.render( self.image.copy(), [ raw ], boxes, 256, 256 )
        np.testing.assert_array_equal( expected, cv2.imread( drawn['path'] ) )

    def test_unsupported_normal_selection_is_refused_by_both_cli_startups( self ):
        import betastare
        import betatv
        with store.overrides_applied( { ('items_to_censor',): [ 'covered_anus' ],
                                        ('detector_backend', 'selected'): 'retinanet_v2' } ):
            for startup in ( betastare._parse_cli_args_and_validate_config, betatv._startup ):
                with self.subTest( startup=startup ), mock.patch( 'sys.argv', [ 'run' ] ), \
                        mock.patch( 'betautils_signals.install_handler' ):
                    with self.assertRaises( SystemExit ) as stop:
                        startup()
                    self.assertEqual( 0, stop.exception.code )

    def test_authored_boxes_cannot_supply_an_unavailable_trigger( self ):
        entry = { 'image': str( self.photo ), 'boxes': [
            dict( x=60, y=50, w=50, h=38, label='covered_anus' ) ], 'mode': 'reverse' }
        settings = { 'reverse.trigger.labels': [ 'covered_anus' ], 'reverse.censor.labels': [] }
        for backend, active in ( ( 'retinanet_v2', False ), ( 'nudenet_v3', True ) ):
            with self.subTest( backend=backend ):
                settings['detector_backend.selected'] = backend
                drawn, = self.ok( 'preview.look', { 'previews': [ entry ], 'overrides': settings } )['previews']
                self.assertEqual( active, np.any( self.image != cv2.imread( drawn['path'] ) ) )
                self.assertEqual( entry['boxes'], drawn['boxes'] )

    def test_both_partial_photo_cache_orders_stay_out_of_fresh_rates( self ):
        self.release.set()
        self.detect.side_effect = self.real_detections
        sink = mock.Mock()
        self.server.jobs.runner.recorder = records.RunRecorder( [ sink ] )
        digest = photo.pixel_hash( self.image )
        for size in ( 320, 640 ):
            with self.subTest( cached_size=size ), mock.patch.object(
                    cache, 'PIC_HASH_DIR', str( Path( self.tmp, str( size ) ) ) ), \
                    mock.patch.object( betaconst, 'picture_path_censored', str( self.output / str( size ) ) ), \
                    mock.patch.object( detector.get_detector(), 'raw_boxes_for_img', return_value=self.raw ) as infer:
                path = cache.pic_hash_path_for( digest, size, betaconfig.global_min_prob, detector.selected_backend_name() )
                hashes.write_json( self.raw, path )
                job = self.submit( self.photo.name, overrides={
                    'detector_backend.nudenet_v3.picture_sizes': [ 320, 640 ] } )
                self.assertEqual( 1, self.final_state( job )['counts']['processed'] )
                self.assertEqual( 1, infer.call_count )
                self.assertEqual( 'partial', sink.record.call_args.args[0].timing['detect_cache'] )

    def test_promotion_availability_in_draft_and_saved_selection( self ):
        target = 'covered_anus'
        settings = { 'detector_backend.selected': 'retinanet_v2', 'items_to_censor': [ target ] }
        for mode, possible in ( ( 'any', True ), ( 'all', False ) ):
            rule = { 'from': 'exposed_breast', 'require_rendered_target': True, 'requires_mode': mode,
                     'requires': [ { 'label': label, 'overlap': 'anywhere' }
                                   for label in ( 'face_femme', 'covered_armpits' ) ] }
            settings['detector_backend.retinanet_v2.class_promotion'] = { target: rule }
            draft = self.ok( 'config.get', { 'labels': True, 'overrides': settings } )
            self.ok( 'config.set', { 'values': settings } )
            for result in ( draft, self.ok( 'config.get', { 'labels': True } ) ):
                view = next( item for item in result['labels'] if item['label'] == target )
                self.assertEqual( possible, view['available'] )
                self.assertEqual( possible, 'unavailable' not in view )
            if not possible:
                self.refused( 'job.submit', { 'files': [ str( self.photo ) ] }, 'job.nothing_to_render' )

    def test_trigger_promotion_gate_at_dispatch_for_each_medium( self ):
        self.release.set()
        settings = { 'detector_backend.selected': 'retinanet_v2', 'reverse.enabled': True,
                     'reverse.trigger.labels': [ 'covered_anus' ], 'reverse.censor.labels': [] }
        for gate in ( True, False ):
            settings['detector_backend.retinanet_v2.class_promotion'] = {
                'covered_anus': { 'from': 'exposed_breast', 'require_rendered_target': gate } }
            if gate:
                for file in ( str( self.photo ), self.files['a.mp4'] ):
                    self.refused( 'job.submit', { 'files': [ file ], 'overrides': settings }, 'job.nothing_to_render' )
            else:
                job = self.submit( 'a.mp4', self.photo.name, 'b.mp4', overrides=settings )
                self.assertEqual( 3, self.final_state( job )['counts']['processed'] )
                self.assertEqual( [ 'a.mp4', 'b.mp4' ], self.pipeline.started )
                output, = self.output.glob( '*.png' )
                self.assertTrue( np.any( cv2.imread( str( output ) ) != self.image ) )

    def test_saved_promotion_survives_resume_and_renders_the_same_draft( self ):
        settings = {
            'detector_backend.selected': 'retinanet_v2',
            'items_to_censor': [ 'covered_anus' ],
            'detector_backend.retinanet_v2.class_promotion': {
                'covered_anus': { 'from': 'exposed_breast', 'require_rendered_target': True } },
            'item_overrides.covered_anus.censor_style': { 'type': 'bar', 'color': [ 0, 0, 0 ] },
        }
        entry = { 'image': str( self.photo ), 'boxes': [
            dict( x=60, y=50, w=50, h=38, label='exposed_breast' ) ] }
        before = self.local_text()
        draft, = self.ok( 'preview.look', { 'previews': [ entry ], 'overrides': settings } )['previews']
        self.assertEqual( before, self.local_text() )
        self.ok( 'config.set', { 'values': settings } )
        saved, = self.ok( 'preview.look', { 'previews': [ entry ] } )['previews']
        self.assertEqual( draft['key'], saved['key'] )
        self.assertTrue( saved['cached'] )
        self.assertTrue( np.any( self.image != cv2.imread( draft['path'] ) ) )
        self.ok( 'job.pause_all' )
        job = self.submit( self.photo.name )
        self.release.set()
        self.ok( 'job.resume_all' )
        self.assertEqual( 1, self.final_state( job )['counts']['processed'] )
        result, = self.output.glob( '*.png' )
        np.testing.assert_array_equal( cv2.imread( draft['path'] ), cv2.imread( str( result ) ) )
        self.assertEqual( self.original, self.photo.read_bytes() )

    def test_estimate_uses_evaluated_detector_keys_after_live_settings_restore( self ):
        digest = photo.pixel_hash( self.image )
        # Keep the global floor fixed so only the captured backend key locates these files.
        with store.overrides_applied( { ('detector_backend', 'nudenet_v3', 'nms_iou'): 0.22 } ):
            ctx = estimate.context()
            size, = ctx['sizes']
            for path in ( cache.pic_hash_path_for( digest, size, ctx['min_prob'], ctx['backend'] ),
                          cache.box_hash_path_for( digest, size, ctx['sample_fps'], ctx['min_prob'], ctx['backend'] ) ):
                hashes.write_json( self.raw, path )
        for captured, expected in ( ( ctx, 'cached' ), ( estimate.context(), 'fresh' ) ):
            with self.subTest( expected=expected ):
                self.assertEqual( expected, estimate.photo_cache_state( digest, captured ) )
                self.assertEqual( expected, estimate.cache_state( digest, { 'duration': 10 }, captured ) )

    def test_estimate_uses_only_matching_fixed_preview_detections( self ):
        ctx = dict( estimate.context(), preview=True, preview_max=20, preview_start=5, preview_random=False )
        size, = ctx['sizes']
        facts = { 'duration': 100, 'fps': 30 }
        with mock.patch.object( cache, 'VID_HASH_DIR', self.tmp ):
            path = cache.box_hash_path_for( 'clip', size, ctx['sample_fps'], ctx['min_prob'], ctx['backend'],
                                            '-preview@5.0s+20.0s' )
            hashes.write_json( self.raw, path )
            self.assertEqual( 'cached', estimate.cache_state( 'clip', facts, ctx ) )
            for other in ( dict( ctx, preview_start=6 ), dict( ctx, preview=False ),
                           dict( ctx, preview_start=None, preview_random=True ) ):
                self.assertEqual( 'fresh', estimate.cache_state( 'clip', facts, other ) )

    def test_existing_unfiltered_photo_is_never_served_as_a_filtered_result( self ):
        self.release.set()
        self.output.mkdir()
        digest = photo.pixel_hash( self.image )
        sizes = detector.get_picture_sizes()
        old = Path( cache.picture_output_path( str( self.output ), self.photo.stem, '.png', digest,
                                               sizes, cache.detection_key(), cache.censor_key() ) )
        old.write_bytes( self.original )
        self.detect.side_effect = self.real_detections
        with mock.patch.object( detector.get_detector(), 'raw_boxes_for_img', return_value=self.raw ) as infer:
            for expected in ( 'processed', 'skipped' ):
                job = self.submit( self.photo.name )
                self.assertEqual( 1, self.final_state( job )['counts'][expected] )
                output, = [ event['output'] for event in self.events_named( 'job.file' )
                            if event['job'] == job and event.get( 'output' ) ]
                self.assertNotEqual( old, Path( output ) )
                self.assertTrue( np.any( self.image != cv2.imread( output ) ) )
            self.assertEqual( len( sizes ), infer.call_count )
        self.assertEqual( self.original, old.read_bytes() )
        keys = cache.parse_picture_output_basename( Path( output ).stem )
        self.assertEqual( cache.detection_key(), keys['detection_key'] )
        seen = estimate.answer( [ str( self.photo ) ], estimate.context(), [], lambda _: None,
                                lambda key: key == keys['censor_key'] )
        self.assertTrue( seen['look_seen'] )
        self.assertEqual( 'cached', seen['files'][0]['detect_cache'] )

    def test_unselected_suppressor_geometry_changes_render_keys_only( self ):
        baseline = store.current_keys()
        with store.overrides_applied( { ('item_overrides', 'covered_breast', 'min_area_fraction'): 0.1 } ):
            self.assertEqual( [ 'censor' ], store.moved( baseline, store.current_keys() ) )
        with store.overrides_applied( { ('item_overrides', 'covered_feet', 'min_area_fraction'): 0.1 } ):
            self.assertEqual( baseline, store.current_keys() )

    def test_unselected_trigger_and_person_geometry_changes_render_keys_only( self ):
        with store.overrides_applied( { ('reverse', 'enabled'): True, ('reverse', 'censor', 'labels'): [],
                                        ('reverse', 'trigger', 'labels'): [ 'covered_feet' ],
                                        ('reverse', 'person_windows', 'enabled'): True } ):
            baseline = store.current_keys()
            for label in ( 'covered_feet', 'face_femme', 'face_masc' ):
                with self.subTest( label=label ), store.overrides_applied(
                        { ('item_overrides', label, 'max_area_fraction'): 0.1 } ):
                    self.assertEqual( [ 'censor' ], store.moved( baseline, store.current_keys() ) )

    def test_first_matching_promotion_changes_the_render_key( self ):
        first, second = 'covered_anus', 'face_femme'
        results = {}
        for order in ( ( first, second ), ( second, first ) ):
            rules = { label: { 'from': 'exposed_breast' } for label in order }
            with store.overrides_applied( { ('items_to_censor',): [ first, second ],
                                            ('detector_backend', 'nudenet_v3', 'class_promotion'): rules } ):
                box, = still.still_boxes( [ self.raw ], 256, 256 )
                self.assertEqual( order[0], box['label'] )
                results[order[0]] = store.current_keys()
        self.assertEqual( [ 'censor' ], store.moved( results[first], results[second] ) )

    def test_short_random_previews_have_one_cacheable_slice( self ):
        ctx = dict( estimate.context(), preview=True, preview_max=20, preview_start=None, preview_random=True )
        size, = ctx['sizes']
        facts = { 'duration': 20, 'fps': 30 }
        with mock.patch.object( cache, 'VID_HASH_DIR', self.tmp ), \
                mock.patch.object( random, 'uniform', side_effect=AssertionError( 'estimates never draw a slice' ) ):
            path = cache.box_hash_path_for( 'clip', size, ctx['sample_fps'], ctx['min_prob'], ctx['backend'],
                                            '-preview+all' )
            self.assertEqual( 'fresh', estimate.cache_state( 'clip', facts, ctx ) )
            hashes.write_json( self.raw, path )
            for duration in ( 12, 20 ):
                with self.subTest( duration=duration ):
                    self.assertEqual( 'cached', estimate.cache_state( 'clip', dict( facts, duration=duration ), ctx ) )
            longer = dict( facts, duration=40 )
            self.assertEqual( ( 20, None ), estimate._video_window( longer, ctx ) )
            self.assertEqual( ( 20, '-preview@5.0s+20.0s' ),
                              estimate._video_window( longer, dict( ctx, preview_start=5 ) ) )
            self.assertEqual( ( 40, '-preview+all' ), estimate._video_window( longer, dict( ctx, preview_start=40 ) ) )

    def test_busy_estimate_pins_saved_start_and_random_mode_during_a_worker_override( self ):
        saved = { 'preview_start_seconds': 4, 'preview_random_slice': True }
        self.ok( 'config.set', { 'values': saved } )
        worker = { 'preview_start_seconds': 6, 'preview_random_slice': False }
        request = { 'files': [ self.files['a.mp4'] ],
                    'overrides': { 'preview_mode_enabled': True, 'preview_max_seconds': 8,
                                   'preview_start_seconds': 2, 'preview_random_slice': False } }
        facts = { 'duration': 60, 'fps': 30, 'width': 160, 'height': 120 }
        with mock.patch.object( estimate, 'stream_facts', return_value=facts ), \
                mock.patch.object( estimate, '_video_window', wraps=estimate._video_window ) as window, \
                mock.patch.object( estimate, 'maybe_probe' ):
            self.ok( 'job.estimate', request )
            idle = window.call_args.args[1]
            self.assertEqual( ( 2, False ), ( idle['preview_start'], idle['preview_random'] ) )
            job = self.start_photo( worker )
            self.assertEqual( ( 6, False ), ( betaconfig.preview_start_seconds, betaconfig.preview_random_slice ) )
            with mock.patch.object( store.ConfigStore, 'evaluate', side_effect=AssertionError( 'busy settings' ) ):
                self.ok( 'job.estimate', request )
            busy = window.call_args.args[1]
            self.assertEqual( ( 4, True ), ( busy['preview_start'], busy['preview_random'] ) )
            self.assertEqual( ( 8, '-preview@4.0s+8.0s' ), estimate._video_window( facts, busy ) )
            self.assertEqual( ( 6, False ), ( betaconfig.preview_start_seconds, betaconfig.preview_random_slice ) )
            self.release.set()
            self.assertEqual( 1, self.final_state( job )['counts']['processed'] )

    def test_invalid_preview_lengths_return_setting_errors_idle_and_busy( self ):
        facts = { 'duration': 60, 'fps': 30, 'width': 160, 'height': 120 }
        with mock.patch.object( estimate, 'stream_facts', return_value=facts ), \
                mock.patch.object( estimate, 'maybe_probe' ):
            for busy in ( False, True ):
                if busy:
                    self.ok( 'job.pause_all' )
                    self.submit( self.photo.name )
                for length in ( None, 0, -1, False, 'short', 10 ** 320 ):
                    with self.subTest( busy=busy, length=length ):
                        request = { 'files': [ self.files['a.mp4'] ],
                                    'overrides': { 'preview_mode_enabled': True, 'preview_max_seconds': length } }
                        problem, = self.refused( 'job.estimate', request, 'config.invalid' )['problems']
                        self.assertEqual( 'preview_max_seconds', problem['params']['path'] )
                        self.assertIn( problem['code'], ( 'config.bad_type', 'config.out_of_range' ) )

    def test_invalid_person_evidence_keeps_the_setting_error( self ):
        for bad in ( None, 42, [ {} ] ):
            with self.subTest( bad=bad ):
                request = { 'values': { 'reverse.enabled': True, 'reverse.person_windows.enabled': True,
                                        'reverse.person_windows.male_labels': bad } }
                problems = self.refused( 'config.set', request, 'config.invalid' )['problems']
                self.assertIn( 'reverse.person_windows.male_labels', [ p['params']['path'] for p in problems ] )

    def test_first_use_offers_the_effective_backends_viable_promotions( self ):
        import betautils_cli as cli
        import betautils_local as local
        path = Path( self.tmp, 'first.py' )
        args = cli.build_arg_parser( 'run' ).parse_args( [ '--backend', 'nudenet_v3' ] )
        promotion = { 'covered_anus': { 'from': 'exposed_breast', 'require_rendered_target': True } }
        with mock.patch.dict( os.environ, { 'BETASUITE_DETECTOR_BACKEND_OVERRIDE': 'retinanet_v2' } ), \
                mock.patch.object( local, 'LOADED', local.LocalConfig( str( path ) ) ), \
                mock.patch( 'sys.stdin.isatty', return_value=True ), \
                mock.patch( 'builtins.input', side_effect=[ 'covered_armpits', 'covered_anus', 'None' ] ) as ask, \
                store.overrides_applied( { ('items_to_censor',): [],
                                           ('detector_backend', 'retinanet_v2', 'class_promotion'): promotion } ), \
                mock.patch.object( local, 'configured_path', return_value=str( path ) ):
            cli.ensure_censor_selection( args )
        self.assertEqual( 2, ask.call_count )
        self.assertIn( "items_to_censor = ['covered_anus']", path.read_text( encoding='utf-8' ) )
