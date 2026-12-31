"""The model store: versioned scorer files plus the ``models`` table (plan Section 5).

A scorer is a file written by ``RiskScorer.save``. Registering it records its
version, path and training data in PostgreSQL and marks it as the current
version, which the daily scripts load when no file is named.
"""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from shifting_hulls.scorer import RiskScorer


def register_model(conn: psycopg.Connection, scorer: RiskScorer, path: str | Path) -> None:
    """Store ``scorer``'s version and make it the current one."""
    with conn.transaction():
        conn.execute("UPDATE models SET is_current = false WHERE is_current")
        conn.execute(
            "INSERT INTO models (version, path, info, is_current) VALUES (%s, %s, %s, true) "
            "ON CONFLICT (version) DO UPDATE SET path = EXCLUDED.path, is_current = true",
            (scorer.info.version, str(Path(path).resolve()), Jsonb(asdict(scorer.info))),
        )


def open_scorer(conn: psycopg.Connection, path: str | Path | None = None) -> RiskScorer:
    """Load the scorer at ``path`` and register it, or load the current version.

    Raises ``LookupError`` when no path is given and no version is registered.
    """
    if path is not None:
        scorer = RiskScorer.load(path)
        register_model(conn, scorer, path)
        return scorer
    row = conn.execute("SELECT path FROM models WHERE is_current").fetchone()
    if row is None:
        raise LookupError("no scorer is registered; pass --model with a scorer file")
    return RiskScorer.load(row[0])
