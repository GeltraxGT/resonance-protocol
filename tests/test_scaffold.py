import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


class ScaffoldTest(unittest.TestCase):
    def test_contract_and_license_exist(self):
        self.assertTrue((ROOT / "CONTRACT.md").is_file())
        self.assertIn("MIT", (ROOT / "LICENSE").read_text())


if __name__ == "__main__":
    unittest.main()
