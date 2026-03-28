"""
Fleet Sizing & Capacity Planning — Corrected Calculations

This module contains all the math for the system design interview.
Every number is derived from first principles with corrections
from the original design evaluation.
"""


def print_section(title: str):
    print(f"\n{'='*70}")
    print(f"  {title}")
    print(f"{'='*70}\n")


def calculate_all():
    """Run all capacity calculations and print results."""

    # ================================================================
    # SECTION 1: TRAFFIC
    # ================================================================
    print_section("1. TRAFFIC ANALYSIS")

    total_users = 2_000_000_000
    dau = 500_000_000               # 25% DAU
    read_qps = 100_000_000          # 100M
    upload_qps = 1_000_000          # 1M
    ratio = read_qps / upload_qps

    print(f"Total users:      {total_users:>15,}")
    print(f"DAU:              {dau:>15,}")
    print(f"Read QPS:         {read_qps:>15,}")
    print(f"Upload QPS:       {upload_qps:>15,}")
    print(f"Read:Write ratio: {ratio:>15.0f}:1")

    # Peak traffic: 3x average
    peak_read_qps = read_qps * 3
    peak_upload_qps = upload_qps * 3
    print(f"\nPeak Read QPS:    {peak_read_qps:>15,} (3x average)")
    print(f"Peak Upload QPS:  {peak_upload_qps:>15,} (3x average)")

    # ================================================================
    # SECTION 2: STORAGE
    # ================================================================
    print_section("2. STORAGE ESTIMATION")

    avg_image_kb = 500
    avg_thumbnail_kb = 20
    avg_metadata_kb = 1
    avg_total_kb = avg_image_kb + avg_thumbnail_kb + avg_metadata_kb
    posts_per_day = 100_000_000     # 100M

    storage_per_day_tb = (posts_per_day * avg_total_kb * 1024) / (1024**4)
    storage_per_year_pb = storage_per_day_tb * 365 / 1024

    print(f"Average post size:  {avg_total_kb} KB")
    print(f"  Image:            {avg_image_kb} KB")
    print(f"  Thumbnail:        {avg_thumbnail_kb} KB")
    print(f"  Metadata:         {avg_metadata_kb} KB")
    print(f"Posts per day:      {posts_per_day:,}")
    print(f"\nStorage per day:    {storage_per_day_tb:.1f} TB")
    print(f"Storage per year:   {storage_per_year_pb:.1f} PB")
    print(f"5-year projection:  {storage_per_year_pb * 5:.1f} PB")

    print(f"\n--- BUG FIX: Original estimate was '1000K PB' ---")
    print(f"--- Correct: ~{storage_per_year_pb:.1f} PB/year (off by ~50,000x) ---")

    # Tiered storage cost
    ssd_cost_per_tb_month = 230     # $/TB/month for SSD
    s3_standard_per_tb_month = 23   # $/TB/month
    s3_ia_per_tb_month = 12.5       # $/TB/month
    glacier_per_tb_month = 4        # $/TB/month

    hot_storage_tb = storage_per_day_tb * 30    # Last 30 days
    warm_storage_tb = storage_per_day_tb * 335   # 30 days to 1 year
    cold_storage_pb = storage_per_year_pb * 4    # 1-5 years

    print(f"\nStorage tiers:")
    print(f"  Hot (S3 Standard, <30d):  {hot_storage_tb:>8.0f} TB  ${hot_storage_tb * s3_standard_per_tb_month:>12,.0f}/mo")
    print(f"  Warm (S3 IA, 30d-1yr):    {warm_storage_tb:>8.0f} TB  ${warm_storage_tb * s3_ia_per_tb_month:>12,.0f}/mo")
    print(f"  Cold (Glacier, 1-5yr):    {cold_storage_pb * 1024:>8.0f} TB  ${cold_storage_pb * 1024 * glacier_per_tb_month:>12,.0f}/mo")

    # ================================================================
    # SECTION 3: BANDWIDTH
    # ================================================================
    print_section("3. BANDWIDTH ANALYSIS")

    host_bandwidth_gbps = 10
    host_bandwidth_gb_s = host_bandwidth_gbps / 8       # 1.25 GB/s
    cdn_offload = 0.85

    # Download bandwidth
    browse_response_kb = 100    # 100 KB per response (thumbnails + metadata)
    total_download_tb_s = (read_qps * browse_response_kb * 1024) / (1024**4)
    origin_download_tb_s = total_download_tb_s * (1 - cdn_offload)

    print(f"Per-host bandwidth:    {host_bandwidth_gbps} Gbps = {host_bandwidth_gb_s} GB/s")
    print(f"CDN offload:           {cdn_offload*100:.0f}%")
    print(f"\n--- Download (Browse) ---")
    print(f"Total download:        {total_download_tb_s:.1f} TB/s")
    print(f"CDN serves:            {total_download_tb_s * cdn_offload:.1f} TB/s")
    print(f"Origin serves:         {origin_download_tb_s:.2f} TB/s")

    # Upload bandwidth
    upload_total_gb_s = (upload_qps * avg_image_kb * 1024) / (1024**3)
    print(f"\n--- Upload ---")
    print(f"Total upload:          {upload_total_gb_s:.0f} GB/s")
    print(f"\nWhy upload << download?")
    print(f"  Read:Write ratio is {ratio:.0f}:1")
    print(f"  Download: {read_qps/1e6:.0f}M QPS × {browse_response_kb}KB = {total_download_tb_s:.1f} TB/s")
    print(f"  Upload:   {upload_qps/1e6:.0f}M QPS × {avg_image_kb}KB = {upload_total_gb_s:.0f} GB/s")
    print(f"  Ratio: {total_download_tb_s*1024/upload_total_gb_s:.0f}x more download bandwidth")

    # ================================================================
    # SECTION 4: FLEET SIZING
    # ================================================================
    print_section("4. FLEET SIZING")

    # Browse fleet
    browse_hosts = int(origin_download_tb_s * 1024 / host_bandwidth_gb_s)
    browse_hosts_with_headroom = int(browse_hosts * 1.5)  # 50% headroom for peak

    print(f"--- Browse Fleet (origin servers) ---")
    print(f"Origin bandwidth:       {origin_download_tb_s*1024:.0f} GB/s")
    print(f"Per-host capacity:      {host_bandwidth_gb_s} GB/s")
    print(f"Minimum hosts:          {browse_hosts:,}")
    print(f"With 50% headroom:      {browse_hosts_with_headroom:,}")
    print(f"\n--- BUG FIX: Original '10K hosts' was without CDN ---")
    print(f"--- With 85% CDN offload: {browse_hosts_with_headroom:,} hosts (not 10K) ---")

    # Upload fleet (IO)
    upload_hosts_io = int(upload_total_gb_s / host_bandwidth_gb_s)
    upload_hosts_io_headroom = int(upload_hosts_io * 1.5)

    print(f"\n--- Upload Fleet (IO servers) ---")
    print(f"Total upload bandwidth: {upload_total_gb_s:.0f} GB/s")
    print(f"Per-host capacity:      {host_bandwidth_gb_s} GB/s")
    print(f"Minimum hosts:          {upload_hosts_io}")
    print(f"With 50% headroom:      {upload_hosts_io_headroom}")

    # Processing fleet (CPU)
    # Assume: 1 image = 2 seconds processing, 8 cores per host
    processing_time_s = 2
    cores_per_host = 8
    processing_capacity_per_host = cores_per_host / processing_time_s  # 4 images/s/host
    processing_hosts = int(upload_qps / processing_capacity_per_host)
    processing_hosts_headroom = int(processing_hosts * 1.5)

    print(f"\n--- Processing Fleet (CPU servers) ---")
    print(f"Processing time:        {processing_time_s}s per image")
    print(f"Cores per host:         {cores_per_host}")
    print(f"Capacity per host:      {processing_capacity_per_host:.0f} images/s")
    print(f"Minimum hosts:          {processing_hosts:,}")
    print(f"With 50% headroom:      {processing_hosts_headroom:,}")

    # With pre-signed URLs (direct-to-S3 upload)
    presigned_upload_hosts = 20  # Just handling metadata
    print(f"\n--- With Pre-signed URLs (Direct-to-S3) ---")
    print(f"Upload servers only handle metadata (~1KB/req)")
    print(f"Effective upload hosts:  {presigned_upload_hosts} (vs {upload_hosts_io_headroom} for proxy upload)")
    print(f"S3 handles all image bandwidth directly")

    # ================================================================
    # SECTION 5: CACHE SIZING
    # ================================================================
    print_section("5. CACHE SIZING")

    # Timeline cache
    timeline_entries_per_user = 200
    entry_bytes = 16  # post_id ref + score
    active_users_for_cache = dau  # 500M
    timeline_cache_tb = (active_users_for_cache * timeline_entries_per_user * entry_bytes) / (1024**4)

    print(f"--- Timeline Cache (Redis) ---")
    print(f"Active users cached:    {active_users_for_cache:,}")
    print(f"Entries per user:       {timeline_entries_per_user}")
    print(f"Bytes per entry:        {entry_bytes}")
    print(f"Total cache size:       {timeline_cache_tb*1024:.1f} GB ({timeline_cache_tb:.3f} TB)")

    redis_node_gb = 64
    redis_nodes = int((timeline_cache_tb * 1024) / redis_node_gb) + 1
    print(f"Redis node size:        {redis_node_gb} GB")
    print(f"Redis nodes needed:     {redis_nodes}")

    # Follow cache
    avg_follows = 200
    follow_entry_bytes = 8  # user_id
    follow_cache_tb = (active_users_for_cache * avg_follows * follow_entry_bytes) / (1024**4)
    follow_redis_nodes = int((follow_cache_tb * 1024) / redis_node_gb) + 1

    print(f"\n--- Follow Cache (Redis) ---")
    print(f"Avg follows per user:   {avg_follows}")
    print(f"Total cache size:       {follow_cache_tb*1024:.0f} GB ({follow_cache_tb:.3f} TB)")
    print(f"Redis nodes needed:     {follow_redis_nodes}")

    # Post cache (hot posts)
    hot_posts = 10_000_000  # 10M hot posts
    post_cache_bytes = 2048  # 2KB per post metadata
    post_cache_gb = (hot_posts * post_cache_bytes) / (1024**3)
    print(f"\n--- Post Cache (Redis) ---")
    print(f"Hot posts cached:       {hot_posts:,}")
    print(f"Per-post size:          {post_cache_bytes} bytes")
    print(f"Total cache size:       {post_cache_gb:.0f} GB")

    total_redis_nodes = redis_nodes + follow_redis_nodes + int(post_cache_gb / redis_node_gb) + 1
    print(f"\n--- Total Redis Cluster ---")
    print(f"Total nodes:            {total_redis_nodes}")
    print(f"Total memory:           {total_redis_nodes * redis_node_gb:,} GB")

    # ================================================================
    # SECTION 6: DATABASE SIZING
    # ================================================================
    print_section("6. DATABASE SIZING")

    # QPS to DB after cache
    effective_cache_hit = 0.98
    db_read_qps = int(read_qps * (1 - effective_cache_hit))
    db_write_qps = upload_qps  # All writes go to DB

    print(f"Cache hit rate:         {effective_cache_hit*100:.0f}%")
    print(f"DB read QPS:            {db_read_qps:,} (after cache)")
    print(f"DB write QPS:           {db_write_qps:,}")
    print(f"Total DB QPS:           {db_read_qps + db_write_qps:,}")

    # Sharding
    qps_per_shard = 10_000  # Conservative: 10K QPS per shard
    min_shards = int((db_read_qps + db_write_qps) / qps_per_shard)

    print(f"\nTarget QPS per shard:   {qps_per_shard:,}")
    print(f"Minimum shards:         {min_shards}")
    print(f"With 2x headroom:       {min_shards * 2}")

    # ================================================================
    # SECTION 7: TOTAL FLEET SUMMARY
    # ================================================================
    print_section("7. TOTAL FLEET SUMMARY")

    total_hosts = (
        browse_hosts_with_headroom +
        upload_hosts_io_headroom +
        processing_hosts_headroom +
        total_redis_nodes +
        min_shards * 2  # DB nodes
    )

    print(f"Browse fleet:           {browse_hosts_with_headroom:>8,} hosts")
    print(f"Upload fleet:           {upload_hosts_io_headroom:>8,} hosts  (or {presigned_upload_hosts} with pre-signed URLs)")
    print(f"Processing fleet:       {processing_hosts_headroom:>8,} hosts")
    print(f"Redis cluster:          {total_redis_nodes:>8,} nodes")
    print(f"Database nodes:         {min_shards * 2:>8,} shards")
    print(f"{'─'*40}")
    print(f"TOTAL:                  {total_hosts:>8,} machines")

    # Cost estimate
    host_cost_per_month = 500  # ~$500/month per host average
    monthly_cost = total_hosts * host_cost_per_month
    yearly_cost = monthly_cost * 12
    print(f"\nEstimated compute cost:")
    print(f"  Monthly:  ${monthly_cost:>12,.0f}")
    print(f"  Yearly:   ${yearly_cost:>12,.0f}")

    # ================================================================
    # SECTION 8: LATENCY BUDGET
    # ================================================================
    print_section("8. LATENCY BUDGET (Timeline Read)")

    print("Target: p50 < 50ms, p99 < 200ms\n")
    print("Step                        p50 (ms)    p99 (ms)")
    print("─" * 50)
    print("GeoDNS resolution            1           5")
    print("TLS handshake (cached)       0           50")
    print("Load balancer                1           3")
    print("L1 cache lookup              0.1         0.5")
    print("L2 Redis lookup              1           5")
    print("Celebrity post fetch         5           20")
    print("Timeline merge               2           10")
    print("Post hydration (batch)       10          50")
    print("Response serialization       2           5")
    print("Network to client            5           30")
    print("─" * 50)
    print("TOTAL                       ~27          ~178")
    print("\n✓ Within budget: p50=27ms < 50ms, p99=178ms < 200ms")


if __name__ == "__main__":
    calculate_all()
