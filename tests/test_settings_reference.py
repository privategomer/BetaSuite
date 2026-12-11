"""Contract checks for the generated settings reference and its drift check."""

import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import Mock

from tools.maintenance import generate_settings_reference as reference


class TestSettingsReference( unittest.TestCase ):

    def test_every_registry_key_has_one_indexed_page_with_working_links( self ):
        pages = reference.render_reference()
        entries = {entry.dotted for entry in reference.settings.REGISTRY}
        index_links = re.findall( r'^- \[`([^`]+)`\]\(([^)]+)\)$', pages['README.md'], re.MULTILINE )
        self.assertEqual( entries, {key for key, _name in index_links} )
        self.assertEqual( len( entries ), len( index_links ) )
        self.assertEqual( pages.keys() - {'README.md'}, {name for _key, name in index_links} )
        legacy = ( reference.REPO / reference.LEGACY ).read_text( encoding='utf-8' )
        anchors = set( reference.settings.heading_anchors( legacy ) )
        for key, name in index_links:
            with self.subTest( key=key ):
                page = pages[name]
                self.assertIn( f'Configuration key: `{key}`', page )
                lead = page.split( '\n\n' )
                self.assertTrue( lead[1].endswith( '.' ) )
                self.assertTrue( lead[2].startswith( '**Regeneration cost.** ' ) )
                self.assertTrue( lead[3].startswith( '**Example.** ' ) )
                for link in re.findall( r'\]\(([^)]+)\)', page ):
                    if link.startswith( '../../CONFIG_REFERENCE.md#' ):
                        self.assertIn( link.split( '#', 1 )[1], anchors )
                    else:
                        self.assertIn( link, pages )

    def test_checked_in_pages_match_the_inputs( self ):
        logger = Mock()
        current = reference.sync_pages( reference.DEFAULT_OUT, reference.render_reference(), True, logger )
        self.assertTrue( current, logger.error.call_args_list )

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
