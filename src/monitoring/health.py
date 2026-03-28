"""
Monitoring & Health Checks

Key metrics to watch in production:
- Timeline latency (p50, p99)
- Cache hit rates (L1, L2)
- Queue depth (image, metadata, fanout)
- DLQ size (should be near 0)
- Upload success rate
- Fan-out lag (time from post to timeline update)
"""

from dataclasses import dataclass
from typing import Dict


@dataclass
class HealthStatus:
    service: str
    healthy: bool
    latency_ms: float
    details: Dict[str, str]


class HealthCheckService:
    """Health check endpoints for all services."""

    def __init__(self, redis_client, db_client, queue_client):
        self.redis = redis_client
        self.db = db_client
        self.queue = queue_client

    async def check_all(self) -> Dict[str, HealthStatus]:
        return {
            "redis": await self._check_redis(),
            "database": await self._check_db(),
            "queue": await self._check_queue(),
        }

    async def _check_redis(self) -> HealthStatus:
        try:
            await self.redis.ping()
            return HealthStatus("redis", True, 0, {"status": "connected"})
        except Exception as e:
            return HealthStatus("redis", False, 0, {"error": str(e)})

    async def _check_db(self) -> HealthStatus:
        try:
            await self.db.describe_table(TableName="posts")
            return HealthStatus("database", True, 0, {"status": "connected"})
        except Exception as e:
            return HealthStatus("database", False, 0, {"error": str(e)})

    async def _check_queue(self) -> HealthStatus:
        try:
            # Check DLQ depth — should be near 0
            attrs = await self.queue.get_queue_attributes(
                QueueUrl="dead-letter-queue",
                AttributeNames=["ApproximateNumberOfMessages"],
            )
            dlq_depth = int(attrs["Attributes"]["ApproximateNumberOfMessages"])
            healthy = dlq_depth < 1000  # Alert if DLQ > 1000
            return HealthStatus("queue", healthy, 0, {
                "dlq_depth": str(dlq_depth),
                "status": "ok" if healthy else "dlq_high",
            })
        except Exception as e:
            return HealthStatus("queue", False, 0, {"error": str(e)})


# Key metrics to emit (CloudWatch / Datadog / Prometheus)
METRICS = {
    "timeline.latency.p50": "gauge",
    "timeline.latency.p99": "gauge",
    "cache.hit_rate.l1": "gauge",
    "cache.hit_rate.l2": "gauge",
    "cache.hit_rate.overall": "gauge",
    "upload.qps": "counter",
    "upload.success_rate": "gauge",
    "upload.latency.p50": "gauge",
    "fanout.lag_ms": "gauge",
    "fanout.writes_per_sec": "counter",
    "queue.depth.image": "gauge",
    "queue.depth.metadata": "gauge",
    "queue.depth.fanout": "gauge",
    "queue.depth.dlq": "gauge",
    "db.qps.read": "counter",
    "db.qps.write": "counter",
    "storage.total_pb": "gauge",
    "fleet.hosts.browse": "gauge",
    "fleet.hosts.upload": "gauge",
    "fleet.hosts.processing": "gauge",
}
