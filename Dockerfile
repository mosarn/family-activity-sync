FROM python:3.12.15-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    FAS_MODE=demo \
    FAS_CONFIG_ROOT=/app/private/config \
    FAS_JOURNAL_ROOT=/app/private/journal \
    FAS_PORT=8080

WORKDIR /app
COPY src/ /app/src/
COPY config/examples/demo.example.json /app/private/config/demo.json
COPY config/examples/svenskalag.example.json /app/private/config/svenskalag.json
COPY config/examples/sportadmin.example.json /app/private/config/sportadmin.json
COPY config/examples/private-access.example.json /app/private/config/private-access.json
COPY config/examples/family.example.json /app/demo/family.example.json

RUN groupadd --gid 10001 fas && useradd --uid 10001 --gid 10001 --no-create-home fas \
    && mkdir -p /app/private/journal \
    && chown -R 10001:10001 /app/src /app/private /app/demo \
    && chmod 0700 /app/src \
    && chmod 0700 /app/private /app/private/config /app/private/journal /app/demo \
    && chmod 0600 /app/private/config/*.json /app/demo/*.json

USER 10001:10001
EXPOSE 8080
CMD ["python", "-B", "-m", "demo_server"]
