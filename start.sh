#!/bin/bash
# SMAX Platform - Start all services
# Run from the smax/ root directory: bash start.sh

ROOT="$(cd "$(dirname "$0")" && pwd)"
BACKEND="$ROOT/backend"
FRONTEND="$ROOT/frontend"

echo "Starting SMAX Platform..."
echo "Root: $ROOT"
echo ""

# Check Redis is running
if ! command -v redis-cli &>/dev/null || ! redis-cli ping &>/dev/null 2>&1; then
  echo "WARNING: Redis does not appear to be running."
  echo "Start Redis first: docker run -d -p 6379:6379 redis:7-alpine"
  echo ""
fi

# Terminal 1: API server (port 8000)
echo "[1] Starting API server on http://localhost:8000 ..."
if [[ "$OSTYPE" == "msys" || "$OSTYPE" == "win32" ]]; then
  # Git Bash on Windows — open new mintty window
  mintty -t "SMAX API Server" -e bash -c "cd '$BACKEND' && uvicorn api.main:app --port 8000 --reload; read -p 'Press Enter to close...'" &
else
  # macOS / Linux — open new terminal window or run in background
  gnome-terminal -- bash -c "cd '$BACKEND' && uvicorn api.main:app --port 8000 --reload; read -p 'Press Enter to close...'" 2>/dev/null ||
  osascript -e "tell app \"Terminal\" to do script \"cd '$BACKEND' && uvicorn api.main:app --port 8000 --reload\"" 2>/dev/null ||
  (cd "$BACKEND" && uvicorn api.main:app --port 8000 --reload &)
fi
sleep 1

# Terminal 2: Bot server (port 8001)
echo "[2] Starting Bot server on http://localhost:8001 ..."
if [[ "$OSTYPE" == "msys" || "$OSTYPE" == "win32" ]]; then
  mintty -t "SMAX Bot Server" -e bash -c "cd '$BACKEND' && uvicorn bot.main:app --port 8001 --reload; read -p 'Press Enter to close...'" &
else
  gnome-terminal -- bash -c "cd '$BACKEND' && uvicorn bot.main:app --port 8001 --reload; read -p 'Press Enter to close...'" 2>/dev/null ||
  osascript -e "tell app \"Terminal\" to do script \"cd '$BACKEND' && uvicorn bot.main:app --port 8001 --reload\"" 2>/dev/null ||
  (cd "$BACKEND" && uvicorn bot.main:app --port 8001 --reload &)
fi
sleep 1

# Terminal 3: Celery worker (post-call analysis)
echo "[3] Starting Celery worker ..."
if [[ "$OSTYPE" == "msys" || "$OSTYPE" == "win32" ]]; then
  mintty -t "SMAX Celery Worker" -e bash -c "cd '$BACKEND' && celery -A api.celery_app worker --loglevel=info --concurrency=2; read -p 'Press Enter to close...'" &
else
  gnome-terminal -- bash -c "cd '$BACKEND' && celery -A api.celery_app worker --loglevel=info --concurrency=2; read -p 'Press Enter to close...'" 2>/dev/null ||
  osascript -e "tell app \"Terminal\" to do script \"cd '$BACKEND' && celery -A api.celery_app worker --loglevel=info\"" 2>/dev/null ||
  (cd "$BACKEND" && celery -A api.celery_app worker --loglevel=info &)
fi
sleep 1

# Terminal 4: Frontend (port 3000)
echo "[4] Starting Frontend on http://localhost:3000 ..."
if [[ "$OSTYPE" == "msys" || "$OSTYPE" == "win32" ]]; then
  mintty -t "SMAX Frontend" -e bash -c "cd '$FRONTEND' && npm run dev; read -p 'Press Enter to close...'" &
else
  gnome-terminal -- bash -c "cd '$FRONTEND' && npm run dev; read -p 'Press Enter to close...'" 2>/dev/null ||
  osascript -e "tell app \"Terminal\" to do script \"cd '$FRONTEND' && npm run dev\"" 2>/dev/null ||
  (cd "$FRONTEND" && npm run dev &)
fi

echo ""
echo "All services starting up!"
echo ""
echo "  Frontend:   http://localhost:3000"
echo "  API:        http://localhost:8000"
echo "  Bot Server: http://localhost:8001"
echo "  API Docs:   http://localhost:8000/docs"
echo ""
echo "Open http://localhost:3000 in your browser."
