"""
In-memory implementations of the abstract redis/db/queue/s3 clients
that the service classes under src/services/* expect as constructor args.

These are deployment-enabling stubs ONLY. They implement just the methods
that the existing service code actually calls (verified by grep against
src/) — enough to make the wired FastAPI app run end-to-end.

Per IMPLEMENTATION_PLAN.md the real intended backends are:
  - Cassandra / DynamoDB for posts
  - PostgreSQL for users + follows
  - Redis for timeline + adjacency caches
  - Kafka / SQS for image / metadata / fan-out queues
  - S3 for media bytes

Swap these in for prod. See DEPLOY.md.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections import defaultdict, deque
from typing import Any, Dict, List, Optional, Tuple


# ---------- Redis ---------------------------------------------------------

class InMemoryRedis:
    """Thread-safe-ish in-memory Redis. Single-process only.

    Implements the subset of redis-py async surface used by the codebase:
      - get / set / setex / incr / decr / decrby / exists / expire
      - sadd / srem / smembers
      - zadd / zrevrange / zremrangebyrank / zcard / zrem
      - ping / pipeline (a no-op-ish pipeline)
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._kv: Dict[str, Any] = {}
        self._sets: Dict[str, set] = defaultdict(set)
        self._zsets: Dict[str, Dict[str, float]] = defaultdict(dict)
        self._expiry: Dict[str, float] = {}  # absolute epoch seconds

    # ---- expiry helpers ----
    def _maybe_expire(self, key: str) -> None:
        exp = self._expiry.get(key)
        if exp is not None and exp <= time.time():
            self._kv.pop(key, None)
            self._sets.pop(key, None)
            self._zsets.pop(key, None)
            self._expiry.pop(key, None)

    # ---- string ops ----
    async def get(self, key: str) -> Optional[str]:
        with self._lock:
            self._maybe_expire(key)
            v = self._kv.get(key)
            return None if v is None else str(v)

    async def set(self, key: str, value: Any) -> bool:
        with self._lock:
            self._kv[key] = value
            self._expiry.pop(key, None)
            return True

    async def setex(self, key: str, ttl_seconds: int, value: Any) -> bool:
        with self._lock:
            self._kv[key] = value
            self._expiry[key] = time.time() + ttl_seconds
            return True

    async def incr(self, key: str) -> int:
        with self._lock:
            self._maybe_expire(key)
            cur = int(self._kv.get(key, 0))
            cur += 1
            self._kv[key] = cur
            return cur

    async def decr(self, key: str) -> int:
        with self._lock:
            self._maybe_expire(key)
            cur = int(self._kv.get(key, 0))
            cur -= 1
            self._kv[key] = cur
            return cur

    async def decrby(self, key: str, amount: int) -> int:
        with self._lock:
            self._maybe_expire(key)
            cur = int(self._kv.get(key, 0))
            cur -= amount
            self._kv[key] = cur
            return cur

    async def exists(self, key: str) -> bool:
        with self._lock:
            self._maybe_expire(key)
            return key in self._kv or key in self._sets or key in self._zsets

    async def expire(self, key: str, ttl_seconds: int) -> bool:
        with self._lock:
            self._expiry[key] = time.time() + ttl_seconds
            return True

    # ---- set ops ----
    async def sadd(self, key: str, *members: Any) -> int:
        with self._lock:
            before = len(self._sets[key])
            for m in members:
                self._sets[key].add(str(m))
            return len(self._sets[key]) - before

    async def srem(self, key: str, *members: Any) -> int:
        with self._lock:
            removed = 0
            for m in members:
                if str(m) in self._sets.get(key, set()):
                    self._sets[key].discard(str(m))
                    removed += 1
            return removed

    async def smembers(self, key: str) -> set:
        with self._lock:
            self._maybe_expire(key)
            return set(self._sets.get(key, set()))

    # ---- sorted set ops ----
    async def zadd(self, key: str, mapping: Dict[str, float]) -> int:
        with self._lock:
            added = 0
            for member, score in mapping.items():
                if member not in self._zsets[key]:
                    added += 1
                self._zsets[key][member] = float(score)
            return added

    async def zrevrange(
        self, key: str, start: int, end: int, withscores: bool = False
    ) -> List:
        with self._lock:
            self._maybe_expire(key)
            items = sorted(
                self._zsets.get(key, {}).items(), key=lambda kv: kv[1], reverse=True
            )
            # Redis end is inclusive; -1 means "to the end".
            if end == -1:
                sliced = items[start:]
            else:
                sliced = items[start : end + 1]
            if withscores:
                return [(m, s) for m, s in sliced]
            return [m for m, _ in sliced]

    async def zremrangebyrank(self, key: str, start: int, end: int) -> int:
        with self._lock:
            items = sorted(
                self._zsets.get(key, {}).items(), key=lambda kv: kv[1]
            )
            n = len(items)
            # Normalize negative indices
            s = start if start >= 0 else max(0, n + start)
            e = end if end >= 0 else n + end
            if s > e or s >= n:
                return 0
            to_remove = items[s : e + 1]
            for m, _ in to_remove:
                self._zsets[key].pop(m, None)
            return len(to_remove)

    async def zcard(self, key: str) -> int:
        with self._lock:
            return len(self._zsets.get(key, {}))

    async def zrem(self, key: str, *members: Any) -> int:
        with self._lock:
            removed = 0
            for m in members:
                if m in self._zsets.get(key, {}):
                    self._zsets[key].pop(m, None)
                    removed += 1
            return removed

    # ---- health ----
    async def ping(self) -> bool:
        return True

    # ---- pipeline (executes inline; good enough for in-memory) ----
    def pipeline(self) -> "InMemoryRedisPipeline":
        return InMemoryRedisPipeline(self)


class InMemoryRedisPipeline:
    """Minimal pipeline: queue coroutines, run on execute()."""

    def __init__(self, redis: InMemoryRedis) -> None:
        self._redis = redis
        self._ops: List[Tuple[str, tuple, dict]] = []

    def __getattr__(self, name: str):
        def queue_op(*args, **kwargs):
            self._ops.append((name, args, kwargs))
            return self
        return queue_op

    async def execute(self) -> List[Any]:
        results: List[Any] = []
        for name, args, kwargs in self._ops:
            fn = getattr(self._redis, name)
            res = fn(*args, **kwargs)
            if asyncio.iscoroutine(res):
                res = await res
            results.append(res)
        self._ops.clear()
        return results


# ---------- "Database" (DynamoDB-shaped) ----------------------------------

class InMemoryDB:
    """In-memory DynamoDB-shaped store.

    Implements the subset called by upload/notification code:
      describe_table, put_item, get_item, update_item.
    Keyed by (TableName, frozenset(Key.items())).
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._tables: Dict[str, Dict[frozenset, dict]] = defaultdict(dict)

    async def describe_table(self, TableName: str) -> dict:
        # Always succeed — used only by health check.
        return {"Table": {"TableName": TableName, "TableStatus": "ACTIVE"}}

    async def put_item(self, TableName: str, Item: dict) -> dict:
        with self._lock:
            # Use the whole item as key fallback if no explicit Key.
            key = frozenset(Item.items())
            self._tables[TableName][key] = dict(Item)
            return {}

    async def get_item(self, TableName: str, Key: dict) -> dict:
        with self._lock:
            for k, item in self._tables.get(TableName, {}).items():
                if all(item.get(kk) == vv for kk, vv in Key.items()):
                    return {"Item": dict(item)}
            return {}

    async def update_item(
        self,
        TableName: str,
        Key: dict,
        UpdateExpression: str = "",
        ExpressionAttributeNames: Optional[dict] = None,
        ExpressionAttributeValues: Optional[dict] = None,
    ) -> dict:
        # In-memory shim: we don't parse UpdateExpression. We just merge
        # any provided attribute values into the matching item (creating
        # one if missing). Sufficient for smoke tests.
        with self._lock:
            target = None
            for k, item in self._tables.get(TableName, {}).items():
                if all(item.get(kk) == vv for kk, vv in Key.items()):
                    target = item
                    break
            if target is None:
                target = dict(Key)
                self._tables[TableName][frozenset(target.items())] = target
            if ExpressionAttributeValues:
                # ":foo" -> "foo"
                for placeholder, value in ExpressionAttributeValues.items():
                    target[placeholder.lstrip(":")] = value
            return {}


# ---------- Queue (SQS-shaped) -------------------------------------------

class InMemoryQueue:
    """Thread-safe in-memory SQS-shaped queue client.

    Implements: send_message, receive_message, delete_message,
    get_queue_attributes. Per-QueueUrl deques.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._queues: Dict[str, deque] = defaultdict(deque)

    async def send_message(self, QueueUrl: str, MessageBody: str) -> dict:
        with self._lock:
            self._queues[QueueUrl].append(MessageBody)
            return {"MessageId": f"msg-{time.time_ns()}"}

    async def receive_message(
        self,
        QueueUrl: str,
        MaxNumberOfMessages: int = 1,
        VisibilityTimeout: int = 30,
        WaitTimeSeconds: int = 0,
    ) -> dict:
        with self._lock:
            msgs = []
            for _ in range(MaxNumberOfMessages):
                if not self._queues[QueueUrl]:
                    break
                body = self._queues[QueueUrl].popleft()
                msgs.append({"Body": body, "ReceiptHandle": f"rh-{time.time_ns()}"})
            return {"Messages": msgs}

    async def delete_message(self, QueueUrl: str, ReceiptHandle: str) -> dict:
        return {}

    async def get_queue_attributes(
        self, QueueUrl: str, AttributeNames: List[str]
    ) -> dict:
        with self._lock:
            depth = len(self._queues.get(QueueUrl, []))
            return {"Attributes": {"ApproximateNumberOfMessages": str(depth)}}


# ---------- S3 client -----------------------------------------------------

class InMemoryS3:
    """Just enough to back ObjectStoreService.generate_presigned_url and
    a few direct put/get calls used by image-processing code paths."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._objects: Dict[Tuple[str, str], dict] = {}

    async def generate_presigned_url(
        self, _op: str, Params: dict, ExpiresIn: int = 3600
    ) -> str:
        bucket = Params["Bucket"]
        key = Params["Key"]
        # Stub presigned URL — looks plausible, doesn't actually work.
        return f"https://{bucket}.s3.local/{key}?presigned=stub&expires={ExpiresIn}"

    async def put_object(
        self, Bucket: str, Key: str, Body: bytes, ContentType: str = ""
    ) -> dict:
        with self._lock:
            self._objects[(Bucket, Key)] = {
                "Body": Body,
                "ContentType": ContentType,
            }
            return {}

    async def get_object(self, Bucket: str, Key: str) -> dict:
        with self._lock:
            obj = self._objects.get((Bucket, Key))
            if not obj:
                raise KeyError(f"s3://{Bucket}/{Key} not found")
            return obj

    async def head_object(self, Bucket: str, Key: str) -> dict:
        with self._lock:
            if (Bucket, Key) not in self._objects:
                raise KeyError(f"s3://{Bucket}/{Key} not found")
            return {}

    async def delete_object(self, Bucket: str, Key: str) -> dict:
        with self._lock:
            self._objects.pop((Bucket, Key), None)
            return {}


# ---------- Push gateway --------------------------------------------------

class InMemoryPushGateway:
    """No-op push gateway. Records sends for inspection."""

    def __init__(self) -> None:
        self.sent: List[dict] = []

    async def send(self, device_token: str, title: str, body: str, data: dict) -> None:
        self.sent.append(
            {"device_token": device_token, "title": title, "body": body, "data": data}
        )
