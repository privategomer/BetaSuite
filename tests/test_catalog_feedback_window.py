"""Playback lists only marks within the preview's source-time window."""

import os

import betautils_cache_paths as bu_cache
from tests.test_catalog_feedback import _Library
from tests.test_serve_feedback import PREVIEW_KEYS, _Results


class TestPreviewFeedbackWindow( _Library ):
    def result( self, suffix='', keys=( 'aa1', 'bb2', 'ff3' ), label='', mode='' ):
        name = bu_cache.video_output_basename(
            'clip', self.digest, [ 640 ], 30, *keys, preview_suffix=suffix,
            output_label=label, mode_marker=mode ) + '.mp4'
        return self._file( os.path.dirname( self.preview ), name )

    def times( self, path ):
        return [ record['time'] for record in self.feedback.of_result( path )[1] ]

    def test_same_key_history_and_named_slices_overlap_only_where_playable( self ):
        later = self.result( '-preview@630.0s+20.0s' )
        earlier = self.result( '-preview@595.0s+20.0s' )
        records = [ self.feedback.add( path, 2, 'missed' ) for path in ( self.preview, later, earlier ) ]
        self.assertEqual( self.times( self.preview ), [ 2 ] )
        self.assertEqual( self.times( later ), [ 2 ] )
        self.assertEqual( self.times( earlier ), [ 2, 7 ] )
        self.assertCountEqual( [ row['id'] for row in self.feedback.of_item( self.digest ) ],
                               [ row['id'] for row in records ] )

    def test_finite_and_open_windows_with_mode_and_label( self ):
        whole = self.result( '-preview+all' )
        for time in ( 0, 0.099, 0.1, 0.101, 0.399, 0.4, 0.401, 1 ):
            self.feedback.add( whole, time, 'missed' )
        for suffix, expected in (
                ( '-preview@1e-1s+0.3s', [ 0, 0.001, 0.299, 0.3 ] ),
                ( '-preview+0.1s', [ 0, 0.099, 0.1 ] ),
                ( '-preview@0.4s+all', [ 0, 0.001, 0.6 ] ),
                ( '-preview@0.4s', [ 0, 0.001, 0.6 ] ),
                ( '-preview', [ 0, 0.099, 0.1, 0.101, 0.399, 0.4, 0.401, 1 ] ),
                ( '-preview@0.2s+0.1s', [] ),
                ( '-preview+0.0s', [ 0 ] ) ):
            with self.subTest( suffix=suffix ):
                self.assertEqual( self.times( self.result( suffix, label='-effect', mode='-reverse' ) ), expected )
        for keys in ( ( 'aa2', 'bb2', 'ff3' ), ( 'aa1', 'bb3', 'ff3' ), ( 'aa1', 'bb2', 'ff4' ) ):
            with self.subTest( keys=keys ):
                self.assertEqual( self.times( self.result( '-preview+all', keys=keys ) ), [] )

    def test_quantized_endpoints_still_display_at_playable_times( self ):
        target = self.result( '-preview@10.0006s+0.1008s' )
        whole = self.result( '-preview+all' )
        before = self.feedback.add( whole, 10, 'missed' )
        first = self.feedback.add( target, 0, 'missed' )
        last = self.feedback.add( target, 0.1008, 'too_much' )
        after = self.feedback.add( whole, 10.102, 'missed' )
        self.assertEqual( [ row['at_seconds'] for row in ( before, first, last, after ) ],
                          [ 10, 10.001, 10.101, 10.102 ] )
        self.assertEqual( [ first['time'], last['time'] ], [ 0, 0.1 ] )
        self.assertEqual( self.times( target ), [ 0, 0.1 ] )

        target = self.result( '-preview@11.0004s+0.1008s' )
        first = self.feedback.add( target, 0, 'missed' )
        last = self.feedback.add( target, 0.1008, 'too_much' )
        self.assertEqual( [ first['at_seconds'], last['at_seconds'] ], [ 11, 11.101 ] )
        self.assertEqual( [ first['time'], last['time'] ], [ 0, 0.1008 ] )
        self.assertEqual( self.times( target ), [ 0, 0.1008 ] )

        target = self.result( '-preview@12.0s+0.1008s' )
        endpoint = self.feedback.add( target, 0.1008, 'missed' )
        self.assertEqual( endpoint['at_seconds'], 12.101 )
        self.assertEqual( endpoint['time'], 0.1008 )
        self.assertEqual( self.times( target ), [ 0.1008 ] )

    def test_half_millisecond_start_stays_at_zero_on_playback( self ):
        target = self.result( '-preview@0.0625s+all' )
        first = self.feedback.add( target, 0, 'missed' )
        self.assertEqual( first['at_seconds'], 0.062 )
        self.assertEqual( first['time'], 0 )
        self.assertEqual( self.times( target ), [ 0 ] )

    def test_invalid_capture_time_is_refused_before_rounding_or_storage( self ):
        for suffix, times in ( ( '-preview@12.0s+0.1008s', ( -0.0001, 0.1009, 0.2 ) ),
                               ( '-preview+0.0s', ( 0.0001, ) ) ):
            target = self.result( suffix )
            for time in times:
                with self.subTest( suffix=suffix, time=time ):
                    with self.assertRaisesRegex( ValueError, '^time$' ):
                        self.feedback.add( target, time, 'missed' )
        self.assertEqual( self.feedback.of_item( self.digest ), [] )

    def test_history_without_a_parseable_window_keeps_legacy_results( self ):
        path = self._file( os.path.dirname( self.preview ), 'renamed.mp4' )
        self.catalog.history.record( self._run( 'processed', output=path, preview=True, keys=PREVIEW_KEYS ) )
        self.feedback.add( path, 0, 'missed' )
        self.feedback.add( self.preview, 2, 'too_much' )
        self.assertEqual( self.times( path ), [ 0, 602 ] )

    def test_full_and_preview_share_same_key_matches_inside_preview( self ):
        full = self.result()
        self.feedback.add( full, 601, 'missed' )
        self.feedback.add( self.preview, 0, 'too_much' )
        self.feedback.add( self.preview, 20, 'too_much' )
        self.feedback.add( full, 621, 'missed' )
        self.assertEqual( self.times( self.preview ), [ 0, 1, 20 ] )
        self.assertEqual( self.times( full ), [ 600, 601, 620, 621 ] )

        renamed = self.result( '-preview+1.0s' )
        self.catalog.history.record( self._run( 'processed', output=renamed, keys=PREVIEW_KEYS ) )
        self.assertEqual( self.times( renamed ), [ 600, 601, 620, 621 ] )
        self.assertEqual( self.feedback.add( renamed, 622, 'missed' )['time'], 622 )

    def test_marks_without_a_timestamp_do_not_offer_a_preview_jump( self ):
        with self.catalog.store.write() as db:
            db.execute( "INSERT INTO feedback ( hash, verdict, detection_key, censor_key, encode_key, created_at )"
                        " VALUES ( ?, 'missed', 'aa1', 'bb2', 'ff3', 1 )", ( self.digest, ) )
        self.assertEqual( self.times( self.preview ), [] )
        self.assertIsNone( self.feedback.of_item( self.digest )[0]['at_seconds'] )


class TestPreviewFeedbackList( _Results ):
    def test_add_and_list_agree_at_the_exact_preview_endpoint( self ):
        target = self.result( bu_cache.video_output_basename(
            'clip', self.digest, [ 640 ], 30, 'aa1', 'bb2', 'ff3', preview_suffix='-preview@12.0s+0.1008s' ) )
        params = { 'path': target, 'time': 0.1008, 'verdict': 'missed', 'label': None }
        endpoint = self.ok( 'feedback.add', params )
        self.assertEqual( ( endpoint['time'], endpoint['at_seconds'] ), ( 0.1008, 12.101 ) )
        error = self.refused( 'feedback.add', dict( params, time=0.1009 ), 'command.bad_params' )
        self.assertEqual( error, { 'field': 'time', 'reason': 'value' } )
        self.assertEqual( self.ok( 'feedback.list', { 'path': target } )['records'], [ endpoint ] )

    def test_list_returns_only_playable_marks_in_wire_format( self ):
        other = self.result( bu_cache.video_output_basename(
            'clip', self.digest, [ 640 ], 30, 'aa1', 'bb2', 'ff3', preview_suffix='-preview@110.0s+20.0s' ) )
        endpoint = self.ok( 'feedback.add', { 'path': other, 'time': 0, 'verdict': 'missed', 'label': None } )
        self.ok( 'feedback.add', { 'path': other, 'time': 1, 'verdict': 'too_much', 'label': None } )
        listed = self.ok( 'feedback.list', { 'path': self.preview } )
        self.assertEqual( listed['records'], [ dict( endpoint, time=20 ) ] )
