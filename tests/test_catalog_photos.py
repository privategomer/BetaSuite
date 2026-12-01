"""
Photos in the catalog (schema step 5): a photo is an item of kind
'photo' by its name; it is hashed like a video and then decoded once
for the hash of its pixels and its size; its outputs, whose names carry
that pixel hash, are linked through it; media-server artwork beside
videos is not a photo of the library; a catalog from before photos
moves forward with its rows and starts watching the photo folder once;
history, feedback, a rebuild, thumbnails and the estimate know photos.

Synthetic images of seeded noise written with OpenCV, a fake clock,
everything under the test OS root (tests/__init__.py).
"""

import os
import shutil
import sqlite3
import tempfile
import unittest

import cv2
import numpy

import betaconst
import betautils_cache_paths as bu_cache
import betautils_catalog as bu_catalog
import betautils_catalog_feedback as bu_feedback
import betautils_catalog_index as bu_index
import betautils_catalog_rebuild as bu_rebuild
import betautils_catalog_scan as bu_scan
import betautils_catalog_store as bu_store
import betautils_catalog_thumbs as bu_thumbs
import betautils_estimate as bu_estimate
import betautils_hash as bu_hash
import betautils_photo as bu_photo
import betautils_run_record as bu_run_record
import betautils_serve_estimate as bu_serve_estimate

KEYS = { 'detection': 'd1a', 'censor': 'c2b', 'encode': None }


def hasher( path ):
    return bu_hash.md5_for_file( path, 16, use_memo=False )


def write_image( path, seed=0, width=64, height=48 ):
    os.makedirs( os.path.dirname( path ), exist_ok=True )
    pixels = numpy.random.default_rng( seed ).integers( 0, 256, ( height, width, 3 ), dtype=numpy.uint8 )
    assert cv2.imwrite( path, pixels )
    return path


def write_bytes( path, data=b'not an image at all' ):
    os.makedirs( os.path.dirname( path ), exist_ok=True )
    with open( path, 'wb' ) as handle:
        handle.write( data )
    return path


def pixels_of( path ):
    return bu_photo.pixel_hash( cv2.imread( path ) )


class Clock:
    def __init__( self ):
        self.now = 1000.0

    def __call__( self ):
        return self.now


class _Catalog( unittest.TestCase ):
    def setUp( self ):
        self.root = tempfile.mkdtemp( prefix='catalog-photos-' )
        self.addCleanup( shutil.rmtree, self.root, ignore_errors=True )
        self.watched = os.path.join( self.root, 'watched' )
        os.makedirs( self.watched )
        self.db_path = os.path.join( self.root, 'data', 'catalog.sqlite' )
        self.clock = Clock()
        self.busy = False
        self.decoded = []
        self.catalog = self.open_catalog()

    def reader( self, path ):
        self.decoded.append( os.path.basename( path ) )
        return bu_scan.default_photo_reader( path )

    def open_catalog( self, path=None, seed_folders=() ):
        catalog = bu_catalog.Catalog( path=path or self.db_path, clock=self.clock, busy=lambda: self.busy,
                                      hasher=hasher, settle=0.0, seed_folders=None if seed_folders is None
                                      else list( seed_folders ), thumbnails=False, photo_reader=self.reader )
        self.addCleanup( catalog.close )
        return catalog

    def index_folder( self ):
        self.catalog.add_folder( self.watched )
        self.catalog.scanner.pass_now()
        return self.catalog.scanner.hash_ready()

    def item_rows( self ):
        return { row['name']: dict( row ) for row in self.catalog.store.read( 'SELECT * FROM items' ) }

    def output_file( self, folder, name ):
        os.makedirs( folder, exist_ok=True )
        path = os.path.join( folder, name )
        with open( path, 'wb' ) as handle:
            handle.write( b'censored' )
        self.addCleanup( lambda: os.path.exists( path ) and os.remove( path ) )
        return path


class TestNames( unittest.TestCase ):
    def test_kind_by_extension_in_any_case( self ):
        for name in ( 'a.jpg', 'b.JPEG', 'c.Png', 'd.webp', 'e.tif', 'f.TIFF', 'g.bmp', 'h.jfif', 'i.jpe' ):
            self.assertEqual( bu_index.kind_of_name( name ), bu_index.PHOTO, name )
        for name in ( 'a.mp4', 'b.MKV', 'c.webm' ):
            self.assertEqual( bu_index.kind_of_name( name ), bu_index.VIDEO, name )
        for name in ( 'a.txt', 'jpg', '.hidden.jpg', 'a.tmp.jpg', 'notes.nfo' ):
            self.assertIsNone( bu_index.kind_of_name( name ), name )

    def test_the_photo_module_uses_the_catalog_list( self ):
        self.assertIs( bu_photo.IMAGE_EXTENSIONS, bu_index.IMAGE_EXTENSIONS )

    def test_artwork_is_named_by_a_media_server_rule( self ):
        stems = { 'my clip' }
        for name in ( 'folder.jpg', 'Poster.PNG', 'fanart.jpg', 'my clip.jpg', 'my clip-poster.jpg',
                      'My Clip-thumb.png' ):
            self.assertTrue( bu_index.is_artwork( name, stems ), name )
        for name in ( 'holiday.jpg', 'my clip 2.jpg', 'other-poster.jpg', 'my clip-beach.jpg', 'posters.jpg' ):
            self.assertFalse( bu_index.is_artwork( name, stems ), name )

    def test_a_photo_output_name_parses_back( self ):
        for marker in ( '', '-reverse' ):
            path = bu_cache.picture_output_path( '/out', 'my-photo-0123456789abcdef', '.png', 'fedcba9876543210',
                                                 [ 320, 640 ], 'aa11', 'bb22', marker )
            name = os.path.basename( path )
            fields = bu_scan.output_fields( name )
            self.assertEqual( ( fields['kind'], fields['stem'], fields['hash'], fields['sizes'],
                                fields['detection_key'], fields['censor_key'], fields['encode_key'],
                                fields['preview'], fields['tail'] ),
                              ( 'photo', 'my-photo-0123456789abcdef', 'fedcba9876543210', [ 320, 640 ], 'aa11',
                                'bb22', None, False, marker ) )

    def test_a_partial_photo_write_is_not_an_output( self ):
        path = bu_cache.picture_output_path( '/out', 'p', '.jpg', 'fedcba9876543210', [ 640 ], 'aa', 'bb' )
        stem, suffix = os.path.splitext( os.path.basename( path ) )
        self.assertIsNone( bu_scan.output_fields( stem + '.partial' + suffix ) )
        self.assertIsNone( bu_scan.output_fields( 'holiday.jpg' ) )

    def test_a_video_output_still_parses_as_a_video( self ):
        base = bu_cache.video_output_basename( 'clip', '0123456789abcdef', [ 640 ], 9, 'd1', 'c2', 'e3' )
        self.assertEqual( bu_scan.output_fields( base + '.mp4' )['kind'], 'video' )


class TestSchemaStep( unittest.TestCase ):
    def setUp( self ):
        self.root = tempfile.mkdtemp( prefix='catalog-photos-v4-' )
        self.addCleanup( shutil.rmtree, self.root, ignore_errors=True )
        self.path = os.path.join( self.root, 'catalog.sqlite' )
        db = sqlite3.connect( self.path, isolation_level=None )
        bu_store.migrate( db, self.path, migrations=bu_store.MIGRATIONS[:4], clock=lambda: 1.0 )
        for digest, name in ( ( 'a' * 16, 'clip.mp4' ), ( 'b' * 16, 'beach.JPG' ), ( 'c' * 16, 'scan.tiff' ),
                              ( 'd' * 16, 'odd.webm' ) ):
            db.execute( 'INSERT INTO items ( hash, size, name, added_at ) VALUES ( ?, 5, ?, 1 )', ( digest, name ) )
        db.execute( "INSERT INTO outputs ( hash, path, detection_key, censor_key, encode_key, seen_at )"
                    " VALUES ( ?, '/o/clip.mp4', 'd', 'c', 'e', 2 )", ( 'a' * 16, ) )
        db.execute( "INSERT INTO feedback ( hash, at_seconds, label, verdict, detection_key, censor_key, encode_key,"
                    " created_at ) VALUES ( ?, 4.5, NULL, 'missed', 'd', 'c', 'e', 3 )", ( 'a' * 16, ) )
        db.close()

    def test_items_get_their_kind_by_name_and_rows_are_kept( self ):
        store = bu_store.Store( self.path )
        self.addCleanup( store.close )
        self.assertEqual( store.applied, list( range( 5, bu_store.LATEST_VERSION + 1 ) ) )
        kinds = dict( store.read( 'SELECT name, kind FROM items' ) )
        self.assertEqual( kinds, { 'clip.mp4': 'video', 'beach.JPG': 'photo', 'scan.tiff': 'photo',
                                   'odd.webm': 'video' } )
        self.assertEqual( [ tuple( row ) for row in store.read(
            'SELECT hash, path, detection_key, censor_key, encode_key, present, seen_at FROM outputs' ) ],
                          [ ( 'a' * 16, '/o/clip.mp4', 'd', 'c', 'e', 1, 2.0 ) ] )
        self.assertEqual( [ tuple( row ) for row in store.read(
            'SELECT hash, at_seconds, verdict, encode_key FROM feedback' ) ], [ ( 'a' * 16, 4.5, 'missed', 'e' ) ] )
        self.assertTrue( os.path.exists( self.path + '.v4' + bu_store.BACKUP_SUFFIX ) )

    def test_photo_columns_take_null_and_the_cascade_still_holds( self ):
        store = bu_store.Store( self.path )
        self.addCleanup( store.close )
        with store.write() as db:
            db.execute( "INSERT INTO outputs ( hash, path, detection_key, censor_key, encode_key, seen_at )"
                        " VALUES ( ?, '/o/beach.JPG', 'd', 'c', NULL, 2 )", ( 'b' * 16, ) )
            db.execute( "INSERT INTO feedback ( hash, at_seconds, verdict, detection_key, censor_key, encode_key,"
                        " created_at ) VALUES ( ?, NULL, 'too_much', 'd', 'c', NULL, 3 )", ( 'b' * 16, ) )
            db.execute( "UPDATE items SET pixel_hash = 'p', width = 4, height = 3 WHERE hash = ?", ( 'b' * 16, ) )
        with store.write() as db:
            db.execute( 'DELETE FROM items WHERE hash = ?', ( 'a' * 16, ) )
        self.assertEqual( [ row[0] for row in store.read( 'SELECT path FROM outputs' ) ], [ '/o/beach.JPG' ] )
        indexes = { row[0] for row in store.read( "SELECT name FROM sqlite_master WHERE type = 'index'" ) }
        self.assertTrue( { 'items_kind', 'items_pixel_hash', 'outputs_hash', 'feedback_hash' } <= indexes )
        with self.assertRaises( sqlite3.IntegrityError ):
            with store.write() as db:
                db.execute( "INSERT INTO feedback ( hash, verdict, detection_key, censor_key, created_at )"
                            " VALUES ( 'x', 'bad', 'd', 'c', 1 )" )


class TestScan( _Catalog ):
    def test_a_photo_is_indexed_as_a_photo_and_decoded_once( self ):
        photo = write_image( os.path.join( self.watched, 'beach.png' ), seed=1, width=40, height=30 )
        write_bytes( os.path.join( self.watched, 'clip.mp4' ) )
        self.index_folder()
        rows = self.item_rows()
        self.assertEqual( ( rows['beach.png']['kind'], rows['clip.mp4']['kind'] ), ( 'photo', 'video' ) )
        self.assertEqual( rows['beach.png']['hash'], hasher( photo ) )
        self.assertEqual( ( rows['beach.png']['pixel_hash'], rows['beach.png']['width'],
                            rows['beach.png']['height'] ), ( pixels_of( photo ), 40, 30 ) )
        self.assertIsNone( rows['clip.mp4']['pixel_hash'] )
        self.assertEqual( self.decoded, [ 'beach.png' ] )
        self.catalog.scanner.pass_now()
        self.catalog.scanner.hash_ready()
        self.assertEqual( self.decoded, [ 'beach.png' ], 'a decoded photo is never decoded again' )
        self.assertEqual( self.catalog.list( {} )['items'][0]['kind'] in ( 'photo', 'video' ), True )

    def test_a_photo_that_does_not_decode_is_tried_once( self ):
        write_bytes( os.path.join( self.watched, 'broken.jpg' ) )
        self.index_folder()
        self.catalog.scanner.decode_photos()
        self.catalog.scanner.decode_all()
        self.assertEqual( self.decoded, [ 'broken.jpg' ] )
        row = self.item_rows()['broken.jpg']
        self.assertEqual( ( row['kind'], row['pixel_hash'] ), ( 'photo', None ) )

    def test_decoding_waits_while_a_run_is_on( self ):
        write_image( os.path.join( self.watched, 'a.png' ) )
        self.catalog.add_folder( self.watched )
        self.catalog.scanner.pass_now()
        self.catalog.scanner.hash_ready()
        with self.catalog.store.write() as db:
            db.execute( 'UPDATE items SET pixel_hash = NULL' )
        self.decoded.clear()
        self.busy = True
        self.assertEqual( self.catalog.scanner.decode_photos(), set() )
        self.assertEqual( self.catalog.scanner.decode_all(), set() )
        self.assertEqual( self.decoded, [] )
        self.busy = False
        self.assertEqual( len( self.catalog.scanner.decode_photos() ), 1 )

    def test_artwork_beside_videos_is_skipped_and_kept_in_a_photo_folder( self ):
        write_bytes( os.path.join( self.watched, 'movies', 'my clip.mkv' ) )
        for name in ( 'folder.jpg', 'my clip.jpg', 'my clip-fanart.jpg', 'holiday.jpg' ):
            write_image( os.path.join( self.watched, 'movies', name ), seed=len( name ) )
        for name in ( 'folder.jpg', 'poster.png' ):
            write_image( os.path.join( self.watched, 'photos', name ), seed=len( name ) + 50 )
        self.index_folder()
        paths = { os.path.relpath( row['path'], self.watched ) for row in self.catalog.store.read(
            'SELECT path FROM locations' ) }
        self.assertEqual( paths, { os.path.join( 'movies', 'my clip.mkv' ), os.path.join( 'movies', 'holiday.jpg' ),
                                   os.path.join( 'photos', 'folder.jpg' ), os.path.join( 'photos', 'poster.png' ) } )

    def test_artwork_chosen_by_name_is_taken( self ):
        write_bytes( os.path.join( self.watched, 'my clip.mkv' ) )
        art = write_image( os.path.join( self.watched, 'poster.jpg' ) )
        accepted, refused = self.catalog.scanner.add_files( [ art ] )
        self.assertEqual( ( accepted, refused ), ( [ bu_index.norm( art ) ], [] ) )
        self.catalog.scanner.hash_ready()
        self.assertEqual( self.item_rows()['poster.jpg']['kind'], 'photo' )

    def test_a_photo_output_marks_its_photo_done_through_the_pixel_hash( self ):
        photo = write_image( os.path.join( self.watched, 'beach.jpg' ), seed=3 )
        self.index_folder()
        digest = hasher( photo )
        image_hash = pixels_of( photo )
        self.assertNotEqual( digest, image_hash )
        final = bu_cache.picture_output_path( betaconst.picture_path_censored, 'beach', '.jpg', image_hash,
                                              [ 640 ], 'd1a', 'c2b' )
        self.output_file( os.path.dirname( final ), os.path.basename( final ) )
        stem, suffix = os.path.splitext( final )
        self.output_file( os.path.dirname( final ), os.path.basename( stem + '.partial' + suffix ) )
        self.catalog.scanner.pass_now()
        item = self.catalog.get( digest )
        self.assertEqual( item['status'], 'done' )
        self.assertEqual( [ ( output['path'], output['detection_key'], output['censor_key'], output['encode_key'] )
                            for output in item['output_files'] ],
                          [ ( bu_index.norm( final ), 'd1a', 'c2b', None ) ] )

    def test_a_photo_output_waits_for_the_photo_to_be_decoded( self ):
        photo = write_image( os.path.join( self.watched, 'beach.jpg' ), seed=4 )
        final = bu_cache.picture_output_path( betaconst.picture_path_censored, 'beach', '.jpg', pixels_of( photo ),
                                              [ 640 ], 'd1a', 'c2b' )
        self.output_file( os.path.dirname( final ), os.path.basename( final ) )
        self.catalog.add_folder( self.watched )
        self.catalog.scanner.pass_now()
        self.busy = True
        self.catalog.scanner.hash_ready()
        self.busy = False
        self.catalog.scanner.hash_ready()   # hashed and decoded now: the output is linked in the same turn
        self.assertEqual( self.catalog.get( hasher( photo ) )['status'], 'done' )


class TestSeeding( _Catalog ):
    def test_a_catalog_from_before_photos_starts_watching_the_photo_folder_once( self ):
        os.makedirs( betaconst.picture_path_uncensored, exist_ok=True )
        path = os.path.join( self.root, 'old.sqlite' )
        db = sqlite3.connect( path, isolation_level=None )
        bu_store.migrate( db, path, migrations=bu_store.MIGRATIONS[:4], clock=lambda: 1.0 )
        db.close()
        catalog = self.open_catalog( path=path, seed_folders=None )
        photo_folder = bu_index.norm( betaconst.picture_path_uncensored )
        self.assertEqual( [ ( folder['path'], folder['type_from_folder'] ) for folder in catalog.folders() ],
                          [ ( photo_folder, False ) ] )
        catalog.remove_folder( catalog.folders()[0]['folder'] )
        catalog.close()
        again = self.open_catalog( path=path, seed_folders=None )
        self.assertEqual( again.folders(), [], 'removed by the user: never seeded again' )

    def test_a_new_catalog_watches_the_photo_folder_without_the_folder_rule( self ):
        os.makedirs( betaconst.picture_path_uncensored, exist_ok=True )
        videos = os.path.join( self.root, 'uncensored_vids' )
        os.makedirs( videos )
        catalog = self.open_catalog( path=os.path.join( self.root, 'seeded.sqlite' ),
                                     seed_folders=[ videos, betaconst.picture_path_uncensored ] )
        self.assertEqual( sorted( ( folder['path'], folder['type_from_folder'] ) for folder in catalog.folders() ),
                          sorted( [ ( bu_index.norm( videos ), True ),
                                    ( bu_index.norm( betaconst.picture_path_uncensored ), False ) ] ) )

    def test_a_new_catalog_given_its_folders_is_not_given_the_photo_folder( self ):
        os.makedirs( betaconst.picture_path_uncensored, exist_ok=True )
        catalog = self.open_catalog( path=os.path.join( self.root, 'new.sqlite' ), seed_folders=[] )
        self.assertEqual( catalog.folders(), [] )


class TestHistory( _Catalog ):
    def run_record( self, path, image_hash, outcome='processed', output=None, width=64, height=48 ):
        record = bu_run_record.RunRecord( path, program='engine', job='j' )
        record.hash = hasher( path )
        record.set_paths( { 'final': output, 'detection_key': 'd1a', 'censor_key': 'c2b', 'encode_key': None,
                            'pixel_hash': image_hash } )
        record.timing = bu_photo.timing_for( 0.1, 0.1, 0.3, True, [ 640 ], width, height )
        return record.end( outcome )

    def test_a_run_on_a_new_photo_adds_it_as_a_photo_with_its_pixels( self ):
        photo = write_image( os.path.join( self.root, 'loose', 'p.webp' ), seed=6 )
        final = bu_cache.picture_output_path( betaconst.picture_path_censored, 'p', '.webp', 'f' * 16,
                                              [ 640 ], 'd1a', 'c2b' )
        self.output_file( os.path.dirname( final ), os.path.basename( final ) )
        self.catalog.history.record( self.run_record( photo, 'f' * 16, output=final ) )
        row = self.item_rows()['p.webp']
        self.assertEqual( ( row['kind'], row['pixel_hash'], row['width'], row['height'], row['status'] ),
                          ( 'photo', 'f' * 16, 64, 48, 'done' ) )
        [ output ] = self.catalog.get( row['hash'] )['output_files']
        self.assertEqual( ( output['path'], output['encode_key'] ), ( bu_index.norm( final ), None ) )
        [ run ] = self.catalog.history.runs_of( row['hash'] )
        self.assertEqual( run['keys'], { 'detection': 'd1a', 'censor': 'c2b', 'encode': None } )

    def test_a_video_run_sets_no_pixel_hash( self ):
        clip = write_bytes( os.path.join( self.root, 'loose', 'c.mp4' ) )
        record = bu_run_record.RunRecord( clip, program='engine' )
        record.hash = hasher( clip )
        record.set_paths( { 'final': None, 'detection_key': 'd', 'censor_key': 'c', 'encode_key': 'e' } )
        self.catalog.history.record( record.end( 'failed', 'file.failed' ) )
        row = self.item_rows()['c.mp4']
        self.assertEqual( ( row['kind'], row['pixel_hash'] ), ( 'video', None ) )

    def test_a_run_without_a_size_keeps_the_known_size( self ):
        photo = write_image( os.path.join( self.watched, 'a.png' ), width=20, height=10 )
        self.index_folder()
        record = self.run_record( photo, 'e' * 16, outcome='skipped' )
        record.timing = None
        self.catalog.history.record( record )
        row = self.item_rows()['a.png']
        self.assertEqual( ( row['pixel_hash'], row['width'], row['height'] ), ( 'e' * 16, 20, 10 ) )


class TestFeedback( _Catalog ):
    def setUp( self ):
        super().setUp()
        self.photo = write_image( os.path.join( self.watched, 'beach.jpg' ), seed=7 )
        self.index_folder()
        self.digest = hasher( self.photo )
        self.output = bu_cache.picture_output_path( betaconst.picture_path_censored, 'beach', '.jpg',
                                                    pixels_of( self.photo ), [ 640 ], 'd1a', 'c2b' )
        self.output_file( os.path.dirname( self.output ), os.path.basename( self.output ) )
        self.feedback = bu_feedback.Feedback( self.catalog.store, clock=lambda: 7.0 )

    def test_a_mark_on_a_photo_has_no_time_and_no_encode_key( self ):
        self.catalog.scanner.pass_now()
        record = self.feedback.add( self.output, None, 'missed', 'exposed_breast' )
        self.assertEqual( ( record['hash'], record['at_seconds'], record['time'], record['keys'] ),
                          ( self.digest, None, None, KEYS ) )
        result, records = self.feedback.of_result( self.output )
        self.assertEqual( ( result['hash'], result['kind'] ), ( self.digest, 'photo' ) )
        self.assertEqual( [ ( row['id'], row['time'] ) for row in records ], [ ( record['id'], None ) ] )

    def test_a_photo_result_is_found_by_its_name_before_any_scan_links_it( self ):
        result = self.feedback.resolve( self.output )
        self.assertEqual( ( result['hash'], result['kind'], result['keys'] ), ( self.digest, 'photo', KEYS ) )

    def test_a_photo_takes_no_time_and_a_video_needs_one( self ):
        self.catalog.scanner.pass_now()
        with self.assertRaises( ValueError ):
            self.feedback.add( self.output, 1.5, 'missed' )
        clip = write_bytes( os.path.join( self.watched, 'clip.mp4' ) )
        self.index_folder()
        video_output = self.output_file( betaconst.video_path_censored, bu_cache.video_output_basename(
            'clip', hasher( clip ), [ 640 ], 30, 'd', 'c', 'e' ) + '.mp4' )
        self.catalog.scanner.pass_now()
        with self.assertRaises( ValueError ):
            self.feedback.add( video_output, None, 'missed' )
        self.assertEqual( self.feedback.add( video_output, 2.0, 'missed' )['time'], 2.0 )


class TestRebuild( _Catalog ):
    def test_photos_come_back_as_photos_with_their_pixels_not_decoded_again( self ):
        present = write_image( os.path.join( self.watched, 'here.png' ), seed=8 )
        gone = write_image( os.path.join( self.watched, 'gone.jpg' ), seed=9 )
        self.index_folder()
        before = self.item_rows()
        self.catalog.history.record( TestHistory.run_record( self, gone, pixels_of( gone ) ) )
        # As a file from before step 5 left it: every item a video.
        with self.catalog.store.write() as db:
            db.execute( "UPDATE items SET kind = 'video' WHERE name = 'gone.jpg'" )
        self.catalog.close()
        os.remove( gone )
        self.decoded.clear()
        bu_rebuild.rebuild( self.db_path, hasher=hasher, photo_reader=self.reader )
        self.assertEqual( self.decoded, [], 'pixel hashes come from the old file' )
        store = bu_store.Store( self.db_path )
        self.addCleanup( store.close )
        rows = { row['name']: dict( row ) for row in store.read( 'SELECT * FROM items' ) }
        for name in ( 'here.png', 'gone.jpg' ):
            self.assertEqual( ( rows[name]['kind'], rows[name]['pixel_hash'], rows[name]['width'] ),
                              ( 'photo', before[name]['pixel_hash'], before[name]['width'] ), name )

    def test_a_photo_the_old_file_had_not_decoded_is_decoded_in_the_rebuild( self ):
        photo = write_image( os.path.join( self.watched, 'late.png' ), seed=10 )
        self.index_folder()
        with self.catalog.store.write() as db:
            db.execute( 'UPDATE items SET pixel_hash = NULL, width = NULL, height = NULL' )
        self.catalog.close()
        self.decoded.clear()
        bu_rebuild.rebuild( self.db_path, hasher=hasher, photo_reader=self.reader )
        self.assertEqual( self.decoded, [ 'late.png' ] )
        store = bu_store.Store( self.db_path )
        self.addCleanup( store.close )
        self.assertEqual( store.read( 'SELECT pixel_hash FROM items' )[0][0], pixels_of( photo ) )


class TestThumbnails( unittest.TestCase ):
    def setUp( self ):
        self.root = tempfile.mkdtemp( prefix='catalog-photos-thumbs-' )
        self.addCleanup( shutil.rmtree, self.root, ignore_errors=True )

    def test_a_photo_is_its_own_frame_shrunk_never_enlarged( self ):
        big = write_image( os.path.join( self.root, 'big.png' ), width=800, height=400 )
        small = write_image( os.path.join( self.root, 'small.png' ), width=100, height=50 )
        self.assertEqual( bu_thumbs.grab_frame( big ).shape[:2], ( 160, bu_thumbs.REVEAL_SIZE ) )
        self.assertEqual( bu_thumbs.grab_frame( small ).shape[:2], ( 50, 100 ) )

    def test_a_photo_that_does_not_decode_is_not_a_picture( self ):
        broken = write_bytes( os.path.join( self.root, 'broken.jpg' ) )
        with self.assertRaises( bu_thumbs.ThumbnailError ) as caught:
            bu_thumbs.grab_frame( broken )
        self.assertEqual( caught.exception.reason, 'not_photo' )

    def test_only_the_blurred_thumbnail_of_a_photo_is_written( self ):
        photo = write_image( os.path.join( self.root, 'p.png' ), width=300, height=200 )
        digest = 'ab' * 8
        self.addCleanup( bu_thumbs.forget, digest )
        before = set( os.listdir( bu_thumbs.folder() ) ) if os.path.isdir( bu_thumbs.folder() ) else set()
        answer = bu_thumbs.blurred( digest, photo )
        self.assertEqual( ( answer['width'], answer['height'] ), ( bu_thumbs.BLUR_SIZE, 16 ) )
        self.assertEqual( set( os.listdir( bu_thumbs.folder() ) ) - before, { digest + '.png' } )


IDENTITY = { 'backend': 'nudenet', 'variant': '640m', 'sizes': [ 640 ], 'gpu': False, 'nn_batch_size': 1,
             'reverse': False, 'preset': 'fast' }


def video_timing( detect=10.0, render=20.0 ):
    return bu_estimate.timing_for( detect, render, detect + render + 2.0, bu_estimate.FRESH, 100.0, 5.0,
                                   [ 640 ], 1920, 1080, 30.0, IDENTITY )


def photo_timing( detect=0.5, render=0.25, width=1000, height=1000 ):
    timing = bu_estimate.timing_for( detect, render, detect + render, bu_estimate.FRESH, 1.0, 1.0, [ 640 ],
                                     width, height, 1.0, IDENTITY )
    timing['kind'] = bu_estimate.PHOTO
    return timing


class TestEstimate( unittest.TestCase ):
    CTX = { 'identity': IDENTITY, 'preview': False, 'preview_max': 20, 'sample_fps': 5.0, 'sizes': [ 640 ],
            'backend': 'nudenet', 'min_prob': 0.2, 'censor_key': 'c' }

    def setUp( self ):
        self.root = tempfile.mkdtemp( prefix='catalog-photos-estimate-' )
        self.addCleanup( shutil.rmtree, self.root, ignore_errors=True )
        self.photo = write_image( os.path.join( self.root, 'p.png' ), width=100, height=50 )

    def answer( self, files, timings, photo_of=None ):
        return bu_serve_estimate.answer( files, self.CTX, timings, lambda path: None, lambda key: False,
                                         photo_of=photo_of )

    def test_photo_rates_are_the_photos_own_then_the_videos( self ):
        own = bu_estimate.photo_rates( [ photo_timing(), video_timing() ], IDENTITY )
        self.assertEqual( ( own['detect'], own['render'] ), ( 1 / 0.5, 1000 * 1000 / 0.25 ) )
        borrowed = bu_estimate.photo_rates( [ video_timing() ], IDENTITY )
        videos = bu_estimate.rates( [ video_timing() ], IDENTITY )
        self.assertEqual( ( borrowed['detect'], borrowed['render'] ), ( videos['detect'], videos['render'] ) )

    def test_a_photo_costs_one_frame_at_every_size( self ):
        measured = { 'detect': 2.0, 'render': 1000.0, 'overhead': 0.5 }
        work = bu_estimate.photo_work( 100, 50, 2, bu_estimate.FRESH )
        self.assertAlmostEqual( bu_estimate.file_seconds( work, measured ), 2 / 2.0 + 5000 / 1000.0 + 0.5 )

    def test_a_photo_in_a_job_is_estimated_from_its_size( self ):
        result = self.answer( [ self.photo ], [ photo_timing() ] )
        seconds = 1 / 2.0 + 100 * 50 / ( 1000 * 1000 / 0.25 )
        self.assertEqual( result['files'], [ { 'seconds': round( seconds, 1 ), 'detect_cache': 'fresh' } ] )
        self.assertEqual( result['missing'], [] )

    def test_the_catalog_size_and_cached_detections_are_used( self ):
        image_hash = 'c' * 16
        cache = bu_cache.pic_hash_path_for( image_hash, 640, 0.2, 'nudenet' )
        os.makedirs( os.path.dirname( cache ), exist_ok=True )
        with open( cache, 'wb' ) as handle:
            handle.write( b'x' )
        self.addCleanup( os.remove, cache )
        result = self.answer( [ self.photo ], [ photo_timing() ], photo_of=lambda path: ( image_hash, 4000, 3000 ) )
        self.assertEqual( result['files'][0]['detect_cache'], 'cached' )
        self.assertEqual( result['files'][0]['seconds'], round( 4000 * 3000 / ( 1000 * 1000 / 0.25 ), 1 ) )

    def test_a_photo_with_no_rate_anywhere_is_missing_one_a_video_job_is_not( self ):
        result = self.answer( [ self.photo ], [] )
        self.assertEqual( ( result['seconds'], result['missing'] ), ( None, [ 'detect', 'render' ] ) )
        broken = write_bytes( os.path.join( self.root, 'b.jpg' ) )
        result = self.answer( [ broken ], [ photo_timing() ] )
        self.assertEqual( result['files'], [ { 'seconds': None, 'detect_cache': None } ] )

    def test_the_probe_never_measures_a_photo( self ):
        class Jobs:
            probing = False

            def start_probe( self, work, done ):
                raise AssertionError( 'no probe for photos' )
        result = { 'seconds': None, 'missing': [ 'detect' ], 'probing': False }
        ctx = dict( self.CTX, identity=dict( IDENTITY, variant='photos-only' ) )
        bu_serve_estimate.maybe_probe( None, Jobs(), [ self.photo ], ctx, lambda path: None, result )
        self.assertFalse( result['probing'] )

    def test_photo_runs_never_push_video_runs_out( self ):
        root = tempfile.mkdtemp( prefix='catalog-photos-rows-' )
        self.addCleanup( shutil.rmtree, root, ignore_errors=True )
        store = bu_store.Store( os.path.join( root, 'c.sqlite' ) )
        self.addCleanup( store.close )
        import json
        with store.write() as db:
            for digest, kind in ( ( 'v' * 16, 'video' ), ( 'p' * 16, 'photo' ) ):
                db.execute( 'INSERT INTO items ( hash, kind, size, name, added_at ) VALUES ( ?, ?, 1, ?, 1 )',
                            ( digest, kind, kind ) )
            db.execute( "INSERT INTO runs ( hash, path, started_at, ended_at, outcome, timing )"
                        " VALUES ( ?, 'v', 1, 1, 'processed', ? )", ( 'v' * 16, json.dumps( video_timing() ) ) )
            for at in range( 5 ):
                db.execute( "INSERT INTO runs ( hash, path, started_at, ended_at, outcome, timing )"
                            " VALUES ( ?, 'p', ?, ?, 'processed', ? )",
                            ( 'p' * 16, 10 + at, 10 + at, json.dumps( photo_timing() ) ) )
        rows = bu_estimate.comparable_rows( store, limit=3 )
        self.assertEqual( sorted( row.get( 'kind', 'video' ) for row in rows ), [ 'photo' ] * 3 + [ 'video' ] )


if __name__ == '__main__':
    unittest.main()
