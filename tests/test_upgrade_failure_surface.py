"""Keep activation details local while the first-run screen gives recovery guidance."""
import json
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class UpgradeFailureSurfaceTest(unittest.TestCase):
    def test_failure_detail_is_not_rendered_and_recovery_actions_remain(self):
        with open(os.path.join(ROOT, "ui/src/firstrun/Upgrade.tsx"), encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("setFailed( true )", source)
        self.assertNotIn("String( failure )", source)
        self.assertNotIn("failure", source)
        self.assertNotIn("{error}", source)
        self.assertIn("t( 'upgrade.failed' )", source)
        self.assertIn("void advance( false, [] )", source)
        self.assertIn("void closeWindow()", source)
        self.assertIn("t( 'upgrade.recover', { log: recoveryLog } )", source)

    def test_failure_copy_is_actionable(self):
        with open(os.path.join(ROOT, "i18n/en-US/ui.json"), encoding="utf-8") as handle:
            messages = json.load(handle)
        self.assertEqual(
            messages["upgrade.failed"],
            "BetaSuite could not finish the update. Try again, or close BetaSuite to use offline recovery.",
        )


if __name__ == "__main__":
    unittest.main()
