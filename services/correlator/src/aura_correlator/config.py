from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    redis_url: str = "redis://localhost:6379/0"
    anomaly_stream: str = "aura.anomalies"
    action_stream: str = "aura.actions"

    correlation_window_sec: int = 30
    correlation_cooldown_sec: int = 60   # don't re-correlate same namespace within this
    poll_sec: int = 5

    llm_provider: str = "gemini"          # gemini | ollama
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.1-flash-lite"
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = "qwen3.5:9b"


settings = Settings()
