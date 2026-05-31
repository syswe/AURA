FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/src

WORKDIR /app

RUN pip install --no-cache-dir \
    "fastapi>=0.110" \
    "uvicorn[standard]>=0.27" \
    "psycopg[binary]>=3.1" \
    "pydantic>=2" \
    "pydantic-settings>=2" \
    "loguru>=0.7"

COPY src ./src

EXPOSE 8000
CMD ["python", "-m", "order_api"]
