"""
test_serve_config.py - config.schema, config.get, config.set and
config.reset over the engine protocol.

What the app needs to be able to trust:
  - a value set over the contract is what the command-line tools read
    on their next run (the same file, the same merge, the same checks)
  - a change that would fail validation writes nothing and says why in
    codes, and a dry run writes nothing at all
  - "this re-renders" comes from the keys themselves
  - precedence is default < local < per-run

Through a real engine process, so the framing, the schemas and the live
config's reload are all part of what is tested.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import betaconfig
import betaconst
import betautils_cache_paths as bu_cache
import betautils_cli as bu_cli
import betautils_config as bu_config
import betautils_config_store as bu_store
import betautils_local as bu_local
import betautils_serve_config as bu_serve_config
import betautils_protocol as bu_proto

from tests import config_harness as harness
from tests import protocol_schemas as schemas
from tests.test_serve import REPO, Engine, _EngineTest


def read_setting( local_path, expression ):
    """What a fresh process (the CLI's view) reads for a betaconfig expression."""
    env = dict( os.environ, BETASUITE_LOCAL_CONFIG=local_path )
    out = subprocess.run( [ sys.executable, '-c',
                            'import json, betaconfig; print( json.dumps( %s ) )'%( expression, ) ],
                          cwd=REPO, env=env, capture_output=True, text=True, timeout=60, check=True )
    return json.loads( out.stdout.strip().splitlines()[-1] )


class _ConfigEngineTest( _EngineTest ):

    def setUp( self ):
        super().setUp()
        self.local = os.path.join( self.tmp, 'betaconfig_local.py' )
        saved = os.environ.get( bu_local.ENV_VAR )
        os.environ[bu_local.ENV_VAR] = self.local
        self.addCleanup( lambda: os.environ.__setitem__( bu_local.ENV_VAR, saved ) if saved is not None
                         else os.environ.pop( bu_local.ENV_VAR, None ) )

    def engine( self ):
        engine = self.start()
        self.hello( engine )
        return engine

    def text( self ):
        if not os.path.exists( self.local ):
            return None
        with open( self.local, encoding='utf-8' ) as handle:
            return handle.read()


class TestWhatIsSetIsWhatTheCliReads( _ConfigEngineTest ):

    def test_set_then_a_fresh_process_reads_it_and_reset_puts_it_back( self ):
        engine = self.engine()
        result = engine.request( 'config.set', { 'values': { 'encode_crf': 21 } } )
        self.assertTrue( result['ok'], result )
        self.assertEqual( { 'moves': [ 'encode' ], 'may_move': [], 'written': True, 'dry_run': False },
                          result['data'] )
        self.assertEqual( 21, read_setting( self.local, 'betaconfig.encode_crf' ) )

        result = engine.request( 'config.reset', { 'paths': [ 'encode_crf' ] } )
        self.assertTrue( result['ok'], result )
        self.assertEqual( [ 'encode' ], result['data']['moves'] )
        self.assertEqual( 17, read_setting( self.local, 'betaconfig.encode_crf' ) )

    def test_a_key_inside_a_dict_setting_is_set_alone( self ):
        engine = self.engine()
        result = engine.request( 'config.set', { 'values': { 'detector_backend.nudenet_v3.nms_iou': 0.5 } } )
        self.assertTrue( result['ok'], result )
        self.assertEqual( [ 'detection' ], result['data']['moves'] )
        backend = read_setting( self.local, "betaconfig.detector_backend['nudenet_v3']" )
        self.assertEqual( 0.5, backend['nms_iou'] )
        self.assertEqual( 'per_class', backend['nms_mode'] )

    def test_the_engine_itself_reads_the_new_value_next( self ):
        engine = self.engine()
        engine.request( 'config.set', { 'values': { 'render_workers': 3 } } )
        result = engine.request( 'config.get', { 'paths': [ 'render_workers' ] } )
        self.assertEqual( [ { 'path': 'render_workers', 'value': 3, 'default': 0,
                              'source': 'local', 'changed': True,
                              'layers': [ { 'layer': 'default', 'value': 0 }, { 'layer': 'local', 'value': 3 } ] } ],
                          result['data']['settings'] )

    def test_the_cli_tool_and_the_engine_write_the_same_file_the_same_way( self ):
        tool = os.path.join( REPO, 'tools', 'setup', 'local_config.py' )
        # Its log goes to the test's folder, never to the real output/logs.
        subprocess.run( [ sys.executable, tool, '--log-file', os.path.join( self.tmp, 'local_config.log' ),
                          'set', 'console_palette=deuteranopia' ], cwd=REPO,
                        capture_output=True, timeout=60, check=True,
                        env=dict( os.environ, BETASUITE_LOCAL_CONFIG=self.local ) )
        engine = self.engine()
        engine.request( 'config.set', { 'values': { 'encode_crf': 20 } } )
        text = self.text()
        self.assertIn( "console_palette = 'deuteranopia'", text )
        self.assertIn( "encode_crf = 20", text )
        rows = { row['path']: row for row in engine.request( 'config.get', {} )['data']['settings'] }
        self.assertEqual( 'local', rows['console_palette']['source'] )
        self.assertEqual( 'local', rows['encode_crf']['source'] )
        self.assertEqual( 'default', rows['encode_preset']['source'] )


class TestFirstUseSelection( _ConfigEngineTest ):

    def cli( self, answers=None, *, reverse=False ):
        script = """
import sys
from unittest.mock import patch

import betautils_cli as cli

args = cli.build_arg_parser('test').parse_args(['--reverse', 'on'] if sys.argv[1] == 'reverse' else [])
if len(sys.argv) > 2:
    with patch('sys.stdin.isatty', return_value=True), patch('builtins.input', side_effect=sys.argv[2:]):
        cli.ensure_censor_selection(args)
else:
    cli.ensure_censor_selection(args)
"""
        return subprocess.run( [ sys.executable, '-c', script, 'reverse' if reverse else 'normal', *( answers or [] ) ],
                               cwd=REPO, capture_output=True, text=True, timeout=60 )

    def test_fresh_reverse_with_inherited_roles_offers_to_save_a_selection( self ):
        unattended = self.cli( reverse=True )
        self.assertEqual( 0, unattended.returncode, unattended.stderr )
        self.assertIn( 'To save the default, run:', unattended.stderr )
        self.assertFalse( os.path.exists( self.local ) )
        interactive = self.cli( [ 'Default' ], reverse=True )
        self.assertEqual( 0, interactive.returncode, interactive.stderr )
        self.assertIn( 'Available labels:', interactive.stdout )
        self.assertIn( "items_to_censor = ['exposed_vulva', 'exposed_breast']", self.text() )
        self.assertNotIn( 'reverse', self.text() )

    def test_unattended_first_use_prints_the_command_without_writing( self ):
        result = self.cli()
        self.assertEqual( result.returncode, 0, result.stderr )
        self.assertIn( 'tools/setup/local_config.py set', result.stderr )
        self.assertIsNone( self.text() )

    def test_cli_choices_read_by_the_desktop_and_survive_a_repeat_run( self ):
        for answers, expected in (
            ( [ 'Skip' ], [ 'exposed_vulva', 'exposed_breast' ] ),
            ( [ 'Default' ], [ 'exposed_vulva', 'exposed_breast' ] ),
            ( [ 'unknown', 'face_masc, exposed_anus' ], [ 'face_masc', 'exposed_anus' ] ),
            ( [ 'None' ], [] ),
        ):
            with self.subTest( answers=answers ):
                if self.text() is not None:
                    os.remove( self.local )
                result = self.cli( answers )
                self.assertEqual( result.returncode, 0, result.stderr )
                saved = self.text()
                self.assertIsNotNone( saved )
                engine = self.engine()
                reply = engine.request( 'config.get', { 'paths': [ 'items_to_censor' ] } )
                row, = reply['data']['settings']
                self.assertEqual( ( row['source'], row['value'] ), ( 'local', expected ) )
                result = self.cli()
                self.assertEqual( result.returncode, 0, result.stderr )
                self.assertEqual( result.stderr, '' )
                self.assertEqual( self.text(), saved )

    def test_an_explicit_empty_desktop_choice_skips_the_cli_prompt( self ):
        engine = self.engine()
        reply = engine.request( 'config.set', { 'values': { 'items_to_censor': [] } } )
        self.assertTrue( reply['ok'], reply )
        self.assertEqual( read_setting( self.local, 'betaconfig.items_to_censor' ), [] )
        saved = self.text()
        result = self.cli( [ 'face_masc' ] )
        self.assertEqual( result.returncode, 0, result.stderr )
        self.assertEqual( result.stdout, '' )
        self.assertEqual( self.text(), saved )


class TestNothingIsWrittenUnlessItPasses( _ConfigEngineTest ):

    def test_a_dry_run_writes_nothing_and_says_what_it_would_cost( self ):
        engine = self.engine()
        for values, moves in ( ( { 'encode_crf': 21 }, [ 'encode' ] ),
                               ( { 'video_censor_fps': 12 }, [ 'detection' ] ),
                               ( { 'default_censor_shape': 'ellipse' }, [ 'censor' ] ),
                               ( { 'render_workers': 2 }, [] ),
                               ( { 'detector_backend.selected': 'retinanet_v2' }, [ 'detection', 'censor' ] ) ):
            result = engine.request( 'config.set', { 'values': values, 'dry_run': True } )
            self.assertTrue( result['ok'], result )
            self.assertEqual( sorted( moves ), sorted( result['data']['moves'] ), values )
            self.assertFalse( result['data']['written'] )
        self.assertIsNone( self.text() )

    def test_a_profile_or_preview_change_says_what_it_may_cost_some_files( self ):
        engine = self.engine()
        result = engine.request( 'config.set', { 'values': { 'force_structure_profile': 'compilation' },
                                                 'dry_run': True } )
        self.assertEqual( ( [ 'censor' ], [ 'detection' ] ), ( result['data']['moves'], result['data']['may_move'] ) )
        result = engine.request( 'config.set', { 'values': { 'preview_max_seconds': 30 }, 'dry_run': True } )
        self.assertEqual( ( [], [ 'detection', 'censor' ] ), ( result['data']['moves'], result['data']['may_move'] ) )
        # Setting what is already there moves nothing and may move nothing.
        result = engine.request( 'config.set', { 'values': { 'preview_max_seconds': 20 }, 'dry_run': True } )
        self.assertEqual( ( [], [] ), ( result['data']['moves'], result['data']['may_move'] ) )

    def test_moves_is_worked_out_from_the_file_as_it_is_now( self ):
        engine = self.engine()
        # Another program (local_config.py, an editor) changes the file behind the engine's back.
        with open( self.local, 'w', encoding='utf-8' ) as handle:
            handle.write( "encode_crf = 21\n" )
        result = engine.request( 'config.set', { 'values': { 'encode_crf': 21 }, 'dry_run': True } )
        self.assertEqual( [], result['data']['moves'] )
        result = engine.request( 'config.set', { 'values': { 'encode_crf': 17 }, 'dry_run': True } )
        self.assertEqual( [ 'encode' ], result['data']['moves'] )

    def test_a_bad_value_is_refused_with_codes_and_the_file_is_untouched( self ):
        with open( self.local, 'w', encoding='utf-8' ) as handle:
            handle.write( "encode_crf = 20\n" )
        engine = self.engine()
        result = engine.request( 'config.set', { 'values': { 'encode_crf': 99, 'render_chunk_container': 'avi' } } )
        self.assertError( result, 'config.invalid' )
        codes = sorted( problem['code'] for problem in result['error']['params']['problems'] )
        self.assertEqual( [ 'config.bad_choice', 'config.out_of_range' ], codes )
        self.assertEqual( "encode_crf = 20\n", self.text() )

    def test_type_errors_survive_drafts_writes_and_overrides( self ):
        engine = self.engine()
        for path, value, expected, received in (
                ( 'default_min_prob', False, 'number', 'False' ),
                ( 'video_censor_fps', None, 'number', 'None' ),
                ( 'items_to_censor', 0, 'labels', '0' ),
                ( 'detector_backend.nudenet_v3.variants.640m.item_overrides.face_masc.min_prob',
                  '0', 'number', "'0'" ) ):
            values = { path: value }
            for command, data in ( ( 'config.set', { 'values': values } ),
                                   ( 'config.set', { 'values': values, 'dry_run': True, 'include_draft': True } ),
                                   ( 'config.get', { 'overrides': values, 'labels': True } ) ):
                with self.subTest( command=command, data=data ):
                    result = engine.request( command, data )
                    self.assertError( result, 'config.invalid' )
                    self.assertIn( { 'code': 'config.bad_type', 'params': {
                        'path': path, 'expected': expected, 'received': received,
                    } }, result['error']['params']['problems'] )
                    self.assertIsNone( self.text() )

    def test_overflow_is_reported_before_the_literal_writer_loses_the_number( self ):
        engine = self.engine()
        for dry_run in ( 'true', 'false' ):
            line = ( '{"v":1,"kind":"cmd","id":"overflow","name":"config.set","data":'
                     '{"values":{"default_min_prob":1e309},"dry_run":%s}}\n' )%( dry_run, )
            engine.write( line.encode( 'utf-8' ) )
            result = engine.recv()
            self.assertError( result, 'config.invalid' )
            self.assertIn( { 'code': 'config.out_of_range', 'params': {
                'path': 'default_min_prob', 'received': 'inf', 'minimum': 0, 'maximum': 1,
                'min_open': False, 'max_open': True, 'odd': False,
            } }, result['error']['params']['problems'] )
            self.assertIsNone( self.text() )

    def test_invalid_label_list_does_not_block_settings_repair( self ):
        saved = "items_to_censor = 0\nencode_crf = 24\n"
        Path( self.local ).write_text( saved, encoding='utf-8' )
        engine = self.engine()
        result = engine.request( 'config.get', { 'labels': True } )
        self.assertTrue( result['ok'], result )
        self.assertNotIn( 'labels', result['data'] )
        row = next( row for row in result['data']['settings'] if row['path'] == 'items_to_censor' )
        self.assertEqual( [ { 'code': 'config.bad_type', 'params': {
            'path': 'items_to_censor', 'expected': 'labels', 'received': '0',
        } } ], row['problems'] )
        self.assertEqual( saved, self.text() )
        result = engine.request( 'config.set', { 'values': { 'items_to_censor': [ 'face_masc' ] } } )
        self.assertTrue( result['data']['written'] )
        repaired = engine.request( 'config.get', { 'labels': True, 'paths': [ 'encode_crf' ] } )['data']
        self.assertEqual( 24, repaired['settings'][0]['value'] )
        self.assertEqual( [ 'face_masc' ], [ view['label'] for view in repaired['labels'] if view['rendered'] ] )

    def test_saved_field_problem_belongs_to_the_whole_editable_look( self ):
        saved = "default_censor_style = [{'type': 'pixel', 'strength': False}]\n"
        Path( self.local ).write_text( saved, encoding='utf-8' )
        engine = self.engine()
        result = engine.request( 'config.get', { 'paths': [ 'default_censor_style' ], 'labels': True } )
        row, = result['data']['settings']
        self.assertEqual( [ { 'code': 'config.bad_type', 'params': {
            'path': "default_censor_style[0]['strength']", 'expected': 'number', 'received': 'False',
        } } ], row['problems'] )
        self.assertEqual( saved, self.text() )
        self.assertTrue( engine.request( 'config.reset', { 'paths': [ row['path'] ] } )['data']['written'] )

    def test_saved_overflow_is_readable_and_can_be_reset_twice( self ):
        path = 'detector_backend.nudenet_v3.variants.640m.item_overrides.face_masc.min_prob'
        saved = ( "encode_crf = 24\n"
                  "detector_backend = {'nudenet_v3': {'variants': {'640m': {'item_overrides': "
                  "{'face_masc': {'min_prob': 1e309}}}}}}\n" )
        Path( self.local ).write_text( saved, encoding='utf-8' )
        engine = self.engine()
        for data in ( { 'paths': [ path ] }, { 'labels': True } ):
            result = engine.request( 'config.get', data )
            self.assertTrue( result['ok'], result )
            row, = [ item for item in result['data']['settings'] if item['path'] == path ]
            self.assertEqual( 'inf', row['value'] )
            self.assertEqual( { 'layer': 'local', 'value': 'inf' }, row['layers'][-1] )
            self.assertEqual( [ { 'code': 'config.out_of_range', 'params': {
                'path': path, 'received': 'inf', 'minimum': 0, 'maximum': 1,
                'min_open': False, 'max_open': True, 'odd': False,
            } } ], row['problems'] )
            if 'labels' in data:
                face = next( view for view in result['data']['labels'] if view['label'] == 'face_masc' )
                layer = next( item for item in face['fields']['min_prob']['chain'] if item['source'] == path )
                self.assertEqual( 'inf', layer['value'] )
            self.assertEqual( saved, self.text() )
        for written in ( True, False ):
            reset = engine.request( 'config.reset', { 'paths': [ path ] } )
            self.assertIs( written, reset['data']['written'] )
            rows = engine.request( 'config.get', { 'paths': [ path, 'encode_crf' ] } )['data']['settings']
            self.assertEqual( { path: 0.14, 'encode_crf': 24 }, { row['path']: row['value'] for row in rows } )
            self.assertTrue( all( 'problems' not in row for row in rows ) )

    def test_a_cross_field_problem_is_a_rule_with_an_id( self ):
        engine = self.engine()
        result = engine.request( 'config.set', { 'values': {
            'detector_backend.nudenet_v3.item_overrides.exposed_breast.min_prob_continue': 0.5 } } )
        self.assertError( result, 'config.invalid' )
        problem, = result['error']['params']['problems']
        self.assertEqual( 'config.rule', problem['code'] )
        self.assertEqual( 'label.hysteresis_inverted', problem['params']['rule'] )
        self.assertEqual( 'detector_backend.nudenet_v3.item_overrides.exposed_breast.min_prob_continue',
                          problem['params']['path'] )
        self.assertEqual( {
            'rule': 'label.hysteresis_inverted',
            'path': 'detector_backend.nudenet_v3.item_overrides.exposed_breast.min_prob_continue',
            'received': 0.5,
            'comparison_path': 'detector_backend.nudenet_v3.item_overrides.exposed_breast.min_prob',
            'comparison_value': betaconfig.detector_backend['nudenet_v3']['item_overrides']['exposed_breast']['min_prob'],
        }, problem['params'] )
        self.assertIsNone( self.text() )

    def test_threshold_conflicts_on_dry_run_and_read_of_a_saved_value( self ):
        engine = self.engine()
        label = 'detector_backend.nudenet_v3.variants.640m.item_overrides.face_masc'
        for path, rule, value in (
                ( 'default_min_prob', 'min_prob.default_below_floor', 0.08 ),
                ( label + '.min_prob', 'min_prob.label_below_floor', 0 ),
                ( label + '.min_prob_continue', 'label.hysteresis_below_floor', 0.12 ),
                ( 'reverse.trigger.min_prob', 'reverse_trigger.below_floor', 0 ),
                ( 'reverse.person_windows.evidence_min_prob', 'person_windows.below_floor', 0 ) ):
            with self.subTest( path=path ):
                result = engine.request( 'config.set', { 'values': { path: value }, 'dry_run': True,
                                                         'include_draft': True } )
                self.assertError( result, 'config.invalid', { 'problems': [ {
                    'code': 'config.rule', 'params': dict( path=path, rule=rule, received=value,
                        comparison_path='global_min_prob', comparison_value=0.12 ),
                } ] } )
                self.assertIsNone( self.text() )

        saved = 'encode_crf = 24\nglobal_min_prob = 0\ndefault_min_prob = 0\n'
        Path( self.local ).write_text( saved, encoding='utf-8' )
        for request in ( { 'paths': ['default_min_prob'] }, { 'labels': True } ):
            result = engine.request( 'config.get', request )
            row = next( row for row in result['data']['settings'] if row['path'] == 'default_min_prob' )
            self.assertEqual( [ { 'code': 'config.rule', 'params': dict(
                path='default_min_prob', rule='min_prob.default_below_floor', received=0,
                comparison_path='global_min_prob', comparison_value=0 ),
            } ], row['problems'] )
            self.assertEqual( saved, self.text() )
        effective_floor = 0.125123456789
        result = engine.request( 'config.get', { 'overrides': { 'global_min_prob': effective_floor } } )
        self.assertError( result, 'config.invalid', { 'problems': [ { 'code': 'config.rule', 'params': dict(
            path='default_min_prob', rule='min_prob.default_below_floor', received=0,
            comparison_path='global_min_prob', comparison_value=effective_floor ),
        } ] } )
        for dry_run in ( True, False ):
            data = engine.request( 'config.reset', { 'paths': ['default_min_prob'], 'dry_run': dry_run,
                                                     'include_draft': True } )['data']
            self.assertIs( not dry_run, data['written'] )
            if dry_run:
                self.assertEqual( saved, self.text() )
                self.assertTrue( all( 'problems' not in row for row in data['draft']['settings'] ) )
        self.assertEqual( 'encode_crf = 24\nglobal_min_prob = 0\n', self.text() )

    def test_invalid_reverse_operands_remain_readable_and_resettable( self ):
        engine = self.engine()
        for path, literal, code, shown in (
                ( 'global_min_prob', '1e309', 'config.out_of_range', 'inf' ),
                ( 'global_min_prob', 'True', 'config.bad_type', 'True' ),
                ( 'reverse.person_windows.evidence_min_prob', '-1e309', 'config.out_of_range', '-inf' ),
                ( 'reverse.person_windows.evidence_min_prob', 'False', 'config.bad_type', 'False' ) ):
            with self.subTest( path=path, literal=literal ):
                reverse = "reverse = {'enabled': True, 'person_windows': {'enabled': True%s}}\n"
                text = 'encode_crf = 24\n'
                if path == 'global_min_prob':
                    text += reverse % '' + f'global_min_prob = {literal}\n'
                else:
                    text += reverse % ( ", 'evidence_min_prob': " + literal )
                Path( self.local ).write_text( text, encoding='utf-8' )
                result = engine.request( 'config.get', { 'labels': True } )
                problems = [ problem for row in result['data']['settings'] for problem in row.get( 'problems', [] ) ]
                problem, = problems
                self.assertEqual( ( code, path, shown ),
                                  ( problem['code'], problem['params']['path'], problem['params']['received'] ) )
                result = engine.request( 'config.set', { 'values': { 'encode_crf': 22 }, 'dry_run': True } )
                self.assertError( result, 'config.invalid', { 'problems': problems } )
                self.assertEqual( text, self.text() )
                self.assertTrue( engine.request( 'config.reset', { 'paths': [path] } )['data']['written'] )
                self.assertFalse( engine.request( 'config.reset', { 'paths': [path] } )['data']['written'] )
                rows = engine.request( 'config.get', { 'paths': [path, 'encode_crf'] } )['data']['settings']
                self.assertTrue( all( 'problems' not in row for row in rows ) )
                self.assertEqual( 24, next( row for row in rows if row['path'] == 'encode_crf' )['value'] )

    def test_cli_and_saved_config_check_report_the_two_effective_thresholds( self ):
        saved = "items_to_censor = ['face_masc']\nglobal_min_prob = 0\ndefault_min_prob = 0\n"
        Path( self.local ).write_text( saved, encoding='utf-8' )
        check = [ 'tools/setup/local_config.py', 'check' ]
        def run( args ):
            return subprocess.run( [ sys.executable, *args ], cwd=REPO, capture_output=True, text=True, timeout=60 )

        for args in ( [ 'betatv.py' ], check ):
            with self.subTest( args=args ):
                result = run( args )
                self.assertEqual( 1, result.returncode, result.stderr + result.stdout )
                self.assertIn( 'default_min_prob (0) is at or below global_min_prob (0). '
                               'Raise default_min_prob above global_min_prob.', result.stderr + result.stdout )
        Path( self.local ).write_text( saved.replace( 'default_min_prob = 0', 'default_min_prob = 0.01' ),
                                      encoding='utf-8' )
        result = run( check )
        self.assertEqual( 0, result.returncode, result.stderr + result.stdout )

    def test_an_unknown_path_names_the_closest_real_one( self ):
        engine = self.engine()
        self.assertError( engine.request( 'config.set', { 'values': { 'render_worker': 2 } } ),
                          'config.unknown_key', { 'path': 'render_worker', 'suggestion': 'render_workers' } )
        self.assertError( engine.request( 'config.set', { 'values': { 'qqq': 2 } } ),
                          'config.unknown_key', { 'path': 'qqq', 'suggestion': None } )

    def test_a_value_inside_a_whole_value_is_not_settable( self ):
        engine = self.engine()
        self.assertError( engine.request( 'config.set', { 'values': {
            'item_overrides.exposed_breast.censor_style.0.strength': 10 } } ),
            'config.not_settable', { 'path': 'item_overrides.exposed_breast.censor_style.0.strength',
                                     'setting': 'item_overrides.exposed_breast.censor_style' } )

    def test_malformed_requests_are_bad_params( self ):
        engine = self.engine()
        for name, data, field in ( ( 'config.set', {}, 'values' ), ( 'config.set', { 'values': [] }, 'values' ),
                                   ( 'config.set', { 'values': {} }, 'values' ),
                                   ( 'config.set', { 'values': { 'encode_crf': 1 }, 'dry_run': 'yes' }, 'dry_run' ),
                                   ( 'config.reset', {}, 'paths' ), ( 'config.reset', { 'paths': [] }, 'paths' ),
                                   ( 'config.reset', { 'paths': [ 3 ] }, 'paths' ),
                                   ( 'config.get', { 'paths': 'encode_crf' }, 'paths' ),
                                   ( 'config.get', { 'overrides': [] }, 'overrides' ) ):
            result = engine.request( name, data )
            self.assertError( result, 'command.bad_params' )
            self.assertEqual( field, result['error']['params']['field'], ( name, data ) )

    def test_an_unparsable_local_file_is_not_edited( self ):
        with open( self.local, 'w', encoding='utf-8' ) as handle:
            handle.write( "encode_crf = (\n" )
        engine = self.engine()
        self.assertError( engine.request( 'config.set', { 'values': { 'encode_crf': 20 } } ),
                          'config.local_unparsable', {} )
        self.assertEqual( "encode_crf = (\n", self.text() )

    def test_a_removed_setting_in_the_file_does_not_block_edits( self ):
        # This editor could write these settings before they were removed.
        with open( self.local, 'w', encoding='utf-8' ) as handle:
            handle.write( "input_delete_probability = 0\nvision_cap_width = 960\n" )
        engine = self.engine()
        result = engine.request( 'config.set', { 'values': { 'encode_crf': 20 } } )
        self.assertTrue( result['ok'], result )
        self.assertEqual( 20, read_setting( self.local, 'betaconfig.encode_crf' ) )

    def test_resetting_what_the_file_does_not_set_changes_nothing( self ):
        engine = self.engine()
        result = engine.request( 'config.reset', { 'paths': [ 'encode_crf' ] } )
        self.assertTrue( result['ok'], result )
        self.assertEqual( { 'moves': [], 'may_move': [], 'written': False, 'dry_run': False }, result['data'] )

    def test_with_the_local_layer_off_nothing_can_be_written( self ):
        os.environ[bu_local.ENV_VAR] = 'none'
        engine = self.engine()
        self.assertError( engine.request( 'config.set', { 'values': { 'encode_crf': 20 } } ),
                          'config.local_off', {} )


WINDOW = 'reverse.windows.face_femme.censor_style'
CENSORED = 'reverse.censor.labels'


class TestSetWithResets( _ConfigEngineTest ):
    """A change that sets some settings and removes others is checked and written as one."""

    def windowed( self ):
        engine = self.engine()
        result = engine.request( 'config.set', { 'values': { 'reverse.enabled': True, WINDOW: { 'type': 'show' },
                                                             CENSORED: [ 'exposed_breast' ] } } )
        self.assertTrue( result['ok'], result )
        return engine

    def test_a_window_moved_to_the_censored_labels_needs_both_at_once( self ):
        engine = self.windowed()
        alone = engine.request( 'config.set', { 'values': { CENSORED: [ 'exposed_breast', 'face_femme' ] } } )
        self.assertError( alone, 'config.invalid' )
        self.assertIn( 'reverse_censor.window_and_censored', json.dumps( alone['error']['params'] ) )
        before = self.text()
        dry = engine.request( 'config.set', { 'values': { CENSORED: [ 'exposed_breast', 'face_femme' ] },
                                              'resets': [ WINDOW ], 'dry_run': True } )
        self.assertTrue( dry['ok'], dry )
        self.assertEqual( ( dry['data']['written'], dry['data']['dry_run'] ), ( False, True ) )
        self.assertEqual( before, self.text() )
        done = engine.request( 'config.set', { 'values': { CENSORED: [ 'exposed_breast', 'face_femme' ] }, 'resets': [ WINDOW ] } )
        self.assertTrue( done['ok'], done )
        self.assertEqual( done['data']['moves'], [ 'censor' ] )
        # The emptied window entry is gone, not left behind as {} (still a window).
        self.assertEqual( {}, read_setting( self.local, 'betaconfig.reverse["windows"]' ) )
        self.assertEqual( [ 'exposed_breast', 'face_femme' ], read_setting( self.local, 'betaconfig.reverse["censor"]["labels"]' ) )

    def test_resets_alone( self ):
        engine = self.windowed()
        result = engine.request( 'config.set', { 'values': {}, 'resets': [ WINDOW ] } )
        self.assertTrue( result['ok'], result )
        self.assertEqual( {}, read_setting( self.local, 'betaconfig.reverse["windows"]' ) )

    def test_refused_shapes( self ):
        engine = self.windowed()
        before = self.text()
        for data, field, reason in (
                ( { 'values': {} }, 'values', 'value' ),
                ( { 'values': {}, 'resets': [] }, 'values', 'value' ),
                ( { 'values': { CENSORED: [] }, 'resets': [ CENSORED ] }, 'resets', 'value' ),
                ( { 'values': { CENSORED: [] }, 'resets': 'reverse' }, 'resets', 'type' ) ):
            with self.subTest( data=data ):
                self.assertError( engine.request( 'config.set', data ), 'command.bad_params', { 'field': field, 'reason': reason } )
        self.assertError( engine.request( 'config.set', { 'values': {}, 'resets': [ 'no_such_setting' ] } ), 'config.unknown_key' )
        self.assertEqual( before, self.text() )

    @schemas.needs_jsonschema
    def test_the_schema_takes_resets( self ):
        schemas.validate_command_data( 'config.set', { 'values': {}, 'resets': [ WINDOW ] } )
        schemas.validate_command_data( 'preview.look', { 'previews': [ { 'art': { 'style': 'flat', 'item': 'x' } } ],
                                                         'resets': [ WINDOW ] } )


class TestDraft( _ConfigEngineTest ):
    def test_combined_change_matches_a_get_after_applying_and_reports_total_cost( self ):
        style_path = 'item_overrides.face_femme.censor_style'
        style = { 'type': 'bar', 'color': [ 1, 2, 3 ] }
        engine = self.engine()
        setup = engine.request( 'config.set', { 'values': { 'reverse.enabled': True, WINDOW: { 'type': 'show' },
                                                           CENSORED: [ 'exposed_breast' ], style_path: style,
                                                           'encode_crf': 21, 'preview_max_seconds': 30 } } )
        self.assertTrue( setup['ok'], setup )
        before = engine.request( 'config.get', { 'labels': True } )['data']
        old_face = next( row for row in before['labels'] if row['label'] == 'face_femme' )
        self.assertTrue( old_face['window'] )
        local_bytes = Path( self.local ).read_bytes()
        change = { 'values': { CENSORED: [ 'exposed_breast', 'face_femme' ],
                               'preview_start_seconds': 5 },
                   'resets': [ WINDOW, style_path, 'encode_crf', 'preview_max_seconds' ] }
        data = { **change, 'dry_run': True, 'include_draft': True }
        dry = engine.request( 'config.set', data )['data']
        again = engine.request( 'config.set', data )['data']
        self.assertEqual( dry, again )
        draft = dry['draft']
        costs = { 'moves': [ 'censor', 'encode' ], 'may_move': [ 'detection' ],
                  'written': False, 'dry_run': True }
        self.assertEqual( { **costs, 'draft': draft }, dry )
        for extra in ( {}, { 'include_draft': False } ):
            self.assertEqual( costs, engine.request( 'config.set', { **change, **extra, 'dry_run': True } )['data'] )
        self.assertEqual( local_bytes, Path( self.local ).read_bytes() )
        self.assertEqual( before, engine.request( 'config.get', { 'labels': True } )['data'] )
        rows = { row['path']: row for row in draft['settings'] }
        self.assertNotIn( style_path, rows )
        self.assertEqual( { 'path': 'encode_crf', 'value': 17, 'default': 17, 'source': 'default',
                            'changed': False, 'layers': [ { 'layer': 'default', 'value': 17 } ] },
                          rows['encode_crf'] )
        self.assertEqual( 'local', rows[CENSORED]['source'] )
        face = next( row for row in draft['labels'] if row['label'] == 'face_femme' )
        self.assertEqual( ( True, False ), ( face['rendered'], face['window'] ) )
        field = face['fields']['censor_style']
        self.assertEqual( 'default_censor_style', field['source'] )
        self.assertEqual( rows['default_censor_style']['value'], field['value'] )
        self.assertEqual( [ 'default_censor_style' ], [ row['source'] for row in field['chain'] if row.get( 'wins' ) ] )
        self.assertTrue( engine.request( 'config.set', change )['ok'] )
        self.assertEqual( draft, engine.request( 'config.get', { 'labels': True } )['data'] )

    def test_reset_only_inherits_and_a_noop_has_no_cost( self ):
        engine = self.engine()
        engine.request( 'config.set', { 'values': { 'encode_crf': 21 } } )
        choices = { 'dry_run': True, 'include_draft': True }
        result = engine.request( 'config.reset', { 'paths': [ 'encode_crf' ], **choices } )['data']
        self.assertEqual( [ 'encode' ], result['moves'] )
        self.assertEqual( result, engine.request(
            'config.set', { 'values': {}, 'resets': [ 'encode_crf' ], **choices } )['data'] )
        noop = engine.request( 'config.reset', { 'paths': [ 'preview_max_seconds' ], **choices } )['data']
        self.assertEqual( ( [], [] ), ( noop['moves'], noop['may_move'] ) )
        self.assertEqual( engine.request( 'config.get', { 'labels': True } )['data'], noop['draft'] )
        self.assertEqual( 21, read_setting( self.local, 'betaconfig.encode_crf' ) )

    def test_bad_draft_keeps_the_same_error_and_does_not_create_a_file( self ):
        engine = self.engine()
        data = { 'values': { 'encode_crf': -1 }, 'dry_run': True }
        plain = engine.request( 'config.set', data )
        draft = engine.request( 'config.set', { **data, 'include_draft': True } )
        self.assertError( draft, 'config.invalid' )
        self.assertEqual( plain['error'], draft['error'] )
        self.assertIsNone( self.text() )
        good = engine.request( 'config.set', { 'values': { 'encode_crf': 21 }, 'include_draft': True } )
        self.assertEqual( { 'moves': [ 'encode' ], 'may_move': [], 'written': True, 'dry_run': False }, good['data'] )

    def test_malformed_opt_in_is_refused_before_any_direct_write_or_reset( self ):
        engine = self.engine()
        engine.request( 'config.set', { 'values': { 'encode_crf': 21 } } )
        before = self.text()
        for name, change in ( ( 'config.set', { 'values': { 'encode_crf': 22 } } ),
                               ( 'config.reset', { 'paths': [ 'encode_crf' ] } ) ):
            for flags in ( {}, { 'dry_run': False }, { 'dry_run': True } ):
                with self.subTest( name=name, flags=flags ):
                    self.assertError( engine.request( name, { **change, **flags, 'include_draft': 'yes' } ),
                                      'command.bad_params', { 'field': 'include_draft', 'reason': 'type' } )
                    self.assertEqual( before, self.text() )

    @schemas.needs_jsonschema
    def test_schemas_take_opt_in_and_require_both_draft_arrays( self ):
        for command, request in ( ( 'config.set', { 'values': { 'encode_crf': 21 } } ),
                                   ( 'config.reset', { 'paths': [ 'encode_crf' ] } ) ):
            with self.subTest( command=command ):
                schemas.validate_command_data( command, { **request, 'dry_run': True, 'include_draft': True } )
                response = { 'moves': [], 'may_move': [], 'written': False, 'dry_run': True }
                schemas.validate_command_result( command, response )
                for draft in ( { 'settings': [] }, { 'labels': [] } ):
                    with self.assertRaises( schemas.jsonschema.ValidationError ):
                        schemas.validate_command_result( command, { **response, 'draft': draft } )


class TestSchemaAndGet( _ConfigEngineTest ):

    def test_the_schema_names_frame_types_and_window_keys_as_the_checks_use_them( self ):
        import betautils_config as bu_config
        engine = self.engine()
        styles = engine.request( 'config.schema', {} )['data']['styles']
        self.assertEqual( sorted( bu_config.REVERSE_FRAME_STYLE_TYPES ), sorted( styles['frame_types'] ) )
        self.assertEqual( sorted( bu_config.SHOW_STYLE_KEYS ), sorted( styles['window_keys'] ) )
        self.assertTrue( set( styles['frame_types'] ) <= set( styles['types'] ) )
        self.assertTrue( set( styles['window_keys'] ) <= set( styles['common'] ) )

    def test_the_schema_lists_every_entry_and_fits_one_line( self ):
        import betautils_settings as bu_settings
        engine = self.engine()
        result = engine.request( 'config.schema', {} )
        self.assertTrue( result['ok'] )
        self.assertEqual( len( bu_settings.REGISTRY ), len( result['data']['settings'] ) )
        line = bu_proto.encode( result )
        self.assertLess( len( line ), bu_proto.MAX_LINE_BYTES // 4 )

    def test_get_reports_default_local_and_run_sources( self ):
        with open( self.local, 'w', encoding='utf-8' ) as handle:
            handle.write( "encode_crf = 20\nrender_workers = 3\n" )
        engine = self.engine()
        result = engine.request( 'config.get', { 'paths': [ 'encode_crf', 'render_workers', 'encode_preset' ],
                                                 'overrides': { 'render_workers': 5 } } )
        rows = { row['path']: ( row['value'], row['source'] ) for row in result['data']['settings'] }
        self.assertEqual( { 'encode_crf': ( 20, 'local' ), 'render_workers': ( 5, 'run' ),
                            'encode_preset': ( 'fast', 'default' ) }, rows )
        # Overrides are never written.
        self.assertEqual( "encode_crf = 20\nrender_workers = 3\n", self.text() )

    def test_get_lists_each_layer_that_sets_a_value_lowest_first( self ):
        with open( self.local, 'w', encoding='utf-8' ) as handle:
            handle.write( "encode_crf = 20\nrender_workers = 3\n" )
        engine = self.engine()
        result = engine.request( 'config.get', { 'paths': [ 'encode_crf', 'render_workers', 'encode_preset' ],
                                                 'overrides': { 'render_workers': 5 } } )
        layers = { row['path']: row['layers'] for row in result['data']['settings'] }
        self.assertEqual( {
            'encode_crf': [ { 'layer': 'default', 'value': 17 }, { 'layer': 'local', 'value': 20 } ],
            'render_workers': [ { 'layer': 'default', 'value': 0 }, { 'layer': 'local', 'value': 3 },
                                { 'layer': 'run', 'value': 5 } ],
            'encode_preset': [ { 'layer': 'default', 'value': 'fast' } ],
        }, layers )

    def test_labels_answers_every_label_resolved_and_fits_one_line( self ):
        import betautils_settings as bu_settings
        engine = self.engine()
        plain = engine.request( 'config.get', { 'paths': [ 'encode_crf' ] } )
        self.assertNotIn( 'labels', plain['data'] )
        result = engine.request( 'config.get', { 'paths': [ 'encode_crf' ], 'labels': True,
                                                 'overrides': { 'default_min_prob': 0.42 } } )
        self.assertTrue( result['ok'] )
        labels = { view['label']: view for view in result['data']['labels'] }
        self.assertEqual( set( bu_settings.label_names() ), set( labels ) )
        # A per-run override reaches the resolved labels too.
        field = labels['exposed_anus']['fields']['min_prob']
        if field['source'] == 'default_min_prob':
            self.assertEqual( 0.42, field['value'] )
        self.assertEqual( ( 'default_min_prob', 0.42 ), ( field['chain'][0]['source'], field['chain'][0]['value'] ) )
        self.assertLess( len( bu_proto.encode( result ) ), bu_proto.MAX_LINE_BYTES // 2 )

    def test_labels_must_be_a_bool( self ):
        engine = self.engine()
        self.assertError( engine.request( 'config.get', { 'labels': 'yes' } ), 'command.bad_params' )

    def test_a_bad_override_is_invalid_and_an_unknown_one_unknown( self ):
        engine = self.engine()
        self.assertError( engine.request( 'config.get', { 'overrides': { 'encode_crf': 'x' } } ), 'config.invalid' )
        self.assertError( engine.request( 'config.get', { 'overrides': { 'encod_crf': 1 } } ), 'config.unknown_key' )

    def test_a_value_the_file_sets_whole_makes_everything_inside_it_local( self ):
        with open( self.local, 'w', encoding='utf-8' ) as handle:
            handle.write( "reverse = { 'windows': { 'face_femme': { 'censor_style': { 'type': 'show' } } } }\n" )
        engine = self.engine()
        rows = engine.request( 'config.get', { 'paths': [ 'reverse.windows' ] } )['data']['settings']
        self.assertEqual( [ ( 'reverse.windows.face_femme.censor_style', 'local' ) ],
                          [ ( row['path'], row['source'] ) for row in rows ] )

    def test_a_path_prefix_selects_a_block( self ):
        engine = self.engine()
        rows = engine.request( 'config.get', { 'paths': [ 'reverse.trigger' ] } )['data']['settings']
        self.assertEqual( [ 'reverse.trigger.hold_seconds', 'reverse.trigger.labels', 'reverse.trigger.min_prob' ],
                          sorted( row['path'] for row in rows ) )


class TestPrecedence( unittest.TestCase ):
    """default < local < per-run, through the store the engine and the CLI tool share."""

    def setUp( self ):
        self.tmp = tempfile.mkdtemp( prefix='betasuite-precedence-' )
        self.addCleanup( shutil.rmtree, self.tmp, ignore_errors=True )
        self.local = os.path.join( self.tmp, 'betaconfig_local.py' )

    def evaluate( self, text, overrides=None, flags=() ):
        def apply_flags( config ):
            if not flags:
                return []
            parser = bu_cli.build_arg_parser( 'test', include_preview=True, include_logging=True )
            return bu_cli.apply_cli_overrides( config, parser.parse_args( list( flags ) ) )
        with harness.shipped():
            store = bu_store.ConfigStore( path=self.local )
            return store.evaluate( text, overrides, extra=apply_flags )

    def test_each_layer_wins_over_the_one_below( self ):
        self.assertEqual( 0, self.evaluate( '' ).values['render_workers'] )
        self.assertEqual( 3, self.evaluate( 'render_workers = 3\n' ).values['render_workers'] )
        self.assertEqual( 5, self.evaluate( 'render_workers = 3\n',
                                            overrides={ ( 'render_workers', ): 5 } ).values['render_workers'] )
        self.assertEqual( 6, self.evaluate( 'render_workers = 3\n',
                                            flags=( '--render-workers', '6' ) ).values['render_workers'] )

    def test_a_lower_layer_shows_through_where_a_higher_one_is_silent( self ):
        evaluation = self.evaluate( 'render_workers = 3\n', overrides={ ( 'encode_crf', ): 25 } )
        self.assertEqual( ( 3, 25, 'fast' ), ( evaluation.values['render_workers'], evaluation.values['encode_crf'],
                                               evaluation.values['encode_preset'] ) )
        self.assertEqual( 3, evaluation.local_values['render_workers'] )
        self.assertEqual( 17, evaluation.local_values['encode_crf'] )

    def test_a_nested_override_keeps_the_rest_of_the_block( self ):
        evaluation = self.evaluate( "detector_backend = { 'nudenet_v3': { 'nn_batch_size': 8 } }\n",
                                    overrides={ ( 'detector_backend', 'nudenet_v3', 'nms_iou' ): 0.2 } )
        block = evaluation.values['detector_backend']['nudenet_v3']
        local = evaluation.local_values['detector_backend']['nudenet_v3']
        self.assertEqual( ( 8, 0.2, 'per_class' ), ( block['nn_batch_size'], block['nms_iou'], block['nms_mode'] ) )
        self.assertEqual( ( 8, 0.45, 'per_class' ), ( local['nn_batch_size'], local['nms_iou'], local['nms_mode'] ) )

    def test_a_write_reloads_the_live_config_the_engine_runs_with( self ):
        # Jobs in the engine read the live betaconfig module, not the file.
        with harness.shipped():
            store = bu_store.ConfigStore( path=self.local )
            evaluation, moves, written = store.edit( { ( 'encode_crf', ): 23 } )
            self.assertTrue( written )
            self.assertEqual( 23, betaconfig.encode_crf )
            store.edit( removals=[ ( 'encode_crf', ) ] )
            self.assertEqual( 17, betaconfig.encode_crf )

    def test_updates_with_removals_create_a_missing_file( self ):
        # models.use on a fresh install: a value set and a hand-set path
        # cleared in one edit, before any local file exists.
        with harness.shipped():
            store = bu_store.ConfigStore( path=self.local )
            self.assertFalse( os.path.exists( self.local ) )
            _evaluation, moves, written = store.edit( { ( 'encode_crf', ): 23 },
                                                     [ ( 'detector_backend', 'nudenet_v3', 'model_path' ) ] )
            self.assertTrue( written )
            self.assertEqual( 23, betaconfig.encode_crf )
            self.assertIn( 'encode', moves )

    def test_removals_alone_on_a_missing_file_write_nothing( self ):
        with harness.shipped():
            store = bu_store.ConfigStore( path=self.local )
            _evaluation, _moves, written = store.edit( removals=[ ( 'encode_crf', ) ] )
            self.assertFalse( written )
            self.assertFalse( os.path.exists( self.local ) )

    def test_evaluating_leaves_the_live_config_as_it_was( self ):
        with harness.shipped():
            before = harness.snapshot()
            store = bu_store.ConfigStore( path=self.local )
            store.evaluate( 'encode_crf = 30\n', { ( 'render_workers', ): 7 } )
            self.assertEqual( before, harness.snapshot() )

    def test_draft_restores_live_overrides_provenance_and_cache_on_success_and_exception( self ):
        run_keys = Path( self.tmp ) / 'run_keys'
        run_keys.mkdir()
        existing = run_keys / 'existing.json'
        existing.write_bytes( b'{}\n' )
        recorded = set( bu_cache._recorded_run_keys )
        with harness.shipped(), patch.object( betaconst, 'run_key_dir', str( run_keys ) ):
            store = bu_store.ConfigStore( path=self.local )
            store.write( "items_to_censor = ['face_femme']\nencode_crf = 21\n" )
            local_bytes = Path( self.local ).read_bytes()
            with bu_store.overrides_applied( { ( 'items_to_censor', ): [ 'exposed_breast' ],
                                              ( 'encode_crf', ): 25 } ):
                before = harness.snapshot()
                provenance = bu_local.LOADED
                censor_identity = bu_cache.censor_identity()
                changes = { ( 'items_to_censor', ): [ 'covered_belly' ] }
                for fail in ( False, True ):
                    with self.subTest( fail=fail ):
                        if fail:
                            with patch.object( bu_config, 'label_views', side_effect=RuntimeError('label failure') ), \
                                    self.assertRaisesRegex( RuntimeError, 'label failure' ):
                                store.edit( changes, [ ( 'encode_crf', ) ], dry_run=True, include_labels=True )
                        else:
                            evaluation, moves, written = store.edit( changes, [ ( 'encode_crf', ) ],
                                                                     dry_run=True, include_labels=True )
                            self.assertTrue( evaluation.ok )
                            self.assertEqual( [ 'covered_belly' ], evaluation.values['items_to_censor'] )
                            self.assertEqual( [ 'censor', 'encode' ], moves )
                            self.assertFalse( written )
                        self.assertEqual( before, harness.snapshot() )
                        self.assertIs( provenance, bu_local.LOADED )
                        self.assertEqual( [ 'exposed_breast' ], list( bu_config.get_parts_to_blur() ) )
                        self.assertEqual( censor_identity, bu_cache.censor_identity() )
                        self.assertEqual( local_bytes, Path( self.local ).read_bytes() )
                        self.assertEqual( [ existing ], list( run_keys.iterdir() ) )
                        self.assertEqual( b'{}\n', existing.read_bytes() )
                        self.assertEqual( recorded, bu_cache._recorded_run_keys )

    def test_invalid_draft_does_not_resolve_labels( self ):
        with harness.shipped(), patch.object( bu_config, 'label_views' ) as labels:
            store = bu_store.ConfigStore( path=self.local )
            evaluation, _moves, written = store.edit( { ( 'encode_crf', ): -1 },
                                                      dry_run=True, include_labels=True )
            self.assertFalse( evaluation.ok )
            self.assertFalse( written )
            self.assertIsNone( evaluation.labels )
            labels.assert_not_called()

    def test_a_problem_betaconfig_py_already_has_is_not_the_local_files_fault( self ):
        with harness.shipped():
            store = bu_store.ConfigStore( path=self.local )
            store.base['encode_crf'] = 99   # as if the shipped value were out of range
            self.assertTrue( store.evaluate( 'render_workers = 2\n' ).ok )
            self.assertFalse( store.evaluate( 'render_workers = -2\n' ).ok )

    def test_the_baseline_is_betaconfig_py_without_the_local_layer( self ):
        with open( self.local, 'w', encoding='utf-8' ) as handle:
            handle.write( "encode_crf = 30\ndetector_backend = { 'nudenet_v3': { 'nms_iou': 0.5 } }\n" )
        with harness.shipped():
            shipped = harness.snapshot()
            bu_local.apply( vars( betaconfig ), path=self.local )
            self.assertEqual( 30, betaconfig.encode_crf )
            base = bu_store.baseline_values()
        self.assertEqual( shipped['encode_crf'], base['encode_crf'] )
        self.assertEqual( shipped['detector_backend'], base['detector_backend'] )


if __name__ == '__main__':
    unittest.main()
