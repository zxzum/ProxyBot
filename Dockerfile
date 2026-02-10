FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Install Docker CLI only (daemon NOT required)
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        docker.io \
    && rm -rf /var/lib/apt/lists/*

# Create non-root user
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

# Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Application code
COPY app ./app

# Persistent data (SQLite)
RUN mkdir -p /app/data \
    && chown -R appuser:appgroup /app

USER appuser

CMD ["python", "-m", "app.main"]
