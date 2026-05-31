from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    redis_url: str = "redis://localhost:6379/0"
    raw_stream: str = "aura.logs.raw"
    anomaly_stream: str = "aura.anomalies"
    consumer_group: str = "anomaly-detector"
    consumer_name: str = "d1"

    cold_start_sec: int = 180
    dedup_ttl_sec: int = 60
    window_sec: int = 10
    spike_min: int = 8
    spike_factor: float = 3.0

    # Only generate anomalies for these namespaces (collectors still gather everything). Empty = all.
    focus_namespaces: str = "demo,aura-system"
    # A log line is "concerning" enough for the novelty signal if it matches this:
    severity_regex: str = (
        r"(?i)\b(error|warn|warning|fatal|critical|fail|failed|failure|refused|timeout|"
        r"oomkilled|crashloop|crashloopbackoff|backoff|unhealthy|exception|panic|"
        r"could not|cannot|no space|denied|evicted)\b"
    )
    state_dir: str = "state"


settings = Settings()
