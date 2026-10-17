# 0001. Storage and queue licenses

Status: accepted
Date: 2026-10-17
Sources: https://redis.io/legal/licenses/ and https://github.com/minio/minio

## Context
The brief says "avoid AGPL code in the shipped service". MinIO is AGPL-3.0 and its repo is archived.
Redis 7.4+ is RSAL/SSPL/AGPL; Redis 7.2 is BSD-3-Clause.

## Decision
- Local dev: SeaweedFS 4.48 (Apache-2.0), run as `weed mini`, S3 on port 8333.
- Queue: pin `redis:7.2` (BSD-3-Clause).
- Production on EC2: AWS S3 directly via config (`S3_ENDPOINT_URL` empty, IAM role, no keys).
- Storage sits behind an S3 adapter, so the server is swappable.

## Alternatives considered
- MinIO: AGPL-3.0 and archived.
- Redis 7.4+: RSAL/SSPL/AGPL.
- Valkey (BSD): the upgrade path once we need newer than Redis 7.2.

## Consequences
- Dev and prod differ only in config, since both speak S3.
- Lesson: downgrading Redis 7.4 -> 7.2 needed a fresh volume (newer RDB format).
- Revisit when Redis 7.2 stops getting security fixes.
