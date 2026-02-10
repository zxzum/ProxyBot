FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Only base certs, docker CLI берём с хоста
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Non-root user
ARG BOT_UID=1000
ARG BOT_GID=1000

RUN groupadd -g ${BOT_GID} appgroup \
    && useradd \
       --create-home \
       --uid ${BOT_UID} \
       --gid ${BOT_GID} \
       --shell /usr/sbin/nologin \
       appuser

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

RUN mkdir -p /app/data \
    && chown -R appuser:appgroup /app

USER appuser

CMD ["python", "-m", "app.main"]
