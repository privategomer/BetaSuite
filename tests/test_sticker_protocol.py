"""Protocol dispatch and v1 schema checks for the sticker library."""

import os
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

import betautils_stickers as bu_stickers
from tests.test_serve_config import _ConfigEngineTest
from tests.test_stickers import _LibraryTest, _png


class TestStickerProtocol( _LibraryTest ):

    def test_round_trip_uses_library_and_validates_results( self ):
        from types import SimpleNamespace
        import betautils_config_store as bu_config_store
        import betautils_protocol as bu_proto
        import betautils_runlock as bu_runlock
        from tests import protocol_schemas as schemas
        from tests.test_serve import _serve

        path = os.path.join( self.src, 'original.webp' )
        digest = _png( path, ( 1, 2, 3, 255 ) )
        _png( os.path.join( self.folder, 'eyes', 'legacy.png' ), ( 4, 5, 6, 255 ) )
        label = 'face_masc'
        config = bu_config_store.ConfigStore( path=os.path.join( self.tmp, 'local.py' ) )
        pairs = [
            ( 'import', { 'path': path } ),
            ( 'tag', { 'hash': digest, 'label': label } ),
            ( 'list', { 'label': label } ),
            ( 'untag', { 'hash': digest, 'label': label } ),
            ( 'list', { 'label': label } ),
            ( 'remove', { 'hash': digest } ),
            ( 'migrate', {} ),
            ( 'list', {} ),
            ( 'migrate', { 'dry_run': False } ),
            ( 'list', {} ),
            ( 'tag', { 'hash': digest, 'label': 'elbow' } ),
        ]
        commands = [ bu_proto.command( str( i ), 'stickers.' + name, data )
                     for i, ( name, data ) in enumerate( pairs ) ]
        with mock.patch( 'betautils_serve_stickers.catalog_for', return_value=SimpleNamespace( store=self.store ) ), \
             mock.patch( 'betautils_serve_stickers.config_store', return_value=config ), \
             mock.patch.object( bu_stickers, 'default_folder', return_value=self.folder ), \
             mock.patch.object( bu_runlock, 'library_paths', return_value=[ os.path.join( self.tmp, 'run.lock' ) ] ):
            status, results = _serve( commands )
        self.assertEqual( status, 0 )
        self.assertEqual( len( results ), len( commands ) )
        for result in results:
            if schemas.HAVE_JSONSCHEMA:
                schemas.validate_message( result )
                if result['ok']:
                    schemas.validate_command_result( result['name'], result['data'] )
        self.assertTrue( all( result['ok'] for result in results[:-1] ), results )
        self.assertEqual( results[-1]['error']['code'], 'sticker.unknown_label' )
        rows = [ result['data'] for result in results[:-1] ]
        self.assertTrue( rows[0]['new'] )
        self.assertEqual( rows[1]['labels'], [ label ] )
        self.assertEqual( [ row['hash'] for row in rows[2]['stickers'] ], [ digest ] )
        self.assertEqual( len( rows[2]['labels'] ), 18 )
        self.assertEqual( rows[3]['labels'], [] )
        self.assertEqual( rows[4]['stickers'], [] )
        self.assertEqual( rows[5]['hash'], digest )
        self.assertEqual( rows[6]['imported'], 1 )
        self.assertEqual( rows[7]['stickers'], [] )
        self.assertEqual( rows[8]['imported'], 1 )
        self.assertEqual( len( rows[9]['stickers'] ), 1 )
        self.assertTrue( os.path.isfile( path ) )
        self.assertFalse( os.path.exists( rows[0]['path'] ) )


class TestTaggedStickerPreview( _ConfigEngineTest ):

    def test_list_matches_warm_render_when_only_stored_bytes_change( self ):
        path = Path( self.tmp )
        layout = { var: str( path / folder ) for var, folder in (
            ('XDG_CONFIG_HOME', 'config'), ('XDG_DATA_HOME', 'data'), ('XDG_CACHE_HOME', 'xdg-cache'),
            ('XDG_STATE_HOME', 'state'), ('LOCALAPPDATA', 'localdata'),
            ('BETASUITE_CACHE_DIR', 'cache'), ('BETASUITE_INPUT_DIR', 'input'), ('BETASUITE_OUTPUT_DIR', 'output'),
        ) }
        environment = mock.patch.dict( os.environ, layout )
        environment.start()
        self.addCleanup( environment.stop )
        os.environ.pop( 'BETASUITE_DATA_ROOT', None )
        engine = self.engine()
        label = 'face_masc'
        style = { 'type': 'sticker', 'scale': 1.2, 'feather': 0, 'shape': 'box' }
        source = path / 'original.png'
        art = path / 'sample.png'
        rgba = np.zeros( (32, 32, 4), np.uint8 )
        rgba[8:-8, 8:-8] = (10, 152, 243, 255)
        self.assertTrue( cv2.imwrite( str( source ), rgba ) )
        self.assertTrue( cv2.imwrite( str( art ), np.full( (240, 320, 3), 128, np.uint8 ) ) )
        original = source.read_bytes()
        sample = { 'image': str( art ), 'boxes': [dict( label=label, x=80, y=60, w=80, h=80 )] }

        def call( name, **data ):
            result = engine.request( name, data )
            self.assertTrue( result['ok'], result )
            return result['data']

        def preview( center, transparent ):
            row, = call( 'preview.look', previews=[sample] )['previews']
            warm, = call( 'preview.look', previews=[sample] )['previews']
            self.assertTrue( warm['cached'] )
            self.assertEqual( row['key'], warm['key'] )
            pixels = cv2.imread( warm['path'] )
            self.assertEqual( pixels[100, 120].tolist(), center )
            self.assertEqual( pixels[66, 86].tolist(), transparent )
            return row['key']

        def keys():
            code = (
                'import json; from betautils_serve_estimate import context; c = context(); '
                'print(json.dumps([c[k] for k in ("video_detection_keys", "censor_key", "photo_censor_key")]))'
            )
            output = subprocess.check_output( [sys.executable, '-B', '-c', code], text=True, timeout=60 )
            return json.loads( output.strip().splitlines()[-1] )

        call( 'config.set', values={ 'items_to_censor': [label], f'item_overrides.{label}.censor_style': style } )
        fallback = preview( [0]*3, [0]*3 )
        fallback_keys = keys()
        imported = call( 'stickers.import', path=str( source ), labels=[label] )
        stored = Path( imported['path'] )
        self.assertNotEqual( source, stored )

        def eligibility( expected ):
            row, = call( 'stickers.list', label=label )['stickers']
            self.assertEqual( row['labels'], [label] )
            self.assertEqual( row['hash'], imported['hash'] )
            self.assertIs( row['eligible'], expected )

        eligibility( True )
        sticker = preview( [10, 152, 243], [128]*3 )
        self.assertNotEqual( sticker, fallback )
        sticker_keys = keys()
        self.assertEqual( fallback_keys[0], sticker_keys[0] )
        self.assertNotEqual( fallback_keys[1], sticker_keys[1] )
        self.assertNotEqual( fallback_keys[2], sticker_keys[2] )
        for replacement in (original + b'changed', None):
            if replacement is None:
                stored.unlink()
            else:
                stored.write_bytes( replacement )
            eligibility( False )
            self.assertEqual( preview( [0]*3, [0]*3 ), fallback )
            self.assertEqual( keys(), fallback_keys )
            stored.write_bytes( original )
            eligibility( True )
            self.assertEqual( preview( [10, 152, 243], [128]*3 ), sticker )
        call( 'stickers.untag', hash=imported['hash'], label=label )
        self.assertEqual( call( 'stickers.list', label=label )['stickers'], [] )
        self.assertEqual( preview( [0]*3, [0]*3 ), fallback )
        self.assertEqual( source.read_bytes(), original )


if __name__ == '__main__':
    unittest.main()
