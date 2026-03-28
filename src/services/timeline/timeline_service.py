"""
Timeline Generation Service — Hybrid Fan-out on Write / Fan-out on Read

Core design:
┌───────────────────────────────────────────────────────────────┐
│                    TIMELINE GENERATION                        │
│                                                               │
│  Regular User posts → FAN-OUT ON WRITE (push to followers)   │
│  Celebrity posts    → FAN-OUT ON READ  (compute on demand)   │
│  Inactive followers → SKIP pre-generation                    │
│                                                               │
│  At read time: merge(push_timeline, pull_celebrity_posts)    │
└───────────────────────────────────────────────────────────────┘

Why hybrid?
- Pure push: Celebrity with 10M followers → 10M writes per post. Too slow.
  At 1M uploads/s, if 1% are celebrities with avg 1M followers each:
  10K × 1M = 10B timeline writes/s. Impossible.

- Pure pull: Every timeline read requires fetching from all followed users.
  User follows 200 people → 200 DB lookups per timeline load.
  At 100M read QPS: 20B DB lookups/s. Also impossible.

- Hybrid: Push for regular users (fast, bounded fan-out), pull only for
  celebrity posts (small number per user, cached aggressively).
"""

from datetime import datetime, timedelta
from typing import List, Optional, Set
from dataclasses import dataclass

from ...models.user import User, UserTier, CELEBRITY_FOLLOWER_THRESHOLD
from ...models.post import Post, PostStatus
from ...models.timeline import (
    TimelineEntry, TimelineCache,
    MAX_TIMELINE_SIZE, TIMELINE_PAGE_SIZE, CELEBRITY_MERGE_LIMIT,
)
from ...models.follow import FollowRedisCache


INACTIVE_DAYS = 30


@dataclass
class TimelinePage:
    """A page of timeline results returned to the client."""
    entries: List[TimelineEntry]
    has_more: bool
    next_offset: int


class FanOutOnWriteService:
    """
    When a regular user creates a post, push it to all active followers' timelines.

    Flow:
    1. Post becomes ACTIVE (after image processing)
    2. Timeline fanout message consumed from queue
    3. Look up all followers of the author
    4. For each ACTIVE follower: ZADD to their timeline sorted set in Redis
    5. Skip inactive followers (no login in 30+ days)

    Performance:
    - Average user has ~200 followers
    - 1M posts/s × 200 followers = 200M timeline writes/s (worst case)
    - But only ~10% of posts are from users with >100 followers
    - Effective: ~50M timeline writes/s → sharded across Redis cluster

    Optimization: batch ZADD using Redis pipeline.
    """

    def __init__(
        self,
        timeline_cache: TimelineCache,
        follow_cache: FollowRedisCache,
        user_db,
        post_db,
    ):
        self.timeline_cache = timeline_cache
        self.follow_cache = follow_cache
        self.user_db = user_db
        self.post_db = post_db

    async def fan_out(self, post_id: str, author_id: int):
        """Push post to all active followers' timelines."""

        # 1. Check if author is celebrity — if so, skip fan-out
        author = await self._get_user(author_id)
        if author and author.is_celebrity():
            # Celebrity posts handled by fan-out on read
            return {"skipped": True, "reason": "celebrity"}

        # 2. Get all followers
        follower_ids = await self.follow_cache.get_followers(author_id)
        if not follower_ids:
            # Cache miss — load from SQL
            follower_ids = await self._load_followers_from_sql(author_id)

        # 3. Get post data for timeline entry
        post = await self._get_post(post_id, author_id)
        if not post or post.status != PostStatus.ACTIVE:
            return {"skipped": True, "reason": "post_not_active"}

        entry = TimelineEntry.from_post(post_id, author_id, post.created_at)

        # 4. Fan out to active followers (batch)
        pushed_count = 0
        skipped_inactive = 0

        # Process in batches to avoid overwhelming Redis
        batch_size = 1000
        for i in range(0, len(follower_ids), batch_size):
            batch = follower_ids[i:i + batch_size]

            # Check activity status (batch lookup)
            active_followers = await self._filter_active_followers(batch)

            for follower_id in active_followers:
                await self.timeline_cache.push_post(follower_id, entry)
                pushed_count += 1

            skipped_inactive += len(batch) - len(active_followers)

        return {
            "post_id": post_id,
            "author_id": author_id,
            "total_followers": len(follower_ids),
            "pushed": pushed_count,
            "skipped_inactive": skipped_inactive,
        }

    async def _get_user(self, user_id: int) -> Optional[User]:
        """Fetch user from cache/DB."""
        # In production: check Redis user cache first, then SQL
        pass

    async def _get_post(self, post_id: str, user_id: int) -> Optional[Post]:
        """Fetch post from cache/DB."""
        pass

    async def _load_followers_from_sql(self, user_id: int) -> List[int]:
        """Fallback: load followers from SQL when cache misses."""
        pass

    async def _filter_active_followers(self, follower_ids: List[int]) -> List[int]:
        """
        Filter out inactive followers.
        Uses Redis bitmap or user cache for fast batch lookup.

        Key: user_active:{user_id} → last_active timestamp
        If timestamp > 30 days ago → inactive → skip.
        """
        # In production: MGET from Redis user_active keys
        # Return only active user IDs
        return follower_ids  # Placeholder: assume all active


class FanOutOnReadService:
    """
    At timeline read time, fetch recent posts from celebrities the user follows.

    Flow:
    1. User requests timeline page
    2. Get pre-pushed posts from Redis timeline (fan-out on write results)
    3. Get list of celebrities user follows
    4. For each celebrity: fetch their N most recent posts
    5. Merge + sort by timestamp
    6. Return combined page

    Why this is fast:
    - User follows ~5-10 celebrities (out of 200 follows)
    - Each celebrity's recent posts are heavily cached (hot data)
    - Merge of 10 × 5 = 50 posts is trivial

    Caching:
    - Celebrity recent posts cached in Redis: celeb_posts:{user_id} → sorted set
    - TTL: 5 minutes (celebrities post frequently, cache refreshes fast)
    - Cache hit rate: >99% (millions of users pulling same celebrity posts)
    """

    CELEBRITY_POSTS_CACHE_KEY = "celeb_posts:{user_id}"
    CELEBRITY_POSTS_TTL = 300  # 5 minutes

    def __init__(
        self,
        timeline_cache: TimelineCache,
        follow_cache: FollowRedisCache,
        redis_client,
        post_db,
    ):
        self.timeline_cache = timeline_cache
        self.follow_cache = follow_cache
        self.redis = redis_client
        self.post_db = post_db

    async def get_celebrity_posts(self, user_id: int) -> List[TimelineEntry]:
        """Fetch recent posts from celebrities this user follows."""

        # 1. Get all users this person follows
        following_ids = await self.follow_cache.get_following(user_id)

        # 2. Filter to celebrities only
        celebrity_ids = await self._filter_celebrities(following_ids)

        # 3. For each celebrity, get cached recent posts
        celebrity_entries = []
        for celeb_id in celebrity_ids:
            posts = await self._get_cached_celebrity_posts(celeb_id)
            celebrity_entries.extend(posts)

        # 4. Sort by timestamp descending, limit
        celebrity_entries.sort(key=lambda e: e.timestamp, reverse=True)
        return celebrity_entries[:CELEBRITY_MERGE_LIMIT]

    async def _filter_celebrities(self, user_ids: List[int]) -> List[int]:
        """Filter list to only celebrity users. Uses user cache."""
        # In production: batch lookup user.tier from Redis cache
        # Return only those with tier == CELEBRITY
        return []  # Placeholder

    async def _get_cached_celebrity_posts(self, celeb_id: int) -> List[TimelineEntry]:
        """Get celebrity's recent posts from cache, or load from DB."""
        cache_key = self.CELEBRITY_POSTS_CACHE_KEY.format(user_id=celeb_id)
        cached = await self.redis.zrevrange(cache_key, 0, 19, withscores=True)

        if cached:
            entries = []
            for member, score in cached:
                post_id = member
                entries.append(TimelineEntry(
                    post_id=post_id,
                    author_id=celeb_id,
                    timestamp=score,
                    score=score,
                ))
            return entries

        # Cache miss — load from DB and populate cache
        return await self._load_and_cache_celebrity_posts(celeb_id)

    async def _load_and_cache_celebrity_posts(self, celeb_id: int) -> List[TimelineEntry]:
        """Load celebrity posts from DB and populate cache."""
        # Query posts table: WHERE user_id = celeb_id ORDER BY created_at DESC LIMIT 20
        # Populate Redis sorted set with 5-minute TTL
        return []  # Placeholder


class TimelineService:
    """
    Main timeline service — merges fan-out-on-write and fan-out-on-read results.

    This is the entry point for GET /api/v1/timeline requests.
    Runs on the BROWSE server fleet (separate from upload fleet).
    """

    def __init__(
        self,
        timeline_cache: TimelineCache,
        fan_out_read: FanOutOnReadService,
    ):
        self.timeline_cache = timeline_cache
        self.fan_out_read = fan_out_read

    async def get_timeline(
        self, user_id: int, offset: int = 0, limit: int = TIMELINE_PAGE_SIZE
    ) -> TimelinePage:
        """
        Get a page of the user's timeline.

        Steps:
        1. Fetch pre-pushed entries from Redis (fan-out on write)
        2. Fetch celebrity posts (fan-out on read)
        3. Merge and sort by timestamp
        4. Return requested page
        """

        # 1. Get pre-pushed timeline entries
        pushed_entries = await self.timeline_cache.get_timeline_page(
            user_id, offset=0, limit=MAX_TIMELINE_SIZE
        )

        # 2. Get celebrity posts (fan-out on read)
        celebrity_entries = await self.fan_out_read.get_celebrity_posts(user_id)

        # 3. Merge
        all_entries = pushed_entries + celebrity_entries

        # 4. Deduplicate (same post could appear in both)
        seen = set()
        unique_entries = []
        for entry in all_entries:
            if entry.post_id not in seen:
                seen.add(entry.post_id)
                unique_entries.append(entry)

        # 5. Sort by timestamp descending
        unique_entries.sort(key=lambda e: e.timestamp, reverse=True)

        # 6. Paginate
        page_entries = unique_entries[offset:offset + limit]
        has_more = len(unique_entries) > offset + limit

        return TimelinePage(
            entries=page_entries,
            has_more=has_more,
            next_offset=offset + limit if has_more else -1,
        )
