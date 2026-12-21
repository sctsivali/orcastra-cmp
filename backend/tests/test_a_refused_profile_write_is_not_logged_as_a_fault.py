"""A profile write the cluster or the route refuses is logged at WARNING; only a fault is ERROR.

The operator already gets the refusal as a 409 or 412 with a sentence. Logged at ERROR (with a
traceback on delete) it read as a server fault on every in-use delete and every stale save, and
buried the real ones.
"""

import logging

from pylxd import exceptions as pylxd_exceptions

from tests._profile_daemon import PROFILE, Daemon, Response, app

ROUTER = "app.routers.profiles"


def _router_records(caplog, level):
    return [r for r in caplog.records if r.name == ROUTER and r.levelno == level]


def test_deleting_a_profile_in_use_is_a_warning(monkeypatch, caplog) -> None:
    daemon = Daemon(profile=dict(PROFILE, used_by=["/1.0/instances/web1"]))
    tc, _ = app(monkeypatch, daemon)

    r = tc.delete("/profiles/web?host=nuc1")

    assert r.status_code == 409, r.text
    assert _router_records(caplog, logging.ERROR) == []
    warnings = _router_records(caplog, logging.WARNING)
    assert warnings and all(r.exc_info is None for r in warnings)


def test_a_stale_save_is_a_warning(monkeypatch, caplog) -> None:
    def stale():
        raise pylxd_exceptions.LXDAPIException(
            Response({"type": "error", "error": "ETag doesn't match: a vs b", "error_code": 412}, 412))
    tc, _ = app(monkeypatch, Daemon(put_answer=stale))

    r = tc.put("/profiles/web?host=nuc1", json={"description": "after"}, headers={"If-Match": '"abc"'})

    assert r.status_code == 412, r.text
    assert _router_records(caplog, logging.ERROR) == []
    assert _router_records(caplog, logging.WARNING)


def test_a_save_the_fresh_read_contradicts_is_a_warning(monkeypatch, caplog) -> None:
    tc, _ = app(monkeypatch, Daemon())

    r = tc.put("/profiles/web?host=nuc1", json={"description": "after"}, headers={"If-Match": "old"})

    assert r.status_code == 412, r.text
    assert _router_records(caplog, logging.ERROR) == []
    assert _router_records(caplog, logging.WARNING)


def test_a_create_the_daemon_refuses_is_a_warning(monkeypatch, caplog) -> None:
    def exists():
        raise pylxd_exceptions.LXDAPIException(
            Response({"type": "error", "error": "Profile \"web\" already exists", "error_code": 409}, 409))
    tc, _ = app(monkeypatch, Daemon(post_answer=exists))

    r = tc.post("/profiles?host=nuc1", json={"name": "web", "config": {}, "devices": {}})

    assert r.status_code == 409, r.text
    assert _router_records(caplog, logging.ERROR) == []
    assert _router_records(caplog, logging.WARNING)


def test_a_fault_in_the_route_is_still_an_error_with_its_traceback(monkeypatch, caplog) -> None:
    def broken():
        raise RuntimeError("unexpected")
    tc, _ = app(monkeypatch, Daemon(delete_answer=broken))

    r = tc.delete("/profiles/web?host=nuc1")

    assert r.status_code == 500, r.text
    errors = _router_records(caplog, logging.ERROR)
    assert errors and errors[0].exc_info is not None
