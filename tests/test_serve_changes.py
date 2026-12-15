"""
test_serve_changes.py - settings changed while jobs run: apply after
the jobs, pause and apply, cancel and queue again (betautils_serve_changes).

What each test prevents:
  - a change made while a job runs being lost, or written under the
    running job (which reads the settings as it goes)
  - a change that would not pass being accepted to wait, or one that no
    longer passes being written later without telling the client
  - waiting changes lost by an engine restart, or written twice
  - "pause and apply" writing before the job has paused, or leaving it
    paused; "start again" losing a job's remaining files or overrides
  - answers and events drifting from protocol/v1's schemas
"""

import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np

import betaconfig
import betaconst
import betautils_cache_paths as bu_cache
import betautils_config as bu_config
import betautils_config_store as bu_store
import betautils_detector as bu_detector
import betautils_hash as bu_hash
import betautils_local as bu_local
import betautils_photo as bu_photo
import betautils_preview as bu_preview
import betautils_protocol as bu_proto
import betautils_queue_store as bu_queue_store
import betautils_reverse as bu_reverse
import betautils_serve_catalog as bu_serve_catalog
import betautils_serve_changes as bu_changes
import betautils_serve_config as bu_serve_config
import betautils_serve_estimate as bu_serve_estimate
import betautils_serve_job as bu_serve_job
import betautils_signals as bu_signals
from betautils_still import still_boxes
from detectors import retinanet_v2

from tests import config_harness as harness
from tests import protocol_schemas as schemas
from tests.test_serve_job import _QueueTest, WAIT


class _ChangesTest( _QueueTest ):

    def setUp( self ):
        super().setUp()
        # The shipped config, whatever earlier tests left (as test_serve_config does).
        shipped = harness.shipped()
        shipped.__enter__()
        self.addCleanup( shipped.__exit__, None, None, None )
        self.local = os.path.join( self.tmp, 'betaconfig_local.py' )
        bu_serve_config._STORE = bu_store.ConfigStore( path=self.local )
        self.addCleanup( bu_serve_config.reset_store_for_tests )
        self.server.pending = bu_changes.Pending( path=os.path.join( self.tmp, 'state', 'pending_config.json' ) )

    def local_text( self ):
        try:
            with open( self.local, 'r', encoding='utf-8' ) as handle:
                return handle.read()
        except OSError:
            return ''

    def events_named( self, name ):
        return [ m['data'] for m in self.wire.events() if m['name'] == name ]

    def hold_running( self, *names ):
        """A job that is running and waits for the test to release each step."""
        self.pipeline.auto = False
        job = self.submit( *names )
        self.wait_state( job, 'running' )
        return job

    def let_run( self ):
        self.pipeline.auto = True
        for _ in range( 50 ):
            self.pipeline.release.release()


class TestBusyLabels( _ChangesTest ):

    def test_snapshot_preserves_saved_labels_through_queue_states( self ):
        self.ok( 'config.set', { 'values': {
            'detector_backend.selected': 'retinanet_v2', 'items_to_censor': [ 'exposed_breast' ],
        } } )
        query = { 'paths': [ 'detector_backend.selected', 'reverse.trigger' ], 'labels': True }
        saved = self.ok( 'config.get', query )
        self.assertEqual( { 'covered_armpits', 'covered_anus' },
                          { view['label'] for view in saved['labels'] if not view['available'] } )
        self.pipeline.auto = False
        self.addCleanup( self.let_run )
        self.ok( 'job.pause_all' )
        job = self.submit( 'a.mp4', overrides={
            'detector_backend.selected': 'nudenet_v3', 'items_to_censor': [ 'covered_anus' ],
        } )
        for state in ( 'queued', 'running', 'paused' ):
            self.wait_state( job, state )
            with mock.patch.object( bu_store.ConfigStore, 'evaluate',
                                    side_effect=AssertionError( 'busy reads must use saved settings' ) ):
                result = self.ok( 'config.get', query )
                schemas.validate_command_result( 'config.get', result )
                self.assertEqual( saved, result )
                for opts in ( {}, { 'labels': False, 'paths': [] } ):
                    self.assertNotIn( 'labels', self.ok( 'config.get', opts ) )
                for field, value in ( ( 'labels', 1 ), ( 'labels', None ),
                                      ( 'paths', 'reverse' ), ( 'overrides', [] ) ):
                    self.assertEqual( { 'field': field, 'reason': 'type' },
                                      self.refused( 'config.get', { field: value }, 'command.bad_params' ) )
                self.assertEqual( { 'job': job }, self.refused(
                    'config.get', { 'labels': True, 'overrides': { 'encode_crf': 30 } }, 'config.busy' ) )
            if state == 'queued':
                self.ok( 'job.resume_all' )
            elif state == 'running':
                self.ok( 'job.pause', { 'job': job } )
                self.pipeline.release.release()

    def test_restart_refreshes_the_reverse_label_snapshot( self ):
        self.ok( 'config.set', { 'values': {
            'detector_backend.selected': 'retinanet_v2', 'items_to_censor': [ 'exposed_breast' ],
        } } )
        self.addCleanup( self.let_run )
        job = self.hold_running( 'a.mp4' )
        changes = { 'reverse.enabled': True, 'reverse.censor.labels': [ 'exposed_vulva' ] }
        self.ok( 'job.restart_with_changes', { 'mode': 'resume', 'values': changes } )
        self.pipeline.release.release()
        self.wire.wait_for( lambda m: m.get( 'name' ) == 'config.applied', 'restarted settings' )
        view = self.ok( 'config.get', { 'paths': [ 'reverse.enabled' ], 'labels': True } )
        self.assertTrue( view['settings'][0]['value'] )
        self.assertEqual( { 'exposed_vulva' }, { v['label'] for v in view['labels'] if v['rendered'] } )
        self.assertEqual( { 'covered_armpits', 'covered_anus' },
                          { v['label'] for v in view['labels'] if not v['available'] } )
        self.let_run()
        self.wait_state( job, 'completed' )

    def test_deferred_choices_show_up_in_the_next_snapshot( self ):
        self.ok( 'config.set', { 'values': {
            'detector_backend.selected': 'retinanet_v2', 'items_to_censor': [ 'covered_anus', 'exposed_breast' ],
        } } )
        self.ok( 'job.pause_all' )
        first = self.submit( 'a.mp4' )
        original = self.ok( 'config.get', { 'labels': True } )['labels']
        applied = self.ok( 'config.set', { 'values': {
            'items_to_censor': [ 'covered_anus', 'exposed_vulva' ],
        }, 'when': 'after_jobs' } )
        self.assertEqual( original, self.ok( 'config.get', { 'labels': True } )['labels'] )
        self.ok( 'job.cancel', { 'job': first } )
        self.wire.wait_for( lambda m: m.get( 'name' ) == 'config.applied'
                            and m['data']['id'] == applied['id'], 'deferred settings' )
        self.submit( 'b.mp4' )
        views = { v['label']: v for v in self.ok( 'config.get', { 'labels': True } )['labels'] }
        self.assertEqual( { 'covered_anus', 'exposed_vulva' }, { label for label, v in views.items() if v['rendered'] } )
        self.assertFalse( views['covered_anus']['available'] )


class TestUnsupportedSelection( _ChangesTest ):

    def setUp( self ):
        super().setUp()
        self.unsupported = [ 'covered_armpits', 'covered_anus' ]
        self.ok( 'config.set', { 'values': {
            'detector_backend.selected': 'retinanet_v2', 'items_to_censor': self.unsupported,
        } } )

    def test_refuses_idle_and_queued_jobs_without_discarding_the_selection( self ):
        before = self.local_text()
        self.refused( 'job.submit', { 'files': [ self.files['a.mp4'] ] }, 'job.nothing_to_render' )
        self.assertEqual( [], self.lock_calls )
        self.assertEqual( [], self.pipeline.started )
        self.ok( 'job.pause_all' )
        allowed = self.submit( 'b.mp4', overrides={ 'items_to_censor': self.unsupported + [ 'exposed_breast' ] } )
        refused = self.submit( 'a.mp4' )
        switched = self.submit( 'c.mp4', overrides={ 'detector_backend.selected': 'nudenet_v3' } )
        self.ok( 'job.resume_all' )
        self.wait_state( allowed, 'completed' )
        error = self.wait_state( refused, 'stopped' )
        self.assertEqual( 'job.nothing_to_render', error['code'] )
        schemas.validate_event_data( 'job.state', error )
        self.assertEqual( [ 'state:queued', 'state:running', 'error:job.nothing_to_render', 'state:stopped' ],
                          self.story( refused ) )
        self.wait_state( switched, 'completed' )
        self.assertEqual( [ 'b.mp4', 'c.mp4' ], self.pipeline.started )
        self.assertEqual( before, self.local_text() )

    def test_effective_backend_and_nonstandard_render_paths( self ):
        from betautils_track import _LabelSettings

        with mock.patch.dict( os.environ, { 'BETASUITE_DETECTOR_BACKEND_OVERRIDE': 'nudenet_v3' } ):
            bu_serve_job.start_checks( { ( 'detector_backend', 'selected' ): 'retinanet_v2' } )
        with mock.patch.dict( os.environ, { 'BETASUITE_DETECTOR_BACKEND_OVERRIDE': 'retinanet_v2' } ):
            with self.assertRaises( bu_proto.ProtocolError ) as error:
                bu_serve_job.start_checks( { ( 'detector_backend', 'selected' ): 'nudenet_v3' } )
            self.assertEqual( 'job.nothing_to_render', error.exception.code )
        evaluation = bu_serve_job.start_checks( {
            ( 'reverse', 'enabled' ): True,
            ( 'reverse', 'trigger', 'labels' ): [ 'exposed_breast' ],
        } )
        self.check_reverse_alpha( evaluation, { 'exposed_breast' }, 1.0 )
        bu_serve_job.start_checks( { ( 'debug_mode', ): 1 } )
        # Apply a tracking override to a real profile while checking
        # render eligibility against the selected detector's labels.
        backend = 'retinanet_v2'
        label = 'exposed_breast'
        profile = ( 'detector_backend', 'retinanet_v2', 'profiles', 'variants', 'jav',
                    'item_overrides', label, 'track_max_gap' )
        self.assertNotEqual( 0.4, _LabelSettings( label, backend, 0.1, 'jav' ).max_gap )
        evaluation = bu_serve_job.start_checks( { ( 'items_to_censor', ): [ label ], profile: 0.4 } )
        with bu_serve_config.store().evaluation_applied( evaluation ):
            self.assertEqual( backend, bu_detector.selected_backend_name() )
            self.assertEqual( [ label ], bu_config.rendered_labels() )
            self.assertEqual( 0.4, _LabelSettings( label, backend, 0.1, 'jav' ).max_gap )
        with self.assertRaises( bu_proto.ProtocolError ) as error:
            bu_serve_job.start_checks( { ( 'items_to_censor', ): self.unsupported, profile: 0.4 } )
        self.assertEqual( 'job.nothing_to_render', error.exception.code )

    def test_reverse_with_only_unsupported_inherited_labels_leaves_the_frame_clear( self ):
        store = bu_serve_config.store()
        evaluation = store.evaluate( store.text(), { ( 'reverse', 'enabled' ): True } )
        self.check_reverse_alpha( evaluation, set( self.unsupported ), 0.0 )

    def check_reverse_alpha( self, evaluation, triggers, alpha ):
        with bu_serve_config.store().evaluation_applied( evaluation ):
            self.assertTrue( bu_reverse.enabled() )
            self.assertEqual( 'passthrough', bu_reverse.settings()['empty_frame'] )
            self.assertEqual( 'retinanet_v2', bu_detector.selected_backend_name() )
            self.assertEqual( sorted( self.unsupported ), bu_reverse.censor_labels() )
            self.assertEqual( triggers, bu_reverse.trigger_labels() )
            supported = bu_detector.supported_labels( 'retinanet_v2' )
            self.assertTrue( supported.isdisjoint( self.unsupported ) )
            self.assertIn( 'exposed_breast', supported )
            # Offer every label this detector can emit, including the explicit trigger.
            raw = bu_preview.raw_detections( [
                dict( label=label, x=16 + 56 * ( index % 4 ), y=16 + 56 * ( index // 4 ), w=40, h=40 )
                for index, label in enumerate( sorted( supported ) )
            ], 256, 256 )
            boxes = still_boxes( [ raw ], 256, 256, rng=random.Random( 0 ) )
            self.assertEqual( [], boxes )
            self.assertEqual( alpha, bu_reverse.frame_alpha_for_still( raw, boxes ) )

    def test_promotion_requires_a_detectable_source_and_raw_evidence( self ):
        import betautils_track as bu_track

        promotion = 'detector_backend.retinanet_v2.class_promotion'
        photo = Path( self.tmp ) / 'input.jpg'
        photo.write_bytes( b'synthetic' )
        video = self.files['a.mp4']
        supported = { 'label': 'face_femme', 'overlap': 'anywhere' }
        unavailable = { 'label': 'covered_armpits', 'overlap': 'anywhere' }
        self.ok( 'job.pause_all' )
        for mode, evidence, possible in ( ( 'any', [ unavailable ], False ),
                                          ( 'all', [ supported, unavailable ], False ),
                                          ( 'any', [ supported, unavailable ], True ),
                                          ( 'any', [], True ),
                                          ( 'all', [ supported ], True ) ):
            with self.subTest( mode=mode, evidence=evidence ):
                rules = { 'covered_anus': {
                    'from': 'exposed_breast', 'require_rendered_target': True,
                    'requires': evidence, 'requires_mode': mode,
                } }
                self.ok( 'config.set', { 'values': { promotion: rules } } )
                if not possible:
                    self.refused( 'job.submit', { 'files': [ str( photo ) ] }, 'job.nothing_to_render' )
                    self.refused( 'job.submit', { 'files': [ video ] }, 'job.nothing_to_render' )
                    continue
                # Give the photo-only job a source the active detector cannot emit.
                photo_rules = { 'covered_anus': { **rules['covered_anus'], 'from': unavailable['label'] } }
                self.refused( 'job.submit', { 'files': [ str( photo ) ], 'overrides': { promotion: photo_rules } },
                              'job.nothing_to_render' )
                job = self.ok( 'job.submit', { 'files': [ str( photo ), video ] } )['job']
                self.ok( 'job.cancel', { 'job': job } )
        # The source box needs corroboration from the same frame.
        raw = { 'class_id': 'exposed_breast', 'score': 0.99, 'x': 20, 'y': 20,
                'w': 40, 'h': 40, 't': 0, 'size': 640 }
        evidence_box = { **raw, 'class_id': supported['label'], 'x': 65, 'w': 30 }
        current = bu_serve_config.store()

        def check_boxes( _config ):
            self.assertEqual( [], still_boxes( [ [ raw ] ], 100, 100 ) )
            boxes, _ = bu_track.prepare_tracking_inputs( [ raw ], 100, 100 )
            self.assertEqual( [], boxes )
            boxes, _ = bu_track.prepare_tracking_inputs( [ raw, evidence_box ], 100, 100 )
            self.assertEqual( [ 'covered_anus' ], [ box['label'] for box in boxes ] )

        self.assertTrue( current.evaluate( current.text(), extra=check_boxes ).ok )


class TestAfterTheJobs( _ChangesTest ):

    def test_a_draft_is_refused_while_busy_even_with_after_jobs( self ):
        job = self.hold_running( 'a.mp4' )
        self.addCleanup( self.let_run )
        for command, change in ( ( 'config.set', { 'values': { 'encode_crf': 21 } } ),
                                 ( 'config.reset', { 'paths': [ 'encode_crf' ] } ) ):
            with self.subTest( command=command ):
                answer = self.refused( command, { **change, 'dry_run': True, 'include_draft': True,
                                                   'when': 'after_jobs' }, 'config.busy' )
                self.assertEqual( { 'job': job }, answer )
        self.assertEqual( [], self.ok( 'config.pending' )['pending'] )
        self.assertEqual( '', self.local_text() )
        self.let_run()
        self.wait_state( job, 'completed' )

    def test_after_jobs_rejects_malformed_draft_flags_before_writing_or_scheduling( self ):
        self.ok( 'config.set', { 'values': { 'encode_crf': 21 } } )
        before = self.local_text()
        for busy in ( False, True ):
            if busy:
                job = self.hold_running( 'a.mp4' )
                self.addCleanup( self.let_run )
            for name, change in ( ( 'config.set', { 'values': { 'encode_crf': 22 } } ),
                                   ( 'config.reset', { 'paths': [ 'encode_crf' ] } ) ):
                for flags, field in ( ( {}, 'include_draft' ), ( { 'dry_run': False }, 'include_draft' ),
                                       ( { 'dry_run': None }, 'dry_run' ) ):
                    with self.subTest( busy=busy, name=name, flags=flags ):
                        answer = self.refused( name, { **change, **flags, 'when': 'after_jobs', 'include_draft': None },
                                               'command.bad_params' )
                        self.assertEqual( { 'field': field, 'reason': 'type' }, answer )
                        self.assertEqual( before, self.local_text() )
                        self.assertEqual( [], self.ok( 'config.pending' )['pending'] )
        self.let_run()
        self.wait_state( job, 'completed' )

    def test_cancel_all_applies_pending_settings_once_after_a_bulk_pause( self ):
        self.ok( 'job.pause_all' )
        job = self.submit( 'a.mp4' )
        answer = self.ok( 'config.set', { 'values': { 'shot_cut_threshold': 0.5 }, 'when': 'after_jobs' } )
        self.assertEqual( answer['when'], 'after_jobs' )
        self.assertNotIn( 'shot_cut_threshold', self.local_text() )
        self.ok( 'job.cancel_all' )
        self.ok( 'job.cancel_all' )
        self.wait_state( job, 'cancelled' )
        self.assertEqual( [ event['id'] for event in self.events_named( 'config.applied' ) ], [ answer['id'] ] )
        self.assertIn( 'shot_cut_threshold = 0.5', self.local_text() )
        self.assertEqual( self.ok( 'config.pending' )['pending'], [] )

    def test_shutdown_of_a_paused_queue_keeps_pending_settings_for_startup( self ):
        self.ok( 'job.pause_all' )
        self.submit( 'a.mp4' )
        answer = self.ok( 'config.set', { 'values': { 'shot_cut_threshold': 0.5 }, 'when': 'after_jobs' } )
        self.server.stop_jobs()
        self.assertNotIn( 'shot_cut_threshold', self.local_text() )
        self.assertEqual( self.events_named( 'config.applied' ), [] )
        bu_changes.apply_at_start( self.server )
        bu_changes.apply_at_start( self.server )
        self.assertEqual( [ event['id'] for event in self.events_named( 'config.applied' ) ], [ answer['id'] ] )
        self.assertIn( 'shot_cut_threshold = 0.5', self.local_text() )

    def test_waits_while_a_job_runs_and_is_written_when_idle( self ):
        job = self.hold_running( 'a.mp4' )
        self.refused( 'config.set', { 'values': { 'shot_cut_threshold': 0.5 } }, 'config.busy' )
        answer = self.ok( 'config.set', { 'values': { 'shot_cut_threshold': 0.5 }, 'when': 'after_jobs' } )
        self.assertEqual( answer['when'], 'after_jobs' )
        self.assertFalse( answer['written'] )
        self.assertIn( 'censor', answer['moves'] )
        self.assertNotIn( 'shot_cut_threshold', self.local_text(), 'nothing written under the running job' )
        self.assertEqual( [ p['id'] for p in self.ok( 'config.pending' )['pending'] ], [ answer['id'] ] )
        self.let_run()
        self.wait_state( job, 'completed' )
        applied = self.wire.wait_for( lambda m: m.get( 'name' ) == 'config.applied', 'config.applied' )['data']
        self.assertEqual( applied['id'], answer['id'] )
        self.assertIn( 'shot_cut_threshold = 0.5', self.local_text() )
        self.assertEqual( self.ok( 'config.pending' )['pending'], [] )

    def test_with_nothing_running_it_is_written_at_once( self ):
        answer = self.ok( 'config.set', { 'values': { 'shot_cut_threshold': 0.45 }, 'when': 'after_jobs' } )
        self.assertEqual( answer['when'], 'now' )
        self.assertIn( 'shot_cut_threshold = 0.45', self.local_text() )

    def test_a_change_that_would_not_pass_is_refused_now( self ):
        self.hold_running( 'a.mp4' )
        self.refused( 'config.set', { 'values': { 'shot_cut_threshold': 7 }, 'when': 'after_jobs' }, 'config.invalid' )
        self.assertEqual( self.ok( 'config.pending' )['pending'], [] )

    def test_resets_wait_too( self ):
        self.ok( 'config.set', { 'values': { 'shot_cut_threshold': 0.45 } } )
        job = self.hold_running( 'a.mp4' )
        self.ok( 'config.reset', { 'paths': [ 'shot_cut_threshold' ], 'when': 'after_jobs' } )
        self.assertIn( 'shot_cut_threshold', self.local_text() )
        self.let_run()
        self.wait_state( job, 'completed' )
        self.wire.wait_for( lambda m: m.get( 'name' ) == 'config.applied', 'config.applied' )
        self.assertNotIn( 'shot_cut_threshold', self.local_text() )

    def test_a_set_with_resets_waits_as_one_change( self ):
        self.ok( 'config.set', { 'values': { 'shot_cut_threshold': 0.45 } } )
        job = self.hold_running( 'a.mp4' )
        answer = self.ok( 'config.set', { 'values': { 'shot_cut_burst_window': 0.4 }, 'resets': [ 'shot_cut_threshold' ],
                                          'when': 'after_jobs' } )
        [ waiting ] = self.ok( 'config.pending' )['pending']
        self.assertEqual( waiting['id'], answer['id'] )
        self.assertIn( 'shot_cut_threshold', self.local_text() )
        self.let_run()
        self.wait_state( job, 'completed' )
        self.wire.wait_for( lambda m: m.get( 'name' ) == 'config.applied', 'config.applied' )
        self.assertNotIn( 'shot_cut_threshold', self.local_text() )
        self.assertIn( 'shot_cut_burst_window = 0.4', self.local_text() )

    def test_discard( self ):
        self.hold_running( 'a.mp4' )
        first = self.ok( 'config.set', { 'values': { 'shot_cut_threshold': 0.5 }, 'when': 'after_jobs' } )['id']
        self.ok( 'config.set', { 'values': { 'shot_cut_burst_window': 0.4 }, 'when': 'after_jobs' } )
        self.assertEqual( self.ok( 'config.pending_discard', { 'id': first } ), { 'discarded': 1 } )
        self.assertEqual( len( self.ok( 'config.pending' )['pending'] ), 1 )
        self.assertEqual( self.ok( 'config.pending_discard' ), { 'discarded': 1 } )
        self.assertEqual( self.ok( 'config.pending' )['pending'], [] )

    def test_bad_when( self ):
        self.refused( 'config.set', { 'values': { 'shot_cut_threshold': 0.5 }, 'when': 'later' }, 'command.bad_params' )


class TestPendingFile( _ChangesTest ):

    def test_survives_a_restart_and_is_written_once( self ):
        pending = self.server.pending
        pending.add( { 'shot_cut_threshold': 0.55 }, [] )
        again = bu_changes.Pending( path=pending.path )
        self.assertEqual( len( again.items() ), 1 )
        sent = []
        self.assertEqual( again.apply( lambda name, data: sent.append( ( name, data ) ) ), 1 )
        self.assertEqual( [ name for name, _ in sent ], [ 'config.applied' ] )
        self.assertIn( 'shot_cut_threshold = 0.55', self.local_text() )
        self.assertEqual( again.items(), [] )
        self.assertEqual( again.apply( lambda *a: None ), 0 )

    def test_one_that_no_longer_passes_is_dropped_and_told( self ):
        sent = []
        self.server.pending.add( { 'shot_cut_threshold': 9 }, [] )
        self.server.pending.add( { 'shot_cut_threshold': 0.4 }, [] )
        self.server.pending.apply( lambda name, data: sent.append( ( name, data ) ) )
        self.assertEqual( [ name for name, _ in sent ], [ 'config.pending_failed', 'config.applied' ] )
        self.assertEqual( sent[0][1]['error']['code'], 'config.invalid' )
        self.assertIn( 'shot_cut_threshold = 0.4', self.local_text() )

    def test_written_at_start_when_nothing_runs( self ):
        self.server.pending.add( { 'shot_cut_threshold': 0.42 }, [] )
        bu_changes.apply_at_start( self.server )
        self.assertIn( 'shot_cut_threshold = 0.42', self.local_text() )

    def test_a_broken_file_is_an_empty_list( self ):
        os.makedirs( os.path.dirname( self.server.pending.path ), exist_ok=True )
        with open( self.server.pending.path, 'w', encoding='utf-8' ) as handle:
            handle.write( '{not json' )
        self.assertEqual( self.server.pending.items(), [] )


class TestRestartWithChanges( _ChangesTest ):

    def restart( self, mode='requeue', *, values=None, **fields ):
        return self.ok( 'job.restart_with_changes', {
            'mode': mode, 'values': { 'encode_crf': 21 } if values is None else values, **fields,
        } )

    def restart_result( self, event, **expected ):
        return self.wire.wait_for(
            lambda m: m.get( 'name' ) == event
            and all( m['data'].get( key ) == value for key, value in expected.items() ), event
        )['data']

    def live_rows( self ):
        return [ row for row in self.ok( 'job.list' )['jobs'] if row['position'] is not None ]

    def hold_at_safe_point( self ):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup( release.set )
        real = self.pipeline.process_one_video

        def held( *args, **kwargs ):
            entered.set()
            if not release.wait( WAIT ):
                raise AssertionError( 'test did not release the worker' )
            return real( *args, **kwargs )

        self.pipeline.process_one_video = held
        active = self.submit( 'a.mp4' )
        self.assertTrue( entered.wait( WAIT ) )
        return active, release

    def test_requeue_refuses_the_batch_when_only_one_job_can_render( self ):
        self.ok( 'config.set', { 'values': { 'items_to_censor': [ 'exposed_breast' ] } } )
        before = self.local_text()
        self.ok( 'job.pause_all' )
        viable = self.submit( 'a.mp4', overrides={ 'items_to_censor': [ 'exposed_breast' ] } )
        blocked = self.submit( 'b.mp4' )
        rows = self.live_rows()
        self.assertEqual( self.restart( values={ 'items_to_censor': [] }, restart_id='empty-selection' ),
                          { 'mode': 'requeue', 'jobs': [ viable, blocked ], 'restart_id': 'empty-selection' } )
        self.assertEqual( self.restart_result( 'config.pending_failed', restart_id='empty-selection' ),
                          { 'id': None, 'restart_id': 'empty-selection',
                            'error': { 'code': 'job.nothing_to_render', 'params': {} } } )
        self.assertEqual( self.local_text(), before )
        self.assertEqual( self.live_rows(), rows )
        self.assertEqual( self.events_named( 'config.applied' ), [] )
        self.assertEqual( self.pipeline.started, [] )

    def test_requeue_write_failure_keeps_every_original( self ):
        self.ok( 'job.pause_all' )
        self.submit( 'a.mp4' )
        self.submit( 'b.mp4' )
        before = self.live_rows()
        with mock.patch.object( bu_serve_config.store(), 'write', side_effect=PermissionError( 13, 'test' ) ):
            self.restart()
            failure = self.restart_result( 'config.pending_failed' )
        self.assertEqual( failure, { 'id': None, 'error': { 'code': 'config.local_unwritable',
                                                              'params': { 'reason': 'EACCES' } } } )
        self.assertEqual( self.live_rows(), before )
        self.assertEqual( self.local_text(), '' )
        self.assertEqual( self.events_named( 'config.applied' ), [] )

    def test_requeue_refuses_to_overwrite_an_external_edit_during_preflight( self ):
        self.ok( 'config.set', { 'values': { 'items_to_censor': [ 'exposed_breast' ] } } )
        self.ok( 'job.pause_all' )
        self.submit( 'a.mp4' )
        self.submit( 'b.mp4' )
        rows = self.live_rows()
        before = self.local_text()
        external = before.replace( 'exposed_breast', 'covered_breast' )
        self.assertNotEqual( before, external )
        original = bu_serve_job.start_checks
        checked = []

        def save_during_preflight( overrides, files, *, text=None ):
            self.assertIn( 'exposed_breast', text )
            if not checked:
                Path( self.local ).write_text( external, encoding='utf-8' )
            checked.extend( files )
            return original( overrides, files, text=text )

        with mock.patch.object( bu_serve_job, 'start_checks', save_during_preflight ):
            self.restart( restart_id='external-edit' )
            failure = self.restart_result( 'config.pending_failed', restart_id='external-edit' )
        self.assertEqual( checked, [ self.files['a.mp4'], self.files['b.mp4'] ] )
        self.assertEqual( failure['error'], { 'code': 'config.local_changed', 'params': {} } )
        self.assertEqual( self.local_text(), external )
        self.assertEqual( self.live_rows(), rows )
        self.assertEqual( self.events_named( 'config.applied' ), [] )

    def test_restart_timeout_preserves_work_and_releases_its_pause( self ):
        self.check_timeout( 'resume' )

    def test_requeue_timeout_preserves_work_and_releases_its_pause( self ):
        self.check_timeout( 'requeue' )

    def check_timeout( self, mode ):
        active, release = self.hold_at_safe_point()
        waiting = self.submit( 'b.mp4' )
        clock = SimpleNamespace( monotonic=mock.Mock( side_effect=[ 1, 601 ] ) )
        with mock.patch.object( bu_serve_job, 'time', clock ):
            self.restart( mode, restart_id='timeout' )
            failure = self.restart_result( 'config.pending_failed', restart_id='timeout' )
        self.assertEqual( failure, { 'id': None, 'restart_id': 'timeout',
                                     'error': { 'code': 'job.restart_timeout', 'params': {} } } )
        self.assertEqual( [ row['job'] for row in self.live_rows() ], [ active, waiting ] )
        self.assertEqual( self.events_named( 'config.applied' ), [] )
        self.assertEqual( self.local_text(), '' )
        release.set()
        self.wait_state( active, 'completed' )
        self.wait_state( waiting, 'completed' )
        self.assertIn( 'state:paused', self.story( active ) )

    def test_requeue_preserves_positions_new_work_and_an_explicit_cancel( self ):
        active, release = self.hold_at_safe_point()
        first = self.submit( 'b.mp4' )
        second = self.submit( 'c.mp4', overrides={ 'encode_crf': 19 } )
        cancelled = self.submit( 'bad.mp4' )
        self.ok( 'job.move', { 'job': second, 'position': 1 } )
        self.assertEqual( self.restart( restart_id='ordered' )['jobs'], [ active, second, first, cancelled ] )
        self.refused( 'job.restart_with_changes', { 'mode': 'resume', 'values': { 'encode_crf': 23 },
                                                   'restart_id': 'concurrent' }, 'job.restart_pending' )
        self.ok( 'job.cancel', { 'job': active } )
        self.ok( 'job.cancel', { 'job': cancelled } )
        self.ok( 'job.pause_all' )
        new = self.submit( 'full.mp4' )
        self.ok( 'job.move', { 'job': new, 'position': 2 } )
        release.set()
        self.restart_result( 'config.applied', restart_id='ordered' )
        rows = self.live_rows()
        self.assertEqual( [ ( Path( row['files'][0] ).name, row['position'] ) for row in rows ],
                          [ ( 'c.mp4', 0 ), ( 'full.mp4', 1 ), ( 'b.mp4', 2 ) ] )
        self.assertEqual( rows[0]['overrides'], { 'encode_crf': 19 } )
        self.assertNotEqual( rows[0]['job'], second )
        self.assertEqual( rows[1]['job'], new )
        self.assertNotEqual( rows[2]['job'], first )
        for original in ( active, cancelled ):
            self.wait_state( original, 'cancelled' )
        self.assertEqual( len( self.events_named( 'config.applied' ) ), 1 )
        self.assertEqual( self.events_named( 'config.pending_failed' ), [] )

    def test_requeue_keeps_the_active_pause_and_checkpoints( self ):
        active, release = self.hold_at_safe_point()
        waiting = self.submit( 'b.mp4' )
        self.restart()
        self.ok( 'job.pause', { 'job': active } )
        with mock.patch( 'betautils_job.remove_partial_outputs' ) as remove:
            release.set()
            self.restart_result( 'config.applied' )
            remove.assert_not_called()
        replacement, next_row = self.live_rows()
        self.assertEqual( ( replacement['files'], replacement['state'] ), ( [ self.files['a.mp4'] ], 'paused' ) )
        self.assertNotEqual( replacement['job'], active )
        self.wait_state( waiting, 'cancelled' )
        self.assertEqual( next_row['files'], [ self.files['b.mp4'] ] )
        self.assertEqual( self.pipeline.started.count( 'b.mp4' ), 0 )
        self.ok( 'job.resume', { 'job': replacement['job'] } )
        self.wait_state( next_row['job'], 'completed' )

    def test_shutdown_reports_restart_failure_and_saves_unfinished_jobs( self ):
        path = os.path.join( self.tmp, 'queue.json' )
        self.server.jobs._store_path = path
        active, release = self.hold_at_safe_point()
        waiting = self.submit( 'b.mp4' )
        self.restart( restart_id='shutdown' )
        self.ok( 'shutdown' )
        shutdown = threading.Thread( target=self.server.stop_jobs )
        shutdown.start()
        try:
            failure = self.restart_result( 'config.pending_failed', restart_id='shutdown' )
            self.assertEqual( failure, { 'id': None, 'restart_id': 'shutdown',
                                         'error': { 'code': 'engine.stopping', 'params': {} } } )
        finally:
            release.set()
            shutdown.join( WAIT )
        self.assertFalse( shutdown.is_alive() )
        self.assertEqual( [ row['job'] for row in bu_queue_store.load( path ) ], [ active, waiting ] )
        self.assertEqual( self.local_text(), '' )

    def test_requeue_leaves_restored_jobs_held( self ):
        path = os.path.join( self.tmp, 'queue.json' )
        self.server.jobs._store_path = path
        self.ok( 'job.pause_all' )
        held = self.submit( 'a.mp4', overrides={ 'encode_crf': 19 } )
        self.server.stop_jobs()
        self.server.jobs = bu_serve_job.JobQueue( self.server.send_event, self.logger,
                                                 acquire_lock=self._lock, pipeline=self.pipeline, store_path=path )
        before, = self.live_rows()
        self.assertTrue( before['restored'] )
        waiting = self.submit( 'b.mp4' )
        self.assertEqual( self.restart()['jobs'], [ waiting ] )
        self.restart_result( 'config.applied' )
        replacement, current = self.live_rows()
        self.assertNotEqual( replacement['job'], waiting )
        self.assertEqual( current, { **before, 'position': 1 } )
        self.assertEqual( [ row['job'] for row in bu_queue_store.load( path ) ], [ replacement['job'], held ] )

    def test_tagged_restart_echoes_the_id_even_when_the_event_comes_first( self ):
        for tag, crf in ( ( 'initial', 21 ), ( 'retry', 22 ) ):
            self.assertEqual( self.restart( restart_id=tag, values={ 'encode_crf': crf } ),
                              { 'mode': 'requeue', 'jobs': [], 'restart_id': tag } )
            event = self.restart_result( 'config.applied', restart_id=tag )
            self.assertEqual( event, { 'id': None, 'restart_id': tag, 'moves': [ 'encode' ], 'may_move': [] } )
            self.assertLess( self.index_of( lambda m: m.get( 'data' ) == event ),
                             self.index_of( lambda m: m['kind'] == 'result' and
                                          m.get( 'data', {} ).get( 'restart_id' ) == tag ) )

    def test_refuses_invalid_restart_ids( self ):
        for tag, reason in ( ( '', 'value' ), ( None, 'type' ), ( 12, 'type' ) ):
            with self.subTest( tag=tag ):
                error = self.refused( 'job.restart_with_changes', {
                    'mode': 'resume', 'values': { 'encode_crf': 21 }, 'restart_id': tag,
                }, 'command.bad_params' )
                self.assertEqual( error, { 'field': 'restart_id', 'reason': reason } )
        self.assertEqual( self.local_text(), '' )
        self.assertEqual( self.events_named( 'config.applied' ), [] )

    def step( self, count=1 ):
        for _ in range( count ):
            self.pipeline.release.release()

    def wait_started( self, name ):
        import time
        deadline = time.monotonic() + 20
        while name not in self.pipeline.started:
            self.assertLess( time.monotonic(), deadline, name + ' never started' )
            time.sleep( 0.01 )

    def index_of( self, predicate ):
        return next( i for i, m in enumerate( self.wire.messages ) if predicate( m ) )

    def test_resume_pauses_writes_and_goes_on( self ):
        job = self.hold_running( 'a.mp4', 'b.mp4' )
        answer = self.ok( 'job.restart_with_changes', { 'mode': 'resume', 'values': { 'shot_cut_threshold': 0.5 } } )
        self.assertEqual( answer, { 'mode': 'resume', 'jobs': [ job ] } )
        self.step()                                   # reach the next safe point
        self.wait_state( job, 'paused' )
        self.wire.wait_for( lambda m: m.get( 'name' ) == 'config.applied', 'config.applied' )
        self.assertIn( 'shot_cut_threshold = 0.5', self.local_text() )
        applied_at = self.index_of( lambda m: m.get( 'name' ) == 'config.applied' )
        self.wire.wait_for( lambda m: any( n['kind'] == 'event' and n['name'] == 'job.state'
                                           and n['data']['state'] == 'running'
                                           for n in self.wire.messages[applied_at:] ), 'running again' )
        # Still running: config.get answers from the snapshot, which now has the change.
        rows = { row['path']: row for row in self.ok( 'config.get' )['settings'] }
        self.assertEqual( rows['shot_cut_threshold']['value'], 0.5 )
        self.let_run()
        self.wait_state( job, 'completed' )
        self.assertEqual( self.pipeline.started.count( 'b.mp4' ), 1 )

    def test_resume_all_waits_for_the_requested_settings_write( self ):
        job = self.hold_running( 'a.mp4' )
        self.ok( 'job.pause_all' )
        self.step()
        self.wait_state( job, 'paused' )
        settings_ready, dispatch_checked = threading.Event(), threading.Event()
        self.addCleanup( settings_ready.set )
        queue = self.server.jobs
        next_job = queue._next_locked
        dispatched = []

        def delayed_thread( *, target, name, daemon ):
            def delayed():
                if settings_ready.wait( WAIT ):
                    target()

            return threading.Thread( target=delayed, name=name, daemon=daemon )

        def observe_dispatch():
            result = next_job()
            if not queue._paused:
                dispatched.append( result )
                dispatch_checked.set()
            return result

        # Windows subprocess.communicate starts its own pipe reader threads.
        queue_threading = mock.Mock( wraps=threading, Thread=delayed_thread )
        with mock.patch.object( bu_serve_job, 'threading', queue_threading ):
            self.ok( 'job.restart_with_changes', { 'mode': 'resume', 'values': { 'shot_cut_threshold': 0.5 } } )
        with mock.patch.object( queue, '_next_locked', observe_dispatch ):
            self.ok( 'job.resume_all' )
            self.assertTrue( dispatch_checked.wait( WAIT ) )
            with queue._cond:
                self.assertFalse( any( dispatched ) )
            settings_ready.set()
            self.wire.wait_for( lambda m: m.get( 'name' ) == 'config.applied', 'config.applied' )
            self.let_run()
            self.wait_state( job, 'completed' )
        applied_at = self.index_of( lambda m: m.get( 'name' ) == 'config.applied' )
        self.assertTrue( any( m['name'] == 'job.state' and m['data']['state'] == 'running'
                              for m in self.wire.messages[applied_at + 1:] ) )

    def test_requeue_cancels_and_queues_the_rest_with_overrides( self ):
        first = self.hold_running( 'a.mp4', 'b.mp4' )
        second = self.submit( 'c.mp4', overrides={ 'shot_cut_burst_window': 0.3 } )
        self.step( self.pipeline.steps )              # a.mp4 finishes; b.mp4 starts
        self.wait_started( 'b.mp4' )
        answer = self.ok( 'job.restart_with_changes', { 'mode': 'requeue', 'values': { 'shot_cut_threshold': 0.5 } } )
        self.assertEqual( sorted( answer['jobs'] ), sorted( [ first, second ] ) )
        self.let_run()
        self.wait_state( first, 'cancelled' )
        self.wait_state( second, 'cancelled' )
        self.wire.wait_for( lambda m: m.get( 'name' ) == 'config.applied', 'config.applied' )
        cancelled = [ i for i, m in enumerate( self.wire.messages ) if m['kind'] == 'event'
                      and m['name'] == 'job.state' and m['data']['state'] == 'cancelled' ]
        self.assertLess( max( cancelled ), self.index_of( lambda m: m.get( 'name' ) == 'config.applied' ),
                         'written only once nothing ran' )
        self.assertIn( 'shot_cut_threshold = 0.5', self.local_text() )
        for _ in range( 2 ):     # the two requeued jobs, one at a time
            done = { m['data']['job'] for m in self.wire.events()
                     if m['name'] == 'job.state' and m['data']['state'] == 'completed' }
            self.wire.wait_for( lambda m: m['kind'] == 'event' and m['name'] == 'job.state'
                                and m['data']['state'] == 'completed'
                                and m['data']['job'] not in { first, second } | done, 'requeued job' )
        jobs = self.server.jobs.jobs
        requeued = [ job for job_id, job in jobs.items() if job_id not in ( first, second ) ]
        files = sorted( os.path.basename( entry.path ) for job in requeued for entry in job.files )
        self.assertEqual( files, [ 'b.mp4', 'c.mp4' ], 'a.mp4 was done; it is not queued again' )
        self.assertEqual( self.pipeline.started.count( 'a.mp4' ), 1 )
        with_override = [ job for job in requeued if job.overrides ]
        self.assertEqual( [ dict( job.overrides ) for job in with_override ],
                          [ { ( 'shot_cut_burst_window', ): 0.3 } ] )

    def test_cancel_all_suppresses_replacements_from_an_in_flight_settings_change( self ):
        self.assert_no_replacements( cancel_first=False )

    def test_requeue_excludes_the_active_job_already_cancelled_by_cancel_all( self ):
        self.assert_no_replacements( cancel_first=True )

    def assert_no_replacements( self, cancel_first ):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup( release.set )
        real = self.pipeline.process_one_video

        def hold( *args, **kwargs ):
            entered.set()
            if not release.wait( WAIT ):
                raise AssertionError( "test did not release the active file" )
            return real( *args, **kwargs )

        self.pipeline.process_one_video = hold
        first = self.submit( 'a.mp4' )
        self.assertTrue( entered.wait( WAIT ) )
        second = self.submit( 'b.mp4' )
        if cancel_first:
            self.assertTrue( self.ok( 'job.cancel_all' )['cancelling'] )
        answer = self.ok( 'job.restart_with_changes', { 'mode': 'requeue', 'values': { 'shot_cut_threshold': 0.5 } } )
        if cancel_first:
            self.assertEqual( answer['jobs'], [] )
        else:
            self.assertEqual( answer['jobs'], [ first, second ] )
            self.assertTrue( self.ok( 'job.cancel_all' )['cancelling'] )
        release.set()
        self.wire.wait_for( lambda m: m.get( 'name' ) == 'config.applied', 'config.applied' )
        listing = self.ok( 'job.list' )
        self.assertEqual( { row['job']: row['state'] for row in listing['jobs'] },
                          { first: 'cancelled', second: 'cancelled' } )
        self.assertIn( 'shot_cut_threshold = 0.5', self.local_text() )

    def test_refused_before_anything_when_the_change_would_not_pass( self ):
        job = self.hold_running( 'a.mp4' )
        self.refused( 'job.restart_with_changes', { 'mode': 'resume', 'values': { 'shot_cut_threshold': 7 } },
                      'config.invalid' )
        self.refused( 'job.restart_with_changes', { 'mode': 'later', 'values': { 'shot_cut_threshold': 0.5 } },
                      'command.bad_params' )
        self.refused( 'job.restart_with_changes', { 'mode': 'resume' }, 'command.bad_params' )
        self.let_run()
        self.wait_state( job, 'completed' )
        self.assertNotIn( 'state:paused', self.story( job ) )

    def test_with_no_job_it_is_written_at_once( self ):
        self.assertEqual( self.ok( 'job.restart_with_changes', { 'mode': 'resume', 'values': { 'shot_cut_threshold': 0.5 } } ),
                          { 'mode': 'resume', 'jobs': [] } )
        self.assertIn( 'shot_cut_threshold = 0.5', self.local_text() )
        applied, = self.events_named( 'config.applied' )
        self.assertIsNone( applied['id'] )
        self.assertEqual( set( applied ), { 'id', 'moves', 'may_move' } )


class _PhotoChangesTest( _ChangesTest ):

    def setUp( self ):
        super().setUp()
        self.photo = Path( self.tmp, 'source.png' )
        self.files[self.photo.name] = str( self.photo )
        self.image = np.random.default_rng( 78 ).integers( 0, 256, ( 256, 256, 3 ), dtype=np.uint8 )
        self.assertTrue( cv2.imwrite( str( self.photo ), self.image ) )
        self.original = self.photo.read_bytes()
        self.output = Path( self.tmp, 'photo-output' )
        self.entered, self.release = threading.Event(), threading.Event()
        self.enterContext( mock.patch.multiple(
            betaconst, picture_path_censored=str( self.output ),
            look_preview_dir=os.path.join( self.tmp, 'preview' ), run_key_dir=os.path.join( self.tmp, 'run_keys' ),
            file_hash_cache_path=os.path.join( self.tmp, 'file_hashes.json' ) ) )
        self.enterContext( mock.patch.object( bu_cache, 'PIC_HASH_DIR', os.path.join( self.tmp, 'detections' ) ) )
        self.enterContext( mock.patch.object( bu_cache, '_recorded_run_keys', set() ) )
        self.enterContext( mock.patch.multiple( bu_hash, _file_hash_memo=None, _file_hash_memo_dirty=False ) )
        self.enterContext( mock.patch.object( bu_serve_catalog, '_open_quietly', return_value=None ) )
        store = bu_serve_config.store()
        store.base['log_path'] = os.path.join( self.tmp, 'engine.log' )
        store.base['stats_path'] = os.path.join( self.tmp, 'stats.jsonl' )
        self.raw = bu_preview.raw_detections(
            [ dict( x=60, y=50, w=50, h=38, label='exposed_breast' ) ], 256, 256 )
        self.real_detections = bu_photo.raw_boxes_for_all_sizes
        self.detect = self.enterContext( mock.patch.object(
            bu_photo, 'raw_boxes_for_all_sizes', return_value=( [ self.raw ], False ) ) )
        self.worker_errors = self.enterContext( mock.patch.object( self.logger, 'error', wraps=self.logger.error ) )
        self.addCleanup( random.setstate, random.getstate() )
        random.seed( 77 )
        self.addCleanup( self.finish_worker )
        self.server.jobs._load_session_override = self.hold_session
        self.ok( 'config.set', { 'values': { 'items_to_censor': [ 'exposed_breast' ] } } )

    def without_retinanet_promotion_source( self ):
        labels = retinanet_v2.SUPPORTED_LABELS
        self.assertIn( 'exposed_breast', labels )
        return mock.patch.object( retinanet_v2, 'SUPPORTED_LABELS', labels - { 'exposed_breast' } )

    def photo_without_promotion_source( self ):
        process = bu_photo.process_one_photo

        def process_with_missing_source( *args, **kwargs ):
            # Model capability changes at the photo input, so the real per-file check owns the outcome.
            with self.without_retinanet_promotion_source():
                return process( *args, **kwargs )

        return mock.patch.object( bu_photo, 'process_one_photo', side_effect=process_with_missing_source )

    def finish_worker( self ):
        self.release.set()
        self.server.stop_jobs()
        self.worker_errors.assert_not_called()

    def hold_session( self ):
        self.entered.set()
        if not self.release.wait( WAIT ):
            raise AssertionError( "the test did not release the detector session" )
        return 'session'

    def start_photo( self, overrides=None ):
        job = self.submit( self.photo.name, overrides=overrides )
        self.assertTrue( self.entered.wait( WAIT ) )
        return job

    def final_state( self, job ):
        return self.wire.wait_for(
            lambda m: m.get( 'name' ) == 'job.state' and m['data']['job'] == job
            and m['data']['state'] in ( 'completed', 'cancelled', 'stopped' ), 'final job state' )['data']


class TestReverseEligibility( _PhotoChangesTest ):

    UNAVAILABLE = [ 'covered_armpits', 'covered_anus' ]
    SHOW = 'reverse.windows.exposed_breast.censor_style'
    TRIGGER = 'reverse.trigger.labels'
    CENSOR = 'reverse.censor.labels'
    PROMOTION = 'detector_backend.retinanet_v2.class_promotion'

    def setUp( self ):
        super().setUp()
        # Keep the saved choices from the other model, as in a backend switch.
        self.ok( 'config.set', { 'values': {
            'detector_backend.selected': 'nudenet_v3', 'items_to_censor': self.UNAVAILABLE,
        } } )
        self.ok( 'config.set', { 'values': {
            'detector_backend.selected': 'retinanet_v2', 'reverse.enabled': True,
            'move_completed_sources': True,
        } } )
        supported = sorted( bu_detector.supported_labels( 'retinanet_v2' ) )
        self.assertEqual( 16, len( supported ) )
        self.assertTrue( set( supported ).isdisjoint( self.UNAVAILABLE ) )
        raw = bu_preview.raw_detections( [
            dict( label=label, x=20 + 48 * ( i % 4 ), y=20 + 48 * ( i // 4 ), w=42, h=38 )
            for i, label in enumerate( supported )
        ], 256, 256 )
        self.assertEqual( set( supported ), { box['class_id'] for box in raw } )
        self.detect.return_value = [ raw ], False

    def test_idle_rejects_both_impossible_configs_for_stills_and_video( self ):
        self.ok( 'config.set', { 'values': { 'item_overrides.exposed_breast.censor_style':
                                             { 'type': 'bar', 'color': [ 0, 0, 0 ] } } } )
        before = self.local_text()
        inherited_show = { self.CENSOR: [], 'reverse.windows.exposed_breast.censor_shape': 'ellipse' }
        weighted_show = { self.CENSOR: [], self.SHOW: [
            { 'type': 'show', 'weight': 1 }, { 'type': 'show', 'weight': 2 },
        ] }
        for overrides in ( {}, inherited_show, weighted_show, { **inherited_show, 'debug_mode': 2 } ):
            for source in ( str( self.photo ), self.files['a.mp4'] ):
                with self.subTest( source=Path( source ).suffix, overrides=overrides ):
                    self.refused( 'job.submit', { 'files': [ source ], 'overrides': overrides },
                                  'job.nothing_to_render' )
        self.assertEqual( [], self.lock_calls )
        self.assertEqual( [], self.pipeline.started )
        self.assertFalse( self.output.exists() )
        self.assertEqual( self.original, self.photo.read_bytes() )
        self.assertEqual( before, self.local_text() )
        self.detect.assert_not_called()

    def test_queued_overrides_allow_supported_backend_and_reject_show_only( self ):
        self.release.set()
        before = self.local_text()
        self.ok( 'job.pause_all' )
        allowed = self.submit( 'b.mp4', overrides={ 'detector_backend.selected': 'nudenet_v3' } )
        rejected = self.submit( self.photo.name, overrides={ self.CENSOR: [], self.SHOW: { 'type': 'show' } } )
        self.ok( 'job.resume_all' )
        final = self.wait_state( rejected, 'stopped' )
        self.assertEqual( 'job.nothing_to_render', final['code'] )
        self.assertEqual( { 'total': 1, 'processed': 0, 'skipped': 0, 'failed': 0 }, final['counts'] )
        schemas.validate_event_data( 'job.state', final )
        self.assertEqual( [ 'state:queued', 'state:running', 'error:job.nothing_to_render', 'state:stopped' ],
                          self.story( rejected ) )
        self.wait_state( allowed, 'completed' )
        self.assertEqual( [ 'b.mp4' ], self.pipeline.started )
        self.assertFalse( self.output.exists() )
        self.assertEqual( self.original, self.photo.read_bytes() )
        self.assertEqual( before, self.local_text() )
        self.detect.assert_not_called()

    def test_active_resume_rechecks_show_only( self ):
        self.ok( 'config.set', { 'values': { self.TRIGGER: [ 'exposed_breast' ],
                                             self.CENSOR: [], self.SHOW: { 'type': 'show' } } } )
        job = self.start_photo()
        self.ok( 'job.pause', { 'job': job } )
        self.release.set()
        self.wait_state( job, 'paused' )
        self.ok( 'job.restart_with_changes', { 'mode': 'resume', 'values': { self.TRIGGER: self.UNAVAILABLE } } )
        self.wire.wait_for( lambda m: m.get( 'name' ) == 'config.applied', 'config.applied' )
        self.ok( 'job.resume', { 'job': job } )
        final = self.wait_state( job, 'stopped' )
        self.assertEqual( 'job.nothing_to_render', final['code'] )
        self.assertEqual( 0, final['counts']['processed'] )
        self.assertEqual( self.original, self.photo.read_bytes() )
        self.assertFalse( self.output.exists() )
        self.detect.assert_not_called()

    def test_mixed_job_fails_the_still_without_a_promotion_source_and_runs_both_videos( self ):
        self.release.set()
        self.ok( 'config.set', { 'values': { self.PROMOTION: {
            'covered_anus': { 'from': 'exposed_breast', 'require_rendered_target': True },
        } } } )
        before = self.local_text()
        with self.without_retinanet_promotion_source():
            self.refused( 'job.submit', { 'files': [ str( self.photo ) ] }, 'job.nothing_to_render' )
        with self.photo_without_promotion_source():
            job = self.submit( 'a.mp4', self.photo.name, 'b.mp4' )
            final = self.wait_state( job, 'completed' )
        self.assertEqual( { 'total': 3, 'processed': 2, 'failed': 1, 'skipped': 0 }, final['counts'] )
        error, = [ event for event in self.events_named( 'job.error' ) if event['job'] == job ]
        self.assertEqual( { 'job': job, 'file': 1, 'code': 'job.nothing_to_render', 'params': {} }, error )
        schemas.validate_event_data( 'job.error', error )
        self.assertEqual( [ 'a.mp4', 'b.mp4' ], self.pipeline.started )
        self.assertEqual( [], list( self.output.rglob( '*' ) ) )
        self.assertEqual( self.original, self.photo.read_bytes() )
        self.assertEqual( before, self.local_text() )
        self.detect.assert_not_called()

    def test_video_trigger_promotion_uses_effective_rules_and_target_gate( self ):
        import betautils_track as bu_track

        video = self.files['a.mp4']
        photo = str( self.photo )
        target = 'covered_anus'
        raw = { 'class_id': 'exposed_breast', 'score': 0.99, 'x': 20, 'y': 20,
                'w': 40, 'h': 40, 't': 0.25, 'size': 640 }
        supported = { 'label': 'face_femme', 'overlap': 'anywhere' }
        unavailable = { 'label': 'covered_armpits', 'overlap': 'anywhere' }
        evidence_box = { **raw, 'class_id': supported['label'], 'x': 65, 'w': 30 }
        self.ok( 'config.set', { 'values': { self.CENSOR: [], self.TRIGGER: [ target ] } } )
        cases = ( ( True, None, supported, False ),
                  ( True, {}, supported, True ),
                  ( False, None, supported, True ),
                  ( False, None, unavailable, False ) )
        promotion = tuple( self.PROMOTION.split( '.' ) )
        for gate, window, evidence, possible in cases:
            with self.subTest( gate=gate, window=window, evidence=evidence ):
                rule = { 'from': 'exposed_breast', 'require_rendered_target': gate,
                         'requires': [ evidence ] }
                overrides = { promotion: { target: rule } }
                if window is not None:
                    overrides[('reverse', 'windows', target)] = window
                photo_overrides = overrides
                if possible:
                    photo_overrides = { **overrides, promotion: { target: { **rule, 'requires': [ unavailable ] } } }
                with self.assertRaises( bu_proto.ProtocolError ) as error:
                    bu_serve_job.start_checks( photo_overrides, [ photo ] )
                self.assertEqual( 'job.nothing_to_render', error.exception.code )
                if not possible:
                    with self.assertRaises( bu_proto.ProtocolError ) as error:
                        bu_serve_job.start_checks( overrides, [ video ] )
                    self.assertEqual( 'job.nothing_to_render', error.exception.code )
                    continue
                evaluation = bu_serve_job.start_checks( overrides, [ video, photo ] )
                with bu_serve_config.store().evaluation_applied( evaluation ):
                    self.assertEqual( [], bu_track.trigger_detection_times( [ raw ], 100, 100 ) )
                    self.assertEqual( [ 0.25 ], bu_track.trigger_detection_times( [ raw, evidence_box ], 100, 100 ) )
                    self.assertEqual( 0.0, bu_reverse.frame_alpha_for_still( [ raw ] ) )

    def test_detectable_censor_debug_and_triggered_show_still_change_pixels( self ):
        self.release.set()
        self.ok( 'config.set', { 'values': { 'move_completed_sources': False } } )
        label = 'exposed_breast'
        cases = (
            { self.CENSOR: [ label ], self.TRIGGER: self.UNAVAILABLE,
              'reverse.censor.overrides.exposed_breast.censor_style': { 'type': 'bar', 'color': [ 0, 0, 0 ] } },
            { self.CENSOR: [], 'debug_mode': 1 },
            { self.CENSOR: [], self.TRIGGER: [ label ], self.SHOW: { 'type': 'show' } },
        )
        before = self.local_text()
        for overrides in cases:
            with self.subTest( overrides=overrides ):
                job = self.submit( self.photo.name, overrides=overrides )
                final = self.wait_state( job, 'completed' )
                self.assertEqual( 1, final['counts']['processed'] )
                result, = [ event['output'] for event in self.events_named( 'job.file' )
                            if event['job'] == job and event.get( 'output' ) ]
                rendered = cv2.imread( result )
                self.assertEqual( self.image.shape, rendered.shape )
                self.assertTrue( np.any( self.image != rendered ) )
        self.assertEqual( before, self.local_text() )

    def test_invalid_reverse_window_reports_validation_before_eligibility( self ):
        error = self.refused( 'job.submit', { 'files': [ str( self.photo ) ], 'overrides': {
            self.CENSOR: [], self.SHOW: { 'type': 'bar', 'color': [ 0, 0, 0 ] },
        } }, 'config.invalid' )
        self.assertTrue( any( problem['params'].get( 'rule' ) == 'reverse_window_style.not_show'
                              for problem in error['problems'] ), error )
        self.assertEqual( [], self.lock_calls )
        self.detect.assert_not_called()

    def test_process_backend_override_wins_over_job_choice( self ):
        overrides = { ('detector_backend', 'selected'): 'nudenet_v3' }
        with mock.patch.dict( os.environ, { 'BETASUITE_DETECTOR_BACKEND_OVERRIDE': 'retinanet_v2' } ):
            with self.assertRaises( bu_proto.ProtocolError ) as error:
                bu_serve_job.start_checks( overrides, [ str( self.photo ) ] )
            self.assertEqual( 'job.nothing_to_render', error.exception.code )
        with mock.patch.dict( os.environ, { 'BETASUITE_DETECTOR_BACKEND_OVERRIDE': 'nudenet_v3' } ):
            bu_serve_job.start_checks( { ('detector_backend', 'selected'): 'retinanet_v2' }, [ str( self.photo ) ] )


class TestDispatchSettings( _PhotoChangesTest ):

    BACKEND = 'detector_backend.selected'
    SELECTION = 'items_to_censor'
    SELECTED = [ 'exposed_breast' ]
    OTHER = [ 'covered_breast' ]
    LOOK = 'item_overrides.exposed_breast.censor_style'

    def setUp( self ):
        super().setUp()
        random.seed( 701 )

    def edit_externally( self, *assignments ):
        tool = Path( __file__ ).resolve().parents[1] / 'tools' / 'setup' / 'local_config.py'
        result = subprocess.run( [ sys.executable, str( tool ), '--path', self.local,
                                   '--log-file', os.path.join( self.tmp, 'local_config.log' ),
                                   'set', *assignments ],
                                 capture_output=True, text=True, timeout=WAIT )
        self.assertEqual( result.returncode, 0, ( result.stdout, result.stderr ) )

    def select_externally( self, labels ):
        self.edit_externally( '%s=%r'%( self.SELECTION, labels ) )

    def select_in_engine( self, labels ):
        return self.ok( 'config.set', { 'values': { self.SELECTION: labels } } )

    def assert_saved_selection( self, labels ):
        result = self.ok( 'config.get', { 'paths': [ self.SELECTION ], 'labels': True } )
        row, = result['settings']
        self.assertEqual( ( row['path'], row['value'], row['source'] ), ( self.SELECTION, labels, 'local' ) )
        self.assertEqual( labels, [ label['label'] for label in result['labels'] if label['rendered'] ] )

    def result_path( self, job, outcome='processed' ):
        final = self.final_state( job )
        self.assertEqual( 'completed', final['state'], final )
        self.assertEqual( 1, final['counts'][outcome], final )
        row, = [ event for event in self.events_named( 'job.file' ) if event['job'] == job and 'output' in event ]
        result = Path( row['output'] )
        self.assertEqual( self.output, result.parent )
        self.assertEqual( self.original, self.photo.read_bytes() )
        return result

    def assert_censored( self, job ):
        output = self.result_path( job )
        rendered = cv2.imread( str( output ) )
        self.assertEqual( self.image.shape, rendered.shape )
        self.assertTrue( np.any( rendered != self.image ) )
        return output

    def estimate_photo( self, cache, overrides=None ):
        with mock.patch.object( bu_serve_estimate, 'answer', wraps=bu_serve_estimate.answer ) as answer:
            result = self.ok( 'job.estimate', { 'files': [ str( self.photo ) ], 'overrides': overrides or {} } )
        schemas.validate_command_result( 'job.estimate', result )
        self.assertEqual( cache, result['files'][0]['detect_cache'] )
        self.assertFalse( result['probing'] )
        return answer.call_args.args[1]

    def saved_backend( self ):
        view = self.ok( 'config.get', { 'paths': [ self.BACKEND ] } )
        schemas.validate_command_result( 'config.get', view )
        return view['settings'][0]['value']

    def check_estimate_and_worker_cache( self, external ):
        self.ok( 'config.set', { 'values': { self.BACKEND: 'nudenet_v3' } } )
        if external:
            self.edit_externally( self.BACKEND + "='retinanet_v2'" )
        else:
            self.ok( 'config.set', { 'values': { self.BACKEND: 'retinanet_v2' } } )
        before, loaded, rng = harness.snapshot(), bu_local.LOADED, random.getstate()
        idle = self.estimate_photo( 'fresh' )
        self.assertEqual( 'retinanet_v2', idle['backend'] )
        pixel_hash, _width, _height = bu_serve_estimate.read_photo( str( self.photo ) )
        for size in idle['sizes']:
            bu_hash.write_json( self.raw, bu_cache.pic_hash_path_for( pixel_hash, size, idle['min_prob'], idle['backend'] ) )
        self.assertEqual( idle, self.estimate_photo( 'cached' ) )
        self.ok( 'job.pause_all' )
        job = self.submit( self.photo.name )
        self.assertEqual( 'retinanet_v2', self.saved_backend() )
        self.assertEqual( idle, self.estimate_photo( 'cached' ) )
        self.assertEqual( before, harness.snapshot() )
        self.assertIs( loaded, bu_local.LOADED )
        self.assertEqual( rng, random.getstate() )

        self.detect.side_effect = self.real_detections
        with mock.patch.object( bu_detector.get_detector( 'retinanet_v2' ), 'raw_boxes_for_img' ) as neural_net:
            self.release.set()
            self.ok( 'job.resume_all' )
            self.assert_censored( job )
        self.detect.assert_called_once()
        neural_net.assert_not_called()

    def test_estimate_and_worker_cache_after_external_edit( self ):
        self.check_estimate_and_worker_cache( external=True )

    def test_estimate_and_worker_cache_after_engine_edit( self ):
        self.check_estimate_and_worker_cache( external=False )

    def check_busy_estimate_refresh( self, external ):
        self.ok( 'config.set', { 'values': { self.BACKEND: 'nudenet_v3' } } )
        self.ok( 'job.pause_all' )
        self.submit( self.photo.name )
        if external:
            self.edit_externally( self.BACKEND + "='retinanet_v2'", "preview_encode_preset='superfast'" )
        self.assertEqual( 'nudenet_v3', self.saved_backend() )
        self.assertEqual( 'nudenet_v3', self.estimate_photo( 'fresh' )['backend'] )
        before = self.local_text()
        self.ok( 'job.restart_with_changes', { 'mode': 'requeue', 'values': {
            self.BACKEND: 'retinanet_v2', 'preview_encode_preset': 'superfast',
        } } )
        applied = self.wire.wait_for( lambda m: m.get( 'name' ) == 'config.applied', 'estimate refresh' )
        self.assertEqual( external, before == self.local_text() )
        if external:
            self.assertEqual( [], applied['data']['moves'] )
        self.assertEqual( 'retinanet_v2', self.saved_backend() )
        ctx = self.estimate_photo( 'fresh', { 'preview_mode_enabled': True } )
        self.assertEqual( ( 'retinanet_v2', 'superfast' ), ( ctx['backend'], ctx['identity']['preset'] ) )

    def test_busy_estimate_refresh_after_write( self ):
        self.check_busy_estimate_refresh( external=False )

    def test_busy_estimate_refresh_after_same_value_write( self ):
        self.check_busy_estimate_refresh( external=True )

    def test_busy_preview_estimate_uses_saved_presets_during_worker_override( self ):
        self.ok( 'config.set', { 'values': {
            'preview_mode_enabled': True, 'preview_encode_preset': 'superfast', 'encode_preset': 'medium',
        } } )
        job = self.start_photo( { 'preview_encode_preset': 'ultrafast', 'encode_preset': 'fast' } )
        self.assertEqual( ( 'ultrafast', 'fast' ), ( betaconfig.preview_encode_preset, betaconfig.encode_preset ) )
        with mock.patch.object( bu_store.ConfigStore, 'evaluate',
                                side_effect=AssertionError( 'busy reads must use saved settings' ) ):
            preview = self.estimate_photo( 'fresh' )
            full = self.estimate_photo( 'fresh', { 'preview_mode_enabled': False, 'encode_preset': 'slow' } )
        self.assertEqual( ( True, 'superfast' ), ( preview['preview'], preview['identity']['preset'] ) )
        self.assertEqual( ( False, 'medium' ), ( full['preview'], full['identity']['preset'] ) )
        self.release.set()
        self.assert_censored( job )

    def test_busy_estimate_and_config_get_share_one_saved_read( self ):
        self.ok( 'config.set', { 'values': { self.BACKEND: 'nudenet_v3' } } )
        self.ok( 'job.pause_all' )
        settings_view = bu_serve_config._settings_view

        def edit_after_read( *args, **kwargs ):
            view = settings_view( *args, **kwargs )
            self.edit_externally( self.BACKEND + "='retinanet_v2'" )
            return view

        with mock.patch.object( bu_serve_config, '_settings_view', edit_after_read ):
            self.submit( self.photo.name )
        self.assertEqual( 'nudenet_v3', self.saved_backend() )
        self.assertEqual( 'nudenet_v3', self.estimate_photo( 'fresh' )['backend'] )
        self.ok( 'job.cancel_all' )
        self.assertEqual( 'retinanet_v2', self.saved_backend() )
        self.assertEqual( 'retinanet_v2', self.estimate_photo( 'fresh' )['backend'] )

    def test_external_selection_before_submit( self ):
        bu_serve_config.store().base[self.SELECTION] = []
        self.select_in_engine( [] )
        self.refused( 'job.submit', { 'files': [ str( self.photo ) ] }, 'job.nothing_to_render' )
        self.select_externally( self.SELECTED )
        self.assert_saved_selection( self.SELECTED )
        self.release.set()
        self.assert_censored( self.submit( self.photo.name ) )

    def test_same_value_save_keeps_the_external_selection( self ):
        self.select_in_engine( self.OTHER )
        self.select_externally( self.SELECTED )
        saved = self.local_text()
        self.assertFalse( self.select_in_engine( self.SELECTED )['written'] )
        self.release.set()
        self.assert_censored( self.submit( self.photo.name ) )
        self.assertEqual( saved, self.local_text() )

    def test_external_selection_before_resume( self ):
        self.select_in_engine( self.OTHER )
        job = self.start_photo()
        self.ok( 'job.pause_all' )
        self.release.set()
        self.wait_state( job, 'paused' )
        self.detect.assert_not_called()
        self.select_externally( self.SELECTED )
        self.ok( 'job.resume_all' )
        self.assert_censored( job )

    def test_external_selection_before_restored_dispatch( self ):
        self.select_in_engine( self.OTHER )
        path = os.path.join( self.tmp, 'queue.json' )
        self.server.jobs._store_path = path
        self.ok( 'job.pause_all' )
        job = self.submit( self.photo.name )
        self.server.stop_jobs()
        self.wire.messages.clear()
        self.server.jobs = bu_serve_job.JobQueue(
            self.server.send_event, self.logger, pipeline=self.pipeline,
            acquire_lock=self._lock, load_session=self.hold_session, store_path=path )
        self.assertTrue( self.server.jobs.jobs[job].restored )
        self.select_externally( self.SELECTED )
        self.release.set()
        self.ok( 'job.resume_all' )
        self.assert_censored( job )

    def test_edit_after_validation_affects_the_next_dispatch_and_deferred_write( self ):
        self.select_in_engine( self.OTHER )
        self.ok( 'job.pause_all' )
        first = self.submit( self.photo.name )
        second = self.submit( self.photo.name )
        self.edit_externally( "items_to_censor=['exposed_breast']", 'global_min_prob=0.13' )
        validated, proceed = threading.Event(), threading.Event()
        start_checks = bu_serve_job.start_checks
        seen = []

        def hold_after_check( overrides, files ):
            evaluation = start_checks( overrides, files )
            # Populate the resolved-label cache for the live settings in the gap.
            bu_config.get_parts_to_blur()
            validated.set()
            if not proceed.wait( WAIT ):
                raise AssertionError( 'the test did not release dispatch after validation' )
            return evaluation

        def observe_detection( *_args ):
            seen.append( ( betaconfig.items_to_censor, sorted( bu_local.LOADED.overridden_names() ) ) )
            return [ self.raw ], False

        self.detect.side_effect = observe_detection
        self.release.set()
        # The dispatch scope must unwind before callbacks apply current saved changes.
        betaconfig.stats_enabled = False
        before = harness.snapshot()
        loaded = bu_local.LOADED
        idle = []
        self.server.jobs.when_idle( 'observe', lambda: idle.append( ( harness.snapshot(), bu_local.LOADED ) ) )
        with mock.patch.object( bu_serve_job, 'start_checks', hold_after_check ):
            try:
                self.ok( 'job.resume_all' )
                self.assertTrue( validated.wait( WAIT ) )
                self.select_externally( [] )
                self.assert_saved_selection( self.OTHER )
                self.ok( 'config.set', { 'values': { 'encode_crf': 23 }, 'when': 'after_jobs' } )
            finally:
                proceed.set()
            self.assert_censored( first )
            final = self.final_state( second )
        self.assertEqual( ( 'stopped', 'job.nothing_to_render', 0 ),
                          ( final['state'], final.get( 'code' ), final['counts']['processed'] ) )
        self.assertEqual( [ ( self.SELECTED, [ 'global_min_prob', self.SELECTION ] ) ], seen )
        self.assertEqual( [ ( before, loaded ) ], idle )
        self.assert_saved_selection( [] )
        self.assertIn( 'encode_crf = 23', self.local_text() )
        self.assertEqual( [], self.ok( 'config.pending' )['pending'] )

    def test_last_job_restores_settings_before_the_deferred_write( self ):
        self.select_in_engine( self.OTHER )
        self.select_externally( self.SELECTED )
        before = harness.snapshot()
        loaded = bu_local.LOADED
        job = self.start_photo()
        idle = []
        self.server.jobs.when_idle( 'observe', lambda: idle.append( ( harness.snapshot(), bu_local.LOADED ) ) )
        result = self.ok( 'config.set', { 'values': { 'encode_crf': 23 }, 'when': 'after_jobs' } )
        self.release.set()
        self.assert_censored( job )
        self.assertEqual( [ ( before, loaded ) ], idle )
        self.assertEqual( [ result['id'] ], [ event['id'] for event in self.events_named( 'config.applied' ) ] )
        self.assertEqual( 23, betaconfig.encode_crf )
        self.assertEqual( self.SELECTED, betaconfig.items_to_censor )

    def test_render_override_and_latest_saved_detection_share_only_raw_cache( self ):
        self.select_in_engine( self.OTHER )
        self.edit_externally( "items_to_censor=['exposed_breast']", 'global_min_prob=0.13',
                              "item_overrides={'exposed_breast': {'censor_style': {'type': 'bar', 'color': [0, 0, 0]}}}" )
        self.release.set()
        self.detect.side_effect = self.real_detections
        saved = self.local_text()
        overrides = { self.LOOK: { 'type': 'bar', 'color': [ 255, 255, 255 ] } }
        with mock.patch.object( bu_detector.get_detector(), 'raw_boxes_for_img', return_value=self.raw ) as detect:
            overridden = self.assert_censored( self.submit( self.photo.name, overrides=overrides ) )
            repeat = self.submit( self.photo.name, overrides=overrides )
            self.assertEqual( overridden, self.result_path( repeat, 'skipped' ) )
            normal = self.assert_censored( self.submit( self.photo.name ) )
        self.assertNotEqual( overridden.read_bytes(), normal.read_bytes() )
        self.assertEqual( saved, self.local_text() )
        run_keys = Path( betaconst.run_key_dir )
        overridden_keys = bu_cache.parse_picture_output_basename( overridden.stem )
        normal_keys = bu_cache.parse_picture_output_basename( normal.stem )
        self.assertEqual( len( normal_keys['sizes'] ), detect.call_count )
        self.assertEqual( overridden_keys['detection_key'], normal_keys['detection_key'] )
        self.assertNotEqual( overridden_keys['censor_key'], normal_keys['censor_key'] )
        manifest = json.loads( ( run_keys / ( 'detection-%s.json'%normal_keys['detection_key'] ) ).read_text() )
        self.assertEqual( 0.13, manifest['identity']['global_min_prob'] )
        for keys in ( overridden_keys, normal_keys ):
            manifest = json.loads( ( run_keys / ( 'censor-%s.json'%keys['censor_key'] ) ).read_text() )
            self.assertEqual( keys['censor_key'], bu_hash.dictionary_hash( manifest['identity'], betaconst.censor_key_len ) )


class TestResumePhotoChecks( _PhotoChangesTest ):

    def set_promotion_selection( self, labels ):
        self.ok( 'config.set', { 'values': {
            'detector_backend.selected': 'retinanet_v2', 'items_to_censor': labels,
            'detector_backend.retinanet_v2.class_promotion': {
                'covered_anus': { 'from': 'exposed_breast', 'require_rendered_target': True },
            },
        } } )

    def test_active_mixed_job_cannot_resume_photo_without_a_promotion_source( self ):
        self.release.set()
        self.set_promotion_selection( [ 'exposed_breast' ] )
        entered, release = threading.Event(), threading.Event()
        self.addCleanup( release.set )

        def hold_photo( *_args, **_kwargs ):
            entered.set()
            self.assertTrue( release.wait( WAIT ) )
            bu_signals.check()
            self.fail( 'the paused photo must not render' )

        with mock.patch.object( bu_photo, 'process_one_photo', side_effect=hold_photo ) as process:
            job = self.submit( 'a.mp4', self.photo.name )
            self.assertTrue( entered.wait( WAIT ) )
            self.ok( 'job.pause_all' )
            release.set()
            self.wait_state( job, 'paused' )
            self.ok( 'job.restart_with_changes', { 'mode': 'resume', 'values': {
                'items_to_censor': [ 'covered_anus' ],
            } } )
            self.wait_applied()
            # The source becomes unavailable after the video has finished.
            with self.without_retinanet_promotion_source(), mock.patch.object(
                    bu_serve_job, 'start_checks', wraps=bu_serve_job.start_checks ) as check:
                self.ok( 'job.resume_all' )
                final = self.final_state( job )
            check.assert_called_once_with( {}, [ str( self.photo ) ] )
        self.assertEqual( 'job.nothing_to_render', final['code'] )
        self.assertEqual( 1, final['counts']['processed'] )
        process.assert_called_once()
        self.assertEqual( [], list( self.output.rglob( '*' ) ) )
        self.assertEqual( self.original, self.photo.read_bytes() )

    def test_uninterrupted_mixed_job_reports_failed_photo_and_keeps_both_videos( self ):
        import betautils_run_record as bu_run_record

        sink = mock.Mock()
        self.server.jobs.runner.recorder = bu_run_record.RunRecorder( [ sink ] )
        self.release.set()
        self.set_promotion_selection( [ 'covered_anus' ] )
        with self.photo_without_promotion_source():
            job = self.submit( 'a.mp4', self.photo.name, 'b.mp4' )
            result = self.final_state( job )
        self.assertEqual( 'completed', result['state'] )
        self.assertEqual( { 'total': 3, 'processed': 2, 'failed': 1, 'skipped': 0 }, result['counts'] )
        self.assertEqual( [ 'a.mp4', 'b.mp4' ], self.pipeline.started )
        self.assertEqual( self.original, self.photo.read_bytes() )
        self.assertEqual( [], list( self.output.rglob( '*' ) ) )
        self.detect.assert_not_called()
        sink.record.assert_called_once()
        record = sink.record.call_args.args[0]
        self.assertEqual( bu_hash.md5_for_file( str( self.photo ), 16 ), record.hash )
        self.assertEqual( ( 'failed', 'job.nothing_to_render', None ), ( record.outcome, record.reason, record.output ) )
        error, = [ event for event in self.events_named( 'job.error' ) if event['job'] == job ]
        self.assertEqual( { 'job': job, 'file': 1, 'code': 'job.nothing_to_render', 'params': {} }, error )
        schemas.validate_event_data( 'job.error', error )
        self.assertEqual( [
            'state:queued', 'state:running', 'file0:started', 'decision:structure.profile', 'file0:processed',
            'file1:started', 'error:job.nothing_to_render', 'file1:failed',
            'file2:started', 'decision:structure.profile', 'file2:processed', 'state:completed',
        ], self.story( job ) )

    def test_supported_mixed_job_still_renders_the_photo( self ):
        self.release.set()
        self.set_promotion_selection( [ 'covered_anus' ] )
        job = self.submit( 'a.mp4', self.photo.name, 'b.mp4',
                           overrides={ 'items_to_censor': [ 'exposed_breast', 'covered_anus' ] } )
        result = self.final_state( job )
        self.assertEqual( 'completed', result['state'] )
        self.assertEqual( { 'total': 3, 'processed': 3, 'failed': 0, 'skipped': 0 }, result['counts'] )
        self.assertEqual( [ 'a.mp4', 'b.mp4' ], self.pipeline.started )
        self.assertEqual( self.original, self.photo.read_bytes() )
        rendered, = self.output.glob( '*.png' )
        self.assertTrue( np.any( cv2.imread( str( rendered ) ) != self.image ) )

    def apply_empty_selection( self, **extra ):
        self.ok( 'job.restart_with_changes', {
            'mode': 'resume', 'values': { 'items_to_censor': [], **extra } } )

    def wait_applied( self ):
        self.wire.wait_for( lambda m: m.get( 'name' ) == 'config.applied', 'config.applied' )

    def pause_all_and_change( self, overrides=None, **values ):
        job = self.start_photo( overrides )
        self.ok( 'job.pause_all' )
        self.release.set()
        self.wait_state( job, 'paused' )
        self.apply_empty_selection( **values )
        self.wait_applied()
        return job

    def assert_refused_before_output( self, job ):
        final = self.final_state( job )
        self.assertEqual( self.refused( 'job.submit', { 'files': [ str( self.photo ) ] },
                                       'job.nothing_to_render' ), {} )
        self.assertFalse( self.output.exists(), final )
        self.assertEqual( self.photo.read_bytes(), self.original )
        self.detect.assert_not_called()
        self.assertEqual( final['code'], 'job.nothing_to_render' )
        self.assertEqual( final['counts'], { 'total': 1, 'processed': 0, 'skipped': 0, 'failed': 0 } )
        self.assertEqual( self.story( job ), [ 'state:queued', 'state:running', 'state:paused',
                                              'state:running', 'error:job.nothing_to_render', 'state:stopped' ] )

    def test_resume_all_rejects_the_photo_before_writing_an_output( self ):
        job = self.pause_all_and_change()
        self.ok( 'job.resume_all' )
        self.assert_refused_before_output( job )

    def test_individual_resume_rechecks_the_changed_settings( self ):
        job = self.start_photo()
        self.ok( 'job.pause', { 'job': job } )
        self.release.set()
        self.wait_state( job, 'paused' )
        self.apply_empty_selection()
        self.wait_applied()
        self.ok( 'job.resume', { 'job': job } )
        self.assert_refused_before_output( job )

    def test_restart_with_changes_rechecks_before_automatic_resume( self ):
        job = self.start_photo()
        stopping = threading.Event()
        request_stop = bu_signals.request_stop

        def observe_stop( reason ):
            request_stop( reason )
            if reason == bu_signals.PAUSE:
                stopping.set()

        with mock.patch.object( bu_signals, 'request_stop', observe_stop ):
            self.apply_empty_selection()
            self.assertTrue( stopping.wait( WAIT ) )
            self.release.set()
            self.wait_applied()
        self.assert_refused_before_output( job )

    def test_resume_uses_the_jobs_label_override_over_the_changed_base( self ):
        job = self.pause_all_and_change( { 'items_to_censor': [ 'exposed_breast' ] } )
        self.assert_resume_renders( job )
        self.refused( 'job.submit', { 'files': [ str( self.photo ) ] }, 'job.nothing_to_render' )

    def test_resume_renders_a_reverse_only_photo( self ):
        job = self.pause_all_and_change( **{ 'reverse.enabled': True, 'reverse.empty_frame': 'obscure' } )
        self.assert_resume_renders( job )

    def assert_resume_renders( self, job ):
        self.ok( 'job.resume_all' )
        self.assertEqual( self.final_state( job )['state'], 'completed' )
        ( output, ) = self.output.iterdir()
        rendered = cv2.imread( str( output ) )
        self.assertEqual( rendered.shape, self.image.shape )
        self.assertTrue( np.any( rendered != self.image ) )

    @contextmanager
    def hold_refused_dispatch( self ):
        refused, proceed = threading.Event(), threading.Event()
        start_checks = bu_serve_job.start_checks

        def hold_refusal( overrides, files ):
            try:
                start_checks( overrides, files )
            except bu_proto.ProtocolError:
                refused.set()
                if not proceed.wait( WAIT ):
                    raise AssertionError( "the test did not release validation" )
                raise

        with mock.patch.object( bu_serve_job, 'start_checks', hold_refusal ):
            try:
                self.ok( 'job.resume_all' )
                self.assertTrue( refused.wait( WAIT ) )
                yield
            finally:
                proceed.set()

    def test_cancel_wins_during_a_refused_resume( self ):
        job = self.pause_all_and_change()
        with self.hold_refused_dispatch():
            self.ok( 'job.cancel', { 'job': job } )
        self.assertEqual( self.final_state( job )['state'], 'cancelled' )
        self.assertEqual( self.story( job ), [ 'state:queued', 'state:running', 'state:paused', 'state:cancelled' ] )
        self.assertFalse( self.output.exists() )

    def test_shutdown_keeps_the_job_recoverable_during_a_refused_resume( self ):
        self.assert_shutdown_during_refusal( cancel_all=False )

    def test_cancel_all_wins_over_shutdown_during_a_refused_resume( self ):
        self.assert_shutdown_during_refusal( cancel_all=True )

    def assert_shutdown_during_refusal( self, cancel_all ):
        path = os.path.join( self.tmp, 'queue.json' )
        self.server.jobs._store_path = path
        job = self.pause_all_and_change()
        stopping = threading.Event()
        queue = self.server.jobs
        notify_all = queue._cond.notify_all

        def observe_shutdown():
            if queue._stopping:
                stopping.set()
            notify_all()

        stopper = threading.Thread( target=self.server.stop_jobs )
        with mock.patch.object( queue._cond, 'notify_all', observe_shutdown ):
            try:
                with self.hold_refused_dispatch():
                    if cancel_all:
                        self.assertTrue( self.ok( 'job.cancel_all' )['cancelling'] )
                        # A stronger stop signal cannot restore work already
                        # removed from the saved queue by Cancel all.
                        bu_signals.request_interrupt()
                    stopper.start()
                    self.assertTrue( stopping.wait( WAIT ) )
            finally:
                if stopper.ident is not None:
                    stopper.join( WAIT )
        self.assertFalse( stopper.is_alive() )
        final = self.final_state( job )
        if cancel_all:
            self.assertEqual( final['state'], 'cancelled' )
        else:
            self.assertEqual( final['state'], 'stopped' )
            self.assertEqual( final['code'], 'engine.stopping' )
        self.assertEqual( self.story( job ), [ 'state:queued', 'state:running', 'state:paused',
                                              'state:' + final['state'] ] )
        self.assertEqual( [ row['job'] for row in bu_queue_store.load( path ) ], [] if cancel_all else [ job ] )
        self.assertFalse( self.output.exists() )


@schemas.needs_jsonschema
class TestSchemas( _ChangesTest ):

    def test_restart_id_is_a_nonempty_string_only_on_restart_messages( self ):
        command = 'job.restart_with_changes'
        data = { 'mode': 'resume', 'resets': [ 'encode_crf' ] }
        reply = { 'mode': 'resume', 'jobs': [] }
        events = {
            'config.applied': { 'id': None, 'moves': [], 'may_move': [] },
            'config.pending_failed': { 'id': None, 'error': { 'code': 'job.restart_timeout', 'params': {} } },
        }
        for tag in ( None, '', 4, 'attempt' ):
            with self.subTest( tag=tag ):
                for validate, name, payload in (
                    ( schemas.validate_command_data, command, data ),
                    ( schemas.validate_command_result, command, reply ),
                    *( ( schemas.validate_event_data, name, event ) for name, event in events.items() ),
                ):
                    tagged = { **payload, 'restart_id': tag }
                    if tag == 'attempt':
                        validate( name, tagged )
                    else:
                        with self.assertRaises( schemas.jsonschema.ValidationError ):
                            validate( name, tagged )
        for name, event in events.items():
            with self.assertRaises( schemas.jsonschema.ValidationError ):
                schemas.validate_event_data( name, { **event, 'id': 'deferred', 'restart_id': 'attempt' } )

    def test_messages( self ):
        job = self.hold_running( 'a.mp4' )
        self.ok( 'config.set', { 'values': { 'shot_cut_threshold': 0.5 }, 'when': 'after_jobs' } )
        self.server.pending.add( { 'shot_cut_threshold': 9 }, [] )
        self.let_run()
        self.wait_state( job, 'completed' )
        self.wire.wait_for( lambda m: m.get( 'name' ) == 'config.pending_failed', 'config.pending_failed' )
        for message in self.wire.messages:
            schemas.validate_message( message )
            if message['kind'] == 'event' and message['name'].startswith( 'config.' ):
                schemas.validate_event_data( message['name'], message['data'] )
            if message['kind'] == 'result' and message.get( 'ok' ) and message['name'].startswith( 'config.' ):
                schemas.validate_command_result( message['name'], message['data'] )
        schemas.validate_command_result( 'config.pending', { 'pending': self.server.pending.items() } )
        schemas.validate_command_result( 'job.restart_with_changes', { 'mode': 'requeue', 'jobs': [ 'j' ] } )
        schemas.validate_command_data( 'job.restart_with_changes', { 'mode': 'resume', 'resets': [ 'a' ] } )
