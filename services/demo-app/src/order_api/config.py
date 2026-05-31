from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    database_url: str = "postgresql://aura:aura@postgres:5432/orders"
    # ORDER_API_CONFIG is a JSON string; a malformed value crashes startup on purpose (bad-config scenario).
    order_api_config: str = '{"rate": 5}'
    log_level: str = "INFO"
    # Allocate this many MB at startup; used by the oom-kill scenario to deterministically exceed mem limit.
    startup_balloon_mb: int = 0


settings = Settings()
