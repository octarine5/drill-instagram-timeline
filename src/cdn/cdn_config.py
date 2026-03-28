"""
CDN & Regional Fleet Configuration

CDN Strategy:
- All static media (images, thumbnails, videos) served via CDN
- CDN offloads 85% of read traffic from origin servers
- Edge locations in all major regions
- Cache-Control headers set for optimal TTL

Regional Fleet:
- 5 primary regions (US-East, US-West, EU-West, AP-Southeast, AP-Northeast)
- Each region has independent upload + browse fleets
- Cross-region replication for data durability
- Users routed to nearest region via GeoDNS

Why separate regions?
- Latency: user in Tokyo shouldn't hit US-East for timeline browse
- Compliance: EU data may need to stay in EU (GDPR)
- Blast radius: regional failure doesn't take down global service
"""

from dataclasses import dataclass, field
from typing import Dict, List
from enum import Enum


class Region(Enum):
    US_EAST = "us-east-1"
    US_WEST = "us-west-2"
    EU_WEST = "eu-west-1"
    AP_SOUTHEAST = "ap-southeast-1"
    AP_NORTHEAST = "ap-northeast-1"


@dataclass
class CDNConfig:
    """CloudFront / Akamai CDN configuration."""

    # Cache behavior for different content types
    cache_behaviors: Dict[str, dict] = field(default_factory=lambda: {
        # Images: long cache, immutable content
        "/media/images/*": {
            "ttl_seconds": 86400 * 365,     # 1 year (content-addressable URLs)
            "compress": True,
            "cache_policy": "CachingOptimized",
            "origin": "s3-media",
        },
        # Thumbnails: same as images
        "/media/thumbnails/*": {
            "ttl_seconds": 86400 * 365,
            "compress": True,
            "cache_policy": "CachingOptimized",
            "origin": "s3-media",
        },
        # Profile images: shorter TTL (users change them)
        "/media/profiles/*": {
            "ttl_seconds": 3600,            # 1 hour
            "compress": True,
            "cache_policy": "CachingOptimized",
            "origin": "s3-media",
        },
        # API responses: no CDN cache (dynamic)
        "/api/*": {
            "ttl_seconds": 0,
            "compress": True,
            "cache_policy": "CachingDisabled",
            "origin": "api-gateway",
        },
    })

    # CDN offload targets
    target_offload_ratio: float = 0.85      # 85% of read traffic served by CDN
    estimated_cache_hit_rate: float = 0.90   # 90% cache hit rate

    # Cost: ~$0.085/GB for CDN vs ~$0.09/GB for origin
    # At 10 TB/s total read bandwidth:
    # CDN serves: 8.5 TB/s → ~$0.085 × 8.5 × 10^6 = ~$722K/hour
    # Origin serves: 1.5 TB/s → needs ~1,200 hosts (already calculated)


@dataclass
class RegionalFleet:
    """Configuration for a regional server fleet."""
    region: Region
    upload_hosts: int           # IO-bound upload servers
    processing_hosts: int       # CPU-bound image processing
    browse_hosts: int           # Cache-heavy timeline serving
    redis_nodes: int            # Cache cluster
    db_shards: int              # Database shard nodes


# Fleet allocation by region (proportional to user base)
REGIONAL_FLEETS: Dict[Region, RegionalFleet] = {
    Region.US_EAST: RegionalFleet(
        region=Region.US_EAST,
        upload_hosts=80,        # 40% of global upload traffic
        processing_hosts=160,
        browse_hosts=480,       # 40% of 1,200 origin hosts
        redis_nodes=80,
        db_shards=400,
    ),
    Region.US_WEST: RegionalFleet(
        region=Region.US_WEST,
        upload_hosts=40,        # 20%
        processing_hosts=80,
        browse_hosts=240,
        redis_nodes=40,
        db_shards=200,
    ),
    Region.EU_WEST: RegionalFleet(
        region=Region.EU_WEST,
        upload_hosts=40,        # 20%
        processing_hosts=80,
        browse_hosts=240,
        redis_nodes=40,
        db_shards=200,
    ),
    Region.AP_SOUTHEAST: RegionalFleet(
        region=Region.AP_SOUTHEAST,
        upload_hosts=20,        # 10%
        processing_hosts=40,
        browse_hosts=120,
        redis_nodes=20,
        db_shards=112,
    ),
    Region.AP_NORTHEAST: RegionalFleet(
        region=Region.AP_NORTHEAST,
        upload_hosts=20,        # 10%
        processing_hosts=40,
        browse_hosts=120,
        redis_nodes=20,
        db_shards=112,
    ),
}


class LoadBalancer:
    """
    Fleet routing logic.

    Request routing:
    1. GeoDNS → nearest regional endpoint
    2. L7 load balancer → route by path:
       - /api/v1/upload/*     → upload fleet
       - /api/v1/timeline/*   → browse fleet
       - /api/v1/user/*       → user service fleet
    3. Within fleet → least-connections balancing

    Why separate upload and browse fleets?
    - Upload: IO-bound (high bandwidth NIC, moderate CPU)
    - Browse: Memory-bound (large Redis cache, moderate bandwidth)
    - Different scaling dimensions → different instance types
    - Upload can use c5n (network optimized)
    - Browse can use r5 (memory optimized)
    """

    ROUTE_MAP = {
        "/api/v1/upload": "upload_fleet",
        "/api/v1/timeline": "browse_fleet",
        "/api/v1/user": "user_fleet",
        "/api/v1/notification": "notification_fleet",
    }

    def __init__(self, region: Region):
        self.region = region
        self.fleet_config = REGIONAL_FLEETS[region]

    def route_request(self, path: str) -> str:
        """Determine which fleet pool handles this request."""
        for prefix, fleet in self.ROUTE_MAP.items():
            if path.startswith(prefix):
                return fleet
        return "browse_fleet"  # Default


class CacheHierarchy:
    """
    Multi-level cache for minimizing DB load.

    L1: Local in-process cache (per host)
        - Size: 1 GB per host
        - TTL: 60 seconds
        - Contents: hot post data, user profiles
        - Hit rate: ~60%

    L2: Redis cluster (shared regional cache)
        - Size: 100+ nodes × 64 GB = 6.4 TB per region
        - TTL: varies by content type
        - Contents: timelines, follow lists, celebrity posts, counters
        - Hit rate: ~95% (after L1 miss)

    L3: Database (NoSQL for posts, SQL for users/follows)
        - Only hit on L1 + L2 cache miss
        - Expected: ~2% of total requests reach DB
        - At 100M QPS: ~2M QPS to DB (manageable with sharding)

    Cache invalidation:
    - Write-through for critical data (post status, follow changes)
    - TTL-based for less critical data (user profiles, counters)
    - Pub/sub for cross-region invalidation (Redis Streams)
    """

    L1_SIZE_MB = 1024           # 1 GB local cache per host
    L1_TTL_SECONDS = 60
    L1_HIT_RATE = 0.60

    L2_TTL_MAP = {
        "timeline": 7 * 86400,         # 7 days
        "celebrity_posts": 300,         # 5 minutes
        "user_profile": 3600,           # 1 hour
        "follow_list": 86400,           # 24 hours
        "post_data": 86400,             # 24 hours
        "notification_badge": None,     # No TTL (explicit invalidation)
    }
    L2_HIT_RATE = 0.95

    # Overall: 1 - (1-0.60) × (1-0.95) = 98% hit rate before DB
    EFFECTIVE_CACHE_HIT_RATE = 1 - (1 - L1_HIT_RATE) * (1 - L2_HIT_RATE)

    def __init__(self, local_cache, redis_client, db_client):
        self.l1 = local_cache
        self.l2 = redis_client
        self.db = db_client

    async def get(self, key: str, category: str):
        """Multi-level cache lookup."""
        # L1
        value = self.l1.get(key)
        if value is not None:
            return value

        # L2
        value = await self.l2.get(key)
        if value is not None:
            self.l1.set(key, value, ttl=self.L1_TTL_SECONDS)
            return value

        # L3 — DB fetch
        value = await self._fetch_from_db(key, category)
        if value is not None:
            ttl = self.L2_TTL_MAP.get(category, 3600)
            if ttl:
                await self.l2.setex(key, ttl, value)
            else:
                await self.l2.set(key, value)
            self.l1.set(key, value, ttl=self.L1_TTL_SECONDS)

        return value

    async def invalidate(self, key: str):
        """Invalidate across all cache levels."""
        self.l1.delete(key)
        await self.l2.delete(key)

    async def _fetch_from_db(self, key: str, category: str):
        """Placeholder: fetch from appropriate DB based on category."""
        pass
