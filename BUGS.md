# LearnSphere — Bug sheet

**The live list of known defects.** `todo.md` tracks what to *build*; this file tracks what is
*wrong*. A design gap that is already a phase in a `SYSTEM_DESIGN.md` (protected playback, a CDN)
is roadmap, not a bug — it appears here only when it is currently exploitable or currently wrong.

## How to use this file

- **Found a bug?** Add a row to *Open* with the next free id (`B-NNN`, never reused), today's date
  and where it was seen. One line in the table; detail goes in the section below it.
- **Fixed one?** Delete its row and its detail section. The sheet lists only what is still wrong;
  the fix itself is recorded in the commit that makes it (`fix: … (B-NNN)`).
- **Severity:** `critical` money, data loss or security exposure in production paths ·
  `high` a user-visible feature is broken or unsafe · `medium` wrong but with a workaround ·
  `low` cosmetic, noise, or dev-environment only.
- **Status:** `open` · `investigating` · `fix-ready` (written, not verified) · `deferred` (decided,
  with the reason and the trigger written down).

---

## Open

| ID | Severity | Area | Summary | Found | Status |
|---|---|---|---|---|---|
| B-002 | high | transcoder · security | HLS is served by video id with no entitlement check; anyone holding an id can stream | known since design | deferred |
| B-003 | medium | frontend · commerce | Buy panel gives up polling after ~6 min, before the sweeper can settle the order; once showed a stuck "Buy now" spinner | 2026-11-03 | open |
| B-006 | medium | deploy | `deploy/lms-deployment.yaml` declares `containerPort: 3000` for the backend, one replica everywhere, no `order-service` | known since design | open |
| B-007 | medium | frontend · upload | Upload has no progress on the direct PUT and polling has no honest terminal message | known since design | open |
| B-008 | medium | frontend · playback | `masterPlaylistUrl` returns a URL for a video that has no `hlsMasterPath`, turning a UI state into a player 404 | known since design | open |
| B-009 | medium | backend · data | Deleting a course with paid enrolments orphans receipts; there is no soft-delete policy | known since design | open |
| B-010 | medium | data · privacy | User deletion / erasure spans Postgres, Mongo and order history; nothing implements it | known since design | open |
| B-011 | low | backend · perf | Lesson thumbnails are served at upload size (a 2.2 MB image on every course page) | 2026-11-12 | deferred |
| B-012 | low | backend · data | `VideoTranscodeJob` is never written; `User.courses` is a legacy column nothing should read | known since design | open |
| B-013 | medium | dev env | LocalStack keeps no data across restarts, so DB rows point at S3 objects that no longer exist — a `READY` lesson's playlist 404s and an enrolled student gets a broken player | 2026-11-29 | open |
| B-014 | low | backend · transcoder | `TimeoutNegativeWarning` at startup from kafkajs (`throttledUntil = -1` → `setTimeout(-Date.now())`); Node clamps to 1 ms | 2026-11-29 | deferred |
| B-015 | low | backend | `Topic creation errors` logged by kafkajs on every startup when the topic already exists | 2026-11-29 | open |
| B-016 | medium | backend + frontend · auth | Signup names must match `/^[a-zA-Z\s]+$/` — rejects O'Brien, Jean-Luc, José and every Devanagari name | 2026-11-29 | open |
| B-017 | medium | frontend · auth | OTP auto-submit never fires when the code is typed: `!joined.includes('')` is always false | 2026-11-29 | open |
| B-019 | low | order-service | A new order for a course with a live unpaid order returns that order even when a different provider was asked for — the switch is silently dropped | 2026-11-29 | open |
| B-020 | low | backend · admin | Admin "Live courses" counts published courses with no ready lesson (8), which the catalogue hides (students see 5) | 2026-11-29 | open |
| B-021 | low | notification-service · ops | Aggregate `/actuator/health` is `DOWN` whenever SMTP is unset (mail health check); readiness/liveness stay UP | 2026-11-29 | open |
| B-022 | low | frontend · studio | Studio course header squeezes the title into a ~117 px column at ~865 px wide (cover │ title │ actions), wrapping it to 4 lines | 2026-11-29 | open |
| B-025 | medium | backend · security | Legacy `POST /video-upload/generate-presigned-url` is still mounted: any instructor can upload any file type, any size, any name into the raw bucket under `uploads/{userId}/`, unrelated to a course and never cleaned up | 2026-11-29 | open |
| B-026 | low | backend · security | Presigned upload URLs live 1 hour (`PRESIGNED_URL_EXPIRY=3600`); an upload URL can re-PUT the same key until then, after confirm too | 2026-11-29 | open |
| B-027 | medium | backend · security | `express.json({ limit: '50mb' })` applies to every route, so any endpoint (login included) parses a 50 MB body before validation | 2026-11-29 | open |
| B-028 | medium | backend · perf | List queries have no `take`: catalogue and instructor lists (`course.service.ts`), admin users (`admin.service.ts:32`), instructor requests (`instructorRequest.service.ts:23`) return every row | 2026-11-29 | open |
| B-029 | low | backend · ops | No logger: winston is a dependency nothing imports, and 43 `console.*` calls do the logging, while `CLAUDE.md` says "Logging via winston" | 2026-11-29 | open |
| B-036 | high | frontend · security | Open redirect: `?next=/%09/evil.example` passes `safeNextPath` (tab is stripped by the browser → `//evil.example`); login, signup, verify and `useGuestOnly` follow it | 2026-11-29 | open |
| B-037 | medium | notification-service | Receipt, payment-failed and refund email buttons default to `http://localhost:3000` (`appUrl` in the seed files); a fresh environment mails broken links | 2026-11-29 | open |
| B-038 | medium | backend + transcoder | Aborted thumbnail / HLS requests leak S3 sockets: `body.pipe(res)` never destroys the S3 stream; a public endpoint can drain the SDK's pool | 2026-11-29 | open |
| B-040 | medium | backend · security | Replacing a lesson's file skips the new guards: `presignReplacement` signs any content type, `confirmReplacement` has no 5 GB cap | 2026-11-29 | open |
| B-041 | low | backend · data | Lessons stored with a non-standard raw key (legacy route, or a client key before 29 Nov) now leave their raw upload orphaned on delete | 2026-11-29 | open |
| B-042 | low | backend · conventions | Upload validation regexes (`VIDEO_CONTENT_TYPE`, `UUID`) live in the controller, not `utils/validation.ts` as `backend/CLAUDE.md` requires | 2026-11-29 | open |
| B-043 | low | backend | The dev-mode warning sits between the production-secrets comment and the check it describes (`app.ts:36`) | 2026-11-29 | open |
| B-044 | low | backend · security | `X-Internal-Api-Key` / `X-Transcoder-Api-Key` compared with `!==`, not a constant-time compare | 2026-11-29 | open |
| B-045 | medium | frontend · a11y | The course hero's "Watch a free preview" button sits inside `CourseCover`, which is `aria-hidden` — screen readers cannot reach it | 2026-11-30 | open |
| B-046 | low | backend · UX | A rate-limited sign-up or login shows "Request failed with status code 429". `authLimiter`'s `message` is a bare string (`app.ts:66`), so `getApiErrorMessage` finds no `message` field and falls back to axios's text. The verify and resend limiters already send `{ success, message }` | 2026-11-30 | open |
| B-047 | low | video-transcoder · ABR | A low-bitrate source gets the same `BANDWIDTH` on every rung (the whiteboard lessons: 301000 on 1080p through 240p). `ladder.ts:89` caps each rung at the source's own bitrate, so on a slow link hls.js has nothing smaller to step down to. *Fix:* scale the cap by the rung's share of the source's pixels | 2026-11-30 | open |
| B-048 | low | backend · transcoder | Replacing a lesson while its previous transcode is still running is allowed: the old job's READY report can mark the lesson READY on old or half-written renditions (and now announces `video.ready` for it), and can leave stale higher rungs behind. *Unverified* — found reading `requeueVideo` for ai-service Phase 0 | 2026-12-02 | open |
| B-049 | medium | ai-service · security | `GET /api/v1/ai/lessons/{videoId}/transcript` has no burst limit, and every request makes one `X-Internal-Api-Key` catalogue lookup that the backend's per-IP limiter exempts, so an anonymous caller can push unthrottled lookups through it. Ingestion itself is no longer amplified (one row per lesson version; a foreign `X-Tenant-Id` is 400) | 2026-12-03 | open |
| B-050 | low | ai-service · memory | A lesson's audio is decoded whole into memory (about 0.35 GB per hour of audio at peak, before Whisper's own copies) and nothing caps a lesson's length, so a very long upload can OOM-kill the worker; a hard kill skips the lease release, so co-running jobs wait out their lease | 2026-12-03 | open |
| B-051 | low | backend · validation | The upload confirm body's `duration` is unchecked (`Number(duration)` in `confirmVideoUpload`, no Joi schema): a non-number fails as a 500, and any whole number up to int4 seconds is stored and shown until the transcoder's ffprobe value replaces it, which a WebM without a duration never does | 2026-12-03 | open |

### Detail

**B-002 — unprotected HLS.** `video-transcoder/src/index.ts` streams `hls/{videoId}/…` to anyone.
Every id-hiding rule in the backend exists because of this. *Deferred to* transcoder Phase 4
(CloudFront + signed URLs); its entitlement check is written down in `backend/SYSTEM_DESIGN.md` §21.3.
*Trigger to pull it forward:* any lesson id found leaking. (The first lesson's id is public by design since 29 Nov — `backend/SYSTEM_DESIGN.md` D7.)

**B-003 — buy panel slow path.** `frontend/src/components/buy-course.tsx`: `CONFIRM_SLOW_BUDGET_MS`
is 5 min, the sweeper settles a webhook-less order after ~10 min. Seen in the Razorpay test-mode run
(`todo.md` P0 Phase 4). *Fix:* keep the "still waiting — you can leave this page" state indefinitely
and reconcile on next visit; find the path that left the spinner on.

**B-006 — manifests.** Ports are settled (backend `5000`, transcoder `7000`); `deploy/lms-deployment.yaml` still says `3000` for the backend and has no `order-service`.

**B-013 — LocalStack amnesia.** Seen this session: every existing lesson's poster 404'd after a
restart. *Fix options:* enable LocalStack persistence in `docker-compose.yml`, or a `make reseed`
that marks orphaned `Video` rows `FAILED`.

**B-036 — open redirect through `?next=`.** `frontend/src/lib/next-path.ts:7` checks only `//` and `/\`.
`new URL('/\t/evil.example', origin).origin` is `http://evil.example` (verified). *Fix:* resolve with
`new URL(raw, window.location.origin)` and require the same origin, or reject control and whitespace
characters; add the case to `next-path.test.ts`.

**B-037 — `appUrl` hard-coded in seeds.** *Fix:* supply it from notification-service config (e.g.
`lms.notification.app-url`) merged into template defaults at render time.

**B-038 — S3 streams not destroyed on abort.** `backend/controllers/course.controller.ts:119`,
`video-transcoder/src/index.ts:85`. *Fix:* `stream.pipeline(body, res, cb)`.

**B-040 — replace flow bypasses upload guards.** `backend/controllers/videoUpload.controller.ts:330` and
`:361`. *Fix:* the same `VIDEO_CONTENT_TYPE` check and `s3ObjectSize` / `MAX_VIDEO_BYTES` check as presign
and confirm.

**B-045 — free-preview button hidden from assistive tech.** `frontend/src/components/course-cover.tsx`
puts `aria-hidden` on the whole cover; the course page renders its play / log-in buttons as children, so
they vanish from the accessibility tree (found while recording: `getByRole('button')` could not see it).
*Fix:* keep `aria-hidden` on the decorative image and title only, and render the overlay controls
outside it.

**B-049 — transcript route unthrottled.** `ai-service/src/ai_service/api/lessons.py` calls
`CatalogueClient.get_lesson` on every request, before the access check, and the backend exempts the internal key
from its per-IP limit (`backend/app.ts`). Found by the Phase 1 review. *Fix:* the burst limiter that Phase 2a brings
(`limits/burst.py`, Redis, fails open, `ai-service/SYSTEM_DESIGN.md` §12) also guards this route, or a short
per-process cache of lesson lookups.

**B-050 — whole-lesson decode.** `decode_pcm` (`ai-service/src/ai_service/ingest/audio.py`) builds one float32 array of
the whole lesson. Found by the Phase 1 review; Phase 1's lessons are minutes long. *Fix:* refuse a lesson over a set
length as a permanent failure with its own error code, or transcribe in windows. Phase 5's load check on a one-hour
lesson measures it first.

**B-051 — unchecked confirm duration.** `backend/controllers/videoUpload.controller.ts:134`. Found by the ai-service
Phase 1 review: a duration over about 24 days overflowed ai-service's millisecond column and stalled its consumer;
ai-service now stores such a duration as unknown, so only the backend's own display and 500 remain. *Fix:* a Joi
schema for the confirm body in `utils/validation.ts` (`duration` an integer from 0 to a day, say), as `updateVideoSchema` does.

**B-048 — replace during a transcode.** `confirmReplacement` (`backend/controllers/videoUpload.controller.ts`) does not
check the lesson's status, and `requeueVideo` clears `{videoId}/` in the processed bucket before the new job starts, while the
old job may still upload into it and report READY; the callback carries no job identity. ai-service ends up right (the new
job's `video.ready` has a later `readyAt`), but a student could briefly play the old file. *Fix:* refuse a replace while
`TRANSCODING` (409), or drop a report from a job that predates the requeue. Not reproduced.

**B-025 — legacy presign route.** `routes/videoUpload.routes.ts` `/generate-presigned-url` →
`generatePresignedURL` signs a PUT for `uploads/{userId}/{uuid}-{fileName}` with the client's own
`contentType`, no course check, no confirm step and no size check. Nothing in the frontend calls it.
`backend/SYSTEM_DESIGN.md` backend Phase 4 already plans to delete it. *Fix:* unmount the route (keep or
delete the function — the user's call, since unused reference code is kept by default).

**B-026 — long-lived upload URLs.** *Fix:* `PRESIGNED_URL_EXPIRY=900` (15 minutes is plenty to start a
PUT; S3 checks expiry at the start of the request, so a slow large upload still finishes).

**B-016 — ASCII-only names.** `backend/utils/validation.ts:10` and `frontend/src/app/signup/page.tsx:92`.
For an INR-first product this refuses most real names. *Fix:* `^[\p{L}\p{M}][\p{L}\p{M}' .-]*$` with the
`u` flag on both sides, plus a length cap; keep the two rules in one shared constant.

**B-017 — OTP auto-submit is dead.** `frontend/src/components/ui/otp-input.tsx:49`:
`String.prototype.includes('')` is always `true`. Typed codes need a click on "Verify & continue"; only
paste auto-submits. *Fix:* check the digits array instead (`next.every(Boolean)` / `/^\d{6}$/`), add a
Vitest for it. Affects signup and `/verify`.

**B-019 — provider switch dropped.** `uq_order_active` returns the live order (`order-service/SYSTEM_DESIGN.md`
case b) without comparing providers. Reproduced: an abandoned Razorpay checkout, then a MOCK request →
200 with the Razorpay order. *Fix:* if the provider differs, cancel the live order and create a new one
(or 409 with the live order so the client can choose).

**B-021 — health DOWN without SMTP.** Any probe pointed at `/actuator/health` (instead of the
readiness group) would restart a healthy pod. *Fix:* `management.health.mail.enabled=false`, or keep
mail out of the readiness group explicitly and document the probe paths.

**B-014 — kafkajs timer.** `node_modules/kafkajs/src/network/requestQueue/index.js:312`. Upstream bug,
harmless (the timer fires after 1 ms). *Trigger:* a kafkajs release that fixes it, or the warning
masking a real one.

**B-027 — 50 MB JSON on every route.** `backend/app.ts:100`. With `RATE_LIMIT_MAX` at 1000 per 15 min,
one IP can push about 50 GB of JSON through parsing per window. *Fix:* a small global limit (e.g.
`100kb`) and a larger one only on the route that needs it (UI-config publish, if any).

**B-028 — unbounded lists.** Fine at today's row counts. It becomes the first hot spot at the
`ARCHITECTURE.md` §6.4 catalogue target (1k req/s). *Fix:* server-capped `take` + stable `orderBy`
(`createdAt, id`) + cursor, with the frontend paging; the indexes are in `DATABASE_DESIGN.md` §3.3.

**B-029 — no backend logger.** Found writing `REVIEW.md` (§9.4). *Fix:* `backend/utils/logger.ts`
(winston, like `video-transcoder/src/utils/logger.ts`), then replace `console.*` and correct the
`CLAUDE.md` line, or correct the line alone if winston is dropped.

---

## End-to-end runs

**29 Nov 2026 — full local run, every service up** (backend, frontend, transcoder, order-service,
notification-service; Postgres, Redis, Kafka, LocalStack, Mongo). Found B-013 impact, B-016 – B-022.

| Flow | Result |
|---|---|
| Signup → OTP (from Kafka) → verify → dashboard | pass — B-016, B-017 |
| Explore → public course page → free preview plays | pass |
| Buy (MOCK): order → signed webhook → `PAID` 76 ms → `order.paid` → enrolment 1.1 s | pass |
| Owned course: locked lesson plays; preview progress carried over | pass |
| Receipt published → notification-service | pass for EMAIL (SMTP now configured); not in inbox — B-018 |
| Purchases page | pass |
| Admin full refund → `order.refunded` → enrolment revoked | pass |
| Re-buy after refund → access re-granted, new `orderId` | pass |
| Free course → order `PAID` at 0, provider `NONE` → enrolled | pass |
| Instructor: create paid course in Studio → upload via the Studio dialog → transcode → Ready without reload → publish | pass — B-022 |
| New course public logged out, thumbnail streams | pass |
| Razorpay checkout opens (test keys); cancelling returns to Buy now | pass — payment itself last verified 3 Nov |
| Admin console, UI-config editor | pass — B-020 |
| Playback of lessons uploaded before the LocalStack restart | **fail** — B-013 |
