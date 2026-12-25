"""Independent parts of a calculation side by side.

Every part runs on one thread and always covers the same work, so the numbers do not depend on how many threads there are. Even
a transform would round differently if several threads shared it. The matrix library has to run on one thread for the same reason,
which only the environment of the process can tell it, before it is loaded.
"""

from collections import deque
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class _Crew:
    pool: Executor
    threads: int
    spare_bytes: float


# Threads of the pool start without it: what a part calls runs on the part's own thread.
_crew: ContextVar[_Crew | None] = ContextVar("crew", default=None)


@contextmanager
def crew(threads: int, spare_bytes: float) -> Iterator[None]:
    """Lets `side_by_side` use this many threads within the block, and about this many bytes for what the parts hold at once."""
    if threads < 2:
        yield
        return
    with ThreadPoolExecutor(threads) as pool:
        token = _crew.set(_Crew(pool, threads, spare_bytes))
        try:
            yield
        finally:
            _crew.reset(token)
            pool.shutdown(cancel_futures=True)


def side_by_side[Item, Result](work: Callable[[Item], Result], items: Iterable[Item], part_bytes: float = 0) -> Iterator[Result]:
    """The results in the order of the items. `part_bytes` is what one part holds until its result is taken, where that is much."""
    own = _crew.get()
    if own is None:
        return map(work, items)
    at_once = own.threads
    if part_bytes * at_once > own.spare_bytes:
        at_once = max(1, int(own.spare_bytes // part_bytes))
    return _in_order(own.pool, work, items, at_once)


def _in_order[Item, Result](pool: Executor, work: Callable[[Item], Result], items: Iterable[Item], at_once: int) -> Iterator[Result]:
    begun: deque[Future[Result]] = deque()
    try:
        for item in items:
            if len(begun) >= at_once:
                yield begun.popleft().result()
            begun.append(pool.submit(work, item))
        while begun:
            yield begun.popleft().result()
    finally:
        for part in begun:
            part.cancel()
