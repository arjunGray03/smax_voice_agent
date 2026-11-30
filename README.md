# SMAX Voice Agent Platform

SMAX is a full-stack voice AI platform for building, testing, and deploying conversational agents. It includes a Next.js management dashboard, FastAPI services, Redis/Celery background processing, Pipecat voice pipelines, and telephony integrations for browser calls, Twilio, and Asterisk SIP.

## Architecture

| Component | Technology | Default address |
| --- | --- | --- |
| Dashboard | Next.js 15, React 19, TypeScript | `http://localhost:3000` |
| API | FastAPI, Uvicorn | `http://localhost:8000` |
| Bot server | FastAPI, Pipecat | `http://localhost:8001` |
| Redis | Redis 7 | `localhost:6379` |
| Asterisk | Asterisk ARI/AudioSocket | SIP `5060/UDP`, ARI `8088/TCP` |
| Database | PostgreSQL (Supabase-compatible) | Configured with `DATABASE_URL` |

Main directories:

- `backend/` - API, bot, shared models, migrations, and Docker configuration
- `smax_frontend/` - Next.js dashboard
- `docs/` - project documentation and implementation plans

## Features

- Voice AI agents with configurable prompts, models, and tools
- Browser-based WebRTC and WebSocket voice testing
- Twilio and Asterisk/SIP telephony integrations
- STT, TTS, LLM, RAG, and real-time token support
- Skills and knowledge-base management
- Call history, recordings, transcripts, traces, and analytics
- Organization, user, role, API-key, and provider-key management
- Post-call analysis through Celery and Redis

## Prerequisites

- Python 3.11
- Node.js 20 or later
- npm
- PostgreSQL or Supabase
- Redis
- Docker Desktop (recommended for Redis and Asterisk)
- API credentials for the providers you plan to use

## Quick Start with Docker

1. Create the backend environment file:

   ```powershell
   Copy-Item backend\.env.example backend\.env
   ```

2. Fill in at least `DATABASE_URL`, `SECRET_KEY`, `ENCRYPTION_KEY`, and the provider keys for the features you need.

3. Run PostgreSQL migrations:

   ```powershell
   cd backend
   py -3.11 -m venv .venv
   .venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   python migrations\run_migration.py
   cd ..
   ```

4. Start the backend containers:

   ```powershell
   cd backend
   docker compose up --build
   ```

   For Docker Compose, set `REDIS_URL=redis://redis:6379` in `backend/.env`.

5. In a new terminal, start the dashboard:

   ```powershell
   cd smax_frontend
   @'
   NEXT_PUBLIC_API_URL=http://localhost:8000/api/v1
   NEXT_PUBLIC_BOT_WS_URL=ws://localhost:8001
   '@ | Set-Content .env.local
   npm install
   npm run dev
   ```

Open:

- Dashboard: `http://localhost:3000`
- API documentation: `http://localhost:8000/docs`
- API health: `http://localhost:8000/health`
- Bot health: `http://localhost:8001/health`

> The repository does not currently include `smax_frontend/.env.local.example`. Add the variables shown in [Frontend Configuration](#frontend-configuration) to `.env.local`.

## Manual Development Setup

### 1. Configure the backend

```powershell
cd backend
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
Copy-Item .env.example .env
python migrations\run_migration.py
```

The migration runner applies every SQL file in `backend/migrations/` and skips migrations already recorded in `schema_migrations`.

### 2. Start Redis

```powershell
docker run -d --name smax_redis -p 6379:6379 redis:7-alpine
```

If Redis is already running, verify it with:

```powershell
redis-cli ping
```

### 3. Start the backend services

Open separate terminals from `backend/`:

```powershell
uvicorn api.main:app --host 0.0.0.0 --port 8000 --reload
```

```powershell
uvicorn bot.main:app --host 0.0.0.0 --port 8001 --reload
```

```powershell
celery -A api.celery_app worker --loglevel=info --concurrency=2 -P solo
```

### 4. Start the dashboard

```powershell
cd smax_frontend
npm install
npm run dev
```

The API and bot use `backend/.env`. The dashboard reads `smax_frontend/.env.local`.

## Backend Configuration

Copy `backend/.env.example` to `backend/.env`, then configure the required values.

### Core

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | PostgreSQL/Supabase connection string |
| `REDIS_URL` | Redis connection URL |
| `SECRET_KEY` | JWT signing key; at least 32 characters |
| `ALGORITHM` | JWT algorithm, currently `HS256` |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | Access-token lifetime |
| `REFRESH_TOKEN_EXPIRE_DAYS` | Refresh-token lifetime |
| `ENCRYPTION_KEY` | Provider secret encryption key; at least 32 characters |
| `ALLOWED_ORIGINS` | JSON array of dashboard origins allowed by CORS |

### Providers

| Variable | Purpose |
| --- | --- |
| `SUPABASE_URL`, `SUPABASE_ANON_KEY` | Supabase project and recording storage configuration |
| `PINECONE_API_KEY`, `PINECONE_ENVIRONMENT` | Knowledge-base and vector search |
| `DAILY_API_KEY` | Daily WebRTC sessions |
| `SARVAM_API_KEY` | Sarvam STT/TTS |
| `OPENAI_API_KEY` | OpenAI STT, TTS, or LLM |
| `ANTHROPIC_API_KEY` | Anthropic LLM |
| `DEEPGRAM_API_KEY` | Deepgram STT/TTS |
| `ELEVENLABS_API_KEY` | ElevenLabs TTS |
| `OPENAI_MODEL`, `ANTHROPIC_MODEL`, `LLM_PROVIDER` | Optional model/provider overrides |

### Telephony and public URLs

| Variable | Purpose |
| --- | --- |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_PHONE_NUMBER` | Twilio telephony |
| `BOT_SERVER_URL` | Internal bot service URL |
| `API_PUBLIC_URL` | Publicly reachable API URL for webhooks |
| `BOT_PUBLIC_URL` | Publicly reachable bot URL for telephony media |

When testing local webhooks, expose the API and bot with a tunnel such as ngrok, then set both public URL variables to the public base URLs.

### Email

`SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM_EMAIL`, `SMTP_USE_TLS`, and `FRONTEND_URL` configure organization invitation emails. Invitation emails are disabled if SMTP settings are unset.

### Asterisk SIP

The included Docker Compose service mounts `backend/asterisk/etc/`. The default settings use:

| Variable | Default |
| --- | --- |
| `ASTERISK_HOST` | `127.0.0.1` |
| `ASTERISK_ARI_PORT` | `8088` |
| `ASTERISK_ARI_USER` | `smax-ari` |
| `ASTERISK_ARI_PASSWORD` | `smax_ari_secret` |
| `ASTERISK_RTP_TARGET_HOST` | `host.docker.internal` |
| `ASTERISK_AUDIOSOCKET_PORT` | `9093` |

Start Asterisk through Docker Compose in `backend/`:

```powershell
docker compose up --build
```

SIP signaling is available on UDP port `5060`. The bot's AudioSocket listener uses TCP port `9093`.

## Frontend Configuration

Create `smax_frontend/.env.local`:

```dotenv
NEXT_PUBLIC_API_URL=http://localhost:8000/api/v1
NEXT_PUBLIC_BOT_WS_URL=ws://localhost:8001
```

Use `wss://` and the public bot URL when deploying the dashboard over HTTPS.

## Testing

Run the backend test suite:

```powershell
cd backend
pip install -r requirements-dev.txt
pytest
```

Run frontend lint and production build checks:

```powershell
cd smax_frontend
npm run lint
npm run build
```

## Docker Services

From `backend/`:

```powershell
docker compose up --build
docker compose down
docker compose logs -f api bot asterisk
```

The compose stack provides the API, bot, Redis, and Asterisk containers.

## Troubleshooting

- **Frontend cannot reach the API:** confirm `NEXT_PUBLIC_API_URL` and `ALLOWED_ORIGINS`.
- **Redis connection errors:** ensure Redis is running and `REDIS_URL` is correct.
- **Database startup failures:** verify `DATABASE_URL` and run `python migrations/run_migration.py`.
- **Provider or model errors:** confirm the matching API key and provider/model variables.
- **Asterisk calls fail:** verify SIP `5060/UDP`, ARI `8088/TCP`, and AudioSocket `9093/TCP`, plus the public bot URL.
- **Celery analysis is not running:** start the Celery worker and confirm that it and the API use the same `REDIS_URL`.