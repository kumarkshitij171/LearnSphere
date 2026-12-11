# Deploy

| Folder | What | Start here |
| --- | --- | --- |
| [`local/`](local/) | This Mac: Jenkins (Homebrew) → Docker Hub → minikube, deployed with Helm. Values files, Jenkinsfile, the walkthrough | [`local/README.md`](local/README.md) |
| [`aws/`](aws/) | AWS: ECR, EKS, Terraform, Argo CD. Its own values files for the same chart | [`aws/README.md`](aws/README.md) |
| `charts/` (from D1) | The Helm charts both use: `service` (one chart, a release per service) and `platform` | [`local/README.md` §3.2](local/README.md#32-kubernetes--minikube-and-helm) |

Local comes first (phases D0–D4, backend first); AWS reuses its images and chart (phases A0–A4).
Diagram sources are in [`docs/diagrams/`](../docs/diagrams/) (09, 12, 13, 14).
