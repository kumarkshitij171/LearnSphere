# CLAUDE.md — ai-service

Python 3.12 service that gives lessons captions and a transcript, and will host the AI tutor.
Two processes from one codebase: `ai-api` (FastAPI, port `8087`, routes under `/api/v1/ai`) and
`ai-worker` (the `video.lifecycle` consumer, a Postgres job queue, faster-whisper transcription,
fastembed embeddings, reconcile). Owns Postgres schema `ai`. Read the root `CLAUDE.md` alongside
this file — in particular **Ways of Working**: HLD and LLD are discussed and agreed before
implementation, and implementation lands in numbered phases.

## Read `SYSTEM_DESIGN.md` first

`SYSTEM_DESIGN.md` in this folder is the **plan of record**. **Phase 1 (captions and transcript)
is built and verified** on local infra (3 Dec 2026), its Verify list in Part III passed.
Phases 2a–5 (summaries, the tutor, the AI console, voice, the lesson check) are designed, not
built. Its package layout (§13) names modules
that do not exist yet (`llm/`, `agent/`, `tutor/`, `quiz/`, `voice/`): create each with the phase
that needs it, not before.

Wider context: `../ARCHITECTURE.md`, `../DATABASE_DESIGN.md`, and `../backend/SYSTEM_DESIGN.md`
Part VI (the producer side of `video.lifecycle` and `/api/v1/internal/lessons`).

## Commands

uv, never pip. Run everything from `ai-service/`: `Settings` reads `.env` from the working
directory.

```bash
uv sync                          # .venv from uv.lock, dev group included
cp .env.sample .env              # ACCESS_TOKEN_SECRET and INTERNAL_API_KEY = backend/.env's
uv run alembic upgrade head      # migrate schema `ai`
uv run ai-api                    # FastAPI on :8087
uv run ai-worker                 # consumer + job runners + reconcile
make ai                          # from the repo root: migrate, then both; Ctrl-C stops both

uv run ruff check .              # the gate: all four must pass
uv run ruff format --check .
uv run mypy                      # strict + pydantic plugin over src, tests, migrations
uv run pytest                    # integration tests skip without Docker
```

Infra first: `docker compose up -d` from the repo root (Postgres `5434` on the pgvector image,
Kafka `9092`, LocalStack `4566`). The backend must be running for the catalogue.

## Layout

```text
src/ai_service/
├── api_main.py        `ai-api`: create_app(settings, state=None), CORS, error handlers, routers
├── worker_main.py     `ai-worker`: work-dir sweep, consumer, N job runners, reconcile loop, shutdown
├── config.py          Settings (pydantic-settings): the only reader of the environment
├── state.py           AppState: what request handlers share, built at startup or by a test
├── errors.py          ErrorCode → status, AppError, the handlers that render every error body
├── captions.py        captions_status(asset): the status a viewer sees
├── log.py, waits.py   logging setup; sleep_or_stop
├── api/               deps.py (State, id params) · schemas.py (camelCase bodies) · health.py ·
│                      lessons.py (transcript) · instructor.py (Studio status) · admin.py
├── auth/              jwt.py (AccessTokenVerifier) · deps.py (Optional/User/AdminContext; the
│                      only place a token or X-Tenant-Id is read) · context.py
├── catalogue/         client.py (CatalogueClient, CatalogueUnavailable) · access.py
│                      (AccessChecker) · schemas.py (the backend's internal shapes)
├── db/                engine.py (search_path=ai, is_connection_error) · models.py · repos/ assets.py (the job queue),
│                      transcripts.py, audit.py
└── ingest/            events.py · lifecycle.py · consumer.py · jobs.py · reconcile.py ·
                       audio.py · transcribe.py · chunk.py · embed.py · storage.py (S3) · types.py
migrations/            env.py (schema `ai`, version table in `ai`) · versions/0001_ingestion.py
tests/                 factories.py · unit/ · integration/ (Testcontainers)
```

## Pipeline

1. The backend publishes `video.ready` (on a transition into READY: `readyAt`, `hlsMasterPath`,
   `duration`) and `video.removed` (`DELETED` / `REPLACED` / `RETRANSCODE`) on `video.lifecycle`.
2. `LifecycleConsumer` turns each event into a write on `ai.lesson_assets` (`enqueue_version` /
   `remove_if_not_newer`) and commits the offset after it. That is all the consumer does.
3. A `JobRunner` claims the next due row (`FOR UPDATE SKIP LOCKED`) with a lease it renews every
   third of `AI_WORKER_LEASE_MINUTES`.
4. **TRANSCRIBE**: the catalogue's titles prime Whisper; the lowest-bandwidth rendition's
   segments are downloaded, joined, decoded to 16 kHz mono and transcribed; the segments replace
   `transcript_segments` and stamp `transcript_at`.
5. **INDEX**: 45–60 s passages, embedded; they replace `lesson_chunks` and stamp `indexed_at`,
   `index_version`, `embedding_model`.
6. The row ends `READY`, or `NO_AUDIO` when nothing was heard. Transient errors retry after 1, 5
   and 30 minutes, then `GAVE_UP`; `SOURCE_MISSING` and `CORRUPT_MEDIA` are permanent; a lesson
   the catalogue no longer has READY is `REMOVED`.
7. Reconcile (at start, every `AI_RECONCILE_INTERVAL_MINUTES`, and `POST /admin/reconcile`) walks
   the catalogue's READY lessons: queues missing or newer versions, re-queues indexes built by
   older code or another embedder, and removes what the catalogue no longer lists as READY.

## The rules that carry this service

- **Schema `ai` and nothing else.** Models sit on `MetaData(schema="ai")`, the engine sets
  `search_path=ai`, raw SQL is schema-qualified (`ai.lesson_chunks`), Alembic keeps its version
  table and the pgvector extension in `ai`. Nothing reads or writes `public`.
- **The catalogue only through the backend's internal API.** `CatalogueClient` calls
  `/api/v1/internal/lessons`, `/courses` and `/enrollments` with `X-Internal-Api-Key`. Any answer
  other than 200 or 404, a timeout, or a shape that no longer parses raises
  `CatalogueUnavailable`, which the api renders as `503 CATALOGUE_UNAVAILABLE`: access fails
  closed, never open.
- **Tokens are verified, never issued.** `AccessTokenVerifier` pins HS256 (the header's `alg`
  must say so, so `none` and algorithm confusion are refused) and requires `exp` and `id`, with
  5 s of skew. `auth/deps.py` is the only place that reads a token: the Bearer header first, then
  the `access_token` cookie. No signing code belongs here; the secret is shared with the backend,
  so that rule holds by convention, as in order-service.
- **Kafka is a hint, Postgres is the queue (D3).** The consumer only records work; a connection
  error holds the record and retries it (`is_connection_error`), anything else that stops a record
  being written is logged and skipped. A failed commit after a rebalance is logged (the batch comes
  again), and a Kafka failure restarts the consumer, not the worker. Work is claimed
  from `ai.lesson_assets`, never run inside a Kafka handler. A lost event is repaired by
  reconcile, or by a transcript request (below).
- **Versions, not arrival order.** `source_version` is the backend's `readyAt` (D2).
  `enqueue_version` takes only a newer version and drops the old transcript at once, so old
  captions never play over a new file; `remove_if_not_newer` ignores a removal older than the
  version stored.
- **Every stage idempotent and stamped.** A stage replaces its rows (delete, then insert) and
  stamps the asset in one transaction, after `lock_if_held` has re-checked that the job still
  holds the lease on the same version; if not, it raises `Superseded` and the work is dropped.
  A crash resumes at the first missing stamp. GENERATE (Phase 2a) must follow the same shape.
  Bump `INDEX_VERSION` (`ingest/chunk.py`) when chunking or the embedding input changes:
  reconcile then re-indexes every READY lesson.
- **Model work runs off the event loop.** Whisper and the embedder run on the worker's executor
  (`JobRunner._off_loop`, `AI_WORKER_CONCURRENCY` threads named `ai-model`); decoding and file
  I/O go through `asyncio.to_thread`. A blocking call on the loop stalls Kafka and the lease
  heartbeats, and a lapsed lease lets another runner claim the same lesson.
- **Admin actions write `ai.audit_events`.** The table is append-only (a trigger refuses UPDATE
  and DELETE) and holds ids, never names or emails. An action that changes a row audits in the
  same transaction: `reprocess` locks the row, requeues it and calls `audit.record` before one
  commit. `reconcile` is many small idempotent transactions, so it writes one row when it
  finishes, or when the catalogue fails it.
- **Captions go to anyone who can watch a lesson; every other AI feature is full access only.**
  `AccessChecker.can_watch` (full access, or the backend's `freePreview`: `ANYONE`, or
  `LOGGED_IN` for a signed-in viewer) gates the transcript route and nothing else. Summaries, the
  tutor and the lesson check will gate on `has_access`: admin, the course's instructor, or
  enrolled (cached in process, allow 60 s, deny 10 s). Never re-derive the free-preview rule; it
  is the backend's `freePreviewFor`.
- **No lesson id to a viewer without access.** A lesson id is a stream key (`../REVIEW.md`
  §4.1). The transcript route takes an id and returns none; ids go out only to the course's
  instructor (Studio status) and to admins.
- **One error shape.** Raise `AppError(ErrorCode, message)`; `errors.py` renders
  `{ success: false, error, message }` with the code's status, and request validation answers
  400 `VALIDATION`, not FastAPI's 422. Never build an error response in a route; the `/ready`
  probe's `{ status }` is the one non-error body with a 503.

## Gotchas

- **Never `alembic revision --autogenerate`.** `migrations/env.py` keeps Alembic to schema `ai`
  (`include_name`), so a comparison never sees the backend's `public` tables, but the models
  leave out the hand-written indexes and `lesson_chunks.tsv` / `.embedding`, so autogenerate
  proposes dropping them (`uv run alembic check` lists them). Write each migration by hand with
  `op.execute`, schema-qualified, as `0001_ingestion.py` does; never `Base.metadata.create_all`.
- Alembic reads `DATABASE_URL` through `get_settings()`, so it needs the required keys too.
- `AI_EMBED_DIM` must be `384`, the width of `ai.lesson_chunks.embedding` (`config.py` refuses
  anything else). Another embedder size means a migration and a re-embed.
- The models load on first use, not at startup: the first lesson downloads about half a gigabyte
  into `AI_MODEL_CACHE_DIR`. No system FFmpeg is needed; PyAV's wheel bundles it.
- Audio is decoded by `decode_pcm` (`ingest/audio.py`) with PyAV directly, not
  `faster_whisper.decode_audio`, which passes PyAV 19 an argument it no longer accepts.
- A transcription cannot be interrupted. On shutdown the job is released without counting the
  attempt, and the process exits without waiting for the thread (`os._exit`).
- `GET /lessons/{videoId}/transcript` can write: a READY version with no asset, or a newer one
  than stored (a lost event), is queued on the spot. The worker sees it within its 10 s idle poll.
- The access cache lives in each process (at most 10 000 entries), so a refund takes up to 60 s
  to remove access.
- The secrets are `SecretStr`; `get_secret_value()` is called only where the value is used (the
  verifier, the catalogue client's header). Never log one.
- `aiokafka`, `faster_whisper`, `fastembed` and `testcontainers` are untyped
  (`ignore_missing_imports`); PyAV ships its own types. Their `Any` stays inside the module that
  wraps them (`consumer.py`, `transcribe.py`, `embed.py`); there is no `# type: ignore`,
  `# noqa` or `cast` in the code.

## Tests

`tests/factories.py` builds what tests need without the shell's secrets: `make_settings()` (never
reads `.env`), and `access_token()` / `make_token()`, signed like the backend's token.
`create_app(settings, state)` takes a test `AppState` (a fake catalogue, a Testcontainers session
factory) and then builds no engine or client of its own. pytest runs in `asyncio_mode = "auto"`
on one session-scoped loop. Integration tests carry the `integration` marker and share one
Testcontainers Postgres on the compose image, migrated with Alembic; they skip when Docker is
unreachable. A new route or stage arrives with tests (`../REVIEW.md` §0.3).

## Comments

Minimal, generic, to the point. One short line explaining *why* beats a block restating *what*.
No docstring on a self-explanatory function.
