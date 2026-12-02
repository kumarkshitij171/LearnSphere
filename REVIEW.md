# REVIEW.md — how to review a LearnSphere change

This file is for whoever reviews a change: a person, `/code-review`, `/security-review`, or an agent.
The `CLAUDE.md` files say how to **build** in this repo. This file says how to **judge** what was
built. It points at those files and adds no rules of its own that they contradict. If the two ever
disagree, the `CLAUDE.md` or design doc wins and this file gets fixed.

The repo has six services, so read the section for every service the diff touches:

| Service | Stack | Its rules |
|---|---|---|
| `backend/` | Express + TypeScript, Prisma (Postgres `public`), Joi | `backend/CLAUDE.md` |
| `frontend/` | Next.js 14 App Router, Tailwind, axios | `frontend/CLAUDE.md` |
| `video-transcoder/` | Node/TS ESM, kafkajs, FFmpeg, S3 | `video-transcoder/CLAUDE.md` |
| `order-service/` | Spring Boot 4 / Java 21, JPA + Flyway (Postgres `orders`) | `order-service/CLAUDE.md` |
| `notification-service/` | Spring Boot 4 / Java 21, MongoDB, Redis | `notification-service/CLAUDE.md` |
| `ai-service/` | Python 3.12 (uv), FastAPI, SQLAlchemy async + Alembic (Postgres `ai`), aiokafka | `ai-service/CLAUDE.md` |

`ai-service/` has Phase 1 (captions and transcript); its later phases are design only.

---

## 0. How to run a review

1. **Read the context first.** Read the root `CLAUDE.md`, the `CLAUDE.md` of each service the diff
   touches, and the `SYSTEM_DESIGN.md` section and phase the change claims to implement. If no
   agreed design covers a substantial change, that is a finding in itself (Ways of Working).
2. **Review the diff, but read whole files.** For every touched function, read its callers and its
   callees. Most bugs here sit at a seam: frontend ↔ backend, backend ↔ Kafka ↔ consumer, or
   service ↔ database.
3. **Walk every section below that applies.** Mark a section *n/a* rather than skipping it silently.
4. **Verify before you report.** Reproduce the problem or trace it line by line. If you could not
   confirm a suspicion, label it *unverified*. Never present a guess as a fact.
5. **Run the gate** (§0.3) and report exactly what ran, what passed, and what you could not run.

### 0.1 Severity

| Level | Meaning | Examples |
|---|---|---|
| **important** | A bug the change introduces or makes worse, or a broken hard rule (§12). Must be fixed before merge | security hole, money or enrolment wrong, data loss, race, lesson id leaked, contract broken, new `any`/`as`/`!` |
| **pre-existing** | Wrong before this change, found in code the change touches | fix it in this change, or give it a `BUGS.md` row (`B-NNN`, never reused). Fixing a listed bug deletes its row, and the commit names the id |
| **nit** | Correct but could be shorter, clearer or more consistent | duplicated helper, literal that should be a constant, comment narrating code |

Report security and hard-rule findings first, then other important ones, then pre-existing, then nits.

### 0.2 Things that are deliberate (do not flag)

- `TRANCODER_API_KEY` is misspelled on purpose and consistently. Do not flag it, and do not
  "fix" it in one place.
- Reference code kept on purpose: `startSQSConsumer` in `backend/services/sqs.service.ts`, the
  unused `bullmq` dependency, and `video-transcoder/src/utils/transcode.js`. Do not call them dead
  code.
- `Course.price` stays a `Float`. Money crosses the wire as `amountMinor` through `utils/money.ts`
  (`backend/CLAUDE.md` → Prisma schema).
- HDR sources are encoded without tone-mapping. This is known and deferred.
- `video-transcoder/src/constants/` is a git-ignored scratch folder.
- Comments are deliberately minimal. A missing JSDoc is not a finding; a comment that narrates
  the code is a nit.
- Anything already in `BUGS.md` *Open*. Cite its id instead of reporting it again.

### 0.3 The gate: what must pass

| Service | Run | Baseline (29 Nov 2026) |
|---|---|---|
| backend | `npx prisma generate && npm test` · `npx tsc --noEmit` | tsc clean |
| frontend | `npm run lint` (ESLint + `scripts/check-styles.mjs`) · `npx tsc --noEmit` · `npm test` | lint and tsc clean |
| video-transcoder | `npm test` · `npm run build` | tsc clean |
| order-service | `./mvnw clean test` (its Testcontainers test skips without Docker; say so if it skipped) | 54 tests |
| notification-service | `./mvnw clean test` (`NOTIFICATION_IT=true` also boots against compose) | 67 pass + 1 gated |
| ai-service | `uv run ruff check .` · `uv run ruff format --check .` · `uv run mypy` · `uv run pytest` (integration tests skip without Docker; say so if they skipped) | 675 tests (478 unit + 197 integration, 3 Dec 2026); ruff, format and mypy strict clean |

A change that leaves its service failing any of these is **important**. Tests still pass, so the
next check is the hard part: **did the change add tests for what it claims?**

- A new route or service ships with tests in the matching `tests/unit/` or `tests/integration/`
  file.
- A bug fix ships with a regression test.
- A concurrency claim needs a test against real Postgres, because the Prisma mock cannot show a
  race.
- Money paths need a state-machine or Testcontainers test.

---

## 1. TypeScript: exact types, no escape hatches

*Applies to backend, frontend, video-transcoder.*

Changed lines must not add any of these:

| Shortcut | Why it is banned | Allowed instead |
|---|---|---|
| `any` (written out, or inherited from `req.body`, `JSON.parse`, `catch (e)`, untyped libraries) | switches the checker off for everything it touches | `unknown`, then validate or narrow |
| `as T` / `<T>x` / `as unknown as T` | claims something the compiler cannot verify | a validated parse, or control-flow narrowing. **`as const` and `satisfies` are fine** |
| non-null `!` (`req.user!`, `arr[0]!`, `process.env.X!`) | moves the crash to a worse place | narrow once with a check that throws `ErrorHandler`, then use the narrowed value |
| `?.` / `?` on something the type says is always there, or optional props added to dodge initialisation | hides a model that is wrong | fix the type so it says what is true |
| `\|\| ''`, `\|\| 0`, `\|\| []`, `?? 'default'` covering a value that should not be missing | an empty string reaches the database, or `0` is treated as missing | put the default in the schema or config at the origin |
| `.filter(Boolean)` / an inline `x is T` predicate to strip `undefined` the source should not produce | covers up the source | stop producing `undefined`; a shared guard is fine **only if** its body checks everything it claims |
| `@ts-ignore`, `@ts-expect-error`, `eslint-disable` | bypasses the checker | fix it. In a test, pass deliberately malformed input as `unknown` |
| `Record<string, any>`, `object`, `Function`, index signatures for a known shape, `string` where a union exists (`VideoStatus`) | loses the shape | the real type, the Prisma enum, or a discriminated union |

### Fix the origin, not the symptom

When a cast or a fallback looks necessary, the type is wrong somewhere upstream. Find where and fix it there:

| Symptom seen in this repo | Where the fix belongs |
|---|---|
| `req.body as { role?: string }` (`backend/controllers/admin.controller.ts:20`) | `validate()` in `backend/utils/validation.ts` already strips unknown keys and replaces `req.body`, but its signature is `(req: any, …)`, so the type is lost. New code types the handler from the schema's type (`Joi.object<Body, true>`, §2) and does not re-cast in the controller |
| `req.body?.contentType \|\| 'video/mp4'` (`backend/controllers/videoUpload.controller.ts:67`) | `.default('video/mp4')` and `.valid(...)` on the Joi schema; the controller reads the validated value |
| `req.user!` / `if (!req.user)` repeated in every protected handler | `backend/@types/custom.d.ts` declares `user?: Iuser` for every request. Narrow once with a helper that throws `ErrorHandler(401)`, not at each use |
| `process.env.KAFKA_TOPIC_X \|\| 'video.uploaded'` at a call site (`backend/services/kafka.service.ts:21`) | one config module validated at startup. The transcoder's `src/config/conf.ts` + `validate.ts` and the frontend's `src/config/env.ts` are the pattern |
| `JSON.parse(...)`, a Kafka message value, a Prisma `Json` column (`Video.metadata`) | type it `unknown`, then validate it (`transcodeReportExtras` is the existing model) |
| `const [lesson] = await prisma.video.findMany(...)` then `lesson.id` | the first element can be `undefined`. Handle the empty case explicitly |

### The compiler is the first reviewer

`video-transcoder` already compiles with `noUncheckedIndexedAccess` and `exactOptionalPropertyTypes`.
`backend` and `frontend` use `strict` only. With the two extra flags they report **38** and **44**
errors today. New backend or frontend code must be written as if those flags were on. To check:

```bash
# run inside backend/ or frontend/
npx tsc --noEmit --noUncheckedIndexedAccess --exactOptionalPropertyTypes \
  | grep -F -f <(git diff --name-only --relative HEAD; git ls-files --others --exclude-standard)
```

No output means the touched files are clean. Any line is a finding against the change.

**Baseline. These numbers may only go down.** A diff that raises one is **important**. The
counts exclude tests and mocks, as of 29 Nov 2026. They come from grep, so they are approximate;
re-count with the same command rather than comparing by eye:

| | `any` | `as` casts | `!` | ts/eslint suppressions | `console.*` |
|---|---|---|---|---|---|
| backend | 27 | 43 | 35 | 0 | 43 |
| frontend/src | 1 | 38 | 10 | 6 | 12 |
| video-transcoder/src | 3 | 9 | 1 | 0 | 0 |

```bash
# run from the repo root; prints one line per service
for d in backend frontend/src video-transcoder/src; do ex="--exclude-dir=node_modules --exclude-dir=tests --exclude-dir=.next --exclude-dir=__mocks__"
  c() { grep -rnE "$1" $d --include='*.ts' --include='*.tsx' $ex | grep -v '\.test\.' | grep -v "${2:-^$}" | wc -l | tr -d ' '; }
  echo "$d any=$(c '(:|<|\bas)\s*any\b') as=$(c '\bas (unknown|string|number|boolean|Record|Array|[A-Z{(\[])' 'import') bang=$(c '[]A-Za-z0-9_)]!(\.|\)|;|,|\[)' '!=') supp=$(c '@ts-ignore|@ts-expect-error|@ts-nocheck|eslint-disable') console=$(c 'console\.(log|error|warn|info|debug)')"
done
```

Until backend and transcoder get ESLint (§10), these rules are enforced by review alone. Check
every changed line against the table.

---

## 2. One source of truth for every type

A shape is declared **once**, where it is owned. Everything else derives from it. If you find a
hand-written type that mirrors something that already exists, that is a finding.

| Shape | Source of truth | Consumers derive by | Never |
|---|---|---|---|
| Postgres row (`public`) | `backend/prisma/schema.prisma` | `@prisma/client` types. Response shapes come from a named `select` const plus `Prisma.XGetPayload<{ select: typeof xSelect }>`, as `course.service.ts`, `admin.service.ts` and `uiConfig.service.ts` already do | a hand-written interface mirroring a model. `interfaces/user.interface.ts` (`Iuser`) is existing debt; don't copy it |
| Enum values | Prisma enums (`VideoStatus`, `Role`, …) and `backend/constants/roles.ts` | `VideoStatus.READY` | the string literal `'READY'` in new code |
| Backend request body, query, params | the Joi schema in `backend/utils/validation.ts` | **`Joi.object<Body, true>({...})`**. Joi 18 checks at compile time that the schema's keys match `Body` exactly. The type sits beside the schema, and the controller's typed request uses that same type | destructuring the untyped `req.body` |
| Frontend wire types | the matching `frontend/src/lib/api/*.service.ts`, re-exported from `lib/api/index.ts` | components import them from `@/lib/api` | redeclaring or widening a response type inside a component |
| Values the frontend mirrors from the backend (`MAX_PREVIEWS` ↔ `MAX_PREVIEWS_PER_COURSE`, price cap, thumbnail types) | the backend constant | the frontend copy names its source in a short comment; the backend enforces | a frontend-only limit |
| UI config | `backend/config/ui/ui-config.schema.json` + `ui-config.default.json` | `npm run ui-config:sync` (a test fails on drift) | a hand-edited frontend copy |
| Kafka events (`video.uploaded`, `order.paid`, `order.refunded`, `notifications`) | the producer's `SYSTEM_DESIGN.md` contract, **additive-only** | consumers parse defensively: skip a malformed record, rethrow a database error (`backend/services/kafkaConsumer.service.ts`) | renaming or removing a field; a topic name typed as a literal at a call site |
| Spring request/response | DTO records with Bean Validation, `@Valid` on the controller parameter | — | entities exposed straight through a controller |
| Spring tables | the Flyway migration (`ddl-auto=validate`) | JPA entity | `ddl-auto=update` |
| Mongo documents | notification-service entities + the `NotificationMessage` contract | — | a query built from untyped JSON |

---

## 3. Validation: the server decides

UI validation is a convenience. The **service that owns the data** must enforce every rule the UI
enforces, with the same limits, because a curl request skips the UI.

### 3.1 Trace the whole chain for every changed form or endpoint

```
page / component
  → lib/api/<x>.service.ts  (typed wrapper)  → lib/api/endpoints.ts
  → route  (middleware order: isAuthenticated | optionalAuth → authorizedRoles → ownership → validate)
  → controller → service → Prisma select   (backend)
  → @Valid DTO → service → repository      (order-service / notification-service)
```

For each field the UI sends, check:

- [ ] A server rule exists, in the owning service rather than only in a gateway or the UI.
- [ ] It is the **same** rule: required/optional, type, min and max length, pattern, enum,
      numeric range, trim and case normalisation.
- [ ] Unknown keys are stripped or rejected. `validate()` uses `stripUnknown: true` and the
      UI-config schema uses `additionalProperties: false`. **Mass assignment:** `req.body` is never
      spread into `prisma.*.update({ data })`. Try `role`, `instructorId`, `isPublished`, `price`
      or `isVerified` on every update endpoint.
- [ ] Path ids and query params are validated. Pagination `take` is capped on the server.
- [ ] Uploads are restricted at **presign time** (content type, size, server-generated key), not
      only in `frontend/src/lib/upload.ts` (see B-025, B-026).
- [ ] Money never comes from the client. order-service reads the amount from the catalogue and
      re-checks it on capture.
- [ ] The response matches the frontend type. Every field the UI reads is in the `select`, and the
      `select` holds nothing the viewer must not see: email, lesson ids, internal fields.

### 3.2 Pairs that already drift: re-check whenever either side is touched

| Rule | Frontend | Backend |
|---|---|---|
| OTP format | `lib/otp.ts`, `components/ui/otp-input` | verify schema, `services/otpGuard.service.ts` |
| Password policy | `app/signup/page.tsx` | `utils/passwordValidation.ts`, `registerUserSchema` |
| Name pattern | signup page | `registerUserSchema` (B-016: both sides reject legitimate names) |
| Free-preview cap | `MAX_PREVIEWS` in `lib/api/courses.service.ts` | `MAX_PREVIEWS_PER_COURSE`, checked under a row lock |
| Course price | `components/studio/price-field.tsx` | `MAX_COURSE_PRICE` in `utils/validation.ts` |
| Thumbnail types | `lib/thumbnail.ts` | `THUMBNAIL_TYPES` in `utils/validation.ts` |
| Redirect after login | `lib/next-path.ts` (`safeNextPath`) | n/a. This one is client-side by nature, so every redirect must go through it |

---

## 4. Security

Access control comes first. It is the most likely real defect in this codebase.

### 4.1 Access control

- [ ] Every non-public route has `isAuthenticated`. A public route uses `optionalAuth`, and its
      code handles `req.user === undefined`. A bad token gives **401**, never anonymous.
- [ ] Roles are gated with `authorizedRoles(...)`, and course resources go through
      `middleware/ownership.ts`. A role check alone is not an ownership check.
- [ ] Every check that gates on enrolment treats a row with `revokedAt` as **no access**.
- [ ] **A lesson id is a stream key** (B-002). The transcoder serves `hls/{videoId}/…` with no
      check. No response may give a lesson id to a viewer without access. A free preview's id goes
      only to logged-in viewers. Thumbnails stream; they are never a redirect.
- [ ] The instructor `email` is never in a course or public response (`instructorSelect` is
      `{ id, name, avatar }`), and a test pins it.
- [ ] Someone else's order or resource returns **404**, not 403 (`ARCHITECTURE.md` §7.5).
- [ ] `/api/v1/internal/*` sits behind `internalAuth` and fails closed. The transcoder callback
      sits behind `transcoderAuth`. order-service, notification-service and ai-service **verify**
      JWTs and never issue them.
- [ ] The dev OTP bypass stays gated on `NODE_ENV === 'development'` exactly
      (`backend/utils/devMode.ts`). Widening it to `!== 'production'` is **important**.

### 4.2 Injection

- **SQL.** Use the Prisma query builder. Raw SQL is allowed only as the tagged `$queryRaw` with
  `${}` parameters (`backend/services/video.service.ts:127`). Never `$queryRawUnsafe`, `Prisma.raw`,
  or string-built SQL. In Spring, use JPA parameters, and native queries take named parameters
  **and** a schema-qualified table name (`orders.outbox`).
- **NoSQL.** Every Mongo query in notification-service uses typed criteria and is scoped by
  `tenantId`. A query is never built from request JSON: `{"email": {"$gt": ""}}` must fail
  validation.
- **Command.** FFmpeg options are separate array elements (fluent-ffmpeg splits a string with one
  space). A shell string is never built from file names, titles or S3 keys.
- **Path / key.** S3 keys come from server-generated ids (`{videoId}/original.mp4`), never from a
  client file name. The HLS passthrough `/api/video-transcoder/hls/*` must not resolve `..` or
  reach other prefixes.

### 4.3 XSS

- React escapes by default. The only `dangerouslySetInnerHTML` is the static `LOOK_BOOT_SCRIPT` in
  `frontend/src/app/layout.tsx`. Any new one is **important** unless it renders a constant.
- A user- or admin-supplied URL that ends up in `href` or `src` (avatar, UI-config links) must
  reject `javascript:` and `data:`. The UI-config read is public, so its schema restricts what it
  can carry.
- Email templates: `TemplateService.substitute` HTML-escapes variables for HTML channels. Keep
  `escapeHtml` on for any HTML output, including new channels.

### 4.4 Abuse, DoS and unbounded work

- [ ] A new expensive or enumerable endpoint (OTP send or resend, presign, order create, search)
      gets its own limiter. The global `RATE_LIMIT_MAX` (1000 per 15 min per IP) is not enough.
      Only service-to-service API-key paths are exempt.
- [ ] Body size. `express.json({ limit: '50mb' })` (`backend/app.ts:100`) applies to every route
      (B-027). New routes must not depend on it, and a route that takes large JSON needs its own
      reason.
- [ ] Queries over tables that grow with users have a capped `take` (§5.1, B-028).
- [ ] User input never reaches `new RegExp(...)` unescaped, and no new regex can backtrack
      catastrophically.
- [ ] A poison Kafka message is skipped or dead-lettered, never crash-looped (transcoder:
      `PermanentError`; notification-service: retry topics, then DLQ).

### 4.5 Secrets and personal data

- No secret, token, OTP, password, cookie or full card or payment payload in logs or responses.
  The only exception is the dev-mode OTP print.
- New env vars go in `.env.sample` / `.env.example`, are checked at startup (fail fast), and are
  never committed with real values.
- Cookies are `httpOnly`, and `secure` plus a deliberate `sameSite` outside development. CORS
  allows only `CLIENT_URL`.
- A new PII field is added to the inventory in `DATABASE_DESIGN.md` §9, with a retention period.
- Webhook signatures are verified against the **raw** body before anything is written
  (order-service).

### 4.6 How to test it

Run these against local infra (`docker compose up -d`, then the services):

- **IDOR.** Log in as user B and `GET` user A's order, lesson or course-manage endpoint. Expect
  404/403 and no data.
- **XSS.** Create a course, lesson and profile name set to `<img src=x onerror=alert(1)>` and
  `"><svg onload=alert(1)>`. View it on the public course page, Studio, admin, and the receipt
  email.
- **Injection.** Send `' OR 1=1--` in path and query params, and `{"email":{"$gt":""},"password":"x"}`
  to `/api/v1/users/login`. Expect a 400 from validation, not a 500.
- **Mass assignment.** `PATCH` a lesson or course with extra `role`, `instructorId`,
  `isPublished`, `price` fields. They must be ignored or rejected.
- **Rate limit.** Send six logins in a row; the sixth must answer **429**.
- **Body size.** Send a 10 MB JSON body to a small endpoint and note the status (expect **413**
  once the limit is fixed).
- Run `/security-review` on the branch for a second pass.

---

## 5. Backend performance: CPU, memory, large data

### 5.1 Queries (Prisma, JPA)

- [ ] **No N+1.** No `await prisma...` inside a loop over rows. Use `where: { id: { in } }`,
      `include`, `groupBy` or `_count`. In JPA, use no lazy collection walked in a loop (`join
      fetch` / `@EntityGraph`) and no `findAll()`.
- [ ] **Bounded reads.** `findMany` on a table that grows with users has a server-capped `take`,
      a stable `orderBy` (`createdAt, id`), and a cursor or `skip`. The unbounded ones today are
      the catalogue and instructor lists in `course.service.ts`, the user list in
      `admin.service.ts:32`, and `instructorRequest.service.ts:23`. Do not add more.
- [ ] **`select`, not whole rows.** It is both faster and a guard against leaks.
- [ ] **Indexes.** A new `where` or `orderBy` column ships with an index in the migration. Check
      `DATABASE_DESIGN.md` §3.3 "Indexes that are missing". Prove it with `EXPLAIN ANALYZE` via
      `docker exec -it postgres_db psql -U testUser -d testDB`.
- [ ] **Short transactions.** No S3, Kafka or HTTP call inside `$transaction` or `@Transactional`,
      above all while holding a `FOR UPDATE` lock.

### 5.2 MongoDB (notification-service)

- [ ] No `$lookup` or aggregation join on a request path. The data model needs no joins
      (`DATABASE_DESIGN.md` §2), so a join means the model is being bent.
- [ ] Every query filters on `tenantId`, backed by an index that **leads** with it. Inbox and
      history endpoints are paginated with a hard cap. Use projections and no `findAll()`.
- [ ] Retention (90-day ledger) is enforced by a TTL index or a bounded delete, never by loading
      documents into memory.

### 5.3 Memory

- [ ] **Stream, don't buffer.** S3 objects are piped (thumbnails, the HLS passthrough with
      `Range`). The transcoder downloads to temp disk. Never `transformToByteArray()` or
      `Buffer.concat` a video.
- [ ] Temp files are removed on **every** path, failure included (`video-transcoder/src/services/temp.service.ts`).
- [ ] No unbounded module-level `Map`, array or cache. Memory grows per user, and with several
      replicas the copies disagree anyway.
- [ ] Every Redis key has a TTL and the owning service's prefix (`DATABASE_DESIGN.md` §6).
- [ ] Java: no unbounded `List` from a repository, bounded executors, and `ThreadLocal` context
      cleared in `finally` (`OrderContextHolder`, `NotificationContextHolder`).

### 5.4 CPU

- [ ] No synchronous heavy work on the Node event loop: `bcrypt.hashSync`, `fs.*Sync` on a
      request path, `JSON.stringify` of huge payloads, regex over large input.
- [ ] FFmpeg concurrency stays bounded (one encode per consumer; `TRANSCODE_PRESET`). The Kafka
      heartbeat keeps running during an encode.
- [ ] No `Thread.sleep` in a Spring listener path. Backoff goes through retry topics.

### 5.5 How to test it

- **Load.** Run `npx autocannon -c 100 -d 30 http://localhost:5000/api/v1/courses` and compare
  with `ARCHITECTURE.md` §6.4 (catalogue 1k req/s, p99 < 150 ms).
- **Large data.** Seed a throwaway local database with a script: 10k courses, one course with
  500 lessons, 50k users, 100k enrolments. Re-run the changed endpoints and their `EXPLAIN
  ANALYZE`. Never `db push` against a database you care about.
- **Memory.** Start the service with `node --inspect` and take heap snapshots before and after
  10k requests; the heap must return to baseline. Or run with `--max-old-space-size=256` so a
  leak fails fast.
- **Containers and JVM.** `docker stats` shows Postgres and Mongo CPU under load. Spring Actuator
  `jvm.memory.used` covers the Java services.

---

## 6. Browser performance: CPU, memory, large data (frontend)

### 6.1 Large lists

- [ ] Catalogue, curriculum (500 lessons), admin users, orders, inbox, and UI-config version
      history are paginated by the server or virtualised. Client-side search (`lib/search.ts`)
      runs only over a bounded list.
- [ ] No O(n²) work in render (`.find` inside `.map`). Build the lookup once with `useMemo`. Keys
      are ids, not array indexes.

### 6.2 Leaks and CPU

- [ ] Every effect cleans up after itself: intervals and timeouts (polling in
      `components/buy-course.tsx`, `lib/poll.ts`, lesson status), event listeners, and
      `AbortController` on fetches so a slow stale response cannot overwrite a fresh one.
- [ ] `hls.js` is `destroy()`ed on unmount and on source change (`lib/player.tsx`), and the
      native-HLS Safari branch is kept.
- [ ] Every `URL.createObjectURL` has a matching `revokeObjectURL`. Monaco models are disposed.
- [ ] Polling stops at a terminal state, has an upper bound (B-003), and backs off while the tab
      is hidden.
- [ ] Player `timeupdate` handlers are throttled. `lib/progress.ts` and `lib/activity.ts` write
      `localStorage` at a bounded rate, and their data stays bounded (`KEEP_DAYS = 84`).
- [ ] An upload sends the `File` straight to the presigned URL. It is never read into memory
      (`arrayBuffer()` on a 2 GB video kills the tab).

### 6.3 How to test it

- **Leaks.** Open the Chrome DevTools Performance monitor and navigate course page → dashboard
  → course page 20 times. JS heap, DOM nodes and listener count must return to baseline. In the
  Memory tab, diff heap snapshots and look for detached DOM and live `Hls` instances.
- **Re-renders.** Use the React DevTools Profiler on a 500-lesson course and the admin lists.
  Look at commit counts while typing in search and while a video plays.
- **Slow devices.** Turn on CPU throttling 4× and Fast 3G, and play a lesson for 10 minutes while
  watching the heap.

---

## 7. Concurrency: many users at the same time

Reuse the patterns that already work here:

| Situation | Pattern | Where it lives |
|---|---|---|
| Count, then insert under a cap | lock the parent row `SELECT … FOR UPDATE` inside the transaction, then count | `updateLessonWithPreview`, `backend/services/video.service.ts:127` |
| State transition | row lock plus a state machine, with an audit row | `OrderStateMachine`, webhook transaction |
| Two admins editing one document | optimistic lock: conditional update on the base version, **409** if stale | `UiConfigState` publish |
| Create exactly once | unique constraint plus upsert / `ON CONFLICT` | `Enrollment (userId, courseId)`, order idempotency key, `webhook_events (provider, provider_event_id)` |
| At-least-once events | idempotent consumer plus state guard | `grantFromOrder`, the `/processed` status guard |
| Database write then Kafka publish | transactional outbox | order-service `outbox` |
| Double click, two tabs | disable while pending plus an idempotency key per intent | `intentRef` in `buy-course.tsx`; single-flight refresh in `lib/api/client.ts` |

**Red flags:**

- Check-then-act with no constraint behind it (`findFirst` → `create`).
- Read-modify-write counters (`data: { n: row.n + 1 }` instead of `{ increment: 1 }`).
- Module-level mutable state shared between requests.
- Correctness that depends on Redis. Redis is allowed for rate limits and leader election only.
- Assuming Kafka delivers in order or exactly once.
- Partially failing `Promise.all` writes with no transaction.
- On the frontend, out-of-order responses (typeahead) and stale closures.

**How to test it:** fire N requests at once and assert that exactly the allowed number succeed.
Write it as a backend integration test against **real Postgres**, as the preview cap was verified,
or from the shell. For example, mark five **different** lessons of one paid course as previews at
the same moment. Exactly two may answer `200`; the rest must be `409`:

```bash
printf '%s\n' $LESSON_1 $LESSON_2 $LESSON_3 $LESSON_4 $LESSON_5 | xargs -P5 -I{} curl -s -o /dev/null -w "%{http_code}\n" -X PATCH -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"isPreview":true}' http://localhost:5000/api/v1/video-upload/{} | sort | uniq -c
```

In Java, use Testcontainers (`OrderFlowIntegrationTest`).

---

## 8. Activity log for create, update, delete

For every write, someone must later be able to answer: **who** did **what** to **which row**,
**when**, and changed it **from what to what**.

What exists today:

- order-service `order_events` (`from`, `to`, `reason`, `actor`) on every transition.
- `UiConfigVersion`, append-only, for publish and rollback.
- The notification ledger, one row per `(notificationId, channel)`.
- `Enrollment.source` / `revokedAt`, so a revoke is soft, not a delete.

**Gap:** backend writes to courses, lessons, roles, instructor requests, enrolment grants and
admin actions leave no record. Until a mechanism is designed (§13), the review rule is:

- [ ] A diff that adds or changes a create, update or delete endpoint states how the questions
      above are answered. For **admin, role, money, access-grant and delete** operations, a
      missing answer is **important**.
- [ ] An audit record holds actor id and role, action, entity type and id, changed fields (before
      and after), tenant, and timestamp. It holds no secrets and no PII beyond ids, is
      append-only, and is written in the **same transaction** as the change.
- [ ] Where history matters, prefer soft delete (`revokedAt`; see B-009).

---

## 9. Code quality

### 9.1 Shorter and simpler

- Delete what the change does not need: unused parameters, speculative options, and wrappers that
  only forward. Reference code (§0.2) stays.
- Prefer early returns to nesting, give each function one job, and move duplicated controller
  logic into the service.
- **Reuse before writing.** These helpers already exist:

  | Need | Helper |
  |---|---|
  | turn an error into UI text | `getApiErrorMessage` (frontend) |
  | merge class names | `cn()` |
  | money | `utils/money.ts` `toMinorUnits` (backend); `lib/money.ts` `formatPrice` / `formatMinor` (frontend) |
  | safe redirect | `safeNextPath` |
  | async handlers and errors | `catchAsyncError` + `ErrorHandler` |
  | AWS clients | `awsClientConfig()` (backend), `src/config/conf.ts` (transcoder) |
  | the Prisma client | `prisma` from `utils/prisma.ts` |
  | polling | `lib/poll.ts` |
  | formatting | `lib/format.ts` |

- Let the platform do the work: a Joi `.default()`, a Prisma `select` and `_count`, a Postgres
  constraint, all beat hand-written code.
- A reviewer who can say the same thing in half the lines should say so, as a nit, with the
  shorter version.

### 9.2 Modularity: keep each service's layers

| Service | Layering | A finding when |
|---|---|---|
| backend | routes → controllers → services → Prisma/utils | a controller touches Prisma or writes an error response itself; `new PrismaClient()` outside `utils/prisma.ts` |
| frontend | component → `@/lib/api` barrel → `*.service.ts` → `endpoints.ts` → `client.ts` | `axios` or a literal URL in a component; `../../` imports instead of `@/`; redirect logic re-implemented instead of `useRequireAuth` / `useGuestOnly` / `useOptionalUser` |
| video-transcoder | `config/` reads env; `ladder.ts` and `hls.ts` stay pure; `job.service.ts` owns retry and classification | `process.env` outside `config/`; I/O in a pure module; a database client added |
| order-service | controller → service → repository; providers behind `PaymentProviderRegistry` | adding a provider touches `OrderService` |
| notification-service | listener/controller → `NotificationService` → `ChannelSenderRegistry` | adding a channel touches `NotificationService` |
| ai-service | `api/` routes → `auth/deps.py`, `catalogue/`, `db/repos/`; `ingest/` for the worker; `config.py` reads the environment | SQL outside `db/repos/`; an HTTP call to the backend outside `catalogue/client.py`; a token read outside `auth/deps.py`; a model call on the event loop |

### 9.3 Constants instead of literals

Use a constant for any value that is shared, meaningful, or likely to change:

- Kafka topics: one config value per service.
- Roles: `constants/roles.ts` or the Prisma `Role`.
- Statuses: Prisma and Java enums.
- Error codes (`PREVIEW_LIMIT`, `TRANSCODE_ERROR_CODES`): one exported constant, shared by the
  code that throws and the tests.
- API paths: `endpoints.ts`.
- Limits and page sizes.
- Header names (`X-Internal-Api-Key`, `X-Transcoder-Api-Key`, `X-Tenant-Id`) and cookie names.
- Redis prefixes and S3 key layouts.
- Configurable UI text lives in UI config. Colours are tokens, which `check-styles.mjs` enforces.

A self-explanatory literal used exactly once is fine.

### 9.4 Logging, not `console`

- **No new `console.*`** in service code.
- video-transcoder: use `src/utils/logger.ts` (winston).
- backend: **there is no logger module yet** (B-029). winston is a dependency that nothing
  imports, and backend has 43 `console.*` calls, although `CLAUDE.md` says "logging via winston".
  Until `backend/utils/logger.ts` exists, a new `console.*` is a nit pointing here.
- frontend: no `console` in shipped code. The dev-only warnings in `src/config/env.ts` are
  intentional.
- Java: SLF4J. Never `System.out` or `printStackTrace()`.
- Log lines carry ids (`videoId`, `orderId`, `tenantId`) and the right level. They never carry
  secrets, tokens, OTPs (dev mode excepted) or full emails.

### 9.5 Errors

- **Node:** `catchAsyncError` → `ErrorHandler` → `next()`. No empty `catch {}` without a one-line
  reason.
- **Spring:** errors implement `AbstractException`, rendered by `GlobalExceptionHandler`.
- **Consumers:** classify every failure as `TRANSIENT` or `PERMANENT`.
- **Status codes are contracts.** A 4xx is final to the transcoder, so its optional fields are
  dropped, never rejected. A 404 tells it to stop. Webhooks return 200 for anything already
  handled.

---

## 10. ESLint and static checks

| Service | Today | The reviewer runs |
|---|---|---|
| frontend | `next/core-web-vitals` + `scripts/check-styles.mjs` (palette and token guard). Clean | `npm run lint` |
| backend | **no ESLint** (planned in `backend/SYSTEM_DESIGN.md` §13: `no-restricted-imports` on `PrismaClient`) | `npx tsc --noEmit` + the §1 checks by hand |
| video-transcoder | no ESLint; the strictest tsconfig | `npm run build` |
| order-service, notification-service | no Checkstyle or SpotBugs | `./mvnw clean test`; read compiler warnings |
| ai-service | ruff (`E F W I B UP SIM ASYNC RUF PT C4`) and mypy `strict` with the pydantic plugin, both in `pyproject.toml` | `uv run ruff check .` · `uv run ruff format --check .` · `uv run mypy` |

- A new `eslint-disable` needs a reason on the same line, and is a finding unless the reason holds.
- A change to an ESLint config, a `tsconfig`, or ai-service's ruff or mypy settings that loosens a
  rule is **important**.

**Target rule set** for the Node services (typed linting, `parserOptions.project`). Adopting it is
its own phase (§13):

```
@typescript-eslint/no-explicit-any                error
@typescript-eslint/no-non-null-assertion          error
@typescript-eslint/consistent-type-assertions     { assertionStyle: 'never' }   // `as const` stays legal
@typescript-eslint/ban-ts-comment                 error
@typescript-eslint/no-unsafe-assignment | -member-access | -call | -return | -argument   error
@typescript-eslint/no-unnecessary-condition       error   // needless ?. and ??
@typescript-eslint/prefer-nullish-coalescing      error   // || used as a default
@typescript-eslint/strict-boolean-expressions     error
@typescript-eslint/no-floating-promises           error
@typescript-eslint/no-misused-promises            error
@typescript-eslint/switch-exhaustiveness-check    error
no-console                                        error
eqeqeq                                            error
no-restricted-imports   PrismaClient outside utils/prisma.ts (backend); axios outside lib/api (frontend)
```

---

## 11. Knowledge base and contract docs

A change is not finished while the docs describe something else. For every change, check:

- [ ] **Service `CLAUDE.md`**: a new module, route, env var, command or gotcha that the next
      developer must know is written down. Anything the change made untrue is removed.
- [ ] **Root `CLAUDE.md`**: Project Status, services and commands, cross-cutting rules.
- [ ] **`SYSTEM_DESIGN.md`**: phase status is updated, and any decision that changed is changed in
      the same diff. A phase is not marked done until it was verified. "Written, unverified" is
      said plainly.
- [ ] **`ARCHITECTURE.md`** (boundaries, technology roadmap) and **`DATABASE_DESIGN.md`** (table
      ownership, indexes, money, PII inventory §9, retention, Redis prefixes §6, S3 layout §7).
- [ ] **`todo.md`** phase status. **`BUGS.md`**: a row for every defect found and not fixed in
      this change, and the row deleted for every one this change fixes.
- [ ] **Diagrams**: when the topology or data model changed, `docs/diagrams/*.eraser` is updated
      **and** re-pasted into the Eraser workspace.
- [ ] **Schema descriptions**:
  - Prisma `///` doc comments on any new model or field whose meaning is not obvious. They flow
    into the generated types.
  - `description` on new properties in `ui-config.schema.json`. The admin's Monaco editor shows
    it.
  - Joi `.messages()` in the existing tone for user-facing errors.
  - Bean Validation messages.
  - Event contract tables in the producer's `SYSTEM_DESIGN.md`.
- [ ] **`.env.sample` / `.env.example`** for every new env var, together with its startup check.
- **MCP:** LearnSphere has no MCP server today. If one lands (ai-service), its tool names,
  descriptions and input schemas are a public contract. Review them like an API: the description
  says what the tool does, when to use it, and its side effects, and the input schema is strict
  and matches the handler's validation.

---

## 12. Hard rules by service (breaking one is always **important**)

**Every service**
- One writer per table. Another service gets an API call or an event, never a connection string
  (`DATABASE_DESIGN.md` §1).
- Published contracts (`order.*`, `video.uploaded`, `video.lifecycle`, `NotificationMessage`,
  `/internal/*`) are additive-only.
- Schema changes ship as migrations, additive first: nullable, then backfill, then enforce. Prisma
  migrate in backend; Flyway in Spring; Alembic in ai-service.
- Substantial new work has an agreed HLD and LLD and lands in phases.
- No `Co-Authored-By` or "Generated with" lines in commits or PR descriptions.

**backend**
- `import 'dotenv/config'` stays the first import of `index.ts` and `app.ts`.
- AWS clients only through `awsClientConfig()`.
- One `PrismaClient`.
- The access token is read only by `isAuthenticated` / `optionalAuth`. No hand-rolled reads.
- The `/processed` callback: malformed optional fields are **dropped, not rejected**, and an
  unknown video answers 404.
- Enrolment is granted by `order.paid`. Students get 402 `requiresOrder`, and a database error in
  the consumer is rethrown, not committed.

**frontend**
- `process.env` is read only in `src/config/env.ts`.
- Every backend call goes through `lib/api`. A new endpoint means `endpoints.ts`, then the typed
  wrapper, then the export from `index.ts`.
- One refresh path (single-flight). Auth-adjacent endpoints go in `NON_REFRESHABLE_PATHS`.
- A public page fetches only **after** `useOptionalUser` has settled.
- The browser never decides money moved. It polls the order until `PAID`.

**video-transcoder**
- No database access.
- Relative ESM imports carry file extensions.
- `exactOptionalPropertyTypes` and `noUncheckedIndexedAccess` stay on.
- Failures are classified permanent or transient.
- Kafka heartbeats keep running during encodes.
- New install scripts are allow-listed in `package.json` → `allowScripts`.

**order-service**
- Entities implement `Persistable`.
- Native SQL names the schema.
- Only a signature-verified webhook or the sweeper can mark an order `PAID`.
- The webhook signature is checked against the raw body (`@RequestBody String`), and the order row
  is locked `FOR UPDATE`.
- Every transition goes through `OrderStateMachine` and writes an `order_events` row.
- No Kafka publish inside a transaction. Use the outbox.
- Money is a `bigint` in minor units plus an ISO 4217 currency code.
- Correctness is never in Redis.
- `tenant_id` is on every row.

**notification-service**
- Every Mongo query is scoped by `tenantId`.
- No `Thread.sleep` in the consumer.
- An unresolved `{{placeholder}}` is a permanent error.
- Idempotency fails open.
- Entities call `entityCreate()` / `entityUpdate()`, and timestamps are epoch millis.
- The Mongo URI key is `spring.mongodb.uri`.

**ai-service**
- `uv run mypy` (strict) stays clean. No `# type: ignore`, `typing.cast` or `# noqa`; `Any` only
  where a value is untyped at its source (JSON, JSONB, an untyped library), kept inside the
  module that wraps it.
- Nothing blocks the event loop. Whisper and embeddings run on the worker's executor
  (`_off_loop`); decoding and file I/O in `asyncio.to_thread`. No `time.sleep`, sync HTTP, sync
  file I/O or direct model call inside an `async def`.
- Service code runs SQL only in `db/repos/` (the `/ready` probe's `SELECT 1` aside). Routes,
  ingest and reconcile call repo functions.
- Schema `ai` only: models on `MetaData(schema="ai")`, raw SQL schema-qualified. Nothing reads or
  writes `public`.
- Schema changes are hand-written Alembic migrations (`op.execute`, schema-qualified). Never
  `Base.metadata.create_all`, never `alembic revision --autogenerate`: the models leave out the
  hand-written indexes and `lesson_chunks.tsv` / `.embedding`, so it proposes dropping them.
  `migrations/env.py` keeps Alembic to schema `ai`; a change must not widen that filter.
- Secrets are `SecretStr` in `Settings`. `get_secret_value()` only where the value is used; never
  logged.
- Access is decided by the catalogue (`AccessChecker` over `CatalogueClient`) and fails closed:
  `CatalogueUnavailable` is a 503, never an allow. Captions gate on `can_watch`; every other AI
  feature on `has_access`.
- Tokens are verified (HS256 pinned, `exp` and `id` required), never issued, and read only in
  `auth/deps.py`.
- Every error body is `{ success: false, error, message }`: raise `AppError`, and `errors.py`
  renders it. Request validation answers 400, not 422.
- No lesson id to a viewer without access. Ids go only to the course's instructor and to admins.
- An admin action that changes a row writes its `ai.audit_events` row in the same transaction
  (`reprocess`). Reconcile, many small transactions, writes one row when it finishes.
- Kafka is a hint, Postgres the queue: the consumer only writes `ai.lesson_assets` and commits
  after the write. A stage writes under `lock_if_held` and stamps the asset in the same
  transaction.

---

## 13. Open decisions this file leans on

Each needs a short design and the user's agreement before it becomes a rule. Until then the review
applies the interim rule written in the section named.

| Decision | Interim rule |
|---|---|
| Typed backend request schemas: `Joi.object<T, true>` everywhere, or adopt zod (`z.infer`) as the technology change in `ARCHITECTURE.md` §5 | §2: Joi with the strict generic |
| A backend logger module (`utils/logger.ts`, winston) | §9.4: a new `console.*` is a nit |
| A backend audit-log table in `public` (owned by backend), designed in `DATABASE_DESIGN.md` | §8: the diff must answer the audit questions; important for admin, money, role, access and delete paths |
| ESLint for backend and transcoder with the §10 rule set; turning on the two strict tsconfig flags in backend (38 errors) and frontend (44) | §1: touched files must be clean under those flags |
| Shared wire types frontend ↔ backend (generated or mirrored) | §2: mirrored once in `lib/api/*.service.ts` |
| A per-route JSON body limit and a shared pagination cap | §4.4, §5.1: no new reliance on the 50 MB limit or on unbounded `findMany` |

---

## 14. Review output

```
## Review — <branch or PR> · services: <backend, frontend, …>
Verdict: approve | changes requested | blocked

Gate: backend npm test ✔ (N) · tsc ✔ · frontend lint ✔ · … · Not run: <what, and why>
Sections: 1 ✔ 2 ✔ 3 ✗ 4 ✗ 5 n/a 6 ✔ 7 ✗ 8 ✗ 9 ✔ 10 ✔ 11 ✗

### Findings (most severe first)
1. [important · security] backend/controllers/x.controller.ts:42 — <what is wrong>.
   Scenario: <input or state> → <wrong result>. Fix: <one line>.
2. [important · concurrency] …
3. [nit · simplification] …

### Pre-existing (logged)
- B-NNN — <one line>

### Docs to update
- <file> — <what is now untrue or missing>
```
