"""Dedicated positional CLI facade over the shared overnight protection engine.

No broker orders, no extra account, and no strategy-specific copy of the monitor.
"""
from __future__ import annotations

import sys

from .swing_protection import once as _shared_once, health as _shared_health
from .swing_protection import main as _shared_main


def once(root, **kwargs):
    """Monitor only the isolated Clenow positional paper portfolio."""
    return _shared_once(root, strategy="positional", **kwargs)


def health(root, **kwargs):
    return _shared_health(root, strategy="positional", **kwargs)


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments:
        arguments = ["once"]
    return _shared_main([arguments[0], "--strategy", "positional", *arguments[1:]])


if __name__ == "__main__":
    raise SystemExit(main())
