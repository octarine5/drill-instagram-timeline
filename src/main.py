"""
FastAPI entry point for the instagram-timeline service.

This is deployment scaffolding: it wires the existing service classes
(UploadService, TimelineService, NotificationService, ...) to in-memory
implementations of the redis / db / queue / s3 / push-gateway interfaces
they take as constructor args.

Per IMPLEMENTATION_PLAN.md the production-intended backends are Cassandra,
PostgreSQL, Redis, Kafka, and S3. Those are aspirational — see DEPLOY.md.

Routes (mirroring src/api/upload_api.py and src/api/timeline_api.py):
  GET  /health
  POST /posts                          -- create post (pre-signed upload)
  POST /posts/direct                   -- direct upload (bytes in body, b64)
  GET  /posts/{post_id}/status         -- upload/processing status
  GET  /timeline/{user_id}             -- home timeline page
  POST /follows                        -- follow a user
  POST /users                          -- register a user (so timelines work)
"""

from __future__ import annotations

import base64
import logging
import os
from typing import List, Optional

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from .api.timeline_api import TimelineAPI
from .api.upload_api import UploadAPI
from .inmemory_clients import (
    InMemoryDB,
    InMemoryPushGateway,
    InMemoryQueue,
    InMemoryRedis,
    InMemoryS3,
)
from .models.follow import FollowRedisCache
from .models.post import MediaType
from .models.timeline import TimelineCache, TimelineEntry
from .models.user import User, UserTier
from .monitoring.health import HealthCheckService
from .queue.message_queue import MessageQueueProducer
from .services.notification.notification_service import NotificationService
from .services.timeline.timeline_service import (
    FanOutOnReadService,
    FanOutOnWriteService,
    TimelineService,
)
from .services.upload.upload_service import (
    RateLimiter,
    UploadRequest,
    UploadService,
)
from .storage.object_store import ObjectStoreService


logger = logging.getLogger("instagram_timeline")
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))


# ---------- Wire everything ----------------------------------------------

redis = InMemoryRedis()
db = InMemoryDB()
queue_client = InMemoryQueue()
s3 = InMemoryS3()
push_gateway = InMemoryPushGateway()

# Caches that wrap redis
timeline_cache = TimelineCache(redis)
follow_cache = FollowRedisCache(redis)

# Upload pipeline
object_store = ObjectStoreService(s3)
queue_producer = MessageQueueProducer(queue_client)
rate_limiter = RateLimiter(redis)
upload_service = UploadService(object_store, queue_producer, rate_limiter)

# Timeline pipeline
fan_out_read = FanOutOnReadService(timeline_cache, follow_cache, redis, db)
fan_out_write = FanOutOnWriteService(timeline_cache, follow_cache, db, db)
timeline_service = TimelineService(timeline_cache, fan_out_read)

# Notification (instantiated for completeness; no routes wired by default)
notification_service = NotificationService(redis, push_gateway, db)

# API wrappers
upload_api = UploadAPI(upload_service)
timeline_api = TimelineAPI(timeline_service)
health_service = HealthCheckService(redis, db, queue_client)


# In-memory user registry — minimal, just enough to make follow + fan-out
# behave. Real impl would live in PostgreSQL via `users` table.
_users: dict = {}


# ---------- FastAPI app ---------------------------------------------------

app = FastAPI(
    title="instagram-timeline",
    description=(
        "Instagram-style timeline service (upload + fan-out + read). "
        "Deployment scaffolding wraps the framework-agnostic service "
        "classes with in-memory backends. See DEPLOY.md."
    ),
    version="0.1.0",
)


# ---------- Schemas -------------------------------------------------------

class CreatePostRequest(BaseModel):
    user_id: int
    caption: Optional[str] = None
    tags: List[str] = []
    location: Optional[str] = None
    media_type: str = "image"


class DirectUploadRequest(CreatePostRequest):
    # base64-encoded image bytes (so we can keep the body JSON)
    image_b64: str = ""


class CreateUserRequest(BaseModel):
    user_id: int
    username: str
    email: str
    display_name: str
    tier: str = "regular"          # "regular" or "celebrity"
    follower_count: int = 0


class FollowRequest(BaseModel):
    follower_id: int
    followed_id: int


# ---------- Routes --------------------------------------------------------

@app.get("/health")
async def health() -> dict:
    """Liveness + dependency probe. All deps are in-memory so always healthy."""
    statuses = await health_service.check_all()
    overall = all(s.healthy for s in statuses.values())
    return {
        "status": "ok" if overall else "degraded",
        "checks": {
            name: {"healthy": s.healthy, "details": s.details}
            for name, s in statuses.items()
        },
    }


@app.post("/users", status_code=201)
async def create_user(req: CreateUserRequest) -> dict:
    """Register a user in the in-memory registry.

    Not part of the original API surface, but required so that follow/fan-out
    have something to look up. Production would have a separate user service.
    """
    user = User(
        user_id=req.user_id,
        username=req.username,
        email=req.email,
        display_name=req.display_name,
        tier=UserTier(req.tier),
        follower_count=req.follower_count,
    )
    _users[req.user_id] = user
    return {"user_id": user.user_id, "username": user.username}


@app.post("/follows", status_code=201)
async def follow(req: FollowRequest) -> dict:
    """Create a follow edge (updates the Redis adjacency cache)."""
    await follow_cache.add_follow(req.follower_id, req.followed_id)
    return {"follower_id": req.follower_id, "followed_id": req.followed_id}


@app.post("/posts", status_code=202)
async def create_post(req: CreatePostRequest) -> dict:
    """POST /posts -- pre-signed upload flow (UploadAPI.create_post)."""
    response = await upload_api.create_post(
        request_body=req.model_dump(exclude={"user_id"}),
        user_id=req.user_id,
    )
    if response.status_code >= 400:
        raise HTTPException(status_code=response.status_code, detail=response.body)

    # Best-effort fan-out so the timeline is non-empty for smoke tests.
    # In production this would happen asynchronously after image processing
    # marks the post ACTIVE (via the IMAGE_UPLOAD queue consumer).
    post_id = response.body.get("post_id")
    if post_id:
        await _eager_fanout(post_id, req.user_id)

    return response.body


@app.post("/posts/direct", status_code=202)
async def create_post_direct(req: DirectUploadRequest) -> dict:
    """POST /posts/direct -- server-side upload path."""
    image_bytes = b""
    if req.image_b64:
        try:
            image_bytes = base64.b64decode(req.image_b64)
        except Exception:
            raise HTTPException(status_code=400, detail="invalid image_b64")

    upload_req = UploadRequest(
        user_id=req.user_id,
        image_data=image_bytes,
        caption=req.caption,
        tags=req.tags,
        location=req.location,
        media_type=MediaType(req.media_type),
    )
    result = await upload_service.handle_direct_upload(upload_req)
    if result.status == "rejected":
        raise HTTPException(status_code=429, detail=result.message)

    await _eager_fanout(result.post_id, req.user_id)

    return {
        "post_id": result.post_id,
        "status": result.status,
        "message": result.message,
    }


@app.get("/posts/{post_id}/status")
async def post_status(post_id: str) -> dict:
    response = await upload_api.get_upload_status(post_id)
    return response.body


@app.get("/timeline/{user_id}")
async def get_timeline(user_id: int, offset: int = 0, limit: int = 20) -> dict:
    response = await timeline_api.get_home_timeline(user_id, offset=offset, limit=limit)
    return response.body


# ---------- Helpers -------------------------------------------------------

async def _eager_fanout(post_id: str, author_id: int) -> None:
    """Synchronously push the new post to all known followers' timelines.

    This short-circuits the production pipeline (image queue -> processing ->
    fanout queue -> FanOutOnWriteService) so the in-memory deployment has a
    visible timeline immediately. Safe because all state is in-memory.
    """
    from datetime import datetime

    entry = TimelineEntry.from_post(post_id, author_id, datetime.utcnow())
    follower_ids = await follow_cache.get_followers(author_id)
    for follower_id in follower_ids:
        try:
            await timeline_cache.push_post(int(follower_id), entry)
        except (TypeError, ValueError):
            continue
