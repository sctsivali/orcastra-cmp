"""A database error reaches the log without the values that caused it.

Postgres repeats the offending key or the whole failing row in DETAIL, quotes the input of a data
error, and asyncpg names the argument it could not encode. Those values are emails, addresses and
key ids, and the backend log is shipped to OpenSearch. The error class, the constraint and the SQL
stay, because they are what an operator needs; the values do not.

The message shapes below are copied from asyncpg 0.31 / SQLAlchemy 2.0 against Postgres 17.
"""

import ast
import io
import json
import logging
import pathlib

import pytest

from app.core.error_sanitizer import redact_database_values
from app.core.logging_config import (
    DatabaseValueFilter,
    StructuredJsonFormatter,
    install_query_secret_filter,
    setup_logging,
)

EMAIL = "canary-person@example.org"
ADDRESS = "198.51.100.23"

UNIQUE = (
    "(sqlalchemy.dialects.postgresql.asyncpg.IntegrityError) <class "
    "'asyncpg.exceptions.UniqueViolationError'>: duplicate key value violates unique constraint "
    f"\"t_email_key\"\nDETAIL:  Key (email)=({EMAIL}) already exists.\n"
    "[SQL: insert into t values ($1, 1)]\n"
    "[SQL parameters hidden due to hide_parameters=True]\n"
    "(Background on this error at: https://sqlalche.me/e/20/gkpj)"
)
CHECK = (
    "(sqlalchemy.dialects.postgresql.asyncpg.IntegrityError) <class "
    "'asyncpg.exceptions.CheckViolationError'>: new row for relation \"t\" violates check "
    f"constraint \"t_n_check\"\nDETAIL:  Failing row contains ({EMAIL}, {ADDRESS}, -1).\n"
    "[SQL: insert into t values ($1, $2, -1)]"
)
FOREIGN_KEY = (
    "insert or update on table \"cluster_log\" violates foreign key constraint "
    "\"cluster_log_target_organization_id_fkey\"\n"
    "DETAIL:  Key (target_organization_id)=(581) is not present in table \"organizations\"."
)
ARGUMENT = (
    "(sqlalchemy.dialects.postgresql.asyncpg.Error) <class 'asyncpg.exceptions.DataError'>: "
    f"invalid input for query argument $2: '{EMAIL}' ('str' object cannot be interpreted as an "
    "integer)\n[SQL: insert into t (email, n) values ($1, $2)]"
)
PARAMETERS = f"[SQL: select 1 where a = $1]\n[parameters: ('{EMAIL}', '{ADDRESS}')]"


@pytest.mark.parametrize(
    "text, kept",
    [
        (UNIQUE, ['unique constraint "t_email_key"', "[SQL: insert into t values ($1, 1)]", "UniqueViolationError"]),
        (CHECK, ['check constraint "t_n_check"', "[SQL: insert into t values ($1, $2, -1)]"]),
        (FOREIGN_KEY, ['"cluster_log_target_organization_id_fkey"']),
        (ARGUMENT, ["invalid input for query argument $2", "[SQL: insert into t (email, n) values ($1, $2)]"]),
        (PARAMETERS, ["[SQL: select 1 where a = $1]"]),
        (f'invalid input syntax for type uuid: "{EMAIL}"', ["invalid input syntax for type uuid"]),
        (f'invalid input value for enum role_kind: "{EMAIL}"', ["invalid input value for enum role_kind"]),
        (f'invalid input syntax for type timestamp with time zone: "{EMAIL}"', ["timestamp with time zone"]),
        ('value "198511002300000000000" is out of range for type integer', ["is out of range for type integer"]),
        (f'date/time field value out of range: "{EMAIL}"', ["date/time field value out of range"]),
        (f'malformed array literal: "{EMAIL}"', ["malformed array literal"]),
        ('invalid byte sequence for encoding "UTF8": 0xc3 0x28', ['encoding "UTF8"']),
    ],
)
def test_each_shape_keeps_the_class_and_constraint_and_drops_the_value(text: str, kept: list) -> None:
    redacted = redact_database_values(text)
    assert EMAIL not in redacted
    assert ADDRESS not in redacted
    assert "581" not in redacted.split("fkey")[-1]
    assert "198511002300000000000" not in redacted
    assert "0xc3" not in redacted
    for part in kept:
        assert part in redacted


def test_a_value_carrying_a_newline_or_a_quote_does_not_leak_its_tail() -> None:
    # A caller can choose the value, so it can also choose to break the line where a
    # line-based rule would stop, or close the quote early.
    tail = "second-line-of-the-value"
    detail = f'duplicate key value violates unique constraint "x"\nDETAIL:  Key (name)=(a\n{tail}) already exists.\n[SQL: insert]'
    quoted = f'invalid input syntax for type integer: "a"b\n{tail}"\n[SQL: select]'
    for text in (detail, quoted):
        redacted = redact_database_values(text)
        assert tail not in redacted
        assert "[SQL: " in redacted


def test_text_without_a_database_error_is_returned_unchanged() -> None:
    for text in ("", "Cluster nuc2 did not answer", "DETAILS of the plan", 'project "p1" created'):
        assert redact_database_values(text) == text


def test_redaction_is_idempotent() -> None:
    once = redact_database_values(UNIQUE)
    assert redact_database_values(once) == once


def _record(msg: str, args=(), exc: BaseException | None = None, name: str = "app.test") -> logging.LogRecord:
    exc_info = (type(exc), exc, exc.__traceback__) if exc else None
    return logging.LogRecord(name, logging.ERROR, __file__, 1, msg, args, exc_info)


def _raised(message: str) -> BaseException:
    try:
        raise RuntimeError(message)
    except RuntimeError as exc:  # noqa: PERF203
        return exc


def test_the_json_formatter_redacts_message_exception_and_extra_fields() -> None:
    record = _record("write failed: %s", (_raised(UNIQUE),), exc=_raised(CHECK))
    record.extra_fields = {"error": FOREIGN_KEY, "count": 3}
    entry = json.loads(StructuredJsonFormatter().format(record))
    rendered = json.dumps(entry)
    assert EMAIL not in rendered
    assert ADDRESS not in rendered
    assert "(target_organization_id)=(581)" not in rendered
    assert 'unique constraint \\"t_email_key\\"' in rendered
    assert entry["exception"]["type"] == "RuntimeError"
    assert entry["count"] == 3


def test_the_filter_redacts_a_record_before_any_handler_formats_it() -> None:
    record = _record("Exception in ASGI application: %s", (_raised(ARGUMENT),), exc=_raised(UNIQUE), name="uvicorn.error")
    assert DatabaseValueFilter().filter(record)
    plain = logging.Formatter("%(message)s").format(record)
    assert EMAIL not in plain
    assert "Traceback" in plain
    assert 'unique constraint "t_email_key"' in plain


def test_the_filter_leaves_an_unrelated_record_and_its_arguments_alone() -> None:
    record = _record("cluster %s answered %d", ("nuc2", 503))
    assert DatabaseValueFilter().filter(record)
    assert record.args == ("nuc2", 503)
    assert record.getMessage() == "cluster nuc2 answered 503"


@pytest.mark.parametrize("json_logs", [True, False])
def test_every_output_mode_writes_no_value(json_logs: bool) -> None:
    root = logging.getLogger()
    saved = root.handlers[:], root.level
    try:
        setup_logging(json_logs=json_logs)
        stream = io.StringIO()
        root.handlers[0].setStream(stream)
        logging.getLogger("app.anything").error("insert failed: %s", _raised(CHECK), exc_info=_raised(UNIQUE))
        out = stream.getvalue()
        assert out
        assert EMAIL not in out
        assert ADDRESS not in out
    finally:
        root.handlers[:] = saved[0]
        root.setLevel(saved[1])


def test_uvicorn_error_logger_carries_the_filter_once() -> None:
    install_query_secret_filter()
    install_query_secret_filter()
    filters = [f for f in logging.getLogger("uvicorn.error").filters if isinstance(f, DatabaseValueFilter)]
    assert len(filters) == 1


def test_every_engine_hides_bound_parameters() -> None:
    from app.core.database import engine
    from app.services.task_journal.follower import _default_engine

    assert engine.sync_engine.hide_parameters is True
    follower = _default_engine("postgresql+asyncpg://user:secret@127.0.0.1:1/test")
    try:
        assert follower.sync_engine.hide_parameters is True
    finally:
        follower.sync_engine.dispose()

    # Alembic builds its engine from config at migration time; the call must carry the flag.
    env = pathlib.Path(__file__).resolve().parents[1] / "alembic" / "env.py"
    calls = [
        node for node in ast.walk(ast.parse(env.read_text()))
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "async_engine_from_config"
    ]
    assert calls
    for call in calls:
        flags = {kw.arg: kw.value for kw in call.keywords}
        assert isinstance(flags.get("hide_parameters"), ast.Constant) and flags["hide_parameters"].value is True


POSTGRES_URL = __import__("os").environ.get("JOURNAL_TEST_DATABASE_URL")


@pytest.mark.skipif(not POSTGRES_URL, reason="JOURNAL_TEST_DATABASE_URL is not set")
async def test_real_postgres_errors_reach_the_log_without_their_values() -> None:
    """The shapes above, produced by the asyncpg and Postgres this image runs, through both modes."""
    import uuid

    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    table = f"qa_log_values_{uuid.uuid4().hex[:8]}"
    engine = create_async_engine(POSTGRES_URL, poolclass=NullPool, hide_parameters=True)
    statements = [
        (f"insert into {table} (email, n) values (:e, 1)", {"e": EMAIL}),              # unique DETAIL
        (f"insert into {table} (email, n) values (:e, -1)", {"e": "other-" + EMAIL}),  # check DETAIL
        (f"insert into {table} (email, n, ref) values (:e, 1, :r)", {"e": "third-" + EMAIL, "r": 987654}),  # FK DETAIL
        ("select cast(:e as int)", {"e": EMAIL}),                                     # asyncpg argument
        ("select cast(cast(:e as text) as uuid)", {"e": EMAIL}),                      # Postgres data error
        ("select cast(cast(:e as text) as integer)", {"e": "198511002300000000000"}),  # out of range
    ]
    errors: list[BaseException] = []
    try:
        async with engine.begin() as conn:
            await conn.execute(text(f"create table {table}_ref (id int primary key)"))
            await conn.execute(text(
                f"create table {table} (email text unique, n int check (n > 0), "
                f"ref int references {table}_ref(id))"
            ))
            await conn.execute(text(f"insert into {table} (email, n) values (:e, 1)"), {"e": EMAIL})
        for sql, params in statements:
            try:
                async with engine.begin() as conn:
                    await conn.execute(text(sql), params)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
    finally:
        async with engine.begin() as conn:
            await conn.execute(text(f"drop table if exists {table}"))
            await conn.execute(text(f"drop table if exists {table}_ref"))
        await engine.dispose()

    assert len(errors) == len(statements)
    raw = "\n".join(str(exc) for exc in errors)
    assert EMAIL in raw, "the database still names the values, which is why the log must not"

    root = logging.getLogger()
    saved = root.handlers[:], root.level
    try:
        for json_logs in (True, False):
            setup_logging(json_logs=json_logs)
            stream = io.StringIO()
            root.handlers[0].setStream(stream)
            for exc in errors:
                logging.getLogger("app.anything").error("write failed: %s", exc, exc_info=exc)
            out = stream.getvalue()
            assert EMAIL not in out
            assert "198511002300000000000" not in out
            assert "987654" not in out
            assert "violates unique constraint" in out and "violates foreign key constraint" in out
    finally:
        root.handlers[:] = saved[0]
        root.setLevel(saved[1])


def test_a_refusal_built_from_a_database_error_reaches_the_caller_without_values() -> None:
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient

    from app.main import create_app

    app: FastAPI = create_app()

    @app.get("/__qa_db_refusal_text")
    async def as_text():
        raise HTTPException(status_code=400, detail=f"Could not save: {CHECK}")

    @app.get("/__qa_db_refusal_coded")
    async def as_code():
        raise HTTPException(status_code=409, detail={"code": "conflict", "message": UNIQUE})

    @app.get("/__qa_plain_refusal")
    async def plain():
        raise HTTPException(status_code=422, detail="Port out of range: 70000")

    client = TestClient(app)
    text_answer = client.get("/__qa_db_refusal_text")
    coded_answer = client.get("/__qa_db_refusal_coded")
    assert text_answer.status_code == 400 and coded_answer.status_code == 409
    for answer in (text_answer, coded_answer):
        assert EMAIL not in answer.text
        assert ADDRESS not in answer.text
        assert "constraint" in answer.text
    assert coded_answer.json()["detail"]["code"] == "conflict"
    # An application's own message about the caller's input is left as it was.
    assert client.get("/__qa_plain_refusal").json() == {"detail": "Port out of range: 70000"}


@pytest.mark.parametrize(
    "text",
    [
        # asyncpg inside an executemany() sequence (the journal's batch insert is one).
        f"invalid input for query argument $10 in element #3 of executemany() sequence: '{EMAIL}' (expected str)",
        # Codec errors raised as the cause under a DataError.
        f"invalid UUID '{EMAIL}': length must be between 32..36 characters, got 25",
        f"a bytes or str object expected, got {{'email': '{EMAIL}'}}",
        f'invalid address family in "{ADDRESS}" value',
        f"'{ADDRESS}x' does not appear to be an IPv4 or IPv6 interface",
        'invalid hexadecimal digit: "z"',
    ],
)
def test_driver_and_codec_shapes_lose_their_value(text: str) -> None:
    redacted = redact_database_values(text)
    assert EMAIL not in redacted and ADDRESS not in redacted and '"z"' not in redacted
    assert "[redacted]" in redacted


@pytest.mark.parametrize(
    "unit",
    ['value "a" ', "invalid input syntax for ", "malformed x ", "DETAIL: ", "'a' ", 'invalid address family in "a', "invalid hexadecimal digit: "],
)
def test_a_hostile_text_costs_linear_time(unit: str) -> None:
    """An access-log line carries the request path, which a caller chooses, through this filter on
    the event loop. Unbounded patterns that could fail took 3 s for 60 KB; this must stay small."""
    import time

    text = unit * (64_000 // len(unit)) + " out of range"
    record = _record("GET %s - 404", (text,), name="app.access")
    started = time.perf_counter()
    DatabaseValueFilter().filter(record)
    redact_database_values(text * 16)  # about 1 MB
    assert time.perf_counter() - started < 1.0


def test_an_audit_record_and_its_journal_copy_carry_no_value(monkeypatch) -> None:
    from app.services import activity_logger as module

    offered = []

    class Sink:
        def offer(self, record):
            offered.append(record)

    monkeypatch.setattr("app.services.task_journal.sink.get_journal_sink", lambda: Sink())
    audit = module.get_activity_logger()
    captured = []

    class Capture(logging.Handler):
        def emit(self, record):
            captured.append(record.audit_log_data)

    handler = Capture()
    audit.logger.addHandler(handler)
    try:
        audit.log_activity(
            action="instance.start", target_type="instance", target_id="web-01", result="failure",
            error_code="IntegrityError", error_message=UNIQUE,
            details={
                "error": CHECK, "nested": {"why": FOREIGN_KEY}, "count": 2,
                "failures": [ARGUMENT, {"error": UNIQUE, "token": "kept-secret"}, 3],
            },
        )
    finally:
        audit.logger.removeHandler(handler)
    assert captured and offered
    for record in (captured[0], offered[0]):
        rendered = json.dumps(record, default=str)
        assert EMAIL not in rendered and ADDRESS not in rendered
        assert "(target_organization_id)=(581)" not in rendered
        assert 'unique constraint \\"t_email_key\\"' in rendered
        assert record["details"]["count"] == 2
        assert record["details"]["failures"][2] == 3
        assert record["details"]["failures"][1]["token"] == "[REDACTED]", "a dict in a list keeps its key rules"


def test_an_mcp_refusal_built_from_a_database_error_carries_no_value() -> None:
    from fastapi import HTTPException

    from app.mcp.errors import refusal_result

    result = refusal_result(HTTPException(status_code=400, detail=f"Could not save: {CHECK}"))
    text = " ".join(getattr(part, "text", "") for part in result.content)
    assert EMAIL not in text and ADDRESS not in text and "check constraint" in text


def test_a_failed_migration_prints_its_traceback_without_values() -> None:
    env = pathlib.Path(__file__).resolve().parents[1] / "alembic" / "env.py"
    tree = ast.parse(env.read_text())
    runner = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_run_online_without_values")
    assert "redact_database_values" in ast.unparse(runner)
    final_if = [n for n in tree.body if isinstance(n, ast.If)][-1]
    assert "_run_online_without_values()" in ast.unparse(final_if.orelse[0])
