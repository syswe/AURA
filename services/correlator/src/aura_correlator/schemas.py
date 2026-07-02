from pydantic import BaseModel

# Inline JSON schema (no $ref/$defs) - works for BOTH Gemini response_json_schema and Ollama format.
CORRELATION_SCHEMA = {
    "type": "object",
    "properties": {
        "related": {"type": "boolean"},
        "confidence": {"type": "number"},
        "root_cause": {"type": "string"},
        "reasoning": {"type": "string"},
        "proposed_actions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "tool": {
                        "type": "string",
                        "enum": [
                            "rollback_deployment",
                            "scale_workload",
                            "patch_deployment_resources",
                            "patch_pvc_size",
                        ],
                    },
                    "params": {
                        "type": "object",
                        "properties": {
                            "namespace": {"type": "string"},
                            # 'name' is REQUIRED below: the structured-output contract forces the
                            # model to name the target workload, so it can never emit an action
                            # the executor would reject for a missing name (every whitelisted
                            # tool acts on a single named workload).
                            "name": {"type": "string"},
                            "kind": {"type": "string"},
                            "replicas": {"type": "integer"},
                            "memory_limit": {"type": "string"},
                            "new_size": {"type": "string"},
                        },
                        "required": ["namespace", "name"],
                    },
                    "risk_tier": {"type": "integer"},
                    "expected_fingerprint_to_clear": {"type": "string"},
                },
                "required": ["tool", "risk_tier", "params"],
            },
        },
    },
    "required": ["related", "root_cause", "proposed_actions"],
}


class Action(BaseModel):
    tool: str
    params: dict = {}
    risk_tier: int = 3
    expected_fingerprint_to_clear: str = ""


class CorrelationResult(BaseModel):
    related: bool = False
    confidence: float = 0.0
    root_cause: str = ""
    reasoning: str = ""
    proposed_actions: list[Action] = []
