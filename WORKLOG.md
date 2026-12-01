# WORKLOG — AI API Verification Platform

Last updated: 2026-12-01
Maintainer handoff notes. **Written in English so the next AI agent can continue without re-discovery.**

---

## 1. What this project is

The codebase was implemented from the Korean design document `계획서 1.txt` (keep it in the repo; it is the source of truth for intended scope).

Goal: replace "paste an API key every time" with a small local platform that:

- stores provider API keys (encrypted) with labels and an optional custom `base_url`,
- verifies a key (auth + model access),
- calls chat models across providers (OpenAI / Anthropic / Gemini / any OpenAI-compatible endpoint),
- measures latency, token usage and estimated cost,
- supports SSE streaming,
- persists every call attempt (success and failure) in SQLite,
- ships a single-page UI with three tabs: Keys, Test, History.

Stack: Python 3.14 + FastAPI + SQLModel/SQLite + httpx + cryptography (Fernet) + vanilla JS/HTML.

---

## 2. Current state (verified working)

- App runs locally at `http://127.0.0.1:8010` (`uvicorn main:app --host 127.0.0.1 --port 8010`).
- A background server may already be running from the previous session; check before starting another one.
- `verifier.db` is created automatically on startup (git-ignored).
- One real key is registered in the local DB (NOT in the repo):
  - label `元流 YuanFlow`, provider `custom`, `base_url = https://yuanchengqu.com/v1`, `is_default = true`.
  - The raw key exists **only** as a Fernet ciphertext inside `verifier.db`.
- Real-provider verification and a real chat call were executed successfully (see §6).
- Desktop shortcut + custom icon were created for Windows (see §5.4).

---

## 3. Repository layout

```
main.py                  FastAPI app, request schemas, all endpoints
database.py              SQLite engine + get_session dependency
models.py                ApiKey, CallLog (SQLModel tables)
crypto.py                Fernet encryption (HKDF from SECRET_KEY) + masking
pricing.py               per-provider/model rate table + cost calculation
providers/
  base.py                BaseProvider ABC, CallResult, Usage, ProviderError
  openai_provider.py     OpenAI + generic OpenAI-compatible (custom base_url)
  anthropic_provider.py  Anthropic Messages API
  gemini_provider.py     Gemini Generative Language API
  __init__.py            PROVIDER_CLASSES + create_provider()
static/index.html        Three-tab UI (keys / test / history), no build step
assets/app.ico           Windows shortcut icon (multi-size)
assets/app-icon.png      Icon source rendered at 512px
scripts/open_when_ready.ps1   Waits for the port, then opens the browser (-NoOpen supported)
scripts/create_shortcut.ps1   Recreates the desktop shortcut (UTF-8 BOM required for PS 5.1)
run_app.cmd              Windows launcher: venv check, pip install, port check, server start
requirements.txt         Runtime dependencies
README.md                Short usage/API summary (Korean)
WORKLOG.md               This file
```

---

## 4. How to run / develop

```bash
# dependencies (venv already exists in the workspace)
py -3.14 -m venv .venv
./.venv/Scripts/python -m pip install -r requirements.txt

# run
./.venv/Scripts/python -m uvicorn main:app --host 127.0.0.1 --port 8010
```

- Open `http://127.0.0.1:8010`.
- `SECRET_KEY` env var is optional in development: if missing, `crypto.py` generates `.secret_key`
  (git-ignored) on first use. **Changing `SECRET_KEY` makes all stored keys undecryptable.**
- `Pillow` is installed in the venv but is NOT a runtime dependency; it was only used to build
  `assets/app.ico`. Do not add it to `requirements.txt` unless the icon pipeline becomes runtime code.

### API endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/` | UI |
| GET | `/meta` | provider labels, model catalog, default base URLs |
| GET | `/keys` | list keys (masked) |
| POST | `/keys` | create key (label, provider, api_key, base_url, is_default) → 201 |
| PATCH | `/keys/{id}` | update label / base_url / is_default |
| DELETE | `/keys/{id}` | delete key |
| POST | `/keys/{id}/verify` | provider `validate()` (auth + model listing) |
| POST | `/test` | one non-stream call; writes CallLog; returns text, usage, latency, cost, priced |
| POST | `/test/stream` | SSE tokens (`data: {"token": ...}`), ends with `{"done": true, ...}` or `{"error": ...}` |
| GET | `/history?limit=50` | recent call logs (1..500) |

---

## 5. Implementation decisions & gotchas

### 5.1 Providers use raw REST (httpx), not official SDKs

The plan's snippets called SDK methods that do not exist (`Anthropic.models.list()`) or are deprecated
(`google-generativeai`). All three providers therefore talk HTTP directly, which also unifies error
handling and SSE parsing:

- OpenAI/custom: `POST {base}/chat/completions` (base default `https://api.openai.com/v1`).
- Anthropic: `POST https://api.anthropic.com/v1/messages`, header `anthropic-version: 2023-06-01`,
  key in `x-api-key`.
- Gemini: `POST {base}/models/{model}:generateContent|:streamGenerateContent?alt=sse`,
  key in `x-goog-api-key` (base default `https://generativelanguage.googleapis.com/v1beta`).

`provider == "custom"` is routed to `OpenAIProvider`; only `base_url` changes.

### 5.2 Cost calculation

- `pricing.py` holds 1M-token USD rates; `find_rate()` supports exact match, date suffixes,
  provider prefixes (`openai/gpt-4o`), and, for `custom`, a lookup across all provider tables.
- Unknown model ⇒ `cost_usd = 0` and `/test` returns `"priced": false`.

### 5.3 Persistence details

- `CallLog` stores `key_label` in addition to `key_id`, so history remains readable after key deletion
  (SQLite FK enforcement is off by default; do not rely on cascade behavior).
- Streaming calls are logged with 0 tokens / 0 cost because most providers do not report usage in SSE.
- `/test/stream` opens a fresh SQL session inside the generator (the request-scoped session is closed
  by then). Keep that pattern when editing.

### 5.4 Windows launcher / shortcut

- Shortcut: `%USERPROFILE%\Desktop\AI API 검증 도구.lnk` → `run_app.cmd`, window style 7 (minimized),
  icon `assets/app.ico,0`.
- `run_app.cmd` must stay **CRLF** and contains `chcp 65001 >nul`; a previous edit accidentally turned
  `>nul` into `>/dev/null` (shell path conversion). Do not reintroduce that.
- `scripts/create_shortcut.ps1` must keep its **UTF-8 BOM** because Windows PowerShell 5.1 otherwise
  misreads the Korean shortcut name. It resolves paths from `$PSScriptRoot` (no absolute literals).

---

## 6. Verification already performed

### 6.1 Endpoint smoke test (all passed)

Key create (201, key returned masked as `first7...last4`), list, PATCH default/label, verify failure path against a
dead local port (`valid=false`, connection error surfaced), `/test` 400 with logged failure,
custom provider without `base_url` ⇒ 422, `/test/stream` error event, delete, history label survives
deletion, UI `/` returns 200 HTML.

### 6.2 Real provider test — `yuanchengqu.com` (YuanFlow relay)

- `POST /keys/1/verify` ⇒ valid; `/models` returns e.g. `YL-GLM-5.3-Flash`, `YL-GLM-5.3`, `YL-Mimo-Flash`.
- Non-stream, model `YL-DeepSeek-V4.1-Flash`, `max_tokens=256`:
  - 200 OK, 41 prompt / 68 completion tokens, 1755 ms, Korean answer returned.
  - `cost_usd = 0`, `priced = false` (no rate for `YL-*` models).
- Stream, same model:
  - `max_tokens=512` ⇒ 0 characters of content (see §7.1).
  - `max_tokens=1024` and `4096` ⇒ content `12345` streamed, done event after ~2.0 s.
- History has multiple rows from these calls.

### 6.3 What was NOT verified

- No browser click-through of the UI (only HTTP 200 + HTML delivery were checked).
- Streaming observed only through raw client scripts, not through the UI.
- Double-clicking the desktop shortcut was not exercised; only the port-check branch and
  `open_when_ready.ps1 -NoOpen` were tested.
- Anthropic and Gemini provider code paths were never executed with real keys.
- No automated test suite exists.

---

## 7. Known issues and remaining work (priority order)

1. **Reasoning models produce empty streamed answers at low `max_tokens`.**
   The YuanFlow DeepSeek model streams `delta.reasoning_content` before `delta.content`; the app ignores
   reasoning, and those tokens consume the budget. Result: `max_tokens=512` ⇒ empty output, no error.
   Options (pick one, then test): (a) surface reasoning as a separate SSE event (e.g.
   `{"reasoning": "..."}`) and show it dimmed above the answer; (b) raise the UI/`TestRequest` default to
   1024–2048; (c) auto-retry once with a doubled budget when zero content arrives.
2. **No pricing for relay/`YL-*` models**, so cost shows `0` / "단가 없음". Add rates to `pricing.py` or
   add a per-key/per-model custom rate table. Keep the "priced" flag honest.
3. **Streaming usage/cost is not captured.** Possible per provider: OpenAI `stream_options.include_usage`,
   Anthropic `message_start`/`message_delta` usage, Gemini `usageMetadata` chunks. If implemented, keep
   compatibility with relays that reject unknown fields (make `include_usage` opt-in).
4. **No auth on the local API.** Any local process can list keys (masked) and spend them via `/test`.
   Binding to `127.0.0.1` is the only protection. Consider a startup token if scope grows.
5. **No automated tests.** Add `pytest` + `httpx.ASGITransport`, monkeypatch provider classes, and use a
   temp SQLite file. Cover: masking, 404s, 422 validation, cost math/prefix matching, PDF/stream parsing,
   history persistence, and decryption failure when `SECRET_KEY` changes.
6. **Model selection is static.** UI uses `MODEL_CATALOG`; it does not call `/models` per key, so custom
   relays require typing model names. `/meta` could return live models per key, cached.
7. **Key rotation is delete + recreate** — PATCH cannot replace the secret. Add `PUT /keys/{id}/secret`
   if needed (never return the raw key).
8. **`/test/stream` has no client-disconnect cancellation.** If the browser closes, the upstream stream
   keeps running until the generator is garbage-collected. Consider `request.is_disconnected()` checks.
9. **Single global `SECRET_KEY`** with no rotation/migration path; changing it breaks all rows (surfaced as
   HTTP 400 "복호화 실패" in the UI). Document or add a re-encryption migration.
10. **Push to GitHub is pending** — the local repository has no remote configured. See §8.

---

## 8. Git / remote status

- The workspace started as a plain folder (no `.git`). A repository was initialized at handoff time.
- `.gitignore` excludes `.venv/`, `__pycache__/`, `verifier.db`, `.secret_key`, `.env`, `.freebuff/`.
- **No git remote and no `gh` CLI are available**, so the handoff commit could not be pushed.
  To publish: create an empty GitHub repo, then

  ```bash
  git remote add origin <repo-url>
  git push -u origin main
  ```

- Never commit `verifier.db`, `.secret_key`, `.env`, or any provider key. Before pushing, run
  `git grep -n "<known-key-prefix>"` to confirm no secret was staged.

---

## 9. Suggested next steps

1. Fix §7.1 (reasoning stream) and add `YL-*` pricing entries (§7.2) — these are the two gaps a user of
   the registered YuanFlow key will hit immediately.
2. Add pytest coverage (§7.5) before further refactoring.
3. Configure the GitHub remote, push, and confirm the repo is clean (`git status`).
4. Then re-run the real-provider test through the UI (not just HTTP) and confirm the desktop shortcut
   launches the server with the expected icon.
