"""Helpers for tests that run the provider against a mocked server."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any
from unittest.mock import MagicMock


def use_real_create_task(mass: MagicMock) -> None:
    """
    Make a mocked server's create_task actually run the task.

    Server helpers like ``use_cache`` do their work through ``mass.create_task``, which on a
    plain ``MagicMock`` would never run. Like the real server, a ``task_id`` that's already
    running returns the existing task, so callers at the same time share it.

    :param mass: The mocked server.
    """
    running: dict[str, asyncio.Task[Any]] = {}

    def _create_task(
        target: Callable[..., Coroutine[Any, Any, Any]] | Awaitable[Any],
        *args: Any,
        task_id: str | None = None,
        **kwargs: Any,
    ) -> asyncio.Task[Any]:
        if task_id is not None and (existing := running.get(task_id)) and not existing.done():
            if inspect.iscoroutine(target):
                target.close()
            return existing
        if callable(target):
            options = {"task_name", "abort_existing", "eager_start", "log_exceptions"}
            target = target(*args, **{k: v for k, v in kwargs.items() if k not in options})
        task = asyncio.ensure_future(target)
        if task_id is not None:
            running[task_id] = task
            task.add_done_callback(lambda _: running.pop(task_id, None))
        return task

    mass.create_task.side_effect = _create_task
