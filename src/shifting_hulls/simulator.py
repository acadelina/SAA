"""Publishes Simulator v1 output to Redis Streams, and the CLI entry point.

Generates a seeded fleet (``simulator_fleet``), the fleet's warm-start
identity history (``simulator_history``) and, for each requested day, its AIS
stream (``simulator_ais``), then publishes every message to the ``ais`` Redis
stream using the envelope the ingestion consumer expects: one field named
``data`` holding the JSON-encoded message (see
``shifting_hulls.consumer.parse_fields``). The history batch is published
first, dated before day 0, so every hull has an identity history to rank on
from the first day.

This closes the AIS half of "simulator reaches the database" (Week 2's
done-when in the Milestone 2 plan): run this, then run the consumer
(``python -m shifting_hulls.consumer``), and simulated AIS rows land in
``clean_ais``. This command runs the fleet without inspections. The rules
that react to a plan (catches, replacement, cooldown) are in
``simulator_world``, and the daily loop that publishes all three streams,
inspection results and compliance events included, is
``simulator_loop.run_streams`` (run it with ``scripts/pipeline/run_loop.py``).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
from collections.abc import Iterable, Iterator, Mapping
from typing import Any, Protocol, cast

import redis

from shifting_hulls.simulator_ais import generate_day
from shifting_hulls.simulator_config import SimulatorConfig, load_config
from shifting_hulls.simulator_fleet import Fleet, generate_fleet
from shifting_hulls.simulator_history import generate_history

logger = logging.getLogger(__name__)

DEFAULT_STREAM = "ais"

#: The pseudo-day under which warm-start history is published. Its messages
#: are dated before ``EPOCH``, so this only labels the batch for logging.
HISTORY_DAY = -1


class StreamPublisher(Protocol):
    """The one Redis operation this module needs, so tests can fake it."""

    def xadd(self, name: str, fields: Mapping[str, str]) -> object: ...


class RedisStreamPublisher:
    """Adapts a real ``redis.Redis`` client to :class:`StreamPublisher`.

    redis-py's stubs type ``xadd`` far more broadly than this module needs
    (it accepts bytes, numbers and an awaitable return, to cover the async
    client too). This narrows it at the one call site instead of widening
    the protocol everyone else types against.
    """

    def __init__(self, url: str) -> None:
        self._client: redis.Redis = redis.Redis.from_url(url, decode_responses=True)

    def xadd(self, name: str, fields: Mapping[str, str]) -> object:
        return self._client.xadd(name, cast("Any", dict(fields)))

    def close(self) -> None:
        self._client.close()


def publish_messages(
    client: StreamPublisher, stream: str, messages: Iterable[Mapping[str, Any]]
) -> int:
    """XADD every message to ``stream`` under the consumer's envelope. Returns the count."""
    count = 0
    for message in messages:
        client.xadd(stream, {"data": json.dumps(message)})
        count += 1
    return count


def simulate_days(
    seed: int, config: SimulatorConfig, days: int, *, include_history: bool = True
) -> Iterator[tuple[int, list[dict[str, object]]]]:
    """Build a fleet for ``seed`` and yield each day's AIS messages, 0 to days-1.

    With ``include_history`` (the default), a first batch is yielded under
    ``HISTORY_DAY`` (-1): the warm-start records for the fleet, dated before
    day 0. Publishing those before day 0 is what gives every hull an identity
    history to rank on from the start of the run, so leaving them out makes
    the churn baseline degenerate for the first days (see
    ``simulator_history``).

    One :class:`Fleet` is built and advanced in memory for the whole call, so
    MMSI churn and motion carry over between days. Days are always generated
    from day 0, in order; there is no way yet to resume a fleet that a
    previous process already advanced (see ``simulator_fleet`` and
    ``simulator_ais``).
    """
    fleet: Fleet = generate_fleet(seed, config)
    if include_history:
        yield HISTORY_DAY, generate_history(fleet, config)
    for day in range(days):
        yield day, generate_day(fleet, day, config)


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, required=True, help="run seed")
    parser.add_argument("--days", type=int, default=1, help="number of simulated days")
    parser.add_argument(
        "--config", default=None, help="path to a simulator YAML config"
    )
    parser.add_argument(
        "--no-history",
        action="store_true",
        help="skip the warm-start identity history published before day 0",
    )
    parser.add_argument(
        "--redis-url",
        default=os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0"),
    )
    parser.add_argument("--stream", default=DEFAULT_STREAM)
    args = parser.parse_args()

    config = load_config(args.config)
    client = RedisStreamPublisher(args.redis_url)
    try:
        total = 0
        batches = simulate_days(
            args.seed, config, args.days, include_history=not args.no_history
        )
        for day, messages in batches:
            published = publish_messages(client, args.stream, messages)
            total += published
            if day == HISTORY_DAY:
                logger.info("warm start: published %d history messages", published)
            else:
                logger.info("day %d: published %d AIS messages", day, published)
        logger.info(
            "done: seed %d, %d day(s), %d AIS messages", args.seed, args.days, total
        )
    finally:
        client.close()


if __name__ == "__main__":
    main()
