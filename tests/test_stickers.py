"""
test_stickers.py - the sticker library (betautils_stickers).

What each test prevents:
  - an import moving or changing the user's file when it was asked to copy
  - the same picture kept twice, or its tags lost on a second import
  - a file that is not an image, or a tag that is not a label, leaving
    anything behind
  - a removed sticker's file or tags staying, or its source being touched
  - the old per-look folders moved, imported twice, or tagged wrongly
Synthetic images in a temporary catalog and folder; nothing real is read.
"""

import hashlib
import os
import shutil
import tempfile
import unittest

import cv2
import numpy as np

import betautils_catalog_store as bu_store
import betautils_stickers as bu_stickers


def _png( path, colour, size=( 12, 8 ) ):
    image = np.zeros( ( size[1], size[0], 4 ), dtype=np.uint8 )
    image[:, :] = colour
    ok, data = cv2.imencode( os.path.splitext( path )[1], image )
    assert ok
    os.makedirs( os.path.dirname( path ), exist_ok=True )
    with open( path, 'wb' ) as handle:
        handle.write( data.tobytes() )
    return hashlib.sha256( data.tobytes() ).hexdigest()


class _LibraryTest( unittest.TestCase ):

    def setUp( self ):
        self.tmp = tempfile.mkdtemp( prefix='bs-stickers-' )
        self.addCleanup( shutil.rmtree, self.tmp, True )
        self.now = 1000.0
        self.store = bu_store.Store( os.path.join( self.tmp, 'catalog.sqlite' ), clock=self.clock )
        self.addCleanup( self.store.close )
        self.folder = os.path.join( self.tmp, 'data', 'stickers' )
        self.library = bu_stickers.Library( self.store, folder=self.folder )
        self.src = os.path.join( self.tmp, 'mine' )

    def clock( self ):
        self.now += 1
        return self.now

    def stored( self ):
        return sorted( os.listdir( self.folder ) ) if os.path.isdir( self.folder ) else []


class TestSchemaStep( unittest.TestCase ):

    def test_a_step_5_catalog_gains_the_tables_and_keeps_its_rows( self ):
        tmp = tempfile.mkdtemp( prefix='bs-stickers-step-' )
        self.addCleanup( shutil.rmtree, tmp, True )
        path = os.path.join( tmp, 'catalog.sqlite' )
        db = bu_store._connect( path )
        bu_store.migrate( db, path, migrations=bu_store.MIGRATIONS[:5], clock=lambda: 1.0 )
        db.execute( "INSERT INTO items ( hash, size, name, added_at ) VALUES ( 'abc', 5, 'clip.mp4', 1 )" )
        db.commit()
        db.close()
        store = bu_store.Store( path )
        self.addCleanup( store.close )
        self.assertEqual( store.applied, [ 6 ] )
        self.assertEqual( [ tuple( row ) for row in store.read( 'SELECT hash, name FROM items' ) ], [ ( 'abc', 'clip.mp4' ) ] )
        with store.write() as write:
            write.execute( "INSERT INTO stickers VALUES ( 'h', 'h.png', 'a.png', 1, 1, 1 )" )
            write.execute( "INSERT INTO sticker_tags VALUES ( 'h', 'exposed_breast' )" )
            write.execute( "DELETE FROM stickers WHERE hash = 'h'" )
        self.assertEqual( store.read( 'SELECT COUNT(*) FROM sticker_tags' )[0][0], 0, 'tags go with their sticker' )


class TestImport( _LibraryTest ):

    def test_a_copy_is_stored_flat_by_hash_and_the_source_kept( self ):
        path = os.path.join( self.src, 'Smile.PNG' )
        digest = _png( path, ( 0, 200, 255, 255 ) )
        sticker = self.library.import_file( path, labels=[ 'exposed_breast' ] )
        self.assertTrue( sticker['new'] )
        self.assertEqual( ( sticker['hash'], sticker['name'], sticker['width'], sticker['height'] ),
                          ( digest, 'Smile.PNG', 12, 8 ) )
        self.assertEqual( self.stored(), [ digest[:16] + '.png' ] )
        self.assertEqual( sticker['labels'], [ 'exposed_breast' ] )
        self.assertTrue( os.path.exists( path ) )
        with open( path, 'rb' ) as one, open( sticker['path'], 'rb' ) as two:
            self.assertEqual( one.read(), two.read() )

    def test_the_same_picture_twice_is_one_sticker_with_both_tags( self ):
        first = os.path.join( self.src, 'a.png' )
        digest = _png( first, ( 1, 2, 3, 255 ) )
        second = os.path.join( self.src, 'other name.png' )
        shutil.copy( first, second )
        self.library.import_file( first, labels=[ 'exposed_breast' ] )
        again = self.library.import_file( second, labels=[ 'exposed_vulva' ] )
        self.assertFalse( again['new'] )
        self.assertEqual( again['name'], 'a.png' )
        self.assertEqual( [ s['hash'] for s in self.library.list() ], [ digest ] )
        self.assertEqual( again['labels'], [ 'exposed_breast', 'exposed_vulva' ] )
        self.assertEqual( len( self.stored() ), 1 )

    def test_move_removes_the_source_only_once_it_is_stored( self ):
        path = os.path.join( self.src, 'm.webp' )
        _png( path, ( 9, 9, 9, 255 ) )
        sticker = self.library.import_file( path, move=True )
        self.assertFalse( os.path.exists( path ) )
        self.assertTrue( os.path.exists( sticker['path'] ) )
        self.assertTrue( sticker['file'].endswith( '.webp' ) )

    def test_a_failed_move_keeps_the_source( self ):
        path = os.path.join( self.src, 'bad.png' )
        os.makedirs( self.src )
        with open( path, 'wb' ) as handle:
            handle.write( b'not a picture' )
        with self.assertRaises( bu_store.CatalogError ) as caught:
            self.library.import_file( path, move=True )
        self.assertEqual( caught.exception.code, 'sticker.not_an_image' )
        self.assertTrue( os.path.exists( path ) )
        self.assertEqual( self.stored(), [] )
        self.assertEqual( self.library.list(), [] )

    def test_refused_without_leaving_anything( self ):
        text = os.path.join( self.src, 'notes.txt' )
        os.makedirs( self.src )
        with open( text, 'w' ) as handle:
            handle.write( 'x' )
        png = os.path.join( self.src, 'ok.png' )
        _png( png, ( 5, 5, 5, 255 ) )
        for path, labels, code in ( ( text, (), 'sticker.not_an_image' ),
                                    ( png, ( 'elbow', ), 'sticker.unknown_label' ),
                                    ( os.path.join( self.src, 'gone.png' ), (), 'sticker.unreadable' ) ):
            with self.subTest( path=path ):
                with self.assertRaises( bu_store.CatalogError ) as caught:
                    self.library.import_file( path, labels=labels )
                self.assertEqual( caught.exception.code, code )
        self.assertEqual( self.stored(), [] )
        self.assertEqual( self.library.list(), [] )


class TestTagsAndRemove( _LibraryTest ):

    def add( self, name, colour, labels=() ):
        path = os.path.join( self.src, name )
        _png( path, colour )
        return self.library.import_file( path, labels=labels )

    def test_tag_untag_and_the_tagged_set_by_hash( self ):
        one = self.add( 'one.png', ( 10, 0, 0, 255 ), [ 'exposed_breast' ] )
        two = self.add( 'two.png', ( 0, 10, 0, 255 ) )
        self.library.tag( two['hash'], 'exposed_breast' )
        self.assertEqual( [ digest for digest, _path in self.library.tagged( 'exposed_breast' ) ],
                          sorted( [ one['hash'], two['hash'] ] ) )
        self.assertEqual( [ s['hash'] for s in self.library.list( 'exposed_breast' ) ], [ one['hash'], two['hash'] ] )
        self.library.untag( one['hash'], 'exposed_breast' )
        self.assertEqual( [ digest for digest, _path in self.library.tagged( 'exposed_breast' ) ], [ two['hash'] ] )
        with self.assertRaises( bu_store.CatalogError ) as caught:
            self.library.tag( one['hash'], 'elbow' )
        self.assertEqual( caught.exception.code, 'sticker.unknown_label' )
        with self.assertRaises( bu_store.CatalogError ) as caught:
            self.library.tag( 'f' * 64, 'exposed_breast' )
        self.assertEqual( caught.exception.code, 'sticker.no_such_sticker' )

    def test_the_tagged_set_skips_a_missing_file( self ):
        one = self.add( 'one.png', ( 10, 0, 0, 255 ), [ 'exposed_breast' ] )
        os.remove( one['path'] )
        self.assertEqual( self.library.tagged( 'exposed_breast' ), [] )

    def test_remove_deletes_the_stored_file_and_its_tags_only( self ):
        one = self.add( 'one.png', ( 10, 0, 0, 255 ), [ 'exposed_breast' ] )
        self.library.remove( one['hash'] )
        self.assertEqual( self.stored(), [] )
        self.assertEqual( self.store.read( 'SELECT COUNT(*) FROM sticker_tags' )[0][0], 0 )
        self.assertTrue( os.path.exists( os.path.join( self.src, 'one.png' ) ) )
        with self.assertRaises( bu_store.CatalogError ):
            self.library.remove( one['hash'] )


class TestMigrate( _LibraryTest ):

    def test_old_folders_are_copied_once_and_tagged_by_name( self ):
        shared = _png( os.path.join( self.folder, 'breasts', 'b1.png' ), ( 1, 1, 1, 255 ) )
        _png( os.path.join( self.folder, 'breasts', 'b2.png' ), ( 2, 2, 2, 255 ) )
        shutil.copy( os.path.join( self.folder, 'breasts', 'b1.png' ), os.path.join( self.folder, 'breasts', 'copy.png' ) )
        os.makedirs( os.path.join( self.folder, 'vulva' ) )
        shutil.copy( os.path.join( self.folder, 'breasts', 'b1.png' ), os.path.join( self.folder, 'vulva', 'v1.png' ) )
        _png( os.path.join( self.folder, 'face_masc', 'f.png' ), ( 4, 4, 4, 255 ) )
        _png( os.path.join( self.folder, 'misc', 'x.png' ), ( 3, 3, 3, 255 ) )
        os.makedirs( os.path.join( self.folder, 'empty' ) )
        before = { root: sorted( files ) for root, _dirs, files in os.walk( self.folder ) }

        report = self.library.migrate()
        self.assertEqual( [ ( os.path.basename( f['path'] ), f['labels'], f['files'] ) for f in report['folders'] ],
                          [ ( 'breasts', [ 'exposed_breast' ], 3 ), ( 'face_masc', [ 'face_masc' ], 1 ),
                            ( 'misc', [], 1 ), ( 'vulva', [ 'exposed_vulva' ], 1 ) ] )
        self.assertEqual( ( report['imported'], report['already'], report['failed'] ), ( 4, 2, [] ) )
        labels = { s['hash']: s['labels'] for s in self.library.list() }
        self.assertEqual( labels[shared], [ 'exposed_breast', 'exposed_vulva' ] )
        self.assertEqual( sorted( map( tuple, labels.values() ) ),
                          sorted( [ ( 'exposed_breast', 'exposed_vulva' ), ( 'exposed_breast', ), ( 'face_masc', ), () ] ) )
        for root, files in before.items():
            self.assertEqual( sorted( os.listdir( root ) ) if root != self.folder else None,
                              files if root != self.folder else None, 'an old folder changed' )

        again = self.library.migrate()
        self.assertEqual( ( again['imported'], again['already'] ), ( 0, 6 ) )
        self.assertEqual( len( [ n for n in self.stored() if os.path.isfile( os.path.join( self.folder, n ) ) ] ), 4 )

    def test_folder_names( self ):
        for name, labels in ( ( 'Breasts', [ 'exposed_breast' ] ), ( 'vulva', [ 'exposed_vulva' ] ),
                              ( 'exposed_penis', [ 'exposed_penis' ] ), ( 'hats', [] ) ):
            with self.subTest( name=name ):
                self.assertEqual( bu_stickers.folder_labels( name ), labels )

    def test_no_folder_yet( self ):
        self.assertEqual( self.library.old_folders(), [] )
        self.assertEqual( self.library.migrate()['folders'], [] )


if __name__ == '__main__':
    unittest.main()
