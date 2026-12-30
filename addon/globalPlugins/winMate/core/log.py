"""Logger that writes to the NVDA log when NVDA is running."""

from __future__ import annotations

import logging

try:
	from logHandler import log
except ImportError:
	log = logging.getLogger("winMate")

__all__ = ["log"]
