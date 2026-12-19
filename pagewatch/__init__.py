"""pagewatch: catch API pagination cursors your code never followed."""
from .core import Cursor, Ledger, UnconsumedCursorError, allow_partial, watch
from .hooks import install, uninstall

__version__ = "0.1.0"

__all__ = [
    "Cursor",
    "Ledger",
    "UnconsumedCursorError",
    "allow_partial",
    "install",
    "uninstall",
    "watch",
]
