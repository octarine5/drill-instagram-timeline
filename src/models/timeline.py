"""
Timeline Model — Redis (hot) + NoSQL (warm backing store)

The timeline is a per-user sorted list of post references.
It is NOT a copy of posts — it stores post_id + metadata for ranking.

Design:
- Redis sorted set: score = timestamp, member = post_id
- Each user's timeline holds up to MAX_TIMELINE_SIZE entries
- Celebrity posts are NOT pre-pushed; they're merged at read time (fan-out on read)
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional, Tuple


MAX_TIMELINE_SIZE = 800         # Max posts stored per user timeline
TIMELINE_PAGE_SIZE = 20         # Posts per page when browsing
CELEBRITY_MERGE_LIMIT = 50      # Max celebrity posts to merge per request


@dataclass
class TimelineEntry:
    post_id: str
    author_id: int
    timestamp: float            # Unix timestamp for sorting
    score: float = 0.0          # Ranking score (recency + engagement)

    @classmethod
    def from_post(cls, post_id: str, author_id: int, created_at: datetime) -> "TimelineEntry":
        return cls(
            post_id=post_id,
            author_id=author_id,
            timestamp=created_at.timestamp(),
            score=created_at.timestamp(),  # Default score = recency
        )


class TimelineCache:
    """
    Redis-backed timeline cache.

    Key: timeline:{user_id} → Sorted Set (score = timestamp, member = post_id:author_id)

    Operations:
    - ZADD: Push new post to follower timelines (fan-out on write)
    - ZREVRANGE: Read top N posts (most recent first)
    - ZREMRANGEBYRANK: Trim old posts beyond MAX_TIMELINE_SIZE
    - ZCARD: Check timeline size

    Cache sizing:
    - 500M active users × 800 entries × 40 bytes = ~16 TB
    - Redis cluster: ~200 nodes × 80GB each
    """

    TIMELINE_KEY = "timeline:{user_id}"
    TTL_SECONDS = 7 * 86400  # 7 days for active users

    def __init__(self, redis_client):
        self.redis = redis_client

    async def push_post(self, user_id: int, entry: TimelineEntry):
        """Push a post to a user's timeline (called during fan-out on write)."""
        key = self.TIMELINE_KEY.format(user_id=user_id)
        member = f"{entry.post_id}:{entry.author_id}"
        await self.redis.zadd(key, {member: entry.score})
        # Trim to max size — remove oldest entries
        await self.redis.zremrangebyrank(key, 0, -(MAX_TIMELINE_SIZE + 1))
        await self.redis.expire(key, self.TTL_SECONDS)

    async def get_timeline_page(
        self, user_id: int, offset: int = 0, limit: int = TIMELINE_PAGE_SIZE
    ) -> List[TimelineEntry]:
        """Get a page of the user's timeline (most recent first)."""
        key = self.TIMELINE_KEY.format(user_id=user_id)
        results = await self.redis.zrevrange(
            key, offset, offset + limit - 1, withscores=True
        )
        entries = []
        for member, score in results:
            post_id, author_id = member.rsplit(":", 1)
            entries.append(TimelineEntry(
                post_id=post_id,
                author_id=int(author_id),
                timestamp=score,
                score=score,
            ))
        return entries

    async def get_timeline_size(self, user_id: int) -> int:
        key = self.TIMELINE_KEY.format(user_id=user_id)
        return await self.redis.zcard(key)

    async def delete_post_from_timeline(self, user_id: int, post_id: str, author_id: int):
        """Remove a post from timeline (when post is deleted)."""
        key = self.TIMELINE_KEY.format(user_id=user_id)
        member = f"{post_id}:{author_id}"
        await self.redis.zrem(key, member)


# NoSQL backing store for timeline (warm storage)
TIMELINE_TABLE_CQL = """
CREATE TABLE user_timeline (
    user_id     BIGINT,
    post_id     TEXT,
    author_id   BIGINT,
    score       DOUBLE,
    created_at  TIMESTAMP,
    PRIMARY KEY (user_id, score, post_id)
) WITH CLUSTERING ORDER BY (score DESC, post_id ASC);
"""
