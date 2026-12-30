"""Builds the WinMate add-on with the Python standard library only.

python build_addon.py            check everything and build dist/winMate-<version>.nvda-addon
python build_addon.py --strings  list the interface strings that a translation lacks
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import html
from pathlib import Path
import re
import struct
import sys
import zipfile

ROOT = Path(__file__).resolve().parent
ADDON = ROOT / "addon"
PLUGIN = ADDON / "globalPlugins" / "winMate"
LOCALE = ADDON / "locale"
DOC = ADDON / "doc"
LANGUAGES = ("ru", "kk")
PLACEHOLDER = re.compile(r"\{\w*\}")
SKIP_SUFFIXES = {".pyc", ".po", ".pot", ".md"}
CONTENTS = {"en": "Contents", "ru": "Содержание", "kk": "Мазмұны"}


class BuildError(Exception):
	pass


# Manifest


def read_manifest(path: Path) -> dict[str, str]:
	text = path.read_text(encoding="utf-8")
	values = {}
	for match in re.finditer(r'^(\w+)\s*=\s*(?:"""(.*?)"""|"(.*?)"|(.*?))\s*$', text, re.MULTILINE | re.DOTALL):
		values[match[1]] = next(value for value in match.groups()[1:] if value is not None)
	missing = {
		"name",
		"summary",
		"description",
		"author",
		"version",
		"minimumNVDAVersion",
		"lastTestedNVDAVersion",
	} - set(values)
	if missing:
		raise BuildError(f"{path}: missing {', '.join(sorted(missing))}")
	return values


# Translations


def interface_strings() -> dict[str, str]:
	"""Return every string passed to ``_()`` with the place where it is used."""
	found: dict[str, str] = {}
	for path in sorted(PLUGIN.rglob("*.py")):
		for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), str(path))):
			if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_" and node.args:
				argument = node.args[0]
				if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
					found.setdefault(argument.value, f"{path.relative_to(ROOT).as_posix()}:{node.lineno}")
				elif path.name != "i18n.py":
					raise BuildError(f"{path}:{node.lineno}: only plain strings can be translated")
	return found


def read_po(path: Path) -> dict[str, str]:
	"""Read the simple subset of the PO format that WinMate uses."""
	entries: dict[str, str] = {}
	parts: dict[str, list[str]] = {}
	current = ""

	def store() -> None:
		if "msgid" in parts:
			entries["".join(parts["msgid"])] = "".join(parts.get("msgstr", []))
		parts.clear()

	for line in path.read_text(encoding="utf-8").splitlines():
		match = re.match(r'^(msgid|msgstr)?\s*(".*")$', line.strip())
		if not match:
			continue
		if match[1] == "msgid":
			store()
		current = match[1] or current
		parts.setdefault(current, []).append(ast.literal_eval(match[2]))
	store()
	return entries


def check_translation(entries: dict[str, str], strings: dict[str, str], name: str) -> list[str]:
	problems = [f"{name}: not translated: {text!r}" for text in strings if not entries.get(text)]
	problems += [f"{name}: no longer used: {text!r}" for text in entries if text and text not in strings]
	for text, translation in entries.items():
		if text and translation and sorted(PLACEHOLDER.findall(text)) != sorted(PLACEHOLDER.findall(translation)):
			problems.append(f"{name}: different placeholders: {text!r}")
	return problems


def compile_mo(entries: dict[str, str]) -> bytes:
	"""Create a binary GNU message catalogue."""
	items = sorted((key.encode(), value.encode()) for key, value in entries.items() if value)
	header = 28
	offset = header + 16 * len(items)
	tables: tuple[list[bytes], list[bytes]] = ([], [])
	blob = b""
	for column in (0, 1):
		for item in items:
			tables[column].append(struct.pack("<2I", len(item[column]), offset + len(blob)))
			blob += item[column] + b"\0"
	head = struct.pack("<7I", 0x950412DE, 0, len(items), header, header + 8 * len(items), 0, 0)
	return head + b"".join(tables[0]) + b"".join(tables[1]) + blob


# User guide


def _inline(text: str) -> str:
	text = html.escape(text, quote=False)
	text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
	text = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", text)
	return re.sub(r"\[([^\]]+)\]\((https://[^)\s]+)\)", r'<a href="\2">\1</a>', text)


def render_guide(markdown: str, language: str) -> str:
	"""Convert the guide to HTML with headings, lists, landmarks and a table of contents."""
	body: list[str] = []
	contents: list[str] = []
	title = "WinMate"
	open_list = ""
	paragraph: list[str] = []

	def flush() -> None:
		if paragraph:
			body.append(f"<p>{_inline(' '.join(paragraph))}</p>")
			paragraph.clear()

	def switch(kind: str) -> None:
		nonlocal open_list
		if kind != open_list:
			if open_list:
				body.append(f"</{open_list}>")
			if kind:
				body.append(f"<{kind}>")
			open_list = kind

	for line in markdown.splitlines():
		heading = re.match(r"^(#{1,4}) (.+)$", line)
		item = re.match(r"^(-|\d+\.) (.+)$", line)
		if heading:
			flush()
			switch("")
			level, text = len(heading[1]), heading[2]
			if level == 1:
				title = text
				continue
			anchor = f"s{len(contents) + 1}"
			if level == 2:
				contents.append(f'<li><a href="#{anchor}">{_inline(text)}</a></li>')
				body.append(f'<h2 id="{anchor}">{_inline(text)}</h2>')
			else:
				body.append(f"<h{level}>{_inline(text)}</h{level}>")
		elif item:
			flush()
			switch("ul" if item[1] == "-" else "ol")
			body.append(f"<li>{_inline(item[2])}</li>")
		elif line.strip():
			switch("")
			paragraph.append(line.strip())
		else:
			flush()
	flush()
	switch("")
	label = CONTENTS[language]
	style = (
		":root{color-scheme:light dark}body{font:1.1rem/1.6 'Segoe UI',sans-serif;max-width:46rem;margin:2rem auto;"
		"padding:0 1rem}code{font-family:Consolas,monospace}a:focus{outline:3px solid}"
	)
	return (
		f'<!DOCTYPE html>\n<html lang="{language}">\n<head>\n<meta charset="utf-8">\n'
		f'<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>{html.escape(title)}</title>\n'
		f"<style>{style}</style>\n</head>\n<body>\n<header><h1>{html.escape(title)}</h1></header>\n"
		f'<nav aria-label="{label}"><h2>{label}</h2><ul>\n'
		+ "\n".join(contents)
		+ "\n</ul></nav>\n<main>\n"
		+ "\n".join(body)
		+ "\n</main>\n</body>\n</html>\n"
	)


# Package


def collect() -> dict[str, bytes]:
	"""Return the contents of the package: checked, translated and rendered."""
	manifest = read_manifest(ADDON / "manifest.ini")
	strings = interface_strings()
	files: dict[str, bytes] = {}
	problems: list[str] = []
	for path in sorted(ADDON.rglob("*")):
		if path.is_symlink():
			raise BuildError(f"Links are not allowed: {path}")
		if not path.is_file() or path.suffix in SKIP_SUFFIXES or "__pycache__" in path.parts:
			continue
		if path.suffix == ".py":
			compile(path.read_bytes(), str(path), "exec")
		files[path.relative_to(ADDON).as_posix()] = path.read_bytes()
	files["LICENSE.txt"] = (ROOT / "LICENSE").read_bytes()
	for language in LANGUAGES:
		folder = LOCALE / language
		entries = read_po(folder / "LC_MESSAGES" / "nvda.po")
		problems += check_translation(entries, strings, language)
		files[f"locale/{language}/LC_MESSAGES/nvda.mo"] = compile_mo(entries)
	for language in ("en", *LANGUAGES):
		text = (DOC / language / "readme.md").read_text(encoding="utf-8")
		if manifest["version"] not in text:
			problems.append(f"{language}: the guide does not mention version {manifest['version']}")
		files[f"doc/{language}/{manifest['docFileName']}"] = render_guide(text, language).encode()
	if problems:
		raise BuildError("\n".join(problems))
	return files


def build(folder: Path) -> Path:
	manifest = read_manifest(ADDON / "manifest.ini")
	files = collect()
	folder.mkdir(parents=True, exist_ok=True)
	target = folder / f"{manifest['name']}-{manifest['version']}.nvda-addon"
	with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
		for name in sorted(files):
			# A fixed date makes the package reproducible: the same source gives the same checksum.
			info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
			info.compress_type = zipfile.ZIP_DEFLATED
			info.external_attr = 0o644 << 16
			archive.writestr(info, files[name])
	digest = hashlib.sha256(target.read_bytes()).hexdigest()
	target.with_name(target.name + ".sha256").write_text(f"{digest}  {target.name}\n", encoding="ascii", newline="\n")
	return target


def main() -> int:
	parser = argparse.ArgumentParser(description="Build the WinMate add-on for NVDA.")
	parser.add_argument("--output", type=Path, default=ROOT / "dist")
	parser.add_argument("--strings", action="store_true", help="list the strings that the translations lack")
	options = parser.parse_args()
	if hasattr(sys.stdout, "reconfigure"):
		sys.stdout.reconfigure(encoding="utf-8")
	try:
		if options.strings:
			strings = interface_strings()
			for language in LANGUAGES:
				path = LOCALE / language / "LC_MESSAGES" / "nvda.po"
				entries = read_po(path) if path.is_file() else {}
				print("\n".join(check_translation(entries, strings, language)) or f"{language}: complete")
			return 0
		target = build(options.output)
	except BuildError as exc:
		print(exc, file=sys.stderr)
		return 1
	print(f"{target}\nSHA-256: {hashlib.sha256(target.read_bytes()).hexdigest()}")
	return 0


if __name__ == "__main__":
	sys.exit(main())
