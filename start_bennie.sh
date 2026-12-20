#!/usr/bin/env bash
# Bennie 2.0 — One-Command Startup Script
# Starts: Ollama, Redis, PostgreSQL, Backend API, Frontend
# Ensures single-instance ownership and process lifecycle management

set -euo pipefail

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BENNIE_ROOT="${SCRIPT_DIR}"

# Python executable from virtual environment
VENV_PYTHON="${BENNIE_ROOT}/.venv/bin/python"
if [[ ! -x "${VENV_PYTHON}" ]]; then
    log_error "Virtual environment Python not found at ${VENV_PYTHON}. Run setup first."
    exit 1
fi

# Configuration
OLLAMA_HOST="${OLLAMA_HOST:-http://127.0.0.1:11434}"
REDIS_URL="${REDIS_URL:-redis://localhost:6379/0}"
POSTGRES_HOST="${POSTGRES_HOST:-localhost}"
POSTGRES_PORT="${POSTGRES_PORT:-5432}"
POSTGRES_DB="${POSTGRES_DB:-bennie}"
POSTGRES_USER="${POSTGRES_USER:-$(id -un)}"
POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-bennie}"
BACKEND_PORT="${BACKEND_PORT:-8000}"
BENNIE_MODEL_PROVIDER="${BENNIE_MODEL_PROVIDER:-ollama}"
BENNIE_EMBEDDING_PROVIDER="${BENNIE_EMBEDDING_PROVIDER:-ollama}"
BENNIE_VISION_ENABLED="${BENNIE_VISION_ENABLED:-true}"
BENNIE_OLLAMA_URL="${BENNIE_OLLAMA_URL:-http://127.0.0.1:11434}"
BENNIE_MODEL_NAME="${BENNIE_MODEL_NAME:-qwen2.5:3b}"
BENNIE_OWNER_SECRET="${BENNIE_OWNER_SECRET:-dev-secret-change-in-production}"
BENNIE_EXTENSION_ID="${BENNIE_EXTENSION_ID:-}"
BENNIE_ALLOWED_ORIGINS="${BENNIE_ALLOWED_ORIGINS:-http://127.0.0.1:8000,http://localhost:8000,http://127.0.0.1:3000,http://localhost:3000}"
BENNIE_RATE_LIMIT_PER_MIN="${BENNIE_RATE_LIMIT_PER_MIN:-30}"
BENNIE_MAX_ACTIVE_TASKS="${BENNIE_MAX_ACTIVE_TASKS:-5}"
BENNIE_ENV="${BENNIE_ENV:-development}"
BENNIE_HEADLESS="${BENNIE_HEADLESS:-true}"
BENNIE_ALLOW_DIRECT_EXECUTION="${BENNIE_ALLOW_DIRECT_EXECUTION:-false}"

# Database URL for SQLAlchemy
BENNIE_PG_URL="${BENNIE_PG_URL:-postgresql+asyncpg://${POSTGRES_USER}:${POSTGRES_PASSWORD}@${POSTGRES_HOST}:${POSTGRES_PORT}/${POSTGRES_DB}}"

# Unique instance identifier for process ownership tracking
BENNIE_INSTANCE_ID="bennie-$$-$(date +%s)"
BENNIE_PID_DIR="${BENNIE_ROOT}/.bennie_pids"
mkdir -p "${BENNIE_PID_DIR}"

# PID tracking for processes OWNED by this script instance
PIDS=()
CLEANUP_ON_EXIT=true
SERVICES_STARTED=()

log_info() { echo -e "${BLUE}[INFO]${NC} $*"; }
log_success() { echo -e "${GREEN}[OK]${NC} $*"; }
log_warn() { echo -e "${YELLOW}[WARN]${NC} $*"; }
log_error() { echo -e "${RED}[ERROR]${NC} $*"; }

# Record PID ownership
record_pid() {
    local pid="$1"
    local service="$2"
    echo "${pid} ${service} ${BENNIE_INSTANCE_ID}" >> "${BENNIE_PID_DIR}/owned_pids.txt"
    PIDS+=("$pid")
    SERVICES_STARTED+=("$service")
}

# Check if a PID belongs to this script instance
is_owned_pid() {
    local pid="$1"
    grep -q "^${pid} " "${BENNIE_PID_DIR}/owned_pids.txt" 2>/dev/null
}

# Cleanup only OWNED processes
cleanup() {
    if [[ "$CLEANUP_ON_EXIT" == "true" ]]; then
        log_info "Shutting down services started by this instance (${BENNIE_INSTANCE_ID})..."
        # Only iterate if PIDS array is non-empty
        if [[ ${#PIDS[@]} -gt 0 ]]; then
            for pid in "${PIDS[@]}"; do
                if kill -0 "$pid" 2>/dev/null; then
                    if is_owned_pid "$pid"; then
                        log_info "Stopping $pid (owned)..."
                        kill -TERM "$pid" 2>/dev/null || true
                        # Wait for graceful shutdown
                        local wait_count=0
                        while kill -0 "$pid" 2>/dev/null && [[ $wait_count -lt 10 ]]; do
                            sleep 0.5
                            ((wait_count++))
                        done
                        if kill -0 "$pid" 2>/dev/null; then
                            kill -KILL "$pid" 2>/dev/null || true
                        fi
                    else
                        log_warn "Not stopping $pid (not owned by this instance)"
                    fi
                fi
            done
        fi
        # Only kill direct children of this shell
        pkill -P $$ 2>/dev/null || true
        # Clean up PID file
        rm -f "${BENNIE_PID_DIR}/owned_pids.txt"
    fi
}

trap cleanup EXIT INT TERM

check_command() {
    if ! command -v "$1" &>/dev/null; then
        log_error "Required command '$1' not found. Please install it first."
        return 1
    fi
}

wait_for_service() {
    local name="$1"
    local check_cmd="$2"
    local max_attempts="${3:-30}"
    local attempt=1

    log_info "Waiting for $name..."
    while [[ $attempt -le $max_attempts ]]; do
        if eval "$check_cmd" &>/dev/null; then
            log_success "$name is ready"
            return 0
        fi
        sleep 1
        ((attempt++))
    done
    log_error "$name failed to start within $max_attempts seconds"
    return 1
}

# Check if a healthy Bennie backend is already running on the port
check_existing_backend() {
    local port="$1"
    # Check if something is listening on the port
    if ! lsof -ti:"${port}" -sTCP:LISTEN &>/dev/null; then
        return 1  # Port is free
    fi

    local pids
    pids=$(lsof -ti:"${port}" -sTCP:LISTEN 2>/dev/null || true)
    for pid in $pids; do
        # Check if it's a Python uvicorn process running bennie
        local cmd
        cmd=$(ps -p "$pid" -o command= 2>/dev/null || true)
        if echo "$cmd" | grep -qE "(uvicorn|backend\.main:app|run\.py)"; then
            # Check if it responds to health endpoint (with retries)
            local attempt=1
            while [[ $attempt -le 3 ]]; do
                if curl -fsS "http://127.0.0.1:${port}/api/health" &>/dev/null; then
                    log_info "Found healthy Bennie backend on port ${port} (PID: ${pid})"
                    echo "$pid"
                    return 0
                fi
                sleep 1
                ((attempt++))
            done
            # Process looks like bennie but health check failed - might be starting up
            log_warn "Found Bennie-like process on port ${port} (PID: ${pid}) but health check failed"
            echo "$pid"
            return 0
        fi
    done
    return 1  # Port occupied by something else
}

# Check if intended Celery worker is already running
check_existing_worker() {
    local nodename="worker1@bennie-main"
    # Check via celery inspect with timeout and retries
    local attempt=1
    while [[ $attempt -le 3 ]]; do
        if "${VENV_PYTHON}" -c "
import sys
sys.path.insert(0, '${BENNIE_ROOT}/backend')
from backend.celery_app.app import celery_app
inspect = celery_app.control.inspect(['${nodename}'], timeout=5)
stats = inspect.stats()
if stats and '${nodename}' in stats:
    print('healthy')
    sys.exit(0)
sys.exit(1)
" 2>/dev/null; then
            log_info "Found healthy Celery worker: ${nodename}"
            return 0
        fi
        sleep 1
        ((attempt++))
    done
    return 1
}

# Start a new Celery worker with unique nodename
start_celery_worker() {
    local nodename="worker1@bennie-main"
    log_info "Starting Celery Worker (${nodename})..."
    cd "${BENNIE_ROOT}"
    # Use solo pool with explicit nodename to prevent duplicates
    "${VENV_PYTHON}" -m celery -A backend.celery_app.app worker \
        --loglevel=info \
        --concurrency=1 \
        --pool=solo \
        --hostname="${nodename}" \
        --without-gossip \
        --without-mingle \
        --without-heartbeat &
    local pid=$!
    record_pid "$pid" "celery-worker"
    wait_for_service "Celery Worker" "redis-cli -u ${REDIS_URL} ping" 10
}

# Start Backend API
start_backend() {
    log_info "Starting Backend API on port ${BACKEND_PORT}..."
    cd "${BENNIE_ROOT}"
    "${VENV_PYTHON}" -m uvicorn backend.main:app --host 127.0.0.1 --port "${BACKEND_PORT}" --log-level info &
    local pid=$!
    record_pid "$pid" "backend"
    wait_for_service "Backend API" "curl -fsS http://127.0.0.1:${BACKEND_PORT}/api/health" 30
}

# Check prerequisites
log_info "Checking prerequisites..."
check_command "python3" || exit 1
check_command "ollama" || exit 1
check_command "redis-server" || exit 1
check_command "psql" || exit 1

# Verify virtual environment Python
log_info "Verifying virtual environment..."
"${VENV_PYTHON}" -c "import sys; print(f'Python {sys.version}')" || {
    log_error "Virtual environment Python check failed"
    exit 1
}

# Ensure required Python packages
log_info "Checking Python dependencies..."
cd "${BENNIE_ROOT}"
"${VENV_PYTHON}" -c "import fastapi, uvicorn, playwright, sqlalchemy, redis, httpx, pydantic" 2>/dev/null || {
    log_warn "Some Python packages missing. Installing from requirements..."
    "${VENV_PYTHON}" -m pip install -q -r backend/requirements.txt 2>/dev/null || "${VENV_PYTHON}" -m pip install -q fastapi uvicorn playwright sqlalchemy redis httpx pydantic pydantic-settings python-multipart
}

# Install Playwright Chromium if needed
if [[ ! -d "$HOME/Library/Caches/ms-playwright" ]] && [[ ! -d "$HOME/.cache/ms-playwright" ]]; then
    log_info "Installing Playwright Chromium..."
    "${VENV_PYTHON}" -m playwright install chromium --with-deps 2>/dev/null || "${VENV_PYTHON}" -m playwright install chromium
fi

# Start Ollama if not running (do not claim ownership of system services)
log_info "Checking Ollama service..."
if ! curl -fsS "${OLLAMA_HOST}/api/tags" &>/dev/null; then
    log_info "Starting Ollama..."
    ollama serve &
    # Ollama is a system service, don't track for cleanup
    wait_for_service "Ollama" "curl -fsS ${OLLAMA_HOST}/api/tags"
else
    log_success "Ollama already running"
fi

# Ensure required models are available
log_info "Verifying Ollama models..."
for model in "qwen2.5:3b" "qwen2.5vl:3b" "nomic-embed-text"; do
    if ! curl -fsS "${OLLAMA_HOST}/api/tags" | grep -q "\"name\":\"${model}\""; then
        log_info "Pulling model: ${model}"
        ollama pull "${model}" || log_warn "Failed to pull ${model} (may already exist)"
    else
        log_success "Model ${model} available"
    fi
done

# Start Redis if not running (system service)
log_info "Checking Redis..."
if ! redis-cli -u "${REDIS_URL}" ping &>/dev/null; then
    log_info "Starting Redis..."
    redis-server --daemonize yes
    wait_for_service "Redis" "redis-cli -u ${REDIS_URL} ping"
else
    log_success "Redis already running"
fi

# Start PostgreSQL if not running (system service)
log_info "Checking PostgreSQL..."
if ! pg_isready -h "${POSTGRES_HOST}" -p "${POSTGRES_PORT}" -U "${POSTGRES_USER}" &>/dev/null; then
    log_info "Starting PostgreSQL..."
    if command -v brew &>/dev/null && brew services list | grep -q postgresql; then
        brew services start postgresql@16 2>/dev/null || brew services start postgresql 2>/dev/null
    elif command -v systemctl &>/dev/null; then
        sudo systemctl start postgresql 2>/dev/null || true
    fi
    wait_for_service "PostgreSQL" "pg_isready -h ${POSTGRES_HOST} -p ${POSTGRES_PORT} -U ${POSTGRES_USER}" 30
else
    log_success "PostgreSQL already running"
fi

# Ensure database exists
log_info "Ensuring PostgreSQL database exists..."
if ! PGPASSWORD="${POSTGRES_PASSWORD}" psql -h "${POSTGRES_HOST}" -p "${POSTGRES_PORT}" -U "${POSTGRES_USER}" -d postgres -c "SELECT 1 FROM pg_database WHERE datname = '${POSTGRES_DB}'" | grep -q 1; then
    log_info "Creating database: ${POSTGRES_DB}"
    PGPASSWORD="${POSTGRES_PASSWORD}" createdb -h "${POSTGRES_HOST}" -p "${POSTGRES_PORT}" -U "${POSTGRES_USER}" "${POSTGRES_DB}" 2>/dev/null || true
fi

# Export environment variables for backend BEFORE database initialization
export BENNIE_MODEL_PROVIDER
export BENNIE_EMBEDDING_PROVIDER
export BENNIE_VISION_ENABLED
export BENNIE_OLLAMA_URL
export BENNIE_MODEL_NAME
export BENNIE_OWNER_SECRET
export BENNIE_EXTENSION_ID
export BENNIE_ALLOWED_ORIGINS
export BENNIE_RATE_LIMIT_PER_MIN
export BENNIE_MAX_ACTIVE_TASKS
export BENNIE_ENV
export BENNIE_HEADLESS
export BENNIE_ALLOW_DIRECT_EXECUTION
export REDIS_URL
export BENNIE_REDIS_URL="${REDIS_URL}"
export BENNIE_PG_URL

# Initialize database tables
log_info "Initializing database tables..."
cd "${BENNIE_ROOT}"
"${VENV_PYTHON}" -c "
import asyncio
from backend.database.postgres import init_pg_db
asyncio.run(init_pg_db())
" || {
    log_error "Database initialization failed"
    exit 1
}
log_success "Database initialized"

# ===== PROCESS OWNERSHIP CHECKS =====

# Check for existing healthy backend
EXISTING_BACKEND_PID=$(check_existing_backend "${BACKEND_PORT}" || true)
if [[ -n "${EXISTING_BACKEND_PID}" ]]; then
    log_success "Adopting existing backend (PID: ${EXISTING_BACKEND_PID})"
    BACKEND_PID="${EXISTING_BACKEND_PID}"
    # Don't track for cleanup - we didn't start it
else
    # Port is free or occupied by non-Bennie process - verify it's free
    if lsof -ti:"${BACKEND_PORT}" -sTCP:LISTEN &>/dev/null; then
        log_error "Port ${BACKEND_PORT} is occupied by a non-Bennie process. Cannot start backend."
        log_error "Run: lsof -ti:${BACKEND_PORT} -sTCP:LISTEN to identify the process"
        exit 1
    fi
    start_backend
fi

# Check for existing healthy worker
if check_existing_worker; then
    log_success "Adopting existing Celery worker"
else
    start_celery_worker
fi

# Start Frontend (served by FastAPI static files)
log_success "Frontend served by Backend at http://127.0.0.1:${BACKEND_PORT}"

# Final health verification
log_info "Verifying all components..."
if ! curl -fsS "http://127.0.0.1:${BACKEND_PORT}/api/health" &>/dev/null; then
    log_error "Backend health check failed after startup"
    exit 1
fi

# Verify Celery worker is responsive (with retries)
log_info "Verifying Celery worker..."
attempt=1
while [[ $attempt -le 5 ]]; do
    if "${VENV_PYTHON}" -c "
import sys
sys.path.insert(0, '${BENNIE_ROOT}/backend')
from backend.celery_app.app import celery_app
inspect = celery_app.control.inspect(['worker1@bennie-main'], timeout=5)
stats = inspect.stats()
if stats and 'worker1@bennie-main' in stats:
    sys.exit(0)
sys.exit(1)
" 2>/dev/null; then
        log_success "Celery worker is healthy"
        break
    fi
    if [[ $attempt -eq 5 ]]; then
        log_error "Celery worker health check failed after startup"
        exit 1
    fi
    sleep 2
    ((attempt++))
done

log_success "=========================================="
log_success "Bennie 2.0 is running!"
log_success "=========================================="
echo ""
echo "  Frontend:     http://127.0.0.1:${BACKEND_PORT}"
echo "  API Health:   http://127.0.0.1:${BACKEND_PORT}/api/health"
echo "  API Docs:     http://127.0.0.1:${BACKEND_PORT}/docs"
echo "  WebSocket:    ws://127.0.0.1:${BACKEND_PORT}/ws/tasks/<task_id>"
echo ""
echo "  Ollama:       ${OLLAMA_HOST}"
echo "  Redis:        ${REDIS_URL}"
echo "  PostgreSQL:   postgresql://${POSTGRES_HOST}:${POSTGRES_PORT}/${POSTGRES_DB}"
echo ""
echo "  Model Provider: ${BENNIE_MODEL_PROVIDER} (${BENNIE_MODEL_NAME})"
echo ""
echo "Press Ctrl+C to stop services started by this instance"
echo ""

# Keep script running - wait for owned processes only
while true; do
    sleep 1
    # Check if all owned processes are still alive
    if [[ ${#PIDS[@]} -eq 0 ]]; then
        # No owned processes - wait for signal
        continue
    fi
    all_dead=true
    for pid in "${PIDS[@]}"; do
        if kill -0 "$pid" 2>/dev/null; then
            all_dead=false
            break
        fi
    done
    if [[ "$all_dead" == "true" ]]; then
        log_info "All owned processes have exited"
        break
    fi
done
