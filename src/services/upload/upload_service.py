"""
Upload Service — Handles the full post upload pipeline.

Flow:
1. Client sends POST /upload with image + metadata
2. Validate request (size, rate limit, auth)
3. Generate post_id (snowflake)
4. Upload image to S3 (or generate pre-signed URL for direct upload)
5. Enqueue image processing event (thumbnail, resize, moderation)
6. Enqueue metadata write event (caption, tags → NoSQL)
7. Return 202 Accepted with post_id
8. Async: consumers process image + write metadata
9. Async: trigger timeline fan-out once post is ACTIVE

Decoupling rationale:
- Upload server is IO-bound (receiving bytes over network)
- Processing server is CPU-bound (image resize, thumbnail gen, ML moderation)
- Different machine types: upload = high-bandwidth NIC, processing = GPU/high-CPU
- If processing fails, the upload is not lost (message stays in queue)
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Optional, List, Tuple
import uuid

from ...models.post import Post, PostStatus, MediaType
from ...models.user import User
from ...storage.object_store import ObjectStoreService, MediaObject
from ...queue.message_queue import MessageQueueProducer


@dataclass
class UploadRequest:
    user_id: int
    image_data: bytes               # Raw image bytes
    caption: Optional[str] = None
    tags: List[str] = None
    location: Optional[str] = None
    media_type: MediaType = MediaType.IMAGE


@dataclass
class UploadResponse:
    post_id: str
    status: str                     # "accepted" or "rejected"
    message: str
    upload_url: Optional[str] = None  # Pre-signed S3 URL if direct upload


class RateLimiter:
    """
    Token bucket rate limiter per user.
    Backed by Redis: rate_limit:{user_id} → remaining tokens.
    """

    MAX_UPLOADS_PER_HOUR = 30
    WINDOW_SECONDS = 3600

    def __init__(self, redis_client):
        self.redis = redis_client

    async def check_rate_limit(self, user_id: int) -> Tuple[bool, int]:
        """Returns (allowed, remaining_tokens)."""
        key = f"rate_limit:upload:{user_id}"
        current = await self.redis.get(key)

        if current is None:
            await self.redis.setex(key, self.WINDOW_SECONDS, self.MAX_UPLOADS_PER_HOUR - 1)
            return True, self.MAX_UPLOADS_PER_HOUR - 1

        remaining = int(current)
        if remaining <= 0:
            return False, 0

        await self.redis.decr(key)
        return True, remaining - 1


class UploadService:
    """
    Orchestrates the upload pipeline.

    Server fleet sizing (from constants):
    - 1M uploads/sec × 500KB = 500 GB/s inbound
    - With pre-signed URLs (direct-to-S3): servers only handle metadata (~1KB)
    - Effective load: 1M × 1KB = 1 GB/s → ~1 host (but need redundancy → ~10-20)
    - Without pre-signed URLs: 500 GB/s ÷ 1.25 GB/s = 400 hosts

    We use pre-signed URLs to avoid routing image bytes through our fleet.
    """

    MAX_IMAGE_SIZE = 10 * 1024 * 1024  # 10 MB

    def __init__(
        self,
        object_store: ObjectStoreService,
        queue_producer: MessageQueueProducer,
        rate_limiter: RateLimiter,
    ):
        self.object_store = object_store
        self.queue = queue_producer
        self.rate_limiter = rate_limiter

    async def handle_upload(self, request: UploadRequest) -> UploadResponse:
        """Main upload handler."""

        # 1. Rate limit check
        allowed, remaining = await self.rate_limiter.check_rate_limit(request.user_id)
        if not allowed:
            return UploadResponse(
                post_id="",
                status="rejected",
                message=f"Rate limit exceeded. Max {RateLimiter.MAX_UPLOADS_PER_HOUR}/hour.",
            )

        # 2. Validate image size
        if len(request.image_data) > self.MAX_IMAGE_SIZE:
            return UploadResponse(
                post_id="",
                status="rejected",
                message=f"Image too large. Max {self.MAX_IMAGE_SIZE // (1024*1024)} MB.",
            )

        # 3. Generate post ID
        post_id = str(uuid.uuid4())

        # 4. Create media object and get pre-signed URL
        media = MediaObject(
            post_id=post_id,
            user_id=request.user_id,
            filename=f"original.{request.media_type.value}",
            content_type=f"image/{request.media_type.value}",
            size_bytes=len(request.image_data),
        )
        upload_url = await self.object_store.generate_upload_url(media)

        # 5. Enqueue image processing event
        await self.queue.send_image_upload_event(
            post_id=post_id,
            user_id=request.user_id,
            s3_key=media.s3_key,
            content_type=media.content_type,
        )

        # 6. Enqueue metadata write event
        await self.queue.send_post_metadata_event(
            post_id=post_id,
            user_id=request.user_id,
            caption=request.caption or "",
            tags=request.tags or [],
        )

        return UploadResponse(
            post_id=post_id,
            status="accepted",
            message="Upload accepted. Processing asynchronously.",
            upload_url=upload_url,
        )

    async def handle_direct_upload(self, request: UploadRequest) -> UploadResponse:
        """
        Alternative: server-side upload (not pre-signed URL).
        Used when client can't do direct-to-S3 (old clients, firewalls).
        """
        post_id = str(uuid.uuid4())

        media = MediaObject(
            post_id=post_id,
            user_id=request.user_id,
            filename=f"original.{request.media_type.value}",
            content_type=f"image/{request.media_type.value}",
            size_bytes=len(request.image_data),
        )

        # Upload image bytes through our server to S3
        # This is the IO-heavy path that requires high-bandwidth hosts
        await self.object_store.s3.put_object(
            Bucket=media.bucket_name,
            Key=media.s3_key,
            Body=request.image_data,
            ContentType=media.content_type,
        )

        # Same queue flow as pre-signed path
        await self.queue.send_image_upload_event(
            post_id=post_id,
            user_id=request.user_id,
            s3_key=media.s3_key,
            content_type=media.content_type,
        )
        await self.queue.send_post_metadata_event(
            post_id=post_id,
            user_id=request.user_id,
            caption=request.caption or "",
            tags=request.tags or [],
        )

        return UploadResponse(
            post_id=post_id,
            status="accepted",
            message="Upload complete. Processing asynchronously.",
        )


class ImageProcessingConsumer:
    """
    Consumes image processing events from the IMAGE_UPLOAD queue.

    Runs on CPU-heavy machines (separate fleet from upload servers).

    Processing steps:
    1. Download original image from S3
    2. Generate thumbnail (150x150)
    3. Generate medium size (600x600)
    4. Run content moderation (ML model)
    5. Upload processed images back to S3
    6. Update post status in DB: PENDING → ACTIVE (or FLAGGED)
    7. ACK the queue message

    If any step fails: NACK → message becomes visible → retry.
    After 3 retries → dead letter queue.
    """

    def __init__(self, s3_client, db_client, queue_consumer):
        self.s3 = s3_client
        self.db = db_client
        self.consumer = queue_consumer

    async def process_message(self, msg):
        payload = msg.payload
        post_id = payload["post_id"]
        user_id = payload["user_id"]
        s3_key = payload["s3_key"]

        try:
            # 1. Download original from S3
            original = await self.s3.get_object(Bucket=f"instagram-media-us-east-1", Key=s3_key)

            # 2. Generate thumbnail (placeholder — real impl uses PIL/OpenCV)
            thumbnail_key = s3_key.replace("original", "thumbnail")
            await self._generate_thumbnail(original["Body"], thumbnail_key)

            # 3. Content moderation (placeholder — real impl uses ML service)
            is_safe = await self._moderate_content(original["Body"])

            # 4. Update post status
            new_status = PostStatus.ACTIVE if is_safe else PostStatus.FLAGGED
            await self.db.update_item(
                TableName="posts",
                Key={"user_id": user_id, "post_id": post_id},
                UpdateExpression="SET #s = :status, thumbnail_url = :thumb",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":status": new_status.value,
                    ":thumb": f"https://cdn.instagram.com/{thumbnail_key}",
                },
            )

            # 5. If active, trigger timeline fan-out
            if new_status == PostStatus.ACTIVE:
                # This will be handled by the timeline service (Phase 3)
                pass

            return True

        except Exception as e:
            if msg.retry_count >= msg.max_retries:
                await self.consumer.send_to_dead_letter(msg)
            raise

    async def _generate_thumbnail(self, image_bytes, output_key: str):
        """Placeholder: In production, use PIL/OpenCV for resize."""
        pass

    async def _moderate_content(self, image_bytes) -> bool:
        """Placeholder: In production, call ML moderation service."""
        return True


class OrphanCleanupJob:
    """
    Cron job that finds and cleans up orphaned S3 objects.

    An orphan is an image in S3 that has no corresponding DB record.
    This happens when:
    - Image uploaded to S3 but metadata queue message failed
    - DB write failed and message went to DLQ but image stayed in S3

    Runs daily. Scans S3 objects older than 24h without DB match.
    """

    ORPHAN_AGE_HOURS = 24

    def __init__(self, s3_client, db_client):
        self.s3 = s3_client
        self.db = db_client

    async def run(self):
        """Scan for and remove orphaned S3 objects."""
        orphans_found = 0
        orphans_deleted = 0

        # List S3 objects (paginated)
        paginator = self.s3.get_paginator("list_objects_v2")
        async for page in paginator.paginate(Bucket="instagram-media-us-east-1"):
            for obj in page.get("Contents", []):
                key = obj["Key"]
                last_modified = obj["LastModified"]

                # Skip recent uploads (still processing)
                age_hours = (datetime.utcnow() - last_modified).total_seconds() / 3600
                if age_hours < self.ORPHAN_AGE_HOURS:
                    continue

                # Extract post_id from key
                parts = key.split("/")
                if len(parts) >= 4:
                    post_id = parts[3]

                    # Check if DB record exists
                    db_record = await self.db.get_item(
                        TableName="posts",
                        Key={"post_id": post_id},
                    )

                    if "Item" not in db_record:
                        orphans_found += 1
                        await self.s3.delete_object(
                            Bucket="instagram-media-us-east-1",
                            Key=key,
                        )
                        orphans_deleted += 1

        return {"orphans_found": orphans_found, "orphans_deleted": orphans_deleted}
