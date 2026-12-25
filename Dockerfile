FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATABASE_PATH=/data/sentinel.db

WORKDIR /app

RUN groupadd --gid 1000 sentinel \
    && useradd --uid 1000 --gid 1000 --create-home sentinel \
    && mkdir -p /data \
    && chown -R sentinel:sentinel /data /app

COPY pyproject.toml README.md ./
COPY src ./src

RUN pip install --no-cache-dir .

USER sentinel

VOLUME ["/data"]

HEALTHCHECK --interval=2m --timeout=10s --start-period=60s --retries=3 \
    CMD ["sentinel", "healthcheck"]

ENTRYPOINT ["sentinel"]
CMD ["run"]
