from __future__ import annotations

import asyncio
import ipaddress
import os
import secrets
import time
from urllib.request import Request, urlopen

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.config import Settings, set_env_value
from app.docker_utils import DockerController, ProxyContainerStatus, format_uptime
from app.free_proxies.checker import check_targets
from app.free_proxies.fetcher import fetch_candidates
from app.free_proxies.filters import ProxyQuery
from app.free_proxies.storage import ProxyStorage, StoredProxy


IP_CHECK_URLS = (
    "https://api.ipify.org",
    "https://ifconfig.me/ip",
    "https://icanhazip.com",
)


def _is_hex(value: str) -> bool:
    try:
        int(value, 16)
    except ValueError:
        return False
    return True


def _normalize_link_secret(secret: str, force_dd_prefix: bool) -> str:
    normalized = secret.strip().lower()

    if force_dd_prefix:
        if len(normalized) == 34 and normalized[:2] in {"dd", "ee"} and _is_hex(normalized[2:]):
            normalized = normalized[2:]
        return f"dd{normalized}"

    if len(normalized) == 32 and _is_hex(normalized):
        return f"dd{normalized}"

    return normalized


def build_tg_link(server_ip: str, port: int, secret: str, force_dd_prefix: bool = False) -> str:
    link_secret = _normalize_link_secret(secret, force_dd_prefix=force_dd_prefix)
    return f"tg://proxy?server={server_ip}&port={port}&secret={link_secret}"


def _fetch_ip(url: str) -> str | None:
    request = Request(url, headers={"User-Agent": "TelegramProxyBot/1.0"})
    try:
        with urlopen(request, timeout=5) as response:
            value = response.read().decode("utf-8").strip()
    except Exception:
        return None

    try:
        parsed = ipaddress.ip_address(value)
    except ValueError:
        return None

    if parsed.version != 4:
        return None
    return value


async def resolve_external_ipv4() -> str | None:
    for url in IP_CHECK_URLS:
        value = await asyncio.to_thread(_fetch_ip, url)
        if value:
            return value
    return None


def _proxy_state_text(status: ProxyContainerStatus) -> str:
    if not status.exists:
        return "❌ Не найден"
    if status.running:
        return "✅ Запущен"
    return "⏸ Остановлен"


def _safe_ping_text(value: int | None) -> str:
    if value is None:
        return "-"
    return f"{value} мс"


def _safe_uptime_percent(value: float) -> str:
    if value <= 0:
        return "-"
    return f"{value:.1f}%"


def _status_icon(status: str) -> str:
    if status == "OK":
        return "✅"
    if status == "DEAD":
        return "❌"
    return "⚠️"


def _status_label(status: str) -> str:
    if status == "OK":
        return "Работает"
    if status == "DEAD":
        return "Недоступен"
    return "Подозрительный"


async def safe_edit_message(
    message: Message,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    try:
        await message.edit_text(text, reply_markup=reply_markup)
    except TelegramBadRequest as error:
        lowered = str(error).lower()
        if "message is not modified" in lowered:
            return
        if "there is no text in the message to edit" in lowered:
            await message.answer(text, reply_markup=reply_markup)
            return
        raise


def main_menu_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="🔄 Перезапустить прокси", callback_data="admin:restart")],
        [InlineKeyboardButton(text="🔑 Сменить ключ", callback_data="admin:rotate")],
        [InlineKeyboardButton(text="🔗 Показать ссылку", callback_data="admin:link")],
        [InlineKeyboardButton(text="📊 Статус прокси", callback_data="admin:status")],
        [InlineKeyboardButton(text="🆓 Бесплатные прокси", callback_data="free:menu")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def free_menu_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text="📥 Обновить список", callback_data="free:update")],
        [InlineKeyboardButton(text="⚡ Лучшие", callback_data="free:best")],
        [InlineKeyboardButton(text="🌍 По странам", callback_data="free:countries:0")],
        [InlineKeyboardButton(text="📄 Все", callback_data="free:all:0")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="nav:main")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _proxy_rows_keyboard(
    proxies: list[StoredProxy],
    page: int,
    total: int,
    page_size: int,
    previous_cb: str,
    next_cb: str,
    back_cb: str,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for item in proxies:
        ping = _safe_ping_text(item.measured_ping_ms)
        text = f"{item.country} | {ping} | {item.host}:{item.port}"
        rows.append([InlineKeyboardButton(text=text[:64], callback_data=f"free:pick:{item.proxy_id}")])

    total_pages = max(1, (total + page_size - 1) // page_size)

    nav_row: list[InlineKeyboardButton] = []
    if page > 0:
        nav_row.append(InlineKeyboardButton(text="◀️", callback_data=previous_cb))
    nav_row.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
    if (page + 1) * page_size < total:
        nav_row.append(InlineKeyboardButton(text="▶️", callback_data=next_cb))

    rows.append(nav_row)
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=back_cb)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _country_keyboard(
    items: list[tuple[str, int]],
    page: int,
    page_size: int,
) -> InlineKeyboardMarkup:
    start = page * page_size
    chunk = items[start : start + page_size]
    total = len(items)
    total_pages = max(1, (total + page_size - 1) // page_size)

    rows: list[list[InlineKeyboardButton]] = []
    for country, count in chunk:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{country} ({count})",
                    callback_data=f"free:country:{country}:0",
                )
            ]
        )

    nav_row: list[InlineKeyboardButton] = []
    if page > 0:
        nav_row.append(
            InlineKeyboardButton(text="◀️", callback_data=f"free:countries:{page - 1}")
        )
    nav_row.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
    if (page + 1) * page_size < total:
        nav_row.append(
            InlineKeyboardButton(text="▶️", callback_data=f"free:countries:{page + 1}")
        )

    rows.append(nav_row)
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="free:menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _parse_page(data: str, prefix: str, fallback: int = 0) -> int:
    if not data.startswith(prefix):
        return fallback

    raw = data[len(prefix) :]
    try:
        parsed = int(raw)
    except ValueError:
        return fallback
    return max(parsed, 0)


async def _build_start_text(settings: Settings, docker: DockerController) -> str:
    status = await docker.get_container_status(settings.mtproto_container_name)
    ip = await resolve_external_ipv4()

    return (
        "Личный MTProto прокси\n\n"
        f"Статус: {_proxy_state_text(status)}\n"
        f"Внешний IPv4: {ip or 'не удалось определить'}\n"
        f"Порт: {settings.mtproto_public_port}"
    )


async def _render_main_panel(message: Message, settings: Settings, docker: DockerController) -> None:
    text = await _build_start_text(settings, docker)
    await message.answer(text, reply_markup=main_menu_keyboard())


def _update_secret_runtime(settings: Settings, new_secret: str) -> None:
    set_env_value(settings.env_path, "MTPROTO_SECRET", new_secret)
    os.environ["MTPROTO_SECRET"] = new_secret
    settings.mtproto_secret = new_secret


async def _render_all_page(
    query: CallbackQuery,
    storage: ProxyStorage,
    page: int,
    page_size: int = 8,
) -> None:
    filters = ProxyQuery()
    proxies, total = await storage.get_page(filters, page=page, page_size=page_size)

    if total > 0:
        max_page = max(0, (total - 1) // page_size)
        if page > max_page:
            page = max_page
            proxies, total = await storage.get_page(filters, page=page, page_size=page_size)

    text_lines = [f"📄 Все прокси (всего: {total})"]
    if not proxies:
        text_lines.append("\nСписок пуст. Нажмите «📥 Обновить список».")
        await safe_edit_message(query.message, "\n".join(text_lines), reply_markup=free_menu_keyboard())
        return

    text_lines.append("")
    base = page * page_size
    for index, item in enumerate(proxies, start=1):
        icon = _status_icon(item.status)
        text_lines.append(
            f"{base + index}. {icon} {item.country} | {_safe_ping_text(item.measured_ping_ms)} | {_safe_uptime_percent(item.uptime)}"
        )

    keyboard = _proxy_rows_keyboard(
        proxies=proxies,
        page=page,
        total=total,
        page_size=page_size,
        previous_cb=f"free:all:{max(page - 1, 0)}",
        next_cb=f"free:all:{page + 1}",
        back_cb="free:menu",
    )
    await safe_edit_message(query.message, "\n".join(text_lines), reply_markup=keyboard)


async def _render_country_page(
    query: CallbackQuery,
    storage: ProxyStorage,
    country: str,
    page: int,
    page_size: int = 8,
) -> None:
    filters = ProxyQuery(country=country, alive_only=True)
    proxies, total = await storage.get_page(filters, page=page, page_size=page_size)

    if total > 0:
        max_page = max(0, (total - 1) // page_size)
        if page > max_page:
            page = max_page
            proxies, total = await storage.get_page(filters, page=page, page_size=page_size)

    text_lines = [f"🌍 Страна: {country} (живых: {total})"]
    if not proxies:
        text_lines.append("\nНет доступных прокси для этой страны.")
        await safe_edit_message(
            query.message,
            "\n".join(text_lines),
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="⬅️ К странам", callback_data="free:countries:0")]]
            ),
        )
        return

    text_lines.append("")
    base = page * page_size
    for index, item in enumerate(proxies, start=1):
        icon = _status_icon(item.status)
        text_lines.append(
            f"{base + index}. {icon} {_safe_ping_text(item.measured_ping_ms)} | {_safe_uptime_percent(item.uptime)}"
        )

    keyboard = _proxy_rows_keyboard(
        proxies=proxies,
        page=page,
        total=total,
        page_size=page_size,
        previous_cb=f"free:country:{country}:{max(page - 1, 0)}",
        next_cb=f"free:country:{country}:{page + 1}",
        back_cb="free:countries:0",
    )
    await safe_edit_message(query.message, "\n".join(text_lines), reply_markup=keyboard)


def create_router(
    settings: Settings,
    docker: DockerController,
    storage: ProxyStorage,
) -> Router:
    router = Router()

    @router.message(CommandStart())
    async def on_start(message: Message) -> None:
        await _render_main_panel(message, settings, docker)

    @router.callback_query(F.data == "nav:main")
    async def on_main_menu(query: CallbackQuery) -> None:
        await query.answer()
        text = await _build_start_text(settings, docker)
        await safe_edit_message(query.message, text, reply_markup=main_menu_keyboard())

    @router.callback_query(F.data == "admin:restart")
    async def on_restart_proxy(query: CallbackQuery) -> None:
        await query.answer("Перезапускаю...")
        ok = await docker.restart_container(settings.mtproto_container_name)

        if ok:
            await query.message.answer("✅ Прокси успешно перезапущен")
        else:
            await query.message.answer("❌ Не удалось перезапустить прокси")

    @router.callback_query(F.data == "admin:status")
    async def on_status(query: CallbackQuery) -> None:
        await query.answer()
        status = await docker.get_container_status(settings.mtproto_container_name)

        text = (
            "📊 Статус MTProto прокси\n\n"
            f"Состояние: {_proxy_state_text(status)}\n"
            f"Аптайм: {format_uptime(status.uptime_seconds)}\n"
            f"Перезапуски: {status.restart_count}"
        )
        await query.message.answer(text)

    @router.callback_query(F.data == "admin:link")
    async def on_show_link(query: CallbackQuery) -> None:
        await query.answer()
        ip = await resolve_external_ipv4()
        if ip is None:
            await query.message.answer("❌ Не удалось определить внешний IPv4")
            return

        link = build_tg_link(ip, settings.mtproto_public_port, settings.mtproto_secret, force_dd_prefix=True)
        text = (
            "🔗 Ссылка для подключения:\n"
            f"{link}\n\n"
            "Не передавайте эту ссылку посторонним."
        )
        await query.message.answer(text)

    @router.callback_query(F.data == "admin:rotate")
    async def on_rotate_secret(query: CallbackQuery) -> None:
        await query.answer()
        status_message = await query.message.answer("⏳ Обновляю ключ и перезапускаю прокси...")

        old_secret = settings.mtproto_secret
        new_secret = secrets.token_hex(16)

        try:
            _update_secret_runtime(settings, new_secret)
        except Exception:
            await safe_edit_message(status_message, "❌ Не удалось обновить MTPROTO_SECRET в .env")
            return

        await docker.stop_container(settings.mtproto_container_name)
        await docker.remove_container(settings.mtproto_container_name)

        up_ok = await docker.compose_up_service(settings.mtproto_service_name)
        if not up_ok:
            try:
                _update_secret_runtime(settings, old_secret)
                await docker.compose_up_service(settings.mtproto_service_name)
            except Exception:
                pass

            await safe_edit_message(
                status_message,
                "❌ Ошибка при запуске контейнера после смены ключа. Выполнен откат к старому ключу.",
            )
            return

        ip = await resolve_external_ipv4()
        if ip is None:
            await safe_edit_message(
                status_message,
                "✅ Ключ обновлён, но внешний IPv4 определить не удалось. Проверьте его и запросите ссылку заново.",
            )
            return

        link = build_tg_link(ip, settings.mtproto_public_port, settings.mtproto_secret, force_dd_prefix=True)
        await safe_edit_message(
            status_message,
            "✅ Ключ прокси обновлён.\n\n"
            f"Новая ссылка:\n{link}\n\n"
            "⚠️ Старая ссылка недействительна",
        )

    @router.callback_query(F.data == "free:menu")
    async def on_free_menu(query: CallbackQuery) -> None:
        await query.answer()
        await safe_edit_message(
            query.message,
            "🆓 Бесплатные MTProto прокси\n\nВыберите действие:",
            reply_markup=free_menu_keyboard(),
        )

    @router.callback_query(F.data == "free:update")
    async def on_free_update(query: CallbackQuery) -> None:
        await query.answer("Обновляю...")
        await safe_edit_message(query.message, "📥 Загружаю список прокси...")

        try:
            candidates = await fetch_candidates(settings.free_proxy_source_url)
        except Exception:
            await safe_edit_message(
                query.message,
                "❌ Не удалось загрузить список бесплатных прокси",
                reply_markup=free_menu_keyboard(),
            )
            return

        if not candidates:
            await safe_edit_message(
                query.message,
                "❌ Источник вернул пустой список",
                reply_markup=free_menu_keyboard(),
            )
            return

        stored_count = await storage.upsert_candidates(candidates)
        check_targets = await storage.get_check_targets()

        if not check_targets:
            await safe_edit_message(
                query.message,
                "⚠️ В базе нет прокси для проверки",
                reply_markup=free_menu_keyboard(),
            )
            return

        await safe_edit_message(
            query.message,
            f"✅ Загружено и сохранено: {stored_count}\n⚡ Проверяю доступность: 0/{len(check_targets)}",
        )

        last_edit = 0.0

        async def progress(done: int, total: int) -> None:
            nonlocal last_edit
            now = time.monotonic()
            if done < total and done % 10 != 0 and now - last_edit < 1.0:
                return
            last_edit = now
            await safe_edit_message(
                query.message,
                f"✅ Загружено и сохранено: {stored_count}\n⚡ Проверяю доступность: {done}/{total}",
            )

        results = await check_targets(
            check_targets,
            timeout=3.0,
            concurrency=200,
            progress_callback=progress,
        )
        await storage.apply_check_results(results)

        ok_count = sum(1 for item in results if item.status == "OK")
        suspicious_count = sum(1 for item in results if item.status == "SUSPICIOUS")
        dead_count = sum(1 for item in results if item.status == "DEAD")

        await safe_edit_message(
            query.message,
            "✅ Обновление завершено\n\n"
            f"Работают: {ok_count}\n"
            f"Подозрительные: {suspicious_count}\n"
            f"Недоступные: {dead_count}",
            reply_markup=free_menu_keyboard(),
        )

    @router.callback_query(F.data == "free:best")
    async def on_free_best(query: CallbackQuery) -> None:
        await query.answer()
        items = await storage.get_best(limit=10)

        if not items:
            await safe_edit_message(
                query.message,
                "⚠️ Нет проверенных прокси. Сначала нажмите «📥 Обновить список».",
                reply_markup=free_menu_keyboard(),
            )
            return

        lines = ["⚡ Лучшие бесплатные прокси", ""]
        rows: list[list[InlineKeyboardButton]] = []

        for index, item in enumerate(items, start=1):
            lines.append(
                f"{index}. {item.country} | {_safe_ping_text(item.measured_ping_ms)} | {_safe_uptime_percent(item.uptime)}"
            )
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"{index}. {item.country} {_safe_ping_text(item.measured_ping_ms)}",
                        callback_data=f"free:pick:{item.proxy_id}",
                    )
                ]
            )

        rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="free:menu")])
        keyboard = InlineKeyboardMarkup(inline_keyboard=rows)
        await safe_edit_message(query.message, "\n".join(lines), reply_markup=keyboard)

    @router.callback_query(F.data.startswith("free:countries:"))
    async def on_free_countries(query: CallbackQuery) -> None:
        await query.answer()
        page = _parse_page(query.data, "free:countries:", fallback=0)

        items = await storage.get_country_counts()
        if not items:
            await safe_edit_message(
                query.message,
                "⚠️ Список стран пуст. Сначала нажмите «📥 Обновить список».",
                reply_markup=free_menu_keyboard(),
            )
            return

        page_size = 12
        max_page = max(0, (len(items) - 1) // page_size)
        page = min(page, max_page)

        text = f"🌍 По странам\n\nВыберите страну (страница {page + 1}/{max_page + 1})"
        await safe_edit_message(
            query.message,
            text,
            reply_markup=_country_keyboard(items, page=page, page_size=page_size),
        )

    @router.callback_query(F.data.startswith("free:country:"))
    async def on_free_country_page(query: CallbackQuery) -> None:
        await query.answer()

        parts = query.data.split(":")
        if len(parts) != 4:
            await query.message.answer("❌ Некорректный запрос")
            return

        _, _, country, raw_page = parts
        try:
            page = max(int(raw_page), 0)
        except ValueError:
            page = 0

        await _render_country_page(query, storage, country=country, page=page)

    @router.callback_query(F.data.startswith("free:all:"))
    async def on_free_all_page(query: CallbackQuery) -> None:
        await query.answer()
        page = _parse_page(query.data, "free:all:", fallback=0)
        await _render_all_page(query, storage, page=page)

    @router.callback_query(F.data.startswith("free:pick:"))
    async def on_pick_proxy(query: CallbackQuery) -> None:
        await query.answer()
        raw_id = query.data.split(":")[-1]

        try:
            proxy_id = int(raw_id)
        except ValueError:
            await query.message.answer("❌ Некорректный идентификатор прокси")
            return

        item = await storage.get_proxy(proxy_id)
        if item is None:
            await query.message.answer("❌ Прокси не найден")
            return

        link = build_tg_link(item.host, item.port, item.secret)
        text = (
            "🔗 Ссылка на прокси:\n"
            f"{link}\n\n"
            f"Страна: {item.country}\n"
            f"Измеренный пинг: {_safe_ping_text(item.measured_ping_ms)}\n"
            f"Статус: {_status_label(item.status)}\n\n"
            "⚠️ Бесплатные прокси нестабильны"
        )

        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="⬅️ К меню бесплатных", callback_data="free:menu")]]
        )
        await query.message.answer(text, reply_markup=keyboard)

    @router.callback_query(F.data == "noop")
    async def on_noop(query: CallbackQuery) -> None:
        await query.answer()

    return router
