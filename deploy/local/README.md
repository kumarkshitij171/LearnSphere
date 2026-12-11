# Deploy — LearnSphere microservices on Kubernetes (local)

## Jenkins (Homebrew) → Docker Hub → minikube, deployed with Helm · backend first

> **Status: proposed, revised 11 Dec 2026, under review. Nothing in this document is built yet.**
>
> - **Revision 2.** Jenkins runs natively from Homebrew instead of Docker Compose with
>   Docker-in-Docker. The manifests are one Helm chart instead of Kustomize. The backend goes end
>   to end first, and the other four services follow one at a time (§8). Decided on 11 Dec 2026:
>   Helm, Docker Desktop at 10 GiB, design before code, backend first, and you run every command.
> - §5 is the walkthrough you type. The files it needs are written phase by phase once this design
>   is agreed; until then, steps that need them are marked **(lands in Dn)**.
> - The four PNGs still show the first plan until they are re-exported from their sources in
>   `docs/diagrams/` (09, 12, 13 and 14; `docs/diagrams/README.md`).
> - The old files in `deploy/local/` (`Dockerfile`, `Jenkinsfile`, `lms-deployment.yaml`) predate
>   this plan and describe neither setup. What happens to them is §10, item 3.

LearnSphere is deployed as **five independent microservices**:

- frontend
- backend
- video-transcoder
- order-service
- notification-service

Each one is built, tested, versioned, deployed and rolled back **on its own**, by its own Jenkins
job. When you run a service's job (picking `BRANCH`, default `master`):

1. Only that service is built, and only if its code changed. An unchanged service keeps its image
   tag and skips the build.
2. Its image is pushed to **Docker Hub**.
3. Helm rolls it out to **minikube** with zero downtime, and rolls it back by itself if the rollout
   fails.

Secrets live in **Jenkins credentials** and **Kubernetes Secrets**, never in git.

**Scope:** two stages.

1. **Local** (§1–§8, phases D0–D4): everything on this Mac.
2. **AWS** (§9 and [`../aws/README.md`](../aws/README.md), phases A0–A4): EKS, ECR, real S3,
   managed datastores, Secrets Manager and TLS.

AWS reuses the local work as-is: the Dockerfiles, image tags, the Helm chart, HTTPRoutes and Secret
names. Each service gets an AWS values file in `deploy/aws/values/`, next to its local one in
`deploy/local/values/`.

---

## 1. The picture

![LearnSphere local CI/CD and minikube architecture](images/local-cicd-architecture.png)

```text
 git push <branch> ──▶ GitHub
                         │  checkout BRANCH with credential github-pat
                         ▼
 this Mac ─────────────────────────────────────────────────────────────────
 │ Jenkins · Homebrew · 127.0.0.1:8090 · one job per service · 1 executor
 │   1. docker build --target test                      (on Docker Desktop)
 │   2. docker build --target runtime, then push ──▶ Docker Hub
 │   3. helm upgrade --install <service> deploy/charts/service
 │        -f deploy/local/values/<service>.yaml   as ServiceAccount jenkins-deployer
 └───────────────────────────────────┬──────────────────────────────────────
                                     │ https://127.0.0.1:<minikube API port>
                                     ▼
 minikube · namespace learnsphere ─────────────────────────────────────────
 │ Envoy Gateway ─ http://learnsphere.localhost ─ one HTTPRoute per service
 │   backend :5000                                         D0–D2, first
 │   frontend :3000 · notification-service :8085
 │   video-transcoder :7000 · order-service :8086          D3, one at a time
 │ storage.learnsphere.localhost → localstack :4566 (presigned uploads)
 │ release "platform": postgres · redis · kafka · localstack (+ mongo in D3)
 │ images pulled from Docker Hub with the read-only dockerhub-pull Secret
 └──────────────────────────────────────────────────────────────────────────
          ▲ minikube tunnel → 127.0.0.1:80
       Browser
```

### One service deploy, end to end

![One service deploy end to end pipeline](images/service-deploy-pipeline.png)

1. **Trigger.** You push a change under `backend/` and run **Build with Parameters** on the
   `backend` job (picking `BRANCH`, default `master`). Nothing polls in the background, and the
   other four jobs stay untouched.
2. **Plan.** The image tag is the git tree hash of `backend/`. If that tag is already on Docker
   Hub, the build is skipped and the deploy still runs.
3. **Test, then build.**
   1. The Dockerfile's `test` stage runs the backend's Jest suite. A red test means no image.
   2. The `runtime` stage builds the image, which is pushed to Docker Hub.
4. **Deploy.** `helm upgrade --install backend … --rollback-on-failure`:
   1. Helm runs the migration hook first (`prisma migrate deploy`). If it fails, nothing changes.
   2. Kubernetes starts a new backend pod, waits until it is ready, then stops the old one.
5. **Smoke.** `helm test backend` calls the service's health route from inside the cluster.
6. **On failure.** Any red step stops *this* job only. A failed rollout is returned to the previous
   revision by Helm; a failed smoke test runs `helm rollback`. The other services are untouched
   throughout.

---

## 2. How the services are deployed

### 2.1 Each service is its own release unit

| Service | Image | Jenkins job = Helm release | Values | Depends on at runtime |
| --- | --- | --- | --- | --- |
| frontend | `<user>/learnsphere-frontend` | `frontend` | `values/frontend.yaml` | backend (server-side ui-config) |
| backend | `<user>/learnsphere-backend` | `backend` | `values/backend.yaml` (+ migration hook) | postgres `public`, redis, kafka, localstack |
| video-transcoder | `<user>/learnsphere-video-transcoder` | `video-transcoder` | `values/video-transcoder.yaml` | kafka, localstack, backend `/processed` callback |
| order-service | `<user>/learnsphere-order-service` | `order-service` | `values/order-service.yaml` | postgres `orders`, redis, kafka, backend catalogue |
| notification-service | `<user>/learnsphere-notification-service` | `notification-service` | `values/notification-service.yaml` | mongo, redis, kafka, SMTP / FCM / Twilio |
| *shared platform* | — | `platform` | `values/platform.yaml` (chart `platform`) | the Gateway and the datastores |

The five services share one chart, `deploy/charts/service`; a service is its values file. Each one
also owns:

- **Its own HTTPRoute**, from its values. It declares its URL paths itself and attaches to the
  shared Gateway. This is how Gateway API is meant to be used.
- **Its own Secret, config and resource limits.**
- **Its own release history.** `helm history backend` lists backend releases, nothing else.

### 2.2 What makes independent deploys safe

Five services shipping on their own schedules only works if no deploy assumes another one
happened at the same time. These are the contract:

- **HTTP APIs change additively.** Add fields and endpoints; never remove or rename in one step.
  At any moment the frontend may be older or newer than the backend.
- **Kafka events change additively.** New fields are optional and consumers ignore unknown ones.
  Topic names and keys never change in place: `video.uploaded`, `order.paid`, `order.refunded`,
  `notifications`.
- **Database migrations go expand → migrate → contract**, each step its own deploy.
  - A rollback reverts code, never the schema.
  - One schema per service, one writer per table, as today (`DATABASE_DESIGN.md` §1).
- **No deploy ordering.**
  - A service must start and stay ready while a peer is old, restarting or briefly down. That
    means retries and backoff on calls.
  - Readiness checks only a service's *own* datastores, never another service.
- **Shared keys are the one deliberate coupling.**
  - `ACCESS_TOKEN_SECRET`: the backend signs; order-service and notification-service verify.
  - `INTERNAL_API_KEY` and `TRANCODER_API_KEY` are shared the same way.
  - Changing one restarts every service that uses it. `seed-secrets.sh` does that (§3.4).

### 2.3 Jenkins on this Mac — decided

**Decided on 11 Dec 2026: Jenkins runs on this Mac, installed with Homebrew, and builds on Docker
Desktop directly.**

- Compared with the first plan (Jenkins plus a privileged Docker-in-Docker container in Docker
  Compose), that drops one privileged container and about 1 GiB of memory. Docker Desktop goes to
  10 GiB rather than 12 (§6.4).
- The cost: the pipeline shares Docker Desktop with your dev containers (§3.3).
- The fallback, if the Mac still struggles, is GitHub Actions + Argo CD. The images and the chart
  carry over unchanged; only the pipeline layer swaps.

On AWS, deploys are pull-based either way: Jenkins pushes to ECR and Argo CD inside EKS deploys
(§9). A laptop should not hold credentials for a cloud cluster.

---

## 3. Decisions

### 3.1 Docker — images and registry

**One multi-stage Dockerfile per service, next to its code.**

- The stages run `deps → test → build → runtime`.
- Tests run in the `test` stage. A red test means no image and no push.
- Jenkins needs nothing beyond `docker`, `helm`, `kubectl` and `git` on the Mac.

**Base images, pinned by digest in each Dockerfile.**

- Node services use `node:24-slim`, matching your local Node 24.
- Spring services use `eclipse-temurin:21-jdk` to build and `21-jre` to run, matching
  `<java.version>21`.
- Debian slim rather than Alpine: Prisma and the bundled ffmpeg want glibc.

**Images run as non-root.**

- Every `.dockerignore` excludes `.env` and `.env.*` **but keeps `.env.sample`**: the backend's
  production start-up check compares its secrets against it (§4). It also excludes
  `node_modules`, `dist`, `target`, `.next` and `coverage`.
- Jenkins builds from a clean git checkout, so your dev `.env` files never exist there anyway.

**Tag = git tree hash of the service's folder** (`git rev-parse HEAD:backend`).

- An unchanged service keeps its tag, so it is neither rebuilt nor restarted.
- Tags are never overwritten. A forced rebuild gets a `-f<build>` suffix.
- The frontend's tag also carries a hash of its build args.
- `:latest` is never used.
- Building by hand: commit first. The tag names committed content, not your working copy.

**Docker Hub: five public repos, `<user>/learnsphere-<service>`.**

- The GitHub repo is already public, and images carry no secrets by construction.
- Jenkins pushes with a **read/write** token. The cluster pulls with a separate **read-only**
  token, which also avoids anonymous rate limits.

**arm64 only.** This Mac and minikube are arm64, and so is EKS on Graviton (§9). The same images
run in both places without multi-arch builds.

**BuildKit cache mounts for npm and Maven**, so rebuilds don't re-download dependencies.

### 3.2 Kubernetes — minikube and Helm

**Cluster:** minikube, docker driver, `--cpus=6 --memory=6g --disk-size=40g`, with the Kubernetes
version pinned in `deploy/local/versions.env`. It is one namespace, `learnsphere`.

**Manifests: one Helm chart for the five services, one release per service.**

- `deploy/charts/service/` holds what every service shares: Deployment, Service, HTTPRoute,
  ConfigMap, the migration hook and a `helm test` smoke pod. A service is a values file:
  `deploy/local/values/<service>.yaml`, and later `deploy/aws/values/<service>.yaml`. The keys
  are in §6.6.
- Each service is its own release (`helm upgrade --install backend …`), so it deploys, fails and
  rolls back alone. There is no umbrella chart (§3.5).
- `values.schema.json` rejects unknown and missing keys, so a typo fails `helm lint`, not the
  cluster.
- Locally, each job uses the chart from the branch it builds, so a chart change reaches a service
  only when that service's job runs. On AWS the chart is published with a version and each service
  pins one (`../aws/README.md` §5).
- `deploy/charts/platform/` is a second chart: the Gateway, the storage route and the datastores,
  each switchable. Its release is `platform`.
- **Helm keeps its release records in ConfigMaps** (`HELM_DRIVER=configmap`) instead of its
  default Secrets, so the deployer never needs access to Secrets. Every helm command must use the
  same driver: Helm only finds a release in the store it was written to.

**The platform: Gateway + datastores**, our own small StatefulSets with persistent volumes (no
Bitnami, §3.5). Versions match the dev compose:

| Datastore | Image | Needed from |
| --- | --- | --- |
| Postgres | 15 | D1 (backend) |
| Redis | 7 | D1 (backend) |
| Kafka | `cp-kafka` 7.8.3, KRaft | D1 (backend) |
| LocalStack | 4.14, the last community release (later tags need an auth token) | D1 (backend) |
| Mongo | 7 | D3 (notification-service) |

The datastores exist only locally, since AWS moves to managed services (§9). CI never migrates or
consumes from your dev database or Kafka.

**Edge: Gateway API + Envoy Gateway, one origin `http://learnsphere.localhost`.**

- Envoy Gateway is installed from its own Helm chart, `oci://docker.io/envoyproxy/gateway-helm`,
  which also installs the Gateway API CRDs. The GatewayClass is `eg`.
- One origin keeps the auth cookie and CORS trivial.
- `*.localhost` keeps cluster cookies apart from your dev `localhost` session.
- Routes are an allow-list (§6.3).

**Rollouts.**

- `RollingUpdate` with `maxUnavailable: 0` and `maxSurge: 1`.
- Readiness, liveness and startup probes.
- A `preStop` sleep so in-flight requests finish.
- One replica per service locally.
- `helm upgrade --rollback-on-failure` (Helm 4's name for `--atomic`) waits for the rollout and
  returns the release to its previous revision if it fails.

**Migrations.**

- The backend's `prisma migrate deploy` runs as a Helm hook Job (`pre-install,pre-upgrade`) before
  any pod changes. If it fails, the release fails and the old pods keep serving. On AWS, Argo CD
  runs the same hook as its PreSync step.
- The hook reads only `backend-secrets` (for `DATABASE_URL`): on a first install it runs before
  the release's own ConfigMap exists.
- The last hook Job is kept until the next deploy, so its log can be read.
- Flyway runs on order-service start, as it does today.

**Config.**

- Non-secret values live in the service's values file under `config:` and become a ConfigMap. The
  pod template carries a checksum of it, so a config change rolls that service.
- Secrets are created outside Helm by `deploy/local/scripts/seed-secrets.sh` (§3.4). The chart
  references them by name.

### 3.3 Jenkins — CI/CD

**Runs natively** under `launchd`, from Homebrew's `jenkins-lts`. The UI is at
`http://localhost:8090` (8080 is Kafka UI), bound to `127.0.0.1` only. Starting and stopping it is
in §5.10.

**One executor.** Builds share Docker Desktop's memory with minikube, so a second job waits in the
queue.

**Jobs are created by hand in the Jenkins UI** (§5.7): one per service, plus `platform`.
Configuration-as-Code comes later, in D4.

**One Jenkinsfile, `deploy/local/Jenkinsfile`.**

- Each job is named after the service's folder, and the Jenkinsfile reads the service from
  `JOB_BASE_NAME`. There is no `SERVICE` parameter to get wrong.
- Parameters: `BRANCH` (default `master`) and `FORCE_REBUILD`.
- Nothing polls and there are no webhooks: you run a job when you want a deploy.
- A failure stops only that service.

**Source:** GitHub, at the branch in `BRANCH`, checked out with the credential `github-pat`. That
is a fine-grained personal access token for this repository only, with *Contents: read-only*:
Jenkins never pushes locally. The repo is public, so the token mainly avoids anonymous rate
limits, and keeps working if the repo goes private.

**Tools on `PATH`.** `launchd` gives Jenkins a minimal `PATH`. One global `PATH+EXTRA` adds
Homebrew and Docker's CLI (§5.7).

**Docker from Jenkins.** Two settings stop two failures:

- `DOCKER_HOST=unix://$HOME/.docker/run/docker.sock`. Docker Desktop's CLI normally finds its
  socket through the `desktop-linux` context in `~/.docker/config.json`, and this Mac has no
  `/var/run/docker.sock`.
- Docker Hub login uses a throwaway `DOCKER_CONFIG`, for `login` and `push` only, deleted
  afterwards. Builds keep the normal config, because that is where Docker Desktop's `buildx`
  plugin is found. Your own `docker login` is never touched.

**Reaching minikube.** The deploy stage writes a throwaway kubeconfig:

- server `https://$(docker port minikube 8443/tcp)`;
- CA `~/.minikube/ca.crt`;
- token from the credential `minikube-deployer-token`.

minikube publishes its API on a new host port every time it starts, so nothing stale is stored.
Only `minikube delete` means a new token.

**ServiceAccount `jenkins-deployer`** can manage workloads in `learnsphere` only. It cannot read
Secrets, other namespaces or cluster objects. Its limits, honestly: it can create pods, and a pod
can mount any Secret in the namespace; and Jenkins runs as your macOS user. So it guards against
pipeline mistakes, not against a hostile pipeline.

**It shares Docker Desktop with your dev containers.** The pipeline only runs `docker build`,
`push`, `manifest inspect` and `port`; never `run`, `rm` or `compose`.

### 3.4 Secrets: two homes, neither of them git

![Two homes for secrets — Jenkins credentials vs Kubernetes Secrets](images/secrets-separation.png)

- Application secrets never pass through Jenkins.
- `.local/` holds the Kubernetes side. It is already excluded from git on this clone, and D0 adds
  it to the tracked `.gitignore`, so every clone is protected.
- Nothing prints a value.

**Jenkins credentials** are only what the pipelines use. You type them into the Jenkins UI once
(§5.7).

| ID | Type | Used for |
| --- | --- | --- |
| `github-pat` | username + personal access token | checking out `BRANCH` (read-only, this repo) |
| `dockerhub` | username + **read/write** token | pushing images |
| `minikube-deployer-token` | secret text | the `jenkins-deployer` token. The server and CA are read at run time (§3.3) |
| `frontend-build-env` | secret file | `NEXT_PUBLIC_FIREBASE_*` for the frontend build, copied from `frontend/.env.local` (D3a) |
| admin login | — | your own Jenkins user, from the setup wizard |

**Kubernetes Secrets** are what the services use. `seed-secrets.sh <name>` creates them from
`.local/k8s/<name>.env`.

- One Secret per service, holding only what that service needs.
- Internal values are **generated** on the first run and reused after that:
  - DB, Redis and Mongo passwords.
  - The JWT secrets.
  - `INTERNAL_API_KEY` and `TRANCODER_API_KEY`.
  - The mock webhook secret.
- Every generated value is 48 hex characters, and no two are the same. In the cluster the backend
  runs with `NODE_ENV=production`, and then it refuses to start on a secret shorter than 32
  characters, one reused for two purposes, or one copied from `.env.sample`.
- External ones (SMTP, Twilio, Razorpay, Stripe) are **imported** from the services' dev `.env`
  files when present.
- The script prints Secret names, never values, and restarts only the deployments whose Secret
  changed.

| Secret | Keys (summary) | Used by |
| --- | --- | --- |
| `backend-secrets` | `DATABASE_URL`, `REDIS_URI`, JWT/access/refresh secrets, `BCRYPT_PEPPER`, `INTERNAL_API_KEY`, `TRANCODER_API_KEY`, LocalStack AWS creds | backend + migration hook |
| `transcoder-secrets` | `TRANCODER_API_KEY`, LocalStack AWS creds | video-transcoder |
| `order-secrets` | datasource user/password, `REDIS_PASSWORD`, `ACCESS_TOKEN_SECRET`, `INTERNAL_API_KEY`, mock/Razorpay/Stripe keys | order-service |
| `notification-secrets` | `MONGODB_URI`, `REDIS_PASSWORD`, `ACCESS_TOKEN_SECRET`, `INTERNAL_API_KEY`, SMTP, Twilio | notification-service |
| `notification-firebase` | `creds.json` (from `.local/firebase-creds.json`, mounted as a file) | notification-service |
| `postgres-` / `redis-` / `mongo-credentials` | root credentials | platform datastores |
| `dockerhub-pull` | `dockerconfigjson`, **read-only** token | every pod |

Helm never sees a Secret's value: the chart refers to Secrets by name, and release records live in
ConfigMaps (§3.2).

> minikube stores Secrets base64-encoded, not encrypted at rest. That is fine for local use.
> Production moves to KMS envelope encryption plus AWS Secrets Manager (`ARCHITECTURE.md` §8).

### 3.5 Rejected

| Option | Why not |
| --- | --- |
| One pipeline deploying all five services | A red test in one service would block fixes in the other four |
| One umbrella chart for all five services | One release would couple every deploy and every rollback, the opposite of §2.1 |
| Bitnami charts for the datastores | Bitnami's free catalogue was cut back in 2025. Our own StatefulSets are a few dozen lines each |
| Jenkins and Docker-in-Docker in Docker Compose (the first plan) | Replaced on 11 Dec 2026 by Homebrew Jenkins: one privileged container fewer and about 1 GiB less memory |
| Jenkins using your admin kubeconfig | It would hold cluster-admin; the pipeline needs one namespace |
| minikube's `ingress` addon | It installs `ingress-nginx` v1.15.1, retired upstream in March 2026 |
| A NodePort per service | Several origins break the one-cookie auth model |
| `minikube image load` / `docker-env` | Skips Docker Hub |
| Datastores on the host via `host.minikube.internal` | Shares the dev DB and Kafka consumer groups with the cluster. CI migrations would hit dev data |
| App secrets stored in Jenkins | Jenkins would hold every key. It only needs checkout, push and deploy credentials |
| A namespace per service | Adds RBAC and DNS overhead with no benefit on one laptop. NetworkPolicies per service come in D4 |

---

## 4. App changes this needs

None of these change the dev workflow.

### 4.1 backend (D0)

1. **Build and start scripts.**
   - `build`: `tsc -p tsconfig.build.json`, a new config that leaves out `tests/`, `__mocks__/` and
     `scripts/`. Then it copies `config/ui/*.json` into `dist/config/ui/` and `.env.sample` into
     `dist/`. Both are read through `__dirname` at runtime: `services/uiConfig.service.ts` loads
     the default UI config, and `app.ts` compares production secrets against `.env.sample`.
     Without the copies the default config is missing, and the "example value" check silently
     switches off.
   - `start`: `node dist/index.js`. `backend/CLAUDE.md` changes to match; it says `start` is empty.
2. **Move `prisma` to `dependencies`**, so the migration hook can run `prisma migrate deploy` from
   the runtime image.
3. **Add an optional `S3_PUBLIC_ENDPOINT`**, used only for presigning.
   - Today upload and thumbnail URLs are signed with the backend's own S3 endpoint. In the cluster
     that is `http://localstack:4566`, which the browser cannot resolve.
   - When unset, dev and AWS behave exactly as now.
4. **Add an optional `TRUST_PROXY`** (a number of proxy hops), passed to
   `app.set('trust proxy', …)`.
   - Behind Envoy, every request arrives from the gateway's IP. Without it, the
     5-per-15-minutes login limit would be shared by all users at once.
   - Unset in dev, which keeps today's behaviour.

### 4.2 frontend (D3a)

1. Use `output: 'standalone'` only when `NEXT_OUTPUT=standalone`.
2. Add a server-only `API_INTERNAL_URL` for the server-side ui-config fetch.
   - In the cluster it is set to `http://backend:5000`.
   - Without it, the pod would fetch the public origin, fail, and silently render the bundled
     default config.

### 4.3 Everything else

order-service, notification-service and the transcoder need env changes only.

Checked in D0 and in each D3 slice: the `test` stage's build context is the service's own
folder. A test that reads outside it (for example a ui-config drift check against the other
service's copy) must skip there, or the image never builds.

---

## 5. Walkthrough — backend first

> You run every command. Run them from the repository root unless a step says otherwise. A block
> marked **(lands in Dn)** needs files that phase writes.

### 5.1 Once: the Mac

1. **Docker Desktop memory.** Settings → Resources: Memory **10 GiB** (it is 7.75 GiB today), CPUs
   8, disk 60 GB or more. Apply & restart. Then check:

   ```bash
   docker info --format '{{.MemTotal}}'      # about 10,400,000,000 (it was 8,319,504,384)
   ```

2. **Tools.** helm 4.3, kubectl 1.37 and minikube 1.39 are already installed. Nothing new is
   needed. Check:

   ```bash
   helm version --short && kubectl version --client && minikube version --short
   ```

3. **One Helm setting for every shell**, so your commands and Jenkins use the same release store
   (§3.2):

   ```bash
   echo 'export HELM_DRIVER=configmap' >> ~/.zshrc && source ~/.zshrc
   ```

4. **Docker Hub access tokens.** Docker Hub → Account settings → Personal access tokens. Create
   two:
   - `learnsphere-ci-push`, with **Read & Write**, for Jenkins.
   - `learnsphere-cluster-pull`, with **Read-only**, for minikube.

   They go into the Jenkins UI and `seed-secrets.sh` only. Never put them in a file in git or in
   chat.
5. **GitHub personal access token for Jenkins.** GitHub → Settings → Developer settings →
   Fine-grained tokens: this repository only, *Contents: read-only*, with an expiry. You already
   have one; if it can write, or reaches other repositories, make a narrower one for Jenkins.
6. **Browsers other than Chrome (optional).** Chrome resolves `*.localhost` by itself. For Safari,
   curl and other tools, add this line to `/etc/hosts`:
   `127.0.0.1 learnsphere.localhost storage.learnsphere.localhost`

### 5.2 Once: the cluster (lands in D1)

An old `minikube` profile exists and is stopped. Its CPU and memory cannot be changed in place,
so delete it first if nothing in it matters to you:

```bash
set -a; source deploy/local/versions.env; set +a   # K8S_VERSION, ENVOY_GATEWAY_VERSION
minikube delete                                     # the old profile
minikube start --driver=docker --cpus=6 --memory=6g --disk-size=40g \
  --kubernetes-version="$K8S_VERSION"
helm install eg oci://docker.io/envoyproxy/gateway-helm --version "$ENVOY_GATEWAY_VERSION" \
  -n envoy-gateway-system --create-namespace
kubectl wait --timeout=5m -n envoy-gateway-system deployment/envoy-gateway --for=condition=Available
kubectl apply -f deploy/local/cluster/   # namespace learnsphere, GatewayClass eg, jenkins-deployer + token
```

Expect `kubectl get nodes` to show one node `Ready`, and `kubectl get gatewayclass eg` to show
`ACCEPTED True`.

In a **second terminal**, keep this running. It asks for your password once, to bind port 80:

```bash
minikube tunnel
```

### 5.3 Once: secrets (lands in D1)

```bash
deploy/local/scripts/seed-secrets.sh platform   # postgres-credentials, redis-credentials
deploy/local/scripts/seed-secrets.sh backend    # backend-secrets
deploy/local/scripts/seed-secrets.sh pull       # dockerhub-pull: asks for the username and read-only token
kubectl -n learnsphere get secrets              # names only
```

### 5.4 The platform (lands in D1)

```bash
helm upgrade --install platform deploy/charts/platform -n learnsphere \
  -f deploy/local/values/platform.yaml --rollback-on-failure --timeout 10m
kubectl -n learnsphere get pods       # postgres-0, redis-0, kafka-0, localstack-0: Running
```

### 5.5 The backend, by hand (lands in D0 and D1)

```bash
export DH_USER=<your Docker Hub username>
TAG=$(git rev-parse HEAD:backend)        # commit first: the tag names committed code
docker build --target test backend/      # Jest runs; a red test stops here
docker build --target runtime -t "$DH_USER/learnsphere-backend:$TAG" backend/
docker login -u "$DH_USER"               # paste the read/write token
docker push "$DH_USER/learnsphere-backend:$TAG"
helm upgrade --install backend deploy/charts/service -n learnsphere \
  -f deploy/local/values/backend.yaml --set image.tag="$TAG" \
  --rollback-on-failure --timeout 10m    # runs the migration hook first
helm test backend -n learnsphere --logs  # health check from inside the cluster
curl -fsS http://learnsphere.localhost/api/v1/health
```

The last line should print `{"success":true,"message":"Server is running"}`.

Then one real round trip. There is no frontend or notification-service yet, so register with curl,
read the OTP from Kafka, verify and log in. The code is inside the message; nothing sends the email
until notification-service lands in D3b:

```bash
kubectl -n learnsphere exec statefulset/kafka -- kafka-console-consumer \
  --bootstrap-server localhost:9092 --topic notifications --from-beginning --max-messages 1
```

### 5.6 Break it on purpose (the D1 gate)

```bash
helm upgrade --install backend deploy/charts/service -n learnsphere \
  -f deploy/local/values/backend.yaml --set image.tag=does-not-exist \
  --rollback-on-failure --timeout 2m     # fails after about 2 minutes
helm history backend -n learnsphere      # the failed revision, then the rollback
curl -fsS http://learnsphere.localhost/api/v1/health   # answered throughout
```

### 5.7 Jenkins: the backend job (lands in D2)

Jenkins is already running at `http://localhost:8090`.

1. **Global settings** (Manage Jenkins):
   - **Nodes → Built-In Node → Configure** → Number of executors: **1**.
   - **System → Global properties → Environment variables**: add `PATH+EXTRA` with the value
     `/opt/homebrew/bin:/usr/local/bin:/Users/<you>/.docker/bin` (the last one is where
     `which docker` says the CLI lives).
   - **Plugins → Installed**: check that *Pipeline*, *Git*, *Credentials Binding* and *Timestamper*
     are there. All four come with the suggested plugins.
2. **Credentials** (Manage Jenkins → Credentials → System → Global credentials → Add Credentials):

   | ID | Kind | What to enter |
   | --- | --- | --- |
   | `github-pat` | Username with password | your GitHub username; the password is the personal access token |
   | `dockerhub` | Username with password | your Docker Hub username; the password is the read/write token |
   | `minikube-deployer-token` | Secret text | copy it with `kubectl -n learnsphere get secret jenkins-deployer-token -o jsonpath='{.data.token}' \| base64 -d \| pbcopy`, then paste |

3. **New Item** → name it `backend` (exactly the folder name) → **Pipeline** → OK:
   - **This project is parameterized**: String parameter `BRANCH`, default `master`; Boolean
     parameter `FORCE_REBUILD`.
   - **Pipeline → Definition: Pipeline script from SCM** → SCM **Git** → Repository URL
     `https://github.com/<you>/LearnSphere.git` → Credentials `github-pat` → Branch Specifier
     `*/${BRANCH}` → Script Path `deploy/local/Jenkinsfile`.
   - **Untick Lightweight checkout.** With it on, `${BRANCH}` is not expanded.
4. **Build with Parameters** → `BRANCH=master`. The stages are Plan · Test · Build & push · Deploy
   & smoke.
5. Run it again without changing anything. Plan finds the tag on Docker Hub, skips Test and Build,
   and still deploys.
6. The `platform` job is created the same way, named `platform`. It deploys `deploy/charts/platform`
   and has no image to build.

### 5.8 Everyday

| You want to | Do |
| --- | --- |
| Deploy one service | push your branch → Jenkins → that service's job → **Build with Parameters** (`BRANCH`, default `master`) |
| Rebuild a service from scratch (e.g. base-image updates) | that job → **Build with Parameters** → `FORCE_REBUILD` |
| Redeploy everything (from D3) | `platform` → **Build with Parameters** → `DEPLOY_ALL_SERVICES`, which runs the five service jobs one after another |
| Deploy without Jenkins | the commands in §5.5 |
| Change a secret | edit `.local/k8s/<name>.env` → `seed-secrets.sh <name>`. It restarts only the services that use it |
| Change non-secret config | edit `config:` in `deploy/local/values/<service>.yaml`, commit, push, run that job. That service rolls |
| Roll back a service by hand | `helm rollback <service> -n learnsphere` returns it to the previous revision |

### 5.9 Looking inside

```bash
helm list -n learnsphere                                 # releases and their revisions
helm history backend -n learnsphere                      # that service's releases
kubectl -n learnsphere get pods,svc,httproute
kubectl -n learnsphere logs deploy/backend -f            # any service by name
kubectl -n learnsphere logs job/backend-migrate          # the last migration hook
kubectl -n learnsphere exec -it statefulset/postgres -- psql -U learnsphere -d learnsphere
kubectl -n learnsphere port-forward svc/notification-service 8085   # an unrouted API (from D3b)
```

### 5.10 Stopping and cleaning up

| You want to | Command |
| --- | --- |
| Stop Jenkins | `launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/sh.brew.jenkins-lts.plist` |
| Start Jenkins | `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/sh.brew.jenkins-lts.plist` |
| Stop minikube | `minikube stop`. Database data is kept. The cluster's LocalStack S3 is lost, because it is in memory, as in dev |
| Wipe the cluster | `minikube delete`, then §5.2–§5.4 again and replace the `minikube-deployer-token` credential. Secret values are reused from `.local/k8s/` |
| Free build cache | `docker builder prune` |
| Back to dev | `minikube stop && make infra && make start` |

> `brew services start|restart jenkins-lts` rewrites the plist back to port 8080, where Kafka UI
> lives. Manage Jenkins with `launchctl` (`../aws/README.md` §3.1).

### 5.11 Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| Jenkins: `docker: command not found` | `launchd`'s minimal `PATH` | `PATH+EXTRA` (§5.7, step 1) |
| `Cannot connect to the Docker daemon at unix:///var/run/docker.sock` | `DOCKER_HOST` not set | the Jenkinsfile sets it (§3.3) |
| `BuildKit is enabled but the buildx component is missing` | a build ran with the throwaway `DOCKER_CONFIG` | only `login` and `push` use it |
| Jenkins builds `master` whatever `BRANCH` says, or `couldn't find remote ref` | Lightweight checkout is on | untick it (§5.7, step 3) |
| `release: not found`, or a release missing from `helm list` | a different `HELM_DRIVER` | `export HELM_DRIVER=configmap` everywhere (§5.1) |
| `another operation (install/upgrade/rollback) is in progress` | a deploy was killed midway | `helm rollback <service> -n learnsphere` |
| Deploy stage: `Unauthorized` | minikube was deleted, and its token with it | replace `minikube-deployer-token` (§5.7, step 2) |
| Pod shows `CreateContainerConfigError` | a Secret or key is missing | `seed-secrets.sh <name>` |
| `ErrImagePull` / `toomanyrequests` | pull secret missing, or a Docker Hub rate limit | `seed-secrets.sh pull`, then check the read-only token |
| backend `CrashLoopBackOff`, log says `Refusing to start with weak secrets` | a hand-made secret is short, reused or copied from `.env.sample` | let `seed-secrets.sh` generate it |
| backend log says `Could not connect to Postgres; exiting` | the platform isn't ready | deploy `platform` first; `kubectl -n learnsphere get pods` |
| `Too many authentication attempts` for everyone | `TRUST_PROXY` unset: all users share the gateway's IP | `TRUST_PROXY: "1"` in the backend's values |
| `OOMKilled` | memory limit too low (often the transcoder on a 2160p source) | raise `resources` in that service's values; check Docker Desktop memory |
| `learnsphere.localhost` doesn't load | the tunnel isn't running | `minikube tunnel` |
| Upload fails with a CORS error | the origin is missing from S3 CORS | `S3_CORS_ALLOWED_ORIGINS` in the backend's values |
| Login works in Chrome but not Safari/Firefox | `Secure` cookies over plain HTTP | use Chrome until TLS (D4) |
| Videos are gone after a restart | the cluster's LocalStack is in memory | re-upload |

---

## 6. Reference

### 6.1 Folder layout (target)

```text
deploy/
├── README.md                  index: local/ and aws/
├── charts/                    shared by local and AWS
│   ├── service/               one chart, five releases (one per service)
│   │   ├── Chart.yaml
│   │   ├── values.yaml        defaults (§6.6)
│   │   ├── values.schema.json rejects unknown or missing keys
│   │   └── templates/         deployment · service · httproute · configmap · migration-job (hook)
│   │                          · tests/smoke (helm test) · _helpers.tpl
│   └── platform/              Gateway, storage route, postgres · redis · kafka · localstack · mongo
├── local/
│   ├── README.md              this file
│   ├── versions.env           Kubernetes and Envoy Gateway versions for the commands in §5
│   ├── Jenkinsfile            one file; each job runs it for the service it is named after
│   ├── cluster/               admin-applied once: Namespace, GatewayClass, jenkins-deployer RBAC + token
│   ├── values/                platform.yaml and backend.yaml first, then one per service
│   ├── scripts/seed-secrets.sh  .local/k8s → Kubernetes Secrets (names printed, never values)
│   └── images/                PNGs exported from docs/diagrams/ (09, 12, 13)
└── aws/                       ../aws/README.md
<service>/Dockerfile, <service>/.dockerignore (and backend/tsconfig.build.json) live next to each service
```

Images are pinned where they are used: base images in each Dockerfile, datastore images in
`values/platform.yaml`.

### 6.2 Images

| Service | Runtime | `test` stage runs | Port | Notes |
| --- | --- | --- | --- | --- |
| frontend | Next standalone on `node:24-slim` | lint, check-styles, vitest | 3000 | `NEXT_PUBLIC_*` baked at build; all four API bases = `http://learnsphere.localhost` |
| backend | `node dist/index.js` | `prisma generate` + jest | 5000 | `openssl` for Prisma; `prisma generate` again in the runtime stage; the image also runs the migration hook |
| video-transcoder | `node dist/index.js` | `node:test` (incl. real ffprobe) | 7000 | bundled ffmpeg (parity with dev); 10 GiB scratch at `/tmp/video-transcode` |
| order-service | layered jar on `temurin:21-jre` | `./mvnw test` (Testcontainers test skips, as today) | 8086 | `-XX:MaxRAMPercentage=75` |
| notification-service | layered jar on `temurin:21-jre` | `./mvnw test` | 8085 | Firebase key mounted as a file |

### 6.3 Routes: an allow-list, each owned by its service

Everything is on host `learnsphere.localhost`, except the last row:

| Path prefix | Service |
| --- | --- |
| `/` | frontend :3000 |
| `/api/v1/users`, `/video-upload`, `/courses`, `/instructor-requests`, `/admin`, `/ui-config`, `/health` | backend :5000 |
| `/api/v1/orders`, `/api/v1/admin/orders`, `/api/v1/mock-gateway`, `/api/v1/webhooks` | order-service :8086 |
| `/api/v1/notifications/inbox`, `/api/v1/devices` | notification-service :8085 |
| `/api/video-transcoder` | video-transcoder :7000 |
| host `storage.learnsphere.localhost`, `/` | localstack :4566 (presigned uploads and thumbnails) |

The longest prefix wins, so `/api/v1/admin/orders` reaches order-service and the rest of
`/api/v1/admin` reaches the backend.

Some paths are **deliberately not routed**. They fall through to the frontend's 404 and stay
reachable inside the cluster or via `port-forward`:

- `/api/v1/internal/*`
- notification-service's send API (`/api/v1/notifications` itself), `/templates` and
  `/admin/dead-letters`
- `/actuator/*`
- the transcoder's `/health`

The transcoder's `/processed` callback sits under a routed prefix and is protected by its API
key. Blocking it at the edge is a D4 item.

### 6.4 Resource budget (estimates; D1 measures them)

Everything below runs inside Docker Desktop's VM, which gets **10 GiB**:

| Block | Steady | Peak |
| --- | --- | --- |
| minikube system + Envoy Gateway | ~1.3 GiB | same |
| platform: postgres 256 Mi, redis 32 Mi, kafka 768 Mi (heap 512 m), localstack 384 Mi; mongo 256 Mi from D3 | ~1.45 GiB, ~1.7 with mongo | same |
| services: backend ~192 Mi first; then frontend ~192 Mi, order/notification ~384 Mi each, transcoder 512 Mi | ~0.2 GiB, ~1.7 with all five | transcoder up to 2 GiB on 2160p |
| one image build at a time, on Docker Desktop, outside minikube | 0 | ~1.5 GiB (Maven, Next) |
| dev LocalStack (kept running) | ~0.5 GiB | same |

That comes to about 5 GiB steady with all five services and about 8.5 GiB at peak, inside 10 GiB.
Jenkins itself runs on the Mac, outside the VM, and takes about 1 GiB of the Mac's other 6 GiB.

- minikube's `--memory=6g` is a ceiling, not a reservation.
- Don't run the dev compose datastores at the same time.
- Kafka UI, mongo-express and RedisInsight are not deployed. Use `port-forward` or `exec`.

### 6.5 Pipeline stages

The **service job** runs with:

- `disableConcurrentBuilds`.
- Timestamps.
- A 30-minute timeout.
- Keep the last 20 builds.
- Parameters: `BRANCH` (string, default `master`) and `FORCE_REBUILD` (boolean).

Its stages:

1. **Plan.** Compute the tag. Skip Test and Build if the tag is already on Docker Hub, unless
   `FORCE_REBUILD` is set. The deploy still runs, since a config change needs no new image.
2. **Test.** Build the Dockerfile's `test` target, and `helm lint` the chart with this service's
   values.
3. **Build & push.** Build the `runtime` target, labelled with the commit it came from, and push it
   with a throwaway `DOCKER_CONFIG`.
4. **Deploy & smoke.**
   1. Write the throwaway kubeconfig (§3.3).
   2. `helm upgrade --install … --rollback-on-failure --timeout 10m`. The backend's migration hook
      runs first.
   3. `helm test <service> --logs`. If it fails, `helm rollback <service>`.
   4. On any failure, print `kubectl describe` and the last 100 log lines.

The **platform job** skips Plan, Test and Build, and deploys `deploy/charts/platform` with
`values/platform.yaml`. From D3, `DEPLOY_ALL_SERVICES` then runs the five service jobs one after
another, forwarding `BRANCH`.

The Jenkinsfile's shape (written for real in D2):

```groovy
pipeline {
  agent any
  options {
    disableConcurrentBuilds()
    timestamps()
    timeout(time: 30, unit: 'MINUTES')
    buildDiscarder(logRotator(numToKeepStr: '20'))
  }
  parameters {
    string(name: 'BRANCH', defaultValue: 'master')
    booleanParam(name: 'FORCE_REBUILD', defaultValue: false)
  }
  environment {
    SERVICE     = "${env.JOB_BASE_NAME}"     // the job is named after the service's folder
    IMAGE       = "<dockerhub-user>/learnsphere-${env.JOB_BASE_NAME}"
    DOCKER_HOST = "unix://${env.HOME}/.docker/run/docker.sock"
    HELM_DRIVER = 'configmap'
  }
  stages {
    stage('Plan') {
      steps {
        script {
          env.TAG = sh(script: 'git rev-parse "HEAD:$SERVICE"', returnStdout: true).trim()
          if (params.FORCE_REBUILD) { env.TAG = "${env.TAG}-f${env.BUILD_NUMBER}" }
          def onHub = sh(script: 'docker manifest inspect "$IMAGE:$TAG" > /dev/null 2>&1', returnStatus: true) == 0
          env.BUILD_IMAGE = (params.FORCE_REBUILD || !onHub) ? 'true' : 'false'
        }
      }
    }
    stage('Test') {
      when { environment name: 'BUILD_IMAGE', value: 'true' }
      steps {
        sh 'docker build --target test "$SERVICE/"'
        sh 'helm lint deploy/charts/service -f "deploy/local/values/$SERVICE.yaml" --set image.tag="$TAG"'
      }
    }
    stage('Build & push') {
      when { environment name: 'BUILD_IMAGE', value: 'true' }
      steps {
        sh 'docker build --target runtime --label org.opencontainers.image.revision="$GIT_COMMIT" -t "$IMAGE:$TAG" "$SERVICE/"'
        withCredentials([usernamePassword(credentialsId: 'dockerhub', usernameVariable: 'DH_USER', passwordVariable: 'DH_TOKEN')]) {
          sh '''
            export DOCKER_CONFIG="$(mktemp -d)"; trap 'rm -rf "$DOCKER_CONFIG"' EXIT
            echo "$DH_TOKEN" | docker login -u "$DH_USER" --password-stdin
            docker push "$IMAGE:$TAG"
          '''
        }
      }
    }
    stage('Deploy & smoke') {
      steps {
        withCredentials([string(credentialsId: 'minikube-deployer-token', variable: 'KUBE_TOKEN')]) {
          sh '''
            export KUBECONFIG="$(mktemp)"; trap 'rm -f "$KUBECONFIG"' EXIT
            kubectl config set-cluster minikube --embed-certs \
              --server="https://$(docker port minikube 8443/tcp | head -1)" \
              --certificate-authority="$HOME/.minikube/ca.crt"
            kubectl config set-credentials jenkins-deployer --token="$KUBE_TOKEN"
            kubectl config set-context deploy --cluster=minikube --user=jenkins-deployer --namespace=learnsphere
            kubectl config use-context deploy
            helm upgrade --install "$SERVICE" deploy/charts/service -n learnsphere \
              -f "deploy/local/values/$SERVICE.yaml" --set image.tag="$TAG" \
              --rollback-on-failure --timeout 10m
            helm test "$SERVICE" -n learnsphere --logs || { helm rollback "$SERVICE" -n learnsphere; exit 1; }
          '''
        }
      }
    }
  }
}
```

**Probes:**

- backend: `/api/v1/health`.
- transcoder: `/health`.
- Spring services: Actuator liveness/readiness, plus a startup probe for JVM boot.
- frontend: TCP 3000. Its pages call the backend, so an HTTP probe would tie it to the backend's
  health.

### 6.6 Chart values: the contract between the chart and each service

| Key | Default | Meaning |
| --- | --- | --- |
| `image.repository` | required | `<user>/learnsphere-<service>` |
| `image.tag` | required | the tree hash; Jenkins passes `--set image.tag=` |
| `port` | required | container and Service port |
| `config` | `{}` | non-secret env, rendered into a ConfigMap; a change rolls the pod |
| `secretName` | `""` | an existing Secret, loaded with `envFrom` |
| `secretFiles` | `[]` | Secrets mounted as files (notification-service's Firebase key) |
| `probes.httpPath` / `probes.tcpPort` | — | readiness and liveness: an HTTP path, or a TCP port (frontend) |
| `probes.startupSeconds` | `30` | how long a slow start may take; the JVM services use `120` |
| `route.pathPrefixes` | `[]` | this service's allow-list (§6.3); empty means no HTTPRoute |
| `route.hostname` | `learnsphere.localhost` | `learnsphere.<domain>` on AWS |
| `migration.enabled` / `migration.command` | `false` / — | the `pre-install,pre-upgrade` hook Job (backend) |
| `smoke.path` | `""` | what `helm test` requests; empty means no test pod |
| `resources` | per service | requests, and the memory limit |
| `extraVolumes` | `[]` | e.g. the transcoder's 10 GiB scratch volume |
| `imagePullSecrets` | `[dockerhub-pull]` | `[]` on AWS, where nodes pull from ECR with their IAM role |
| `serviceAccount.name` | `""` | on AWS, the Pod Identity account for backend and transcoder |

The backend's first values file sets, among others: `NODE_ENV=production`, `PORT=5000`,
`CLIENT_URL=http://learnsphere.localhost`, `TRUST_PROXY=1`, `LOCAL_STACK_DATA_SOURCE=true`,
`LOCALSTACK_ENDPOINT=http://localstack:4566`, `S3_PUBLIC_ENDPOINT=http://storage.learnsphere.localhost`,
`KAFKA_BROKERS=kafka:9092`, `secretName: backend-secrets`, `migration.enabled: true` and
`smoke.path: /api/v1/health`.

---

## 7. Command summary

Every command is in §5, in the order you run it. Makefile wrappers (`make k8s-up` and friends)
come in D4, once the commands have settled.

---

## 8. Phases

Each phase leaves everything working and is verified before the next one starts. The backend goes
end to end first; each later service repeats its path.

**D0 — The backend image.**

- Build: `backend/Dockerfile`, `backend/.dockerignore`, `backend/tsconfig.build.json`, the four
  backend changes in §4, and `.local/` added to `.gitignore`.
- *Verify:*
  - `docker build --target test backend/` passes; `--target runtime` builds on arm64.
  - The container starts against the dev datastores (with `host.docker.internal` in place of
    `localhost`) and answers `/api/v1/health`.
  - `make start` behaves exactly as before.

**D1 — The backend on minikube, by hand.**

- Build: `versions.env`, `deploy/local/cluster/`, `deploy/charts/platform` (postgres, redis,
  kafka, localstack, the Gateway, the storage route), `deploy/charts/service`,
  `values/platform.yaml`, `values/backend.yaml` and `seed-secrets.sh`.
- *Verify:* §5.2–§5.6 as written.
  - Health through the gateway; the migration hook ran.
  - Register → OTP from Kafka → verify → log in, with curl.
  - The broken-tag deploy is rolled back by Helm, and the backend answers throughout.
  - A redeploy under a curl loop drops no requests.

**D2 — The backend through Jenkins.**

- Build: `deploy/local/Jenkinsfile`, replacing the old one. You create the job and the credentials
  (§5.7).
- *Verify:*
  - `BRANCH=master` deploys the backend end to end.
  - A second run with no change skips the build and still deploys.
  - A red test stops before any image exists.
  - `FORCE_REBUILD` rebuilds under a new tag.
  - Credentials are masked in the log.
  - A failed smoke test rolls back.

**D3 — The other four services, one at a time.** Each slice is a Dockerfile, a values file, a
Jenkins job and the flow it unlocks:

- **D3a frontend**, with its two app changes and `frontend-build-env`: the site loads at
  `http://learnsphere.localhost`.
- **D3b notification-service**, with mongo switched on in the platform: the OTP arrives by real
  email.
- **D3c video-transcoder**: upload → transcode → play.
- **D3d order-service**: mock purchase → enrolment → receipt.

**D4 — Hardening.** Later, and each item is independent.

- Jenkins Configuration-as-Code and Job DSL, so the jobs and credentials are rebuilt with no
  clicks.
- Makefile wrappers for §5.
- JUnit reports.
- A Trivy image scan.
- Readiness gated on each service's own datastores.
- TLS with mkcert.
- Runtime frontend config, so one image can be promoted across environments. AWS needs this
  first (A0).
- Per-service database roles.
- NetworkPolicies per service.
- Blocking `/processed` at the edge.
- KEDA scaling of the transcoder and notification-service on Kafka lag.
- Testcontainers tests in CI.
- Metrics (order-service §12.6.1).

**Deferred:**

- Argo CD and External Secrets on the *local* cluster. Both arrive on AWS in A2.
- GitHub webhooks or scheduled polling into Jenkins (triggers are manual, through `BRANCH`).

Once this plan is agreed, several other documents get updated to match:

- `ARCHITECTURE.md` §5.2, §8 and §9.
- `todo.md` P5.
- The root `CLAUDE.md` and `README.md`.
- The diagram sources `docs/diagrams/09`, `12`, `13` and `14` are written with this revision;
  they still need pasting into Eraser and exporting over the PNGs.

---

## 9. AWS — EKS, ECR and the rest (after local)

> **Direction, not yet a design.** Before A0 starts, this section gets its own HLD → LLD round,
> like every substantial change in this repo.
>
> **Step-by-step walkthrough:** [`../aws/README.md`](../aws/README.md) (proposed, 11 Dec 2026).

![LearnSphere on AWS — Jenkins, ECR, Argo CD, and EKS](../aws/images/aws-eks-architecture.png)

Local proves the services, images, chart and pipeline, and AWS reuses all of it. Four things
change:

- each service gets a values file in `deploy/aws/values/`, for the same chart;
- the registry;
- where the datastores live;
- how a deploy reaches the cluster.

### 9.1 Local → AWS

| Concern | Local (minikube) | AWS, A2 | AWS, A3 |
| --- | --- | --- | --- |
| Registry | Docker Hub | **ECR** (images and the chart) | ECR |
| Cluster | minikube, arm64 | **EKS**, managed node group on Graviton (arm64) | same |
| Edge | Envoy Gateway + `minikube tunnel` | same Envoy Gateway + HTTPRoutes behind an **NLB**, **ACM** TLS, **Route 53** | same |
| Postgres | StatefulSet | StatefulSet on EBS | **RDS for PostgreSQL** |
| Redis | StatefulSet | StatefulSet on EBS | **ElastiCache** |
| Kafka | StatefulSet | StatefulSet on EBS | **MSK** |
| Mongo | StatefulSet | StatefulSet on EBS | **MongoDB Atlas on AWS** or **DocumentDB** |
| Object storage | LocalStack | **S3** (`LOCAL_STACK_DATA_SOURCE=false`) | S3 + **CloudFront** for HLS |
| Secrets | `seed-secrets.sh` | **Secrets Manager** → External Secrets Operator, same Secret names | same |
| AWS credentials | `test`/`test` for LocalStack | **EKS Pod Identity** roles, no keys | same |
| Deploy | Jenkins → `helm upgrade` | Jenkins → ECR; **Argo CD** renders the chart and syncs | same |
| Infrastructure | §5.2 by hand | **Terraform** | Terraform |

### 9.2 Proposed decisions

**Terraform for all AWS infrastructure**, in `deploy/aws/terraform/`.

- It uses the community `terraform-aws-modules` for the VPC and EKS.
- State lives in S3 with native locking.
- Nothing is clicked in the console beyond account setup.
- `terraform destroy` removes everything.

**EKS with a managed node group of Graviton instances across 2 AZs.**

- The images are already arm64, so they run unchanged.
- Start with 2 × `t4g.large`; use `m7g.large` if transcoding exhausts the burst credits.
- Stay on a Kubernetes version in standard support. Extended support raises the control plane
  from $0.10 to $0.60 an hour.

**ECR: one repository per service** (`learnsphere/<service>`), plus one for the chart.

- Tags are immutable, which matches how we tag anyway.
- Images are scanned on push, and a lifecycle rule keeps the last 30.
- Jenkins builds once and pushes the same image to Docker Hub (local) and ECR (AWS).
- The chart is published with its own version, and each service's Argo CD Application pins one.
  A template change then rolls out one service at a time, never all five at once.

**Edge: the same Envoy Gateway and HTTPRoutes as local**, exposed through an NLB created by the
AWS Load Balancer Controller.

- TLS uses an ACM certificate; the origin is `https://learnsphere.<domain>`.
- The routes don't change. Only the Gateway's listener and Service annotations do.
- This also removes local's Chrome-only `Secure`-cookie caveat.

**EKS Pod Identity for AWS access.**

- The backend and transcoder each get an IAM role limited to their buckets, using the
  permissions in `ARCHITECTURE.md` §8.1.
- No Secret contains AWS keys. The code already falls back to the SDK default chain when
  `AWS_ACCESS_KEY_ID` is unset.

**Secrets Manager + External Secrets Operator.**
ESO writes the same Secret names (`backend-secrets` …) the chart already reads, so the values
files don't change for secrets. EKS also envelope-encrypts Secrets at rest.

**Real S3 buckets**: `learnsphere-<env>-raw-video`, `-processed-video` and `-course-assets`.

- Public access is blocked, and the raw bucket has CORS (`ARCHITECTURE.md` §8.1).
- `S3_PUBLIC_ENDPOINT` is left unset; it exists only for LocalStack.

**Datastores move to managed services in two steps.**

- **A2** runs the same StatefulSets on EBS, so the first AWS deploy changes as little as possible.
- **A3** moves them one at a time. Each move is a config and Secret change, because services only
  know URLs.

**Delivery: Jenkins pushes to ECR, and Argo CD inside EKS deploys.**

1. Jenkins's only AWS permission is pushing to `learnsphere/*` in ECR.
2. After the push it commits the new tag to `master`, in that service's
   `deploy/aws/values/<service>.yaml` only (`../aws/README.md` §7.3).
3. Argo CD renders the chart with that values file and syncs that one service.

Cluster credentials never leave AWS, and git records what is running. Jenkins holds two new
credentials:

- an ECR-push-only access key;
- a GitHub fine-grained token with *contents: write* on this repo only, separate from the
  read-only `github-pat` used locally.

If Jenkins later moves onto AWS, the access key becomes an instance role.

**The frontend's config moves to runtime (prerequisite).**
Today the public origin is baked in at build time, so one image cannot serve both
`learnsphere.localhost` and the AWS domain. A0 serves those values from the root layout at
request time, the same way the UI config already is. Then one image is promoted from local to
AWS.

### 9.3 Cost

These are rough on-demand prices. Check the AWS Pricing Calculator for your region.

| Item | ~Per month if always on |
| --- | --- |
| EKS control plane | $73 ($0.10/hour) |
| 2 × Graviton nodes (`t4g.large`) | $100 |
| One NAT gateway | $35–45 + data |
| Load balancer | $20 |
| A3: RDS + ElastiCache, smallest sizes | $25–35 |
| A3: MSK, 2 small brokers | $70 |
| A3: DocumentDB smallest / Atlas | $60 / free to low |
| S3, ECR, Secrets Manager, Route 53 | a few dollars, plus a domain (~$10–15/year) |

Always on, that is roughly **$230/month at A2 and $400/month after A3**.

**Recommendation until there are users:** bring the environment up with Terraform when you need
it and destroy it afterwards. The base costs about $0.30 an hour (EKS + nodes + NAT + load
balancer), and A0 sets a budget alarm.

### 9.4 Phases

**A0 — Groundwork.**

- Build:
  - AWS account basics: an IAM Identity Center user with MFA, and no use of the root account.
  - A budget alarm.
  - The Terraform state bucket.
  - A domain in Route 53.
  - Runtime frontend config.
- *Verify:* `terraform plan` runs clean, and the frontend image serves both origins with only env
  changes.

**A1 — ECR.**

- Build: the repositories (Terraform); Jenkins pushes every image to Docker Hub and to ECR, and the
  chart to ECR.
- *Verify:* the same digest appears in both registries, and scan results are visible.

**A2 — EKS, with the datastores on EBS.**

- Build:
  - The VPC, EKS and the Graviton nodes.
  - The AWS Load Balancer Controller.
  - Envoy Gateway with the NLB, ACM and Route 53.
  - External Secrets with Secrets Manager.
  - The Pod Identity roles and the real S3 buckets.
  - The datastores on EBS.
  - Argo CD.
- *Verify:*
  - The full flow passes on `https://learnsphere.<domain>`.
  - A push rolls exactly one service via Argo CD.
  - `terraform destroy` leaves nothing billable.

**A3 — Managed data, one store per step.**

- Build, in this order: RDS → ElastiCache → MSK → Atlas or DocumentDB.
- *Verify after each step:* the flow still passes, and the StatefulSet that store replaced is
  removed.

**A4 — Production hardening.**

- CloudFront for HLS (transcoder Phase 4).
- Multi-AZ RDS and backups.
- HPA/KEDA and Karpenter.
- WAF.
- Metrics and alarms.
- SES for email.

---

## 10. Decisions

### Decided on 11 Dec 2026

- **Jenkins on this Mac, from Homebrew** (§2.3), not GitHub Actions.
- **Helm**: one chart for the five services, one release per service (§3.2).
- **Docker Desktop at 10 GiB.**
- **Backend first**; the other four follow one at a time (§8).
- **You run every command**; this document carries the walkthrough (§5).
- **App secrets stay out of Jenkins** (§3.4), as your secrets diagram already shows.
- **Ports 5000 and 7000** everywhere (answered on 29 Nov 2026, `ARCHITECTURE.md` §9).

### Needed before D1

1. **Docker Hub username, and public or private repos.** I recommend public, five repos, since the
   code is already public. A free account has limited private repos; going private would mean one
   repo with service-prefixed tags.
2. **Origin.** I recommend `http://learnsphere.localhost` via `minikube tunnel`, which asks for
   your password once. The alternative is `kubectl port-forward` on `:8088`, with no password.
3. **The three old files in `deploy/local/`.** D2 replaces the `Jenkinsfile` in place (git history
   keeps the old one). The old `Dockerfile` is a Jenkins image for the dropped Compose plan, and
   `lms-deployment.yaml` is the manifest B-006 describes. Delete both in D1, which closes B-006, or
   keep them under `deploy/local/archive/`?
4. **The order of D3.** I recommend frontend → notification-service → video-transcoder →
   order-service, because each one unlocks the next flow in the browser.

### Before AWS (not needed yet)

5. **Region.** I recommend `ap-south-1` (Mumbai): it is close to your users, and Razorpay and INR
   pricing point there. `us-east-1` is cheaper, and new services launch there first.
6. **A domain for HTTPS**, e.g. `learnsphere.<domain>`, hosted in Route 53.
7. **Always on, or up per session.** I recommend up per session until there are users (§9.3).
8. **Mongo on AWS.** I recommend MongoDB Atlas on AWS, in the same region. notification-service
   is built against MongoDB 7, and DocumentDB implements only a subset of the MongoDB API; Atlas
   is also free to cheap at this size. DocumentDB is the choice if everything must be an AWS
   service.
9. **Delivery on AWS.** I recommend Jenkins → ECR with Argo CD deploying (§9.2). The
   alternatives are Jenkins running `helm` against EKS, which puts cloud cluster credentials on a
   laptop, or GitHub Actions with keyless OIDC.
