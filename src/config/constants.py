"""
System-wide constants and capacity planning numbers.
All calculations documented for interview discussion.
"""

# === User Scale ===
TOTAL_USERS = 2_000_000_000            # 2 billion
DAILY_ACTIVE_USERS = 500_000_000       # 500M DAU (25% of total)
MONTHLY_ACTIVE_USERS = 1_000_000_000   # 1B MAU

# === Traffic ===
READ_QPS = 100_000_000                 # 100M QPS (timeline browsing)
UPLOAD_QPS = 1_000_000                 # 1M QPS (post uploads)
READ_WRITE_RATIO = 100                 # 100:1

# === Storage per Post ===
AVG_IMAGE_SIZE_BYTES = 500 * 1024      # 500 KB average
AVG_THUMBNAIL_SIZE_BYTES = 20 * 1024   # 20 KB
AVG_TEXT_METADATA_BYTES = 1024         # 1 KB (caption, tags, location)
AVG_POST_TOTAL_BYTES = AVG_IMAGE_SIZE_BYTES + AVG_THUMBNAIL_SIZE_BYTES + AVG_TEXT_METADATA_BYTES

# === Storage Growth ===
POSTS_PER_DAY = 100_000_000            # 100M posts/day
STORAGE_PER_DAY_TB = (POSTS_PER_DAY * AVG_POST_TOTAL_BYTES) / (1024**4)  # ~48.5 TB/day
STORAGE_PER_YEAR_PB = STORAGE_PER_DAY_TB * 365 / 1024                    # ~17.3 PB/year

# === Network ===
HOST_BANDWIDTH_GBPS = 10               # 10 Gbps NIC per host
HOST_BANDWIDTH_BYTES_SEC = HOST_BANDWIDTH_GBPS * 1_000_000_000 / 8  # 1.25 GB/s
CDN_OFFLOAD_RATIO = 0.85               # CDN serves 85% of static content

# === Fleet Sizing ===
# Download (browse) fleet
BROWSE_RESPONSE_SIZE_BYTES = 100 * 1024  # 100KB per response (thumbnail + metadata)
BROWSE_TOTAL_BANDWIDTH = READ_QPS * BROWSE_RESPONSE_SIZE_BYTES  # 10 TB/s
BROWSE_ORIGIN_BANDWIDTH = BROWSE_TOTAL_BANDWIDTH * (1 - CDN_OFFLOAD_RATIO)  # 1.5 TB/s
BROWSE_HOSTS_NEEDED = int(BROWSE_ORIGIN_BANDWIDTH / HOST_BANDWIDTH_BYTES_SEC)  # ~1,200

# Upload fleet
UPLOAD_HOSTS_IO = int((UPLOAD_QPS * AVG_IMAGE_SIZE_BYTES) / HOST_BANDWIDTH_BYTES_SEC)  # ~400
UPLOAD_HOSTS_PROCESSING = UPLOAD_HOSTS_IO * 2  # CPU-bound processing needs 2x IO hosts
UPLOAD_HOSTS_TOTAL = UPLOAD_HOSTS_IO  # Decoupled: IO fleet separate from processing fleet

# === Cache ===
TIMELINE_CACHE_ENTRIES_PER_USER = 200  # Top 200 post IDs cached
TIMELINE_CACHE_ENTRY_BYTES = 8 + 8     # post_id ref + score
TIMELINE_CACHE_TOTAL_GB = (
    DAILY_ACTIVE_USERS * TIMELINE_CACHE_ENTRIES_PER_USER * TIMELINE_CACHE_ENTRY_BYTES
) / (1024**3)  # ~1.49 TB

POST_CACHE_HIT_RATE = 0.95             # 95% cache hit for hot posts
USER_CACHE_HIT_RATE = 0.99             # 99% cache hit for user profiles

# === Sharding ===
POSTS_DB_SHARD_COUNT = 1024            # NoSQL partitions
USER_DB_SHARD_COUNT = 256              # SQL shards
FOLLOW_DB_SHARD_COUNT = 512            # SQL shards

# === Thresholds ===
CELEBRITY_FOLLOWER_THRESHOLD = 100_000
INACTIVE_DAYS_THRESHOLD = 30
MAX_UPLOAD_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB max upload
RATE_LIMIT_UPLOADS_PER_HOUR = 30

# === Regions ===
REGIONS = ["us-east-1", "us-west-2", "eu-west-1", "ap-southeast-1", "ap-northeast-1"]
