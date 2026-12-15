"""Video selection and shot scans must agree across reuse, estimates and drafts."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import betaconfig
import betatv
import betautils_cache_paths as cache
import betautils_catalog_types as types
import betautils_config_store as store
import betautils_detector as detector
import betautils_job as job
import betautils_serve_config as serve_config
import betautils_serve_estimate as estimate
import betautils_upgrade_activation as upgrade
import betautils_video as video
from tests import config_harness as harness
from tests.test_betatv_end_to_end import BetaTvHarness, _build_clip


class TestDeclaredRenders( BetaTvHarness ):

    def setUp( self ):
        self.enterContext( harness.shipped() )
        super().setUp()
        betaconfig.force_structure_profile = None
        betaconfig.profile_by_path_pattern = None
        betaconfig.profile_by_source_dir = { 'first': 'scene', 'second': 'compilation' }
        self.clip = Path( self.uncensored, 'clip.mp4' )
        _build_clip( str( self.clip ), seconds=2 )

    def render( self, path, expected, *, preview=False, catalog=None, outcome='processed' ):
        events = []
        reporter = job.FileReporter( lambda name, data: events.append( data ), 'job', 0, types=catalog )
        result = betatv.process_one_video( str( path.parent ), path.name, self.censored, 0, 1,
                                           self.detector.get_session(), preview, 1, 'ultrafast',
                                           self.logger, reporter=reporter )
        self.assertEqual( outcome, result )
        if result == 'processed':
            decision, = [ event for event in events if event.get( 'code' ) == 'structure.profile' ]
            self.assertEqual( expected, decision['params']['profile'] )
        return reporter.paths

    def assert_separate_renders( self, before, after ):
        for key in ( 'detection_key', 'encode_key', 'preview_suffix', 'sample_fps' ):
            self.assertEqual( before[key], after[key], key )
        for key in ( 'censor_key', 'final', 'intermediate' ):
            self.assertNotEqual( before[key], after[key], key )
        chunk = Path( cache.chunk_path_for( before['intermediate'], 0 ) )
        chunk.write_bytes( b'previous' )
        self.assertIn( str( chunk ), cache.partial_outputs( before['final'] ) )
        self.assertEqual( [], cache.partial_outputs( after['final'] ) )
        self.assertEqual( b'previous', chunk.read_bytes() )

    def test_first_matching_pattern_changes_the_render_but_keeps_detections( self ):
        patterns = { '*.mp4': 'scene', 'clip.mp4': 'compilation' }
        for preview in ( False, True ):
            with self.subTest( preview=preview ):
                betaconfig.profile_by_path_pattern = patterns
                before = self.render( self.clip, 'scene', preview=preview )
                frames = self.detector.frames_seen
                self.assertGreater( frames, 0 )
                betaconfig.profile_by_path_pattern = dict( reversed( patterns.items() ) )
                after = self.render( self.clip, 'compilation', preview=preview )
                self.assert_separate_renders( before, after )
                self.assertEqual( frames, self.detector.frames_seen )
                betaconfig.profile_by_path_pattern = { 'clip.mp4': 'compilation', '*.mp4': 'quick_cut' }
                with patch.object( video, 'BackgroundShotCutScan', side_effect=AssertionError( 'rescanned' ) ):
                    self.assertEqual( after, self.render( self.clip, 'compilation', preview=preview,
                                                         outcome='skipped' ) )

    def test_copies_in_different_folders_and_a_catalog_pin( self ):
        paths = [ self.clip.parent / folder / self.clip.name for folder in ( 'first', 'second' ) ]
        for path in paths:
            path.parent.mkdir()
            shutil.copyfile( self.clip, path )
        first = self.render( paths[0], 'scene' )
        second = self.render( paths[1], 'compilation' )
        self.assert_separate_renders( first, second )
        catalog = types.RunTypes( lambda digest: 'scene', lambda path: () )
        betaconfig.force_structure_profile = 'quick_cut'
        self.assertEqual( first, self.render( paths[1], 'scene', catalog=catalog, outcome='skipped' ) )

    def test_external_copies_share_the_destination_and_estimates_use_each_saved_choice( self ):
        paths = [ Path( self.tmpdir, folder, self.clip.name ) for folder in ( 'first', 'second' ) ]
        for path in paths:
            path.parent.mkdir()
            shutil.copyfile( self.clip, path )
            self.assertEqual( Path( self.censored ), Path( job.output_folder_for( str( path ) ) ) )
        betaconfig.profile_by_path_pattern = {
            os.path.join( '*', 'first', '*' ): 'scene', os.path.join( '*', 'second', '*' ): 'compilation' }
        first = self.render( paths[0], 'scene' )
        second = self.render( paths[1], 'compilation' )
        self.assert_separate_renders( first, second )
        ctx = estimate.context()
        betaconfig.force_structure_profile = 'quick_cut'
        betaconfig.video_censor_fps = 15
        seen = { first['censor_key'] }

        def known( catalog=None ):
            return estimate.answer( list( map( str, paths ) ), ctx, [], lambda path: None,
                                    seen.__contains__, types=catalog )['look_seen']

        self.assertFalse( known() )
        self.assertTrue( known( types.RunTypes( lambda digest: 'scene', lambda path: () ) ) )
        seen.add( second['censor_key'] )
        self.assertTrue( known() )

    def test_distinct_scan_cadences_with_a_fixed_detection_rate( self ):
        betaconfig.force_structure_profile = 'quick_cut'
        before = self.render( self.clip, 'quick_cut' )
        self.assertEqual( 18, before['sample_fps'] )
        self.assertEqual( before['censor_key'], estimate.context()['censor_key'] )
        frames = self.detector.frames_seen
        betaconfig.video_censor_fps = 15
        after = self.render( self.clip, 'quick_cut' )
        self.assert_separate_renders( before, after )
        self.assertEqual( frames, self.detector.frames_seen )


class TestRenderSettings( unittest.TestCase ):

    def setUp( self ):
        self.enterContext( harness.shipped() )

    def test_order_only_edit_reports_render_and_possible_detection_work( self ):
        folder = self.enterContext( tempfile.TemporaryDirectory() )
        current = store.ConfigStore( path=os.path.join( folder, 'local.py' ) )
        rules = { '*.mp4': 'scene', 'clip.mp4': 'quick_cut' }
        text = 'profile_by_path_pattern = %r\n' % rules
        path = ( 'profile_by_path_pattern', )

        def costs( mapping ):
            reply = serve_config._edit_at( current, { 'dry_run': True }, { path: mapping }, [], saved_text=text )
            return reply['moves'], reply['may_move']

        self.assertEqual( ( [], [] ), costs( rules ) )
        self.assertEqual( ( ['censor'], ['detection'] ), costs( dict( reversed( rules.items() ) ) ) )

    def test_only_a_live_scan_keys_its_exact_rate_and_photos_keep_their_key( self ):
        def paths( fps ):
            betaconfig.video_censor_fps = fps
            return betatv._build_paths( 'out', 'clip', 'a' * 16, [320], True, 0, 1, 2,
                                        sample_fps=18, declared_profile='quick_cut' )

        betaconfig.force_structure_profile = 'quick_cut'
        photo = cache.photo_censor_key()
        active = [ paths( fps ) for fps in ( 5.0, 5.000001, 18 ) ]
        self.assertEqual( 3, len( { row['censor_key'] for row in active } ) )
        self.assertEqual( 1, len( { row['detection_key'] for row in active } ) )
        self.assertEqual( photo, cache.photo_censor_key() )
        betaconfig.shot_cut_detection_enabled = False
        self.assertEqual( paths( 5 ), paths( 15 ) )

    def test_old_automatic_renders_and_paused_chunks_stay_separate_even_without_scans( self ):
        folder = self.enterContext( tempfile.TemporaryDirectory() )
        for enabled, legacy, photo in ( (True, 'b43bf5', '2c804b'), (False, '644732', 'fd8163') ):
            betaconfig.shot_cut_detection_enabled = enabled
            self.assertEqual( photo, cache.photo_censor_key() )
            current = store.current_keys()
            self.assertEqual( 'rerender', upgrade.regeneration( dict( current, censor=legacy ), current ) )
            for preview in ( False, True ):
                with self.subTest( scan=enabled, preview=preview ):
                    paths = betatv._build_paths( folder, 'clip', 'a' * 16, [320], preview, 0, 1, 2 )
                    old, intermediate = cache.video_output_paths(
                        folder, 'clip', 'a' * 16, [320], paths['sample_fps'], paths['detection_key'],
                        legacy, paths['encode_key'], paths['preview_suffix'] )
                    chunk = cache.chunk_path_for( intermediate, 0 )
                    for path in ( old, chunk ):
                        Path( path ).write_bytes( b'previous' )
                    self.assertFalse( Path( paths['final'] ).exists() )
                    self.assertEqual( [], cache.partial_outputs( paths['final'] ) )
                    self.assertIn( chunk, cache.partial_outputs( old ) )
                    self.assertEqual( b'previous', Path( old ).read_bytes() )

    def test_only_the_selected_declaration_controls_profile_padding( self ):
        variants = betaconfig.detector_backend[detector.selected_backend_name()]['profiles']['variants']
        keys = cache.video_censor_keys()
        variants['quick_cut']['item_overrides']['exposed_breast']['time_safety'] = 0.08
        self.assertNotEqual( keys['quick_cut'], cache.video_censor_key( 'quick_cut' ) )
        self.assertNotEqual( keys[None], cache.video_censor_key() )
        self.assertEqual( keys['scene'], cache.video_censor_key( 'scene' ) )

    def test_tied_automatic_profiles_keep_first_match_order( self ):
        profiles = betaconfig.detector_backend[detector.selected_backend_name()]['profiles']
        variants = { 'scene': {}, 'compilation': {} }
        profiles['variants'] = variants
        self.assertEqual( 'scene', detector.measured_profile_selection( 0, short_shot_fraction=0 )[0] )
        before = store.current_keys()
        automatic = cache.video_censor_key()
        declared = cache.video_censor_key( 'scene' )
        self.assertNotEqual( declared, cache.video_censor_key( 'compilation' ) )
        photo = cache.photo_censor_key()
        profiles['variants'] = dict( reversed( variants.items() ) )
        self.assertEqual( 'compilation', detector.measured_profile_selection( 0, short_shot_fraction=0 )[0] )
        self.assertEqual( ['censor'], store.moved( before, store.current_keys() ) )
        self.assertNotEqual( automatic, cache.video_censor_key() )
        self.assertEqual( declared, cache.video_censor_key( 'scene' ) )
        self.assertEqual( photo, cache.photo_censor_key() )
