"""A full garbage collection goes through what the current file made, not through the whole suite.

Every test shares one process. With all of them loaded such a collection takes long enough to fail
whichever test measures time while it runs.
"""

import gc
import weakref


class _Node:
    pass


def _dropped_cycle() -> "weakref.ref[_Node]":
    node = _Node()
    node.itself = node
    return weakref.ref(node)


DROPPED_WHILE_LOADING = _dropped_cycle()
KEPT_WHILE_LOADING = [_Node()]


def test_what_was_there_before_this_file_is_left_out() -> None:
    assert not any(found is KEPT_WHILE_LOADING for found in gc.get_objects())
    assert gc.get_freeze_count() > 10 * len(gc.get_objects())


def test_garbage_from_before_is_freed_first() -> None:
    """Frozen garbage would stay in memory until the process ends."""
    assert DROPPED_WHILE_LOADING() is None


def test_garbage_a_test_makes_is_still_found() -> None:
    dropped = _dropped_cycle()
    gc.collect()
    assert dropped() is None
