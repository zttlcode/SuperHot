# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

SuperHot is an internal-team content assistant. Members register with an invite code, store their own TikHub API key, and monitor authors on TikTok, Twitter/X, and Douyin. A background worker periodically pulls new posts; users read, mark-unread, copy captions, and download images/videos through the web UI. The frontend is a single-page React app served by the FastAPI backend; media is streamed from platform CDNs on demand and never archived.

## Commands

The launcher (`scripts/run.py`) is the entry point for running the system. The `start.ps1` / `start.sh` wrappers resolve the Python interpreter and run it. On this Windows machine the interpreter is the `SuperHot-dev` Conda env at `D:\anaconda3\envs\SuperHot-dev\python.exe`; `setup.ps1` falls back to `.venv` or `SUPERHOT_PYTHON`. Substitute that path for `python` below.

```powershell
.\setup.ps1       # install backend deps + npm ci + build frontend (first time)
.\start.ps1       # run launcher -> uvicorn API + worker, opens http://127.0.0.1:8765
.\stop.ps1        # request graceful shutdown via .runtime/stop.request
```

```powershell
# backend tests (isolated runtime/db via SUPERHOT_RUNTIME in conftest.py)
python -m pytest backend/tests -q

# offline SDK compatibility gate (never calls a paid TikHub endpoint)
python scripts/sdk_probe.py 2.2.0

# owner utilities (same env as the app)
python scripts/admin.py invite
python scripts/admin.py reset-password --email you@example.com

# consistent SQLite + key + .env backup
python scripts/backup.py
```

```powershell
cd frontend
npm run dev         # Vite dev server on :5173, proxies /api -> http://127.0.0.1:8765
npm run build       # tsc -b && vite build  (also the type check)
npm run format      # prettier
npm run test:browser  # Playwright smoke; see note below
```

`frontend/tests/smoke.cjs` **must point at an isolated QA instance** — it registers test accounts. Start a second instance with `SUPERHOT_RUNTIME`/`DATABASE_URL`/`SUPERHOT_PORT`/`SUPERHOT_INVITE_CODE` overridden, then set `BASE_URL` and `TEST_INVITE_CODE`.

## Architecture

### Three processes, one launcher

`scripts/run.py` is a supervisor. It acquires a per-deployment OS file lock, runs Alembic migrations, then spawns two children and keeps them alive:

- **API** — `uvicorn app.main:app` (serves both the JSON API and the built `frontend/dist`).
- **Worker** — `python -m app.worker` (background monitoring).

The launcher also owns the SDK self-update flow (see below) and restarts either child if it exits unexpectedly. Because the launcher runs migrations, the FastAPI `lifespan` is intentionally empty — never expect the web process itself to migrate the schema. Stop is coordinated through a `.runtime/stop.request` file the launcher polls.

### Backend (`backend/app/`)

Single-process FastAPI app with all HTTP routes defined in `main.py` (auth, settings, monitors, posts, media download, runs, admin). Everything is tenant-scoped: rows carry `owner_id` and are fetched through `owned(...)`/`current_user`, so per-user isolation is enforced in SQL, not just in responses.

Key layers:

- **`config.py`** — loads `.env` (via dotenv), resolves `RUNTIME` (`SUPERHOT_RUNTIME`, default `.runtime/`) and `DATABASE_URL` (default SQLite in `.runtime`). Everything non-code (db, `encryption.key`, logs, locks, release venvs) lives under `.runtime/`.
- **`db.py`** — SQLAlchemy engine/session. SQLite is WAL + foreign keys on; PostgreSQL is wired (`postgresql+psycopg://...`) but untested per the README.
- **`models.py`** — declarative models. `users`, `sessions`, `resolutions` (pending author confirmations), `monitors`, `posts`, `runs`, `worker_status`, `sdk_updates`. Uniqueness: one monitor per `(owner, platform, author_id)`; one post per `(monitor_id, platform_id)`.
- **`security.py`** — auth primitives. HttpOnly session cookie + CSRF token (non-GET requests require `X-CSRF-Token`); `pwdlib`/argon2 password hashing; Fernet encryption of each user's TikHub key (`key_for()`); login throttle; `admin` dependency.
- **`media.py`** — SSRF-guarded streaming proxy. Media URLs must be HTTPS, no credentials, on a per-platform CDN allowlist, and resolve to a global IP; then it streams with a 256 MB cap. It does not store media.
- **`updates.py`** — checks GitHub/PyPI for the latest TikHub SDK release and whether it's eligible (major-version bumps are blocked).

### Platform providers (`backend/app/providers/`)

Each platform is an adapter behind one interface, registered in `registry.py` (`PROVIDERS = {'tiktok': …, 'twitter': …, 'douyin': …}`). All three share the same `TikHubProvider` base (`base.py`), which wraps the `AsyncTikHub` SDK, unwraps its `code`/`data` envelope (`data()`), and normalizes errors into `ProviderError` (with a `permanent` flag for 401/402/403). The adapter contract:

- `resolve(link)` → `{platform, author_id, sec_uid, provider_data, username, nickname, avatar}`
- `list_posts(author_id, provider_data, cursor)` → `(items, next_cursor, more)`
- `detail(identifier)` → a single post dict

`links.py` does local, credential-free URL parsing/validation (never fetches arbitrary user URLs); `share_links.py` bounds the Douyin short-link expansion. `assets.py` defines the stable media identity (`media_id`/`stable_url_id`) and `normalize_assets`/`asset_summaries` — `asset_summaries` deliberately strips raw URLs before sending posts to clients. Post dicts are normalized per platform (`platform_id`, `text`, `kind`, `assets`, `cover`, `post_type` for Twitter quotes/originals, etc.) so the worker and API treat platforms uniformly.

### Worker (`backend/app/worker.py`)

A separate process (one per deployment, enforced by an OS file lock on `.runtime/worker.lock`). An `APScheduler` `AsyncIOScheduler` fires `scan()` every 10s, which:

1. Updates the `worker_status` heartbeat.
2. Claims due monitors with an atomic DB lease (`lease_token`/`lease_until`, `state='running'`) — this is how crashes/restarts recover safely.
3. Runs each monitor in an asyncio task, serialized per owner via `owner_locks`.

`process()` fetches the newest page(s), dedups against known `platform_id`s, marks `is_new` by comparing `published_at` against the monitor's `baseline_at` (first run seeds a historical baseline), persists posts, and on failure applies exponential backoff (`permanent` errors back off 6h). Pagination and pinned-post handling are platform-specific but consumed generically here. Manual "check now" requests are honored via the `manual` flag.

### SDK self-update (launcher)

The web UI only enqueues `sdk_updates` rows (`UpdateJob`). The launcher polls for `queued`/`rollback_queued` jobs, builds the candidate SDK into an isolated venv under `.runtime/releases/<job-id>/`, runs `scripts/sdk_probe.py` (offline compatibility gate that asserts SDK method signatures and parses fixture payloads), then health-checks the new API+worker before switching and writing `previous-release.json` for rollback. All install argv is fixed and the target version is verified against the update check before anything runs.

### Frontend (`frontend/src/`)

React 19 + TypeScript + Tailwind CSS 4 + Vite + `motion`. The entire UI lives in one large `App.tsx` (~2600 lines) — auth, settings, monitors, content feed, media download, admin panel are all there; there is no router or component library beyond `lucide-react` icons. `api.ts` is a thin typed `fetch` wrapper that injects `X-CSRF-Token` on non-GET calls and dispatches a `session-expired` event on 401. The Vite build outputs to `frontend/dist`, which FastAPI mounts and serves same-origin (session cookies are HttpOnly, so the dev proxy and prod share one origin).

## Conventions and gotchas

- **Don't run migrations from the web process.** Schema changes go through Alembic (`backend/migrations/`), applied by the launcher at startup.
- **Never commit `.env` or `.runtime/`** (both gitignored). Real TikHub keys are user-entered at runtime and stored Fernet-encrypted; do not add keys to code, tests, or logs.
- **Tests never call paid TikHub endpoints.** Backend tests monkeypatch the provider registry (`conftest.py`) and use fixtures in `backend/tests/fixtures/`; `sdk_probe.py` asserts offline against those fixtures.
- **Adding a platform** means a new adapter in `backend/app/providers/`, a `registry.py` entry, link detection in `links.py`, CDN allowlists in `media.py`, and a `platform` value that flows through `Monitor.platform`/`Post`/frontend types.
- **Timestamps** are Unix seconds (`time.time()`); the frontend renders them in the user's IANA timezone.
- `scripts/tiktok_download.py` is a standalone `yt-dlp` utility unrelated to the in-app download path (which goes through `/api/posts/.../download` → `media.py`).
