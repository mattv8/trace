"""Independent parts of a calculation side by side.

Every part runs on one thread and always covers the same work, so the numbers do not depend on how many threads there are. Even
a transform would round differently if several threads shared it.
"""

from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Executor, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar

# Threads of the pool start without it: what a part calls runs on the part's own thread.
_pool: ContextVar[Executor | None] = ContextVar("pool", default=None)


@contextmanager
def crew(threads: int) -> Iterator[None]:
    """Lets `side_by_side` use this many threads within the block."""
    if threads < 2:
        yield
        return
    with ThreadPoolExecutor(threads) as pool:
        token = _pool.set(pool)
        try:
            yield
        finally:
            _pool.reset(token)
            pool.shutdown(cancel_futures=True)


def side_by_side[Item, Result](work: Callable[[Item], Result], items: Iterable[Item]) -> Iterator[Result]:
    """The results in the order of the items. All items start at once where there are threads for them."""
    pool = _pool.get()
    return pool.map(work, items) if pool else map(work, items)
