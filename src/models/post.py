"""
Post Model — NoSQL (DynamoDB / Cassandra)
Sharded by user_id so all posts by a user are co-located.
Images stored separately in S3; this stores metadata + text.
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional, List


class PostStatus(Enum):
    PENDING = "pending"         # Uploaded, not yet processed
    PROCESSING = "processing"   # Image processing in progress
    ACTIVE = "active"           # Visible to followers
    DELETED = "deleted"         # Soft deleted
    FLAGGED = "flagged"         # Content moderation flagged


class MediaType(Enum):
    IMAGE = "image"
    VIDEO = "video"
    CAROUSEL = "carousel"       # Multiple images


@dataclass
class Post:
    post_id: str                        # UUID / snowflake
    user_id: int                        # Partition key for sharding
    caption: Optional[str] = None       # Text content
    media_type: MediaType = MediaType.IMAGE
    media_urls: List[str] = field(default_factory=list)     # S3 URLs
    thumbnail_url: Optional[str] = None # Pre-generated thumbnail
    status: PostStatus = PostStatus.PENDING
    like_count: int = 0
    comment_count: int = 0
    location: Optional[str] = None
    tags: List[str] = field(default_factory=list)
    created_at: datetime = field(default_factory=datetime.utcnow)

    @property
    def partition_key(self) -> int:
        """NoSQL partition key = user_id for co-located user posts."""
        return self.user_id

    @property
    def sort_key(self) -> str:
        """Sort key = timestamp#post_id for chronological ordering within partition."""
        return f"{self.created_at.isoformat()}#{self.post_id}"


# DynamoDB Table Schema
POST_TABLE_SCHEMA = {
    "TableName": "posts",
    "KeySchema": [
        {"AttributeName": "user_id", "KeyType": "HASH"},       # Partition key
        {"AttributeName": "sort_key", "KeyType": "RANGE"},      # Sort key
    ],
    "AttributeDefinitions": [
        {"AttributeName": "user_id", "AttributeType": "N"},
        {"AttributeName": "sort_key", "AttributeType": "S"},
        {"AttributeName": "post_id", "AttributeType": "S"},
    ],
    "GlobalSecondaryIndexes": [
        {
            "IndexName": "post_id_index",
            "KeySchema": [
                {"AttributeName": "post_id", "KeyType": "HASH"},
            ],
            "Projection": {"ProjectionType": "ALL"},
        }
    ],
}

# Cassandra equivalent
POST_TABLE_CQL = """
CREATE TABLE posts (
    user_id     BIGINT,
    post_id     TEXT,
    caption     TEXT,
    media_type  TEXT,
    media_urls  LIST<TEXT>,
    thumbnail_url TEXT,
    status      TEXT,
    like_count  BIGINT,
    comment_count BIGINT,
    location    TEXT,
    tags        LIST<TEXT>,
    created_at  TIMESTAMP,
    PRIMARY KEY (user_id, created_at, post_id)
) WITH CLUSTERING ORDER BY (created_at DESC, post_id ASC);

-- Secondary index for direct post lookup
CREATE INDEX ON posts (post_id);
"""
