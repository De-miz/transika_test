# Transika – Payment Collections & Conversion API

A RESTful API built with **Flask** that implements two of Transika's core product flows:

1. **Collections** – Accept payment collection requests from senders.
2. **Conversions** – Generate FX quotes and execute currency conversions.

All data is stored in memory (Python dictionaries) — no database required.

---

## Quick Start

```bash
# 1. Create & activate a virtual environment (recommended)
python3 -m venv venv
source venv/bin/activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Run the API server
python app.py
```

The server starts on `http://localhost:5000`.

---

## Running Tests

```bash
pytest tests/ -v
```

---

## API Endpoints

### Collections

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/collections/initiate` | Create a new payment collection |
| `GET` | `/collections/{collection_id}` | Get collection status |

### Conversions

| Method | Path | Description |
|--------|------|-------------|
| `POST` | `/conversions/quote` | Request a currency conversion quote |
| `POST` | `/conversions/execute` | Execute a conversion using a quote + collection |

### Error Response Format

Every error returns a consistent JSON shape:

```json
{
  "code": "MACHINE_READABLE_CODE",
  "message": "Human-readable description of the error.",
  "details": "Additional context about what went wrong."
}
```

---

## Design Decisions

1. **Consistent error contract** – Every error response uses the same `{ code, message, details }` shape so frontend/mobile engineers can build reliable error handling against machine-readable codes rather than parsing strings.

2. **Time-based status simulation** – Collection status progresses automatically based on elapsed time (`pending` → `processing` → `completed`) to simulate async payment partner behaviour without any background workers or threads.

3. **Descriptive HTTP status codes** – Validation errors return `400`, missing resources return `404`, and business logic conflicts (expired quote, incomplete collection) return `409 Conflict` rather than a generic `400`, giving clients distinct categories of failure.

4. **Fee calculation in USD** – The 1.2% fee is calculated by first converting the source amount to USD using the hardcoded exchange rates, then applying the percentage with a $0.50 minimum floor. This ensures the fee is always denominated in a single reference currency.

5. **UUID-based identifiers** – All IDs (collection, quote, transfer) are UUID v4 to avoid collisions and avoid exposing sequential internal state.

---

## Supported Currencies & Corridors

**Currencies:** GHS, NGN, KES, ZAR, USD

**Corridors with hardcoded rates:**

| Corridor | Rate |
|----------|------|
| GHS → NGN | 113.50 |
| NGN → GHS | 0.00881 |
| GHS → USD | 0.063 |
| USD → GHS | 15.87 |
| KES → USD | 0.0065 |
| USD → KES | 153.85 |
| ZAR → USD | 0.053 |
| USD → ZAR | 18.87 |
| GHS → KES | 9.69 |
| KES → GHS | 0.1032 |
| NGN → USD | 0.00056 |
| USD → NGN | 1785.71 |
| ZAR → NGN | 94.74 |
| NGN → ZAR | 0.01056 |

---

## Known Limitations

- **No persistence** – All data lives in Python dictionaries and is lost on restart. This is by design for the assessment.
- **No authentication/authorisation** – Endpoints are open. A production system would require API keys, OAuth, or JWT.
- **Single-process only** – In-memory stores are not shared across workers. Running with multiple Gunicorn workers would create data inconsistency.
- **Hardcoded exchange rates** – Rates are static. A real system would pull live rates from FX providers.
- **No idempotency keys** – Duplicate POST requests will create duplicate resources. Production would use idempotency keys to prevent this.
- **Quote can be used multiple times** – The execute endpoint doesn't mark a quote as consumed. A production system should enforce single-use quotes.

---

## Task 2: Bug Investigation & Root Cause Analysis

### 1. What is causing the duplicate transfers?

The root cause is a combination of a slow API response under high load and an aggressive client-side retry.

**Full sequence of events:**
1. The customer taps "Send" in the mobile app, which sends a POST request to `/transfer`.
2. Under high load, the backend takes longer than 10 seconds to respond. However, the backend *does* begin processing the request — it validates the data, creates the transfer record in the database, and initiates the payout.
3. After 10 seconds with no response, the mobile app's retry logic fires automatically, sending an **identical** POST request to `/transfer`.
4. The backend receives this second request as a completely new request. Since there is no unique constraint on `(sender_id, amount, recipient_id, created_at)`, the database happily inserts a second, duplicate transfer record.
5. Meanwhile, the first request either completes silently (the response arrives after the app has already moved on to the retry) or the connection has timed out client-side.
6. The mobile app, having received either an error or timeout on both attempts, displays a "transfer failed" error to the customer — even though one or two successful records now exist in the database.

### 2. Two code-level fixes and deployment order

**Fix 1 (deploy first): Add a database unique constraint / idempotency key.**
Add an `idempotency_key` column to the transfer table with a `UNIQUE` constraint. The mobile app should generate a UUID for each transfer intent and include it in the request. The backend performs an upsert — if a row with that idempotency key already exists, it returns the existing transfer instead of creating a new one. This fix is deployed first because it immediately stops *new* duplicates from being created, regardless of retry behavior. It is backwards-compatible: if old app versions don't send the key, the backend can generate one from a hash of `(sender_id, amount, recipient_id)` with a short time window.

**Fix 2 (deploy second): Improve API response time and adjust the mobile timeout/retry logic.**
Optimise the `/transfer` endpoint to respond within 3–5 seconds even under load (e.g., move payout initiation to an async job queue and return a `202 Accepted` with a status-polling URL). On the mobile side, increase the retry timeout to 30 seconds and show a "still processing" state rather than automatically retrying. This fix is second because it reduces the *likelihood* of retries but does not *guarantee* prevention — only the idempotency key does that.

### 3. Identifying and reversing the 14 affected transactions

**Identifying duplicates — query approach:**
```sql
SELECT sender_id, amount, recipient_id, created_at, COUNT(*) AS cnt
FROM transfers
WHERE created_at >= '2024-XX-XX'  -- relevant time window
GROUP BY sender_id, amount, recipient_id, DATE_TRUNC('minute', created_at)
HAVING COUNT(*) > 1;
```
Group by `(sender_id, amount, recipient_id)` within a tight time window (e.g., within 60 seconds of each other). For each group with `cnt > 1`, the second record is the duplicate. Additionally, cross-reference with the payout partner's API/logs to confirm which transfers actually resulted in a disbursement to the recipient.

**Reversal process:**
1. For each duplicate set, verify with the payout partner whether the funds were actually disbursed once or twice.
2. If disbursed twice: initiate a reversal/clawback with the payout partner for the duplicate disbursement, then credit the sender's account for the duplicate amount.
3. If disbursed once: simply delete or soft-delete the duplicate database record and credit the sender for the duplicate debit.
4. Notify each affected customer proactively with a clear explanation and confirmation that their funds have been restored.
5. Log every reversal action in an audit table with the original transfer IDs, reversal reason, and the operator who approved it, to maintain a full audit trail.

---

## AI Assistance Disclosure

AI coding assistance (Claude) was used during the development of this project for code generation and structuring.
