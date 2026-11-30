# SMAX — Code Map (Feature → File Lookup)

Quick reference for "which file do I edit for X?". For deep architecture/data-flow, see [`PROJECT_DOCUMENT.md`](PROJECT_DOCUMENT.md). This file is just a lookup table.

Each backend feature follows the same 4-file pattern:
`api/routers/<name>.py` (HTTP endpoints) → `api/services/<name>_service.py` (business logic) → `shared/schemas/<name>.py` (Pydantic request/response models) → raw SQL against PostgreSQL (no ORM, see `shared/database.py`).

---

## 1. How things run

| Process | Command | Port | Notes |
|---|---|---|---|
| API + Bot server | `uvicorn api.main:app --reload` (from `backend/`) | 8000 | **This is the real server.** `api/main.py` mounts both the REST API routers AND `bot_router` (Twilio/browser-test/SIP WebSockets, internal session endpoints) on the same app/port. |
| Celery worker | `celery -A api.celery_app worker --concurrency=2 -P solo` (from `backend/`) | — | Runs post-call GPT analysis (`api/tasks/analysis.py`) |
| Frontend | `npm run dev` (from `smax_frontend/`) | 3000 | Next.js 15 dev server |
| Redis | Docker (`redis:7-alpine`) | 6379 | Celery broker + live-transcript pub/sub |
| Asterisk (optional, SIP only) | Docker Compose | 5060/UDP, 8088/TCP | Only needed if testing on-prem SIP calls |

**⚠️ Gotcha:** [`start.bat`](../start.bat) also launches `uvicorn bot.main:app --port 8001`. [`bot/main.py`](../backend/bot/main.py) is a **standalone duplicate** that mounts only `bot_router` on its own app — it is NOT used by the combined architecture described in `PROJECT_DOCUMENT.md` (where bot routes live on 8000 inside `api.main:app`). If Twilio/browser-test calls aren't working, check which port your webhooks/`BOT_PUBLIC_URL` actually point at — don't assume 8001 is live or needed. `start.bat` also references a `frontend/` folder that doesn't exist (actual folder is `smax_frontend/`) — the frontend line in `start.bat` is broken and must be started manually.

Environment variables: `backend/.env` (see table in `PROJECT_DOCUMENT.md` §3). Frontend: `smax_frontend/.env.local`.

---

## 2. Backend feature map

| Feature | Router (HTTP endpoints) | Service (logic) | Schema | Notes |
|---|---|---|---|---|
| Auth (login/register/refresh/logout) | `api/routers/auth.py` | `api/services/auth_service.py` | `shared/schemas/auth.py` | JWT via `python-jose`, bcrypt via `passlib` |
| Organization / members | `api/routers/org.py` | `api/services/org_service.py` | `shared/schemas/org.py` | |
| SMAX API keys | `api/routers/keys.py` | `api/services/keys_service.py` | `shared/schemas/keys.py` | Platform-issued `smax_...` keys |
| 3rd-party provider keys | `api/routers/provider_keys.py` | `api/services/provider_keys_service.py` | `shared/schemas/provider_keys.py` | AES via `api/services/encryption.py` |
| Agents (AI voice agent config) | `api/routers/agents.py` | `api/services/agents_service.py` | `shared/schemas/agents.py` | Includes voice-sample preview + GPT prompt-improve |
| Skills (tool node-graphs) | `api/routers/skills.py` | `api/services/skills_service.py` | `shared/schemas/skills.py` | Node-graph JSON (`nodes`/`edges`) |
| Knowledge bases | `api/routers/knowledge_bases.py` | `api/services/knowledge_bases_service.py` | `shared/schemas/knowledge_bases.py` | **Backend-only — no frontend UI yet** |
| Calls (list/detail/outbound/end) | `api/routers/calls.py` | `api/services/calls_service.py` | `shared/schemas/calls.py` | |
| Phone numbers | `api/routers/phone_numbers.py` | `api/services/phone_numbers_service.py` | `shared/schemas/phone_numbers.py` | |
| Telephony providers (Twilio/SIP) | `api/routers/telephony.py` | `api/services/telephony_service.py` | `shared/schemas/telephony.py` | |
| SIP configs / Asterisk status | `api/routers/sip.py` | `api/services/sip_service.py` | `shared/schemas/sip.py` | ARI client in `api/services/asterisk_ari.py` |
| Webhooks (Twilio voice/status) | `api/routers/webhooks.py` | — (calls into calls/bot logic directly) | — | No `/api/v1` prefix |
| WebSocket (live transcript) | `api/routers/ws.py` | — | — | `WS /ws/calls/{call_id}/live` |
| Analytics (charts, KPIs) | `api/routers/analytics.py` | `api/services/analytics_service.py` | — | Powers `/dashboard/reports` |
| Governance / QA | `api/routers/governance.py` | `api/services/governance_service.py` | — | Powers `/dashboard/governance` |
| Reports (dashboard summary) | `api/routers/reports.py` | — | — | Powers main `/dashboard` |
| Post-call GPT analysis | — (Celery task) | `api/tasks/analysis.py` + `api/services/analysis_service.py` | `shared/schemas/analysis.py` | Triggered on call end or `/governance/run-audit` |
| Email (invites etc.) | — | `api/services/email_service.py` | — | |
| DB connection pool | — | `shared/database.py` | — | psycopg2, raw SQL, context-managed connections |
| Redis client | — | `shared/redis_client.py` | — | Pub/sub for live transcripts, Celery broker |
| Settings / env vars | — | `shared/config.py` | — | pydantic settings, reads `backend/.env` |
| DB migrations | — | `migrations/00X_*.sql` + `migrations/run_migration.py` | — | Manually numbered, no ORM/Alembic |

### Bot / real-time audio pipeline (`backend/bot/`)

| Feature | File |
|---|---|
| WebSocket routes (Twilio media, SIP media, browser-test, internal session start/end) | `bot/routes.py` |
| In-memory session state (`call_id → CallSession`) | `bot/session_manager.py` |
| Builds the Pipecat pipeline (STT→LLM→TTS or Realtime) | `bot/pipeline_factory.py` |
| SIP/Asterisk signaling (ARI) | `bot/sip_handler.py`, `bot/sip_cache.py` |
| Asterisk AudioSocket TCP server (port 9093) | `bot/transports/asterisk_audiosocket.py` |
| Asterisk RTP transport | `bot/transports/asterisk_rtp.py` |
| Twilio Media Streams helper | `bot/transports/twilio_helper.py` |
| Browser test transport (raw WebSocket audio) | `bot/browser_handler.py` |
| Skill execution mid-call (LLM function calling) | `bot/processors/skill_executor.py` |
| Call recording (WAV → Supabase) | `bot/processors/audio_recorder.py` |
| Per-turn logging + Redis pub/sub for live transcript | `bot/processors/session_logger.py` |
| Latency/token metrics | `bot/processors/metrics_collector.py` |
| Sarvam STT/TTS wrappers (Indian languages) | `bot/processors/sarvam_stt.py`, `bot/processors/sarvam_tts.py` |
| RAG / knowledge-base retrieval mid-call | `bot/processors/rag_processor.py` |
| Standalone duplicate bot server (see gotcha above) | `bot/main.py` |

---

## 3. Frontend feature map

Next.js App Router. Each dashboard feature = one route folder in `app/dashboard/` + supporting components in `components/modules/`.

| Feature | Page route | Page file | Supporting components |
|---|---|---|---|
| Login | `/login` | `app/login/page.tsx` | |
| Register | `/register` | `app/register/page.tsx` | |
| Dashboard home (KPIs) | `/dashboard` | `app/dashboard/page.tsx` | `components/modules/KpiCard.tsx` |
| AI Agents list/create/edit | `/dashboard/assistants` | `app/dashboard/assistants/page.tsx` + `assistants/new/` | |
| Skills library + node-graph editor | `/dashboard/skills` | `app/dashboard/skills/page.tsx` + `skills/editor/` | `components/modules/skills/FlowPreview.tsx` (uses `@xyflow/react`) |
| Telephony (Twilio/SIP, phone numbers) | `/dashboard/telephony` | `app/dashboard/telephony/page.tsx` | |
| Call transcripts / recordings / analysis | `/dashboard/transcripts` | `app/dashboard/transcripts/page.tsx` | |
| Analytics/reports charts | `/dashboard/reports` | `app/dashboard/reports/page.tsx` | `components/modules/reports/CallVolumeChart.tsx`, `ReportsCharts.tsx`, `shared.tsx` (Recharts) |
| LLM trace viewer | `/dashboard/traces` | `app/dashboard/traces/page.tsx` | `components/modules/traces/TraceCard.tsx` |
| Governance / QA dashboard | `/dashboard/governance` | `app/dashboard/governance/page.tsx` | |
| Browser voice test call | `/dashboard/test` | `app/dashboard/test/page.tsx` | `components/modules/test/Waveform.tsx` |
| Org members management | `/dashboard/members` | `app/dashboard/members/page.tsx` | |
| Settings (provider keys, API keys, profile) | `/dashboard/settings` | `app/dashboard/settings/page.tsx` | |
| Sidebar / top nav / theme | (all dashboard pages) | `app/dashboard/layout.tsx` | `components/layout/Sidebar.tsx`, `Topbar.tsx`, `ThemeToggle.tsx`, `HexLogoMark.tsx`, `NavigationProgress.tsx` |
| Generic UI primitives (buttons, dialogs, etc.) | — | — | `components/ui/` (Radix-based, shadcn-style) |

### Frontend shared logic (`smax_frontend/lib/`)

| Concern | File |
|---|---|
| Typed API client, auto token refresh/401 handling | `lib/api.ts` |
| Auth React context (`user`, `login`, `logout`) | `lib/auth-context.tsx` |
| Route protection (redirect to `/login`) | `middleware.ts` (checks `smax_auth` cookie) |
| Error formatting helpers | `lib/errors.ts` |
| Placeholder/demo data | `lib/dummy-data.ts` |
| Misc utils (`cn()` classname merge, etc.) | `lib/utils.ts` |

---

## 4. "I need to change X" — quick index

| If the ask is... | Start here |
|---|---|
| Change what fields an Agent has / how it's configured | Backend: `shared/schemas/agents.py`, `api/services/agents_service.py`, migration for new DB columns. Frontend: `app/dashboard/assistants/` |
| Add a new REST endpoint | Add to the matching `api/routers/<x>.py`, wire logic in `api/services/<x>_service.py`, register router in `backend/api/main.py` if it's a new domain |
| Change a skill/tool node type (e.g. add a new node kind) | `backend/bot/processors/skill_executor.py` (execution) + frontend `app/dashboard/skills/editor/` + `components/modules/skills/FlowPreview.tsx` (UI) |
| Fix/adjust call latency or token metrics | `backend/bot/processors/metrics_collector.py`, DB columns on `calls`/`call_turns` (see migrations `007`, `008`) |
| Change post-call AI analysis prompt/output fields | `api/services/analysis_service.py`, `api/tasks/analysis.py`, `shared/schemas/analysis.py` |
| Add/modify an analytics chart | Backend: `api/services/analytics_service.py` + `api/routers/analytics.py`. Frontend: `app/dashboard/reports/page.tsx` + `components/modules/reports/` |
| Twilio call not connecting | `api/routers/webhooks.py` → `bot/routes.py` → `bot/transports/twilio_helper.py` |
| SIP/Asterisk call issue | `api/services/asterisk_ari.py`, `bot/sip_handler.py`, `bot/transports/asterisk_audiosocket.py` |
| Auth/login/JWT issue | `api/services/auth_service.py` (backend), `lib/auth-context.tsx` + `lib/api.ts` (frontend) |
| DB schema change | Add a new numbered file in `backend/migrations/`, run via `migrations/run_migration.py` |
| New env var needed | Add to `backend/shared/config.py` (Settings class) and `backend/.env` / `.env.example` |

---

*Generated as a manual-edit lookup aid. For system design, data flow, and DB schema detail, see [`PROJECT_DOCUMENT.md`](PROJECT_DOCUMENT.md).*
