from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot, Dispatcher
from aiogram.types import CallbackQuery, Message, TelegramObject

from app.config import Settings
from app.docker_utils import DockerController
from app.free_proxies.storage import ProxyStorage
from app.proxy_admin import create_router


class AdminOnlyMiddleware(BaseMiddleware):
    def __init__(self, admin_ids: set[int]) -> None:
        super().__init__()
        self.admin_ids = admin_ids

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = getattr(event, "from_user", None)
        if user is None:
            return await handler(event, data)

        if user.id in self.admin_ids:
            return await handler(event, data)

        if isinstance(event, Message):
            await event.answer("⛔ Доступ запрещён")
            return None

        if isinstance(event, CallbackQuery):
            await event.answer("⛔ Доступ запрещён", show_alert=True)
            if event.message:
                await event.message.answer("⛔ Доступ запрещён")
            return None

        return None


async def run() -> None:
    settings = Settings.load()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    storage = ProxyStorage(settings.db_path)
    await storage.init()

    docker = DockerController(settings.compose_file, docker_bin=settings.docker_bin)

    bot = Bot(token=settings.bot_token)
    dispatcher = Dispatcher()

    admin_middleware = AdminOnlyMiddleware(settings.admin_ids)
    dispatcher.message.middleware(admin_middleware)
    dispatcher.callback_query.middleware(admin_middleware)

    dispatcher.include_router(create_router(settings, docker, storage))

    await dispatcher.start_polling(bot, allowed_updates=dispatcher.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(run())
