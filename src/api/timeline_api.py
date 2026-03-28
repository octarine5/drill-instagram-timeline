"""
Timeline API — REST endpoints for timeline browsing.

Routes:
  GET /api/v1/timeline                  — Get user's home timeline
  GET /api/v1/timeline/user/:user_id    — Get a specific user's posts

This runs on the BROWSE server fleet (separate from upload fleet).
"""

from dataclasses import dataclass
from typing import Optional


@dataclass
class APIResponse:
    status_code: int
    body: dict


class TimelineAPI:
    """Timeline browsing endpoints."""

    def __init__(self, timeline_service):
        self.timeline_service = timeline_service

    async def get_home_timeline(
        self, user_id: int, offset: int = 0, limit: int = 20
    ) -> APIResponse:
        """
        GET /api/v1/timeline?offset=0&limit=20

        Response (200):
        {
            "posts": [
                {
                    "post_id": "uuid",
                    "author_id": 123,
                    "author_name": "alice",
                    "caption": "...",
                    "media_url": "https://cdn.../image.jpg",
                    "thumbnail_url": "https://cdn.../thumb.jpg",
                    "like_count": 42,
                    "comment_count": 5,
                    "created_at": "2025-01-01T00:00:00Z"
                }
            ],
            "has_more": true,
            "next_offset": 20
        }

        Latency target: p50 < 50ms, p99 < 200ms
        - Redis cache hit: ~1-2ms
        - Celebrity merge: ~5-10ms
        - Post hydration (fetch full post data): ~10-20ms
        - Total: ~20-30ms typical
        """
        page = await self.timeline_service.get_timeline(user_id, offset, limit)

        # Hydrate entries with full post data
        posts = []
        for entry in page.entries:
            # In production: batch fetch post details from cache/DB
            posts.append({
                "post_id": entry.post_id,
                "author_id": entry.author_id,
                "timestamp": entry.timestamp,
                "score": entry.score,
            })

        return APIResponse(status_code=200, body={
            "posts": posts,
            "has_more": page.has_more,
            "next_offset": page.next_offset,
        })
