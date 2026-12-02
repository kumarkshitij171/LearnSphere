# LearnSphere — Roadmap

**This is the live roadmap.** It is derived from the design documents, not a
substitute for them: every item points at the design that explains *why*. If
this file and a design document disagree, the design document wins and this file
needs updating.

| Where the reasoning lives | |
|---|---|
| `ARCHITECTURE.md` | system boundaries, current vs target topology, technology now/next, the scaling plan, deployment |
| `DATABASE_DESIGN.md` | data ownership, schema boundaries, money, indexes, migrations, retention |
| `<service>/SYSTEM_DESIGN.md` | per-service HLD, LLD and phase plan |
| `docs/diagrams/` | diagram-as-code, rendered in the Eraser workspace **LearnSphere - System Architecture** |
| `BUGS.md` | known defects — open and fixed. This file is what to build; that one is what is wrong |

The original pre-rewrite brain-dump is archived at
`video-transcoder/docs/archive/original-todo.md`. It describes a design that was
deliberately not built — nothing in it is outstanding work.

**How to use this file.** Work proceeds one phase at a time. A phase is done when
it compiles, runs, and does what it claimed — not when the code is written.
Mark `[~]` for "written but unverified" rather than `[x]`; an honest `[~]` is
worth more than an optimistic tick.

---

## Where we actually are

| Service | State |
|---|---|
| `frontend/` | **Working.** Auth, catalogue, admin, course management, upload component, HLS playback; course page public (29 Nov 2026) |
| `backend/` | **Working.** Auth + RBAC + catalogue + video intake + internal API. Commerce Phase 0 shipped; public course read + id-free lesson thumbnails |
| `video-transcoder/` | **Working.** Phases 1, 2, 3a done: Kafka → probe → source-aware HLS ladder (up to 4K, never upscaled, portrait kept) + poster → S3 → callback; serves HLS from S3 |
| `notification-service/` | **Phases 0–5 built** (email, FCM push, Twilio SMS, retry topics + DLQ + replay, Redis rate limits, metrics, seeding); the only email sender. Critical-message availability (§14) designed, not built |
| `order-service/` | **Phases 1–6 built and verified on local infra** (mock end to end; Razorpay test mode in a browser; Stripe unit-tested only). Observability (§12.6) still owed |
| `ai-service/` | **Phases 0–1 done and verified** (3 Dec 2026, on `feat/ai-service`): captions and a transcript for every lesson from local Whisper, and the search index the tutor will use. Phase 2a waits on LiveKit keys and the open §19 decisions |
| Tests | Jest (`backend/`), `node:test` (`video-transcoder/`), Vitest for `lib/` only (`frontend/`), Maven in both Spring services |
| Observability | No metrics backend, no tracing |
| Deployment | `deploy/` manifests do not describe this system |

---

## P0 — Commerce

The revenue path. Design: `order-service/SYSTEM_DESIGN.md` Part III.

- [x] **Phase 0 — catalogue prerequisites in `backend/`**
      `internalAuth.ts`, `internal.routes.ts`, `internal.controller.ts`,
      `getCourseForCatalogue` + `getEnrollment`, `utils/money.ts`,
      `Enrollment.orderId`/`source`/`revokedAt`, `Course.currency`.
  - [~] `tests/integration/internal.routes.test.ts` — cannot compile without
        network access for `prisma generate`. Run `npx prisma generate && npm test`
        on a networked machine to close this out.
- [x] **Phase 1 — order-service skeleton on the mock provider** — built and run on local infra;
      the mock purchase runs create → webhook → `PAID` → `order.paid` → enrolment → receipt
  - [x] Align the scaffold: Java 21, Boot 4.0.3, `com.lms.order_service`, dependency set
  - [x] Flyway `V1__orders_baseline.sql` — five tables (`refunds` lands as V2 in Phase 6), `ddl-auto=validate`
  - [x] JWT filter + `OrderContextHolder`, fail-fast on missing secrets
  - [x] `PaymentProvider` + `PaymentProviderRegistry` + `MockPaymentProvider` + dev mock gateway
  - [x] `OrderStateMachine`, `CatalogueClient`, `POST /orders`, `GET /orders/{id}`
  - [x] Outbox + `@Scheduled` relay with `FOR UPDATE SKIP LOCKED`
  - [x] Unit tests — **48/48 pass** across Phases 1–6
  - [~] `OrderFlowIntegrationTest` (Testcontainers) written, **not run** — needs Docker
  - [ ] `@DataJpaTest` on the partial unique index (the race itself is covered by the integration test's replay cases)
  - **Verify:** create an order against a real course, POST the dev mock webhook,
    see `order.paid` land in Kafka UI on `:8080` — steps in `order-service/SYSTEM_DESIGN.md` Phase 1
- [x] **Phase 2 — enrolment actually granted** — backend Jest 125/125; also fixed `isEnrolled` ignoring `revokedAt` and the re-grant upsert
      `backend`'s first Kafka consumer; `enrollInCourse` gains `orderId`/`source`;
      `POST /courses/:id/enroll` becomes an `INSTRUCTOR`/`ADMIN` grant endpoint
      returning `402 { requiresOrder: true }` to students.
  - **Verify:** the Phase 1 flow flips `GET /courses/:id` to `enrolled: true`, and
    replaying the same event twice still yields one enrolment row
- [x] **Phase 3 — receipts** — `NotificationPublisher`, `name` in the access token, notification-service seeding + compile fixes
      `NotificationPublisher` writes `NotificationMessage`s to the outbox.
      **No Java changes in `notification-service`** — but it needs its Phase 1
      compiled and Phase 1b (template seeding) done first.
  - **Verify:** an email arrives, and a redelivered `order.paid` does not send a
    second one
- [~] **Phase 4 — Razorpay + the frontend buy flow** (they land together; neither
      is testable alone)
  - [x] `RazorpayPaymentProvider`, signature verification against the raw body
  - [x] Order expiry + the reconciliation sweeper (`FOR UPDATE SKIP LOCKED`, no leader election)
  - [x] cancel / retry / providers endpoints, per-user Redis rate limit, CORS
  - [x] Frontend: client factory, `orders.service.ts`, Buy flow, honest polling, purchases page
  - [ ] **Observability for this service (`SYSTEM_DESIGN.md` §12.6) — not built.**
        Still required **before** the first real payment
  - [x] Test-mode Razorpay run in a browser (2026-11-03, ngrok for the webhook): with
        signed webhooks the order is `PAID` within a second; with every webhook rejected,
        the sweeper recovered the order from Razorpay ~10 min after checkout. A full refund
        from the admin panel revoked the enrolment (`refund.processed` arrived signed), and
        buying the same course again re-granted it
  - [ ] Buy panel on the slow path: polling gives up after ~6 min, before the sweeper
        can settle the order, and once showed a stuck "Buy now" spinner instead of the
        "still waiting" message
  - **Verify:** a test-mode card buys a course end to end in the browser; kill the
    webhook deliberately and watch the sweeper recover the order
- [x] **Phase 5 — Stripe.** The seam held: only `provider/stripe/` and config changed
- [x] **Phase 6 — refunds and admin.** `RefundService`, admin endpoints,
      `order.refunded` → enrolment revocation (full refunds only), purchase history + admin refund UI
- [ ] **Receipts a buyer can keep.** Today a paid order's receipt is only a notification
      (email, in-app, push). Add a receipt page on Purchases with a PDF download, carrying the
      order id, course, amount, gateway and paid-at time. `order-service` owns the receipt
      number. A refund gets a matching credit note. Open question: does it also need to be
      a GST tax invoice?
  - **Verify:** buy a course, open Purchases and download the PDF. Its total matches the
    `orders` row and the receipt email.

---

## P1 — Playback off the transcoder

The highest-leverage scalability change available. Today every HLS segment is
proxied through the Node process that also runs FFmpeg
(`ARCHITECTURE.md` §6.2, `video-transcoder/SYSTEM_DESIGN.md` §4.1).

- [x] **transcoder Phase 1 — delete the dead weight, fail fast**
  - [x] Delete `src/services/db.service.ts`, `prisma/`, the `postinstall`
        `prisma generate`, `DATABASE_URL` (`DATABASE_DESIGN.md` §3.2)
  - [x] Resolve `src/utils/transcode.js` vs the TypeScript source — not imported;
        kept as the standalone POC, checked by `scripts/transcode.sh`
  - [x] Require `TRANCODER_API_KEY`, both buckets and FFmpeg **at startup** —
        today a missing key silently skips the callback and the video sits at
        `UPLOADED` forever
- [x] **transcoder Phase 2 — make the consumer honest**
  - [x] Classify transient vs permanent and **rethrow** transient, so Kafka
        actually redelivers. Today the handler swallows errors, which *commits*
        the offset — the retry the comment promises does not happen
  - [x] Heartbeat during the job, so a long encode is not evicted from the
        consumer group mid-job (verified with a 72 s 4K job)
  - [x] Bounded retry with backoff on the backend callback
  - [x] Readiness that reports consumer-group membership
  - **This is the prerequisite for running more than one replica**
- [ ] **transcoder Phase 3 — output quality and parallelism** (3a done, 3b open)
  - [x] **3a** — source-aware ladder (`video-transcoder/SYSTEM_DESIGN.md` §7.1):
        probe first, native top rung up to 2160p, never upscaled, portrait and 4:3
        kept undistorted, aligned keyframes, `veryfast`; duration, renditions and
        a failure `errorCode` reported back; `poster.jpg` per video
  - [ ] **3b** — encode rungs in parallel with a bounded worker count (or one decode + `split`)
  - [ ] Optionally widen the callback with per-rung `jobs[]` so
        `VideoTranscodeJob` finally gets rows and progress is real
- [ ] **transcoder Phase 4 — CloudFront in front of `processed-videos`**
      Signed URLs or cookies; delete the HLS mount; `frontend/lib/playback.ts`
      points at the CDN
- [ ] **frontend Phase 4 — upload UX**
      Progress on the direct PUT; backoff polling with an honest terminal
      message; branch on `status` before resolving a playback URL
- [ ] **Verify the whole chain on local infra**, end to end in a browser

---

## P2 — Service split

Design: `backend/SYSTEM_DESIGN.md` §4 and Phase 7; `ARCHITECTURE.md` §4.2.
**Do the backend layering phases first** — moving tangled code is how a
migration becomes a rewrite.

- [x] **backend Phase 1 — one Prisma client.** Done 29 Nov 2026: `utils/prisma.ts`, 8 files migrated,
      `utils/db.ts` deleted, awaited connect + disconnect on shutdown; measured one pool of 20. Was: `new PrismaClient()` in
      **seven** production files; each pool is `num_cpus × 2 + 1`, so one
      eight-core process can reach ~119 connections against a `max_connections`
      of 100, and two services cannot share a `$transaction`.
      **This blocks running more than one backend replica.**
- [ ] **backend Phase 2** — `auth.service.ts` rename + `persistSession`/`revokeSession`
- [ ] **backend Phase 3** — user data access into `user.service.ts`; 9 call sites
      out of `user.controller.ts`. The one phase with real risk
- [ ] **backend Phase 4** — `ownership.ts` via `course.service`; ESLint with the
      `no-restricted-imports` guard; delete the legacy presign route
- [ ] **backend Phase 5** — split `auth.controller` from `user.controller`
- [x] **backend Phase 6** — `prisma migrate` cutover (baseline `0_init`, verified on a scratch DB, resolved on dev) (`DATABASE_DESIGN.md` §8.2).
      **Trigger: the first environment whose data we would be sorry to lose**
- [ ] **Write `course-service/SYSTEM_DESIGN.md`** — it does not exist, and the
      split must not start without it. Open questions it has to answer:
      what it owns (`Course` + `Enrollment` + `Video`), and in what stack
- [ ] **backend Phase 7** — move the course domain out; `backend` becomes
      `auth-service`

---

## P3 — Event ground truth

Today `video.uploaded` is published by the backend's `confirm` call, so an upload
that completes but is never confirmed is invisible. The object event is the truth.
`backend/services/sqs.service.ts` already unwraps the SNS envelope LocalStack
adds; `startSQSConsumer` is written and **never invoked** — keep it, do not delete.

- [ ] `s3:ObjectCreated` → SNS → SQS on `raw-videos`
- [ ] Invoke `startSQSConsumer` and bridge SQS → Kafka
- [ ] Reconcile with the `confirm` path so a video is not transcoded twice
      (the `Video.status` guard is the dedup point)
- [ ] Decide `bullmq`'s fate: it is a dependency imported nowhere, kept
      deliberately. It only earns its place if a Node service needs delayed or
      scheduled jobs that Kafka models badly (`ARCHITECTURE.md` §5.2)

---

## P4 — Notifications

Design: `notification-service/SYSTEM_DESIGN.md` §12. **Phases 0–5 built** (status corrected
29 Nov 2026 from the code: `PushSender`, `SmsSender`, `DeadLetterService`, `RateLimitService`,
`NotificationMetrics`, `TemplateSeeder` all exist). Still open: §14 critical-message availability.

- [x] **Phase 1 — email end to end.**
- [x] **Phase 1b — template seeding.** `resources/seed-templates/*.json` + `TemplateSeeder`.
      `account-activation` not ported yet (needed only for the Phase 5 cutover)
- [x] **Phase 2 — push via FCM.** `firebase-admin`, `PushSender`,
      `sendEachForMulticast`, deactivate `UNREGISTERED` tokens. Frontend: service
      worker, `getToken()`, `POST /api/v1/devices` after login
- [x] **Phase 3 — retry topic, DLQ, admin replay**
- [x] **Phase 4 — rate limiting + metrics.** Redis sliding window per
      `(tenantId, channel)` so one tenant's blast cannot starve another's
      transactional mail
- [x] **Phase 5 — SMS, and the backend cutover.** Port
      `backend/views/activationMail.ejs` to an `account-activation` template,
      replace the `sendMail()` call in `registerUser` with a Kafka publish, then
      delete the backend's nodemailer path. **Deliberately last** — signup works
      today and there is no reason to risk it before the delivery path has
      proven itself

---

## UI configuration

Design: `backend/SYSTEM_DESIGN.md` Part IV (storage, contract, phases) and
`frontend/SYSTEM_DESIGN.md` Part IV (consumption, the VS Code-style editor).
**U1–U4 built.** Run `npx prisma db push` (3 new tables) and `npm install` in `frontend/`.

- [x] **U1 — contract + storage.** Jest 38 new tests; validator is in-house (no `ajv` offline). JSON Schema + default in `backend/config/ui/`,
      Prisma models, ajv validator, public read + admin routes, seed on boot, export script
- [x] **U2 — frontend reads config.** Server-side fetch in the root layout, provider,
      fallback to today's UI; sidebar, brand, announcement, feature toggles
- [x] **U3 — the editor.** Not yet opened in a browser `/admin/ui-config`: Monaco diff, schema validation +
      autocomplete, Problems, autosave draft, publish, timeline, rollback
- [x] **U4 — preview, compare any two versions, theme tokens**
- [ ] `npm run build` + Playwright: admin edits a label → publish → sidebar shows it; student gets redirected and 403

## UI — visual design language

Design: `frontend/SYSTEM_DESIGN.md` Part VIII. **Direction A · Studio agreed and built (28 Oct 2026).**
Replaced the generated look (glass, gradient text, lime-on-black, fabricated stats and testimonials).

- [x] **V0a** — semantic tokens, codemod over 44 files (300 replacements), `check-styles` in `npm run lint`
- [x] **V0b** — UI-config **v2** (`mode` + `highlight`, migration, Jest), studio/theater tokens, Geist, primitives, player scoped dark; **live DB published to v3**
- [x] **V1** — app shell, ⌘K palette, dashboard (student, instructor, empty), `lib/activity.ts` (Vitest), viewer light/dark toggle
- [x] **V2** — landing + auth pages from config (features, instructor steps, FAQ, CTA, auth panel); no invented claims
- [~] **V3** — course/lesson thumbnails + `coverVideoId` + random poster frame (backend/transcoder by agent; verify), covers, Explore
- [x] **V4** — studio/admin/purchases restyled by codemod pass 2; `check-styles` bans blur, gradients, 2xl/3xl radius, `font-display`
- [~] **In-app notification inbox** — `IN_APP` channel + `/notifications/inbox` (notification-service), bell popover (frontend)
- [ ] **Push (FCM)** — waiting on a Firebase project: web config in `frontend/.env.local`, service-account JSON + `PUSH_ENABLED=true` in `notification-service/.env`

## Public course pages, free previews, instructor profiles

Design: `backend/SYSTEM_DESIGN.md` Part V, `frontend/SYSTEM_DESIGN.md` Part IX.
**Approved 29 Nov 2026. Phases 0, 1, 3 and 3b built and verified; Phase 2 next.**
§24 defaults taken until you say otherwise: `/explore` stays login-only (Q1), usernames for
instructors only (Q2), no thumbnail resizing yet (Q3).

- [x] **Phase 0** — instructor email out of every course response. `instructorSelect` is
      `{ id, name, avatar }`; a test fails if any course query selects `email` again
- [x] **Phase 1** — public course page; every lesson's thumbnail via an id-free route (the reported bug)
  - [x] `optionalAuth` (no token → anonymous; a bad or expired one → 401 so the client refreshes)
  - [x] `GET /courses/:id` public; `curriculum[]` = `{ position, title, duration, thumbnailUrl }`, no ids
  - [x] `GET /courses/:id/lessons/:position/thumbnail` streams the upload, else the poster; never redirects
  - [x] Frontend: `useOptionalUser`, `PublicHeader` (shared with the landing page), `ViewerShell`,
        `CurriculumList`, "Log in to buy" with `?next=` honoured on login, signup, verify (same-origin only)
  - **Verified 29 Nov:** logged out, the page renders and lists every lesson with its image (title card
    where none exists); no lesson id in the response or the DOM; Log in → back on the course.
    Jest 290, Vitest 39, `next build` clean
- [ ] **Phase 2** — unique usernames, public `/instructors/[username]`, Studio profile form
- [x] **Phase 3** — up to 2 free preview lessons per paid course, playable when logged in
      (built before Phase 2: it does not depend on usernames)
  - [x] Migration `lesson_previews` (`Video.isPreview`, default false — additive, one statement)
  - [x] `PATCH /video-upload/:id { isPreview }`: owner only, paid courses only (400), cap of 2 in one
        transaction behind `SELECT … FOR UPDATE` on the course (409 `PREVIEW_LIMIT`); failed lessons don't count
  - [x] Playback check `owner || admin || enrolled || (isPreview && course published)`; still needs a login
  - [x] `curriculum[].isPreview` for everyone; `videoId` on a preview for logged-in viewers only
  - [x] Studio: "Free preview" switch in Edit lesson (disabled at 2 of 2), badge on the lesson row
  - [x] Course page: "Watch a free preview" / "Log in to watch a free preview", playable preview rows,
        the preview plays under "Free preview — buy to unlock all N lessons"; progress kept like any lesson
  - **Verified 29 Nov on local infra with a paid course uploaded and transcoded through the real
    pipeline:** student plays a preview (HLS from S3), gets 403 on both locked lessons; logged out sees the
    badge and "Log in to watch", and no lesson id anywhere; two concurrent toggles against the real DB
    — one 200, one 409, never 3 previews (3 runs); a third preview refused; Studio switch disabled at
    2 of 2. Jest 302, Vitest 39
  - **Bug found and fixed while verifying:** the course page fetched the course in parallel with the
    session check. An expired access cookie is *dropped by the browser* (its `maxAge` equals the token
    TTL), so that request went out anonymous and got no preview ids, while the session check refreshed
    and showed the user as logged in. `optionalAuth`'s 401-on-expiry never fires on the web for this
    reason. Public pages must load data **after** `useOptionalUser` settles
- [x] **Phase 3b — lesson 1 always free (D7/D8, 29 Nov 2026).** Anyone, logged out included, plays the first
      lesson of every course; it doesn't use one of the 2 preview picks. Resolves the old `coverVideoId` concern.
      Verified logged out in the browser (lesson 1 plays, lesson 3 → 401); Jest 316 → 330 with the security tests

## AI tutor (`ai-service`)

Design: `ai-service/SYSTEM_DESIGN.md` (what is built, how the AI works, agent control),
`backend/SYSTEM_DESIGN.md` Part VI, `frontend/SYSTEM_DESIGN.md` Part X. Diagram:
`docs/diagrams/10-ai-tutor.eraser`.
**Phases 0 and 1 agreed 2 Dec 2026** (D1–D5, D7, D8, D11; D9 amended so captions reach anyone who can
watch a lesson). Phases 2a–5 still await review. Work is committed on branch `feat/ai-service`; not merged, not pushed.

- [x] **Phase 0 — groundwork** (backend and infra, no AI code) — verified 2 Dec 2026
  - [x] `Video.readyAt` (backfilled for 23 READY lessons); `video.lifecycle` events (`video.ready`, `video.removed`)
  - [x] `GET /internal/lessons/:videoId` (with `position`, `freePreview`) and `GET /internal/lessons`
  - [x] Postgres image → `pgvector/pgvector:pg15-trixie`, after a `pg_dump` (`.local/backups/`); LocalStack
        untouched. Trixie, not the bare `pg15` tag: that one is bookworm and mismatches the volume's collation
  - [x] UI-config flags `aiTutor`, `aiVoice`, `lessonCheck`
  - **Verified:** upload → `video.ready` with the DB's `readyAt`; a repeated READY → nothing; five concurrent
    READY callbacks (real Postgres) → exactly one; replace →
    `REPLACED` then a later `video.ready`; retry → `RETRANSCODE`; lesson and course delete → `DELETED` per
    lesson; all in Kafka UI. Internal routes live: `ANYONE`, `LOGGED_IN`, keyset walk = 24 READY lessons.
    Jest 330 → 373, tsc clean; frontend lint/tsc/Vitest 46; all five apps start; pgvector 0.8.7 in a scratch schema
- [x] **Phase 1 — captions and transcript** (needs no AI account) — verified 3 Dec 2026
  - [x] Service skeleton, Kafka consumer, Postgres job queue, reconcile, read repair
  - [x] Audio from the processed bucket, local transcription, chunks and embeddings
  - [x] Captions in the player; Transcript tab; Studio lesson status
  - [x] `/admin/ai` Overview, lessons only, with Reprocess and Run reconcile (both audited)
  - **Verified:** an upload got captions on its own (60 s of audio in 8.7 s, cold); a replace swapped
    them; a silent lesson → `NO_AUDIO`; a lesson the service had never seen got them from reconcile;
    the free first lesson's captions play logged out; a paid lesson → 401 anonymous, 403 without access;
    Transcript tab search and click-to-seek; Studio chips; console Reprocess and Run reconcile with their
    audit rows. About 7–9 s per minute of audio on an Apple M5 (`ai-service/README.md`). pytest 675
    (478 unit, 197 integration), ruff and mypy strict clean; frontend lint, tsc, Vitest 55
- [ ] **Phase 2a — tutor by typing, and summaries**
  - [ ] *Prove first:* LiveKit Inference streams from a plain process outside a room
  - [ ] Agent config seeded from git; frames; turn runner; retrieval; citations; traces
  - [ ] Tutor tab; summary in the Transcript tab; quotas; course switches
  - [ ] Eval cases; retrieval runner in CI; one answer run to pick the default model
- [ ] **Phase 2b — the AI console**
  - [ ] Agent builder: canvas, node panel, LLM and Context tabs, Pipelines, Chat test
  - [ ] Draft, validate, publish, roll back; Traces with the context inspector
- [ ] **Phase 3 — tutor by voice**
  - [ ] LiveKit agent built from nodes; sessions; mic; live transcript in the thread
  - [ ] Paths and hand-offs live; `wrap_up`; adding nodes; Test Agent
- [ ] **Phase 4 — lesson check**
  - [ ] Question bank with the second-pass check; engine; evidence-based grading
  - [ ] Text and voice check at lesson end; `lesson_check` node; Studio question editor
- [ ] **Phase 5 — before real users**
  - [ ] Evals tab; sampled judge; usage and cost view; retention jobs; metrics and alerts

Needs from you: the rest of `ai-service/SYSTEM_DESIGN.md` §19 (Q6 is answered) when Phase 2a starts,
and the LiveKit Cloud URL, key and secret then.

## Next — Git hooks with Husky

**Added 29 Nov 2026 as the next piece of work.** Not designed yet: per Ways of Working, a short
design note (what each hook runs, and its time budget) comes first and gets a reaction before any
setup. Starting point:

- **Root `package.json`** (private, dev-only) holding `husky` + `lint-staged`, with a `prepare`
  script. The repo has none today: every service carries its own, and the Spring services have none.
- **pre-commit** (seconds, staged files only):
  - lint-staged: `next lint` + `check-styles` for `frontend/`, `tsc --noEmit` for whichever Node
    service has staged files (`backend/`, `frontend/`, `video-transcoder/`).
  - Refuse staged secrets: any `.env` (not `.env.sample`), `.local/`, and tokens such as
    `github_pat_…`, `rzp_live_…`, `sk_live_…`. Today a token sits in the remote URL, so this
    matters.
- **commit-msg**: refuse a `Co-Authored-By` or "Generated with" line (root `CLAUDE.md` rule), and
  keep the `feat:` / `fix:` / `docs:` prefixes already used.
- **pre-push** (slower): tests of the services the push touches — Jest (`backend`), Vitest
  (`frontend`), `node:test` (`video-transcoder`), `./mvnw -q test` (`order-service`,
  `notification-service`). Remember `npx prisma generate` before the backend's Jest.
- Open: backend has no lint script yet (ESLint is backend Phase 4); hooks stay a convenience and
  `--no-verify` remains possible, so CI (P5) is still the real gate.

## P5 — Operability

Nothing here is optional before real users; it is only cheap to defer while
there are none.

- [x] **Settle the port disagreements.** Done 29 Nov 2026: `5000`/`7000` everywhere (only `frontend/src/config/env.ts`'s fallbacks were off). `backend` defaults to `5000` and the
      frontend expects `5001`; the transcoder defaults to `7000` and the frontend
      expects `7070`. One decision, then fix `.env.sample`, `frontend/src/config/env.ts`,
      `README.md` and `deploy/lms-deployment.yaml` **together** (`ARCHITECTURE.md` §9)
- [ ] **Metrics.** `micrometer-registry-prometheus` in both Spring services
      (Actuator is already on the classpath), Prometheus + Grafana
- [ ] **Tracing.** OpenTelemetry, with the trace id propagated onto Kafka headers
      so a purchase can be followed across four processes
- [ ] **Alerts that matter:** outbox depth rising, any amount mismatch, any
      invalid webhook signature, DLQ non-zero, `PENDING` order backlog growing
- [ ] **Fix `deploy/lms-deployment.yaml`** — it declares `containerPort: 3000`
      for the backend, one replica everywhere, and no `order-service`
- [ ] **Health probes** on every service; readiness gated on the datastore
- [ ] **Ingress with one origin**, path-routed, so the auth cookie keeps working
      across services in production (also needed by commerce Phase 4)
- [ ] **Managed stateful services** in production: RDS, ElastiCache, MSK,
      DocumentDB or Atlas. The compose file stays the dev story
- [ ] **Secrets** out of env files into SSM / Secrets Manager
- [ ] **CI**: `prisma generate` → `npm test` → `./mvnw test` → build. Note the
      ordering: without `prisma generate`, every backend suite importing a route
      fails to *compile* and it looks like a broken test suite

---

## Tests — the standing gap

Every service now has a suite (see the table at the top); what is listed below is what they still miss.

- [ ] **`order-service`** — non-negotiable, it is the service that can lose money.
      State machine exhaustively; each provider's signature verifier against
      captured real payloads; `@DataJpaTest` for the partial unique indexes;
      Testcontainers for the full chain
- [ ] **`video-transcoder`** — done: `master.m3u8` generation (every
      `#EXT-X-STREAM-INF` followed by its URI), error classification, the ladder,
      probe and poster against the real binaries. Still to do: the HLS path
      normaliser against traversal, LocalStack round-trip, one 3-second fixture
      end to end
- [ ] **`frontend`** — the interceptor (five concurrent 401s → exactly one
      refresh), `env.ts`, `playback.ts`, one Playwright happy path
- [ ] **`notification-service`** — template rendering, error classification,
      the idempotency claim
- [ ] **Contract tests** on the shared envelopes (`video.uploaded`,
      `order.paid`, `NotificationMessage`) so an additive-only promise is
      actually enforced

---

## Data hygiene — small, easy to forget

From `DATABASE_DESIGN.md` §9 and §11.

- [ ] Drop `User.courses String[]` — legacy, `Enrollment` is authoritative.
      Cheapest moment is the Phase 6 migration baseline
- [ ] Retention jobs: `outbox` 30 days post-publish, `webhook_events.payload`
      12 months, `notifications` ledger 90 days (TTL index), S3 `raw-videos`
      lifecycle after successful transcode
- [ ] The indexes named in §3.3 — catalogue listing first, with the caching work
- [ ] **User deletion / erasure touches three stores** and cannot be one
      `DELETE`. Nothing implements it. Recorded so it is not discovered during an
      audit
- [ ] Decide `Course` soft delete (`archivedAt`) — deleting a course with paid
      enrolments would orphan receipts, and there is no policy today

---

## Deferred, recorded so it is not silently re-litigated

Carts and multi-item orders · coupons · subscriptions · instructor payouts ·
tax/GST · multi-currency · invoice PDFs · DRM · per-title encoding · thumbnails
and sprites · live streaming · GraphQL · service mesh · a repository
layer in `backend/` · i18n · PWA · SSR of authenticated pages.

Subtitles left this list on 24 Nov 2026: captions are designed, made by `ai-service`
from the HLS output rather than by the transcoder.

AI tutor, deferred in `ai-service/SYSTEM_DESIGN.md` Part III: revision flashcards and
reminders · instructor insights · pre-purchase advisor · graded or multiplayer quizzes ·
Hindi/Hinglish · AI on free previews · a dedicated vector database · a reranker · memory
of a student across threads.

Each has a trigger written down in the design doc that rejected it. Reopen on
the trigger, not on taste.

---

## Open questions blocking work

Answer these and several phases unblock at once. Full context at
`ARCHITECTURE.md` §9.

1. ~~**Ports `5000`/`7000` or `5001`/`7070`?**~~ Answered 29 Nov 2026: `5000`/`7000`.
2. **`course-service` before or after commerce?** The design argues after, at a
   cost of ~150 lines later ported. If the split is imminent, Phase 0 and 2 of
   commerce should start there instead
3. **What stack does `course-service` use**, and does it own `Video`?
4. **Add `name` to the access-token claims?** One line; every future service gets
   a personalised greeting with no user lookup. `notification-service` wants it
   for the receipt template. It is your token contract
5. **Razorpay first, or Stripe?** Razorpay assumed — test mode needs no live
   entity and INR is the likely default
6. **Refund policy** — immediate revocation today. A window-based policy
   ("7 days, under 20% watched") needs watch-progress data that does not exist
7. **Is per-resolution transcode progress wanted?** If yes the callback widens
   and `VideoTranscodeJob` gets rows; if no, drop the table
8. **`tenant_id` on the `public` schema too?** Commerce and notifications carry
   it; the application schema does not. Cheap now, painful later
