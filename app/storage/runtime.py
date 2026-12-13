import asyncio
import selectors
import sys
from collections.abc import Callable, Coroutine
from typing import TypeVar

_T = TypeVar("_T")


def get_compatible_loop_factory() -> Callable[[], asyncio.AbstractEventLoop] | None:
    """Return an event loop factory compatible with async psycopg on Windows."""
    if sys.platform == "win32":
        return lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())
    return None


def run_async(coro: Coroutine[object, object, _T]) -> _T:
    """Run an async coroutine using a psycopg-compatible event loop on all platforms."""
    return asyncio.run(coro, loop_factory=get_compatible_loop_factory())
