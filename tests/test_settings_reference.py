"""Contract checks for the generated settings reference and its drift check."""

import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import betautils_local

from tools.maintenance import generate_settings_reference as reference


class TestSettingsReference( unittest.TestCase ):

    def test_help_model_metadata_matches_the_registry_choices( self ):
        settings = reference.settings
        self.assertEqual( settings.model_variant_names(), reference.catalog_variants( 'detector' )['nudenet_v3'] )
        person_variants = reference.catalog_variants( 'person' )
        self.assertEqual( settings.person_backend_names(), sorted( person_variants ) )
        for backend, variants in person_variants.items():
            with self.subTest( backend=backend ):
                self.assertEqual( settings.person_model_variant_names( backend ), variants )

    def test_help_build_works_with_standard_library_python( self ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path( directory )
            bundle = root / 'help.json'
            result = subprocess.run( [sys.executable, '-I', '-S', str( Path( reference.__file__ ) ),
                                      '--check', '--bundle', str( bundle ), '--log-file', str( root / 'build.log' )],
                                     env={**os.environ, betautils_local.ENV_VAR: 'off'},
                                     capture_output=True, text=True, timeout=20 )
            self.assertEqual( 0, result.returncode, result.stdout + result.stderr )
            pages = json.loads( bundle.read_bytes() )['pages']['en-US']
            self.assertIn( 'docs/settings/detector_backend.nudenet_v3.model_variant.md', pages )
            self.assertIn( 'docs/settings/person_backend.by-person_backend.model_variant.md', pages )

    def test_every_registry_key_has_one_indexed_page_with_working_links( self ):
        pages = reference.render_reference()
        entries = {entry.dotted for entry in reference.settings.REGISTRY}
        index_links = re.findall( r'^- \[`([^`]+)`\]\(([^)]+)\)$', pages['README.md'], re.MULTILINE )
        self.assertEqual( entries, {key for key, _name in index_links} )
        self.assertEqual( len( entries ), len( index_links ) )
        self.assertEqual( pages.keys() - {'README.md'}, {name for _key, name in index_links} )
        for key, name in index_links:
            with self.subTest( key=key ):
                page = pages[name]
                self.assertIn( f'Configuration key: `{key}`', page )
                lead = page.split( '\n\n' )
                self.assertTrue( lead[1].endswith( '.' ) )
                self.assertTrue( lead[2].startswith( '**Regeneration cost.** ' ) )
                self.assertTrue( lead[3].startswith( '**Example.** ' ) )

        headings = {}
        for name, page in pages.items():
            for image, label, link in re.findall( r'(!?)\[([^\]]*)\]\(([^)]+)\)', page ):
                with self.subTest( page=name, link=link ):
                    path, _, anchor = link.partition( '#' )
                    if '/' in path:
                        target = ( reference.DEFAULT_OUT / path ).resolve()
                        self.assertTrue( target.is_relative_to( reference.REPO ) )
                        self.assertTrue( target.is_file() )
                    else:
                        self.assertIn( path, pages )
                        target = reference.DEFAULT_OUT / path
                    if image:
                        self.assertTrue( label.strip() )
                    if anchor:
                        if target not in headings:
                            body = pages[path] if path in pages else target.read_text( encoding='utf-8' )
                            headings[target] = set( reference.settings.heading_anchors( body ) )
                        self.assertIn( anchor, headings[target] )

    def test_checked_in_pages_match_the_inputs( self ):
        logger = Mock()
        current = reference.sync_pages( reference.DEFAULT_OUT, reference.render_reference(), True, logger )
        self.assertTrue( current, logger.error.call_args_list )

    def test_local_config_cannot_change_published_defaults( self ):
        loaded = betautils_local.LOADED
        expected = reference.render_reference()
        with tempfile.TemporaryDirectory() as directory:
            local = Path( directory ) / 'betaconfig_local.py'
            local.write_text( "encode_crf = 38\nart_style = 'cel'\n", encoding='utf-8' )
            with patch.dict( os.environ, {betautils_local.ENV_VAR: str( local )} ):
                pages = reference.render_reference()
                self.assertEqual( str( local ), os.environ[betautils_local.ENV_VAR] )
        self.assertEqual( expected['encode_crf.md'], pages['encode_crf.md'] )
        self.assertEqual( expected['art_style.md'], pages['art_style.md'] )
        self.assertIs( loaded, betautils_local.LOADED )

    def test_missing_example_fails_before_rendering_can_write_anything( self ):
        prose = reference.read_json( reference.PROSE )
        del prose['examples']['app_icon']
        with tempfile.TemporaryDirectory() as directory:
            source = Path( directory ) / 'settings.json'
            source.write_text( json.dumps( prose ), encoding='utf-8' )
            with self.assertRaisesRegex( ValueError, 'app_icon is missing an English example' ):
                reference.render_reference( source )
            self.assertEqual( [source], list( Path( directory ).iterdir() ) )

    def test_drift_is_reported_without_writing_and_generation_is_repeatable( self ):
        pages = reference.render_reference()
        with tempfile.TemporaryDirectory() as directory:
            output = Path( directory )
            logger = Mock()
            self.assertTrue( reference.sync_pages( output, pages, False, logger ) )
            times = {page.name: page.stat().st_mtime_ns for page in output.iterdir()}
            self.assertTrue( reference.sync_pages( output, pages, False, logger ) )
            self.assertEqual( times, {page.name: page.stat().st_mtime_ns for page in output.iterdir()} )

            stale = output / 'app_icon.md'
            stale.write_bytes( stale.read_bytes() + b'Stale text\n' )
            missing = output / 'art_style.md'
            missing.unlink()
            obsolete = output / 'obsolete.md'
            obsolete.write_text( reference.GENERATED + '\n', encoding='utf-8' )
            self.assertFalse( reference.sync_pages( output, pages, True, logger ) )
            self.assertTrue( stale.read_bytes().endswith( b'Stale text\n' ) )
            self.assertFalse( missing.exists() )
            self.assertTrue( obsolete.exists() )
            self.assertTrue( reference.sync_pages( output, pages, False, logger ) )
            self.assertTrue( reference.sync_pages( output, pages, True, logger ) )

    def test_generator_preserves_unmarked_markdown( self ):
        with tempfile.TemporaryDirectory() as directory:
            output = Path( directory )
            existing = output / 'README.md'
            existing.write_text( '# Notes\n', encoding='utf-8' )
            with self.assertRaisesRegex( ValueError, 'without the generator marker' ):
                reference.sync_pages( output, reference.render_reference(), False, Mock() )
            self.assertEqual( '# Notes\n', existing.read_text( encoding='utf-8' ) )
            self.assertEqual( [existing], list( output.iterdir() ) )

    def test_help_bundle_uses_the_reference_render_and_preserves_image_bytes( self ):
        pages = reference.render_reference()
        bundle = reference.build_help_bundle( pages )
        key = 'item_overrides.<label>.censor_style'
        path = bundle['settings'][key]
        self.assertEqual( 'docs/settings/item_overrides.by-label.censor_style.md', path )
        self.assertEqual( pages[Path( path ).name].removesuffix( reference.GENERATED + '\n' ), bundle['pages']['en-US'][path] )
        authored = 'docs/guides/looks.md'
        self.assertEqual( ( reference.REPO / authored ).read_text( encoding='utf-8' ), bundle['pages']['en-US'][authored] )
        for asset in ('docs/images/pixelation/ink.png', 'docs/images/regeneration.svg'):
            with self.subTest( asset=asset ):
                image = bundle['images'][asset]
                self.assertEqual( ( reference.REPO / asset ).read_bytes(), base64.b64decode( image['url'].split( ',', 1 )[1] ) )
                self.assertEqual( '360', image['width'] )

    def test_help_bundle_collects_partial_translations_and_is_repeatable( self ):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path( directory )
            for page in (reference.LEGACY, 'docs/quick-start.md', 'i18n/fr/help/CONFIG_REFERENCE.md',
                         'i18n/fr/help/docs/quick-start.md'):
                path = repo / page
                path.parent.mkdir( parents=True, exist_ok=True )
                path.write_text( f'# {page}\n', encoding='utf-8' )
            with patch.object( reference, 'SUPPORTING_PAGES', (reference.LEGACY,) ):
                bundle = reference.build_help_bundle( {'art_style.md': '# Art style\n'}, repo )
                output = repo / 'build' / 'help.json'
                reference.write_help_bundle( output, bundle )
                first_write = output.stat().st_mtime_ns
                reference.write_help_bundle( output, reference.build_help_bundle( {'art_style.md': '# Art style\n'}, repo ) )
            self.assertEqual( {'CONFIG_REFERENCE.md', 'docs/quick-start.md'}, bundle['pages']['fr'].keys() )
            self.assertEqual( bundle, json.loads( output.read_bytes() ) )
            self.assertEqual( first_write, output.stat().st_mtime_ns )
