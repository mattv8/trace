"""Parts of a calculation side by side."""

import threading
import time

import pytest

from tracecad.fields.crew import crew, side_by_side


def _most_at_once(threads, spare_bytes, part_bytes):
    running, most, lock = 0, 0, threading.Lock()

    def work(item):
        nonlocal running, most
        with lock:
            running += 1
            most = max(most, running)
        time.sleep(0.01)
        with lock:
            running -= 1
        return item

    with crew(threads, spare_bytes):
        assert list(side_by_side(work, range(20), part_bytes)) == list(range(20))
    return most


@pytest.mark.parametrize("threads, spare_bytes, part_bytes, most", [(4, 0, 0, 4), (4, 100, 10, 4), (4, 100, 40, 2), (4, 100, 1000, 1), (1, 100, 0, 1)])
def test_parts_share_the_threads_and_the_memory(threads, spare_bytes, part_bytes, most):
    assert _most_at_once(threads, spare_bytes, part_bytes) == most


def test_results_that_nobody_took_yet_count_as_held():
    begun = []
    with crew(2, 100):
        results = side_by_side(lambda item: begun.append(item) or item, range(10), 50)
        assert next(results) == 0
        time.sleep(0.05)
        assert begun == [0, 1]


def test_a_part_that_fails_ends_the_others():
    begun = []

    def work(item):
        begun.append(item)
        raise ValueError(f"part {item}")

    with crew(2, 0), pytest.raises(ValueError, match="part 0"):
        list(side_by_side(work, range(100)))
    assert len(begun) < 5


def test_parts_of_parts_run_on_their_own_thread():
    def name(_item):
        return threading.current_thread().name

    with crew(3, 0):
        found = list(side_by_side(lambda item: (name(item), set(side_by_side(name, range(3)))), range(3)))
    assert all(inner == {outer} for outer, inner in found)
