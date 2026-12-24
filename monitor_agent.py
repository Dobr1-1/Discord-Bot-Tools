"""Optional companion agent for discord.py bots.

Usage in your bot's main file:
    from monitor_agent import attach_monitor
    attach_monitor(bot)

Set BOTTOOLS_SECRET and BOTTOOLS_PORT in your hosting panel.
Expose the selected port over HTTPS, then add https://your-domain/health
and the same secret inside Discord Bot Tools.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path


class BotToolsMonitor:
    def __init__(self, bot, port: int | None = None, secret: str | None = None, stats_file: str = "bottools_stats.json"):
        self.bot = bot
        self.port = int(port or os.getenv("BOTTOOLS_PORT") or os.getenv("PORT") or os.getenv("SERVER_PORT") or 8080)
        self.secret = secret or os.getenv("BOTTOOLS_SECRET", "")
        self.stats_path = Path(stats_file)
        self.calls = 0
        self._runner = None
        self._started = False
        self._last_interaction = ""
        self._load_stats()

    def _load_stats(self):
        try:
            data = json.loads(self.stats_path.read_text(encoding="utf-8"))
            self.calls = max(0, int(data.get("commands_called", 0)))
        except Exception:
            self.calls = 0

    def _save_stats(self):
        try:
            tmp = self.stats_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"commands_called": self.calls}, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.stats_path)
        except Exception:
            pass

    def _count_call(self, *_args, **_kwargs):
        # discord.py's on_command fires only when a prefix command is invoked.
        self.calls += 1
        self._save_stats()

    def _count_interaction(self, interaction):
        # Count application-command invocations, not buttons, selects or modals.
        interaction_type = getattr(interaction, "type", None)
        if getattr(interaction_type, "value", None) == 2:
            self.calls += 1
            self._save_stats()

    def _active_commands(self) -> int:
        count = 0
        try:
            count += sum(1 for _ in self.bot.tree.walk_commands())
        except Exception:
            try:
                count += len(self.bot.tree.get_commands())
            except Exception:
                pass
        try:
            count += sum(1 for _ in self.bot.walk_commands())
        except Exception:
            pass
        return count

    async def _health(self, request):
        from aiohttp import web
        auth = request.headers.get("Authorization", "")
        if not self.secret or auth != f"Bearer {self.secret}":
            raise web.HTTPUnauthorized()
        user = getattr(self.bot, "user", None)
        payload = {
            "online": bool(self.bot.is_ready()),
            "bot_name": getattr(user, "name", "Discord bot"),
            "bot_id": str(getattr(user, "id", "")),
            "guild_count": len(getattr(self.bot, "guilds", [])),
            "active_commands": self._active_commands(),
            "commands_called": self.calls,
            "checked_at": int(time.time()),
        }
        return web.json_response(payload, headers={"Cache-Control": "no-store"})

    async def _start_server(self):
        from aiohttp import web
        app = web.Application()
        app.router.add_get("/health", self._health)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "0.0.0.0", self.port)
        await site.start()
        self._started = True

    async def _on_ready(self):
        if not self._started:
            try:
                await self._start_server()
            except OSError as exc:
                print(f"[BotTools] Monitor endpoint could not start: {exc}")

    def attach(self):
        if not self.secret:
            print("[BotTools] Set BOTTOOLS_SECRET; monitor endpoint will not expose data without it.")
        self.bot.add_listener(self._on_ready, "on_ready")
        self.bot.add_listener(self._count_call, "on_command")
        self.bot.add_listener(self._count_interaction, "on_interaction")
        return self


def attach_monitor(bot, port: int | None = None, secret: str | None = None, stats_file: str = "bottools_stats.json"):
    """Attach monitoring without replacing the bot's existing event handlers."""
    return BotToolsMonitor(bot, port=port, secret=secret, stats_file=stats_file).attach()
