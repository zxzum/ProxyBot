# TelegramProxyBot

Private Telegram administration bot (aiogram v3) + MTProto proxy stack.

The project runs two services with Docker Compose:
1. `mtproto-proxy` (`telegrammessenger/proxy`)
2. `mtproto-admin-bot` (personal admin bot)

All bot UI text is Russian, as requested.

## Features

- Private admin access (`ADMIN_IDS` whitelist)
- MTProto proxy control:
  - restart container
  - rotate secret with controlled redeploy
  - show current proxy link
  - inspect running status / uptime / restart count
- Free MTProto proxy aggregator:
  - fetches from `https://raw.githubusercontent.com/hookzof/socks5_list/master/tg/mtproto.json`
  - stores data in SQLite
  - deduplicates by `host:port:secret`
  - measures real TCP latency from your server
  - compares declared vs measured ping (`OK`, `SUSPICIOUS`, `DEAD`)
  - sorting/filtering and paginated Telegram UI

## Project Layout

```text
app/
 ├── main.py
 ├── config.py
 ├── docker_utils.py
 ├── proxy_admin.py
 ├── free_proxies/
 │   ├── fetcher.py
 │   ├── checker.py
 │   ├── storage.py
 │   ├── filters.py
Dockerfile
docker-compose.yml
requirements.txt
.env.example
README.md
```

## Prerequisites

- Linux server (Ubuntu-like)
- Docker installed
- Docker Compose installed
- Telegram bot token from `@BotFather`
- Your Telegram numeric user ID

## Migration From Existing Working Proxy (Same Secret)

The key point: do **not** change your current MTProto secret before first deploy.

1. Get your current proxy secret from the old running container:

```bash
docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' mtproto-proxy | grep '^SECRET='
```

2. Prepare `.env`:

```bash
cp .env.example .env
```

3. Edit `.env` and set:
- `BOT_TOKEN`
- `ADMIN_IDS`
- `MTPROTO_SECRET` to the exact existing `SECRET` value from step 1

4. Stop the old standalone proxy container (if it exists outside this compose stack):

```bash
docker stop mtproto-proxy
```

5. Start this project:

```bash
docker compose up -d --build
```

After startup, the proxy works on the same endpoint (`9443`) with the same secret.

## Build and Run

```bash
cp .env.example .env
# edit .env

docker compose up -d --build
```

Check logs:

```bash
docker compose logs -f bot
```

## Optional: Docker Socket Group Access for Non-Root Bot User

If bot commands fail with Docker permission errors, set the Docker socket GID in `.env`:

```bash
stat -c '%g' /var/run/docker.sock
```

Then put that value into `DOCKER_GID` and restart:

```bash
docker compose up -d --build
```

If your distro exposes Docker CLI under a non-standard name/path, set `DOCKER_BIN` in `.env`
(for example `DOCKER_BIN=/usr/bin/docker` or `DOCKER_BIN=docker.io`).

## Bot Usage

1. Open your bot in Telegram.
2. Send `/start`.
3. Use inline buttons:
- `🔄 Перезапустить прокси`
- `🔑 Сменить ключ`
- `🔗 Показать ссылку`
- `📊 Статус прокси`
- `🆓 Бесплатные прокси`

### Secret Rotation Behavior

`🔑 Сменить ключ` does the following:
1. Generates secure 32-hex secret
2. Updates `MTPROTO_SECRET` in `.env`
3. Stops/removes `mtproto-proxy`
4. Runs `docker compose up -d mtproto-proxy`
5. Returns new `tg://proxy?...` link
6. Old link becomes invalid

## Security Notes

- Only `ADMIN_IDS` can use the bot.
- Non-admins always receive: `⛔ Доступ запрещён`
- Bot manages only `mtproto-proxy` container.
- No Docker SDK is used; only subprocess CLI commands.
- No privileged containers are used.
- Keep `.env` private.

## Data Persistence

- Free proxy database is stored in `./data/proxies.db`.
- MTProto secret is persisted in `.env`.

## Stop

```bash
docker compose down
```
