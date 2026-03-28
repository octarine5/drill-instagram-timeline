"""
User Model — SQL (PostgreSQL)
Sharded by user_id for horizontal scaling.
Stores core identity; friend/follow relationships are separate.
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional


class UserStatus(Enum):
    ACTIVE = "active"
    INACTIVE = "inactive"       # No login in 30+ days
    SUSPENDED = "suspended"


class UserTier(Enum):
    REGULAR = "regular"         # Fan-out on write for timeline
    CELEBRITY = "celebrity"     # Fan-out on read (>100K followers)


# Threshold for celebrity classification
CELEBRITY_FOLLOWER_THRESHOLD = 100_000


@dataclass
class User:
    user_id: int                        # Primary key, snowflake ID
    username: str                       # Unique, indexed
    email: str                          # Unique, indexed
    display_name: str
    bio: Optional[str] = None
    profile_image_url: Optional[str] = None
    status: UserStatus = UserStatus.ACTIVE
    tier: UserTier = UserTier.REGULAR
    follower_count: int = 0
    following_count: int = 0
    post_count: int = 0
    last_active_at: Optional[datetime] = None
    created_at: datetime = field(default_factory=datetime.utcnow)

    def is_celebrity(self) -> bool:
        return self.follower_count >= CELEBRITY_FOLLOWER_THRESHOLD

    def is_active(self, inactive_days: int = 30) -> bool:
        if self.last_active_at is None:
            return False
        delta = datetime.utcnow() - self.last_active_at
        return delta.days < inactive_days

    @property
    def shard_key(self) -> int:
        """Shard by user_id for co-located reads."""
        return self.user_id


# SQL Schema (PostgreSQL)
USER_TABLE_DDL = """
CREATE TABLE users (
    user_id         BIGINT PRIMARY KEY,
    username        VARCHAR(64) UNIQUE NOT NULL,
    email           VARCHAR(256) UNIQUE NOT NULL,
    display_name    VARCHAR(128) NOT NULL,
    bio             TEXT,
    profile_image_url VARCHAR(512),
    status          VARCHAR(16) NOT NULL DEFAULT 'active',
    tier            VARCHAR(16) NOT NULL DEFAULT 'regular',
    follower_count  BIGINT NOT NULL DEFAULT 0,
    following_count BIGINT NOT NULL DEFAULT 0,
    post_count      BIGINT NOT NULL DEFAULT 0,
    last_active_at  TIMESTAMP,
    created_at      TIMESTAMP NOT NULL DEFAULT NOW()
);

-- Indexes for common queries
CREATE INDEX idx_users_username ON users(username);
CREATE INDEX idx_users_status ON users(status);
CREATE INDEX idx_users_tier ON users(tier);
CREATE INDEX idx_users_last_active ON users(last_active_at);
"""
