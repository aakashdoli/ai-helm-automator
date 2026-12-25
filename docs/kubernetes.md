# Kubernetes Deployment Guide (kind + Helm)

This guide explains how to deploy, operate, upgrade, roll back, and debug `ai-helm-automator` on a local [kind](https://kind.sigs.k8s.io/) Kubernetes cluster using our own Helm chart in `charts/ai-helm-automator`.

## Architecture & Design Choices

- **Two Deployments + ClusterIP Services**: `backend` (FastAPI on port `8000`) and `frontend` (Streamlit on port `8501`).
- **No public exposure**: The app has no authentication, so Services are `ClusterIP` only and there is no Ingress or LoadBalancer. Access is strictly via `kubectl port-forward`.
- **SQLite on a PersistentVolumeClaim**: The backend mounts a `1Gi` `ReadWriteOnce` PVC at `/app/state/events.db`. Because SQLite only allows one writer at a time, the backend runs with `replicaCount: 1` and `strategy.type: Recreate` (the old pod stops before the new pod mounts the volume).
- **Self-compliant chart**: Both `backend` and `frontend` sections in `charts/ai-helm-automator/values.yaml` pass this project's own JSON Schema (`data/schema.json`) — pinned non-`latest` tags, CPU/memory requests and limits, liveness/readiness probes, and non-root `securityContext` (`runAsNonRoot: true`, `runAsUser: 1000`).
- **Secrets outside Git**: Keys are read from an existing Kubernetes Secret (`ai-helm-automator-secrets`), never stored in `values.yaml`.

---

## 1. Prerequisites

- Docker running locally
- `kind`, `kubectl`, and `helm`

## 2. Create the Kubernetes Secret (Optional for Real Gemini/GitHub Calls)

The app starts cleanly without keys (and can validate already-compliant YAML or run with `USE_FAKE_AI=true`). To enable real Gemini patches and GitHub PRs, create the Secret in the `ai-helm-automator` namespace:

```bash
kubectl create namespace ai-helm-automator --dry-run=client -o yaml | kubectl apply -f -

kubectl -n ai-helm-automator create secret generic ai-helm-automator-secrets \
  --from-literal=GEMINI_API_KEY="your-gemini-key" \
  --from-literal=GITHUB_TOKEN="your-github-token" \
  --from-literal=GITHUB_REPO="username/ai-helm-automator" \
  --from-literal=WEBHOOK_URL="https://hooks.slack.com/services/..." \
  --dry-run=client -o yaml | kubectl apply -f -
```

## 3. Deploy to kind

Run the setup script from the repo root:

```bash
./scripts/kind-up.sh
```

This creates the `ai-helm-automator` kind cluster, builds both images, loads them into kind, installs the Helm chart, and waits until both deployments are ready.

To tear down the cluster when finished:

```bash
./scripts/kind-down.sh
```

## 4. Access Locally via `kubectl port-forward`

```bash
# Streamlit dashboard -> http://localhost:8501
kubectl -n ai-helm-automator port-forward svc/ai-helm-automator-frontend 8501:8501

# FastAPI backend -> http://localhost:8000/healthz and http://localhost:8000/readyz
kubectl -n ai-helm-automator port-forward svc/ai-helm-automator-backend 8000:8000
```

## 5. Verify SQLite Persistence Across Pod Deletion

Because the SQLite file lives on the PersistentVolumeClaim (`ai-helm-automator-sqlite`), deleting the backend pod preserves recorded events:

```bash
# 1. Delete the running backend pod
kubectl -n ai-helm-automator delete pod -l app.kubernetes.io/component=backend

# 2. Wait for the replacement pod to become Ready
kubectl -n ai-helm-automator rollout status deployment/ai-helm-automator-backend

# 3. Confirm previously saved events are still returned by /api/events
kubectl -n ai-helm-automator port-forward svc/ai-helm-automator-backend 8000:8000
curl http://localhost:8000/api/events
```

## 6. Read Logs & Inspect Resources

```bash
# Pod, Service, and PVC status
kubectl -n ai-helm-automator get pods,svc,pvc

# Stream backend logs
kubectl -n ai-helm-automator logs -l app.kubernetes.io/component=backend -f

# Stream frontend logs
kubectl -n ai-helm-automator logs -l app.kubernetes.io/component=frontend -f
```

## 7. Trigger the Weekly Slack Summary CronJob Manually

The Helm chart installs a Kubernetes `CronJob` (`ai-helm-automator-weekly-report`) scheduled every Monday at `08:00 UTC` (`0 8 * * 1`). To trigger it manually right now (make sure `WEBHOOK_URL` is set in `ai-helm-automator-secrets`, or install with `--set weeklyReport.dryRun=true` to print to logs):

```bash
kubectl -n ai-helm-automator create job --from=cronjob/ai-helm-automator-weekly-report manual-weekly-report-1
kubectl -n ai-helm-automator wait --for=condition=complete job/manual-weekly-report-1 --timeout=60s
kubectl -n ai-helm-automator logs job/manual-weekly-report-1
```

## 8. Upgrade & Roll Back a Release

```bash
# Example upgrade (e.g., changing the configured Gemini model)
helm upgrade ai-helm-automator charts/ai-helm-automator \
  --namespace ai-helm-automator \
  --reuse-values \
  --set config.geminiModel="gemini-3.8-flash"

# View release revision history
helm history ai-helm-automator -n ai-helm-automator

# Roll back to revision 1
helm rollback ai-helm-automator 1 -n ai-helm-automator
```

---

## 8. Intentional Failure Drill: Bad Image Tag (`ErrImagePull` / `ImagePullBackOff`)

This walkthrough demonstrates how to diagnose and recover from a broken deployment.

### Cause the failure on purpose

Upgrade the backend with a non-existent image tag (`9.9.9-broken`):

```bash
helm upgrade ai-helm-automator charts/ai-helm-automator \
  --namespace ai-helm-automator \
  --reuse-values \
  --set backend.image.tag="9.9.9-broken"
```

### Find the root cause

1. Check pod status:
   ```bash
   kubectl -n ai-helm-automator get pods
   ```
   Because `strategy.type` is `Recreate`, the old backend pod terminated and the new pod is stuck in `ErrImagePull` or `ImagePullBackOff`.
2. Inspect pod events:
   ```bash
   kubectl -n ai-helm-automator describe pod -l app.kubernetes.io/component=backend
   ```
   Under `Events`, Kubernetes reports:
   `Failed to pull image "ai-helm-automator-backend:9.9.9-broken": ... pull access denied` (image does not exist in kind or Docker Hub).
3. Check Helm release history:
   ```bash
   helm history ai-helm-automator -n ai-helm-automator
   ```

### Fix it with Helm rollback

Roll back to the last healthy revision (for example, revision `1`):

```bash
helm rollback ai-helm-automator 1 -n ai-helm-automator
kubectl -n ai-helm-automator rollout status deployment/ai-helm-automator-backend --timeout=120s
kubectl -n ai-helm-automator get pods
```

The backend pod returns to `1/1 Running` using the valid `0.1.0` image, and all SQLite data on the PVC remains intact.
