"""Deterministic, read-only, Full-mode NSE subscription rotation.

The 2,000-key Upstox V3 Full limit is simultaneous; it is NOT a promise
that 5,000 equities are observable at the same instant. Held positions and
pending protective exits are pinned in every page.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Mapping, Sequence

from .core import DataError

FULL_CAPACITY = 2000
MAX_MASTER = 20000


@dataclass(frozen=True)
class RotationPages:
    """A fair set of Full-only pages; every instrument occurs at least once."""
    pages: tuple[tuple[str, ...], ...]
    pinned: tuple[str, ...]
    universe_size: int
    capacity: int

    @property
    def nonpinned_page_size(self):
        return self.capacity - len(self.pinned)


def make_pages(master: Mapping[str, str], pinned: Sequence[str] = (),
               *, capacity: int = FULL_CAPACITY) -> RotationPages:
    """Partition whole official NSE EQ master with protected pins in every slice.

    No silently excluded ticker. A master larger than the validated capacity
    has more pages, not less market-data coverage over a complete rotation.
    """
    if (type(capacity) is not int or not 1 <= capacity <= FULL_CAPACITY or
            not isinstance(master, dict) or not master or len(master) > MAX_MASTER):
        raise DataError("invalid Full-only rotation configuration")
    seen_keys = set()
    for ticker, isin in master.items():
        if (not isinstance(ticker, str) or not isinstance(isin, str) or
                not ticker.endswith(".NS") or
                not re.fullmatch(r"[A-Z0-9_&.-]+[.]NS", ticker) or
                not re.fullmatch(r"IN[A-Z0-9]{10}", isin) or
                isin in seen_keys):
            raise DataError("NSE EQ master has an invalid or repeated instrument")
        seen_keys.add(isin)
    fixed = tuple(dict.fromkeys(pinned))
    if any(not isinstance(s, str) or s not in master for s in fixed):
        raise DataError("a protected stock has no verified instrument in the NSE master")
    if len(fixed) >= capacity:
        raise DataError("insufficient Full slots after pinning protected positions")
    free = capacity - len(fixed)
    remaining = [s for s in master if s not in fixed]
    windows = [tuple(fixed + tuple(remaining[k:k + free]))
               for k in range(0, len(remaining), free)]
    if not windows:
        windows = [fixed]
    if any(len(p) > capacity for p in windows):
        raise AssertionError("over-capacity Full-mode subscription page")
    if set().union(*(set(page) for page in windows)) != set(master):
        raise AssertionError("rotation does not cover the complete NSE master")
    return RotationPages(tuple(windows), fixed, len(master), capacity)


def transition(old: Sequence[str], new: Sequence[str], master: Mapping[str, str]):
    """Return safe unsub-first / subscribe-second wire identities."""
    earlier = set(old)
    next_set = set(new)
    remove = tuple("NSE_EQ|" + master[s] for s in old if s not in next_set)
    add = tuple("NSE_EQ|" + master[s] for s in new if s not in earlier)
    return remove, add
