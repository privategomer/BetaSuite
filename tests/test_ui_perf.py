"""Headless checks of the desktop benchmark's fixture preparation."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from betautils_catalog_index import Index
from betautils_catalog_scan import Scanner
from betautils_catalog_store import Store
from tools.bench import ui_perf


class TestLibraryFixture(unittest.TestCase):
    def test_seeded_photos_are_ready_before_the_app_starts(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "sample"
            ui_perf.environment(root, models=[])
            ui_perf.seed_library(root)

            catalog = Store(root / "data/betasuite/data/catalog.sqlite")
            try:
                library = Index(catalog)
                self.assertEqual(len(list((root / "photos").glob("*.png"))), 1000)
                self.assertEqual(len(library.photos_to_decode()), 0, "pending photo decodes")
                rows = catalog.read("SELECT COUNT(*), COUNT(DISTINCT pixel_hash) FROM items"
                                    " WHERE kind = 'photo' AND width = 48 AND height = 32")
                self.assertEqual(tuple(rows[0]), (1000, 1000))
                self.assertEqual(Scanner(library).decode_all(), set())
            finally:
                catalog.close()
