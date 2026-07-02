from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    redis_url: str = "redis://localhost:6379/0"
    action_stream: str = "aura.actions"
    anomaly_stream: str = "aura.anomalies"
    outcome_stream: str = "aura.action_outcomes"
    audit_stream: str = "aura.audit"

    cooldown_sec: int = 600
    verify_after_sec: int = 60          # floored to >dedup TTL at runtime so persistent faults re-surface
    blast_radius_limit: int = 5
    allowed_namespaces: str = "demo,aura-system"


settings = Settings()

# Deterministic tier mapping - authoritative, NOT trusting the LLM's risk_tier.
TOOL_TIERS = {
    "scale_workload": 1,
    "rollback_deployment": 2,
    "patch_deployment_resources": 2,
    "patch_pvc_size": 2,
    "delete_resource": 4,
}

# Whitelist of params each tool accepts (filter LLM output so unknown keys can't reach kubectl).
TOOL_PARAMS = {
    "rollback_deployment": ["namespace", "name"],
    "scale_workload": ["namespace", "kind", "name", "replicas"],
    "patch_deployment_resources": ["namespace", "name", "memory_limit"],
    "patch_pvc_size": ["namespace", "name", "new_size"],
    "delete_resource": ["namespace", "kind", "name"],
}
