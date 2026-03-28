# Instagram Timeline System Design — Evaluation & Bug Fixes

## 1. Requirements Summary

| Metric | Value | Notes |
|--------|-------|-------|
| Total Users | 2 billion | |
| Read QPS | 100M | Timeline browsing |
| Upload QPS | 1M | Post creation |
| Read:Write Ratio | 100:1 | Read-heavy system |

---

## 2. Design Evaluation — What's Strong

### 2.1 Correct Read/Write Asymmetry Recognition
- **Good**: Identified that upload and download have fundamentally different bandwidth profiles.
- Download: users browse many posts (fan-out read), small per-request but massive aggregate.
- Upload: fewer requests but each carries heavier payload (image + text).

### 2.2 Storage Tiering — Correct Intuition
- **Good**: Hot/warm/cold tiering (SSD → HDD → Glacier).
- 100M posts/day × 365 days × years = petabyte scale. Tiering is mandatory.

### 2.3 Decoupled Upload vs Browse Servers
- **Good**: Recognizing IO-bound (upload) vs CPU-bound (image processing) separation.
- Upload servers: network IO heavy (receiving bytes).
- Processing servers: CPU heavy (thumbnail generation, encoding, moderation).
- Browse servers: memory/cache heavy (serving pre-computed timelines).

### 2.4 Hybrid Push/Pull for Timeline
- **Good**: Celebrity → push is wasteful (millions of followers), use pull (fan-out on read).
- Regular user → push (fan-out on write) to pre-generate follower timelines.
- **Good**: Skip inactive users in pre-generation.

---

## 3. BUGS & GAPS FOUND — Critical Issues

### BUG-001: Storage Calculation Error
**Problem**: "100M × 365 = 1000K PB which is 1 million SSD"
**Fix**:
```
100M posts/day × 500KB avg × 365 days = 18.25 PB/year
NOT 1000K PB. Off by ~50,000x.
```
- 100M posts/day × 500KB = 50 TB/day
- 50 TB × 365 = ~18.25 PB/year
- With 3x replication: ~55 PB/year
- At 4TB per SSD: ~14,000 SSDs for hot tier (1 year)
- **Severity**: HIGH — wrong capacity estimate leads to wrong cost/infra planning.

### BUG-002: "Upload Needs to Maintain Sequence" — Confused
**Problem**: Notes say "needs to maintain sequence??? because the receiving is single???? No"
**Fix**:
- Uploads do NOT need global ordering. Each post has a timestamp.
- Timeline ordering is determined at READ time, not write time.
- Message queue can process uploads in parallel without ordering guarantees.
- Only need per-user causal ordering (user's own posts appear in order) — solved by timestamp + user_id.
- **Severity**: MEDIUM — confusion here could lead to unnecessary ordering constraints that kill throughput.

### BUG-003: "Delete Only If Write Into Database" — Incomplete Consistency Model
**Problem**: "delete only if the write into database two queue for write and then for consistency"
**Fix**: This is describing a two-phase commit pattern but incompletely:
```
Correct flow:
1. Upload image to S3 (or object store)
2. Write metadata to message queue
3. Consumer reads queue → writes to NoSQL (post metadata)
4. Only ACK the queue message AFTER successful DB write
5. If DB write fails → message stays in queue → retry
6. Image in S3 without DB record = orphan → cleanup job needed
```
- Need a **dead letter queue** for messages that fail N times.
- Need an **orphan cleanup job** that scans S3 for images without DB records.
- **Severity**: HIGH — without this, you'll have data inconsistency between S3 and DB.

### BUG-004: "User Friend Using SQL for Combination" — Missing Graph Query Optimization
**Problem**: Using SQL for friend/follower relationships.
**Fix**: SQL works for friend lookups, BUT:
- At 2B users, friend-of-friend queries are expensive in SQL.
- For timeline generation, you need "all users I follow" — this is a simple indexed lookup, SQL is fine.
- For "suggested friends" or "mutual friends" — SQL JOIN becomes expensive. Consider:
  - Graph DB (Neo4j) for social graph queries
  - OR pre-computed adjacency lists in Redis for hot paths
- **Recommendation**: SQL for storage of record, Redis adjacency list for fast lookup, optional graph DB for discovery features.
- **Severity**: MEDIUM — SQL works for basic follows, but won't scale for complex social queries.

### BUG-005: Fleet Sizing Calculation Errors
**Problem**: "100M × 100KB × 10 / 10G = 10K hosts 100K???"
**Fix**:
```
Download bandwidth:
- 100M QPS × 100KB per response = 10 TB/s aggregate bandwidth
- Per host with 10Gbps NIC: ~1.25 GB/s = ~1,250 MB/s
- 10 TB/s ÷ 1.25 GB/s = 8,000 hosts (network bound)
- But CDN offloads 80-90% of static content
- Effective: 800-1,600 origin hosts for browse

Upload fleet:
- 1M QPS × 100KB = 100 GB/s
- Per host: 1.25 GB/s
- 100 GB/s ÷ 1.25 GB/s = 80 hosts (network bound)
- Add processing overhead: ~200 hosts (your estimate was correct!)
```
- **Severity**: HIGH — 10K hosts without CDN factoring is a massive over-provision.

### BUG-006: Missing Cache Layer
**Problem**: No mention of caching strategy.
**Fix**:
- **Timeline Cache**: Redis/Memcached for pre-computed timelines (top 200 posts per user).
- **Post Cache**: Frequently accessed posts cached (celebrity posts = hot).
- **User Profile Cache**: User metadata cached.
- Cache sizing: 100M DAU × 200 post IDs × 8 bytes = ~160 GB Redis cluster.
- **Severity**: HIGH — without cache, 100M QPS hits DB directly = system dies.

### BUG-007: Missing Rate Limiting and Abuse Prevention
**Problem**: No mention of rate limiting on uploads.
**Fix**:
- Upload rate limit per user: prevent spam bots.
- API gateway rate limiting.
- Image content moderation pipeline (async, post-upload).
- **Severity**: MEDIUM

### BUG-008: No Sharding Strategy Defined
**Problem**: NoSQL and SQL mentioned but no sharding key discussion.
**Fix**:
- Posts table: shard by user_id (all posts by a user on same shard).
- Timeline table: shard by user_id (viewer's timeline on same shard).
- Follower table: shard by followed_user_id (for fan-out on write).
- **Why user_id**: Timeline reads are always per-user, so all data for a user should be co-located.
- **Severity**: HIGH — at 2B users, sharding strategy is critical path.

---

## 4. Architecture Gaps to Address in Implementation

| Gap | Priority | Impact |
|-----|----------|--------|
| No cache layer defined | P0 | 100M QPS can't hit DB |
| No sharding strategy | P0 | 2B users won't fit single node |
| Incomplete consistency model | P0 | Data loss/orphans |
| No CDN integration detail | P1 | Bandwidth cost explosion |
| No rate limiting | P1 | Abuse vulnerability |
| No monitoring/observability | P2 | Can't debug production |
| No disaster recovery plan | P2 | Single region failure = outage |
| Fleet sizing math errors | P1 | Wrong capacity planning |

---

## 5. Revised High-Level Architecture

```
                                    ┌─────────────┐
                                    │   CDN Edge   │
                                    │  (CloudFront)│
                                    └──────┬───────┘
                                           │
                    ┌──────────────────────┼──────────────────────┐
                    │                      │                      │
              ┌─────▼─────┐         ┌─────▼─────┐         ┌─────▼─────┐
              │  Upload    │         │  Browse    │         │   API     │
              │  Gateway   │         │  Gateway   │         │  Gateway  │
              └─────┬─────┘         └─────┬─────┘         └─────┬─────┘
                    │                      │                      │
              ┌─────▼─────┐         ┌─────▼─────┐         ┌─────▼─────┐
              │  Upload    │         │  Timeline  │         │  User     │
              │  Service   │         │  Service   │         │  Service  │
              └─────┬─────┘         └─────┬─────┘         └─────┬─────┘
                    │                      │                      │
         ┌─────────┼─────────┐      ┌─────▼─────┐         ┌─────▼─────┐
         │         │         │      │   Redis    │         │ User DB   │
    ┌────▼───┐ ┌──▼───┐ ┌──▼──┐   │  Timeline  │         │  (SQL)    │
    │ Image  │ │ Text │ │ Msg │   │   Cache    │         └───────────┘
    │ Queue  │ │Queue │ │Queue│   └─────┬─────┘
    └────┬───┘ └──┬───┘ └──┬──┘         │
         │        │        │       ┌────▼─────┐
    ┌────▼───┐ ┌──▼────┐  │      │ Post DB  │
    │  S3    │ │PostDB  │  │      │ (NoSQL)  │
    │ Object │ │(NoSQL) │  │      └──────────┘
    │ Store  │ └────────┘  │
    └────────┘             │
                     ┌─────▼──────┐
                     │ Notification│
                     │  Service    │
                     └─────┬──────┘
                           │
                    ┌──────▼──────┐
                    │  Push/Pull  │
                    │  Fan-out    │
                    └─────────────┘
```
