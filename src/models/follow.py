"""
Follow/Friend Model — SQL (PostgreSQL) + Redis Adjacency Cache

Design decisions:
- SQL is the source of truth for follow relationships.
- Redis stores adjacency lists for fast timeline fan-out lookups.
- We do NOT use a graph DB for basic follow queries — SQL handles
  "who does user X follow?" efficiently with proper indexing.
- Graph DB would only be needed for friend-of-friend / suggestions,
  which is a separate service concern.

Sharding: by follower_id (so "who do I follow?" is single-shard).
For "who follows me?": secondary index on followed_id, or reverse table.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional


@dataclass
class Follow:
    follower_id: int            # The user who follows
    followed_id: int            # The user being followed
    created_at: datetime = field(default_factory=datetime.utcnow)

    @property
    def shard_key(self) -> int:
        """Shard by follower_id for 'my following list' queries."""
        return self.follower_id


# SQL Schema — two tables for bidirectional fast lookups
FOLLOW_TABLE_DDL = """
-- Forward: "who does user X follow?"
-- Sharded by follower_id
CREATE TABLE follows (
    follower_id     BIGINT NOT NULL,
    followed_id     BIGINT NOT NULL,
    created_at      TIMESTAMP NOT NULL DEFAULT NOW(),
    PRIMARY KEY (follower_id, followed_id)
);
CREATE INDEX idx_follows_followed ON follows(followed_id);

-- Reverse: "who follows user X?" (for fan-out on write)
-- Sharded by followed_id
CREATE TABLE followers_reverse (
    followed_id     BIGINT NOT NULL,
    follower_id     BIGINT NOT NULL,
    created_at      TIMESTAMP NOT NULL DEFAULT NOW(),
    PRIMARY KEY (followed_id, follower_id)
);
"""


class FollowRedisCache:
    """
    Redis adjacency list cache for fast follow lookups.

    Keys:
        following:{user_id}  → SET of user_ids that this user follows
        followers:{user_id}  → SET of user_ids that follow this user

    Why Redis:
        - Timeline fan-out needs "all followers of user X" — must be fast.
        - SQL query on 2B rows with index is ~10ms, Redis is ~1ms.
        - At 100:1 read:write, cache hit rate is very high.

    Cache sizing:
        - Average follows per user: ~200
        - 2B users × 200 follows × 8 bytes = ~3.2 TB
        - Only cache active users: ~500M × 200 × 8 = ~800 GB
        - Fits in a Redis cluster (100 nodes × 8GB each).
    """

    FOLLOWING_KEY = "following:{user_id}"
    FOLLOWERS_KEY = "followers:{user_id}"
    TTL_SECONDS = 86400  # 24 hours, refresh on access

    def __init__(self, redis_client):
        self.redis = redis_client

    async def get_following(self, user_id: int) -> List[int]:
        """Get all users that user_id follows."""
        key = self.FOLLOWING_KEY.format(user_id=user_id)
        members = await self.redis.smembers(key)
        if members:
            await self.redis.expire(key, self.TTL_SECONDS)
            return [int(m) for m in members]
        return []  # Cache miss — caller should query SQL and populate

    async def get_followers(self, user_id: int) -> List[int]:
        """Get all followers of user_id. Used for fan-out on write."""
        key = self.FOLLOWERS_KEY.format(user_id=user_id)
        members = await self.redis.smembers(key)
        if members:
            await self.redis.expire(key, self.TTL_SECONDS)
            return [int(m) for m in members]
        return []

    async def add_follow(self, follower_id: int, followed_id: int):
        """Update cache when a follow relationship is created."""
        following_key = self.FOLLOWING_KEY.format(user_id=follower_id)
        followers_key = self.FOLLOWERS_KEY.format(user_id=followed_id)
        await self.redis.sadd(following_key, followed_id)
        await self.redis.sadd(followers_key, follower_id)

    async def remove_follow(self, follower_id: int, followed_id: int):
        """Update cache when a follow relationship is removed."""
        following_key = self.FOLLOWING_KEY.format(user_id=follower_id)
        followers_key = self.FOLLOWERS_KEY.format(user_id=followed_id)
        await self.redis.srem(following_key, followed_id)
        await self.redis.srem(followers_key, follower_id)
