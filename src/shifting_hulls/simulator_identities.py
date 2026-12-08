"""Random identity fields for Simulator v1 hulls.

Shared by fleet generation (``simulator_fleet``) and in-stream MMSI churn
(``simulator_ais``), since both need to mint a new identifier that does not
collide with one already in use.
"""

from __future__ import annotations

import random

#: Plausible MIDs (maritime identification digits), the first three digits of
#: a real MMSI that encode the flag state. Any nine-digit string also
#: satisfies the AisMessage schema; these are used only so generated MMSIs
#: look like real ones.
MID_PREFIXES = ("273", "230", "244", "219", "338", "412", "636", "416", "548")

FLAGS = ("RU", "PA", "LR", "MH", "CM", "KM", "TG", "GA", "PW", "TZ")

NAME_SYLLABLES = (
    "SUN",
    "STAR",
    "OCEAN",
    "PEARL",
    "ATLAS",
    "DELTA",
    "NORD",
    "VEGA",
    "ORION",
    "TIDE",
)

_DIGITS = "0123456789"
_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def random_mmsi(rng: random.Random, used: set[str]) -> str:
    """Mint a fresh nine-digit MMSI not already in ``used``, and reserve it."""
    while True:
        candidate = rng.choice(MID_PREFIXES) + "".join(rng.choices(_DIGITS, k=6))
        if candidate not in used:
            used.add(candidate)
            return candidate


def random_imo(rng: random.Random, used: set[str]) -> str:
    """Mint a fresh seven-digit IMO with a correct check digit, and reserve it."""
    while True:
        first = rng.randint(1, 9)
        rest = [rng.randint(0, 9) for _ in range(5)]
        digits = [first, *rest]
        check = (
            sum(
                digit * weight
                for digit, weight in zip(digits, (7, 6, 5, 4, 3, 2), strict=True)
            )
            % 10
        )
        candidate = "".join(str(digit) for digit in digits) + str(check)
        if candidate in used:
            continue
        used.add(candidate)
        return candidate


def random_name(rng: random.Random) -> str:
    return f"{rng.choice(NAME_SYLLABLES)} {rng.choice(NAME_SYLLABLES)}{rng.randint(1, 99)}"


def random_call_sign(rng: random.Random) -> str:
    return rng.choice(_LETTERS) + "".join(rng.choices(_DIGITS, k=4))


def random_flag(rng: random.Random) -> str:
    return rng.choice(FLAGS)
