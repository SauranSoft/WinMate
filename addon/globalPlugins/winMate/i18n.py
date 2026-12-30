"""Translation entry point: NVDA's add-on catalogue at runtime, plain English elsewhere."""

from __future__ import annotations

from collections.abc import Callable

try:
	import addonHandler

	addonHandler.initTranslation()
	translate: Callable[[str], str] = globals()["_"]
except Exception:  # Outside NVDA (tests, build tools) or without a catalogue.

	def translate(message: str) -> str:
		return message


def _(message: str) -> str:
	"""Translate ``message`` into the NVDA interface language."""
	return translate(message)
