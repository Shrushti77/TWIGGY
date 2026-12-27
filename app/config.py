"""Application settings loaded from environment / .env file."""
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "development"
    app_secret_key: str = "dev-only-change-me"
    database_url: str = "sqlite:///./twiggy_dev.db"

    # Optional Supabase metadata (backend connects directly via DATABASE_URL)
    supabase_url: str = ""
    supabase_anon_key: str = ""
    supabase_service_role_key: str = ""

    # Google Gemini API (OpenAI-compatible endpoint)
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    gemini_timeout_seconds: float = 45.0

    # CORS / Frontend / Auth
    app_origin: str = "http://localhost:5173"
    jwt_expire_minutes: int = 10080
    cors_origins: str = "http://localhost:5173"

    # MCP Configuration
    # When empty, Genie connects to the mounted /mcp ASGI endpoint in-process
    # via the official MCP Streamable HTTP client (ASGITransport).
    # Set to e.g. "https://api.example.com/mcp" for split deployments.
    mcp_server_url: str = ""
    mcp_allowed_hosts: str = ""

    # Commerce / Safety rules
    order_high_value_threshold: int = 2000
    confirmation_ttl_seconds: int = 300
    enable_dynamic_open_hours: bool = False
    max_tool_calls_per_turn: int = 8

    # Operational safeguards
    rate_limit_per_minute: int = 180
    tracking_sse_step_seconds: float = 3.0

    @property
    def allowed_origins(self) -> list[str]:
        return [x.strip() for x in self.cors_origins.split(",") if x.strip()]

    @property
    def is_production(self) -> bool:
        return self.app_env.strip().lower() in ("production", "prod")

    @property
    def gemini_model_is_embedding(self) -> bool:
        m = (self.gemini_model or "").strip().lower()
        return any(tok in m for tok in ("embed", "embedding", "bge-", "e5-", "rerank"))

    @property
    def gemini_configured(self) -> bool:
        key = (self.gemini_api_key or "").strip()
        model = (self.gemini_model or "").strip()
        placeholders = ("YOUR_GEMINI_API_KEY", "")
        return bool(key and model and key not in placeholders and model not in placeholders)

    @property
    def parsed_mcp_allowed_hosts(self) -> list[str]:
        defaults = ["127.0.0.1:*", "localhost:*", "[::1]:*", "twiggy.internal", "testserver"]
        extra = [x.strip() for x in self.mcp_allowed_hosts.split(",") if x.strip()]
        return defaults + extra


settings = Settings()
