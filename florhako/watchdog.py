"""Сторож long polling.

Бывает, что после обрыва сети aiogram «висит»: процесс жив, но апдейты не забираются.
Раз в interval секунд спрашиваем Telegram getWebhookInfo:
- если апдейты лежат в очереди две проверки подряд — polling завис;
- если Telegram не отвечает три раза подряд — связи нет.
В обоих случаях отменяем задачу polling, а супервизор её перезапускает.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

log = logging.getLogger(__name__)


class PollingWatchdog:
    def __init__(self, bot: Any, *, stuck_checks: int = 2, max_failures: int = 3, timeout: float = 20):
        self.bot = bot
        self.stuck_checks = stuck_checks
        self.max_failures = max_failures
        self.timeout = timeout
        self.stuck = 0
        self.failures = 0

    async def healthy(self) -> bool:
        """Одна проверка. False — polling пора перезапускать."""
        try:
            info = await asyncio.wait_for(self.bot.get_webhook_info(), self.timeout)
        except Exception as e:
            self.failures += 1
            log.warning("Watchdog: Telegram не отвечает (%s), %s/%s", e, self.failures, self.max_failures)
            return self.failures < self.max_failures
        self.failures = 0
        pending = info.pending_update_count or 0
        self.stuck = self.stuck + 1 if pending > 0 else 0
        if self.stuck >= self.stuck_checks:
            log.error("Watchdog: %s апдейтов не забираются", pending)
            return False
        return True

    async def guard(self, task: asyncio.Task, interval: float = 30) -> None:
        """Следить за задачей polling, пока она жива; при проблеме — отменить её."""
        while not task.done():
            await asyncio.sleep(interval)
            if task.done():
                return
            if not await self.healthy():
                task.cancel()
                return
