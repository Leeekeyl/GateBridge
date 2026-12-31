import asyncio
import importlib.util
import json
import logging
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch


BOT = Path(__file__).resolve().parents[1] / "gate_bot.py"
OWNER = 1
GUEST = 2


def update_for(uid):
    user = SimpleNamespace(id=uid, username=None, first_name="Guest")
    return SimpleNamespace(effective_user=user, message=None)


class BotTestCase(unittest.IsolatedAsyncioTestCase):
    language = None

    def setUp(self):
        # The live module initializes its storage next to __file__ on import.
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        script = folder / BOT.name
        shutil.copyfile(BOT, script)
        config = {"owner_id": OWNER, "bot_token": "offline", "miniapp": False}
        if self.language:
            config["language"] = self.language
        (folder / "config.json").write_text(json.dumps(config), encoding="utf-8")
        self.enterContext(patch("logging.handlers.RotatingFileHandler", return_value=logging.NullHandler()))
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("Unexpected subprocess")))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("Unexpected network")))
        spec = importlib.util.spec_from_file_location("test_gate_bot", script)
        self.bot = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.bot)
        self.message = SimpleNamespace(chat_id=GUEST, message_id=123)
        self.bot._last_bot_reply[GUEST] = self.message.message_id
        self.bot.reply_clean = AsyncMock(return_value=self.message)
        self.bot._edit_open_card = AsyncMock(return_value=self.message)
        self.bot.device_worker = AsyncMock(return_value="Simulated device response")
        self.bot._audit = AsyncMock()
        self.bot._last_successful_open_ts["ts"] = float("-inf")
        self.context = SimpleNamespace(args=[str(GUEST)], bot=Mock())

    async def asyncTearDown(self):
        # A successful command persists its log in a worker thread. Wait for
        # the bot's background tasks before removing this test's directory.
        await asyncio.gather(*self.bot._cleanup_tasks)

    async def request_open(self, uid=GUEST):
        await self.bot.handle_open_button(update_for(uid), self.context)


class AccessTests(BotTestCase):
    def test_russian_is_the_default(self):
        self.assertEqual(self.bot.LANGUAGE, "ru")
        self.assertEqual(self.bot.STATUS_BUTTON_TEXT, "📊 Статус")
        self.assertEqual(self.bot._config_language({"language": "unknown"}), "ru")

    async def test_owner_can_open_without_subscription(self):
        await self.request_open(OWNER)
        self.bot.device_worker.assert_awaited_once_with(self.bot.open_gate, "Guest", OWNER)

    async def test_unknown_guest_with_free_subscription_is_denied(self):
        self.bot.subs["users"][str(GUEST)] = {"free": True}
        await self.request_open()
        self.bot.device_worker.assert_not_awaited()

    async def test_block_overrides_membership_and_free_access(self):
        self.bot.allowed_users.add(GUEST)
        self.bot.blocked_users.add(GUEST)
        self.bot.subs["users"][str(GUEST)] = {"free": True}
        await self.request_open()
        self.bot.device_worker.assert_not_awaited()

    async def test_guest_cannot_authorize_themselves(self):
        await self.bot.adduser(update_for(GUEST), self.context)
        self.assertNotIn(GUEST, self.bot.allowed_users)

    async def test_grant_then_revoke_free_access(self):
        await self.bot.adduser(update_for(OWNER), self.context)
        await self.request_open()
        self.bot.device_worker.assert_not_awaited()
        self.bot.subs["users"][str(GUEST)] = {"free": True}
        await self.request_open()
        self.bot.device_worker.assert_awaited_once_with(self.bot.open_gate, "Guest", GUEST)
        await self.bot.removeuser(update_for(OWNER), self.context)
        await self.request_open()
        self.bot.device_worker.assert_awaited_once()

    async def test_subscription_dates(self):
        self.bot.allowed_users.add(GUEST)
        now = datetime.now()
        for until in [None, "not-a-date", (now - timedelta(days=1)).isoformat(), now.isoformat()]:
            with self.subTest(until=until):
                self.bot.subs["users"][str(GUEST)] = {"until": until}
                await self.request_open()
                self.bot.device_worker.assert_not_awaited()
        self.bot.subs["users"][str(GUEST)] = {"until": (now + timedelta(days=1)).isoformat()}
        await self.request_open()
        self.bot.device_worker.assert_awaited_once_with(self.bot.open_gate, "Guest", GUEST)

    async def test_revoked_while_waiting_for_device(self):
        self.bot.allowed_users.add(GUEST)
        self.bot.subs["users"][str(GUEST)] = {"free": True}
        waiting = asyncio.Event()

        async def progress(*args, **kwargs):
            waiting.set()
            return self.message

        self.bot.reply_clean.side_effect = progress
        async with self.bot.gate_lock:
            request = asyncio.create_task(self.request_open())
            await asyncio.wait_for(waiting.wait(), timeout=3)
            self.assertEqual(self.bot._open_attempt["uid"], GUEST)
            self.bot.allowed_users.remove(GUEST)
        await asyncio.wait_for(request, timeout=3)
        self.bot.device_worker.assert_not_awaited()
        self.assertIn("недоступен", self.bot._edit_open_card.await_args.args[2])
        self.assertIsNone(self.bot._open_attempt["uid"])

    async def test_broken_subscription_storage_still_enforces_user_list(self):
        for path in [self.bot.SUBS_FILE, self.bot.SUBS_BACKUP_FILE]:
            Path(path).write_text("broken", encoding="utf-8")
        with self.assertLogs("gate-bot", level="ERROR"):
            self.bot.subs = self.bot.load_subs()
        self.assertTrue(self.bot._subs_broken["v"])
        await self.request_open()
        self.bot.device_worker.assert_not_awaited()
        self.bot.allowed_users.add(GUEST)
        self.bot.blocked_users.add(GUEST)
        await self.request_open()
        self.bot.device_worker.assert_not_awaited()
        # Current recovery policy suspends subscription enforcement for members.
        self.bot.blocked_users.clear()
        await self.request_open()
        self.bot.device_worker.assert_awaited_once_with(self.bot.open_gate, "Guest", GUEST)


class EnglishUITests(BotTestCase):
    language = "en"

    def test_keyboards(self):
        bot = self.bot
        self.assertEqual(bot.LANGUAGE, "en")
        self.assertEqual(bot.main_keyboard(GUEST).keyboard[0][0].text, "🚪 Open PalGate")
        self.assertEqual(bot.main_keyboard(OWNER).keyboard[-1][0].text, "⚙️ Admin panel")
        buttons = {b.callback_data: b.text for row in bot.admin_menu_keyboard().inline_keyboard for b in row}
        self.assertEqual(buttons["adm:users"], "👥 Users")
        self.assertEqual(buttons["sub:menu"], "💳 Subscriptions")
        self.assertNotRegex(" ".join(buttons.values()), "[А-Яа-яЁё]")

    async def test_owner_and_guest_screens(self):
        bot = self.bot
        owner = bot._native_chat_text(await bot.build_status_text(OWNER))
        guest = bot._native_chat_text(await bot.build_status_text(GUEST))
        self.assertIn("Device connection", owner)
        self.assertNotIn("Device connection", guest)
        self.assertIn("Gate position is unknown", guest)
        screens = [owner, guest, bot.admin_header(), bot.build_diagnostics_text(OWNER),
                   bot._native_chat_text(bot._home_text(OWNER)),
                   bot._native_chat_text(bot._home_text(GUEST)), bot.stats_content("t", "s")[0]]
        for text in screens:
            self.assertNotRegex(text, "[А-Яа-яЁё]")

    async def test_access_decisions_in_english(self):
        bot = self.bot
        await self.request_open()
        self.assertIn("Access denied", bot.reply_clean.await_args.args[2])
        bot.device_worker.assert_not_awaited()
        await bot.adduser(update_for(OWNER), self.context)
        self.context.args = [str(GUEST), "free"]
        with patch.object(bot, "notify_sub_change", AsyncMock()):
            await bot.sub_cmd(update_for(OWNER), self.context)
        self.context.job_queue = Mock()
        bot.POST_TAP_CHECK_DELAY = 0
        bot.device_worker.side_effect = [bot.success_text("Guest"), None]
        bot.notify_owner_gate_opened = AsyncMock()
        bot._owner_open_shot = AsyncMock()
        await self.request_open()
        expected = [call(bot.open_gate, "Guest", GUEST), call(bot.post_tap_health)]
        self.assertEqual(bot.device_worker.await_args_list, expected)
        self.assertIn("Open command sent", bot._edit_open_card.await_args.args[2])
        self.context.args = [str(GUEST)]
        await bot.removeuser(update_for(OWNER), self.context)
        await self.request_open()
        self.assertIn("Access denied", bot.reply_clean.await_args.args[2])
        self.assertEqual(bot.device_worker.await_args_list, expected)

    def test_setup_preserves_selected_language_and_device(self):
        settings = {"language": "en", "owner_id": OWNER, "miniapp": False}
        with patch("builtins.input", side_effect=["offline", ""]), patch("builtins.print"):
            self.bot._prompt_first_run_config(settings)
        self.assertEqual(self.bot.load_config(), dict(settings, bot_token="offline"))

    async def test_miniapp_denials_in_english(self):
        # Unpack the real bundle without starting its HTTP server or tunnel.
        with patch.dict("sys.modules"):
            panel = self.bot._bootstrap_miniapp()
        bridge = panel.MiniApp(self.bot, Mock())
        with self.assertRaises(panel.APIError) as missing:
            await bridge.dispatch("/api/open", {})
        self.assertEqual(missing.exception.status, 401)
        self.assertIn("Open the app", missing.exception.message)

        with patch.object(panel, "validate_init_data", return_value={"id": GUEST}):
            with self.assertRaises(panel.APIError) as denied:
                await bridge.dispatch("/api/open", {"request_id": "a" * 32})
            self.assertEqual(denied.exception.status, 403)
            self.assertIn("Access denied", denied.exception.message)
        self.assertFalse(bridge.operations)
