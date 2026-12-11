# Deploy — LearnSphere on AWS (walkthrough)

> **Status: proposed, under review (11 Dec 2026). Nothing on AWS is built yet.**
>
> - This is the step-by-step version of [`../local/README.md` §9](../local/README.md#9-aws--eks-ecr-and-the-rest-after-local).
>   Where the two disagree, settle it here and fix §9.
> - Each step names the phase that delivers it (A0–A4). Commands that need a file that does not
>   exist yet are marked **(lands in Ax)**.
> - **Prerequisite:** local phases D0–D3 (`../local/README.md` §8). AWS reuses their Dockerfiles,
>   image tags and the Helm chart; it does not rebuild them.
> - **Layout:** everything AWS-only lives in `deploy/aws/` (`terraform/`, `values/`, `argocd/`,
>   `Jenkinsfile`). The services use the shared chart in `deploy/charts/`; each AWS values file
>   holds only what differs on AWS.

**What this covers:** taking the five services (frontend, backend, video-transcoder, order-service,
notification-service) from images on a laptop to `https://learnsphere.<domain>` on AWS, then
deploying one service at a time.

**What it does not cover:** multi-region, a staging/production split (one environment, `prod`,
until there are users), and the course-service split (P2, undesigned).

---

## 1. The picture

![LearnSphere on AWS — Jenkins, ECR, Argo CD, and EKS](images/aws-eks-architecture.png)

```text
 git push <branch> ──▶ GitHub
                        │ manual Build with Parameters (BRANCH, default master)
                        ▼
  Jenkins on the Mac (Homebrew, 127.0.0.1:8090) · one job per service
     test → build arm64 image → push ──────────────▶ ECR  learnsphere/<service>:<tree-hash>
     commit image.tag to master, deploy/aws/values/<svc>.yaml only ──▶ GitHub
                                                              │ Argo CD: one Application per service
 ┌─ AWS ap-south-1 ─ VPC, 2 AZs ─────────────────────────────▼───────────────────┐
 │  Route 53 ─▶ NLB (ACM TLS) ─▶ Envoy Gateway ─▶ HTTPRoutes, one per service    │
 │                                                                                │
 │  EKS (Graviton t4g.large × 2) · namespace learnsphere                          │
 │    frontend :3000  backend :5000  video-transcoder :7000                       │
 │    order-service :8086  notification-service :8085                             │
 │    Argo CD · External Secrets ◀── Secrets Manager                              │
 │    Pod Identity ─▶ IAM roles ─▶ S3 raw / processed / course-assets             │
 │                                                                                │
 │  Stage 1: postgres · redis · kafka · mongo as StatefulSets on EBS              │
 │  Stage 2: RDS · ElastiCache · MSK · MongoDB Atlas (same region)                │
 └────────────────────────────────────────────────────────────────────────────────┘
```

Four rules hold the design together:

1. **Each service is deployed separately.** One Jenkins job, one ECR repository, one Argo CD
   Application and one Secret per service. Deploying or rolling back one never rebuilds or
   restarts another (§7).
2. **Jenkins never touches the cluster.** Its only AWS permission is pushing to ECR. Argo CD,
   inside EKS, pulls the change from git. No cluster credentials on a laptop.
3. **No AWS keys in any pod.** The backend and the transcoder get IAM roles through EKS Pod
   Identity; the SDKs fall back to the default credential chain when `AWS_ACCESS_KEY_ID` is unset.
4. **Everything AWS-side is Terraform** in `deploy/aws/terraform/`. `terraform destroy` removes
   everything billable.

---

## 2. Prerequisites (once)

| # | What | How |
| --- | --- | --- |
| 1 | AWS account, root user locked away | Root: MFA on, no access keys. Never used again after step 2 |
| 2 | An admin identity for you | IAM Identity Center → user with MFA → `AdministratorAccess` permission set |
| 3 | A budget alarm | Billing → Budgets → monthly cost budget, e.g. $50, email at 80% and 100% |
| 4 | CLIs on the Mac | `brew install awscli terraform kubectl` (kubectl is already installed) |
| 5 | CLI login | `aws configure sso` → profile `learnsphere`; then `export AWS_PROFILE=learnsphere` |
| 6 | A domain | Register or transfer one into Route 53, or delegate a subdomain to it |
| 7 | Jenkins | §3 |

Check: `aws sts get-caller-identity` prints your account id and SSO role.

**Decisions still open (`../local/README.md` §10, items 5–9):** region, domain, always on or up per
session, Atlas or DocumentDB, delivery model. This walkthrough assumes the recommendations:
`ap-south-1`, `learnsphere.<domain>`, up per session, Atlas, Jenkins → ECR → Argo CD.

---

## 3. Jenkins on the Mac (Homebrew)

Jenkins runs natively under `launchd`, not in Docker. It builds images on the host's Docker
Desktop, so there is no privileged Docker-in-Docker container, and it needs about 1 GiB less
memory than the first plan's Docker Compose setup. The local pipeline's design is
`../local/README.md` §3.3, and its setup steps are §5.7 there.

### 3.1 Install and start

```bash
brew install jenkins-lts            # pulls openjdk@21
# 8080 is Kafka UI in docker-compose.yml, so Jenkins listens on 8090
sed -i '' 's/--httpPort=8080/--httpPort=8090/' ~/Library/LaunchAgents/sh.brew.jenkins-lts.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/sh.brew.jenkins-lts.plist
```

> `brew services start|restart jenkins-lts` rewrites the plist back to port 8080. Use `launchctl`
> to manage it, or repeat the `sed` line after any `brew services` call or `brew upgrade`.
> (Don't use `plutil -replace ProgramArguments.N`: on an array it inserts, leaving both ports.)

| Task | Command |
| --- | --- |
| Stop | `launchctl bootout gui/$(id -u)/sh.brew.jenkins-lts` |
| Start | `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/sh.brew.jenkins-lts.plist` |
| Restart | `launchctl kickstart -k gui/$(id -u)/sh.brew.jenkins-lts` |
| Is it running? | `launchctl print gui/$(id -u)/sh.brew.jenkins-lts \| grep state` |
| Home (jobs, credentials, history) | `~/.jenkins` |

### 3.2 First login

1. Open `http://localhost:8090`.
2. First run only: paste the unlock password from `cat ~/.jenkins/secrets/initialAdminPassword`.
   If `~/.jenkins` already holds a configured install, Jenkins goes straight to the login page.
3. **Install suggested plugins.** Add *Pipeline: AWS Steps* for A1. *Configuration as Code* and
   *Job DSL* arrive with local D4.
4. Create your admin user. It stays bound to `127.0.0.1`, so nothing outside the Mac can reach it.

### 3.3 Make the host tools visible to Jenkins

`launchd` starts Jenkins with a minimal `PATH`, so `docker`, `aws` and `git` from Homebrew are not
found. Fix it once: **Manage Jenkins → System → Global properties → Environment variables**:

| Name | Value |
| --- | --- |
| `PATH+EXTRA` | `/opt/homebrew/bin:/usr/local/bin:/Users/<you>/.docker/bin` (where `which docker` says Docker Desktop's CLI lives) |

Check with a throwaway pipeline: `sh 'docker version && aws --version && git --version'`.

### 3.4 Credentials Jenkins holds (and nothing else)

| ID | Kind | Scope |
| --- | --- | --- |
| `ecr-push` | AWS access key | IAM user `jenkins-ecr-push`, policy: `ecr:GetAuthorizationToken` + push to `learnsphere/*` only. Created by Terraform in A1 |
| `github-deploy` | Secret text | GitHub fine-grained token, this repo only, *contents: write*, so Jenkins can commit the new tag to `master` (§7.3). If `master` requires pull requests, this token needs a bypass |
| `github-pat`, `dockerhub`, `minikube-deployer-token` | — | the local pipeline's, unchanged (`../local/README.md` §3.4) |

App secrets (JWT keys, SMTP, Razorpay…) **never** go into Jenkins. They live in Secrets Manager
(§6.4).

---

## 4. Terraform foundations (A0)

### 4.1 State bucket, once by hand

Terraform's own state needs a home before Terraform can create anything:

```bash
export AWS_REGION=ap-south-1
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
aws s3api create-bucket --bucket learnsphere-tfstate-$ACCOUNT \
  --create-bucket-configuration LocationConstraint=$AWS_REGION
aws s3api put-bucket-versioning --bucket learnsphere-tfstate-$ACCOUNT \
  --versioning-configuration Status=Enabled
aws s3api put-public-access-block --bucket learnsphere-tfstate-$ACCOUNT \
  --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
```

State locking uses the S3 backend's native lock file (`use_lockfile = true`), so there is no
DynamoDB table.

### 4.2 Layout (lands in A0–A2)

Separate stacks, so the parts you destroy every evening are not the parts you keep:

```text
deploy/aws/terraform/
├── persistent/     # kept: ECR repos, Route 53 zone, ACM cert, S3 buckets, Secrets Manager entries,
│                   #       IAM user for Jenkins. Cheap or free when idle.
├── cluster/        # destroyed between sessions: VPC, NAT, EKS, node group, add-ons, Pod Identity
│                   #       roles, load balancer
└── modules/        # thin wrappers around terraform-aws-modules/{vpc,eks}
```

Each stack: `terraform -chdir=deploy/aws/terraform/<stack> init && terraform -chdir=… apply`.

### 4.3 Runtime frontend config (A0, app change)

Today `NEXT_PUBLIC_*` values are baked in at `next build`, so an image built for
`learnsphere.localhost` cannot serve the AWS domain. A0 serves them from the root layout at
request time, like the UI config already is. On AWS every service sits behind one origin, so the
API, transcoder, order and notification URLs become same-origin paths.

**Verify A0:** `terraform plan` is clean for `persistent/`; one frontend image serves both origins
with only env changes.

---

## 5. Registry (A1)

```bash
terraform -chdir=deploy/aws/terraform/persistent apply    # (lands in A1)
```

Creates `learnsphere/frontend`, `/backend`, `/video-transcoder`, `/order-service`,
`/notification-service`, plus `learnsphere/charts/service` for the Helm chart: immutable tags,
scan on push, keep the last 30.

A second Jenkinsfile, `deploy/aws/Jenkinsfile`, pushes each image to ECR next to Docker Hub:

```bash
aws ecr get-login-password --region $AWS_REGION \
  | docker login --username AWS --password-stdin $ACCOUNT.dkr.ecr.$AWS_REGION.amazonaws.com
docker buildx build --platform linux/arm64 --target runtime \
  -t $ACCOUNT.dkr.ecr.$AWS_REGION.amazonaws.com/learnsphere/backend:$TAG --push backend/
```

`$TAG` is `git rev-parse HEAD:backend`, the same tag as locally.

**The chart is published too**, with its own version, whenever `deploy/charts/service/` changes:

```bash
aws ecr get-login-password --region $AWS_REGION \
  | helm registry login --username AWS --password-stdin $ACCOUNT.dkr.ecr.$AWS_REGION.amazonaws.com
helm package deploy/charts/service --version "$CHART_VERSION"
helm push "service-$CHART_VERSION.tgz" oci://$ACCOUNT.dkr.ecr.$AWS_REGION.amazonaws.com/learnsphere/charts
```

Each service's Argo CD Application pins a chart version (§6.7). A template change therefore
reaches a service only when that service moves to the new version, one service at a time. Locally
there is no pinning: each job uses the chart from the branch it builds.

**Verify A1:** the same image digest is in Docker Hub and ECR; the scan result is visible in the
ECR console.

---

## 6. The cluster, stage 1 (A2)

### 6.1 Bring it up

```bash
terraform -chdir=deploy/aws/terraform/cluster apply       # ~15–20 min, (lands in A2)
aws eks update-kubeconfig --name learnsphere --region $AWS_REGION
kubectl get nodes                                     # 2 × t4g.large, Ready, arm64
```

What `cluster/` creates:

| Piece | Choice |
| --- | --- |
| VPC | 2 AZs, public + private subnets, **one** NAT gateway (cost; one per AZ in A4) |
| EKS | Version in standard support, private nodes, public API endpoint restricted to your IP |
| Nodes | Managed node group, `t4g.large` × 2 (Graviton). `m7g.large` if transcodes exhaust burst credits |
| Add-ons | VPC CNI, CoreDNS, kube-proxy, EBS CSI driver, **Pod Identity agent** |
| Helm releases, via Terraform | AWS Load Balancer Controller, Envoy Gateway, External Secrets Operator, Argo CD |

### 6.2 S3 buckets (in `persistent/`)

| Bucket | Used by | Settings |
| --- | --- | --- |
| `learnsphere-prod-raw-video` | backend presigns, transcoder reads | Block public access; CORS `PUT/GET/HEAD` from `https://learnsphere.<domain>`, headers `*`, expose `ETag`; expire originals after 30 days; abort multipart after 1 day |
| `learnsphere-prod-processed-video` | transcoder writes HLS and serves it | Block public access. CloudFront in front of it in A4 |
| `learnsphere-prod-course-assets` | backend (thumbnails) | Block public access |

The backend creates buckets and CORS only on LocalStack, so on AWS Terraform must own them.

### 6.3 IAM through Pod Identity

| ServiceAccount | Role permissions (`ARCHITECTURE.md` §8.1) |
| --- | --- |
| `backend` | `s3:PutObject`, `GetObject`, `DeleteObject`, `ListBucket` on raw; the same on course-assets |
| `video-transcoder` | `s3:GetObject` on raw; `s3:PutObject`, `GetObject` on processed |
| `external-secrets` | `secretsmanager:GetSecretValue` on `learnsphere/prod/*` |
| others | none |

### 6.4 Secrets Manager → Kubernetes Secrets

One Secrets Manager entry per service, `learnsphere/prod/<service>`, a JSON map. External
Secrets writes each one under the **same Kubernetes Secret name the local Deployments already
read** (`../local/README.md` §3.4), so the manifests do not change between minikube and EKS:

| Secrets Manager entry | Kubernetes Secret |
| --- | --- |
| `learnsphere/prod/backend` | `backend-secrets` |
| `learnsphere/prod/video-transcoder` | `transcoder-secrets` |
| `learnsphere/prod/order-service` | `order-secrets` |
| `learnsphere/prod/notification-service` | `notification-secrets` |
| `learnsphere/prod/platform` (stage 1 only) | `postgres-credentials`, `redis-credentials`, `mongo-credentials`; each goes when A3 replaces its store |

There is no `dockerhub-pull` Secret on EKS: the nodes pull from ECR with their node IAM role.

Create or rotate a value:

```bash
aws secretsmanager put-secret-value --secret-id learnsphere/prod/backend \
  --secret-string file://.local/aws/backend.json        # .local/ is git-excluded
```

| Service | Secret keys | Non-secret config (`config:` in `deploy/aws/values/<service>.yaml`, in git) |
| --- | --- | --- |
| backend | `DATABASE_URL`, `REDIS_URI`, `JWT_SECRET`, `BCRYPT_PEPPER`, `ACCESS_TOKEN_SECRET`, `REFRESH_TOKEN_SECRET`, `INTERNAL_API_KEY`, `TRANCODER_API_KEY` | `NODE_ENV=production`, `PORT=5000`, `CLIENT_URL`, `LOCAL_STACK_DATA_SOURCE=false`, `AWS_REGION`, `S3_*_BUCKET`, `S3_CORS_ALLOWED_ORIGINS`, `KAFKA_BROKERS`, `KAFKA_CLIENT_ID`, `KAFKA_TOPIC_NOTIFICATIONS`, `TENANT_ID`, `RATE_LIMIT_MAX` |
| video-transcoder | `TRANCODER_API_KEY` | `NODE_ENV=production`, `PORT=7000`, `KAFKA_*`, `LOCAL_STACK_DATA_SOURCE=false`, `AWS_REGION`, `S3_RAW_VIDEO_BUCKET`, `S3_PROCESSED_VIDEO_BUCKET`, `BACKEND_API_URL=http://backend:5000`, `CORS_ALLOW_ORIGIN` |
| order-service | `SPRING_DATASOURCE_PASSWORD`, `ACCESS_TOKEN_SECRET`, `INTERNAL_API_KEY`, `REDIS_PASSWORD`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET`, `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET` | `PORT=8086`, `SPRING_DATASOURCE_URL`, `SPRING_DATASOURCE_USERNAME`, `CATALOGUE_BASE_URL=http://backend:5000`, `KAFKA_BROKERS`, `REDIS_HOST`, `REDIS_PORT`, `RAZORPAY_ENABLED`, `RAZORPAY_KEY_ID`, `STRIPE_*_URL`, `CORS_ALLOWED_ORIGINS`, **`MOCK_PAYMENTS_ENABLED=false`** |
| notification-service | `MONGODB_URI`, `ACCESS_TOKEN_SECRET`, `INTERNAL_API_KEY`, `REDIS_PASSWORD`, `SMTP_PASSWORD`, `FIREBASE_CREDENTIALS`, `TWILIO_AUTH_TOKEN` | `PORT=8085`, `APP_BASE_URL`, `KAFKA_BROKERS`, `KAFKA_GROUP_ID`, `REDIS_HOST`, `REDIS_PORT`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER_EMAIL`, `TWILIO_ACCOUNT_SID`, `TWILIO_FROM`, `PUSH_ENABLED`, `SMS_ENABLED`, `SEED_TEMPLATES` |
| frontend | none (Firebase web keys are public by design) | the runtime config from §4.3 |

**Leave these unset on AWS:** `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `LOCALSTACK_ENDPOINT`,
`S3_ENDPOINT`, `S3_FORCE_PATH_STYLE`, `S3_PUBLIC_ENDPOINT`. The local `backend-secrets` and
`transcoder-secrets` carry the LocalStack `test`/`test` keys; their AWS entries must not.

> **Two values that must never leak into AWS**
>
> - `NODE_ENV` must be exactly `production`. `development` turns on the OTP bypass `526829` and
>   skips activation emails (`backend/utils/devMode.ts`).
> - `MOCK_PAYMENTS_ENABLED` must be `false`. The mock provider marks orders paid without money
>   (B-039).
>
> A smoke check in §7.4 asserts both.

### 6.5 Datastores, stage 1

The same StatefulSets as minikube, from the `platform` chart with `deploy/aws/values/platform.yaml`,
on `gp3` EBS volumes. They are reached by Service name (`postgres:5432`, `redis:6379`, `kafka:9092`,
`mongo:27017`), so stage 2 changes only URLs.

- **Postgres** holds schema `public` (backend, Prisma) and schema `orders` (order-service, Flyway)
  on one instance, one writer per schema (`DATABASE_DESIGN.md` §1).
- EBS volumes survive pod restarts but **not** `terraform destroy` of `cluster/`. Up-per-session
  means the stage-1 data is throwaway. If you need data across sessions, do A3's RDS first.

### 6.6 Edge: TLS and DNS

- ACM certificate for `learnsphere.<domain>`, validated through Route 53 (in `persistent/`).
- The Envoy Gateway's Service gets NLB annotations (internet-facing, TLS listener with the ACM
  ARN). The HTTPRoutes come from the same chart as locally; only `route.hostname` changes.
- Route 53 alias record `learnsphere.<domain>` → the NLB. external-dns can own this later.
- Keep `POST /api/v1/video-upload/:videoId/processed` **off** the public routes; the transcoder
  calls it in-cluster at `http://backend:5000`.

### 6.7 Argo CD

One Argo CD `Application` per service, plus `platform`, defined in `deploy/aws/argocd/`. Each has
two sources: the `service` chart from ECR at a pinned version, and that service's values file,
`deploy/aws/values/<service>.yaml` on `master`. Auto-sync with self-heal and prune.

- A commit that touches one values file syncs that service alone; the other Applications see no
  change.
- Argo CD renders the chart with `helm template` and applies the result. There are no Helm
  releases in the cluster, so `helm rollback` does not apply on AWS; rollback is a git revert
  (§7.3).
- The chart's migration hook (`pre-install,pre-upgrade`) runs as Argo CD's PreSync step.

```bash
kubectl -n argocd get applications                    # all Synced / Healthy
kubectl -n argocd port-forward svc/argocd-server 8443:443
# https://localhost:8443, user admin, password:
kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 -d
```

---

## 7. Deploying: each service on its own

Every service is deployed separately, on AWS as locally. There is no "deploy everything" on
AWS: the local `DEPLOY_ALL_SERVICES` switch stays local. A failed deploy stops at the service
that failed, and only that service rolls back.

### 7.1 What each service owns

| Service | Jenkins job → ECR repository | Secret | AWS role | Ready when | What a deploy also does |
| --- | --- | --- | --- | --- | --- |
| frontend | `frontend` → `learnsphere/frontend` | none | none | TCP `:3000`. Its pages call the backend, so an HTTP probe would tie it to the backend's health | nothing; config is read at runtime (§4.3) |
| backend | `backend` → `learnsphere/backend` | `backend-secrets` | S3 raw + course-assets | `GET /api/v1/health` | the chart's migration hook runs `prisma migrate deploy` first, as Argo CD's PreSync step. If it fails, the sync stops and the old pods keep serving |
| video-transcoder | `video-transcoder` → `learnsphere/video-transcoder` | `transcoder-secrets` | S3 raw → processed | `GET /health` | cuts off any encode in progress. Its Kafka offset was never committed, so the new pod gets the job again and restarts it, overwriting the same S3 keys (`video-transcoder/SYSTEM_DESIGN.md`) |
| order-service | `order-service` → `learnsphere/order-service` | `order-secrets` | none | Actuator readiness | Flyway migrates schema `orders` on start |
| notification-service | `notification-service` → `learnsphere/notification-service` | `notification-secrets` | none | Actuator readiness | seeds templates on start when `SEED_TEMPLATES` is on |
| *platform* (not a service) | `platform` | `*-credentials` | none | StatefulSets ready | the Gateway and the stage-1 datastores; rarely changes |

Each service's Argo CD Application watches only `deploy/aws/values/<service>.yaml` (§6.7).

### 7.2 First deploy, one service at a time

1. `terraform apply` both stacks (§5, §6.1) and fill the `learnsphere/prod/*` secrets (§6.4).
2. Run each job by itself with **Build with Parameters** (`BRANCH=master`). Wait until its Argo CD
   Application shows *Healthy* before starting the next:

   | # | Job | Why here |
   | --- | --- | --- |
   | 1 | `platform` | the Gateway and the datastores everything else connects to |
   | 2 | `backend` | migrates schema `public`; order-service reads its catalogue and the transcoder calls back into it |
   | 3 | `order-service` | creates schema `orders`; needs the backend's catalogue |
   | 4 | `notification-service` | consumes the `notifications` topic the others publish to |
   | 5 | `video-transcoder` | consumes `video.uploaded` from the backend and calls back `/processed` |
   | 6 | `frontend` | last, so the first page anyone sees has every API behind it |

3. Open `https://learnsphere.<domain>` and run §7.4.

### 7.3 Deploying one service, from any branch

```text
Jenkins job "backend" → Build with Parameters (BRANCH=feature-x; default master)
  1. check out feature-x → test → build arm64 → push ECR learnsphere/backend:<tree-hash>
  2. commit to master, changing only image.tag in deploy/aws/values/backend.yaml:
       deploy(backend): <tree-hash> from feature-x@<short-sha>
  3. Argo CD Application "backend" syncs: migration hook (PreSync) → RollingUpdate
     (maxUnavailable 0) → Healthy
  frontend, video-transcoder, order-service, notification-service: nothing happens
```

Each service picks its own branch. These rules keep that safe:

- **The tag commit always lands on `master`**, whichever branch was built. Argo CD watches only
  `master`, so `master` is the one record of what runs. `git log deploy/aws/values/<service>.yaml`
  lists every deploy of that service with the branch and commit it came from.
- **A deploy commit changes one line, in one service's values file.** If two jobs finish together,
  the second rebases and pushes again. They can't conflict, because they touch different files.
- **The image records its source.** Jenkins labels it with the branch and commit it was built from
  (`org.opencontainers.image.revision`, plus `learnsphere.branch`).
- **Trade-off, accepted:** a branch build runs in production before it is merged. Until then,
  that service's code on `master` is behind what is running. Merge the branch, or roll back.

| You want to | Do |
| --- | --- |
| Deploy one service | push your branch → Jenkins → that service's job → **Build with Parameters** (`BRANCH`, default `master`) |
| Roll back one service | `git revert` that service's last deploy commit on `master`; Argo CD rolls back that service only. (`kubectl rollout undo` is undone by self-heal) |
| Change a service's secret | `aws secretsmanager put-secret-value …`; ESO refreshes within its interval, then `kubectl -n learnsphere rollout restart deploy/<service>` |
| Change a service's non-secret config | edit `config:` in `deploy/aws/values/<service>.yaml` on `master`. That service rolls |
| See what is running | Argo CD UI, or `git log deploy/aws/values/<service>.yaml` |

### 7.4 Verify (the A2 gate)

1. `curl -fsS https://learnsphere.<domain>/api/v1/health`.
2. Sign up → the OTP arrives by real email (`526829` is rejected) → log in.
3. Create a course → upload a video → `READY` → it plays.
4. Buy it with Razorpay test mode → enrolment → receipt email. The mock provider is refused.
5. Deploy a one-line backend change from a branch: only the backend rolls, with no failed
   requests under a curl loop, and `git log` on its values file names the branch.
6. `terraform destroy` on `cluster/` leaves nothing billable except `persistent/` (Cost Explorer
   the next day).

---

## 8. Up per session (until there are users)

```bash
terraform -chdir=deploy/aws/terraform/cluster apply       # start of session, ~20 min
terraform -chdir=deploy/aws/terraform/cluster destroy     # end of session
```

The cluster stack costs about **$0.30/hour** (EKS + 2 nodes + NAT + NLB). `persistent/` is a few
dollars a month. Always on is about **$230/month** at stage 1 and **$400/month** at stage 2
(`../local/README.md` §9.3).

---

## 9. Stage 2: managed datastores (A3)

One store per step, in this order. Each step is a Terraform resource, a Secret change and the
removal of one StatefulSet. Services only know URLs.

| Step | Service | What changes | Watch out for |
| --- | --- | --- | --- |
| 1 | **RDS PostgreSQL 15** | backend `DATABASE_URL`, order-service `SPRING_DATASOURCE_*` | `?sslmode=require`; migrate data with `pg_dump` for both schemas; this one lives in `persistent/` so data survives sessions |
| 2 | **ElastiCache Redis 7** | backend `REDIS_URI`, Spring `REDIS_HOST/PORT/PASSWORD` | in-transit encryption means `rediss://` and TLS on the Spring clients |
| 3 | **MSK** | every `KAFKA_BROKERS` | MSK's IAM auth is not supported by kafkajs: use SASL/SCRAM + TLS (port 9096). It needs a small client-config change in the Node and Spring services. Create topics up front |
| 4 | **MongoDB Atlas on AWS** | notification-service `MONGODB_URI` | same region; VPC peering or PrivateLink rather than a public IP allow-list |

**Verify after each step:** the §7.4 flow passes, and the replaced StatefulSet and its volume are
deleted.

---

## 10. Production hardening (A4)

Independent items, in rough priority order:

- **CloudFront for HLS**, with Origin Access Control on the processed bucket and signed cookies.
  This removes the transcoder as the bandwidth bottleneck (`ARCHITECTURE.md` §6.2).
- Multi-AZ RDS, automated backups, one NAT per AZ.
- HPA on CPU for frontend/backend; KEDA on Kafka lag for the transcoder and notification-service;
  Karpenter for nodes.
- AWS WAF on the edge.
- Metrics and alarms (order-service §12.6 must land before real money).
- SES for email instead of an SMTP relay.

---

## 11. Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| Jenkins: `docker: command not found` | launchd `PATH` | §3.3 |
| Jenkins not on 8090 after `brew upgrade` | plist rewritten | re-run the `sed` line in §3.1, then bootout + bootstrap (`kickstart` does not re-read the plist) |
| Kafka UI won't start locally | Jenkins took 8080 | same as above |
| `exec format error` in a pod | an amd64 image on Graviton | build with `--platform linux/arm64` |
| Pod `CreateContainerConfigError` | `<service>-secrets` missing | `kubectl -n learnsphere get externalsecret`; check the Secrets Manager entry and the ESO role |
| `AccessDenied` in backend/transcoder logs | Pod Identity association or bucket ARN | §6.3 |
| `NoSuchBucket` | wrong bucket name or `AWS_REGION` | §6.2; presigned URLs are signed for one region |
| Upload fails with a CORS error in the browser | raw bucket CORS lacks the real origin | §6.2 |
| Argo CD `OutOfSync` forever | someone ran `kubectl apply`/`edit` by hand | change it in git instead |
| Certificate `PENDING_VALIDATION` | Route 53 validation record missing | check the zone's NS delegation at the registrar |
| Big bill | `cluster/` left up | `terraform destroy` it; the budget alarm should have told you |

---

## 12. Phase summary

| Phase | Ships | Verified by |
| --- | --- | --- |
| D0–D3 (local) | images, the chart, minikube, one Jenkins job per service | `../local/README.md` §8 |
| **A0** | account basics, budget, state bucket, domain, runtime frontend config | clean `terraform plan`; one frontend image serves two origins |
| **A1** | ECR + Jenkins push | same digest in both registries |
| **A2** | VPC, EKS, add-ons, S3, Pod Identity, Secrets, stage-1 datastores, Argo CD, TLS | §7.4 |
| **A3** | RDS → ElastiCache → MSK → Atlas | §7.4 after each |
| **A4** | CloudFront, HA, autoscaling, WAF, metrics, SES | per item |

**Deferred:** a separate staging environment, Jenkins moving onto AWS (its access key would then
become an instance role), GitHub webhooks for automatic triggers (currently manual via Jenkins `BRANCH` parameter).
