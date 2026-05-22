# Deployment

Cloud-portable container + Kubernetes artifacts for the
instagram-timeline service. Targets a generic Kubernetes cluster
(EKS / GKE / AKS / kind).

## Entry point

`src/api/upload_api.py` and `src/api/timeline_api.py` are
framework-agnostic (dict in / dict out). `src/main.py` is a thin
FastAPI wrapper that constructs in-memory backends
(`src/inmemory_clients.py`), instantiates `UploadService`,
`TimelineService`, `FanOutOn{Read,Write}Service`, `NotificationService`,
and `HealthCheckService` with them, and exposes the routes from
`src/api/*.py` as FastAPI endpoints.

Container `CMD` runs `uvicorn src.main:app --host 0.0.0.0 --port 8000`.

## Routes

| Method | Path                          | Notes                                |
|--------|-------------------------------|--------------------------------------|
| GET    | `/health`                     | Liveness + dependency check          |
| POST   | `/users`                      | Register a user (scaffolding helper) |
| POST   | `/follows`                    | Create a follow edge                 |
| POST   | `/posts`                      | Upload via pre-signed URL flow       |
| POST   | `/posts/direct`               | Server-side upload (base64 body)     |
| GET    | `/posts/{post_id}/status`     | Post processing status               |
| GET    | `/timeline/{user_id}`         | Paginated home timeline              |

## Backing dependencies — in-memory ONLY

The container ships with **in-memory backends**. Redis, Cassandra, Kafka,
and S3 are **aspirational** per `IMPLEMENTATION_PLAN.md`; swap in real
implementations for prod by replacing the `InMemory*` instances at the
top of `src/main.py` with real clients (`redis.asyncio.Redis`,
`cassandra-driver`, `aiokafka`, `aioboto3`, ...), adding them to
`requirements.txt`, and reading the `REDIS_*`, `CASSANDRA_*`,
`POSTGRES_*`, `KAFKA_*`, `S3_*` env vars from `k8s/configmap.yaml`.

`k8s/` deliberately does **not** include Redis / Cassandra / Kafka / S3
manifests — they would be misleading dead weight until the app
actually consumes them.

## Files

```
Dockerfile               python:3.11-slim, non-root uid 10001, EXPOSE 8000
.dockerignore            excludes tests/, capacity/, docs, .git, caches
requirements.txt         fastapi, uvicorn[standard], pydantic
src/main.py              FastAPI app — wires services to in-memory backends
src/inmemory_clients.py  InMemoryRedis / DB / Queue / S3 / PushGateway
k8s/configmap.yaml       HOST, PORT, LOG_LEVEL, aspirational backend coords
k8s/deployment.yaml      api Deployment, 1 replica, probes on /health
k8s/service.yaml         ClusterIP :80 -> :8000
```

## Build & deploy

```bash
docker build -t instagram-timeline:dev .
docker run --rm -p 8000:8000 instagram-timeline:dev
curl http://127.0.0.1:8000/health

# In-cluster:
kubectl apply -f k8s/
kubectl port-forward svc/instagram-timeline 8000:80
```

## Known limitations

- **Single replica.** Timelines / follows / queues live in process
  memory; horizontal scaling requires real Redis + Kafka.
- **State is lost on pod restart.**
- Image-processing consumers exist in source but no worker is started;
  the upload path triggers an eager in-process fan-out so the timeline
  is populated immediately.
- `UploadAPI.get_upload_status` always returns `active` (source placeholder).
