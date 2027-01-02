"""A 500 means this service broke. A refusal by the database or a cluster is told as the refusal it is.

Two people saving the same name, a number no column can hold, a NUL in a search box, a row removed
while it was being changed, an LXD answer no route mapped: each was "internal error" with a reference.
"""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pylxd.exceptions import LXDAPIException, NotFound
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm.exc import StaleDataError
from starlette.requests import ClientDisconnect


class Driver(Exception):
    def __init__(self, state, text="Key (email)=(someone@example.test) already exists."):
        super().__init__(text)
        self.sqlstate = state


def _db(state, text="Key (email)=(someone@example.test) already exists.", kind=DBAPIError):
    return kind("INSERT INTO secrets_table VALUES ($1)", {"x": "someone@example.test"}, Driver(state, text))


def _lxd(status, text, kind=LXDAPIException):
    return kind(SimpleNamespace(status_code=status, json=lambda: {"error": text, "error_code": status}, text=text))


REFUSED = {
    "unique": (lambda: _db("23505", kind=IntegrityError), 409),
    "foreign-key": (lambda: _db("23503", kind=IntegrityError), 409),
    "too-long": (lambda: _db("22001", "value too long for type character varying(7)"), 422),
    "too-large": (lambda: _db("22003", "integer out of range"), 422),
    "nul": (lambda: _db("22021", 'invalid byte sequence for encoding "UTF8": 0x00'), 422),
    "int32": (lambda: _db("22000", "invalid input for query argument $1: 99999999999 (value out of int32 range)"), 422),
    "stale": (lambda: StaleDataError("UPDATE statement on table 'secrets_table' expected to update 1 row(s)"), 409),
    "lxd-404": (lambda: _lxd(404, "Instance not found", NotFound), 404),
    "lxd-exists": (lambda: _lxd(409, "Instance already exists"), 409),
    "lxd-in-use": (lambda: _lxd(400, "Network is in use"), 409),
    "lxd-400": (lambda: _lxd(400, "Invalid devices"), 400),
    # The cluster's own fault is not the caller's mistake, and it may pass by itself.
    "lxd-500": (lambda: _lxd(500, "database is locked"), 502),
    "lxd-bare-500": (lambda: _lxd(500, "Internal Server Error"), 502),
    "lxd-503": (lambda: _lxd(503, "LXD daemon is shutting down"), 503),
    "lxd-500-named": (lambda: _lxd(500, "Instance not found"), 404),
    "lxd-403": (lambda: _lxd(403, "not authorized"), 502),
}
FAULTS = {
    "bug": lambda: ValueError("a bug"),
    "missing-value": lambda: _db("23502", 'null value in column "name"', IntegrityError),
    "check": lambda: _db("23514", kind=IntegrityError),
    "bad-sql": lambda: _db("42703", 'column "nope" does not exist'),
    "wrong-type": lambda: _db("22000", "invalid input for query argument $1: 'a' (an integer is required)"),
    "deadlock": lambda: _db("40P01", "deadlock detected"),
}


@pytest.fixture(scope="module")
def client():
    from app.main import create_app

    app = create_app()
    makers = {**{key: made[0] for key, made in REFUSED.items()}, **FAULTS, "left": ClientDisconnect}

    @app.api_route("/__qa_wrapped/{name}", methods=["GET", "POST"])
    async def wrapped(name: str):
        try:
            raise makers[name]()
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    @app.api_route("/__qa_bare/{name}", methods=["GET", "POST"])
    async def bare(name: str):
        raise makers[name]()

    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("path", ["__qa_wrapped", "__qa_bare"])
@pytest.mark.parametrize("name", REFUSED)
def test_a_refusal_is_answered_as_one(client, path, name) -> None:
    answer = client.post(f"/{path}/{name}")
    assert answer.status_code == REFUSED[name][1], answer.text
    assert isinstance(answer.json()["detail"], str) and answer.json()["detail"]
    for leak in ("someone@example.test", "secrets_table", "varying", "$1", "Resource ''"):
        assert leak not in answer.text


@pytest.mark.parametrize("status, text, said", [
    (500, "no space left on device", "There is not enough storage space. Ask your provider to add some."),
    (500, "open /var/lib/lxd/x: weird", "The cluster could not do this. Ask your provider for the cause."),
    (403, "Project restrictions forbid it", "The cluster could not do this. Ask your provider for the cause."),
])
def test_a_tenant_reads_what_it_can_act_on(monkeypatch, status, text, said) -> None:
    from app.core import tenant_errors
    from app.core.refusals import refusal_behind

    monkeypatch.setattr(tenant_errors, "caller_tier", lambda: "tenant")
    answer = refusal_behind(_lxd(status, text))
    assert answer.status_code == 502 and answer.detail == said


def test_only_a_bare_refusal_points_at_the_certificate() -> None:
    from app.core.refusals import refusal_behind

    assert "certificate may be restricted" in refusal_behind(_lxd(403, "not authorized")).detail
    told = refusal_behind(_lxd(403, "The default project cannot be renamed")).detail
    assert "The default project cannot be renamed" in told and "certificate" not in told


def test_a_name_that_is_taken_is_told_apart_from_a_resource_in_use(client) -> None:
    taken, in_use = (client.post(f"/__qa_bare/{name}").json()["detail"] for name in ("lxd-exists", "lxd-in-use"))
    assert taken == "The cluster already has a resource with this name."
    assert "already has" not in in_use


@pytest.mark.parametrize("path", ["__qa_wrapped", "__qa_bare"])
@pytest.mark.parametrize("name", FAULTS)
def test_a_fault_of_this_service_stays_a_500(client, path, name) -> None:
    answer = client.post(f"/{path}/{name}")
    assert answer.status_code == 500
    assert "someone@example.test" not in answer.text and "nope" not in answer.text


def test_a_bare_fault_keeps_its_traceback_in_the_log(client, caplog) -> None:
    from app.services.lxd_cert_manager import LXDCertManagerError

    client.app.add_api_route("/__qa_manager", _raise(LXDCertManagerError("Could not read the record: 'cert'")))
    with caplog.at_level("INFO"):
        assert client.get("/__qa_manager").status_code == 500
    faults = [record for record in caplog.records if record.levelname == "ERROR" and record.exc_info]
    assert any("LXDCertManagerError" in str(record.exc_info[0]) for record in faults)


def _raise(exc):
    async def route():
        raise exc

    return route


def test_a_client_that_left_is_not_a_fault(client, caplog) -> None:
    with caplog.at_level("INFO"):
        assert client.post("/__qa_bare/left").status_code == 499
    assert not [record for record in caplog.records if record.levelname == "ERROR"]
