"""Suite-wide pytest options."""

from __future__ import annotations

import os
import zlib

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--update-golden",
        action="store_true",
        default=False,
        help=(
            "Write the behavioural sweep's golden files (tests/golden/) from what the "
            "engine does now instead of comparing against them; `mise run golden:update`."
        ),
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """`SWEEP_SHARD=<i>/<n>` keeps the i-th of n parts of the collected tests (nightly.yml)."""
    shard = os.environ.get("SWEEP_SHARD")
    if not shard:
        return
    index, count = map(int, shard.split("/"))
    kept, dropped = [], []
    for item in items:
        (kept if zlib.crc32(item.nodeid.encode()) % count == index else dropped).append(item)
    config.hook.pytest_deselected(items=dropped)
    items[:] = kept
