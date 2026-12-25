# 15-Minute Developer Evaluation Guide

Use this guide with **3 to 5 developer friends** to collect at least **30 real review decisions** (`source='real'`) and measure your baseline manual fix time (`MANUAL_FIX_TIME_SECONDS`).

---

## Before the Session (Host Setup — 3 minutes)

1. Start the app locally (Docker Compose or `kind`):
   ```bash
   docker compose up --build
   ```
   Open [http://localhost:8501](http://localhost:8501).
2. Make sure `GEMINI_API_KEY` is set in `.env`. (`GITHUB_TOKEN` and `GITHUB_REPO` are optional — if unset, Accept still records the decision in SQLite and skips creating real PRs.)
3. Confirm the **AI Value** page has **Show SAMPLE DATA** turned **OFF** so you only view real decisions.

---

## Part A: Measure Manual Baseline (Host Only — 5 services)

Before claiming any "time saved", time yourself fixing **at least 5** non-compliant services by hand (for example: `payment-service`, `cart-service`, `order-service`, `notification-service`, `search-service`) against `data/schema.json`:

1. Start a stopwatch when you open `microservices/<service>/values.yaml`.
2. Edit the YAML by hand until it passes `data/schema.json` (requests/limits, probes, pinned image tag, non-root `securityContext`).
3. Stop the timer and record seconds for each service.
4. Compute the **median** of your 5+ timings and set `MANUAL_FIX_TIME_SECONDS=<median>` in `.env` (or ConfigMap in Kubernetes).

---

## Part B: Reviewer Instructions (15 minutes per person)

Each reviewer should evaluate **8 to 10 services** from the sidebar (4 reviewers x 8 services = 32 real decisions).

1. **Pick a Team** in the sidebar (e.g. `payments`, `checkout`, `identity`, `fulfillment`, `data`). Do not enter personal names.
2. **Pick a Microservice** and click **Analyze**.
   - Note: `billing-service` and `catalog-service` are already compliant and should report compliance without calling Gemini.
3. **Review the Diff** carefully (the app automatically starts timing when the diff appears):
   - Check that existing valid values and masked secrets were not broken.
   - Check whether resource limits, probes, image tags, and `securityContext` look safe and sensible.
4. **Choose one honest decision**:
   - **Accept & Open PR** — you would merge this patch as-is.
   - **Edit -> Accept Edited Fix** — the direction is right, but you needed to tweak values (for example, replacing `REPLACE_WITH_RELEASE_TAG` with a real image tag or adjusting CPU/memory).
   - **Reject** — you would not use this patch. Pick the best reason:
     - `wrong value` (incorrect port, probe path, or resource size)
     - `not needed` (unnecessary change)
     - `unsafe` (security or availability risk)
     - `other`
5. **Do not walk away mid-review** — reviews over 30 minutes are automatically excluded from median review time and counted as outliers.

---

## After the Session: Inspect Real Results

1. Open the **AI Value** page (keep **Show SAMPLE DATA** OFF).
2. Check **Acceptance Rate by Error Type** to find the weakest error category (lowest acceptance rate with enough decided cases).
3. Or fetch the raw JSON summary from the backend:
   ```bash
   curl "http://localhost:8000/api/metrics?source=real" | python3 -m json.tool
   ```
4. Update `docs/findings.md` and `README.md` with your real sample size and acceptance rates.
