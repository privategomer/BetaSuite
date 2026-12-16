"""Reverse activation follows retained Show boxes and independent trigger detections."""

import os
import random
import shutil
import unittest
from unittest import mock

import cv2
import numpy as np

import betaconfig
import betautils_config as config
import betautils_config_store as store
import betautils_photo as photo
import betautils_preview as preview
import betautils_reverse as reverse
import betautils_serve_estimate as estimate
import betautils_still as still
import betautils_track as track
from tests import config_harness, protocol_schemas
from tests.test_betatv_end_to_end import _build_clip
from tests.test_person_windows import _person, _raw
from tests.test_photo_jobs import PhotoHarness, _photo
from tests.test_serve_changes import _PhotoChangesTest


FLAG = 'reverse.windows.face_masc.activates_background'


class TestActivation( unittest.TestCase ):

    def setUp( self ):
        self.enterContext( config_harness.shipped() )
        self.addCleanup( random.setstate, random.getstate() )
        self.window = { 'min_prob': 0.18, 'min_track_hits': 2, 'activates_background': True }
        betaconfig.reverse.update( enabled=True, windows={ 'face_masc': self.window },
                                   censor={ 'labels': [] } )
        config.invalidate_config_caches()
        self.hit = _raw( 'face_masc', 20, 20, 24, 24, t=1.0, score=0.22 )
        self.image = np.random.default_rng( 21 ).integers( 0, 256, ( 120, 160, 3 ), dtype=np.uint8 )

    def video( self, raw ):
        boxes, _ = track.prepare_boxes_for_render( raw, 160, 120, sample_fps=10, style_seed=42 )
        times = track.trigger_detection_times( raw, 160, 120 )
        return boxes, reverse.render_plan_for_detections( times, 10, boxes )

    def test_retained_below_trigger_floor_across_media( self ):
        raw = [ self.hit, dict( self.hit, t=1.1 ) ]
        self.assertEqual( [], track.trigger_detection_times( raw, 160, 120 ) )
        boxes, plan = self.video( raw )
        self.assertEqual( 2, len( boxes ) )
        start, end = boxes[0]['start'], boxes[-1]['end']
        self.assertEqual( [ ( start, end + 0.5 ) ], plan.timeline.intervals )
        self.assertAlmostEqual( 0.5, plan.frame_alpha( start - 0.125 ) )
        self.assertEqual( 1.0, plan.frame_alpha( end + 0.5 ) )
        self.assertAlmostEqual( 0.5, plan.frame_alpha( end + 0.625 ) )
        still_boxes = still.still_boxes( [ raw[:1] ], 160, 120 )
        self.assertEqual( 1, len( still_boxes ) )
        result = photo.render( self.image.copy(), [ raw[:1] ], still_boxes, 160, 120 )
        self.assertTrue( np.any( self.image[:, 80:] != result[:, 80:] ) )
        np.testing.assert_array_equal( self.image[28:36, 28:36], result[28:36, 28:36] )
        np.testing.assert_array_equal( result, preview.render( self.image, still_boxes, raw[:1], mode='reverse' ) )

    def test_no_activation_for_a_rejected_track_or_continuation_only_still( self ):
        boxes, plan = self.video( [ self.hit ] )
        self.assertEqual( [], boxes )
        self.assertEqual( [], plan.timeline.intervals )
        self.window.update( min_prob=0.25, min_prob_continue=0.18 )
        config.invalidate_config_caches()
        raw = [ self.hit ]
        boxes = still.still_boxes( [ raw ], 160, 120 )
        self.assertEqual( [], boxes )
        self.assertEqual( 0.0, still.frame_alpha( raw, boxes, 160, 120 ) )
        np.testing.assert_array_equal( self.image, preview.render( self.image, boxes, raw, 'reverse' ) )
        self.assertTrue( np.any( self.image != preview.render( self.image, boxes, raw, 'reverse', 'on' ) ) )

    def test_unretained_show_is_not_an_implicit_detection_trigger( self ):
        self.window['min_prob'] = 0.8
        config.invalidate_config_caches()
        raw = [ dict( self.hit, score=0.45 ) ]
        self.assertEqual( [], still.still_boxes( [ raw ], 160, 120 ) )
        self.assertEqual( [], track.trigger_candidates( raw, 160, 120 ) )
        self.assertEqual( [], list( reverse.qualifying_triggers( raw ) ) )
        self.assertEqual( 0.0, still.frame_alpha( raw, [], 160, 120 ) )
        self.assertEqual( [], self.video( raw )[1].timeline.intervals )
        betaconfig.reverse['trigger']['labels'] = [ 'face_masc' ]
        self.assertEqual( raw, track.trigger_candidates( raw, 160, 120 ) )
        self.assertEqual( raw, list( reverse.qualifying_triggers( raw ) ) )
        self.assertEqual( 1.0, still.frame_alpha( raw, [], 160, 120 ) )

    def test_geometry_rejection_and_suppression_precede_show_activation( self ):
        self.window.update( min_area_fraction=0.02 )
        config.invalidate_config_caches()
        tiny = dict( self.hit, w=2, h=2, score=0.9 )
        self.assertEqual( [], still.still_boxes( [ [ tiny ] ], 160, 120 ) )
        self.assertEqual( [], self.video( [ tiny, dict( tiny, t=1.1 ) ] )[1].timeline.intervals )
        betaconfig.reverse['windows'] = { 'exposed_breast': { 'activates_background': True } }
        config.invalidate_config_caches()
        pair = [ dict( self.hit, class_id='exposed_breast', score=0.7 ),
                 dict( self.hit, class_id='covered_breast', score=0.95 ) ]
        self.assertTrue( still.still_boxes( [ pair[:1] ], 160, 120 ) )
        self.assertEqual( [], still.still_boxes( [ pair ], 160, 120 ) )
        self.assertEqual( 0.0, still.frame_alpha( pair, [], 160, 120 ) )

    def test_opt_out_keeps_trigger_threshold_and_censored_boxes( self ):
        self.window.update( activates_background=False, min_prob=0.8 )
        betaconfig.reverse['trigger']['labels'] = [ 'face_masc' ]
        betaconfig.reverse['censor']['labels'] = [ 'exposed_breast' ]
        config.invalidate_config_caches()
        for score, active in ( ( 0.3, False ), ( 0.31, True ) ):
            raw = [ dict( self.hit, score=score ) ]
            self.assertEqual( [], still.still_boxes( [ raw ], 160, 120 ) )
            self.assertEqual( float( active ), still.frame_alpha( raw, [], 160, 120 ) )
            self.assertEqual( active, bool( self.video( raw )[1].timeline.intervals ) )
        censored = dict( label='exposed_breast', start=1.0, end=2.0 )
        self.assertEqual( 1.0, reverse.frame_alpha_for_still( [], [ censored ] ) )
        self.assertEqual( [ ( 1.0, 2.0 ) ],
                          reverse.render_plan_for_detections( [], 10, [ censored ] ).timeline.intervals )

    def test_person_vote_remains_independent_of_show_activation( self ):
        betaconfig.reverse['person_windows']['enabled'] = True
        self.assertEqual( 0.40, reverse.settings()['person_windows']['evidence_min_prob'] )
        with mock.patch( 'betautils_person.persons_for_imgs', return_value=[ _person( 0, 0, 70, 110 ) ] ) as segment:
            for score, visible in ( ( 0.22, False ), ( 0.41, True ) ):
                raw = [ dict( self.hit, t=0, score=score ) ]
                boxes = still.still_boxes( [ raw ], 160, 120 )
                out = photo.render( self.image.copy(), [ raw ], boxes, 160, 120 )
                self.assertEqual( visible, np.array_equal( out[70:90, 20:40], self.image[70:90, 20:40] ) )
            self.assertEqual( 2, segment.call_count )

    def test_legacy_and_inactive_keys_and_estimates( self ):
        active = estimate.context()
        self.window['activates_background'] = False
        inactive = estimate.context()
        self.assertEqual( inactive['video_detection_keys'], active['video_detection_keys'] )
        for key in ( 'photo_censor_key', 'censor_key' ):
            self.assertNotEqual( active[key], inactive[key] )
        self.assertIsNotNone( config.nothing_to_render_reason() )
        del self.window['activates_background']
        for key in ( 'photo_censor_key', 'censor_key' ):
            self.assertEqual( inactive[key], estimate.context()[key] )
        betaconfig.reverse['enabled'] = False
        normal = store.current_keys()
        self.window['activates_background'] = True
        self.assertEqual( normal, store.current_keys() )

    def test_obscure_does_not_rekey_pixels_when_only_activation_changes( self ):
        betaconfig.reverse['empty_frame'] = 'obscure'
        before = store.current_keys()
        self.window['activates_background'] = False
        self.assertEqual( before, store.current_keys() )
        self.assertIsNone( config.nothing_to_render_reason() )

    def test_visible_opt_out_and_non_show_look_cannot_activate( self ):
        boxes = still.still_boxes( [ [ self.hit ] ], 160, 120 )
        self.assertEqual( 1, len( boxes ) )
        debug_box = dict( boxes[0], censor_style={ 'type': 'debug' } )
        self.assertEqual( 0.0, reverse.frame_alpha_for_still( [], [ debug_box ] ) )
        self.window['activates_background'] = False
        self.assertEqual( 0.0, reverse.frame_alpha_for_still( [], boxes ) )
        self.assertEqual( [], reverse.render_plan_for_detections( [], 10, boxes ).timeline.intervals )
        betaconfig.reverse['trigger']['labels'] = [ 'face_masc' ]
        self.assertEqual( 1.0, still.frame_alpha( [ dict( self.hit, score=0.4 ) ], boxes, 160, 120 ) )

    def test_both_cli_startups_accept_a_show_only_selection( self ):
        import betastare
        import betatv

        betaconfig.items_to_censor = []
        betaconfig.reverse['censor']['labels'] = None
        for startup in ( betastare._parse_cli_args_and_validate_config, betatv._startup ):
            with self.subTest( startup=startup ), mock.patch( 'sys.argv', [ 'run', '--reverse', 'on' ] ), \
                    mock.patch( 'betautils_signals.install_handler' ), mock.patch( 'builtins.input' ) as prompt:
                startup()
                prompt.assert_not_called()

    def test_validation_and_startup( self ):
        self.assertEqual( [], config._collect_validation_errors() )
        self.assertIsNone( config.nothing_to_render_reason() )
        self.assertFalse( any( 'nothing can trigger' in w for w in config._collect_validation_warnings() ) )
        for invalid in ( 1, 'true', None ):
            self.window['activates_background'] = invalid
            errors = config._collect_validation_errors()
            self.assertIn( FLAG, [ error.params['path'] for error in errors ] )


class TestActivationSettings( _PhotoChangesTest ):

    def test_edit_and_reset_preserve_the_window_and_explicit_triggers( self ):
        settings = { 'reverse.enabled': True, 'reverse.censor.labels': [],
                     'reverse.trigger.labels': [ 'face_femme' ], 'reverse.windows.face_masc.min_prob': 0.18 }
        self.ok( 'config.set', { 'values': settings } )
        before = self.local_text()
        entry = { 'image': str( self.photo ), 'mode': 'reverse', 'boxes': [
            dict( x=60, y=50, w=50, h=38, label='face_masc' ) ] }

        def draw( **options ):
            result, = self.ok( 'preview.look', { 'previews': [ entry ], **options } )['previews']
            return result

        legacy = draw()
        np.testing.assert_array_equal( self.image, cv2.imread( legacy['path'] ) )
        draft = self.ok( 'config.set', { 'values': { FLAG: True }, 'dry_run': True, 'include_draft': True } )
        self.assertEqual( [ 'censor' ], draft['moves'] )
        self.assertTrue( next( row['value'] for row in draft['draft']['settings'] if row['path'] == FLAG ) )
        face = next( view for view in draft['draft']['labels'] if view['label'] == 'face_masc' )
        self.assertTrue( face['activates_background'] )
        active = draw( overrides={ FLAG: True } )
        self.assertTrue( np.any( self.image != cv2.imread( active['path'] ) ) )
        self.assertEqual( before, self.local_text() )
        self.ok( 'config.set', { 'values': { FLAG: True } } )
        self.assertTrue( draw()['cached'] )
        self.assertEqual( active['key'], draw()['key'] )
        self.assertEqual( legacy['key'], draw( resets=[ FLAG ] )['key'] )
        self.ok( 'config.reset', { 'paths': [ FLAG ] } )
        self.assertEqual( legacy['key'], draw()['key'] )
        saved = self.ok( 'config.get', { 'paths': list( settings ), 'labels': True } )
        face = next( view for view in saved['labels'] if view['label'] == 'face_masc' )
        self.assertTrue( face['window'] )
        self.assertFalse( face['activates_background'] )
        self.assertEqual( settings, { row['path']: row['value'] for row in saved['settings'] } )

    @protocol_schemas.needs_jsonschema
    def test_window_activation_is_a_boolean_on_the_wire( self ):
        from jsonschema import ValidationError

        values = { 'reverse.enabled': True, FLAG: False }
        saved = self.ok( 'config.get', { 'overrides': values, 'labels': True } )
        protocol_schemas.validate_command_result( 'config.get', saved )
        face = next( view for view in saved['labels'] if view['label'] == 'face_masc' )
        self.assertIs( face['activates_background'], False )
        face['activates_background'] = 0
        with self.assertRaises( ValidationError ):
            protocol_schemas.validate_command_result( 'config.get', saved )

    def test_resume_rechecks_saved_activation_before_inference( self ):
        self.ok( 'config.set', { 'values': {
            'reverse.enabled': True, 'reverse.censor.labels': [], FLAG: True } } )
        job = self.start_photo()
        self.ok( 'job.pause_all' )
        self.release.set()
        self.wait_state( job, 'paused' )
        self.ok( 'job.restart_with_changes', { 'mode': 'resume', 'values': { FLAG: False } } )
        self.wire.wait_for( lambda m: m.get( 'name' ) == 'config.applied', 'config.applied' )
        self.ok( 'job.resume_all' )
        self.assertEqual( 'job.nothing_to_render', self.final_state( job )['code'] )
        self.detect.assert_not_called()

    def test_promoted_show_dispatch_and_resume_with_unavailable_explicit_trigger( self ):
        flag = 'reverse.windows.covered_anus.activates_background'
        settings = { 'reverse.enabled': True, 'reverse.censor.labels': [], 'detector_backend.selected': 'retinanet_v2',
                     'reverse.trigger.labels': [ 'covered_armpits' ], flag: True }
        for path in ( self.files['a.mp4'], str( self.photo ) ):
            self.refused( 'job.submit', { 'files': [ path ], 'overrides': settings }, 'job.nothing_to_render' )
        settings['detector_backend.retinanet_v2.class_promotion'] = {
            'covered_anus': { 'from': 'exposed_breast', 'require_rendered_target': True } }
        self.ok( 'job.pause_all' )
        job = self.submit( self.photo.name, 'a.mp4', overrides=settings )
        self.release.set()
        self.ok( 'job.resume_all' )
        self.assertEqual( 2, self.final_state( job )['counts']['processed'] )
        photo_event, video_event = [ data for data in self.events_named( 'job.file' ) if data['state'] == 'processed' ]
        self.assertEqual( 1, photo_event['reverse']['trigger_intervals'] )
        self.assertNotIn( 'reverse', video_event )  # The stub video pipeline has no measurement.
        self.assertTrue( np.any( cv2.imread( photo_event['output'] ) != self.image ) )
        self.assertNotIn( 'activates_background', self.local_text() )


class TestActivationEvents( PhotoHarness ):

    def setUp( self ):
        super().setUp()
        self.enterContext( mock.patch.object( betaconfig, 'reverse', {
            'enabled': True, 'censor': { 'labels': [] },
            'windows': { 'face_masc': { 'activates_background': True, 'min_prob': 0.18 } },
        } ) )
        config.invalidate_config_caches()
        self.detector.label = 'face_masc'
        self.detector.score = 0.22
        _photo( os.path.join( self.uncensored, 'still.png' ) )

    def run_files( self, *names ):
        self.recorder.events.clear()
        self.runner.run( self.job( *names ) )
        files = self.recorder.of( 'job.file' )
        for data in files:
            if protocol_schemas.HAVE_JSONSCHEMA:
                protocol_schemas.validate_event_data( 'job.file', data )
            if data['state'] != 'processed':
                self.assertNotIn( 'reverse', data )
        return [ data for data in files if data['state'] != 'started' ]

    @unittest.skipUnless( shutil.which( 'ffmpeg' ), 'needs a synthetic video' )
    def test_real_video_and_photo_events_and_cached_skips( self ):
        _build_clip( os.path.join( self.uncensored, 'clip.mp4' ) )
        names = ( 'clip.mp4', 'still.png' )
        measured = self.run_files( *names )
        self.assertEqual( [ { 'trigger_intervals': 1, 'empty_frame': 'passthrough' } ] * 2,
                          [ data['reverse'] for data in measured ] )
        skipped = self.run_files( *names )
        self.assertEqual( [ 'skipped', 'skipped' ], [ data['state'] for data in skipped ] )
        self.assertEqual( [ d['output'] for d in measured ], [ d['output'] for d in skipped ] )

    @unittest.skipUnless( shutil.which( 'ffmpeg' ), 'needs a synthetic video' )
    def test_preview_video_reports_measured_zero( self ):
        self.detector.score = 0.16
        self.enterContext( mock.patch.multiple( betaconfig, preview_mode_enabled=True,
                                                preview_start_seconds=0.0, preview_max_seconds=1 ) )
        _build_clip( os.path.join( self.uncensored, 'clip.mp4' ) )
        event, = self.run_files( 'clip.mp4' )
        self.assertEqual( { 'trigger_intervals': 0, 'empty_frame': 'passthrough' }, event['reverse'] )

    def test_zero_is_measured_before_empty_frame_policy( self ):
        self.detector.score = 0.16
        for policy, notice in (
            ( 'passthrough', 'The whole-picture effect stayed off. Individual censors still apply.' ),
            ( 'obscure', 'The reverse.empty_frame setting (obscure) kept the whole-picture effect on.' ),
        ):
            betaconfig.reverse['empty_frame'] = policy
            with mock.patch.object( self.logger, 'info', wraps=self.logger.info ) as info:
                data, = self.run_files( 'still.png' )
            self.assertEqual( { 'trigger_intervals': 0, 'empty_frame': policy }, data['reverse'] )
            self.assertTrue( any( '0 qualifying trigger intervals' in str( call ) for call in info.call_args_list ) )
            self.assertEqual( [ notice ], [ call.args[2] for call in info.call_args_list
                                           if call.args[0].startswith( 'reverse: 0 qualifying trigger intervals' ) ] )
            before = cv2.imread( os.path.join( self.uncensored, 'still.png' ) )
            self.assertEqual( policy == 'passthrough', np.array_equal( before, cv2.imread( data['output'] ) ) )

    def test_failed_and_normal_files_have_no_count( self ):
        with mock.patch.object( photo, '_write', side_effect=OSError( 'write failed' ) ):
            failed, = self.run_files( 'still.png' )
        self.assertEqual( 'failed', failed['state'] )
        betaconfig.reverse['enabled'] = False
        config.invalidate_config_caches()
        normal, = self.run_files( 'still.png' )
        self.assertEqual( 'processed', normal['state'] )
        self.assertNotIn( 'reverse', normal )

    @protocol_schemas.needs_jsonschema
    def test_protocol_rejects_invalid_measurements( self ):
        from jsonschema import ValidationError

        event = dict( job='job', file=0, state='processed' )
        protocol_schemas.validate_event_data( 'job.file', event )
        for state in ( 'started', 'failed', 'skipped' ):
            invalid = dict( event, state=state, reverse=dict( trigger_intervals=0, empty_frame='obscure' ) )
            with self.assertRaises( ValidationError ):
                protocol_schemas.validate_event_data( 'job.file', invalid )
        for count in ( -1, 0.5, None, False ):
            event['reverse'] = dict( trigger_intervals=count, empty_frame='obscure' )
            with self.assertRaises( ValidationError ):
                protocol_schemas.validate_event_data( 'job.file', event )
