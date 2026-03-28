# Instagram Timeline — Design Traces, Bug Fixes & Interview Discussion Points

## Purpose
This document captures the full reasoning trace for every design decision, bug found in the original design, and corrections applied. Use this for interview prep and resharing.

---

## TRACE-001: Upload vs Download Bandwidth Asymmetry

### Question from Notes
> "Upload vs download bandwidth why the difference?"

### Trace
```
Upload:   1M QPS × 500KB  = 500 GB/s (post creation)
Download: 100M QPS × 100KB = 10 TB/s  (timeline browsing)

Download is 20x upload bandwidth because:
1. Read:Write ratio is 100:1 (100M reads vs 1M writes)
2. Each read serves thumbnails + metadata (100KB) vs upload is full image (500KB)
3. Net effect: 100:1 QPS ratio × 0.2 size ratio = 20:1 bandwidth ratio
```

### Key Interview Point
- This asymmetry drives the entire architecture: separate fleets, CDN for reads, pre-signed URLs for writes.
- CDN only helps downloads (static content), not uploads (unique content per request).

---

## TRACE-002: Why Two Queues (Not One) for Upload

### Question from Notes
> "Two queue for write and then for consistency"

### Trace
```
Single Queue Problem:
  POST → [Queue] → Consumer → S3 (2-5s) → DB (10ms)
  Image processing blocks metadata write. At 1M QPS, queue depth grows unbounded.

Two Queue Solution:
  POST → [Image Queue]    → S3 + Processing (2-5s)
       → [Metadata Queue] → DB Write (10ms)

  Metadata is available in 10ms (fast user feedback)
  Image processing happens independently (can lag)
```

### Bug Fix Applied
- Original design didn't specify WHY two queues
- The answer: **failure isolation** + **independent scaling**
- Image processing can fail without losing metadata
- Metadata consumers can scale independently of image processors

---

## TRACE-003: Storage Calculation Bug

### Bug (BUG-001)
> "100M × 365 = 1000K PB which is 1 million SSD"

### Corrected Trace
```
100M posts/day × 521KB average = 48.5 TB/day
48.5 TB × 365 = 17.3 PB/year

NOT 1000K PB. The original was off by ~50,000x.

Where the error likely came from:
  100M × 365 = 36.5 billion posts/year
  If you multiply 36.5B × 500KB directly without unit conversion:
  36.5B × 500K = 18.25 × 10^15 bytes = 18.25 PB ✓

  The "1000K PB" likely came from a unit confusion
  (treating KB as MB or similar).
```

### Impact
Wrong storage estimate → wrong number of SSDs → wrong cost → wrong infrastructure plan.

---

## TRACE-004: Upload Ordering Confusion

### Bug (BUG-002)
> "Upload: needs to maintain sequence??? because the receiving is single???? No"

### Corrected Trace
```
Uploads do NOT need global ordering because:

1. Each post has its own timestamp (set at creation time)
2. Timeline ordering is computed at READ time, not write time
3. Message queues can process uploads in ANY order

Only exception: per-user causal ordering
  - User posts A, then B. B should appear after A.
  - Solved by: user_id + created_at as sort key
  - No queue ordering needed — timestamps handle it

Why this confusion arose:
  In a single-server system, order = arrival order.
  In a distributed system, order = logical timestamp.
  The answer is: timestamps, not queue ordering.
```

---

## TRACE-005: Consistency Model (Two-Phase Write)

### Bug (BUG-003)
> "delete only if the write into database"

### Corrected Trace
```
The full consistency flow:

1. Client uploads image → S3 ✓ (image exists in S3)
2. Upload service sends to image_queue + metadata_queue
3. metadata_queue consumer writes to PostDB
4. image_queue consumer processes image, updates PostDB status

Failure scenarios:
  A. S3 upload succeeds, queue send fails:
     → Client retries (idempotent with post_id)
     → S3 orphan if client gives up → orphan cleanup job

  B. Queue send succeeds, consumer fails:
     → Message stays in queue (not ACK'd)
     → Retry up to 3 times
     → After 3 failures → dead letter queue
     → Manual investigation of DLQ

  C. Image in S3, no DB record after 24h:
     → Orphan cleanup job detects and deletes

KEY: Never delete from queue until DB write succeeds.
This is the "ACK only after commit" pattern.
```

### What Was Missing
- Dead letter queue for permanently failed messages
- Orphan cleanup job for S3/DB inconsistency
- Idempotency key (post_id) for retry safety

---

## TRACE-006: SQL vs Graph DB for Social Graph

### Bug (BUG-004)
> "User friend using SQL for combination. Do you use graph DB??? Yes, in SQL"

### Corrected Trace
```
SQL is CORRECT for basic follow operations:
  - "Who does user X follow?" → SELECT followed_id FROM follows WHERE follower_id = X
  - "Who follows user X?"     → SELECT follower_id FROM follows WHERE followed_id = X
  - Both are simple indexed lookups: O(1) with proper indexing

Graph DB is OVERKILL for these queries because:
  - Single-hop queries (my followers, my following) = indexed SQL lookup
  - No recursive traversal needed
  - SQL handles 2B rows with proper sharding

When you WOULD need Graph DB:
  - "Suggest friends based on friend-of-friend" (2-hop traversal)
  - "Mutual friends between A and B" (intersection of neighborhoods)
  - "Influence propagation" (multi-hop graph analysis)

Our design: SQL for storage + Redis adjacency cache for fast lookups.
Graph DB only if product requirements include friend suggestions.
```

---

## TRACE-007: Fleet Sizing Math Correction

### Bug (BUG-005)
> "100M × 100KB × 10 / 10G = 10K hosts 100K???"

### Corrected Trace
```
The formula was almost right but missed CDN:

Without CDN:
  100M QPS × 100KB = 10 TB/s
  10 TB/s ÷ 1.25 GB/s per host = 8,000 hosts
  (Close to the "10K" estimate — reasonable ballpark)

With CDN (85% offload):
  10 TB/s × 15% = 1.5 TB/s origin traffic
  1.5 TB/s ÷ 1.25 GB/s = 1,200 hosts
  With 50% headroom: 1,800 hosts

The "100K???" was likely peak traffic (3x) without CDN:
  3 × 8,000 = 24,000 (still not 100K)

Upload fleet (correct in original):
  1M × 500KB / 1.25 GB/s = 400 hosts → "100-200 machines" was close
  (Original said 100-200, actual is 400, but with pre-signed URLs: 20)
```

---

## TRACE-008: Push vs Pull for Notifications

### Question from Notes
> "Pull or push of notification. Celebrity for push, pull for [regular]"

### Corrected Trace
```
IMPORTANT: The original notes had this BACKWARDS.

Correct model:
  Celebrity posts → Fan-out on READ (pull timeline), PUSH notification
  Regular posts   → Fan-out on WRITE (push timeline), no notification needed

Why push notification for celebrity:
  - We DON'T pre-compute celebrity posts into follower timelines
  - So followers won't see new content until they actively pull
  - Push notification tells them "new content available, come look"
  - Badge increment is O(1) per follower — much cheaper than ZADD

Why no notification for regular posts:
  - Timeline is ALREADY updated via fan-out on write
  - When user opens app, they see new posts immediately
  - The feed IS the notification

OPTIMIZATION for celebrity notifications:
  - Don't push to ALL 10M followers
  - Badge increment: all followers (cheap INCR)
  - Mobile push: only online followers (~5%) → 500K pushes, not 10M
```

---

## TRACE-009: Inactive User Optimization

### From Notes
> "Inactive user and user not pre-generate the timeline"

### Trace
```
Why skip inactive users:
  - 2B users, 500M DAU = 75% inactive on any given day
  - Fan-out on write to inactive users = wasted Redis writes
  - At 1M posts/s × 200 followers, 75% waste = 150M wasted writes/s

Detection:
  - Track last_active_at per user
  - Inactive = no activity in 30 days
  - Redis key: user_active:{user_id} → timestamp
  - Batch check via MGET during fan-out

Recovery when inactive user returns:
  1. User opens app after 60 days
  2. Redis timeline is empty (TTL expired or never written)
  3. Fall back to fan-out on read: query posts from all followed users
  4. Build timeline on-demand (slower first load, ~200ms vs ~30ms)
  5. Resume normal fan-out on write going forward

This is a trade-off: save 75% writes at the cost of slower first-load
for returning users. Worth it because most inactive users don't return.
```

---

## TRACE-010: CDN and Regional Architecture

### From Notes
> "CDN and regional fleet"

### Trace
```
CDN Layer:
  - Serves 85% of static content (images, thumbnails)
  - Content-addressable URLs: /media/{hash}/{post_id}/image.jpg
  - Immutable content → cache forever (1-year TTL)
  - Profile images → shorter TTL (1 hour, users change them)

Regional Fleet:
  5 regions, proportional to user base:
  US-East:     40% traffic → 40% fleet
  US-West:     20%
  EU-West:     20%
  AP-Southeast: 10%
  AP-Northeast: 10%

Cross-region considerations:
  - Posts replicated to all regions (eventual consistency, ~100ms lag)
  - User follows are global (user in Tokyo follows user in NYC)
  - Timeline generation happens in USER's region (not author's)
  - CDN edge handles image serving regardless of origin region
```

---

## TRACE-011: Processing Fleet Insight

### New Discovery (from capacity calculation)
```
Processing fleet: 375,000 hosts

This is BY FAR the largest fleet because:
  1M images/s × 2s processing = 2M in-flight at any moment
  8 cores per host → 4 images/s/host
  1M ÷ 4 = 250,000 hosts (minimum)
  With headroom: 375,000

This is the #1 cost driver. Optimization opportunities:
  1. GPU acceleration: 100x speedup → 2,500 hosts
  2. Batch processing: group images, amortize overhead
  3. Lazy processing: generate thumbnails on first request, not upload
  4. CDN-side processing: CloudFront Functions for resize-on-demand
  5. Reduce processing time: from 2s to 200ms with optimized pipeline

INTERVIEW TALKING POINT: "The processing fleet dominates the cost.
The first optimization I'd pursue is GPU-accelerated image processing,
which could reduce the fleet from 375K to ~3K machines."
```

---

## BUG SUMMARY TABLE

| ID | Bug | Severity | Fix |
|----|-----|----------|-----|
| BUG-001 | Storage calc off by 50,000x | HIGH | 17.3 PB/year, not "1000K PB" |
| BUG-002 | Upload ordering confusion | MEDIUM | Timestamps, not queue ordering |
| BUG-003 | Incomplete consistency model | HIGH | Added DLQ + orphan cleanup |
| BUG-004 | Graph DB vs SQL confusion | MEDIUM | SQL + Redis cache, graph DB optional |
| BUG-005 | Fleet sizing without CDN | HIGH | 1,800 hosts with CDN, not 10K |
| BUG-006 | No cache layer | HIGH | 3-level cache, 98% hit rate |
| BUG-007 | No rate limiting | MEDIUM | Token bucket per user |
| BUG-008 | No sharding strategy | HIGH | user_id-based sharding |

---

## DESIGN STRENGTHS (What to Emphasize in Interview)

1. **Hybrid fan-out**: Shows understanding of tradeoffs, not just one approach
2. **Decoupled upload/browse fleets**: Shows understanding of resource heterogeneity
3. **Storage tiering**: Shows cost awareness at scale
4. **IO vs CPU separation**: Shows understanding of machine type optimization
5. **Pre-signed URLs**: Shows knowledge of bandwidth optimization patterns

---

## INTERVIEW QUESTION PREPARATION

### Q: "Why not just use a graph database for everything?"
A: Graph DBs optimize for multi-hop traversals. Our primary queries are single-hop (my followers, my feed). SQL with proper indexing handles single-hop at O(1). Graph DB adds operational complexity without proportional benefit for our read patterns.

### Q: "What happens when a celebrity with 100M followers posts?"
A: We DON'T fan out on write. Their posts are fetched on-demand when followers load their timeline (fan-out on read). Celebrity posts are aggressively cached in Redis (5-min TTL, >99% hit rate). We do push a lightweight badge notification to online followers only (~5% of total).

### Q: "How do you handle a database shard going down?"
A: Each shard has 3 replicas (leader + 2 followers). Read traffic goes to followers. Write traffic goes to leader. If leader dies, a follower is promoted. Data is not lost because of replication. Timeline cache in Redis serves reads during failover (~30s).

### Q: "What's your biggest cost?"
A: Image processing at 375K hosts. First optimization: GPU acceleration (100x speedup, 375K → 3.75K hosts). Second: lazy thumbnail generation (only process when first requested, not at upload time). Third: CDN-side image resizing (CloudFront Functions).

### Q: "How do you handle duplicate posts?"
A: Idempotency key is the post_id (UUID). Client sends post_id with upload request. If same post_id arrives twice, second write is a no-op (upsert in DynamoDB). Queue messages are also deduplicated by post_id.
