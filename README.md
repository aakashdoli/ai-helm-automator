# AI Helm Automator

![CI](https://github.com/aakashdoli/ai-helm-automator/actions/workflows/ci.yml/badge.svg)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)
![License: MIT](https://img.shields.io/badge/License-MIT-green?style=flat-square)

AI Helm Automator validates Kubernetes `values.yaml` files against a shared JSON Schema (`data/schema.json`), uses Gemini to propose minimal compliance patches when fields fail, and tracks how often developers accept, edit, or reject those suggestions. Every patch is checked against `jsonschema` before and after the AI call, merged without overwriting valid existing values, and tracked in SQLite to surface AI weaknesses on a built-in dashboard and weekly Slack summary.

---

## How it works

Platform teams often find Kubernetes services missing health probes, resource requests, non-root settings, or pinned image tags, and fixing those Helm configs by hand is repetitive and easy to get wrong.

### 1. Pick a service to check
Choose a microservice in the sidebar to see its current `values.yaml` side by side with the shared compliance schema (`data/schema.json`). Here `payment-service` uses the forbidden `latest` tag and is missing resource requests, probes, and a non-root security context.

![Streamlit app with payment-service selected showing its values.yaml alongside the JSON Schema compliance policy](docs/screenshots/01-choose-service.png)

### 2. Inspect the exact schema problems
Before calling the AI, the backend validates the YAML with `jsonschema` and lists every failing rule. These deterministic error types are what get saved for analytics — the AI never guesses the error categories.

![Expanded list of 5 jsonschema validation issues found in payment-service](docs/screenshots/02-problems-found.png)

### 3. Review the AI fix and diff
Gemini explains what it added and why, and the diff view highlights only new or fixed fields while leaving valid existing settings untouched. When replacing a forbidden `latest` tag, the AI inserts `REPLACE_WITH_RELEASE_TAG` instead of inventing a fake version.

![AI reasoning summary and color-coded diff showing proposed additions and REPLACE_WITH_RELEASE_TAG](docs/screenshots/03-ai-fix.png)

### 4. Unsafe placeholders are blocked from Accept
Because `REPLACE_WITH_RELEASE_TAG` is still in the YAML, the **Accept & Open PR** button is disabled and a warning tells the reviewer to switch to **Edit** and enter a real container tag first.

![Warning banner about REPLACE_WITH_RELEASE_TAG with the Accept and Open PR button disabled](docs/screenshots/04-accept-blocked.png)

### 5. Edit the fix and verify the updated diff
Clicking **Edit** opens the proposed YAML so the engineer can replace `REPLACE_WITH_RELEASE_TAG` with a real tag (`1.2.0`) and preview the updated diff. Before anything is saved, the backend re-validates the edited YAML for syntax, schema rules, and leftover placeholders without calling the AI again.

![Edit Proposed YAML panel with tag updated to 1.2.0 and live updated diff preview](docs/screenshots/05-edit-fix.png)

### 6. Save the decision (locked against double clicks)
Once confirmed, the backend records the decision (`edited_then_accepted`) and hides the decision buttons so the same fix cannot be decided twice or open duplicate PRs. When GitHub is connected (`GITHUB_TOKEN` and `GITHUB_REPO`), accepting a fix also creates a unique branch and opens a pull request automatically — this was switched off while taking these screenshots.

![Green Decision locked banner showing edited_then_accepted with Accept, Edit, and Reject buttons removed](docs/screenshots/06-decision-saved.png)

### 7. Already-compliant services skip the AI
When a service like `billing-service` already satisfies every rule in `data/schema.json`, the backend reports compliance immediately and skips calling Gemini altogether.

![billing-service showing green compliance confirmation banner without calling Gemini](docs/screenshots/07-already-correct.png)

### 8. Track AI value over time
The **AI Value** page shows fixes proposed, acceptance rate (always with the fix count behind every percentage), median review time (excluding >30-minute outliers), and weekly trends, while keeping real and sample data strictly separated.

![AI Value dashboard displaying SAMPLE DATA warning banner, four KPI cards, and Fixes per Week bar chart](docs/screenshots/08-ai-value-sample.png)

*Sample data, not real results*

### Weekly Slack summary
Every Monday morning (`08:00 UTC`), a Kubernetes `CronJob` runs `src/weekly_report.py` to fetch the last 7 days from `/api/metrics` and post a short summary to Slack (or `No fixes this week.` when count is zero). Example test output from a fake-AI dry-run in `kind`:

```text
[TEST DATA] This week: 1 fix proposed, 0 decided yet (1 pending). Most common issue: image.
```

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
- `scripts/`: `kind-up.sh`, `kind-down.sh`, `seed_sample.py`, `evaluate.py`, and `take_screenshots.py`.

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
- **Real vs. Sample vs. Test isolation:** Real (`source='real'`), synthetic sample (`source='sample'`), and fake-AI test (`source='test'`) events are never combined into one number. Real data is shown by default.

---

## Real Test Results

- **Automated test suite:** `60 passed` in pytest (no Gemini key required), `ruff check` clean, `helm lint` + `helm template` clean, and chart `values.yaml` passes `data/schema.json`.
- **Live `kind` persistence check:** Verified `POST /api/analyze` saved an event to `/app/state/events.db`, deleted the backend pod, waited for `Recreate` rollout, and confirmed `GET /api/events` still returned the saved event.
- **Live Gemini evaluation (`n = 12` example services, `gemini-3.5-flash-lite`, 25 Dec 2026):** See [docs/findings.md](docs/findings.md) and the archived raw logs in `docs/evaluation/` for the full before/after report:
  - Compliant services skipped AI: **2 / 2** (`n = 2`)
  - Non-compliant services completed without API error: **10 / 10** after vs. **9 / 10** before (`cart-service` failed with an upstream `503` before transient retry was added)
  - Completed fixes passing `jsonschema` on 1st try: **10 / 10** after (`n = 10`) vs. **9 / 9** before (`n = 9`)
  - `image_tag` fixes avoiding silently invented `v1.0.0`: **3 / 3** after vs. **0 / 3** before (`n = 3`)
  - `security_context` fixes standardized to `runAsUser: 1000`: **5 / 5** after (`n = 5`) vs. **1 / 4** (`25%`) before (`n = 4`; `cart-service` had no baseline result due to the `503`, and 3 of 4 used `10001`)
  - Median tokens per fix: **1,663** after (`n = 10`) vs. **1,593** before (`n = 9`); median response time was **1,898.5 ms** after vs. **2,968 ms** before (varies with Gemini server load, not a speedup from the prompt change)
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
