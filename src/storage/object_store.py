"""
Object Store Abstraction — S3 for image/video storage.

Design decisions:
- Images and videos stored in S3, NOT in the database.
- DB only stores the S3 URL reference.
- Tiered storage: S3 Standard (hot) → S3 IA (warm, 30d) → Glacier (cold, 1yr).
- Bucket structure: s3://instagram-media/{region}/{user_id_shard}/{post_id}/{filename}

Storage math:
- 100M posts/day × 500KB avg = 50 TB/day
- 50 TB × 365 = 18.25 PB/year
- With 3x replication (S3 handles internally): still ~18 PB logical
- After 1 year, move to S3 IA: saves ~40% cost
- After 3 years, move to Glacier: saves ~80% cost
"""

from dataclasses import dataclass
from enum import Enum
from typing import Optional
import hashlib


class StorageTier(Enum):
    HOT = "STANDARD"                # S3 Standard — recent posts (<30 days)
    WARM = "STANDARD_IA"            # S3 Infrequent Access (30 days - 1 year)
    COLD = "GLACIER"                # Glacier (>1 year)
    ARCHIVE = "DEEP_ARCHIVE"        # Glacier Deep Archive (>3 years)


# Lifecycle rules for automatic tiering
LIFECYCLE_POLICY = {
    "Rules": [
        {
            "ID": "MoveToIA",
            "Status": "Enabled",
            "Transition": {"Days": 30, "StorageClass": "STANDARD_IA"},
        },
        {
            "ID": "MoveToGlacier",
            "Status": "Enabled",
            "Transition": {"Days": 365, "StorageClass": "GLACIER"},
        },
        {
            "ID": "MoveToDeepArchive",
            "Status": "Enabled",
            "Transition": {"Days": 1095, "StorageClass": "DEEP_ARCHIVE"},
        },
    ]
}


@dataclass
class MediaObject:
    post_id: str
    user_id: int
    filename: str
    content_type: str           # image/jpeg, video/mp4
    size_bytes: int
    region: str = "us-east-1"

    @property
    def s3_key(self) -> str:
        """
        Generate S3 key with user_id sharding.
        Shard prefix prevents S3 hot partition issues.
        """
        shard = hashlib.md5(str(self.user_id).encode()).hexdigest()[:4]
        return f"{self.region}/{shard}/{self.user_id}/{self.post_id}/{self.filename}"

    @property
    def bucket_name(self) -> str:
        return f"instagram-media-{self.region}"


class ObjectStoreService:
    """
    S3 abstraction for media upload/retrieval.

    Upload flow:
    1. Client requests pre-signed URL from Upload Service
    2. Client uploads directly to S3 (bypasses our servers for bandwidth)
    3. S3 triggers event → message queue → post-processing pipeline

    For interview: explain WHY direct-to-S3 upload:
    - Our upload servers handle 1M QPS × 500KB = 500 GB/s
    - That's 4 Tbps of bandwidth through our fleet
    - Direct-to-S3 offloads this entirely to AWS infrastructure
    - Our servers only handle the ~1KB metadata request
    """

    PRESIGNED_URL_EXPIRY = 3600  # 1 hour

    def __init__(self, s3_client, bucket_prefix: str = "instagram-media"):
        self.s3 = s3_client
        self.bucket_prefix = bucket_prefix

    async def generate_upload_url(self, media: MediaObject) -> str:
        """Generate pre-signed URL for direct client upload to S3."""
        url = await self.s3.generate_presigned_url(
            "put_object",
            Params={
                "Bucket": media.bucket_name,
                "Key": media.s3_key,
                "ContentType": media.content_type,
            },
            ExpiresIn=self.PRESIGNED_URL_EXPIRY,
        )
        return url

    async def get_media_url(self, media: MediaObject) -> str:
        """Get CDN URL for media retrieval (not direct S3)."""
        # In production, return CDN URL, not S3 URL
        cdn_domain = f"cdn-{media.region}.instagram.com"
        return f"https://{cdn_domain}/{media.s3_key}"

    async def delete_media(self, media: MediaObject):
        """Delete media from S3 (soft delete in practice — lifecycle handles archival)."""
        await self.s3.delete_object(
            Bucket=media.bucket_name,
            Key=media.s3_key,
        )

    async def check_exists(self, media: MediaObject) -> bool:
        """Check if media exists in S3. Used by orphan cleanup job."""
        try:
            await self.s3.head_object(
                Bucket=media.bucket_name,
                Key=media.s3_key,
            )
            return True
        except Exception:
            return False
