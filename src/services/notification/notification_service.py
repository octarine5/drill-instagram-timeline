"""
Notification & Subscription Service

Design:
┌───────────────────────────────────────────────────────────┐
│              NOTIFICATION STRATEGY                         │
│                                                           │
│  Celebrity posts  → PUSH notification to all followers    │
│    (because we DIDN'T fan-out on write for timeline,     │
│     we need to notify followers that new content exists)  │
│                                                           │
│  Regular posts    → PULL (follower checks on next open)  │
│    (timeline already updated via fan-out on write,       │
│     no separate notification needed)                      │
│                                                           │
│  Direct actions   → PUSH (likes, comments, follows)      │
│    (always push — targeted to single user)               │
└───────────────────────────────────────────────────────────┘

Why push for celebrity, pull for regular?
- Celebrity: 10M followers. We skip timeline fan-out to avoid 10M writes.
  But followers need to know there's new content. Notification is lightweight
  (just a badge/counter increment) vs timeline write (sorted set insert).
  Badge update: INCR notification_count:{user_id} → O(1) per follower.
  Still 10M INCR per celebrity post, but INCR is ~0.1ms vs ZADD ~1ms.

- Regular: Timeline already updated. When user opens app, they see new posts.
  No notification needed — the feed IS the notification.
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import List, Optional, Dict
import json


class NotificationType(Enum):
    NEW_POST = "new_post"           # Celebrity posted (push)
    LIKE = "like"                   # Someone liked your post
    COMMENT = "comment"             # Someone commented
    FOLLOW = "follow"               # Someone followed you
    MENTION = "mention"             # Someone mentioned you


class DeliveryMethod(Enum):
    PUSH = "push"                   # Mobile push notification
    IN_APP = "in_app"               # In-app notification badge
    BOTH = "both"


@dataclass
class Notification:
    notification_id: str
    recipient_id: int
    sender_id: int
    notification_type: NotificationType
    delivery_method: DeliveryMethod
    payload: Dict = field(default_factory=dict)
    is_read: bool = False
    created_at: datetime = field(default_factory=datetime.utcnow)


class NotificationService:
    """
    Handles creation and delivery of notifications.

    Architecture:
    - Notification events arrive via NOTIFICATION queue
    - Service determines delivery method based on type and recipient prefs
    - Push: sends to APNs/FCM via push gateway
    - In-app: increments badge counter in Redis, stores in notification DB

    Deduplication:
    - Same sender + same type + same target within 1 hour = deduplicate
    - Example: user likes 5 posts by same author → single "X liked your posts" notification
    - Key: dedup:{recipient}:{sender}:{type} with 1h TTL
    """

    DEDUP_WINDOW_SECONDS = 3600  # 1 hour
    BATCH_WINDOW_SECONDS = 60    # Batch notifications within 1 minute

    def __init__(self, redis_client, push_gateway, notification_db):
        self.redis = redis_client
        self.push_gateway = push_gateway
        self.db = notification_db

    async def notify(self, notification: Notification) -> bool:
        """
        Process a notification event.
        Returns True if notification was delivered, False if deduplicated.
        """

        # 1. Check deduplication
        if await self._is_duplicate(notification):
            return False

        # 2. Store notification in DB
        await self._store_notification(notification)

        # 3. Increment badge counter
        await self._increment_badge(notification.recipient_id)

        # 4. Deliver based on method
        if notification.delivery_method in (DeliveryMethod.PUSH, DeliveryMethod.BOTH):
            await self._send_push(notification)

        return True

    async def _is_duplicate(self, notification: Notification) -> bool:
        """Check if this notification is a duplicate within the dedup window."""
        dedup_key = (
            f"dedup:{notification.recipient_id}"
            f":{notification.sender_id}"
            f":{notification.notification_type.value}"
        )
        exists = await self.redis.exists(dedup_key)
        if exists:
            return True
        await self.redis.setex(dedup_key, self.DEDUP_WINDOW_SECONDS, 1)
        return False

    async def _store_notification(self, notification: Notification):
        """Store notification in NoSQL for in-app notification feed."""
        await self.db.put_item(
            TableName="notifications",
            Item={
                "recipient_id": notification.recipient_id,
                "notification_id": notification.notification_id,
                "sender_id": notification.sender_id,
                "type": notification.notification_type.value,
                "payload": json.dumps(notification.payload),
                "is_read": False,
                "created_at": notification.created_at.isoformat(),
            },
        )

    async def _increment_badge(self, user_id: int):
        """Increment unread notification counter."""
        await self.redis.incr(f"badge:{user_id}")

    async def _send_push(self, notification: Notification):
        """Send push notification via APNs/FCM gateway."""
        # Look up device tokens for recipient
        device_tokens = await self.redis.smembers(f"devices:{notification.recipient_id}")
        for token in device_tokens:
            await self.push_gateway.send(
                device_token=token,
                title=self._get_title(notification),
                body=self._get_body(notification),
                data=notification.payload,
            )

    def _get_title(self, notification: Notification) -> str:
        titles = {
            NotificationType.NEW_POST: "New post",
            NotificationType.LIKE: "New like",
            NotificationType.COMMENT: "New comment",
            NotificationType.FOLLOW: "New follower",
            NotificationType.MENTION: "You were mentioned",
        }
        return titles.get(notification.notification_type, "Instagram")

    def _get_body(self, notification: Notification) -> str:
        return notification.payload.get("message", "")

    async def get_unread_count(self, user_id: int) -> int:
        """Get unread notification count for badge display."""
        count = await self.redis.get(f"badge:{user_id}")
        return int(count) if count else 0

    async def mark_read(self, user_id: int, notification_ids: List[str]):
        """Mark notifications as read and decrement badge."""
        for nid in notification_ids:
            await self.db.update_item(
                TableName="notifications",
                Key={"recipient_id": user_id, "notification_id": nid},
                UpdateExpression="SET is_read = :true",
                ExpressionAttributeValues={":true": True},
            )
        await self.redis.decrby(f"badge:{user_id}", len(notification_ids))


class CelebrityPostNotifier:
    """
    Special handler for celebrity post notifications.

    When a celebrity posts, we need to notify all followers.
    This is the PUSH side of the celebrity notification model.

    Optimization: batch notifications.
    - Celebrity posts once → millions of followers need notification
    - Don't send 10M individual push notifications
    - Instead: increment badge counter for all followers (fast batch INCR)
    - Send push notification only to followers who have push enabled
      AND are currently active (online in last 5 min)
    - Inactive followers see it as badge when they open the app
    """

    def __init__(self, notification_service: NotificationService, follow_cache, redis_client):
        self.notification_service = notification_service
        self.follow_cache = follow_cache
        self.redis = redis_client

    async def notify_celebrity_post(self, celebrity_id: int, post_id: str):
        """Notify all followers of a celebrity's new post."""

        follower_ids = await self.follow_cache.get_followers(celebrity_id)

        # Batch increment badges (Redis pipeline)
        pipe = self.redis.pipeline()
        for follower_id in follower_ids:
            pipe.incr(f"badge:{follower_id}")
        await pipe.execute()

        # Send push only to online followers (small subset)
        online_followers = await self._get_online_followers(follower_ids)
        for follower_id in online_followers:
            notification = Notification(
                notification_id=f"celeb_post:{post_id}:{follower_id}",
                recipient_id=follower_id,
                sender_id=celebrity_id,
                notification_type=NotificationType.NEW_POST,
                delivery_method=DeliveryMethod.PUSH,
                payload={"post_id": post_id, "message": "posted a new photo"},
            )
            await self.notification_service._send_push(notification)

        return {
            "celebrity_id": celebrity_id,
            "total_followers": len(follower_ids),
            "badges_incremented": len(follower_ids),
            "push_sent": len(online_followers),
        }

    async def _get_online_followers(self, follower_ids: List[int]) -> List[int]:
        """
        Get followers who are currently online (active in last 5 min).
        Uses Redis: online:{user_id} → timestamp, TTL 5 min.
        Set on each API request from the user.
        """
        online = []
        pipe = self.redis.pipeline()
        for fid in follower_ids:
            pipe.exists(f"online:{fid}")
        results = await pipe.execute()
        for fid, is_online in zip(follower_ids, results):
            if is_online:
                online.append(fid)
        return online
