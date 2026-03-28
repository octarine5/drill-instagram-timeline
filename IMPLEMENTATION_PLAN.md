# Instagram Timeline — Implementation Plan

## Project Structure
```
instagram_timeline/
├── src/
│   ├── models/           # Data models (User, Post, Follow, Timeline)
│   ├── services/         # Business logic services
│   │   ├── upload/       # Upload pipeline
│   │   ├── timeline/     # Timeline generation
│   │   ├── notification/ # Push/pull notification
│   │   └── cache/        # Cache layer
│   ├── queue/            # Message queue producers/consumers
│   ├── storage/          # Storage abstraction (S3, NoSQL, SQL)
│   ├── api/              # API gateway routes
│   ├── cdn/              # CDN integration
│   ├── config/           # Configuration and capacity constants
│   └── monitoring/       # Health checks, metrics
├── tests/                # Unit and integration tests
├── capacity/             # Capacity planning calculations
├── DESIGN_EVALUATION.md
├── IMPLEMENTATION_PLAN.md
├── TRACES.md
└── README.md
```

## Phase 1: Core Data Models & Storage Layer
**Goal**: Define all entities, storage backends, and sharding strategy.

- [ ] User model (SQL — PostgreSQL)
- [ ] Post model (NoSQL — DynamoDB/Cassandra)
- [ ] Follow/Friend model (SQL with Redis adjacency cache)
- [ ] Timeline model (Redis + NoSQL backing store)
- [ ] Storage abstraction: S3 for images, NoSQL for metadata
- [ ] Sharding strategy implementation (shard key selection)

## Phase 2: Upload Pipeline with Message Queues
**Goal**: Implement the async upload flow with consistency guarantees.

- [ ] Upload API endpoint (receives image + text)
- [ ] Image queue → S3 writer consumer
- [ ] Text queue → NoSQL writer consumer
- [ ] Two-phase consistency: ACK only after DB write
- [ ] Dead letter queue for failed writes
- [ ] Orphan cleanup job (S3 images without DB records)
- [ ] Rate limiter on upload endpoint

## Phase 3: Timeline Generation (Fan-out/Fan-in)
**Goal**: Hybrid push/pull model for timeline construction.

- [ ] Fan-out on write service (regular users → push to follower timelines)
- [ ] Fan-out on read service (celebrities → compute on demand)
- [ ] Celebrity detection (follower count threshold)
- [ ] Inactive user detection (skip pre-generation)
- [ ] Timeline merge logic (combine push + pull results, sort by timestamp)
- [ ] Timeline cache (Redis — top 200 posts per user)

## Phase 4: Notification & Subscription System
**Goal**: Efficient notification delivery for follows/posts.

- [ ] Subscription registry (who follows whom)
- [ ] Push notification service (for celebrity posts → direct push)
- [ ] Pull notification service (user polls for updates)
- [ ] Notification deduplication
- [ ] Batch notification for high-volume events

## Phase 5: CDN, Caching & Fleet Routing
**Goal**: Minimize origin load, optimize latency.

- [ ] CDN configuration (static image serving)
- [ ] Regional fleet routing (geo-based)
- [ ] Cache hierarchy: L1 (local) → L2 (Redis cluster) → L3 (DB)
- [ ] Cache invalidation strategy
- [ ] Separate upload vs browse server pools
- [ ] Load balancer configuration

## Phase 6: Fleet Sizing & Capacity Planning
**Goal**: Correct math, concrete numbers, cost estimation.

- [ ] Download fleet sizing (with CDN offload)
- [ ] Upload fleet sizing (IO vs CPU split)
- [ ] Storage growth projection (yearly PB)
- [ ] Cache cluster sizing
- [ ] Database shard count estimation
- [ ] Cost estimation summary
