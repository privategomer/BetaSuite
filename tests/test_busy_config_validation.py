"""Exercise real queued photo output at the settings validation boundaries."""

import marshal
import os
import random
import subprocess
import threading
from contextlib import contextmanager
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np

import betaconfig
import betaconst
import betautils_cache_paths as bu_cache
import betautils_config as bu_config
import betautils_photo as bu_photo
import betautils_preview as bu_preview
import betautils_protocol as bu_proto
import betautils_serve_catalog as bu_serve_catalog
import betautils_serve_config as bu_serve_config
import betautils_serve_job as bu_serve_job

from tests import protocol_schemas as schemas
from tests.test_serve_changes import _ChangesTest, WAIT


class TestBusyConfigValidation( _ChangesTest ):

    def setUp( self ):
        super().setUp()
        self.current = bu_serve_config.store()
        self.current.base['items_to_censor'] = []
        self.current.base['log_path'] = os.path.join( self.tmp, 'engine.log' )
        self.current.base['stats_path'] = os.path.join( self.tmp, 'stats.jsonl' )
        self.ok( 'config.set', { 'values': { 'items_to_censor': [ 'exposed_breast' ], 'encode_crf': 20 } } )
        self.enterContext( mock.patch.multiple(
            betaconst, picture_path_censored=os.path.join( self.tmp, 'output' ),
            look_preview_dir=os.path.join( self.tmp, 'preview' ),
            run_key_dir=os.path.join( self.tmp, 'run_keys' ) ) )
        self.enterContext( mock.patch.object( bu_cache, 'PIC_HASH_DIR', os.path.join( self.tmp, 'detections' ) ) )
        self.enterContext( mock.patch.object( bu_serve_catalog, '_open_quietly', return_value=None ) )
        self.source = os.path.join( self.tmp, self._testMethodName + '.png' )
        self.files['photo'] = self.source
        self.image = np.random.default_rng( 78 ).integers( 0, 256, ( 256, 256, 3 ), dtype=np.uint8 )
        self.assertTrue( cv2.imwrite( self.source, self.image ) )
        self.raw = bu_preview.raw_detections(
            [ dict( x=60, y=50, w=50, h=38, label='covered_breast' ) ], 256, 256 )
        # Only the job selects the label in the fixture. Saved preferences
        # and the baseline both differ from the live config during render.
        self.overrides = { 'items_to_censor': [ 'covered_breast' ] }
        self.detecting = threading.Event()
        self.allow_detection = threading.Event()
        self.rendered = threading.Event()
        self.allow_finish = threading.Event()
        self.settings_threads = []
        self.labels = []
        render = bu_photo.render

        def detect( *_args ):
            self.detecting.set()
            if not self.allow_detection.wait( WAIT ):
                raise RuntimeError( 'test did not release detection' )
            self.labels.append( list( bu_config.rendered_labels() ) )
            return [ self.raw ], False

        def finish( *args ):
            result = render( *args )
            self.rendered.set()
            if not self.allow_finish.wait( WAIT ):
                raise RuntimeError( 'test did not release render' )
            return result

        for name, fn in ( ( 'raw_boxes_for_all_sizes', detect ), ( 'render', finish ) ):
            self.enterContext( mock.patch.object( bu_photo, name, fn ) )
        self.addCleanup( self.finish_workers )

    def finish_workers( self ):
        self.allow_detection.set()
        self.allow_finish.set()
        self.server.stop_jobs()
        for thread in self.settings_threads:
            thread.join( WAIT )
            self.assertFalse( thread.is_alive() )

    def queue_threads( self, gate_requeue=None ):
        def make_thread( *args, **kwargs ):
            if gate_requeue is not None and kwargs.get( 'name' ) == 'betarequeue':
                kwargs['target'] = gate_requeue( kwargs['target'] )
            work = threading.Thread( *args, **kwargs )
            if work.name in ( 'betarestart', 'betarequeue' ):
                self.settings_threads.append( work )
            return work

        # Windows subprocess.communicate starts its own pipe reader threads.
        queue_threading = mock.Mock( wraps=threading, Thread=make_thread )
        return mock.patch.object( bu_serve_job, 'threading', queue_threading )

    def assert_censored_and_reusable( self, job, changed_pixels=None ):
        self.wait_state( job, 'completed' )
        [ processed ] = [ event for event in self.events_named( 'job.file' )
                          if event['job'] == job and event['state'] == 'processed' ]
        output = processed['output']
        self.assertEqual( os.path.dirname( output ), os.path.join( self.tmp, 'output' ) )
        changed = np.count_nonzero( np.any( cv2.imread( output ) != self.image, axis=2 ) )
        self.assertGreater( changed, 0 )
        if changed_pixels is not None:
            self.assertEqual( changed, changed_pixels )
        self.assertEqual( self.labels, [ self.overrides['items_to_censor'] ] )
        again = self.submit( 'photo', overrides=self.overrides )
        self.wait_state( again, 'completed' )
        [ reused ] = [ event for event in self.events_named( 'job.file' )
                       if event['job'] == again and event['state'] == 'skipped' ]
        self.assertEqual( reused['output'], output )

    def during_validation( self, command, data, refused=False ):
        before = self.local_text()
        job = self.submit( 'photo', overrides=self.overrides )
        self.assertTrue( self.detecting.wait( WAIT ) )
        collect, run = bu_config._collect_validation_errors, subprocess.run
        command_thread = threading.current_thread()
        overlapped = threading.Event()

        def render_during_check():
            if threading.current_thread() is command_thread and not overlapped.is_set():
                overlapped.set()
                self.allow_detection.set()
                self.assertTrue( self.rendered.wait( WAIT ) )

        def in_process():
            # At baseline this runs after the live module has been replaced.
            render_during_check()
            return collect()

        def child( args, *pos, **kwargs ):
            if args[-1].endswith( 'betautils_serve_config_validation.py' ):
                render_during_check()
            return run( args, *pos, **kwargs )

        with mock.patch.object( bu_config, '_collect_validation_errors', in_process ), \
                mock.patch.object( subprocess, 'run', child ), \
                self.queue_threads():
            if refused:
                result = self.refused( command, data, 'config.invalid' )
            else:
                result = self.ok( command, data )
        self.assertTrue( overlapped.is_set() )
        self.assertEqual( self.local_text(), before )
        self.assertEqual( betaconfig.items_to_censor, [ 'covered_breast' ] )
        if refused:
            self.assertTrue( result['problems'] )
            self.assertEqual( self.server.pending.items(), [] )
            self.assertEqual( self.events_named( 'config.applied' ), [] )
            self.assertEqual( self.story( job )[:2], [ 'state:queued', 'state:running' ] )
        return job, result

    def check_change( self, command, data ):
        job, answer = self.during_validation( command, data )
        if command.startswith( 'config.' ):
            self.assertEqual( answer['when'], 'after_jobs' )
            self.assertFalse( answer['written'] )
            self.assertFalse( answer['dry_run'] )
        self.allow_finish.set()
        self.wire.wait_for( lambda item: item.get( 'name' ) == 'config.applied', 'config.applied' )
        self.assert_censored_and_reusable( job )
        self.assertEqual( betaconfig.items_to_censor, [ 'exposed_breast' ] )

    def test_deferred_set( self ):
        self.check_change( 'config.set', { 'values': { 'encode_crf': 21 }, 'when': 'after_jobs' } )
        self.assertIn( 'encode_crf = 21', self.local_text() )

    def test_deferred_reset( self ):
        self.check_change( 'config.reset', { 'paths': [ 'encode_crf' ], 'when': 'after_jobs' } )
        self.assertNotIn( 'encode_crf', self.local_text() )

    def test_restart_resume( self ):
        self.check_change( 'job.restart_with_changes', { 'values': { 'encode_crf': 21 }, 'mode': 'resume' } )

    def test_restart_requeue( self ):
        self.check_change( 'job.restart_with_changes', { 'values': { 'encode_crf': 21 }, 'mode': 'requeue' } )

    def test_invalid_restart_during_render( self ):
        job, _ = self.during_validation( 'job.restart_with_changes',
                                        { 'values': { 'shot_cut_threshold': 7 }, 'mode': 'requeue' }, refused=True )
        self.allow_finish.set()
        self.assert_censored_and_reusable( job )

    def during_requeue_gap( self, command, data ):
        self.ok( 'job.pause_all' )
        original_job = self.submit( 'photo', overrides=self.overrides )
        queue = self.server.jobs
        release_requeue, tried_dispatch = threading.Event(), threading.Event()
        could_dispatch = []
        evaluate, collect = self.current.evaluate, bu_config._collect_validation_errors
        command_thread = threading.current_thread()

        def gate_requeue( target ):
            def run():
                if not release_requeue.wait( WAIT ):
                    return
                unlocked = queue._cond.acquire( blocking=False )
                if unlocked:
                    queue._cond.release()
                could_dispatch.append( unlocked )
                tried_dispatch.set()
                target()
                # Admit the photo from this background thread to exercise the
                # same idle reader race and pixel check after the restart.
                queue.submit( SimpleNamespace( after_reply=lambda announce: announce() ),
                              { 'files': [ self.source ], 'overrides': self.overrides } )
            return run

        def evaluate_as_requeue_starts( *args, **kwargs ):
            if threading.current_thread() is command_thread and not release_requeue.is_set():
                release_requeue.set()
                self.assertTrue( tried_dispatch.wait( WAIT ) )
                if could_dispatch[0]:
                    # On the buggy path let the replacement reach detection
                    # before the idle reader substitutes the defaults.
                    self.assertTrue( self.detecting.wait( WAIT ) )
            return evaluate( *args, **kwargs )

        def collect_while_rendering():
            if threading.current_thread() is command_thread and could_dispatch == [ True ]:
                self.allow_detection.set()
                self.assertTrue( self.rendered.wait( WAIT ) )
            return collect()

        try:
            with self.queue_threads( gate_requeue ):
                self.ok( 'job.restart_with_changes', { 'values': { 'encode_crf': 21 }, 'mode': 'requeue' } )
            # Requeue now keeps the original live until the change commits.
            # Make the queue idle explicitly while the settings thread waits.
            self.ok( 'job.cancel', { 'job': original_job } )
            self.wait_state( original_job, 'cancelled' )
            self.ok( 'job.resume_all' )
            self.assertFalse( queue.busy )
            with mock.patch.object( self.current, 'evaluate', evaluate_as_requeue_starts ), \
                    mock.patch.object( bu_config, '_collect_validation_errors', collect_while_rendering ):
                answer = self.ok( command, data )
            self.assertTrue( tried_dispatch.is_set() )
        finally:
            release_requeue.set()
            self.allow_detection.set()
            self.allow_finish.set()
        self.assertTrue( self.detecting.wait( WAIT ) )
        [ replacement ] = [ row for row in self.ok( 'job.list' )['jobs'] if row['job'] != original_job ]
        self.assertEqual( replacement['overrides'], self.overrides )
        self.assert_censored_and_reusable( replacement['job'] )
        self.assertEqual( could_dispatch, [ False ] )
        return answer

    def test_config_get_during_requeue( self ):
        answer = self.during_requeue_gap( 'config.get', { 'paths': [ 'encode_crf' ] } )
        self.assertEqual( answer['settings'][0]['value'], 20 )

    def test_estimate_during_requeue( self ):
        self.during_requeue_gap( 'job.estimate', { 'files': [ self.source ] } )

    def test_preview_during_requeue( self ):
        answer = self.during_requeue_gap( 'preview.look', { 'previews': [ { 'image': self.source, 'boxes': [] } ],
                                                           'overrides': { 'encode_crf': 19 } } )
        self.assertEqual( os.path.dirname( answer['previews'][0]['path'] ), os.path.join( self.tmp, 'preview' ) )

    def requeue_across_reader( self, command, data ):
        # Match the independent probe's exposed label and measure its exact
        # pixel count. Saved settings select a different label.
        self.ok( 'config.set', { 'values': { 'items_to_censor': [ 'covered_breast' ] } } )
        self.overrides = { 'items_to_censor': [ 'exposed_breast' ] }
        self.raw = bu_preview.raw_detections(
            [ dict( x=60, y=50, w=50, h=38, label='exposed_breast' ) ], 256, 256 )
        self.ok( 'job.pause_all' )
        original = self.submit( 'photo', overrides=self.overrides )
        release, probed = threading.Event(), threading.Event()
        entered_during_read = []
        queue = self.server.jobs
        self.addCleanup( release.set )

        def gate_requeue( target ):
            def run():
                if release.wait( WAIT ):
                    unlocked = queue._cond.acquire( blocking=False )
                    if unlocked:
                        queue._cond.release()
                    entered_during_read.append( unlocked )
                    probed.set()
                    target()
            return run

        with self.queue_threads( gate_requeue ):
            ack = self.ok( 'job.restart_with_changes', {
                'values': { 'encode_crf': 21 }, 'mode': 'requeue', 'restart_id': 'photo-requeue',
            } )
        self.assertEqual( ack, { 'mode': 'requeue', 'jobs': [ original ], 'restart_id': 'photo-requeue' } )
        [ queued ] = self.ok( 'job.list' )['jobs']
        self.assertEqual( ( queued['job'], queued['state'], queued['overrides'] ),
                          ( original, 'queued', self.overrides ) )
        config_access = bu_serve_config.config_access

        @contextmanager
        def during_reader( server ):
            with config_access( server ):
                release.set()
                self.assertTrue( probed.wait( WAIT ) )
                self.assertEqual( entered_during_read, [ False ] )
                yield

        with mock.patch.object( bu_serve_config, 'config_access', during_reader ):
            if command == 'preview.look':
                self.assertEqual( self.refused( command, data, 'config.busy' ), { 'job': original } )
                answer = None
            else:
                answer = self.ok( command, data )
        self.assertFalse( self.detecting.is_set() )
        self.allow_detection.set()
        self.allow_finish.set()
        applied = self.wire.wait_for( lambda m: m.get( 'name' ) == 'config.applied', 'config.applied' )['data']
        self.assertEqual( ( applied['id'], applied['restart_id'] ), ( None, 'photo-requeue' ) )
        replacement, ended = self.ok( 'job.list' )['jobs']
        self.assertEqual( ( ended['job'], ended['state'] ), ( original, 'cancelled' ) )
        self.assertNotEqual( replacement['job'], original )
        self.assertEqual( ( replacement['position'], replacement['files'], replacement['overrides'] ),
                          ( 0, [ self.source ], self.overrides ) )
        self.addCleanup( random.setstate, random.getstate() )
        random.seed( 701 )
        self.ok( 'job.resume_all' )
        self.assert_censored_and_reusable( replacement['job'], changed_pixels=1542 )
        if command == 'preview.look':
            answer = self.ok( command, data )
        return answer

    def test_config_get_during_in_place_requeue( self ):
        answer = self.requeue_across_reader( 'config.get', { 'paths': [ 'encode_crf' ] } )
        self.assertEqual( answer['settings'][0]['value'], 20 )
        saved = self.ok( 'config.get', { 'paths': [ 'encode_crf' ] } )
        self.assertEqual( saved['settings'][0]['value'], 21 )

    def test_estimate_during_in_place_requeue( self ):
        self.requeue_across_reader( 'job.estimate', { 'files': [ self.source ] } )

    def test_preview_during_in_place_requeue( self ):
        answer = self.requeue_across_reader( 'preview.look', {
            'previews': [ { 'image': self.source, 'boxes': [] } ], 'overrides': { 'encode_crf': 19 },
        } )
        self.assertEqual( os.path.dirname( answer['previews'][0]['path'] ), os.path.join( self.tmp, 'preview' ) )


class TestValidatorProcess( _ChangesTest ):

    def test_child_preserves_literal_types_and_uses_snapshot( self ):
        from betautils_serve_config_validation import check

        current = bu_serve_config.store()
        # A tuple-valued look from the defaults and nested numeric dict keys
        # must survive transport even when neither is part of the edit.
        current.base['default_censor_style'] = { 'type': 'bar', 'color': ( 17, 32, 49 ) }
        current.base['test_literal'] = { 2: ( 'value', { 0.5: ( 4, 6 ) } ) }
        current.base['encode_crf'] = 29
        self.ok( 'config.set', { 'values': { 'shot_cut_threshold': 0.5 } } )
        snapshot = current.text()
        updates = { ( 'encode_crf', ): 29 }
        expected = bu_serve_config._edit( { 'dry_run': True }, updates, [] )
        self.assertEqual( expected['moves'], [] )
        # An invalid file now at the saved path must have no effect on the
        # exact text explicitly passed to the validator.
        with open( self.local, 'w', encoding='utf-8' ) as handle:
            handle.write( 'encode_crf = (\n' )
        run = subprocess.run

        def inspect( args, **kwargs ):
            _path, _legacy, base, text, changes, _removals = marshal.loads( kwargs['input'] )
            self.assertEqual( base, current.base )
            self.assertIsInstance( base['default_censor_style']['color'], tuple )
            self.assertEqual( base['test_literal'][2][1][0.5], ( 4, 6 ) )
            self.assertEqual( text, snapshot )
            self.assertEqual( changes, updates )
            self.assertNotIn( self.local, ' '.join( args ) )
            self.assertNotIn( snapshot, ' '.join( args ) )
            self.assertEqual( kwargs['stderr'], subprocess.DEVNULL )
            self.assertGreater( kwargs['timeout'], 0 )
            return run( args, **kwargs )

        with mock.patch.object( subprocess, 'run', inspect ):
            self.assertEqual( check( current, snapshot, updates, [] ), expected )
        self.assertEqual( self.local_text(), 'encode_crf = (\n' )

    def test_windows_launch_uses_current_python_and_hides_console( self ):
        import sys

        from betautils_serve_config_validation import check

        current = bu_serve_config.store()
        no_window = 0x08000000
        reply = b'{"result":{"moves":[],"may_move":[],"written":false,"dry_run":true}}'
        with mock.patch.object( subprocess, 'CREATE_NO_WINDOW', no_window, create=True ), \
                mock.patch.object( subprocess, 'run', return_value=mock.Mock( stdout=reply ) ) as run:
            check( current, '', { ( 'encode_crf', ): 21 }, [] )
        args = run.call_args.args[0]
        self.assertEqual( args[0], sys.executable )
        self.assertTrue( os.path.isabs( args[-1] ) )
        self.assertEqual( run.call_args.kwargs['creationflags'], no_window )

    def test_nonfinite_strength_is_refused_in_child( self ):
        from betautils_serve_config_validation import check

        current = bu_serve_config.store()
        for value in ( float( 'nan' ), float( 'inf' ), float( '-inf' ) ):
            with self.subTest( value=value ):
                updates = { ( 'default_censor_style', ): { 'type': 'pixel', 'strength': value } }
                with self.assertRaises( bu_proto.ProtocolError ) as expected:
                    bu_serve_config._edit( { 'dry_run': True }, updates, [] )
                with self.assertRaises( bu_proto.ProtocolError ) as isolated:
                    check( current, self.local_text(), updates, [] )
                self.assertEqual( isolated.exception.error, expected.exception.error )
                self.assertIn( { 'code': 'config.invalid_strength', 'params': {
                    'path': 'default_censor_style.strength', 'received': repr( value ),
                } }, isolated.exception.error['params']['problems'] )

    def test_saved_text_snapshot_cannot_be_written( self ):
        current = bu_serve_config.store()
        self.ok( 'config.set', { 'values': { 'encode_crf': 20 } } )
        saved_text = self.local_text()
        self.ok( 'config.set', { 'values': { 'encode_crf': 21 } } )
        with self.assertRaises( ValueError ):
            current.edit( { ( 'encode_crf', ): 22 }, saved_text=saved_text )
        self.assertIn( 'encode_crf = 21', self.local_text() )

    def test_child_failure_is_reported_before_changing_queue_or_config( self ):
        self.ok( 'job.pause_all' )
        original = self.submit( 'a.mp4' )
        private = 'private config snapshot'
        failures = ( FileNotFoundError( private ),
                     subprocess.TimeoutExpired( 'validator', 10, output=private ),
                     subprocess.CalledProcessError( 1, 'validator', output=private ),
                     b'not JSON', b'{"result": {}}', b'{"error":{"code":"config.invalid","params":{}}}',
                     b'{"error":{"code":"config.invalid","params":{"problems":[{}]}}}',
                     b'{"result":{"moves":[],"may_move":[],"written":false,"dry_run":true,"text":"private config snapshot"}}',
                     b'{"result":{"moves":["made_up"],"may_move":[],"written":false,"dry_run":true}}' )
        for failure in failures:
            with self.subTest( failure=failure ):
                patch = ( { 'side_effect': failure } if isinstance( failure, Exception )
                          else { 'return_value': subprocess.CompletedProcess( [], 0, stdout=failure ) } )
                with mock.patch.object( subprocess, 'run', **patch ), self.assertLogs( self.logger ) as log:
                    self.refused( 'job.restart_with_changes', { 'mode': 'requeue', 'values': { 'encode_crf': 21 } },
                                  'engine.internal' )
                self.assertNotIn( private, '\n'.join( log.output ) )
                self.assertEqual( self.local_text(), '' )
                self.assertEqual( self.server.pending.items(), [] )
                self.assertEqual( self.story( original ), [ 'state:queued' ] )
                self.assertEqual( self.events_named( 'config.applied' ), [] )


@schemas.needs_jsonschema
class TestValidatorProtocol( _ChangesTest ):

    def test_success_and_error_still_match_public_schemas( self ):
        self.ok( 'job.pause_all' )
        self.submit( 'a.mp4' )
        data = { 'values': { 'encode_crf': 21 }, 'when': 'after_jobs' }
        for name, request in ( ( 'config.set', data ),
                               ( 'config.reset', { 'paths': [ 'encode_crf' ], 'when': 'after_jobs' } ),
                               ( 'config.set', { **data, 'values': { 'shot_cut_threshold': 7 } } ) ):
            answer = self.command( name, request )
            schemas.validate_message( answer )
            if answer['ok']:
                schemas.validate_command_result( name, answer['data'] )
            else:
                self.assertEqual( answer['error']['code'], 'config.invalid' )
                schemas.validator_for( 'errors.schema.json' ).validate( answer['error'] )
