import sys

from loguru import logger

from .correlator import run_loop


def main() -> None:
    logger.remove()
    logger.add(sys.stdout, level="INFO", format="{time:HH:mm:ss} {level: <7} {message}")
    run_loop()


if __name__ == "__main__":
    main()
