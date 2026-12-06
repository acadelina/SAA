"""Deterministic per-entity random generators for the simulator.

``random.Random`` only accepts ``None``, ``int``, ``float``, ``str``, ``bytes``
or ``bytearray`` as a seed, and Python's built-in ``hash()`` is salted per
process (``PYTHONHASHSEED``). Neither can be used to derive one independent
stream per ``(run seed, day, hull)`` and get the same stream back on every run.
This hashes the parts with SHA-256 instead, so the derived generator depends
only on the parts given, never on process state.
"""

from __future__ import annotations

import hashlib
import random


def derive_rng(*parts: object) -> random.Random:
    """Return a ``random.Random`` seeded deterministically from parts."""
    key = "|".join(str(part) for part in parts).encode()
    digest = hashlib.sha256(key).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))
