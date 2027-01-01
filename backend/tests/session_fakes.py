"""
Shared doubles for the session-registry tests.

CI runs the suite against a closed Redis port, so nothing here may open a socket. The
fake models only the hash operations the registry uses.
"""

import asyncio
from typing import Any, Dict, List, Optional

from redis.exceptions import ResponseError

from app.services import session_registry as registry_module
from app.services import session_tracker as tracker_module


class FakePipeline:
    """Collects the calls the registry pipelines, then applies them on execute()."""

    def __init__(self, redis: "FakeAsyncRedis") -> None:
        self._redis = redis
        self._ops: List[tuple] = []

    def hset(self, key: str, mapping: Dict[str, str]) -> None:
        self._ops.append(("hset", key, mapping))

    def hexpire(self, key: str, seconds: int, *fields: str) -> None:
        self._ops.append(("hexpire", key, seconds, fields))

    def expire(self, key: str, seconds: int) -> None:
        self._ops.append(("expire", key, seconds))

    def zremrangebyscore(self, key: str, low: Any, high: float) -> None:
        self._ops.append(("zremrangebyscore", key, low, high))

    def zadd(self, key: str, mapping: Dict[str, float]) -> None:
        self._ops.append(("zadd", key, mapping))

    def zcard(self, key: str) -> None:
        self._ops.append(("zcard", key))

    def delete(self, key: str) -> None:
        self._ops.append(("delete", key))

    def getdel(self, key: str) -> None:
        self._ops.append(("getdel", key))

    async def execute(self, raise_on_error: bool = True) -> List[Any]:
        self._redis.raise_if_armed()
        results: List[Any] = []
        for op in self._ops:
            if op[0] == "hset":
                self._redis.store.setdefault(op[1], {}).update(op[2])
            elif op[0] in self._redis.refused:
                error = ResponseError(self._redis.refused[op[0]])
                if raise_on_error:
                    raise error
                results.append(error)
                continue
            elif op[0] == "hexpire":
                self._redis.field_ttls[op[1]] = {f: op[2] for f in op[3]}
            elif op[0] == "expire":
                self._redis.key_ttl[op[1]] = op[2]
            elif op[0] in ("zremrangebyscore", "zadd", "zcard", "delete", "getdel"):
                results.append(await getattr(self._redis, op[0])(*op[1:]))
                continue
            results.append(True)
        self._redis.publishes += 1
        self._ops = []
        return results


class FakeAsyncRedis:
    """Enough of redis.asyncio to exercise the shared session registry."""

    def __init__(self) -> None:
        self.store: Dict[str, Dict[str, str]] = {}
        self.field_ttls: Dict[str, Dict[str, int]] = {}
        self.key_ttl: Dict[str, int] = {}
        self.fail_next = 0          # number of upcoming calls that should raise
        self.refused: Dict[str, str] = {}   # pipelined command -> the error Redis answers it with
        self.publishes = 0          # round trips made, for idle assertions

    def raise_if_armed(self) -> None:
        if self.fail_next > 0:
            self.fail_next -= 1
            raise ConnectionError("fake redis is unreachable")

    async def ping(self) -> bool:
        self.raise_if_armed()
        return True

    def pipeline(self, transaction: bool = True) -> FakePipeline:
        return FakePipeline(self)

    async def hgetall(self, key: str) -> Dict[str, str]:
        self.raise_if_armed()
        return dict(self.store.get(key, {}))

    async def hdel(self, key: str, *fields: str) -> int:
        self.raise_if_armed()
        bucket = self.store.get(key, {})
        removed = 0
        for f in fields:
            if bucket.pop(f, None) is not None:
                removed += 1
        return removed

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.raise_if_armed()
        self.store[key] = value  # type: ignore[assignment]
        if ex is not None:
            self.key_ttl[key] = ex
        return True

    async def getdel(self, key: str) -> str | None:
        self.raise_if_armed()
        self.key_ttl.pop(key, None)
        value = self.store.pop(key, None)
        return value if isinstance(value, str) else None

    async def delete(self, *keys: str) -> int:
        self.raise_if_armed()
        gone = 0
        for key in keys:
            self.key_ttl.pop(key, None)
            gone += self.store.pop(key, None) is not None
        return gone

    # Sorted sets, for the console-link socket leases: member -> score.
    async def zadd(self, key: str, mapping: Dict[str, float]) -> int:
        self.raise_if_armed()
        bucket = self.store.setdefault(key, {})
        added = sum(1 for member in mapping if member not in bucket)
        bucket.update(mapping)
        return added

    async def zrem(self, key: str, *members: str) -> int:
        self.raise_if_armed()
        bucket = self.store.get(key, {})
        return sum(1 for member in members if bucket.pop(member, None) is not None)

    async def zremrangebyscore(self, key: str, low: Any, high: float) -> int:
        self.raise_if_armed()
        bucket = self.store.get(key, {})
        gone = [member for member, score in bucket.items() if score <= high]
        for member in gone:
            bucket.pop(member)
        return len(gone)

    async def zcard(self, key: str) -> int:
        self.raise_if_armed()
        return len(self.store.get(key, {}))

    async def aclose(self) -> None:
        return None


def install_fake_registry() -> FakeAsyncRedis:
    """Point the process-wide registry at a fake client and hand it back."""
    fake = FakeAsyncRedis()
    registry = registry_module.get_session_registry()
    registry._client = fake
    registry._breaker_until = 0.0
    registry._fault_logged = False
    return fake


def reset_session_singletons() -> None:
    """
    Clear both module globals between tests.

    Both the tracker and the registry are process-wide singletons. Without this a
    session registered by one test is still present in the next one, so results
    depend on collection order.
    """
    registry_module._registry = None
    tracker_module._tracker = None
