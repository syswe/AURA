import json
import sys

from loguru import logger

from .config import settings

_balloon: bytearray | None = None  # held reference so the oom-kill balloon is not garbage-collected


def _configure_logging() -> None:
    logger.remove()
    # Plain "LEVEL message" so the detector's severity regex (WARN/ERROR) and Drain3 work on stdout.
    logger.add(sys.stdout, level=settings.log_level, format="{level: <5} {message}", colorize=False)


def main() -> None:
    _configure_logging()

    # Parse config BEFORE serving. Malformed JSON -> log + exit(1) -> CrashLoopBackOff (bad-config scenario).
    try:
        cfg = json.loads(settings.order_api_config)
    except Exception as e:  # noqa: BLE001
        logger.error(f"config parse error: {e}")
        sys.exit(1)

    # Deterministic memory pressure for the oom-kill scenario: hold a balloon so RSS exceeds the mem limit.
    global _balloon
    if settings.startup_balloon_mb > 0:
        _balloon = bytearray(settings.startup_balloon_mb * 1024 * 1024)
        logger.warning(f"allocated startup balloon {settings.startup_balloon_mb}MB")

    import uvicorn

    from .app import app, set_config

    set_config(cfg)
    logger.info(f"order-api starting with config={cfg}")
    uvicorn.run(app, host="0.0.0.0", port=8000, log_level=settings.log_level.lower())


if __name__ == "__main__":
    main()
