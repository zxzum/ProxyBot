from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


@dataclass(slots=True)
class CommandResult:
    ok: bool
    stdout: str
    stderr: str
    exit_code: int


@dataclass(slots=True)
class ProxyContainerStatus:
    exists: bool
    running: bool
    uptime_seconds: int | None
    restart_count: int


async def run_command(
    command: list[str],
    cwd: Path | None = None,
    timeout: int = 60,
) -> CommandResult:
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(cwd) if cwd else None,
        )
    except FileNotFoundError:
        binary_name = command[0] if command else "<empty>"
        return CommandResult(
            ok=False,
            stdout="",
            stderr=f"Command not found: {binary_name}",
            exit_code=127,
        )

    try:
        stdout_raw, stderr_raw = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        return CommandResult(ok=False, stdout="", stderr="Command timed out", exit_code=124)

    stdout = stdout_raw.decode("utf-8", errors="replace").strip()
    stderr = stderr_raw.decode("utf-8", errors="replace").strip()
    return CommandResult(ok=process.returncode == 0, stdout=stdout, stderr=stderr, exit_code=process.returncode)


def _is_not_found_error(stderr: str) -> bool:
    lowered = stderr.lower()
    return "no such container" in lowered or "not found" in lowered


def _parse_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None

    normalized = value.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(normalized)
    except ValueError:
        return None


def format_uptime(uptime_seconds: int | None) -> str:
    if uptime_seconds is None or uptime_seconds < 0:
        return "-"

    days, rem = divmod(uptime_seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)

    if days > 0:
        return f"{days}д {hours}ч {minutes}м"
    if hours > 0:
        return f"{hours}ч {minutes}м"
    return f"{minutes}м"


class DockerController:
    def __init__(self, compose_file: Path, docker_bin: str = "docker") -> None:
        self.compose_file = compose_file
        self.compose_cwd = compose_file.parent
        self.docker_bin = docker_bin
        self._resolved_docker_bin: str | None = None
        self._compose_command: list[str] | None = None

    async def _detect_docker_binary(self) -> str | None:
        if self._resolved_docker_bin is not None:
            return self._resolved_docker_bin

        candidates = [
            self.docker_bin,
            "docker",
            "/usr/bin/docker",
            "/usr/local/bin/docker",
            "docker.io",
            "/usr/bin/docker.io",
        ]

        seen: set[str] = set()
        for candidate in candidates:
            candidate = candidate.strip()
            if not candidate or candidate in seen:
                continue
            seen.add(candidate)

            result = await run_command([candidate, "version", "--format", "{{.Client.Version}}"], timeout=15)
            if result.ok:
                self._resolved_docker_bin = candidate
                return candidate

        return None

    async def _detect_compose_command(self) -> list[str] | None:
        if self._compose_command is not None:
            return self._compose_command

        docker_bin = await self._detect_docker_binary()
        candidates: list[list[str]] = []
        if docker_bin is not None:
            candidates.append([docker_bin, "compose"])
        candidates.extend((["docker-compose"], ["/usr/bin/docker-compose"]))

        for candidate in candidates:
            result = await run_command([*candidate, "version"], timeout=15)
            if result.ok:
                self._compose_command = list(candidate)
                return self._compose_command

        return None

    async def _run_docker(self, args: list[str], timeout: int = 90) -> CommandResult:
        docker_bin = await self._detect_docker_binary()
        if docker_bin is None:
            return CommandResult(
                ok=False,
                stdout="",
                stderr="Docker CLI not found in container",
                exit_code=127,
            )

        return await run_command([docker_bin, *args], timeout=timeout)

    async def restart_container(self, container_name: str) -> bool:
        result = await self._run_docker(["restart", container_name], timeout=90)
        return result.ok

    async def stop_container(self, container_name: str) -> bool:
        result = await self._run_docker(["stop", container_name], timeout=90)
        if result.ok or _is_not_found_error(result.stderr):
            return True
        return False

    async def remove_container(self, container_name: str) -> bool:
        result = await self._run_docker(["rm", container_name], timeout=90)
        if result.ok or _is_not_found_error(result.stderr):
            return True
        return False

    async def compose_up_service(self, service_name: str) -> bool:
        compose_command = await self._detect_compose_command()
        if compose_command is None:
            return False

        command = [
            *compose_command,
            "-f",
            str(self.compose_file),
            "up",
            "-d",
            service_name,
        ]
        result = await run_command(command, cwd=self.compose_cwd, timeout=180)
        return result.ok

    async def inspect_container(self, container_name: str) -> dict | None:
        result = await self._run_docker(["inspect", container_name], timeout=30)
        if not result.ok:
            return None

        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError:
            return None

        if not payload:
            return None
        return payload[0]

    async def get_container_status(self, container_name: str) -> ProxyContainerStatus:
        result = await self._run_docker(["inspect", container_name], timeout=30)
        if not result.ok:
            return ProxyContainerStatus(exists=False, running=False, uptime_seconds=None, restart_count=0)

        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError:
            return ProxyContainerStatus(exists=False, running=False, uptime_seconds=None, restart_count=0)

        if not payload:
            return ProxyContainerStatus(exists=False, running=False, uptime_seconds=None, restart_count=0)

        item = payload[0]
        state = item.get("State", {})
        running = bool(state.get("Running", False))
        restart_count = int(item.get("RestartCount", 0))

        started_at = _parse_timestamp(state.get("StartedAt"))
        uptime_seconds: int | None = None
        if started_at and running:
            uptime_seconds = int((datetime.now(timezone.utc) - started_at).total_seconds())

        return ProxyContainerStatus(
            exists=True,
            running=running,
            uptime_seconds=uptime_seconds,
            restart_count=restart_count,
        )
