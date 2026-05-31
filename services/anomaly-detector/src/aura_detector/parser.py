import os

from drain3 import TemplateMiner
from drain3.file_persistence import FilePersistence
from drain3.masking import MaskingInstruction
from drain3.template_miner_config import TemplateMinerConfig

from .config import settings

# Order matters: mask high-cardinality tokens before plain numbers so trace/request IDs don't explode templates.
_MASKS = [
    (r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", "UUID"),
    (r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(\.\d+)?", "TS"),
    (r"(\d{1,3}\.){3}\d{1,3}(:\d+)?", "IP"),
    (r"0x[0-9a-fA-F]+", "HEX"),
    (r"\b[0-9a-fA-F]{12,}\b", "HEX"),
    (r"\b\d+\b", "NUM"),
]


def _build_miner() -> TemplateMiner:
    cfg = TemplateMinerConfig()
    cfg.profiling_enabled = False
    for pattern, name in _MASKS:
        cfg.masking_instructions.append(MaskingInstruction(pattern, name))
    os.makedirs(settings.state_dir, exist_ok=True)
    persistence = FilePersistence(os.path.join(settings.state_dir, "drain3.bin"))
    return TemplateMiner(persistence_handler=persistence, config=cfg)


class Parser:
    def __init__(self) -> None:
        self.miner = _build_miner()

    def process(self, message: str) -> dict:
        r = self.miner.add_log_message(message)
        return {
            "template_id": r.get("cluster_id"),
            "template": r.get("template_mined", ""),
            "change_type": r.get("change_type", ""),
            "size": r.get("cluster_size", 0),
        }
