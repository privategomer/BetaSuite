"""
Photos over the protocol, every message checked against its schema
(tests.test_serve_job.Wire): a photo is listed with kind photo and found
by filter.kind; its output shows with no encode key; feedback on it is
made with time null, and a time is refused for a photo and required
for a video.
"""

import os

import cv2
import numpy

import betaconst
import betautils_cache_paths as bu_cache
import betautils_hash as bu_hash
import betautils_photo as bu_photo
import betautils_serve_catalog as bu_serve_catalog

from tests.test_serve_catalog import _ServeTest


class TestPhotos( _ServeTest ):
    def setUp( self ):
        super().setUp()
        self.photo = os.path.join( self.watched, 'beach.png' )
        pixels = numpy.random.default_rng( 3 ).integers( 0, 256, ( 30, 40, 3 ), dtype=numpy.uint8 )
        self.assertTrue( cv2.imwrite( self.photo, pixels ) )
        self.clip = self.write( 'clip.mp4' )
        self.photo_hash = bu_hash.md5_for_file( self.photo, 16, use_memo=False )
        self.clip_hash = bu_hash.md5_for_file( self.clip, 16, use_memo=False )
        self.image_hash = bu_photo.pixel_hash( cv2.imread( self.photo ) )
        self.output = self.result( betaconst.picture_path_censored, os.path.basename(
            bu_cache.picture_output_path( '/', 'beach', '.png', self.image_hash, [ 640 ], 'd1a', 'c2b' ) ) )
        self.video_output = self.result( betaconst.video_path_censored, bu_cache.video_output_basename(
            'clip', self.clip_hash, [ 640 ], 30, 'd', 'c', 'e' ) + '.mp4' )
        self.ok( 'catalog.add_folder', { 'path': self.watched } )
        self.changed_with( self.photo_hash )
        # The pass that hashed the photo decoded it and linked its output in the same turn.
        scanner = bu_serve_catalog.catalog_for( self.server ).scanner
        scanner.decode_all()
        scanner.pass_now()

    def result( self, folder, name ):
        os.makedirs( folder, exist_ok=True )
        path = os.path.join( folder, name )
        with open( path, 'wb' ) as handle:
            handle.write( b'censored' )
        self.addCleanup( lambda: os.path.exists( path ) and os.remove( path ) )
        return path

    def test_a_photo_is_listed_as_a_photo_and_filtered_by_kind( self ):
        kinds = { item['item']: item['kind'] for item in self.ok( 'catalog.list' )['items'] }
        self.assertEqual( kinds, { self.photo_hash: 'photo', self.clip_hash: 'video' } )
        for wanted, expected in ( ( [ 'photo' ], [ self.photo_hash ] ), ( [ 'video' ], [ self.clip_hash ] ),
                                  ( [ 'photo', 'video' ], sorted( [ self.photo_hash, self.clip_hash ] ) ) ):
            listed = self.ok( 'catalog.list', { 'filter': { 'kind': wanted } } )['items']
            self.assertEqual( sorted( item['item'] for item in listed ), expected, wanted )
        self.assertEqual( self.refused( 'catalog.list', { 'filter': { 'kind': [ 'audio' ] } }, 'command.bad_params' ),
                          { 'field': 'filter.kind', 'reason': 'value' } )

    def test_a_photo_output_has_no_encode_key( self ):
        got = self.ok( 'catalog.get', { 'item': self.photo_hash } )
        self.assertEqual( got['kind'], 'photo' )
        self.assertEqual( [ ( output['path'], output['encode_key'] ) for output in got['output_files'] ],
                          [ ( os.path.normpath( self.output ), None ) ] )

    def test_feedback_on_a_photo_has_no_time( self ):
        listed = self.ok( 'feedback.list', { 'path': self.output } )
        self.assertEqual( listed['result'], { 'item': self.photo_hash, 'kind': 'photo',
                                              'keys': { 'detection': 'd1a', 'censor': 'c2b', 'encode': None },
                                              'preview': False, 'offset': 0.0 } )
        made = self.ok( 'feedback.add', { 'path': self.output, 'time': None, 'verdict': 'missed',
                                          'label': 'exposed_breast' } )
        self.assertEqual( ( made['time'], made['at_seconds'], made['keys']['encode'] ), ( None, None, None ) )
        self.assertEqual( self.ok( 'feedback.list', { 'path': self.output } )['records'], [ made ] )

    def test_a_time_is_refused_for_a_photo_and_required_for_a_video( self ):
        for path, time_seconds in ( ( self.output, 2.0 ), ( self.video_output, None ) ):
            with self.subTest( path=os.path.basename( path ) ):
                self.assertEqual( self.refused( 'feedback.add', { 'path': path, 'time': time_seconds,
                                                                  'verdict': 'missed', 'label': None },
                                                'command.bad_params' ), { 'field': 'time', 'reason': 'value' } )
        self.assertEqual( self.ok( 'feedback.add', { 'path': self.video_output, 'time': 1.5, 'verdict': 'missed',
                                                     'label': None } )['time'], 1.5 )
