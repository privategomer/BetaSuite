"""Censor strength validation through the engine, protocol and CLI."""

import os
from pathlib import Path
import subprocess
import sys
import unittest

import betaconfig
import betautils_config as bu_config
import betautils_settings as bu_settings

from tests import config_harness as harness
from tests.test_serve_config import _ConfigEngineTest


class TestStyleStrengthValidation( unittest.TestCase ):

    def test_active_and_inactive_styles_share_the_same_limits( self ):
        locations = (
            ( ( 'default_censor_style', ), 'default_censor_style.strength', False ),
            ( ( 'item_overrides', 'exposed_chest', 'censor_style' ),
              'item_overrides.exposed_chest.censor_style.1.strength', True ),
            ( ( 'reverse', 'frame_style' ), 'reverse.frame_style.strength', False ),
            ( ( 'reverse', 'censor', 'overrides', 'exposed_chest', 'censor_style' ),
              'reverse.censor.overrides.exposed_chest.censor_style.1.strength', True ),
        )
        for location, path, weighted in locations:
            for style_type in ( 'blur', 'pixel' ):
                for value in ( 0, -0.0, -2.5, float( 'nan' ), float( 'inf' ), -float( 'inf' ) ):
                    with self.subTest( path=path, style_type=style_type, value=value ), harness.shipped():
                        style = { 'type': style_type, 'strength': value }
                        if weighted:
                            style = [ { 'type': 'bar' }, dict( style, weight=0 ) ]
                        harness.set_path( location, style )
                        errors = bu_config._collect_validation_errors()
                        matches = [ problem for problem in errors if problem.code == 'config.invalid_strength' ]
                        self.assertIn( { 'path': path, 'received': repr( value ) },
                                       [ problem.params for problem in matches ], errors )
                        self.assertTrue( any( 'finite number above 0' in problem for problem in matches ) )

    def test_offered_range_is_open_and_accepts_positive_fractions( self ):
        schema = bu_settings.schema()
        for style_type in ( 'blur', 'pixel' ):
            field = schema['styles']['types'][style_type]['strength']
            self.assertEqual( 0, field['minimum'] )
            self.assertTrue( field['min_open'] )
            for value in ( 0.125, 1000000000 ):
                with self.subTest( style_type=style_type, value=value ), harness.shipped():
                    betaconfig.default_censor_style = { 'type': style_type, 'strength': value }
                    self.assertEqual( [], bu_config._collect_validation_errors() )


class TestStyleStrengthEntryPoints( _ConfigEngineTest ):

    def test_config_set_lists_the_look_and_value_and_keeps_the_file( self ):
        engine = self.engine()
        setting = 'item_overrides.exposed_chest.censor_style'
        result = engine.request( 'config.set', { 'values': { setting: [
            { 'type': 'bar' }, { 'type': 'pixel', 'strength': 0 },
        ] } } )
        self.assertError( result, 'config.invalid' )
        self.assertEqual( [ {
            'code': 'config.invalid_strength',
            'params': { 'path': setting + '.1.strength', 'received': '0' },
        } ], result['error']['params']['problems'] )
        self.assertIsNone( self.text() )

    def test_config_set_and_run_override_name_an_overflowed_json_number( self ):
        engine = self.engine()
        for command, key in ( ( 'config.set', 'values' ), ( 'config.get', 'overrides' ) ):
            with self.subTest( command=command ):
                # An exponent can overflow Python's float even in valid JSON.
                line = ( '{"v":1,"kind":"cmd","id":"overflow","name":"%s","data":'
                         '{"%s":{"reverse.frame_style":{"type":"pixel","strength":1e309}}}}\n' )%( command, key )
                engine.write( line.encode( 'utf-8' ) )
                result = engine.recv()
                self.assertError( result, 'config.invalid' )
                self.assertIn( {
                    'code': 'config.invalid_strength',
                    'params': { 'path': 'reverse.frame_style.strength', 'received': 'inf' },
                }, result['error']['params']['problems'] )
                self.assertIsNone( self.text() )

    def test_config_get_keeps_saved_overflow_and_other_settings_readable( self ):
        Path( self.local ).write_text(
            "default_censor_style = {'type': 'pixel', 'strength': 1e309}\n", encoding='utf-8' )
        engine = self.engine()
        result = engine.request( 'config.get', {
            'paths': [ 'default_censor_style', 'encode_crf' ], 'labels': True,
        } )
        self.assertTrue( result['ok'], result )
        rows = { row['path']: row for row in result['data']['settings'] }
        style = rows['default_censor_style']
        self.assertEqual( { 'type': 'pixel', 'strength': 'inf' }, style['value'] )
        self.assertEqual( style['value'], style['layers'][-1]['value'] )
        self.assertEqual( 17, rows['encode_crf']['value'] )

        reset = engine.request( 'config.reset', { 'paths': [ 'default_censor_style' ] } )
        self.assertTrue( reset['ok'], reset )
        restored = engine.request( 'config.get', { 'paths': [ 'default_censor_style' ] } )
        self.assertEqual( 65, restored['data']['settings'][0]['value']['strength'] )

    def test_preview_refuses_the_invalid_strength_in_saved_settings( self ):
        Path( self.local ).write_text(
            "default_censor_style = {'type': 'pixel', 'strength': 0}\n", encoding='utf-8' )
        engine = self.engine()
        result = engine.request( 'preview.look', { 'previews': [
            { 'image': 'not-read.png', 'boxes': [] },
        ] } )
        self.assertError( result, 'config.invalid' )
        self.assertIn( {
            'code': 'config.invalid_strength',
            'params': { 'path': 'default_censor_style.strength', 'received': '0' },
        }, result['error']['params']['problems'] )

    def test_video_and_photo_cli_report_invalid_inherited_strength( self ):
        Path( self.local ).write_text(
            "items_to_censor = ['exposed_chest']\n"
            "default_censor_style = {'type': 'blur', 'strength': 1e309}\n", encoding='utf-8' )
        repo = Path( __file__ ).resolve().parent.parent
        for command in ( 'betatv.py', 'betastare.py' ):
            with self.subTest( command=command ):
                result = subprocess.run(
                    [ sys.executable, str( repo / command ) ], cwd=repo, env=os.environ.copy(),
                    capture_output=True, text=True, timeout=60 )
                self.assertEqual( 1, result.returncode, ( result.stdout, result.stderr ) )
                self.assertIn( "default_censor_style['strength'] must be a finite number above 0, got inf",
                               result.stdout + result.stderr )


if __name__ == '__main__':
    unittest.main()
