from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

_SECRET_RE = re.compile(r"^[0-9a-f]{32}$")


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return

    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue

        key, value = stripped.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def set_env_value(path: Path, key: str, value: str) -> None:
    lines: list[str] = []
    replaced = False

    if path.exists():
        lines = path.read_text(encoding="utf-8").splitlines()

    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            continue

        current_key = line.split("=", 1)[0].strip()
        if current_key == key:
            lines[index] = f"{key}={value}"
            replaced = True

    if not replaced:
        lines.append(f"{key}={value}")

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _parse_admin_ids(raw: str) -> set[int]:
    ids: set[int] = set()
    for chunk in raw.split(","):
        value = chunk.strip()
        if not value:
            continue
        ids.add(int(value))

    if not ids:
        raise ValueError("ADMIN_IDS is empty")
    return ids


def _normalize_secret(raw: str) -> str:
    value = raw.strip().lower()

    if value.startswith("dd") and len(value) == 34 and _SECRET_RE.fullmatch(value[2:]):
        value = value[2:]

    if not _SECRET_RE.fullmatch(value):
        raise ValueError("MTPROTO_SECRET must be 32 hex chars")

    return value


@dataclass(slots=True)
class Settings:
    bot_token: str
    admin_ids: set[int]
    mtproto_secret: str
    env_path: Path
    compose_file: Path
    db_path: Path
    docker_bin: str
    mtproto_container_name: str
    mtproto_service_name: str
    mtproto_public_port: int
    free_proxy_source_url: str

    @classmethod
    def load(cls) -> "Settings":
        env_path = Path(os.getenv("ENV_FILE", ".env")).resolve()
        load_dotenv(env_path)

        bot_token = os.getenv("BOT_TOKEN", "").strip()
        if not bot_token:
            raise ValueError("BOT_TOKEN is required")

        admin_ids = _parse_admin_ids(os.getenv("ADMIN_IDS", ""))
        mtproto_secret = _normalize_secret(os.getenv("MTPROTO_SECRET", ""))

        compose_file = Path(os.getenv("COMPOSE_FILE", "docker-compose.yml")).resolve()
        db_path = Path(os.getenv("DB_PATH", "data/proxies.db")).resolve()

        public_port = int(os.getenv("MTPROTO_PORT", "9443"))

        return cls(
            bot_token=bot_token,
            admin_ids=admin_ids,
            mtproto_secret=mtproto_secret,
            env_path=env_path,
            compose_file=compose_file,
            db_path=db_path,
            docker_bin=os.getenv("DOCKER_BIN", "docker").strip() or "docker",
            mtproto_container_name=os.getenv("MTPROTO_CONTAINER", "mtproto-proxy"),
            mtproto_service_name=os.getenv("MTPROTO_SERVICE", "mtproto-proxy"),
            mtproto_public_port=public_port,
            free_proxy_source_url=os.getenv(
                "FREE_PROXY_SOURCE_URL",
                "https://raw.githubusercontent.com/hookzof/socks5_list/master/tg/mtproto.json",
            ),
        )
