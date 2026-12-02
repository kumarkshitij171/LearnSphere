# LearnSphere ai-service

Gives every lesson captions and a transcript. When the backend announces on Kafka that a lesson
is ready, the worker reads the audio of its lowest HLS rendition from the processed bucket,
transcribes it on the CPU with faster-whisper, stores the timed segments, and embeds passages of
about a minute into pgvector for later search. The api serves the captions to anyone who can
watch the lesson, a per-lesson status to the course's instructor, and an overview with Reprocess
and Reconcile to admins. Python 3.12 (FastAPI), two processes from one codebase: `ai-api` on port
`8087` and `ai-worker`. Postgres schema `ai`.

> How it is built and why: [`SYSTEM_DESIGN.md`](SYSTEM_DESIGN.md). Phase 1 (captions and
> transcript) is built and verified (3 Dec 2026).

**Not yet:** nothing here calls a language model or needs an AI account. Summaries, the tutor
(typed, then voice), the AI console and the lesson check are designed (Phases 2a–5), not built.
The passages are indexed, but no route reads them yet.

## Prerequisites

- [uv](https://docs.astral.sh/uv/); it fetches Python 3.12 (`.python-version`) if you lack it
- The local stack running: `docker compose up -d` from the repo root (Postgres on the
  `pgvector/pgvector:pg15-trixie` image, Kafka, LocalStack S3); Docker also runs the
  integration tests (Testcontainers)
- The backend running: it publishes `video.lifecycle` and answers `/api/v1/internal`
- Nothing extra for FFmpeg: PyAV's wheel bundles it

## Setup

```bash
uv sync                          # .venv from uv.lock, dev tools included
cp .env.sample .env              # ACCESS_TOKEN_SECRET and INTERNAL_API_KEY must match backend/.env
uv run alembic upgrade head      # schema `ai`, with pgvector installed inside it
```

## Run

```bash
uv run ai-api                    # http://localhost:8087/api/v1/ai/health
uv run ai-worker                 # Kafka consumer, job runner, reconcile
```

Or `make ai` from the repo root: the migration, then both processes; Ctrl-C stops both.

The worker loads each model on first use, so the first lesson it processes downloads Whisper
`small.en` and `BAAI/bge-small-en-v1.5` from Hugging Face into `AI_MODEL_CACHE_DIR` (default
`~/.cache/learnsphere-ai`): about half a gigabyte, most of it Whisper. On start it reconciles with
the catalogue, so lessons that were READY before the service existed are queued too.

## Test

The gate (`../REVIEW.md` §0.3):

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy                      # strict; src, tests and migrations
uv run pytest                    # integration tests need Docker and skip without it
```

## Layout

```text
ai-service/
├── pyproject.toml, uv.lock      dependencies, the two console scripts, ruff / mypy / pytest settings
├── alembic.ini, migrations/     Alembic for schema `ai` (versions/0001_ingestion.py)
├── src/ai_service/
│   ├── api_main.py              ai-api: the FastAPI app, routes under /api/v1/ai
│   ├── worker_main.py           ai-worker: consumer, job runners, reconcile loop
│   ├── config.py                settings from the environment and .env
│   ├── errors.py                error codes and the error body
│   ├── captions.py, state.py, log.py, waits.py
│   ├── api/                     health, lessons (transcript), instructor (Studio status), admin
│   ├── auth/                    access-token verification, the request context
│   ├── catalogue/               the backend's /api/v1/internal client, the access rule
│   ├── db/                      engine, models, repos/ (the queries)
│   └── ingest/                  events, jobs, reconcile, audio, transcribe, chunk, embed
└── tests/                       factories.py, unit/, integration/ (Testcontainers)
```

## API

Under `/api/v1/ai`. The token is the backend's access token, from `Authorization: Bearer` or the
`access_token` cookie; this service only verifies it. `X-Tenant-Id` is optional (default
`learnsphere`). Errors are `{ success: false, error, message }`: `AUTH` 401, `FORBIDDEN` 403,
`NOT_FOUND` 404, `VALIDATION` 400, `LESSON_NOT_READY` 409, `CATALOGUE_UNAVAILABLE` 503,
`INTERNAL` 500.

| Method | Path | Who |
|---|---|---|
| `GET` | `/health`, `/ready` | liveness; readiness (`503` while Postgres does not answer) |
| `GET` | `/lessons/{videoId}/transcript` | anyone who can watch the lesson, the free first lesson logged out included: `{ status, segments: [{ startMs, endMs, text }], summary: null }` |
| `GET` | `/courses/{courseId}/lessons/status` | the course's instructor or an admin: each lesson's status, for Studio |
| `GET` | `/admin/overview` | admin: lessons by status, the oldest waiting, the latest 50 failures |
| `POST` | `/admin/lessons/{videoId}/reprocess` | admin: run ingestion again from scratch (audited) |
| `POST` | `/admin/reconcile` | admin: run the reconcile sweep now (audited) |

`status` is `PENDING`, `PROCESSING`, `READY`, `NO_AUDIO` (no audio stream, or no speech heard) or
`FAILED`. OpenAPI: `/api/v1/ai/docs`.

```bash
curl -s localhost:8087/api/v1/ai/lessons/<videoId>/transcript   # a first lesson, logged out
curl -s localhost:8087/api/v1/ai/lessons/<videoId>/transcript -H "Authorization: Bearer $TOKEN"
```

`$TOKEN` is the `access_token` cookie from a signed-in browser session. For a new upload the
worker logs `video.ready <videoId>: QUEUED`, `Processing <videoId> (attempt 1)`, then
`<videoId> is READY`.

## Configuration

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | **required**; the shared Postgres (`postgresql+asyncpg://…`), schema `ai` only |
| `ACCESS_TOKEN_SECRET`, `INTERNAL_API_KEY` | **required**; the same values as `backend/.env` |
| `CATALOGUE_BASE_URL`, `CATALOGUE_TIMEOUT_SECONDS` | the backend, default `http://localhost:5000`, `3` s |
| `HOST`, `PORT`, `CORS_ALLOWED_ORIGINS`, `ACCESS_TOKEN_COOKIE` | ai-api: `0.0.0.0`, `8087`, `http://localhost:3000`, `access_token` |
| `KAFKA_BROKERS`, `KAFKA_GROUP_ID`, `KAFKA_TOPIC_VIDEO_LIFECYCLE` | default `localhost:9092`, `ai-service`, `video.lifecycle` |
| `LOCAL_STACK_DATA_SOURCE`, `LOCALSTACK_ENDPOINT`, `AWS_REGION`, `S3_PROCESSED_VIDEO_BUCKET` | where the HLS is read: `true` = LocalStack, `false` (the default) = real AWS, default credential chain |
| `AI_WHISPER_MODEL`, `AI_WHISPER_COMPUTE_TYPE` | default `small.en`, `int8` |
| `AI_EMBED_MODEL`, `AI_EMBED_DIM` | default `BAAI/bge-small-en-v1.5`, `384` (the only width the column takes) |
| `AI_MODEL_CACHE_DIR`, `AI_WORK_DIR` | models, default `~/.cache/learnsphere-ai`; scratch audio, default `learnsphere-ai` in the temp dir |
| `AI_WORKER_CONCURRENCY`, `AI_WORKER_LEASE_MINUTES`, `AI_RECONCILE_INTERVAL_MINUTES` | job runners (1–8, default `1`), `30`, `60` |
| `DEFAULT_TENANT`, `LOG_LEVEL` | `learnsphere`, `INFO` |

Both processes, and Alembic, refuse to start if a required key is missing or blank, or if
`AI_EMBED_DIM` is not `384`.

## Throughput

Measured during Phase 1 verification on an Apple M5 (10 cores, 16 GB): `small.en` int8 on the
CPU, one job runner (`AI_WORKER_CONCURRENCY=1`), LocalStack S3 on the same machine. The time is
the whole job, claim to `READY`: download, decode, transcribe, chunk, embed and write.

| Run | Audio | Job | Per minute of audio |
|---|---|---|---|
| First job after the worker starts (models read from the cache) | 60 s | 8.7 s | about 9 s |
| First job after the worker starts | 31 s | 4.7 s | about 9 s |
| Warm worker | 31 s | 3.6 s | about 7 s |

One runner works 7 to 9 times faster than real time, so an hour of lessons takes it about 7 to 9
minutes. The very first job on a machine also downloads the models, about half a gigabyte into
`AI_MODEL_CACHE_DIR`; that time depends on the network.

## Troubleshooting

- **Every request answers `503 CATALOGUE_UNAVAILABLE`**: the backend is down, or
  `INTERNAL_API_KEY` differs from the backend's.
- **Every signed-in request answers `401`**: `ACCESS_TOKEN_SECRET` differs from the backend's.
- **A lesson stays `PENDING`**: check the worker is running. A lost event is repaired by
  reconcile (hourly, or `POST /admin/reconcile`), or at once when someone opens the transcript.
- **A lesson is `FAILED`**: `SOURCE_MISSING` (the processed HLS is gone, as after a LocalStack
  restart: re-upload the lesson), `CORRUPT_MEDIA` (the segments cannot be decoded), `GAVE_UP`
  (four attempts failed: a transient error retried after 1, 5 and 30 minutes, or a worker that
  kept stopping mid-job). Reprocess it from the admin overview once the cause is fixed.
