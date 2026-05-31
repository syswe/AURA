import asyncio
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, HTTPException
from loguru import logger

from .config import settings

_conn: psycopg.Connection | None = None
_load_task: asyncio.Task | None = None
_app_config: dict = {}


def set_config(cfg: dict) -> None:
    global _app_config
    _app_config = cfg


def get_conn() -> psycopg.Connection:
    global _conn
    if _conn is None or _conn.closed:
        _conn = psycopg.connect(settings.database_url, autocommit=True, connect_timeout=5)
    return _conn


def _reset_conn() -> None:
    global _conn
    try:
        if _conn is not None:
            _conn.close()
    except Exception:
        pass
    _conn = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    for i in range(30):
        try:
            get_conn().execute(
                "CREATE TABLE IF NOT EXISTS orders (id serial PRIMARY KEY, item text, ts timestamptz DEFAULT now())"
            )
            logger.info("db ready, orders table ensured")
            break
        except Exception as e:  # noqa: BLE001
            logger.warning(f"db not ready ({i}): {e}")
            _reset_conn()
            await asyncio.sleep(2)
    else:
        logger.error("db connection failed: table create gave up")
    yield


app = FastAPI(title="order-api", lifespan=lifespan)


@app.get("/")
async def root():
    return {"service": "order-api", "config": _app_config}


@app.get("/health")
async def health():
    try:
        get_conn().execute("SELECT 1")
        return {"status": "ok"}
    except Exception as e:  # noqa: BLE001
        logger.error(f"db connection failed: {e}")
        _reset_conn()
        raise HTTPException(status_code=503, detail="db unavailable")


@app.post("/orders")
async def create_order(item: str = "manual"):
    try:
        row = get_conn().execute(
            "INSERT INTO orders (item) VALUES (%s) RETURNING id", (item,)
        ).fetchone()
        return {"id": row[0], "item": item}
    except Exception as e:  # noqa: BLE001
        logger.error(f"db connection failed: {e}")
        _reset_conn()
        raise HTTPException(status_code=503, detail="db write failed")


@app.get("/orders")
async def list_orders():
    try:
        rows = get_conn().execute(
            "SELECT id, item, ts FROM orders ORDER BY id DESC LIMIT 10"
        ).fetchall()
        return [{"id": r[0], "item": r[1], "ts": str(r[2])} for r in rows]
    except Exception as e:  # noqa: BLE001
        logger.error(f"db connection failed: {e}")
        _reset_conn()
        raise HTTPException(status_code=503, detail="db read failed")


async def _load_loop():
    interval = 1.0 / max(float(_app_config.get("rate", 5)), 0.2)
    logger.info(f"load-test started interval={interval:.2f}s")
    while True:
        try:
            row = get_conn().execute(
                "INSERT INTO orders (item) VALUES ('load') RETURNING id"
            ).fetchone()
            logger.info(f"order inserted id={row[0]}")
        except Exception as e:  # noqa: BLE001
            logger.error(f"db connection failed: {e}")
            _reset_conn()
        await asyncio.sleep(interval)


@app.post("/load-test")
async def load_test():
    global _load_task
    if _load_task is None or _load_task.done():
        _load_task = asyncio.create_task(_load_loop())
        return {"load": "started"}
    return {"load": "already running"}
