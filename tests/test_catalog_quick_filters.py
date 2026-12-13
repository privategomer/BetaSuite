"""Catalog quick filters, using synthetic files and a fixed clock."""

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import betaconst
import betautils_catalog as bu_catalog
import betautils_catalog_index as bu_index
import betautils_run_record as bu_record


def _utc( year, month, day, hour, minute=0 ):
    return datetime( year, month, day, hour, minute, tzinfo=timezone.utc ).timestamp()


class TestQuickFilters( unittest.TestCase ):
    def setUp( self ):
        self.root = Path( self.enterContext( tempfile.TemporaryDirectory() ) )
        self.output = self.root / 'outputs'
        self.output.mkdir()
        self.enterContext( patch.object( betaconst, 'video_path_censored', str( self.output ) ) )
        self.now = _utc( 2024, 3, 10, 16 )
        self.catalog = bu_catalog.Catalog( path=str( self.root / 'catalog.sqlite' ), clock=lambda: self.now,
                                           seed_folders=[], thumbnails=False )
        self.addCleanup( self.catalog.close )

    def source( self, name ):
        path = self.root / name
        path.write_bytes( name.encode() )
        return path

    def result( self, digest, tail='', root=None, stem='result' ):
        return ( root or self.output ) / f'{stem}-{digest}-640-10-da-cb-ec{tail}.mp4'

    def record( self, path, digest, *, ended=None, started=None, preview=False, output=None,
                outcome='processed', reason=None ):
        ended = self.now if ended is None else ended
        run = bu_record.RunRecord( str( path ), program='engine', clock=lambda: ended )
        if started is not None:
            run.started_at = started
        run.hash = digest
        run.preview = preview
        run.output = str( output ) if output is not None else None
        self.catalog.history.record( run.end( outcome, reason ) )

    def matching( self, **filters ):
        return { item['item'] for item in self.catalog.list( filters )['items'] }

    def test_preview_filter_intersects_before_sort_and_pagination_with_one_row_per_hash( self ):
        first, second, excluded, full_only = ( symbol * 16 for symbol in '1234' )
        folder, _ = self.catalog.index.add_folder( str( self.root ) )
        for digest, name in ( ( first, 'same.mp4' ), ( second, 'Same.mp4' ), ( excluded, 'a.mp4' ) ):
            # Case-only filenames cannot coexist on a case-insensitive volume.
            subfolder = self.root / digest
            subfolder.mkdir()
            path = self.source( str( subfolder / name ) )
            preview = self.result( digest, '-preview+all' )
            preview.touch()
            self.record( path, digest, preview=True, output=preview )
            if digest != excluded:
                copy = self.source( digest + '.mp4' )
                self.catalog.index.record_hash( str( copy ), bu_index.Stat.of( copy.stat() ), digest, folder['id'] )
                self.record( copy, digest, preview=True, output=preview )
        full = self.result( full_only )
        full.touch()
        self.record( self.source( 'b.mp4' ), full_only, output=full )

        filters = { 'previews': True, 'duplicates': True, 'kind': ['video'], 'output': ['none'],
                    'availability': ['present'], 'folder': folder['id'] }
        for descending, expected in ( ( False, [first, second] ), ( True, [second, first] ) ):
            for offset in range( 3 ):
                with self.subTest( descending=descending, offset=offset ):
                    page = self.catalog.list( filters, descending=descending, offset=offset, limit=1 )
                    self.assertEqual( page['total'], 2 )
                    self.assertEqual( [ row['item'] for row in page['items'] ], expected[offset:offset + 1] )
        self.assertEqual( self.matching( previews=True ), { first, second, excluded } )
        self.assertEqual( self.matching( previews=False ), { first, second, excluded, full_only } )

    def test_playable_previews_are_distinct_from_full_outputs_and_outlive_the_history_page( self ):
        digest = '1' * 16
        path = self.source( 'source.mp4' )
        full = self.result( digest )
        full.touch()
        self.record( path, digest, output=full )
        choices = [ self.result( digest, '-preview+all' ), self.result( digest, '-preview@10.0s+20.0s' ) ]
        for index, preview in enumerate( choices ):
            preview.touch()
            self.record( path, digest, ended=self.now + index, preview=True, output=preview )
        self.record( path, digest, ended=self.now + 2, preview=True, output=choices[1],
                     outcome='skipped', reason='output.present' )
        for index in range( 3, 54 ):
            self.record( path, digest, ended=self.now + index, output=full,
                         outcome='skipped', reason='output.present' )
        self.catalog.index.mark( [ str( path ) ], bu_index.MISSING )

        detail = self.catalog.get( digest )
        self.assertEqual( ( detail['status'], detail['availability'], detail['outputs'] ), ( 'done', 'missing', 1 ) )
        self.assertEqual( [ row['path'] for row in detail['output_files'] ], [ str( full ) ] )
        self.assertEqual( len( detail['history'] ), 50 )
        self.assertTrue( all( not row['preview'] for row in detail['history'] ) )
        self.assertEqual( detail['preview_files'], [
            { 'path': str( choices[1] ), 'ended_at': self.now + 2 },
            { 'path': str( choices[0] ), 'ended_at': self.now },
        ] )
        self.assertEqual( self.matching( previews=True, output=['present'], availability=['missing'] ), { digest } )
        self.assertEqual( self.matching( previews=True, availability=['present'] ), set() )
        for preview in choices:
            preview.rename( preview.with_suffix( '.moved' ) )
        self.assertEqual( self.matching( previews=True ), set() )
        self.assertEqual( self.catalog.get( digest )['preview_files'], [] )

    def test_preview_must_be_a_present_final_file_from_a_successful_run( self ):
        cases = ( ('missing', {}), ('directory', {}), ('failed', { 'outcome': 'failed', 'reason': 'file.failed' }),
                  ('other_skip', { 'outcome': 'skipped', 'reason': 'source.not_video' } ),
                  ('wrong_hash', {}), ('outside', {}), ('full_name', {}), ('partial', {}), ('invalid_path', {}) )
        for number, ( case, kwargs ) in enumerate( cases, 1 ):
            digest = f'{number:016x}'
            path = self.source( case + '.mp4' )
            filename_hash = 'f' * 16 if case == 'wrong_hash' else digest
            tail = { 'full_name': '', 'partial': '-preview+all.partial' }.get( case, '-preview+all' )
            output = self.result( filename_hash, tail, root=self.root if case == 'outside' else self.output )
            if case == 'directory':
                output.mkdir()
            elif case == 'invalid_path':
                output = str( output.parent / ( '\0' + output.name ) )
            elif case != 'missing':
                output.touch()
            self.record( path, digest, preview=True, output=output, **kwargs )
            with self.subTest( case=case ):
                self.assertEqual( self.catalog.get( digest )['preview_files'], [] )
        self.assertEqual( self.matching( previews=True ), set() )

    def test_preview_does_not_follow_a_redirect_outside_the_output_folder( self ):
        path, digest = self.source( 'source.mp4' ), '1' * 16
        target = self.result( digest, '-preview+all', root=self.root )
        target.touch()
        alias = self.output / 'alias'
        try:
            alias.symlink_to( self.root, target_is_directory=True )
        except ( NotImplementedError, OSError ) as err:
            self.skipTest( f'cannot create directory symlink: {err}' )
        self.record( path, digest, preview=True, output=alias / target.name )
        self.assertEqual( self.catalog.get( digest )['preview_files'], [] )
        self.assertEqual( self.matching( previews=True ), set() )

    def test_preview_does_not_substitute_a_different_file_at_the_recorded_name( self ):
        path, digest = self.source( 'source.mp4' ), '1' * 16
        full = self.result( digest )
        full.touch()
        alias = self.result( digest, '-preview+all' )
        try:
            alias.symlink_to( full )
        except ( NotImplementedError, OSError ) as err:
            self.skipTest( f'cannot create file symlink: {err}' )
        self.record( path, digest, preview=True, output=alias )
        self.assertEqual( self.catalog.get( digest )['preview_files'], [] )
        self.assertEqual( self.matching( previews=True ), set() )

    def test_failed_uses_the_current_full_run_status_and_active_overlay( self ):
        path, digest = self.source( 'source.mp4' ), '1' * 16
        self.record( path, digest, outcome='failed', reason='file.failed' )
        self.record( path, digest, preview=True )
        self.assertEqual( self.matching( status=['failed'] ), { digest } )
        with patch.object( self.catalog.status, 'status_of', return_value=( 'processing', 'job' ) ):
            self.assertEqual( self.matching( status=['failed'] ), set() )
            self.assertEqual( self.matching( status=['processing'] ), { digest } )
        self.record( path, digest )
        self.assertEqual( self.matching( status=['failed'] ), set() )
        self.assertEqual( self.matching( status=['done'] ), { digest } )

    def test_today_counts_new_full_renders_using_end_time_even_after_later_failure( self ):
        midnight = datetime( 2024, 3, 5 )
        self.now = ( midnight + timedelta( hours=12 ) ).timestamp()
        digest, cached, photo = ( symbol * 16 for symbol in '123' )
        path = self.source( 'source.mp4' )
        self.record( path, digest, started=midnight.timestamp() - 1, ended=midnight.timestamp() + 1 )
        self.record( path, digest, outcome='failed', reason='file.failed' )
        full = self.result( cached )
        full.touch()
        self.record( self.source( 'cached.mp4' ), cached, output=full, outcome='skipped', reason='output.present' )
        self.record( self.source( 'image.png' ), photo )
        self.assertEqual( self.matching( done_today=True ), { digest, photo } )
        self.assertEqual( self.matching( status=['failed'], done_today=True ), { digest } )
        self.assertEqual( self.matching( kind=['photo'], done_today=True ), { photo } )
        self.assertEqual( self.matching( status=['done'] ), { cached, photo } )
        self.assertEqual( self.matching( done_today=False ), { cached, digest, photo } )

    @unittest.skipUnless( hasattr( time, 'tzset' ), 'platform does not support process timezone overrides' )
    def test_done_today_uses_local_dates_on_short_and_long_days( self ):
        self.addCleanup( time.tzset )
        self.enterContext( patch.dict( os.environ, { 'TZ': 'EST5EDT,M3.2.0/2,M11.1.0/2' } ) )
        time.tzset()
        for index, ( start, end ) in enumerate( (
                ( _utc( 2024, 3, 10, 5 ), _utc( 2024, 3, 11, 4 ) ),
                ( _utc( 2024, 11, 3, 4 ), _utc( 2024, 11, 4, 5 ) ),
        ) ):
            self.now = ( start + end ) / 2
            expected = set()
            for number, ( ended, kwargs, matches ) in enumerate( (
                    ( start - 0.5, {}, False ), ( start, {}, True ), ( start + 2.5 * 3600, {}, True ),
                    ( end - 0.5, {}, True ), ( end, {}, False ),
                    ( self.now, { 'preview': True }, False ),
                    ( self.now, { 'outcome': 'skipped', 'reason': 'output.present' }, False ),
                    ( self.now, { 'outcome': 'failed', 'reason': 'file.failed' }, False ),
            ) ):
                digest = f'{index}{number:015x}'
                path = self.source( digest + '.mp4' )
                self.record( path, digest, ended=ended, **kwargs )
                if matches:
                    expected.add( digest )
                    self.record( path, digest, ended=ended )
            with self.subTest( day_hours=( end - start ) / 3600 ):
                self.assertEqual( self.matching( done_today=True ), expected )
                with patch.object( self.catalog.status, 'status_of', return_value=( 'queued', 'job' ) ):
                    self.assertEqual( self.matching( done_today=True, status=['queued'] ), expected )
