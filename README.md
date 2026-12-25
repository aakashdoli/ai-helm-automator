# 🧠 AI Helm Automator

![AI Helm Automator Banner](docs/ui_main.png)

### GenAI-Powered Kubernetes Compliance — Enterprise Analysis Engine & Dashboard

![CI](https://github.com/aakashdoli/ai-helm-automator/actions/workflows/ci.yml/badge.svg)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=for-the-badge&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?style=for-the-badge&logo=fastapi&logoColor=white)
![Streamlit](https://img.shields.io/badge/Streamlit-1.42+-FF4B4B?style=for-the-badge&logo=streamlit&logoColor=white)
![Gemini](https://img.shields.io/badge/Gemini-2.0_Flash-4285F4?style=for-the-badge&logo=google&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Enabled-2496ED?style=for-the-badge&logo=docker&logoColor=white)
![Pydantic](https://img.shields.io/badge/Pydantic-v2-E92063?style=for-the-badge&logo=pydantic&logoColor=white)

---

> **Stop manually hunting for Helm schema gaps. AI Helm Automator identifies compliance issues, generates validated YAML patches using Gemini 2.0 Flash, and orchestrates GitHub PRs with integrated ChatOps notifications.**

[Features](#features) • [Quick Start](#quick-start) • [Architecture](#architecture) • [How It Works](#how-it-works) • [Tech Stack](#tech-stack)

---

## 🚀 Features

- **🔍 Schema compliance Engine** — Decoupled FastAPI backend that compares `values.yaml` against global JSON schemas.
- **🧠 Reliable AI Patches** — Uses the **`google-genai` SDK** with **Pydantic Strict Validation** to ensure AI-generated patches are 100% syntactically correct and schema-compliant.
- **🛡️ Production-Ready Defaults** — AI reasons through missing fields to provide sensible production values (CPU/Memory limits, probes, etc.) instead of generic placeholders.
- **🧐 Visual Diff Viewer** — Built-in Git-style colorful diff viewer to review AI changes before committing.
- **🚀 Automated PR Orchestration** — One-click branch creation, file updates, and Pull Request generation on GitHub.
- **🔔 Integrated ChatOps** — Automatic Slack/Discord notifications via webhooks upon successful PR creation.
- **🐳 Containerized Deployment** — Full Docker & Docker Compose support for instant local or cloud setup.

---

## 🏗️ Architecture

The project follows a modern, decoupled microservice architecture:

```mermaid
graph TD
    User([Platform Engineer]) --> Dashboard[Streamlit Dashboard]
    Dashboard -->|Analyze Request| API[FastAPI Analysis Engine]
    API -->|Prompt + Schema| Gemini[Gemini 2.0 Flash]
    Gemini -->|Structured JSON| API
    API -->|Validated Patch| Dashboard
    Dashboard -->|Approval| GitHub[GitHub API]
    GitHub -->|PR Created| Webhook[Slack/Discord Webhook]
```

### Path Map
- `src/api.py`: FastAPI Analysis Engine (The AI logic).
- `src/app.py`: Streamlit Dashboard (The UI logic).
- `src/utils.py`: Shared utilities (Diffing, Webhooks, Notifications).
- `data/schema.json`: The "Golden" corporate compliance schema.
- `microservices/`: Your collection of Helm-managed services.

---

## ⚡ Quick Start

The fastest way to get started is using **Docker Compose**.

### 1. Prerequisites
- [Docker](https://www.docker.com/get-started) installed.
- [Gemini API Key](https://aistudio.google.com/) from Google AI Studio.
- [GitHub Token](https://github.com/settings/tokens) with `repo` scope.

### 2. Configure Environment
Create a `.env` file in the root directory:
```env
GEMINI_API_KEY=your_key_here
GITHUB_TOKEN=your_token_here
GITHUB_REPO=username/repo-name
WEBHOOK_URL=your_slack_discord_webhook_url  # Optional
```

### 3. Spin Up with Docker
```bash
docker-compose up --build
```
- **Dashboard**: [http://localhost:8501](http://localhost:8501)
- **API Engine**: [http://localhost:8000/docs](http://localhost:8000/docs)

### Kubernetes Quick Start (kind + Helm)
Create the existing Secret (optional if testing without live Gemini/GitHub keys), then deploy to a local `kind` cluster:
```bash
kubectl create namespace ai-helm-automator --dry-run=client -o yaml | kubectl apply -f -
kubectl -n ai-helm-automator create secret generic ai-helm-automator-secrets \
  --from-literal=GEMINI_API_KEY="your_key_here" \
  --from-literal=GITHUB_TOKEN="your_token_here" \
  --from-literal=GITHUB_REPO="username/repo-name" \
  --from-literal=WEBHOOK_URL="your_webhook_url"

./scripts/kind-up.sh
```
See [docs/kubernetes.md](docs/kubernetes.md) for `kubectl port-forward`, upgrade, rollback, logs, and troubleshooting.

> **CI Deployment Note:** GitHub Actions cannot reach a local `kind` cluster on a developer laptop. On every pull request, CI spins up a temporary `kind` cluster inside the GitHub runner, installs the Helm chart with the fake AI client enabled, and verifies `/healthz` and a full `/api/analyze` request. On merge to `main`, CI also pushes both images to GitHub Container Registry (`ghcr.io`) tagged with the commit SHA.

---

### Alternate: Manual Setup (Local Python)

If you prefer running without Docker:

**1. Install Dependencies**
```bash
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

**2. Start Analysis Engine (Backend)**
```bash
uvicorn src.api:app --reload --port 8000
```

**3. Start Dashboard (Frontend)**
```bash
streamlit run src/app.py --server.port 8501
```

---

## 🧠 Technical Deep Dive: Pydantic Validation

Unlike traditional LLM wrappers, AI Helm Automator enforces **Strict Schema Typing**. We use Pydantic models to define the expected AI response:

```python
class AIFixResponse(BaseModel):
    patch: dict = Field(description="Dictionary of missing fields")
    reasoning: str = Field(description="AI Logic explanation")
```

The Analysis Engine validates the LLM response against this model before it ever reaches the UI. If the AI hallucinates invalid JSON or missing fields, the system catches it at the API layer, ensuring the **Intelligent DevOps Agent** is always reliable.

---

## 📊 Usage Tracking & Metric Definitions

Every AI fix is logged by the backend to SQLite (`src/events.py`). No YAML content, secrets/keys, or personal names are stored.

- **Acceptance rate** = `(accepted + edited_then_accepted) / all decided fixes`. Pending fixes are shown separately and excluded from the denominator.
- **Review time** = **median** (not average) seconds from when a fix is shown to when a decision is made. Reviews over 30 minutes (1800s) are excluded because the reviewer likely walked away; the excluded count is reported alongside the median.
- **Estimated time saved per accepted fix** = `manual fix time - review time`. `MANUAL_FIX_TIME_SECONDS` is a setting measured by fixing at least 5 services by hand with a timer. Until measured, the app displays `"not measured yet"`.

---

## 🛠️ Tech Stack

| Layer | Technology |
|---|---|
| **AI Backend** | Google Gemini 2.0 Flash / `google-genai` SDK |
| **Analysis API** | FastAPI |
| **UI/Dashboard** | Streamlit |
| **Validation** | Pydantic v2 |
| **Automation** | GitHub API (PyGithub) |
| **Notifications** | Discord/Slack Webhooks (ChatOps) |
| **Deployment** | Docker & Docker Compose |

---

## 🛣️ Roadmap

- [x] **FastAPI Transition**: Decoupled AI engine from frontend.
- [x] **Pydantic Validation**: Bulletproof AI response parsing.
- [x] **Dockerization**: One-command setup.
- [x] **ChatOps**: Slack/Discord notifications.
- [ ] **Multi-Schema**: Environment-aware compliance (Prod vs Staging).
- [ ] **Batch Mode**: Fix all microservices in a single run.

---

## 📄 License

MIT License. Developed for enterprise Helm compliance automation.