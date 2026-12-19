"""Async task ownership helpers."""

from __future__ import annotations

import asyncio


async def async_join_tasks(*tasks: asyncio.Task[object]) -> None:
    """Wait for all tasks, cancelling siblings before propagating a failure."""
    try:
        await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
