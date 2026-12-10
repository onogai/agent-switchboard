"""Repository icon contract: safe static SVG only, no active content."""
import base64
import tempfile
import unittest
from pathlib import Path

from gateway.addon_icon import icon_data_uri, validate_icon_data_uri


GOOD = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
  <rect width="64" height="64" rx="12" fill="#336699"/>
  <path d="M12 32L32 12L52 32" stroke="#fff" fill="none" stroke-width="3"/>
</svg>"""


class AddonIconTests(unittest.TestCase):
    def test_safe_svg_from_repository_becomes_data_uri(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "assets").mkdir()
            (root / "assets" / "icon.svg").write_bytes(GOOD)
            uri = icon_data_uri(root, "assets/icon.svg")
            self.assertTrue(uri.startswith("data:image/svg+xml;base64,"))
            self.assertEqual(validate_icon_data_uri(uri), uri)
            self.assertIsNone(icon_data_uri(root, None))

    def test_reject_active_content(self):
        attacks = [
            b'<script>alert(1)</script>',
            b'<image href="https://evil.example/icon.png"/>',
            b'<foreignObject><div>bad</div></foreignObject>',
            b'<style>@import "https://evil.example"</style>',
            b'<rect width="10" height="10" onload="alert(1)"/>',
            b'<a href="javascript:alert(1)"><path d="M1 1"/></a>',
            b'<!DOCTYPE svg [<!ENTITY x SYSTEM "file:///etc/passwd">]>',
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "assets").mkdir()
            path = root / "assets" / "icon.svg"
            for attack in attacks:
                with self.subTest(attack=attack[:28]):
                    path.write_bytes(GOOD.replace(b'</svg>', attack + b'</svg>'))
                    with self.assertRaises(ValueError):
                        icon_data_uri(root, "assets/icon.svg")

    def test_reject_unsafe_paths_and_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "assets").mkdir()
            (root / "assets" / "icon.svg").write_bytes(GOOD)
            (root / "assets" / "link.svg").symlink_to(root / "assets" / "icon.svg")
            for path in ("../icon.svg", "/etc/passwd", "./assets/icon.svg", "assets/link.svg",
                         "https://example.org/icon.svg", "assets/image.png"):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    icon_data_uri(root, path)

    def test_reject_invalid_data_uri_and_oversized_image(self):
        with self.assertRaises(ValueError):
            validate_icon_data_uri("data:text/html;base64,YQ==")
        with self.assertRaises(ValueError):
            validate_icon_data_uri("data:image/svg+xml;base64,***")
        with self.assertRaises(ValueError):
            validate_icon_data_uri("data:image/svg+xml;base64," +
                                   base64.b64encode(b"x" * 24_001).decode("ascii"))


if __name__ == "__main__":
    unittest.main()
