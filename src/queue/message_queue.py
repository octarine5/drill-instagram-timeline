"""
Message Queue Abstraction — SQS / Kafka

Two separate queues for upload pipeline:
1. image_queue: Image upload events → S3 writer + image processing
2. post_queue: Post metadata events → NoSQL writer

Why two queues (not one)?
- Image processing (resize, thumbnail, moderation) is slow (~2-5s)
- Post metadata write is fast (~10ms)
- Single queue would block metadata writes behind image processing
- Separate queues allow independent scaling and failure isolation

Consistency guarantee:
- Producer writes to BOTH queues atomically (or uses transactional outbox)
- Each consumer ACKs only after successful write to storage
- Failed messages → dead letter queue after 3 retries
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional, Dict, Any
import json
import uuid


class QueueType(Enum):
    IMAGE_UPLOAD = "image-upload-queue"
    POST_METADATA = "post-metadata-queue"
    TIMELINE_FANOUT = "timeline-fanout-queue"
    NOTIFICATION = "notification-queue"
    DEAD_LETTER = "dead-letter-queue"


@dataclass
class QueueMessage:
    message_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    queue_type: QueueType = QueueType.POST_METADATA
    payload: Dict[str, Any] = field(default_factory=dict)
    retry_count: int = 0
    max_retries: int = 3
    created_at: datetime = field(default_factory=datetime.utcnow)
    visibility_timeout: int = 30  # seconds

    def to_json(self) -> str:
        return json.dumps({
            "message_id": self.message_id,
            "queue_type": self.queue_type.value,
            "payload": self.payload,
            "retry_count": self.retry_count,
            "created_at": self.created_at.isoformat(),
        })

    @classmethod
    def from_json(cls, data: str) -> "QueueMessage":
        d = json.loads(data)
        return cls(
            message_id=d["message_id"],
            queue_type=QueueType(d["queue_type"]),
            payload=d["payload"],
            retry_count=d["retry_count"],
            created_at=datetime.fromisoformat(d["created_at"]),
        )


class MessageQueueProducer:
    """
    Produces messages to SQS/Kafka queues.

    Upload flow:
    1. Upload service receives POST request
    2. Validates and extracts image + metadata
    3. Sends image event to IMAGE_UPLOAD queue
    4. Sends metadata event to POST_METADATA queue
    5. Returns 202 Accepted to client (async processing)
    """

    def __init__(self, queue_client):
        self.client = queue_client

    async def send_image_upload_event(self, post_id: str, user_id: int,
                                       s3_key: str, content_type: str) -> str:
        msg = QueueMessage(
            queue_type=QueueType.IMAGE_UPLOAD,
            payload={
                "post_id": post_id,
                "user_id": user_id,
                "s3_key": s3_key,
                "content_type": content_type,
                "action": "process_image",
            },
        )
        await self.client.send_message(
            QueueUrl=QueueType.IMAGE_UPLOAD.value,
            MessageBody=msg.to_json(),
        )
        return msg.message_id

    async def send_post_metadata_event(self, post_id: str, user_id: int,
                                        caption: str, tags: list) -> str:
        msg = QueueMessage(
            queue_type=QueueType.POST_METADATA,
            payload={
                "post_id": post_id,
                "user_id": user_id,
                "caption": caption,
                "tags": tags,
                "action": "write_metadata",
            },
        )
        await self.client.send_message(
            QueueUrl=QueueType.POST_METADATA.value,
            MessageBody=msg.to_json(),
        )
        return msg.message_id

    async def send_timeline_fanout_event(self, post_id: str, user_id: int) -> str:
        msg = QueueMessage(
            queue_type=QueueType.TIMELINE_FANOUT,
            payload={
                "post_id": post_id,
                "user_id": user_id,
                "action": "fanout_write",
            },
        )
        await self.client.send_message(
            QueueUrl=QueueType.TIMELINE_FANOUT.value,
            MessageBody=msg.to_json(),
        )
        return msg.message_id


class MessageQueueConsumer:
    """
    Consumes messages from queues.

    Critical: ACK only after successful processing.
    If processing fails:
    1. Message becomes visible again after visibility_timeout
    2. retry_count incremented
    3. After max_retries → move to dead letter queue
    """

    def __init__(self, queue_client, queue_type: QueueType):
        self.client = queue_client
        self.queue_type = queue_type

    async def receive_messages(self, max_messages: int = 10) -> list:
        response = await self.client.receive_message(
            QueueUrl=self.queue_type.value,
            MaxNumberOfMessages=max_messages,
            VisibilityTimeout=30,
            WaitTimeSeconds=20,  # Long polling
        )
        messages = response.get("Messages", [])
        return [QueueMessage.from_json(m["Body"]) for m in messages]

    async def ack_message(self, receipt_handle: str):
        """ACK = delete from queue. Only call after successful processing."""
        await self.client.delete_message(
            QueueUrl=self.queue_type.value,
            ReceiptHandle=receipt_handle,
        )

    async def send_to_dead_letter(self, msg: QueueMessage):
        """Move failed message to DLQ for manual investigation."""
        msg.queue_type = QueueType.DEAD_LETTER
        await self.client.send_message(
            QueueUrl=QueueType.DEAD_LETTER.value,
            MessageBody=msg.to_json(),
        )
