"""The package: translations, guides, contents."""

from __future__ import annotations

from html.parser import HTMLParser
import gettext
import io
from pathlib import Path
import re
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True

import build_addon  # noqa: E402


class PackageTests(unittest.TestCase):
	@classmethod
	def setUpClass(cls) -> None:
		cls.files = build_addon.collect()

	def test_contents(self) -> None:
		self.assertIn("manifest.ini", self.files)
		self.assertIn("globalPlugins/winMate/scripts/common.ps1", self.files)
		for name in self.files:
			self.assertRegex(name, r"\.(py|ps1|ini|mo|html|txt)$")
			self.assertNotIn("__pycache__", name)

	def test_no_personal_paths(self) -> None:
		for name, data in self.files.items():
			self.assertIsNone(re.search(rb"[A-Z]:\\Users\\[a-z]", data), name)

	def test_catalogues_load(self) -> None:
		for language, word in (("ru", "Отмена"), ("kk", "Бас тарту")):
			catalogue = gettext.GNUTranslations(io.BytesIO(self.files[f"locale/{language}/LC_MESSAGES/nvda.mo"]))
			self.assertEqual(catalogue.gettext("Cancel"), word)

	def test_guides_have_the_same_structure(self) -> None:
		class Outline(HTMLParser):
			def __init__(self) -> None:
				super().__init__()
				self.tags: list[str] = []

			def handle_starttag(self, tag, attrs) -> None:
				if re.fullmatch(r"h\d|main|nav|li", tag):
					self.tags.append(tag)

		outlines = []
		for language in ("en", "ru", "kk"):
			parser = Outline()
			parser.feed(self.files[f"doc/{language}/readme.html"].decode())
			outlines.append(parser.tags)
		self.assertEqual(outlines[0], outlines[1])
		self.assertEqual(outlines[0], outlines[2])
		self.assertEqual(outlines[0].count("h1"), 1)

	def test_build_is_reproducible(self) -> None:
		with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
			packages = [build_addon.build(Path(folder)) for folder in (first, second)]
			self.assertEqual(packages[0].read_bytes(), packages[1].read_bytes())
			with zipfile.ZipFile(packages[0]) as archive:
				self.assertIsNone(archive.testzip())


if __name__ == "__main__":
	unittest.main()
