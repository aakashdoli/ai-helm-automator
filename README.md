# 🧠 AI Helm Automator

![AI Helm Automator Demo](docs/demo.gif)

### AI-Driven Kubernetes Configuration Compliance — Built at Ericsson

![Python](https://img.shields.io/badge/Python-3.10+-3776AB?style=for-the-badge&logo=python&logoColor=white)
![Streamlit](https://img.shields.io/badge/Streamlit-1.30+-FF4B4B?style=for-the-badge&logo=streamlit&logoColor=white)
![Gemini](https://img.shields.io/badge/Gemini-2.5_Flash-4285F4?style=for-the-badge&logo=google&logoColor=white)
![Kubernetes](https://img.shields.io/badge/Kubernetes-Helm-326CE5?style=for-the-badge&logo=kubernetes&logoColor=white)
![GitHub](https://img.shields.io/badge/GitHub-PR_Automation-181717?style=for-the-badge&logo=github&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-green?style=for-the-badge)

> **Stop manually updating Helm configs. Let AI detect schema gaps, generate compliant YAML, and open a GitHub PR — all in one click.**

[Features](#features) • [Demo](#demo) • [Quick Start](#quick-start) • [Architecture](#architecture) • [How It Works](#how-it-works)

---

## The Problem

In large microservice deployments, every service has a `values.yaml` config file that must comply with a corporate Helm schema. When the schema evolves — new required fields, updated resource policies, compliance rules — every team has to **manually hunt down missing fields** across dozens of services.

At Ericsson, this meant:
- Engineers spending hours comparing YAML against JSON schemas
- Configs going out of compliance after schema updates
- Manual PR creation with no consistency in reasoning or formatting

## The Solution

AI Helm Automator watches your schema, analyzes each microservice's config against it, and uses **Gemini AI** to automatically generate the missing fields with sensible production defaults — then opens a GitHub PR for human review before anything is deployed.

---

## Demo

### Main Dashboard — Service Config vs Corporate Policy

![Main UI](docs/ui_main.png)

### AI Analysis — Detects Missing Fields & Generates Fix

![AI Analysis](docs/ui_analysis.png)

*The AI identified that `resources.limits` was missing and automatically generated `cpu: 200m` and `memory: 256Mi` — with a clear reasoning explanation.*

---

## Features

- **🔍 Schema Diff Detection** — Compares each microservice's `values.yaml` against a global JSON schema to identify missing or non-compliant fields
- **🧠 AI-Powered Fix Generation** — Gemini 2.5 Flash generates production-ready YAML patches with sensible defaults (not placeholders)
- **💬 AI Reasoning** — Every fix comes with a clear explanation of what was missing and why the values were chosen
- **🚀 One-Click GitHub PR** — Pushes the fixed config to a new branch and opens a PR automatically via GitHub API
- **✅ Helm Lint Validation** — CLI mode runs `helm lint` to validate configs before applying
- **🎛️ Multi-Service Support** — Scans your entire `microservices/` directory and lets you select any service from the sidebar
- **🤖 Model Selection** — Choose between Gemini 2.5 Flash and Gemini 2.0 Flash

---

## Quick Start

### 1. Clone & Install

```bash
git clone https://github.com/aakashdoli/ai-helm-automator.git
cd ai-helm-automator
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Configure Environment

```bash
cp .env.example .env
```

Edit `.env`:
```env
GEMINI_API_KEY=your_gemini_api_key_here
GITHUB_TOKEN=your_github_personal_access_token
GITHUB_REPO=your-username/your-repo-name
```

Get a free Gemini API key at [aistudio.google.com](https://aistudio.google.com)

### 3. Add Your Microservices

```
microservices/
├── payment-service/
│   └── values.yaml
├── auth-service/
│   └── values.yaml
└── notification-service/
    └── values.yaml
```

### 4. Run the UI

```bash
streamlit run src/app.py
```

Open [http://localhost:8501](http://localhost:8501)

### 5. Or Run CLI Mode

```bash
python src/main.py
```

The CLI mode runs `helm lint` validation automatically after applying fixes.

---

## How It Works

```
Your Microservice values.yaml
        │
        ▼
┌─────────────────────┐
│   Schema Diff       │  ← Compares against data/schema.json
│   Detection         │
└────────┬────────────┘
         │ Missing fields detected
         ▼
┌─────────────────────┐
│   Gemini AI         │  ← Generates patch with real values
│   Fix Generation    │     (no TODOs, no placeholders)
└────────┬────────────┘
         │ AI reasoning + fixed YAML
         ▼
┌─────────────────────┐
│   Human Review      │  ← Architect/developer reviews diff
│   (Streamlit UI)    │
└────────┬────────────┘
         │ Approved
         ▼
┌─────────────────────┐
│   GitHub PR         │  ← Auto-creates branch + PR via API
│   Automation        │
└─────────────────────┘
```

---

## Architecture

```
ai-helm-automator/
├── src/
│   ├── app.py          # Streamlit UI — full workflow with PR automation
│   ├── main.py         # CLI mode — runs helm lint validation
│   └── __init__.py
├── data/
│   ├── schema.json     # Corporate Helm compliance schema
│   └── values.yaml     # Sample service config for CLI mode
├── microservices/
│   └── payment-service/
│       └── values.yaml # Example microservice config
├── requirements.txt
└── .env.example
```

---

## Example: Before & After AI Fix

**Before** (`payment-service/values.yaml`):
```yaml
replicaCount: 1
```

**AI Reasoning:**
> *"The 'resources' object, which is a top-level required field, was missing. Within 'resources', the 'limits' object was also missing and is required. To comply with the schema, I added 'resources.limits.cpu' with a default value of '200m' and 'resources.limits.memory' with a default value of '256Mi'."*

**After** (AI-generated fix):
```yaml
replicaCount: 1
resources:
  limits:
    cpu: 200m
    memory: 256Mi
```

---

## Tech Stack

| Component | Technology |
|-----------|-----------|
| AI Model | Google Gemini 2.5 Flash |
| UI Framework | Streamlit |
| Helm Validation | Helm CLI (`helm lint`) |
| GitHub Automation | PyGithub API |
| Config Format | YAML + JSON Schema |
| Language | Python 3.10+ |

---

## Enterprise Context

This project was developed as part of an AI-driven DevOps automation initiative at **Ericsson**, addressing the real-world challenge of maintaining Helm configuration compliance across large microservice deployments. The human-in-the-loop approval design ensures AI-generated changes are always reviewed before hitting production.

**Inspired by the gap between:**
- Schema evolution speed (fast — driven by platform teams)
- Manual config update speed (slow — done by individual service teams)

---

## Roadmap

- [ ] Multi-schema support (per environment: dev/staging/prod)
- [x] Slack/Discord notification when PR is created (ChatOps)
- [ ] Batch processing — fix all services in one run
- [ ] AWS Bedrock support (Claude/GPT models)
- [ ] Web hook integration with CI/CD pipelines
- [x] Diff viewer showing exactly what changed (Git-style)

---

## License

MIT License — see [LICENSE](LICENSE) for details.