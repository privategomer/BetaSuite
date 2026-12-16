"""Detection, retained activation and censorship are independent decisions."""

import random
import unittest
from itertools import product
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
from tests.test_person_windows import _raw
from tests.test_serve_changes import _PhotoChangesTest
from tests.test_serve_config import _ConfigEngineTest

FACE = 'face_femme'
FLAG = 'reverse.trigger.overrides.face_femme'
STYLE = 'reverse.censor.overrides.face_femme.censor_style'
INACTIVE = 'reverse.censor.inactive.face_femme'
LABELS = 'reverse.censor.labels'
PIXEL = { 'type': 'pixel', 'pattern': 'square', 'strength': 25 }
SETTINGS = { 'reverse.enabled': True, LABELS: [ FACE ], STYLE: PIXEL }


class TestSources( unittest.TestCase ):

    def setUp( self ):
        self.enterContext( config_harness.shipped() )
        self.addCleanup( random.setstate, random.getstate() )
        betaconfig.reverse.update( enabled=True, censor={ 'labels': [] } )
        self.trigger = betaconfig.reverse['trigger']
        self.raw = [ _raw( FACE, 20, 20, 40, 40, t=1.0, score=0.8 ) ]
        self.image = np.random.default_rng( 8 ).integers( 0, 256, ( 120, 160, 3 ), dtype=np.uint8 )

    def test_four_states_and_strict_detection_threshold( self ):
        for on, censor, score in product( (False, True), (False, True), (0.29, 0.30, 0.31, 0.80) ):
            with self.subTest( on=on, censor=censor, score=score ):
                self.trigger.update( labels=[ 'face_masc' ] if on else [ FACE ], overrides={ FACE: on } )
                betaconfig.reverse['censor'] = { 'labels': [ FACE ] if censor else [] }
                config.invalidate_config_caches()
                raw = [ dict( self.raw[0], score=score ) ]
                expected = on and score > 0.30
                self.assertEqual( [ 1.0 ] if expected else [], track.trigger_detection_times( raw, 160, 120 ) )
                self.assertEqual( float( expected ), still.frame_alpha( raw, [], 160, 120 ) )
                self.assertEqual( censor, FACE in reverse.censor_labels() )
                self.assertEqual( on, FACE in reverse.activation_labels() )
                self.assertEqual( on or censor, config.nothing_to_render_reason() is None )

    def test_retained_censor_bridges_hold_but_rejected_track_cannot_activate( self ):
        betaconfig.reverse['censor'] = { 'labels': [ FACE ], 'overrides': { FACE: {
            'min_track_hits': 2, 'min_prob': 0.2, 'time_safety': 1.6 } } }
        self.trigger.update( overrides={ FACE: True }, min_prob=0.85 )
        config.invalidate_config_caches()
        low = dict( self.raw[0], score=0.25 )
        rejected, _ = track.prepare_boxes_for_render( [ low ], 160, 120, sample_fps=10, style_seed=1 )
        self.assertEqual( [], rejected )
        self.assertEqual( [], reverse.render_plan_for_detections( [], 10, rejected ).timeline.intervals )
        raw = [ low, dict( low, t=1.1 ) ]
        boxes, _ = track.prepare_boxes_for_render( raw, 160, 120, sample_fps=10, style_seed=1 )
        self.assertEqual( 2, len( boxes ) )
        self.assertEqual( [], track.trigger_detection_times( raw, 160, 120 ) )
        self.assertGreater( boxes[-1]['end'], 1.6 )
        for on in ( True, False ):
            self.trigger['overrides'][FACE] = on
            plan = reverse.render_plan_for_detections( [], 10, boxes )
            self.assertEqual( float( on ), plan.frame_alpha( 1.65 ) )
            self.assertAlmostEqual( 0.5 if on else 0, plan.frame_alpha( boxes[-1]['end'] + 0.125 ) )
            self.assertIsNone( config.nothing_to_render_reason() )

    def test_window_visibility_and_detection_change_together_only_on_override( self ):
        window = { 'min_prob': 0.2, 'activates_background': True }
        betaconfig.reverse['windows'] = { FACE: window }
        self.trigger.update( labels=[ FACE ], overrides={ FACE: False } )
        config.invalidate_config_caches()
        boxes = still.still_boxes( [ self.raw ], 160, 120 )
        self.assertEqual( 1, len( boxes ) )
        self.assertEqual( 0, still.frame_alpha( self.raw, boxes, 160, 120 ) )
        self.assertIsNotNone( config.nothing_to_render_reason() )
        window['activates_background'] = False
        self.trigger['overrides'][FACE] = True
        self.assertEqual( 1, still.frame_alpha( self.raw, [], 160, 120 ) )
        self.assertEqual( 1, reverse.frame_alpha_for_still( [], boxes ) )
        self.trigger['overrides'].update( face_femme=False, face_masc=True )
        raw = self.raw + [ dict( self.raw[0], class_id='face_masc', x=100 ) ]
        visible = preview.render( self.image, boxes, raw, 'reverse' )
        covered = preview.render( self.image, [], raw, 'reverse' )
        np.testing.assert_array_equal( visible[35:45, 35:45], self.image[35:45, 35:45] )
        self.assertTrue( np.any( covered[35:45, 35:45] != visible[35:45, 35:45] ) )

    def test_activation_respects_detector_eligibility( self ):
        betaconfig.detector_backend['selected'] = 'retinanet_v2'
        self.trigger['overrides'] = { 'covered_armpits': True }
        config.invalidate_config_caches()
        self.assertIsNotNone( config.nothing_to_render_reason() )
        self.trigger['overrides'][FACE] = True
        self.assertIsNone( config.nothing_to_render_reason() )
        self.trigger['overrides'][FACE] = False
        self.assertIsNotNone( config.nothing_to_render_reason() )

    def test_cli_startup_accepts_independent_censor_or_trigger_only( self ):
        import betastare
        import betatv

        betaconfig.items_to_censor = []
        for on in ( False, True ):
            betaconfig.reverse['trigger']['overrides'] = { FACE: on }
            betaconfig.reverse['censor']['labels'] = [] if on else [ FACE ]
            config.invalidate_config_caches()
            for startup in ( betastare._parse_cli_args_and_validate_config, betatv._startup ):
                with mock.patch( 'sys.argv', [ 'run', '--reverse', 'on' ] ), \
                        mock.patch( 'betautils_signals.install_handler' ), mock.patch( 'builtins.input' ) as prompt:
                    startup()
                    prompt.assert_not_called()

    def test_noop_and_retained_only_key_changes( self ):
        betaconfig.reverse['censor']['labels'] = [ FACE ]
        self.trigger['labels'] = [ 'face_masc' ]
        for policy in ( 'passthrough', 'obscure' ):
            betaconfig.reverse['empty_frame'] = policy
            self.trigger.pop( 'overrides', None )
            before = store.current_keys()
            self.trigger['overrides'] = { 'face_masc': True, 'covered_breast': False }
            self.assertEqual( before, store.current_keys() )
            self.trigger['overrides'][FACE] = False
            expected = [ 'censor' ] if policy == 'passthrough' else []
            self.assertEqual( expected, store.moved( before, store.current_keys() ) )


class TestProcessing( _PhotoChangesTest ):

    def test_saved_face_changes_pixels_timeline_and_estimate( self ):
        self.ok( 'config.set', { 'values': SETTINGS } )
        original = estimate.context()
        raw = [ _raw( FACE, 60, 50, 50, 38, t=1.0, score=0.8 ) ]
        entry = { 'image': str( self.photo ), 'mode': 'reverse',
                  'boxes': [ dict( label=FACE, x=60, y=50, w=50, h=38 ) ] }
        for on in ( False, True ):
            change = self.ok( 'config.set', { 'values': { FLAG: on } } )
            self.assertEqual( [ 'censor' ], change['moves'] )
            with mock.patch.object( estimate, 'answer', wraps=estimate.answer ) as answer:
                reply = self.ok( 'job.estimate', { 'files': [ str( self.photo ) ] } )
            self.assertEqual( 'fresh', reply['files'][0]['detect_cache'] )
            ctx = answer.call_args.args[1]
            self.assertEqual( original['video_detection_keys'], ctx['video_detection_keys'] )
            for key in ( 'photo_censor_key', 'censor_key', 'video_censor_keys' ):
                self.assertEqual( on, original[key] == ctx[key] )
            boxes = still.still_boxes( [ raw ], 256, 256 )
            self.assertEqual( 'pixel', boxes[0]['censor_style']['type'] )
            times = track.trigger_detection_times( raw, 256, 256 )
            plan = reverse.render_plan_for_detections( times, 10, [ dict( boxes[0], start=1.0, end=2.5 ) ] )
            self.assertEqual( [ (0.9, 2.5) ] if on else [], plan.timeline.intervals )
            stats = {}
            result = photo.render( self.image.copy(), [ raw ], boxes, 256, 256, stats=stats )
            self.assertEqual( int( on ), stats['reverse_trigger_intervals'] )
            self.assertTrue( np.any( result[63:75, 75:90] != self.image[63:75, 75:90] ) )
            self.assertEqual( on, np.any( result[:, 180:] != self.image[:, 180:] ) )
            drawn, = self.ok( 'preview.look', { 'previews': [ entry ] } )['previews']
            np.testing.assert_array_equal( result, cv2.imread( drawn['path'] ) )
        self.assertEqual( [], self.ok( 'config.reset', { 'paths': [ FLAG ] } )['moves'] )
        self.assertEqual( [], self.ok( 'config.set', { 'values': { FLAG: True } } )['moves'] )

    def test_inactive_look_dry_run_and_saved_preview( self ):
        self.ok( 'config.set', { 'values': { **SETTINGS, FLAG: False } } )
        before = self.local_text()
        values = { LABELS: [], INACTIVE: { 'censor_style': PIXEL } }
        edit = { 'values': values, 'resets': [ STYLE ] }
        self.ok( 'config.set', dict( edit, dry_run=True, include_draft=True ) )
        entry = { 'image': str( self.photo ), 'mode': 'reverse',
                  'boxes': [ dict( label=FACE, x=60, y=50, w=50, h=38 ) ] }
        drawn, = self.ok( 'preview.look', { 'previews': [ entry ], 'overrides': values,
                                            'resets': [ STYLE ] } )['previews']
        np.testing.assert_array_equal( self.image, cv2.imread( drawn['path'] ) )
        self.assertEqual( before, self.local_text() )
        self.ok( 'config.set', edit )
        change = self.ok( 'config.set', { 'values': { INACTIVE: { 'censor_style': { 'type': 'bar' } } } } )
        self.assertEqual( [], change['moves'] )
        again, = self.ok( 'preview.look', { 'previews': [ entry ] } )['previews']
        self.assertEqual( drawn['key'], again['key'] )
        self.assertTrue( again['cached'] )

    def test_invalid_choices_and_active_or_dormant_overrides_are_rejected( self ):
        for path, value in ( ( FLAG, 1 ), ( FLAG, None ), ( FLAG, 'false' ),
                             ( 'reverse.trigger.overrides.unknown', True ), ( STYLE, PIXEL ),
                             ( INACTIVE, { 'censor_style': { 'type': 'show' } } ),
                             ( 'reverse.censor.inactive.unknown', { 'censor_style': PIXEL } ),
                             ( 'reverse.censor.inactive.exposed_breast', { 'censor_style': PIXEL } ),
                             ( INACTIVE, { 'min_prob': -1 } ), ( INACTIVE, { 'typo': 1 } ) ):
            with self.subTest( path=path, value=value ):
                self.refused( 'config.set', { 'values': { path: value } }, 'config.invalid' )

    def test_inherited_censor_transfers_on_normal_edits_only_change_the_normal_selection( self ):
        active = 'reverse.censor.overrides.face_femme.min_track_hits'
        remembered = { 'min_track_hits': 2, 'censor_style': PIXEL }
        self.ok( 'config.set', { 'values': { INACTIVE: remembered, 'reverse.trigger.labels': [ 'face_masc' ] } } )
        before = store.current_keys()
        self.ok( 'config.set', { 'values': { 'items_to_censor': [ FACE ], active: 2, STYLE: PIXEL },
                                 'resets': [ INACTIVE ] } )
        self.assertEqual( [ 'censor' ], store.moved( before, store.current_keys() ) )
        self.ok( 'config.set', { 'values': { 'items_to_censor': [ 'exposed_breast' ], INACTIVE: remembered },
                                 'resets': [ STYLE, active ] } )
        self.assertEqual( before, store.current_keys() )
        self.assertEqual( [ 'face_masc' ], reverse.settings()['trigger']['labels'] )

    def test_dispatch_and_resume_with_independent_censor( self ):
        self.raw[0]['class_id'] = FACE
        self.ok( 'config.set', { 'values': { **SETTINGS, FLAG: True } } )
        job = self.start_photo()
        self.ok( 'job.pause_all' )
        self.release.set()
        self.wait_state( job, 'paused' )
        self.ok( 'job.restart_with_changes', { 'mode': 'resume', 'values': { FLAG: False } } )
        self.wire.wait_for( lambda m: m.get( 'name' ) == 'config.applied', 'config.applied' )
        self.ok( 'job.resume_all' )
        self.assertEqual( 'completed', self.final_state( job )['state'] )
        output, = self.output.iterdir()
        result = cv2.imread( str( output ) )
        np.testing.assert_array_equal( self.image[:, 180:], result[:, 180:] )
        self.assertTrue( np.any( self.image != result ) )


class TestRestart( _ConfigEngineTest ):

    @protocol_schemas.needs_jsonschema
    def test_draft_apply_restart_reactivate_and_reset( self ):
        engine = self.engine()
        def request( command, **data ):
            reply = engine.request( command, data )
            self.assertTrue( reply['ok'], reply )
            protocol_schemas.validate_command_result( command, reply['data'] )
            return reply['data']

        def face( result ):
            return next( view for view in result['labels'] if view['label'] == FACE )

        request( 'config.set', values=SETTINGS )
        before = self.text()
        draft = request( 'config.set', values={ FLAG: False }, dry_run=True, include_draft=True )
        for source in ( 'triggers_effect', 'triggers_detection', 'triggers_retained' ):
            self.assertIs( face( draft['draft'] )[source], False )
        self.assertEqual( before, self.text() )
        request( 'config.set', values={ FLAG: False, LABELS: [], INACTIVE: { 'censor_style': PIXEL } },
                 resets=[ STYLE ] )
        engine = self.engine()
        saved = request( 'config.get', labels=True )
        rows = { row['path']: row['value'] for row in saved['settings'] }
        self.assertIs( rows[FLAG], False )
        self.assertNotIn( STYLE, rows )
        request( 'config.set', values={ LABELS: [ FACE ], STYLE: rows[INACTIVE]['censor_style'] },
                 resets=[ INACTIVE ] )
        restored = face( request( 'config.get', labels=True ) )
        self.assertFalse( restored['triggers_effect'] )
        self.assertEqual( PIXEL, restored['fields']['censor_style']['value'] )
        request( 'config.reset', paths=[ FLAG ] )
        inherited = face( request( 'config.get', labels=True ) )
        self.assertTrue( inherited['triggers_effect'] )
        self.assertTrue( inherited['triggers_detection'] )
        self.assertTrue( inherited['triggers_retained'] )
        request( 'config.set', values={ 'reverse.trigger.labels': [ 'face_masc' ] } )
        legacy = face( request( 'config.get', labels=True ) )
        self.assertFalse( legacy['triggers_detection'] )
        self.assertTrue( legacy['triggers_retained'] )
