# SMAX — Scalable Multi-Agent AI Voice System
## Comprehensive Project Document

---

## 1. Project Overview

**Name:** SMAX (Scalable Multi-Agent AI Voice System)

**Purpose:** SMAX is a full-stack, multi-tenant SaaS platform that lets organizations build, deploy, and monitor AI-powered voice assistants that can hold real-time phone conversations. A human calls a phone number (or a call is initiated outbound), and a configured AI agent answers, speaks, listens, and performs actions — all in real time. The platform handles the full lifecycle: agent configuration, call routing, real-time audio processing, post-call analysis, and a governance dashboard.

**Core Value:**
- No-code/low-code voice AI agent builder with a visual skill editor
- Multi-transport support: WebRTC (browser test), Twilio (PSTN), SIP/Asterisk (on-prem PBX)
- Two AI engine modes: Pipeline (STT → LLM → TTS) and Realtime (OpenAI Realtime API — multimodal voice-to-voice)
- Full observability: per-turn latency, token usage, LLM traces, post-call GPT analysis
- Governance/QA layer: quality scores, agent error detection, escalation alerts

---

## 2. High-Level Architecture

```
┌─────────────────────────────────────────────────────────────────────┐
│                        SMAX Platform                                │
│                                                                     │
│  ┌──────────────┐   ┌─────────────────────────────────────────┐  │
│  │  Frontend    │   │         API + Bot Server                │  │
│  │  Next.js 15  │◄──│         FastAPI :8000                   │  │
│  │  React 19    │   │  REST API · JWT Auth · Audio Pipelines  │  │
│  │  Port 3000   │   │  WebSocket Handler · Webhooks           │  │
│  └──────────────┘   └─────────────────────────────────────────┘  │
│                              │                        │             │
│                         ┌────▼────┐           ┌──────▼──────┐      │
│                         │ Celery  │           │  Pipecat-AI │      │
│                         │ Worker  │           │  STT/LLM/TTS│      │
│                         │ (Redis) │           │  Pipeline   │      │
│                         └────┬────┘           └─────────────┘      │
│                              │                                      │
│              ┌───────────────▼──────────────────┐                  │
│              │        PostgreSQL (Supabase)       │                  │
│              └───────────────────────────────────┘                  │
│                                                                     │
│  External Services:                                                 │
│  • Twilio (PSTN telephony, outbound calls, inbound webhooks)        │
│  • Asterisk ARI (SIP/PBX integration via AudioSocket TCP)           │
│  • OpenAI (LLM: GPT-4o, Realtime API, post-call GPT-4o-mini)       │
│  • Deepgram (STT — default for pipeline mode)                       │
│  • ElevenLabs (TTS — default for pipeline mode)                     │
│  • Sarvam AI (Indian language STT/TTS — Saarika v2.5 / Bulbul v3)  │
│  • Supabase Storage (file uploads — call recordings)                │
│  • Redis (Celery broker, pub/sub for live transcripts)              │
└─────────────────────────────────────────────────────────────────────┘
```

### Service Breakdown

| Service | Port | Technology | Role |
|---------|------|-----------|------|
| Frontend | 3000 | Next.js 15, React 19, TypeScript | Management UI |
| API + Bot Server | 8000 | FastAPI, Python, Pipecat | REST API, Auth, DB, Webhooks, Audio Pipelines, WebSockets |
| Celery Worker | — | Celery + Redis | Post-call analysis background tasks |
| Redis | 6379 | Redis 7 Alpine | Celery broker, live transcript pub/sub |
| Asterisk | 5060/UDP, 8088/TCP | Asterisk PBX | SIP signaling for on-prem telephony |

---

## 3. Deployment Setup

### Docker Compose Services

```yaml
services:
  api:       # uvicorn api.main:app --port 8000 (API + Bot combined)
  redis:     # redis:7-alpine
  asterisk:  # andrius/asterisk (SIP on 5060/UDP, ARI on 8088/TCP)
```

### Startup (start.bat / start.sh)

Three processes are started:
1. **API + Bot Server** — `uvicorn api.main:app --port 8000 --reload` (bot routes mounted on the same FastAPI app)
2. **Celery Worker** — `celery -A api.celery_app worker --concurrency=2 -P solo`
3. **Frontend** — `npm run dev` (port 3000)

### Environment Variables (.env)

| Variable | Purpose |
|----------|---------|
| `DATABASE_URL` | PostgreSQL connection (Supabase) |
| `REDIS_URL` | Redis broker URL |
| `SECRET_KEY` | JWT signing secret (min 32 chars) |
| `ENCRYPTION_KEY` | AES key for provider key encryption (min 32 chars) |
| `SUPABASE_URL` / `SUPABASE_ANON_KEY` | Supabase for file storage |
| `OPENAI_API_KEY` | LLM (GPT-4o) + post-call analysis (GPT-4o-mini) + prompt improvement |
| `DEEPGRAM_API_KEY` | Speech-to-Text (default STT provider) |
| `ELEVENLABS_API_KEY` | Text-to-Speech (default TTS provider) |
| `SARVAM_API_KEY` | Indian language STT/TTS |
| `TWILIO_ACCOUNT_SID` / `TWILIO_AUTH_TOKEN` | Twilio telephony |
| `API_PUBLIC_URL` | Public URL for Twilio webhooks (ngrok in dev) |
| `BOT_PUBLIC_URL` | Public URL for Twilio WebSocket streaming |
| `ASTERISK_HOST` / `ASTERISK_ARI_PORT` | Asterisk ARI connection |
| `ASTERISK_AUDIOSOCKET_PORT` | TCP port (9093) for Asterisk AudioSocket |

---

## 4. Database Schema

All tables live in PostgreSQL (hosted on Supabase). UUIDs are used for all primary keys. The `pgcrypto` extension provides `gen_random_uuid()`.

### Core Tables

**`organizations`**
- `id` UUID PK
- `name` TEXT
- `slug` TEXT UNIQUE
- `created_at` TIMESTAMPTZ

**`users`**
- `id` UUID PK
- `org_id` UUID FK → organizations
- `email` TEXT UNIQUE
- `password_hash` TEXT (bcrypt)
- `role` TEXT: `admin` | `member`
- `first_name`, `last_name` TEXT
- `created_at` TIMESTAMPTZ

**`refresh_tokens`**
- `id`, `user_id` FK → users
- `token_hash` TEXT (SHA-256 of the opaque UUID token)
- `expires_at` TIMESTAMPTZ

**`api_keys`** (SMAX platform API keys, prefix `smax_`)
- `id`, `org_id` FK → organizations
- `name` TEXT, `key_hash` TEXT
- `last_used_at` TIMESTAMPTZ

**`provider_keys`** (encrypted 3rd-party API keys per org)
- `id`, `org_id` FK → organizations
- `provider` TEXT (e.g. `openai`, `deepgram`, `elevenlabs`, `daily`, `sarvam`)
- `encrypted_key` TEXT (AES encrypted)

### Agent & Skill Tables

**`agents`** — central config for each AI voice agent
- `id`, `org_id` FK → organizations
- `name` TEXT
- `engine_mode` TEXT: `pipeline` | `realtime`
- `stt_provider` TEXT (e.g. `deepgram`, `sarvam:saarika:v2.5`)
- `tts_provider` TEXT (e.g. `elevenlabs`, `sarvam`)
- `language` TEXT BCP-47 (e.g. `en-US`, `hi-IN`, `en-IN`)
- `llm_provider` TEXT, `llm_model` TEXT (e.g. `openai`, `gpt-4o`)
- `speaker` TEXT (voice ID/name for TTS)
- `system_prompt` TEXT
- `greeting` TEXT (agent's opening line)
- `who_speaks_first` TEXT: `agent` | `user`
- `agent_role` TEXT, `agent_goal` TEXT (used for prompt improvement)
- `realtime_model` TEXT (for OpenAI Realtime mode, e.g. `gpt-4o-realtime-preview`)
- `realtime_voice` TEXT (e.g. `alloy`, `echo`, `shimmer`)
- `realtime_provider` TEXT
- `call_recording_enabled` BOOLEAN
- `pronunciation_rules` JSONB (word → phonetic replacement map)
- `dynamic_variables` JSONB (runtime variable substitutions)
- `elevenlabs_agent_id` TEXT (for ElevenLabs conversational AI)
- `voice_settings` JSONB
- `is_active` BOOLEAN
- `updated_by` UUID FK → users
- `created_at`, `updated_at` TIMESTAMPTZ

**`skills`** — visual node-graph tool definitions (LLM function-calling tools)
- `id`, `org_id` FK → organizations
- `name` TEXT
- `nodes` JSONB (array of node objects: trigger, http, transform, condition, setvar, respond)
- `edges` JSONB (connectivity between nodes)
- `updated_by` UUID FK → users

**`agent_skills`** — many-to-many junction: agents ↔ skills
- `agent_id`, `skill_id` (composite PK)

### Telephony Tables

**`phone_numbers`**
- `id`, `org_id`, `agent_id` FK → agents (nullable)
- `number` TEXT
- `provider` TEXT: `twilio` | `sip`
- `twilio_sid` TEXT, `sip_uri` TEXT

**`sip_configs`**
- `id`, `org_id` FK → organizations
- `name` TEXT, `asterisk_host` TEXT, `asterisk_ari_port` INT
- `ari_user` TEXT, `ari_password` TEXT (encrypted)
- `agent_id` FK → agents (nullable)
- `is_active` BOOLEAN

### Call Tracking Tables

**`calls`**
- `id` UUID PK
- `org_id`, `agent_id` FK (nullable), `phone_number_id` FK (nullable)
- `transport` TEXT: `webrtc` | `twilio` | `sip`
- `direction` TEXT: `inbound` | `outbound`
- `status` TEXT: `initiated` | `ringing` | `active` | `ended` | `failed`
- `caller_number`, `callee_number` TEXT
- `started_at`, `ended_at` TIMESTAMPTZ
- `duration_seconds` INT
- `recording_url` TEXT
- `outcome` TEXT: `resolved` | `escalated` | `dropped`
- `total_prompt_tokens`, `total_completion_tokens` INT
- `total_stt_chars`, `total_tts_chars` INT
- `avg_response_latency_ms`, `avg_stt_ttfb_ms`, `avg_llm_ttfb_ms`, `avg_tts_ttfb_ms` INT
- `call_turns_count` INT
- `rt_input_audio_tokens`, `rt_input_text_tokens`, `rt_output_audio_tokens`, `rt_output_text_tokens` INT (Realtime mode)
- `cost_estimate` FLOAT

**`call_turns`** — per-utterance observability
- `id`, `call_id` FK → calls
- `turn_index` INT
- `speaker` TEXT: `user` | `agent`
- `text` TEXT (transcribed speech)
- `stt_latency_ms`, `llm_latency_ms`, `tts_latency_ms` INT
- `tokens_used`, `prompt_tokens`, `completion_tokens` INT
- `llm_model` TEXT, `llm_messages` JSONB
- `timestamp` TIMESTAMPTZ

**`call_analysis`** — GPT-4o-mini post-call evaluation
- `id`, `call_id` UUID UNIQUE FK → calls
- `summary` TEXT
- `sentiment` TEXT: `positive` | `neutral` | `negative`
- `sentiment_start`, `sentiment_end` TEXT
- `customer_intent` JSONB array (up to 4 labels)
- `goal_completed` BOOLEAN, `goal_completion_reason` TEXT
- `call_outcome` TEXT: `resolved` | `unresolved` | `escalated` | `abandoned`
- `quality_score` INT 1–10, `quality_reason` TEXT
- `follow_up_required` BOOLEAN, `follow_up_action` TEXT
- `agent_errors` JSONB array
- `key_info` JSONB `{customer_issue, resolution, follow_up_required, follow_up_action}`
- `topic_category` TEXT: `billing` | `technical` | `complaint` | `general` | `inquiry` | `other`

---

## 5. Authentication & Authorization

### Authentication Flow
- **Registration:** Creates an organization + admin user atomically. Returns access + refresh token pair.
- **Login:** Email/password (bcrypt verify). Returns access + refresh token pair.
- **Access Token:** JWT (HS256), short-lived (15 min default). Payload: `{sub: user_id, org_id, role, exp, iat}`.
- **Refresh Token:** Opaque UUID stored as SHA-256 hash in DB, 7-day expiry.
- **Logout:** Deletes refresh token hash from DB.
- **Middleware:** `HTTPBearer` — `Authorization: Bearer <token>`. Supports both JWT and SMAX API keys (prefix `smax_`).

### Authorization Roles
- `admin`: Full access to all org resources (agents, skills, calls, analytics, governance, settings).
- `member`: Read-only access to org info and members list. Can view dashboard summary.

### API Key Auth
- SMAX-issued API keys (prefix `smax_`) stored as bcrypt hashes. Accepted anywhere a JWT Bearer token is accepted.

### Provider Key Encryption
- Third-party API keys stored encrypted using AES-256-GCM with the `ENCRYPTION_KEY` env var. Decrypted in-memory only when starting a call pipeline.

---

## 6. API Endpoints Reference

All REST endpoints are prefixed `/api/v1`. WebSocket endpoints have no prefix.

### Auth (`/api/v1/auth`)
| Method | Path | Auth | Description |
|--------|------|------|-------------|
| POST | `/auth/register` | None | Register org + admin user |
| POST | `/auth/login` | None | Login, returns token pair |
| POST | `/auth/refresh` | None | Get new access token |
| DELETE | `/auth/logout` | Bearer | Invalidate refresh token |
| GET | `/auth/me` | Bearer | Get current user + org info |
| PATCH | `/auth/me` | Bearer | Update first/last name |
| POST | `/auth/change-password` | Bearer | Change password |

### Organization (`/api/v1/org`)
| Method | Path | Auth | Description |
|--------|------|------|-------------|
| GET | `/org/me` | Bearer | Get org info |
| PATCH | `/org/me` | Admin | Update org name |
| GET | `/org/members` | Bearer | List org members |
| POST | `/org/members/invite` | Admin | Invite new member |
| DELETE | `/org/members/{user_id}` | Admin | Remove member |
| PATCH | `/org/members/{user_id}/role` | Admin | Change member role |

### Agents (`/api/v1/agents`)
| Method | Path | Auth | Description |
|--------|------|------|-------------|
| GET | `/agents` | Admin | List all agents |
| POST | `/agents` | Admin | Create agent |
| GET | `/agents/voice-sample` | Admin | Preview TTS voice |
| POST | `/agents/improve-prompt` | Admin | GPT-4o-mini prompt improvement |
| GET | `/agents/{id}` | Admin | Get agent details |
| PUT | `/agents/{id}` | Admin | Update agent |
| DELETE | `/agents/{id}` | Admin | Delete agent |
| POST | `/agents/{id}/skills/{skill_id}` | Admin | Attach skill |
| DELETE | `/agents/{id}/skills/{skill_id}` | Admin | Detach skill |
| GET | `/agents/{id}/skills` | Admin | List agent's skills |
| POST | `/agents/{id}/browser-test-start` | Admin | Create call record for browser test |

### Skills (`/api/v1/skills`)
| Method | Path | Auth | Description |
|--------|------|------|-------------|
| GET | `/skills` | Admin | List skills |
| POST | `/skills` | Admin | Create skill (with node graph) |
| GET | `/skills/{id}` | Admin | Get skill |
| PUT | `/skills/{id}` | Admin | Update skill |
| DELETE | `/skills/{id}` | Admin | Delete skill |

### Calls (`/api/v1/calls`)
| Method | Path | Auth | Description |
|--------|------|------|-------------|
| GET | `/calls` | Admin | List calls |
| POST | `/calls/outbound` | Admin | Initiate outbound call |
| GET | `/calls/traces` | Admin | LLM trace list |
| GET | `/calls/{id}` | Admin | Get call details |
| POST | `/calls/{id}/end` | Admin | End active call |
| GET | `/calls/{id}/transcript` | Admin | Get call turns/transcript |
| GET | `/calls/{id}/recording` | Admin | Get recording URL |
| GET | `/calls/{id}/analysis` | Admin | Get post-call AI analysis |
| GET | `/calls/{id}/llm-trace` | Admin | Per-turn LLM trace detail |
| PATCH | `/calls/{id}/outcome` | Admin | Set outcome manually |
| GET | `/calls/{id}/token-usage` | Admin | Token usage breakdown |

### Telephony (`/api/v1/telephony`)
| Method | Path | Auth | Description |
|--------|------|------|-------------|
| GET | `/telephony` | Admin | List telephony providers |
| POST | `/telephony` | Admin | Add provider (Twilio or SIP) |
| DELETE | `/telephony/{id}` | Admin | Remove provider |
| GET | `/telephony/{id}/numbers` | Admin | List phone numbers from provider |
| POST | `/telephony/{id}/numbers/configure` | Admin | Assign agent to phone number |
| POST | `/telephony/{id}/dial` | Admin | Initiate outbound call |

### Phone Numbers (`/api/v1/phone-numbers`)
| Method | Path | Auth | Description |
|--------|------|------|-------------|
| GET | `/phone-numbers` | Admin | List registered numbers |
| POST | `/phone-numbers` | Admin | Register number |
| POST | `/phone-numbers/buy` | Admin | Purchase Twilio number |
| GET | `/phone-numbers/{id}` | Admin | Get number |
| PATCH | `/phone-numbers/{id}` | Admin | Update assigned agent |
| DELETE | `/phone-numbers/{id}` | Admin | Delete number |

### Analytics (`/api/v1/analytics`)
All accept `?days=N` (1–365, default 30) and optionally `?agent_id=...`

| Path | Description |
|------|-------------|
| `/analytics/summary` | KPI totals: calls, duration, latency, tokens |
| `/analytics/calls-by-day` | Daily call volume breakdown |
| `/analytics/latency-trend` | Daily avg E2E, LLM, TTS latency |
| `/analytics/token-usage` | Daily token consumption |
| `/analytics/agent-breakdown` | Per-agent call stats |
| `/analytics/duration-distribution` | Duration bucket histogram |
| `/analytics/analysis-summary` | Quality score, goal completion, resolution rate |
| `/analytics/outcome-distribution` | Call outcome pie chart data |
| `/analytics/quality-distribution` | Quality score histogram |
| `/analytics/topic-distribution` | Topic category breakdown |
| `/analytics/quality-trend` | Daily quality score trend |
| `/analytics/agent-quality` | Per-agent quality metrics |

### Governance (`/api/v1/governance`)
| Path | Auth | Description |
|------|------|-------------|
| GET `/governance/summary` | Admin | KPI cards: quality, error rate, follow-up rate |
| GET `/governance/agent-evaluations` | Admin | Per-agent QA table |
| GET `/governance/alerts` | Admin | Flagged calls (low quality, errors, escalations) |
| POST `/governance/run-audit` | Admin | Queue today's unanalyzed calls for Celery |

### Reports (`/api/v1/reports`)
| Path | Auth | Description |
|------|------|-------------|
| GET `/reports/dashboard-summary` | Bearer | Single-query dashboard data (7 days) |
| GET `/reports/overview` | Admin | All-time call totals and cost |
| GET `/reports/latency` | Admin | Avg STT/LLM/TTS latency |
| GET `/reports/sentiment` | Admin | Sentiment distribution counts |

### SIP (`/api/v1/sip`)
| Path | Auth | Description |
|------|------|-------------|
| GET `/sip/status` | None | Asterisk ARI connectivity + active call count |
| GET `/sip/configs` | Bearer | List SIP configs |
| POST `/sip/configs` | Bearer | Create SIP config |
| PATCH `/sip/configs/{id}` | Bearer | Update SIP config |
| DELETE `/sip/configs/{id}` | Bearer | Delete SIP config |

### Provider Keys (`/api/v1/provider-keys`)
| Path | Auth | Description |
|------|------|-------------|
| GET `/provider-keys` | Admin | List provider names (no key values) |
| POST `/provider-keys` | Admin | Store encrypted provider key |
| PUT `/provider-keys/{id}` | Admin | Update key value |
| DELETE `/provider-keys/{id}` | Admin | Delete key |

### API Keys (`/api/v1/keys`)
| Path | Auth | Description |
|------|------|-------------|
| GET `/keys` | Admin | List API keys |
| POST `/keys` | Admin | Generate new API key |
| DELETE `/keys/{id}` | Admin | Revoke API key |

### Webhooks (no prefix)
| Path | Description |
|------|-------------|
| POST `/webhooks/twilio/voice` | Inbound call from Twilio → returns TwiML Stream |
| POST `/webhooks/twilio/outbound` | Outbound call connected → returns TwiML Stream |
| POST `/webhooks/twilio/status` | Twilio call status updates |

### WebSocket Endpoints
| Path | Description |
|------|-------------|
| `WS /ws/calls/{call_id}/live` | Live transcript stream (JWT auth via `?token=`) |
| `WS /twilio/media/{call_id}` | Twilio Media Streams WebSocket for audio |
| `WS /sip/media/{call_id}` | SIP WebSocket audio stream |
| `WS /ws/browser-test` | Browser test call — direct PCM WebSocket (no Daily.co) |

### Bot / Session Endpoints (same server, port 8000)
| Path | Description |
|------|-------------|
| POST `/internal/sessions/start` | Start a pipeline/realtime session |
| POST `/internal/sessions/prepare` | Pre-register session before Twilio WS connects |
| POST `/internal/sessions/{call_id}/end` | End a session |
| GET `/internal/sessions` | List active sessions |
| GET `/health` | Health check |

---

## 7. Bot Server — Audio Pipeline

### Session Manager
`bot/session_manager.py` maintains a `dict[call_id → CallSession]` in memory. Each session holds:
- `call_id`, `agent_id`, `org_id`
- `transport_type`: `webrtc` | `twilio` | `sip`
- `pipeline_task`: Pipecat PipelineTask reference
- `asyncio_task`: running coroutine handle
- `turn_buffer`: list of `Turn` objects (speaker, text, latency)
- `metrics_collector`: `CallMetricsCollector`
- `recorder`: `CallRecorder` (if recording enabled)

### Pipeline Factory (`bot/pipeline_factory.py`)

Two pipeline modes assembled from Pipecat processors:

**Pipeline Mode (STT → LLM → TTS):**
```
transport.input()
  → [CallRecorder.user_processor]  (if recording enabled)
  → VADProcessor (SileroVAD, min_volume=0.3)
  → STT (Deepgram or SarvamSTT)
  → _UserTurnCapture (intercept transcription for session logging)
  → LLMUserContextAggregator
  → OpenAILLMService (or any LLM)
  → SkillExecutorProcessor (function call handling)
  → _AgentTextCap (capture LLM text for logging)
  → TTS (ElevenLabs or SarvamTTS)
  → SessionLoggerProcessor (log turn, publish to Redis)
  → CallMetricsCollector (track TTFB latency)
  → [CallRecorder.bot_processor]  (if recording enabled)
  → transport.output()
  → LLMAssistantContextAggregator
```

**Realtime Mode (OpenAI Realtime API):**
```
transport.input()
  → [CallRecorder.user_processor]
  → LLMUserContextAggregator
  → _RTUserCapture (capture transcription from upstream)
  → OpenAIRealtimeLLMService (voice-to-voice, Whisper input transcription)
  → SessionLoggerProcessor
  → CallMetricsCollector
  → [CallRecorder.bot_processor]
  → transport.output()
  → LLMAssistantContextAggregator
```

### Supported Providers

**STT:**
- **Deepgram** (default) — via `pipecat.services.deepgram`
- **Sarvam AI** — Indian languages, model `saarika:v2.5`

**LLM:**
- **OpenAI** (GPT-4o, GPT-4o-mini) — pipeline mode
- **OpenAI Realtime API** (gpt-4o-realtime-preview) — realtime mode, audio-in/audio-out

**TTS:**
- **ElevenLabs** (default) — configurable voice ID
- **Sarvam AI** — Indian languages, speaker `bulbul:v3`, 8kHz for Twilio

### VAD (Voice Activity Detection)
- **SileroVAD** — ML model for detecting speech boundaries
- `min_volume=0.3` threshold tuned for telephony audio

### Smart Turn Detection
- `LocalSmartTurnAnalyzerV3` (Pipecat) — pre-warmed at startup, determines when user has finished speaking

### Skill Executor (`bot/processors/skill_executor.py`)
- Reads skills attached to the agent from DB
- Translates node-graph skill definitions into LLM function-call tools
- Registers each skill as an `llm.register_function()` handler
- On LLM function call: executes the skill's node graph
- Returns the `respond` node's template-rendered string back as the function result

**Skill Node Types:**
| Type | Purpose | Key Fields |
|------|---------|-----------|
| `trigger` | Entry point / LLM tool definition | `toolName`, `description`, `params[]` |
| `http` | HTTP request | `method`, `url`, `headers`, `body` (support `{{template}}` vars) |
| `transform` | Python expression on response data | `expression` (returns dict) |
| `condition` | Boolean branch | `expression` (returns bool, `true`/`false` edges) |
| `setvar` | Store value | `varName`, `value` |
| `respond` | Return string to LLM/user | `template` (supports `{{params.x}}`, `{{data.y}}`) |

### Call Recorder (`bot/processors/audio_recorder.py`)
- Records user and bot audio streams to WAV files
- On call end, uploads to Supabase Storage → stores URL in `calls.recording_url`

### Session Logger (`bot/processors/session_logger.py`)
- Intercepts `TranscriptionFrame` (user speech) and `TTSStoppedFrame` (agent speech done)
- Records `Turn` objects with latency measurements into `session.turn_buffer`
- Publishes each turn as JSON to Redis channel `call:{call_id}:turns` for live transcript streaming

### Metrics Collector (`bot/processors/metrics_collector.py`)
- Tracks TTFB (time-to-first-byte) for STT, LLM, TTS per turn
- On call end, produces `get_summary()` with avg latencies, turn count, token totals

---

## 8. Transport Types & Call Flows

### 8.1 Browser Test Call (Direct WebSocket)

1. Frontend calls `POST /agents/{id}/browser-test-start` to create a call record
2. Frontend opens WebSocket to `WS /ws/browser-test`
3. Browser sends one JSON config frame: `{"type": "config", "agent_id": "...", ...overrides}`
4. Browser then sends binary frames (Int16 PCM, 16 kHz mono) for mic audio
5. Bot Server runs the pipeline (VAD → STT → LLM → TTS) over the WebSocket
6. Server sends binary frames (Int16 PCM) for TTS audio back to browser
7. Server sends JSON text frames for transcript events: `{"type": "transcript", "role": "user"|"bot", "text": "..."}`
8. On session end: flush turns to DB, run analysis, save metrics, end call

### 8.2 Twilio Inbound Call

1. Phone call arrives at Twilio number → Twilio POSTs to `/webhooks/twilio/voice`
2. Webhook looks up the number in `phone_numbers` table → finds agent
3. Creates call record in DB (`status=initiated`, `transport=twilio`, `direction=inbound`)
4. POSTs to Bot Server `/internal/sessions/prepare` with call metadata
5. Returns TwiML `<Connect><Stream url="wss://{bot}/twilio/media/{call_id}">` to Twilio
6. Twilio opens WebSocket to `/twilio/media/{call_id}` on Bot Server
7. Bot Server accepts WS, pops pending session, loads agent config, creates `TwilioTransport`
8. Builds pipeline, starts asyncio task
9. If `who_speaks_first=agent`: queues `LLMRunFrame` after 1.5s to trigger greeting
10. Audio loop runs (many turns): user speaks → VAD detects → STT → LLM → TTS
11. On pipeline end: flush turns to DB, run analysis, upload recording, save metrics

### 8.3 Twilio Outbound Call

1. Frontend calls `POST /calls/outbound` with `transport=twilio`, `callee_number`, `from_number`
2. API creates call record, POSTs prepare to Bot Server
3. API uses Twilio REST API (`client.calls.create`) with TwiML containing WebSocket stream URL
4. Twilio dials `callee_number`, when answered → pipeline activates via WebSocket
5. Same pipeline flow as inbound

### 8.4 SIP / Asterisk (On-Premises)

1. SIP client registers to Asterisk on port 5060/UDP
2. Asterisk AudioSocket extension connects outbound TCP to `host.docker.internal:9093`
3. SMAX API Server starts TCP server on port 9093 at startup
4. `handle_audiosocket_connection` in `bot/transports/asterisk_audiosocket.py` handles the stream
5. SIP WebSocket calls also go to `/sip/media/{call_id}` on the Bot Server
6. ARI status checked via `GET /sip/status`

---

## 9. Post-Call Analysis (Celery)

### Task: `post_call_analysis` (`api/tasks/analysis.py`)
- Triggered by: call pipeline end (inline fallback) or `POST /governance/run-audit`
- Uses Celery with Redis broker
- Fetches call turns from DB
- GPT-4o-mini analyzes transcript with structured JSON prompt
- Writes result to `call_analysis` table

### Analysis Output Fields
| Field | Description |
|-------|-------------|
| `summary` | 2–3 sentence call summary |
| `goal_completed` | Boolean — did agent achieve its goal? |
| `goal_completion_reason` | One sentence explanation |
| `call_outcome` | `resolved` / `unresolved` / `escalated` / `abandoned` |
| `quality_score` | 1–10 integer |
| `quality_reason` | Main quality factor |
| `customer_intent` | Up to 4 intent labels |
| `topic_category` | `billing` / `technical` / `complaint` / `general` / `inquiry` / `other` |
| `key_info` | `{customer_issue, resolution, follow_up_required, follow_up_action}` |
| `agent_errors` | List of specific agent mistakes |
| `sentiment_start` / `sentiment_end` | Customer sentiment arc |

### Inline Analysis Fallback
When Celery is unavailable, `_do_inline_analysis()` in `bot/routes.py` runs the analysis synchronously in a thread executor after the pipeline completes.

---

## 10. WebSocket — Live Transcript Streaming

**Endpoint:** `WS /ws/calls/{call_id}/live?token=<jwt>`

**Auth:** JWT passed as query parameter (WebSocket limitation — no Bearer header).

**Publisher:** `SessionLoggerProcessor` publishes each turn as JSON to Redis channel `call:{call_id}:turns` immediately after the agent finishes speaking or the user's transcription is captured.

**Subscriber:** The WebSocket handler subscribes to the Redis pub/sub channel, polls every 1 second, and forwards messages to the connected frontend. Sends `{"type": "ping"}` keepalive when no turns are flowing.

**Message Format:**
```json
{"speaker": "user" | "agent", "text": "...", "timestamp": "ISO8601"}
```

---

## 11. Skills System

Skills are **visual node-graph workflows** that extend an agent's capabilities as LLM function-calling tools. Each skill is a directed acyclic graph defined as `nodes[]` + `edges[]` JSON, stored in the `skills` table and edited via the frontend's React Flow (`@xyflow/react`) canvas.

### Sample Built-in Skills (from `voice_ai.skills.json`)
- **Weather Check** — calls `wttr.in` API
- **Motivational Quote** — calls `zenquotes.io`
- **Account Balance** — returns dummy bank balance data
- **Mini Statement** — last 5 transactions (dummy)
- **Account Details** — account number, branch, IFSC (dummy)
- **KYC Status** — KYC verification info (dummy)
- **Fixed Deposit Details** — FD info (dummy)
- **Loan Status** — home loan EMI/outstanding (dummy)
- **Cheque Book Status** — dispatch tracking (dummy)
- **Nearest Branch or ATM** — city-based response (dummy)
- **CNP — Booking Modification Request** — real HTTP PATCH to external booking API
- **CNP — Retrieve Booking Details** — real HTTP GET to external booking API
- **CNP — Enquiries** — real HTTP POST to external enquiries API
- **Ticket Booking** — POST to external ticket API with condition branching
- **Check Order Status** — GET order by ID with transform + respond

---

## 12. Frontend

**Stack:** Next.js 15, React 19, TypeScript, Tailwind CSS v3, Radix UI, Recharts, React Flow (`@xyflow/react`), Lucide icons, `sonner` toasts, `next-themes` (dark mode default).

### Pages (App Router)

| Route | Description |
|-------|-------------|
| `/` | Redirect to `/dashboard` or `/login` |
| `/login` | Email/password login form |
| `/register` | Multi-step registration (org name, email, password, industry, team size) |
| `/dashboard` | Main dashboard — summary KPIs, calls by day chart, recent calls, agents |
| `/dashboard/assistants` | AI Agents list + create/edit agent modal with all config fields |
| `/dashboard/skills` | Skills library + React Flow node-graph editor |
| `/dashboard/telephony` | Telephony providers (Twilio/SIP), phone numbers, SIP configs, Asterisk status |
| `/dashboard/transcripts` | Call history list with filter; drill-in for transcript, analysis, recordings |
| `/dashboard/reports` | Analytics charts: calls by day, latency trend, token usage, duration distribution, quality distribution |
| `/dashboard/traces` | LLM trace viewer — per-call latency breakdown table |
| `/dashboard/governance` | QA dashboard: quality KPIs, agent evaluations table, alert feed |
| `/dashboard/test` | Browser-based voice test call (direct WebSocket, PCM audio — no Daily.co) |
| `/dashboard/members` | Org member management (invite, remove, role change) |
| `/dashboard/settings` | Provider API key management, SMAX API key management, profile, org settings |

### Key Frontend Libraries
- **`@xyflow/react`** — node-graph canvas for Skill editor
- **`recharts`** — line/bar/pie charts for analytics
- **`sonner`** — toast notifications
- **`next-themes`** — dark/light theme switching
- **`@radix-ui/*`** — accessible UI primitives (dropdown, select, tabs, switch, etc.)

### Auth Context (`lib/auth-context.tsx`)
- React context providing `user`, `loading`, `login`, `logout`
- Reads token from localStorage, calls `/auth/me` on mount
- Middleware (`middleware.ts`) redirects unauthenticated users to `/login` based on `smax_auth` cookie

### API Client (`lib/api.ts`)
- Typed `request<T>` function wrapping `fetch` with auto token injection
- Automatic 401 handling: attempts token refresh once, retries original request; on failure, redirects to `/login?reason=expired`
- Concurrent 401s share a single refresh promise to avoid race conditions
- Full typed interfaces for all API responses

---

## 14. Provider Keys Management

Orgs can store their own API keys for external providers, overriding the platform-level keys from `.env`. Keys are:
1. AES-256-GCM encrypted with `ENCRYPTION_KEY` before storage
2. Never returned in plaintext via any API endpoint
3. Decrypted in-memory only when building a call pipeline

**Supported Provider Key Providers:**
`openai`, `deepgram`, `elevenlabs`, `sarvam`, `groq`, `cartesia`, `anthropic`, plus `twilio` (via telephony provider credentials)

---

## 15. Governance & QA

### Governance Summary KPIs
- `total_reviewed` — calls with analysis
- `avg_quality_score` — mean 1–10 score
- `goal_completion_rate` — % calls where agent achieved its goal
- `error_rate` — % calls with any agent errors
- `follow_up_rate` — % calls requiring follow-up
- `escalation_rate` — % calls escalated to human
- `low_quality_count` — calls scored ≤ 4

### Agent Evaluations Table
Per-agent breakdown: quality score, goal completion %, resolution %, error %, follow-up %.

### Governance Alerts Feed
Automatically flags calls with:
- Quality score ≤ 5 (warn) or ≤ 4 (error)
- Any detected agent errors
- Follow-up required
- Escalated outcome
- Customer sentiment worsened (positive/neutral → negative)

### Audit Trigger
`POST /governance/run-audit` finds today's ended calls without analysis and queues them as Celery tasks.

---

## 16. Multi-Tenancy

Full multi-tenant isolation: every DB table has `org_id` as a FK. All service functions filter by `org_id` derived from the authenticated user's JWT. Organizations are created at registration time and have their own agents, calls, skills, phone numbers, and API keys.

---

## 17. Key Data Flows

### A. Creating and Deploying an Agent

1. Admin configures agent in UI (name, engine_mode, STT/TTS/LLM providers, system prompt, greeting, voice)
2. API stores agent in `agents` table
3. Admin optionally creates Skills (node-graph) and attaches to agent
4. Admin registers Twilio provider → system auto-configures webhook URLs on Twilio phone numbers
6. Agent is ready to receive/make calls

### B. Inbound Twilio Call (Full Lifecycle)

```
Phone rings on Twilio number
  → Twilio POSTs to /webhooks/twilio/voice
  → Lookup phone_number → agent assignment
  → Create call record (status=initiated)
  → POST /internal/sessions/prepare (register pending session)
  → Return TwiML <Stream url="wss://bot/twilio/media/{call_id}">
  → Twilio opens WebSocket
  → Bot Server accepts WS, pops pending session
  → Load agent config + provider keys from DB
  → Build Pipecat pipeline (VAD → STT → LLM with Skills → TTS)
  → Set call status=active
  → Audio loop runs (many turns):
      User speaks → VAD detects → STT transcribes
      → UserTurnCapture logs
      → LLM generates response (may call Skill function)
      → TTS synthesizes → Session logs turn → Redis pub/sub
      → Frontend receives live transcript via WebSocket
  → User hangs up → Twilio closes WebSocket
  → Pipeline ends → flush turns to DB
  → Run post-call analysis (GPT-4o-mini)
  → Upload recording to Supabase
  → Save performance metrics to calls table
  → Set call status=ended
  → Celery stores analysis in call_analysis table
```

### C. Agent Prompt Improvement

1. User provides draft prompt, agent name, role, goal
2. `POST /agents/improve-prompt` calls GPT-4o-mini with specialized meta-prompt
3. GPT generates voice-optimized system prompt (plain prose, second person, ≤200 words)
4. Returned to frontend for review/adoption

---

## 18. Observability

### Per-Turn Metrics (stored in `call_turns`)
- `stt_latency_ms` — time from user speech start to transcription ready
- `llm_latency_ms` — time from transcription to first LLM token
- `tts_latency_ms` — time from LLM response to first audio byte

### Per-Call Aggregated Metrics (stored in `calls`)
- `avg_response_latency_ms` — mean end-to-end response time
- `avg_stt_ttfb_ms`, `avg_llm_ttfb_ms`, `avg_tts_ttfb_ms` — component TTFB averages
- `total_prompt_tokens`, `total_completion_tokens` — LLM usage
- `total_stt_chars`, `total_tts_chars` — API usage for billing estimation
- `call_turns_count` — number of agent response turns

### LLM Trace Viewer
Per-call view showing every turn with STT/LLM/TTS latency breakdown, full `llm_messages` context, and per-turn token usage.

### Trace Status Classification
- `success` — avg E2E < 500ms
- `slow` — 500ms ≤ avg E2E < 1200ms
- `error` — avg E2E ≥ 1200ms
- `no_turns` — call had no agent turns recorded

---

## 19. Background Tasks

**Celery App Config:**
- Broker: Redis
- Serializer: JSON
- `task_acks_late=True` — tasks acknowledged only after completion
- `worker_prefetch_multiplier=1` — one task at a time per worker
- Workers started with `-P solo` on Windows (no forking)

**Tasks:**
- `api.tasks.analysis.post_call_analysis(call_id, org_id)` — fetches turns, runs GPT analysis, writes `call_analysis` row

---

## 20. Technology Stack Summary

| Layer | Technologies |
|-------|-------------|
| **Backend Language** | Python 3.10+ |
| **API Framework** | FastAPI 0.115, Uvicorn |
| **Bot Framework** | Pipecat-AI 0.0.108 |
| **Database** | PostgreSQL via psycopg2-binary (hosted: Supabase) |
| **Auth** | python-jose (JWT), passlib/bcrypt |
| **Encryption** | Custom AES via `cryptography` |
| **Task Queue** | Celery 5.5 + Redis |
| **File Storage** | Supabase Storage |
| **HTTP Client** | httpx (async) |
| **Frontend** | Next.js 15, React 19, TypeScript |
| **UI** | Tailwind CSS 3, Radix UI, Lucide Icons |
| **Charts** | Recharts |
| **Node Editor** | React Flow (`@xyflow/react`) |
| **Toasts** | Sonner |
| **Themes** | next-themes (dark default) |
| **AI/ML** | OpenAI (GPT-4o, GPT-4o-mini, Realtime API, Whisper) |
| **STT** | Deepgram, Sarvam AI |
| **TTS** | ElevenLabs, Sarvam AI (Bulbul v3), OpenAI TTS, Deepgram TTS |
| **VAD** | Silero VAD, Pipecat SmartTurn |
| **Telephony** | Twilio, Asterisk ARI/AudioSocket |
| **Containerization** | Docker Compose |
