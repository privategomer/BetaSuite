"""Protocol dispatch and v1 schema checks for the sticker library."""

import os
import unittest
from unittest import mock

import betautils_stickers as bu_stickers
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


if __name__ == '__main__':
    unittest.main()
