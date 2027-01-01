import json
from pathlib import Path
import plistlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import component_layout


class ComponentLayoutTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.info = {
            "CFBundleShortVersionString": "21.0.8",
            "CFBundleVersion": "21.0.8",
        }
        (self.root / "Info.plist").write_bytes(plistlib.dumps(self.info))
        (self.root / "package.json").write_text(json.dumps({"version": "21.0.8"}))

    def test_metadata_requires_one_synchronized_version(self):
        self.assertEqual(component_layout.validate_metadata(self.root), "21.0.8")
        (self.root / "template.json").write_text(json.dumps({"version": "21.0.8"}))
        self.assertEqual(component_layout.validate_metadata(self.root), "21.0.8")
        (self.root / "package.json").write_text(json.dumps({"version": "21.0.7"}))
        with self.assertRaisesRegex(ValueError, "package.json"):
            component_layout.validate_metadata(self.root)

    def make_product(self):
        product = self.root / "Components/php.4dbase"
        contents = product / "Contents"
        contents.mkdir(parents=True)
        (contents / "Info.plist").write_bytes((self.root / "Info.plist").read_bytes())
        (contents / "php.4DZ").write_bytes(b"compiled")
        return product

    def test_layout_accepts_contents_and_authoritative_plist(self):
        product = self.make_product()
        self.assertEqual(component_layout.validate_layout(self.root, product),
                         (product / "Contents/php.4DZ").resolve())

    def test_layout_rejects_legacy_payload_and_plist_mismatch(self):
        product = self.make_product()
        (product / "Resources").mkdir()
        with self.assertRaisesRegex(ValueError, "legacy payload"):
            component_layout.validate_layout(self.root, product)
        (product / "Resources").rmdir()
        (product / "Contents/Info.plist").write_bytes(plistlib.dumps({
            "CFBundleShortVersionString": "21.0.7", "CFBundleVersion": "21.0.7"}))
        with self.assertRaisesRegex(ValueError, "differs"):
            component_layout.validate_layout(self.root, product)

    def test_layout_rejects_symlink_product(self):
        product = self.make_product()
        linked = self.root / "linked.4dbase"
        linked.symlink_to(product, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "real directory"):
            component_layout.validate_layout(self.root, linked)

    def test_layout_requires_compiled_anchor_inside_contents(self):
        product = self.make_product()
        (product / "Contents/php.4DZ").unlink()
        with self.assertRaisesRegex(ValueError, "exactly one"):
            component_layout.validate_layout(self.root, product)


if __name__ == "__main__":
    unittest.main()
