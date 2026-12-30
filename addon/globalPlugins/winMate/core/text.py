"""Small formatting helpers."""

from __future__ import annotations

from ..i18n import _


def format_size(size: int) -> str:
	"""Format a byte count for speech."""
	if size < 1024**2:
		return _("{value} KB").format(value=round(max(0, size) / 1024))
	if size < 1024**3:
		return _("{value} MB").format(value=round(size / 1024**2))
	return _("{value} GB").format(value=f"{size / 1024**3:.1f}")
