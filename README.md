# AI Helm Automator

![CI](https://github.com/aakashdoli/ai-helm-automator/actions/workflows/ci.yml/badge.svg)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)
![License: MIT](https://img.shields.io/badge/License-MIT-green?style=flat-square)

AI Helm Automator validates Kubernetes `values.yaml` files against a shared JSON Schema (`data/schema.json`), uses Gemini to propose minimal compliance patches when fields fail, and tracks how often developers accept, edit, or reject those suggestions. Every patch is checked against `jsonschema` before and after the AI call, merged without overwriting valid existing values, and tracked in SQLite to surface AI weaknesses on a built-in dashboard and weekly Slack summary.

---

## Architecture

```mermaid
graph TD
    Dev([Platform Engineer]) -->|kubectl port-forward :8501| UI[Streamlit App & AI Value Dashboard]
    UI -->|POST /api/analyze & /api/events| API[FastAPI Backend :8000]
    API -->|1. Validate & Safe Merge| Schema[jsonschema Draft-07]
    API -->|2. Mask Secrets -> Prompt| Gemini[Google Gemini API]
    API -->|3. Log Metadata Only| DB[(SQLite on PVC)]
    UI -->|Accept / Edit -> PR| GitHub[GitHub API]
    UI -->|PR Alert| Slack[Slack / Discord Webhook]
    Cron[K8s CronJob - Mondays 08:00 UTC] -->|GET /api/metrics| API
    Cron -->|Weekly Summary| Slack
```

### Repository Layout

- `src/compliance.py`: Draft-07 `jsonschema` validator, deterministic `error_type` classifier, and shared `safe_merge()`.
- `src/secrets.py`: Masks passwords/tokens/keys before sending YAML to Gemini and restores them afterwards.
- `src/ai_client.py`: Lazy Gemini client (`GEMINI_MODEL`, default `gemini-3.5-flash-lite`) with transient retry + fake client for offline tests.
- `src/events.py`: Privacy-safe SQLite event store and standardized metric calculations (no YAML, secrets, or personal names stored).
- `src/api.py`: FastAPI backend (`/healthz`, `/readyz`, `/api/analyze`, `/api/events`, `/api/metrics`). Only the backend writes to SQLite.
- `src/app.py` & `src/pages/1_AI_Value.py`: Streamlit review UI (Accept / Edit / Reject + diff viewer) and **AI Value** dashboard.
- `src/weekly_report.py`: Weekly Slack summary CLI (`--dry-run` supported) run by the Kubernetes `CronJob`.
- `charts/ai-helm-automator/`: Self-compliant Helm chart (validated by `data/schema.json`).
- `scripts/`: `kind-up.sh`, `kind-down.sh`, and `seed_sample.py`.

---

## Screenshots & Sample Outputs

### Diff & Review UI
![Main UI](docs/ui_main.png)
![Analysis Diff View](docs/ui_analysis.png)

*(Tip: Run `python scripts/seed_sample.py` and toggle **Show SAMPLE DATA** on the **AI Value** page to preview the dashboard charts with clearly labeled `SAMPLE DATA`, or capture fresh screenshots after running your own real review session.)*

### Weekly Slack Summary (from real `kind` CronJob dry-run)
```text
This week: 1 fixes proposed, 0 decided yet (1 pending). Most common issue: image.
```
When decided fixes exist in the trailing 7 days, `src/weekly_report.py` posts:
```text
This week: {proposed} fixes proposed, {accepted} of {decided} decided were accepted ({rate}%). Most common issue: {top_error}. Lowest acceptance: {weak_error}.
```
With zero fixes in the week, it sends `No fixes this week.`

---

## Quick Start with Kubernetes (`kind` + Helm)

### Prerequisites
- Docker, `kind`, `kubectl`, and `helm`

### 1. (Optional) Create the Kubernetes Secret
The app starts cleanly without keys and validates already-compliant files. To enable live Gemini fixes, GitHub PRs, and Slack summaries:

```bash
kubectl create namespace ai-helm-automator --dry-run=client -o yaml | kubectl apply -f -

kubectl -n ai-helm-automator create secret generic ai-helm-automator-secrets \
  --from-literal=GEMINI_API_KEY="your-gemini-key" \
  --from-literal=GITHUB_TOKEN="your-github-token" \
  --from-literal=GITHUB_REPO="username/ai-helm-automator" \
  --from-literal=WEBHOOK_URL="https://hooks.slack.com/services/..."
```

### 2. Deploy to a local `kind` cluster
```bash
./scripts/kind-up.sh
```

### 3. Access locally via `kubectl port-forward`
This app has no login and is **not** exposed publicly (Services are `ClusterIP` only):

```bash
# Streamlit UI + AI Value dashboard -> http://localhost:8501
kubectl -n ai-helm-automator port-forward svc/ai-helm-automator-frontend 8501:8501

# FastAPI backend -> http://localhost:8000/healthz
kubectl -n ai-helm-automator port-forward svc/ai-helm-automator-backend 8000:8000
```

### 4. Tear down
```bash
./scripts/kind-down.sh
```

See [docs/kubernetes.md](docs/kubernetes.md) for upgrades, rollbacks, log inspection, PVC persistence checks, manual CronJob triggers, and a bad-image-tag troubleshooting drill.

### Alternate: Local Docker Compose or Python 3.12
```bash
cp .env.example .env
docker compose up --build
```
Or run tests locally with no Gemini API key:
```bash
python3.12 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
ruff check src tests scripts
pytest -v
```

> **CI Deployment Note:** GitHub Actions cannot reach a local `kind` cluster on a developer laptop. On every pull request, `.github/workflows/ci.yml` lints, runs pytest without a Gemini key, runs `helm lint` and `helm template`, builds both Docker images, starts a temporary `kind` cluster inside the GitHub runner, installs the Helm chart with `USE_FAKE_AI=true`, and verifies `/healthz` plus one full `/api/analyze` request. On merge to `main`, it also pushes both images to `ghcr.io` tagged with the commit SHA.

---

## Metric Definitions

Every metric uses the same definitions across `src/events.py`, `/api/metrics`, the **AI Value** dashboard, and `src/weekly_report.py`:

- **Acceptance rate** = `(accepted + edited_then_accepted) / all decided fixes`. Pending fixes are shown separately and excluded from the denominator. Every percentage displays its underlying fix count.
- **Review time** = **median** (not average) seconds from when a fix is shown to when a decision is made. Reviews over **30 minutes (1800s)** are excluded because the reviewer likely walked away; the excluded count is always reported.
- **Estimated time saved per accepted fix** = `manual_fix_time - median_review_time`. `MANUAL_FIX_TIME_SECONDS` is measured by timing at least 5 manual fixes by hand (see [docs/user-test-guide.md](docs/user-test-guide.md)). Until configured, the app displays `"not measured yet"`.
- **Real vs. Sample isolation:** Real (`source='real'`) and synthetic sample (`source='sample'`) events are never combined into one number. Real data is shown by default.

---

## Real Test Results

- **Automated test suite:** `46 passed` in pytest (no Gemini key required), `ruff check` clean, `helm lint` + `helm template` clean, and chart `values.yaml` passes `data/schema.json`.
- **Live `kind` persistence check:** Verified `POST /api/analyze` saved an event to `/app/state/events.db`, deleted the backend pod, waited for `Recreate` rollout, and confirmed `GET /api/events` still returned the saved event.
- **Live Gemini evaluation (`n = 12` example services, `gemini-3.5-flash-lite`, 25 Dec 2026):** See [docs/findings.md](docs/findings.md) for the full before/after report. In summary, after fixing silent fake `v1.0.0` tags, inconsistent UIDs, and transient `503` failures:
  - Compliant services skipped AI: **2 / 2**
  - Non-compliant services passing schema on 1st try: **10 / 10** (up from 9 / 10 before transient retry)
  - `image_tag` fixes avoiding silently invented `v1.0.0`: **3 / 3** (up from 0 / 3)
  - New `security_context` fixes standardized to `runAsUser: 1000`: **5 / 5** (up from 2 / 5)
  - Median latency / tokens: **1,899 ms** / **1,663 tokens** (`n = 10`)
- **Human review acceptance rate & manual fix time:** **Not measured yet** — ready to run with 3–5 developers using [docs/user-test-guide.md](docs/user-test-guide.md) (target: 30+ real decisions).

---

## Known Limits

- **No authentication:** Intended for local use via `kubectl port-forward` or behind an internal identity proxy, never exposed directly to the internet.
- **Single-writer SQLite:** Backend is fixed at `replicaCount: 1` with `strategy.type: Recreate` (brief downtime during upgrades); multi-replica scaling would require PostgreSQL.
- **Regex/keyword secret masking:** Catches common key names (`password`, `token`, `secret`, `apiKey`, `jwt`) and token formats (`ghp_`, `AIza`, `sk-`, PEM, Bearer), but cannot guarantee catching custom-named unstructured secrets.
- **Schema scope:** Validates `values.yaml` against JSON Schema rules, not full rendered Helm chart templates or runtime cluster admission policies.
- **LLM non-determinism:** Even with `jsonschema` validation and 1 automatic retry, developers must always review diffs before merging (especially pinning real container image tags).

---

## License

MIT License — see [LICENSE](LICENSE).
