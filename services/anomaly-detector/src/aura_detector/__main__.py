import sys
import time

import redis
from loguru import logger

from .config import settings
from .detector import Detector
from .publisher import Publisher


def main() -> None:
    logger.remove()
    logger.add(sys.stdout, level="INFO", format="{time:HH:mm:ss} {level: <7} {message}")

    r = redis.from_url(settings.redis_url, decode_responses=True)
    try:
        r.xgroup_create(settings.raw_stream, settings.consumer_group, id="$", mkstream=True)
    except redis.ResponseError as e:
        if "BUSYGROUP" not in str(e):
            raise

    det = Detector()
    pub = Publisher(r)
    logger.info(f"detector up; cold_start={settings.cold_start_sec}s focus={det.focus or 'ALL'}")

    published = 0
    last_log = 0.0
    while True:
        resp = r.xreadgroup(
            settings.consumer_group, settings.consumer_name,
            {settings.raw_stream: ">"}, count=200, block=2000,
        )
        if resp:
            for _stream, entries in resp:
                for eid, fields in entries:
                    for a in det.process(fields):
                        if pub.publish(a):
                            published += 1
                            logger.warning(
                                f"ANOMALY[{a['method']}] ns={a['scope']['namespace']} "
                                f"dep={a['scope']['deployment']} score={a['score']} "
                                f"tmpl='{a['evidence']['template'][:70]}'"
                            )
                    r.xack(settings.raw_stream, settings.consumer_group, eid)

        now = time.time()
        if det.shadow and now - last_log > 15:
            logger.info(f"TRAINING templates={det.template_count} ({int(now - det.start)}/{settings.cold_start_sec}s)")
            last_log = now
        elif not det.shadow and now - last_log > 60:
            logger.info(f"active templates={det.template_count} published={published}")
            last_log = now


if __name__ == "__main__":
    main()
