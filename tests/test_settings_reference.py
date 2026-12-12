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


INDEX_LINK = re.compile( r'^- \[`([^`]+)`\]\(([^)]+)\)$', re.MULTILINE )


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

    def test_every_registry_key_has_one_indexed_page_with_its_effect_and_cost( self ):
        pages = reference.render_reference()
        entries = {entry.dotted: entry for entry in reference.settings.REGISTRY}
        index_links = INDEX_LINK.findall( pages['README.md'] )
        self.assertEqual( entries.keys(), {key for key, _name in index_links} )
        self.assertEqual( len( entries ), len( index_links ) )
        self.assertEqual( pages.keys() - {'README.md'}, {name for _key, name in index_links} )
        for key, name in index_links:
            with self.subTest( key=key ):
                page = pages[name]
                self.assertIn( f'Configuration key: `{key}`', page )
                _breadcrumb, title, effect, cost, example, *_ = page.split( '\n\n' )
                self.assertTrue( title.startswith( '# ' ) )
                self.assertEqual( [effect], effect.splitlines() )
                self.assertTrue( effect.endswith( '.' ) )
                self.assertTrue( cost.startswith( '**Regeneration cost.** ' ) )
                self.assertTrue( example.startswith( '**Example.** ' ) )
                keys = re.findall( r'^- Cache keys changed: (.+)$', page, re.MULTILINE )
                self.assertEqual( sorted( entries[key].moves ), sorted( ', '.join( keys ).split( ', ' ) if keys else () ) )

    def test_index_groups_match_the_app_screens( self ):
        pages = reference.render_reference()
        schema = reference.read_json( reference.REPO / 'ui/scripts/fixtures/settings.json' )['schema']
        catalog = reference.read_json( reference.REPO / 'i18n/en-US/ui.json' )
        labels = [catalog[f'settings.screen.{screen}'] for screen in schema['screens']]
        intro, *sections = pages['README.md'].split( '\n## ' )
        self.assertFalse( INDEX_LINK.search( intro ) )
        self.assertEqual( labels, [section.splitlines()[0] for section in sections] )
        for screen, label, section in zip( schema['screens'], labels, sections, strict=True ):
            with self.subTest( screen=screen ):
                entries = [entry for entry in schema['settings'] if entry['screen'] == screen]
                expected = [entry['path'] for level in ('simple', 'advanced')
                            for entry in entries if entry['level'] == level]
                links = INDEX_LINK.findall( section )
                self.assertEqual( expected, [key for key, _name in links] )
                anchor, = reference.settings.heading_anchors( f'## {label}' )
                group_link = f'[{label}](README.md#{anchor})'
                for _key, filename in links:
                    self.assertTrue( pages[filename].splitlines()[0].endswith( group_link ), filename )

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

    def test_invalid_effect_fails_before_generation( self ):
        prose = reference.read_json( reference.PROSE )
        with tempfile.TemporaryDirectory() as directory:
            source = Path( directory ) / 'settings.json'
            for effect in ('', '   ', 'First line\nSecond line'):
                with self.subTest( effect=effect ):
                    prose['settings'].setdefault( 'app_icon', {} )['effect'] = effect
                    source.write_text( json.dumps( prose ), encoding='utf-8' )
                    with self.assertRaisesRegex( ValueError, 'app_icon needs a nonempty, one-line English effect' ):
                        reference.render_reference( source )

    def test_generation_is_repeatable( self ):
        pages = {'setting.md': f'# Setting\n\n{reference.GENERATED}\n'}
        with tempfile.TemporaryDirectory() as directory:
            output = Path( directory )
            logger = Mock()
            self.assertTrue( reference.sync_pages( output, pages, False, logger ) )
            times = {page.name: page.stat().st_mtime_ns for page in output.iterdir()}
            self.assertTrue( reference.sync_pages( output, pages, False, logger ) )
            self.assertEqual( times, {page.name: page.stat().st_mtime_ns for page in output.iterdir()} )

    def test_check_reports_each_kind_of_page_drift_without_writing( self ):
        source = f'# Setting\n\n{reference.GENERATED}\n'
        pages = {'setting.md': source}
        for problem, files, name in (
            ('Stale page', {'setting.md': source + 'Stale text\n'}, 'setting.md'),
            ('Missing page', {}, 'setting.md'),
            ('Unexpected page', {**pages, 'obsolete.md': source}, 'obsolete.md'),
        ):
            with self.subTest( problem=problem ), tempfile.TemporaryDirectory() as directory:
                output = Path( directory )
                for filename, content in files.items():
                    ( output / filename ).write_bytes( content.encode() )
                logger = Mock()
                self.assertFalse( reference.sync_pages( output, pages, True, logger ) )
                logger.error.assert_called_once()
                pattern, *values = logger.error.call_args.args
                self.assertEqual( f'{problem}: {name}', pattern % tuple( values ) )
                self.assertEqual( files, {page.name: page.read_text( encoding='utf-8' ) for page in output.iterdir()} )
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
