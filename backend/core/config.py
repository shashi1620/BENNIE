"""
Configuration for Bennie 2.0 with Resource Enforcement.

All resource limits can be overridden via environment variables:
- RESOURCE_MAX_RSS_MB: Max process RSS (default 6000)
- RESOURCE_MAX_REDIS_MB: Max Redis memory (default 500)
- RESOURCE_MAX_CHROMADB_MB: Max ChromaDB disk (default 1000)
- RESOURCE_MAX_BROWSER_CONTEXTS: Max browser contexts (default 3)
- RESOURCE_MAX_TABS_PER_CONTEXT: Max tabs per context (default 5)
- RESOURCE_MAX_SCREENSHOT_MB: Max screenshot size (default 1.0)
- RESOURCE_PERCEPTION_FREQUENCY: Vision every N steps (default 3)
- RESOURCE_SCREENSHOT_INTERVAL: Screenshot every N steps (default 5)
- RESOURCE_MAX_CONCURRENT_TASKS: Max concurrent tasks (default 3)
- RESOURCE_WORKER_MAX_MB: Worker memory limit (default 6000)
- RESOURCE_TASK_LIMIT_MB: Per-task memory limit (default 2000)
- RESOURCE_DB_POOL_MAX: DB pool max size (default 5)
- RESOURCE_MODEL_CTX_MIN: Min model context tokens (default 50)
- RESOURCE_MODEL_CTX_MAX: Max model context tokens (default 4000)
- RESOURCE_ENABLE_ENFORCEMENT: Enable enforcement (default true)
- RESOURCE_DETERMINISTIC_FIRST: Deterministic-first routing (default true)
- RESOURCE_VISION_GATING: Vision gating enabled (default true)
- RESOURCE_MODEL_LRU: Model LRU eviction (default true)
"""
import os
from pathlib import Path
from pydantic import BaseModel, Field

# Load .env file if present (must be before settings are read)
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass  # python-dotenv not installed, rely on system env vars

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DATA_DIR = BASE_DIR / "data"
DATABASE_PATH = DATA_DIR / "database" / "bennie.db"
EVIDENCE_DIR = DATA_DIR / "evidence"
SCREENSHOTS_DIR = DATA_DIR / "screenshots"
DOWNLOADS_DIR = DATA_DIR / "downloads"
TEMP_DIR = DATA_DIR / "temporary"

for d in [DATA_DIR, DATA_DIR / "database", EVIDENCE_DIR, SCREENSHOTS_DIR, DOWNLOADS_DIR, TEMP_DIR]:
    d.mkdir(parents=True, exist_ok=True)


class Settings(BaseModel):
    app_name: str = "Bennie — Make it happen"
    version: str = "2.0.0"
    env: str = os.getenv("BENNIE_ENV", "development")
    port: int = int(os.getenv("PORT", os.getenv("BENNIE_PORT", "8000")))
    db_path: str = str(DATABASE_PATH)
    evidence_dir: str = str(EVIDENCE_DIR)
    screenshots_dir: str = str(SCREENSHOTS_DIR)
    downloads_dir: str = str(DOWNLOADS_DIR)
    temp_dir: str = str(TEMP_DIR)

    # Browser config
    browser_headless: bool = os.getenv("BENNIE_HEADLESS", "true").lower() in ("true", "1", "yes")
    browser_timeout_ms: int = int(os.getenv("BENNIE_BROWSER_TIMEOUT_MS", "30000"))
    navigation_timeout_ms: int = int(os.getenv("BENNIE_NAV_TIMEOUT_MS", "30000"))
    viewport_width: int = 1280
    viewport_height: int = 800

    # Agent execution limits
    max_steps_per_task: int = 25
    max_retries_per_step: int = 3
    action_delay_ms: int = 400

    # Model config
    model_provider: str = os.getenv("BENNIE_MODEL_PROVIDER", "ollama")
    local_first_mode: bool = True
    allow_remote_memory_context: bool = False
    website_memory_ttl_hours: int = 72
    research_max_sources: int = 5
    cortex_llm_timeout_s: float = float(os.getenv("BENNIE_CORTEX_LLM_TIMEOUT_S", "60.0"))
    ollama_url: str = os.getenv("BENNIE_OLLAMA_URL", "http://127.0.0.1:11434")
    model_name: str = os.getenv("BENNIE_MODEL_NAME", "qwen2.5:3b")

    # Vision config
    vision_enabled: bool = os.getenv("BENNIE_VISION_ENABLED", "false").lower() in ("true", "1", "yes")
    vision_model: str = os.getenv("BENNIE_VISION_MODEL", "qwen2.5vl:3b")
    vision_timeout_s: float = float(os.getenv("BENNIE_VISION_TIMEOUT_S", "90.0"))

    # Search provider config (secrets never serialized/logged)
    exa_api_key: str = Field(default_factory=lambda: os.getenv("EXA_API_KEY", ""), repr=False, exclude=True)
    tavily_api_key: str = Field(default_factory=lambda: os.getenv("TAVILY_API_KEY", ""), repr=False, exclude=True)
    search_max_calls_per_task: int = int(os.getenv("BENNIE_SEARCH_MAX_CALLS_PER_TASK", "15"))
    search_global_daily_limit: int = int(os.getenv("BENNIE_SEARCH_GLOBAL_DAILY_LIMIT", "1000"))
    search_cache_ttl_s: float = float(os.getenv("BENNIE_SEARCH_CACHE_TTL_S", "3600.0"))
    exhibition_mode: bool = os.getenv("BENNIE_EXHIBITION_MODE", "false").lower() in ("true", "1", "yes")
    exhibition_credit_reserve_pct: int = int(os.getenv("BENNIE_EXHIBITION_RESERVE_PCT", "50"))
    exa_configured_credits: float = float(os.getenv("BENNIE_EXA_CREDITS", "1000.0"))
    tavily_configured_credits: float = float(os.getenv("BENNIE_TAVILY_CREDITS", "1000.0"))

    # Safety risk threshold requiring user approval
    require_approval_for_high_risk: bool = True

    # === Resource Enforcement Configuration ===

    # Process limits
    resource_max_rss_mb: int = int(os.getenv("RESOURCE_MAX_RSS_MB", "6000"))

    # Redis limits
    resource_max_redis_mb: int = int(os.getenv("RESOURCE_MAX_REDIS_MB", "500"))

    # ChromaDB limits
    resource_max_chromadb_mb: int = int(os.getenv("RESOURCE_MAX_CHROMADB_MB", "1000"))
    resource_max_vectors: int = int(os.getenv("RESOURCE_MAX_VECTORS", "100000"))

    # Browser limits
    resource_max_browser_contexts: int = int(os.getenv("RESOURCE_MAX_BROWSER_CONTEXTS", "3"))
    resource_max_tabs_per_context: int = int(os.getenv("RESOURCE_MAX_TABS_PER_CONTEXT", "5"))
    resource_max_screenshot_mb: float = float(os.getenv("RESOURCE_MAX_SCREENSHOT_MB", "1.0"))
    resource_screenshot_format: str = os.getenv("RESOURCE_SCREENSHOT_FORMAT", "jpeg")
    resource_screenshot_quality: int = int(os.getenv("RESOURCE_SCREENSHOT_QUALITY", "75"))
    resource_viewport_max_width: int = int(os.getenv("RESOURCE_VIEWPORT_MAX_WIDTH", "1280"))
    resource_viewport_max_height: int = int(os.getenv("RESOURCE_VIEWPORT_MAX_HEIGHT", "800"))
    resource_max_js_heap_mb: int = int(os.getenv("RESOURCE_MAX_JS_HEAP_MB", "500"))
    resource_context_ttl_seconds: int = int(os.getenv("RESOURCE_CONTEXT_TTL_SECONDS", "3600"))

    # Perception limits
    resource_perception_frequency: int = int(os.getenv("RESOURCE_PERCEPTION_FREQUENCY", "3"))
    resource_screenshot_sampling_interval: int = int(os.getenv("RESOURCE_SCREENSHOT_INTERVAL", "5"))

    # Task limits
    resource_max_concurrent_tasks: int = int(os.getenv("RESOURCE_MAX_CONCURRENT_TASKS", "3"))
    resource_max_steps_before_checkpoint: int = int(os.getenv("RESOURCE_MAX_STEPS_CHECKPOINT", "10"))

    # Model limits
    resource_model_context_min_tokens: int = int(os.getenv("RESOURCE_MODEL_CTX_MIN", "50"))
    resource_model_context_max_tokens: int = int(os.getenv("RESOURCE_MODEL_CTX_MAX", "4000"))

    # Worker limits
    resource_worker_max_memory_mb: int = int(os.getenv("RESOURCE_WORKER_MAX_MB", "6000"))
    resource_task_memory_limit_mb: int = int(os.getenv("RESOURCE_TASK_LIMIT_MB", "2000"))

    # Database pool limits
    resource_db_pool_max_size: int = int(os.getenv("RESOURCE_DB_POOL_MAX", "5"))
    resource_db_pool_timeout: int = int(os.getenv("RESOURCE_DB_POOL_TIMEOUT", "30"))

    # Feature flags
    resource_enable_enforcement: bool = os.getenv("RESOURCE_ENABLE_ENFORCEMENT", "true").lower() in ("true", "1", "yes")
    resource_deterministic_first: bool = os.getenv("RESOURCE_DETERMINISTIC_FIRST", "true").lower() in ("true", "1", "yes")
    resource_vision_gating: bool = os.getenv("RESOURCE_VISION_GATING", "true").lower() in ("true", "1", "yes")
    resource_model_lru_eviction: bool = os.getenv("RESOURCE_MODEL_LRU", "true").lower() in ("true", "1", "yes")

    # Model memory estimates (in MB)
    resource_model_memory_estimates: dict = {
        "qwen2.5:3b": 2048,
        "qwen2.5vl:3b": 2048,
        "nomic-embed-text": 512,
        "qwen2.5:1.5b": 1024,
    }


settings = Settings()