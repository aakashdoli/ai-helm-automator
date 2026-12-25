# Findings: Baseline Evaluation & Data-Driven Improvement

**Date:** 25 December 2026  
**Model:** `gemini-3.5-flash-lite`  
**Dataset:** 12 example services in `microservices/*/values.yaml` (10 non-compliant, 2 already compliant) checked against `data/schema.json`.  
**Raw logs archived:** [docs/evaluation/2026-12-25-baseline-raw.json](evaluation/2026-12-25-baseline-raw.json) and [docs/evaluation/2026-12-25-after-raw.json](evaluation/2026-12-25-after-raw.json).  
**Repeat this evaluation:** Run `python scripts/evaluate.py` (uses a separate temporary SQLite database and saves timestamped JSON under `docs/evaluation/`).

---

## 1. What We Measured (Before)

We ran all 12 example services end-to-end through `POST /api/analyze` using `gemini-3.5-flash-lite` and inspected both schema compliance and operational safety of every generated YAML patch.

Two real problems showed up immediately in the baseline run:

1. **Silent fake image tags (`image_tag` — 0/3 safe):** All 3 services with `image.tag: latest` or `LATEST` (`inventory-service`, `payment-service`, `shipping-service`) were silently rewritten to `tag: v1.0.0`. That passes JSON Schema, but `v1.0.0` is an invented tag that does not exist in a real registry and would cause `ImagePullBackOff` if merged unedited.
2. **Inconsistent non-root UIDs (`security_context` — 2/5 standardized) & transient `503` failure (`cart-service`):**
   - 3 of 5 newly generated `securityContext` blocks used `runAsUser: 10001` instead of our standard `1000`.
   - 1 of 10 non-compliant services (`cart-service`) failed outright with `HTTP 502` because Gemini returned a transient `503 UNAVAILABLE` spike and the client had no retry backoff.

---

## 2. Improvement Made Because of the Data

1. **Prompt rule update (`src/api.py`):**
   - Instructed the model never to invent a fake version when replacing `image.tag: latest`, and instead emit `REPLACE_WITH_RELEASE_TAG` while explicitly reminding the reviewer in `reasoning` to pin a real tag before merging.
   - Standardized new `securityContext` blocks to `runAsNonRoot: true` and `runAsUser: 1000`, keeping `requests <= limits` and matching existing service/probe ports.
2. **Bounded transient retry (`src/ai_client.py`):**
   - Added up to 2 short backoff retries on transient `503 UNAVAILABLE` / `429 RESOURCE_EXHAUSTED` provider errors.

---

## 3. Before vs. After Results (Exact Same 12 Services)

| Metric | Before (Baseline) | After (Improved) | Sample Size |
|---|---|---|---|
| Already-compliant services that skipped AI | 2 / 2 (100%) | 2 / 2 (100%) | `n = 2` |
| Non-compliant services completed without API error | 9 / 10 (90%) | 10 / 10 (100%) | `n = 10` |
| Passed `jsonschema` on 1st try (0 schema retries) | 9 / 9 (100%) | 10 / 10 (100%) | `n = 9` / `n = 10` |
| `image_tag` fixes avoiding silently invented `v1.0.0` | 0 / 3 (0%) | 3 / 3 (100%) | `n = 3` |
| New `security_context` fixes using standard `runAsUser: 1000` | 2 / 5 (40%) | 5 / 5 (100%) | `n = 5` |
| Existing valid fields & secrets preserved untouched | 9 / 9 (100%) | 10 / 10 (100%) | `n = 9` / `n = 10` |
| Median AI response time | 2,968 ms | 1,899 ms | `n = 9` / `n = 10` |
| Median total tokens per fix | 1,593 | 1,663 | `n = 9` / `n = 10` |

*Note: `inventory-service` already had a valid `runAsUser: 1001`, which `safe_merge()` preserved untouched in both runs.*

---

## 4. Limits of This Test & Next Step

- **Small sample size (`n = 10` non-compliant services):** Useful for catching repeatable prompt and reliability bugs, not large enough for statistical significance across arbitrary Helm charts.
- **Single model & single day:** Results were measured with `gemini-3.5-flash-lite`; LLM outputs are non-deterministic and latency varies with provider load.
- **Automated check != human acceptance:** Human acceptance rate, reject reasons, and `MANUAL_FIX_TIME_SECONDS` are **not measured yet**. Follow [docs/user-test-guide.md](user-test-guide.md) with 3–5 developers to collect 30+ real human review decisions and append those real numbers below.
