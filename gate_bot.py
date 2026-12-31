# -*- coding: utf-8 -*-
"""
GateBridge — Telegram-бот для управления воротами через PalGate.

Запуск:  python gate_bot.py
Демо:    python gate_bot.py --demo
English: python gate_bot.py --demo --lang en
Остановка: Ctrl+C в этом же окне (штатно и надёжно).

Кнопки "Открыть" и "Статус" находятся в самом Telegram, внизу у поля ввода
(после команды /start). Отдельного окна на компьютере не открывается —
только этот терминал, в нём же видно лог.
"""

import asyncio
import base64
import zlib
from collections import OrderedDict
from collections.abc import Callable
from enum import Enum
import ast
import difflib
import hashlib
import html
import io
import math
import json
import logging
import logging.handlers
import os
import random
import re
import secrets
import shutil
import subprocess
import sys
import time
import threading
import weakref
import xml.etree.ElementTree as ET
import zipfile
from urllib.parse import quote, unquote
from datetime import datetime, timedelta


class GatePermission(Enum):
    DENIED = "denied"
    SUBSCRIPTION_REQUIRED = "subscription_required"
    GRANTED = "granted"


def gate_permission(uid: int, allowed: set[int], blocked: set[int],
                    has_subscription: Callable[[int], bool]) -> GatePermission:
    if uid in blocked or uid not in allowed:
        return GatePermission.DENIED
    if not has_subscription(uid):
        return GatePermission.SUBSCRIPTION_REQUIRED
    return GatePermission.GRANTED


_DEMO_TEXT = {
    "ru": {
        "intro": "GateBridge • Демо. Telegram, ADB и реальные ворота отключены.",
        "menu": ("1 — выдать доступ   2 — открыть   3 — отозвать доступ\n"
                 "4 — убрать бесплатный доступ   5 — заблокировать   0 — выход"),
        "prompt": "Выберите действие (0–5) > ",
        "invalid": "Введите число от 0 до 5.",
        "grant": "Владелец добавил гостя и выдал бесплатный доступ.",
        "request": "Гость нажал «Открыть».",
        "open": "Симулятор открыл ворота.",
        "subscription": "Отказ. Нужна активная подписка или бесплатный доступ.",
        "blocked": "Отказ. Гость заблокирован.",
        "denied": "Отказ. Гостя нет в списке разрешённых.",
        "revoke": "Владелец отозвал доступ.",
        "remove_free": "Бесплатный доступ отключён.",
        "block": "Владелец заблокировал гостя.",
    },
    "en": {
        "intro": "GateBridge demo. Telegram, ADB and the physical gate are disconnected.",
        "menu": ("1 - Grant access   2 - Open gate   3 - Revoke access\n"
                 "4 - Remove free access   5 - Block guest   0 - Exit"),
        "prompt": "Choose an action (0-5) > ",
        "invalid": "Enter a number from 0 to 5.",
        "grant": "The owner added the guest and granted free access.",
        "request": "The guest pressed Open.",
        "open": "The simulator opened the gate.",
        "subscription": "Access denied. An active subscription or free access is required.",
        "blocked": "Access denied. The guest is blocked.",
        "denied": "Access denied. The guest is not on the access list.",
        "revoke": "The owner revoked access.",
        "remove_free": "Free access is off.",
        "block": "The owner blocked the guest.",
    },
}


def _demo_commands(messages: dict[str, str]):
    print(messages["menu"])
    while True:
        try:
            choice = input(messages["prompt"]).strip()
        except (EOFError, KeyboardInterrupt):
            return
        if choice == "0":
            return
        if choice not in {"1", "2", "3", "4", "5"}:
            print(messages["invalid"])
            continue
        yield choice


def run_demo(interactive: bool, lang: str = "ru") -> None:
    """Вымышленные данные живут только до завершения процесса."""
    guest = 2
    allowed, blocked, free_users = set(), set(), set()
    messages = _DEMO_TEXT[lang]
    print(messages["intro"])
    commands = _demo_commands(messages) if interactive else ("1", "2", "3", "2")
    for command in commands:
        if command == "1":
            blocked.discard(guest)
            allowed.add(guest)
            free_users.add(guest)
            print(messages["grant"])
        elif command == "2":
            print(messages["request"])
            decision = gate_permission(guest, allowed, blocked, free_users.__contains__)
            if decision is GatePermission.GRANTED:
                print(messages["open"])
            elif decision is GatePermission.SUBSCRIPTION_REQUIRED:
                print(messages["subscription"])
            elif guest in blocked:
                print(messages["blocked"])
            else:
                print(messages["denied"])
        elif command == "3":
            allowed.discard(guest)
            print(messages["revoke"])
        elif command == "4":
            free_users.discard(guest)
            print(messages["remove_free"])
        elif command == "5":
            blocked.add(guest)
            print(messages["block"])


# Exit before importing Telegram, reading config, starting tunnels or touching ADB.
if __name__ == "__main__" and sys.argv[1:]:
    import argparse

    parser = argparse.ArgumentParser(description="GateBridge", allow_abbrev=False)
    parser.add_argument("--demo", action="store_true", help="автономный пример / run offline demo")
    parser.add_argument("--interactive", action="store_true", help="выбирать действия / choose demo actions")
    parser.add_argument("--lang", choices=tuple(_DEMO_TEXT), default="ru",
                        help="язык демо / demo language (default: ru)")
    options = parser.parse_args()
    if not options.demo:
        parser.error("укажите --demo для запуска демо / use --demo to run the offline demo")
    run_demo(options.interactive, options.lang)
    sys.exit(0)


from telegram import (
    Update, ReplyKeyboardMarkup, KeyboardButton, InputMediaPhoto,
    InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo, ReplyKeyboardRemove,
)
from telegram import BotCommand
from telegram.constants import ParseMode
from telegram.ext import (
    ApplicationBuilder, CommandHandler, MessageHandler, CallbackQueryHandler,
    ContextTypes, TypeHandler, BaseUpdateProcessor, filters,
)

try:
    import qrcode  # pip install qrcode[pil] — картинка QR для экрана оплаты
except Exception:
    # библиотеки нет — один раз пробуем доустановить тем же Python, которым запущен бот
    qrcode = None
    try:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "qrcode[pil]"],
                       timeout=180, check=False)
        import qrcode  # type: ignore
    except Exception:  # без библиотеки бот работает, просто без картинки (останется кнопка-ссылка)
        qrcode = None

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    Image = ImageDraw = ImageFont = None

# ============================================================
# НАСТРОЙКИ
# ============================================================


def _app_dir() -> str:
    """Папка, где реально лежат config.json/allowed_users.json/bot.log.

    Если скрипт собран через PyInstaller (--onefile) в .exe, __file__ смотрит
    во временную папку распаковки (sys._MEIPASS), а не туда, где лежит сам
    .exe — из-за этого при каждом запуске "терялись" бы конфиг и лог.
    Поэтому при frozen-запуске берём папку рядом с самим .exe."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


APP_DIR = _app_dir()
CONFIG_FILE = os.path.join(APP_DIR, "config.json")

# ---------- обновление кода из Telegram: защита от «кирпича» ----------
_SELF_PATH = os.path.abspath(__file__)
_CODE_BAK = _SELF_PATH + ".bak"                                  # прошлая версия кода
_CODE_BAK_DIR = os.path.join(APP_DIR, "code_backups")            # архив последних версий
_UPDATE_MARK = os.path.join(APP_DIR, "update_pending.json")      # есть, пока новая версия не стартовала успешно
_UPDATE_NOTICE = os.path.join(APP_DIR, "update_notice.txt")      # что сообщить владельцу после старта
UPDATE_MAX_STARTS = 3   # новая версия не дожила до успешного старта за столько запусков — откат


def _update_guard() -> None:
    """Если после обновления кода новая версия падает ещё до подключения к Telegram,
    run_bot_loop.bat будет перезапускать её бесконечно, и достучаться до бота будет нельзя.
    Поэтому каждый запуск до успешного старта считается в update_pending.json, а на
    третьем подряд вместо новой версии возвращается прошлая (gate_bot.py.bak)."""
    if getattr(sys, "frozen", False) or not os.path.exists(_UPDATE_MARK):
        return
    try:
        with open(_UPDATE_MARK, "r", encoding="utf-8") as f:
            mark = json.load(f)
    except Exception:
        mark = {}
    mark["starts"] = int(mark.get("starts", 0)) + 1
    if mark["starts"] >= UPDATE_MAX_STARTS and os.path.exists(_CODE_BAK):
        try:
            tmp = _SELF_PATH + ".rollback.tmp"
            shutil.copyfile(_CODE_BAK, tmp)
            os.replace(tmp, _SELF_PATH)
            os.remove(_UPDATE_MARK)
            with open(_UPDATE_NOTICE, "w", encoding="utf-8") as f:
                f.write("rollback")
            print("!!! Новая версия кода не запускается — вернул прошлую. Перезапуск...")
        except Exception as e:
            print(f"!!! Откат кода не удался: {e}")
        sys.exit(1)   # цикл run_bot_loop.bat поднимет уже прошлую версию
    try:
        with open(_UPDATE_MARK, "w", encoding="utf-8") as f:
            json.dump(mark, f)
    except Exception:
        pass


_update_guard()

# Mini App is shipped inside this file: compatible with Telegram code updates.
_MINIAPP_PAYLOAD = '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'
_MINIAPP_PAYLOAD_SHA = 'b464e1a6ea3abe7a85d3fdede03e6156fea5da649d58d5a87d1a4c8603ea7ac7'
_miniapp_boot_error = ""

def _bootstrap_miniapp():
    import importlib.util
    from pathlib import Path
    raw = zlib.decompress(base64.b64decode(_MINIAPP_PAYLOAD))
    if hashlib.sha256(raw).hexdigest() != _MINIAPP_PAYLOAD_SHA:
        raise RuntimeError("Нарушена целостность встроенного Mini App")
    contents = json.loads(raw)
    expected = {"miniapp_server.py", "miniapp/index.html", "miniapp/app.css", "miniapp/app.js"}
    if set(contents) != expected or not all(isinstance(v, str) for v in contents.values()):
        raise RuntimeError("Неверный состав встроенного Mini App")
    directory = Path(APP_DIR) / ".miniapp_bundle" / _MINIAPP_PAYLOAD_SHA[:16]
    for name, content in contents.items():
        target = directory / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.is_file() or target.read_text(encoding="utf-8") != content:
            temp = target.with_suffix(target.suffix + ".tmp")
            temp.write_text(content, encoding="utf-8")
            os.replace(temp, target)
    try:   # старые распакованные версии Mini App больше не нужны — не копим их на диске
        for old in directory.parent.iterdir():
            if old.is_dir() and old.name != directory.name:
                shutil.rmtree(old, ignore_errors=True)
    except Exception:
        pass
    spec = importlib.util.spec_from_file_location("palgate_miniapp_runtime", directory / "miniapp_server.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    module.AUTO_TUNNEL = True
    return module

def _miniapp_enabled() -> bool:
    """В config.json можно написать "miniapp": false — тогда панель и туннель не запускаются совсем."""
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            return bool(json.load(f).get("miniapp", True))
    except Exception:
        return True


try:
    if _miniapp_enabled():
        miniapp_server = _bootstrap_miniapp()
    else:
        miniapp_server = None
        print("Панель (Mini App) выключена в config.json — бот работает без неё.")
except Exception as _miniapp_error:
    miniapp_server = None
    _miniapp_boot_error = str(_miniapp_error)
    print("Mini App не распакован; бот продолжит работу:", _miniapp_boot_error)


PLACEHOLDER_MARKERS = ("ВСТАВЬ", "ТВОЙ_ТОКЕН")


def _config_language(config: dict) -> str:
    code = str(config.get("language", "ru")).strip().lower().split("-")[0]
    return "en" if code == "en" else "ru"


def _prompt_first_run_config(existing: dict | None = None) -> dict:
    """Спрашивает токен бота и Telegram ID владельца прямо в консоли и
    сохраняет их в config.json. Нужна для первого запуска на новом ПК
    (в т.ч. из собранного .exe) — не надо руками редактировать JSON.

    Работает только если у процесса есть консоль/stdin (обычный двойной
    клик по .exe или запуск из bat/cmd). Если бот запущен полностью скрыто
    (например, через start_hidden.vbs) без готового config.json — input()
    здесь виснуть не будет: EOFError на пустом stdin превращается в понятную
    ошибку с просьбой запустить бота вручную один раз."""
    english = _config_language(existing or {}) == "en"
    print("=" * 50)
    print("  GateBridge setup" if english else "  Первая настройка GateBridge")
    print("=" * 50)
    print("Enter the Telegram bot token from @BotFather" if english else "Нужно вставить токен бота (выдаёт @BotFather в Telegram)")
    print("and your numeric Telegram user ID.\n" if english else "и твой Telegram ID (узнать можно у @userinfobot).\n")

    try:
        token = input("Bot token: " if english else "Токен бота: ").strip()
        while not token:
            token = input("Token required. Bot token: " if english else "Токен не может быть пустым. Токен бота: ").strip()

        default_owner = str(existing["owner_id"]) if existing and existing.get("owner_id") else ""
        suffix = f" [{default_owner}]" if default_owner else ""
        owner_raw = input(f"Your Telegram ID{suffix}: " if english else f"Твой Telegram ID{suffix}: ").strip() or default_owner
        while not owner_raw.isdigit():
            owner_raw = input("Enter a numeric Telegram ID: " if english else "ID — это просто число. Твой Telegram ID: ").strip()
    except EOFError:
        raise SystemExit(
            "Run the bot in a terminal once to set the token and user ID." if english else
            "Не удалось спросить токен и ID — нет консоли для ввода "
            "(бот запущен полностью скрыто, например через start_hidden.vbs).\n"
            "Запусти его один раз вручную (двойной клик по PalGateBot.exe "
            "или gate_bot.py) — он спросит токен и сам сохранит config.json. "
            "После этого можно снова запускать скрыто."
        )

    data = dict(existing or {})
    data.update(bot_token=token, owner_id=int(owner_raw))
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"\nSaved to {CONFIG_FILE}" if english else f"\nГотово — сохранено в {CONFIG_FILE}")
    print("=" * 50)
    return data


def load_config() -> dict:
    if not os.path.exists(CONFIG_FILE):
        return _prompt_first_run_config()
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    token = str(data.get("bot_token", "")).strip()
    if not token or any(marker in token.upper() for marker in PLACEHOLDER_MARKERS):
        return _prompt_first_run_config(existing=data)
    return data


_config = load_config()
LANGUAGE = _config_language(_config)


def _tr(ru: str, en: str) -> str:
    """One language per installation, including the embedded Mini App."""
    return en if LANGUAGE == "en" else ru


BOT_TOKEN = _config["bot_token"]
OWNER_ID = int(_config["owner_id"])

USERS_FILE = os.path.join(APP_DIR, "allowed_users.json")
LAST_OPEN_FILE = os.path.join(APP_DIR, "last_open.json")

MAX_OPEN_HISTORY = 10  # сколько последних открытий храним для /status и /history


_restoring = {"v": False}  # True на время восстановления из бэкапа — обычные сохранения не должны затереть файлы


def _atomic_write_json(path: str, data, indent: int | None = 2) -> None:
    if _restoring["v"]:
        return
    """Пишем во временный файл рядом и атомарно переименовываем поверх целевого —
    если бот упадёт/будет убит ровно во время записи, целевой файл останется
    либо старым, либо новым, но никогда не битым посередине."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=indent,
                  separators=None if indent else (",", ":"))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def load_open_history() -> list[dict]:
    """Читает историю открытий. Понимает и новый формат ({"history": [...]}),
    и старый однозаписный (см. предыдущую версию бота) — конвертирует его
    в историю из одной записи, чтобы апгрейд не терял последнее открытие."""
    if not os.path.exists(LAST_OPEN_FILE):
        return []
    try:
        with open(LAST_OPEN_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("history"), list):
            return data["history"][-MAX_OPEN_HISTORY:]
        if isinstance(data, dict) and data.get("who"):
            return [{"who": data["who"], "when_iso": data.get("when_iso")}]
        return []
    except Exception as e:
        log.error("Не удалось прочитать %s (%s), начинаю с пустой истории", LAST_OPEN_FILE, e)
        return []


def save_open_history(history: list[dict]) -> None:
    _atomic_write_json(LAST_OPEN_FILE, {"history": history[-MAX_OPEN_HISTORY:]})


# Долгий журнал открытий для статистики (кнопка «📈 Статистика» у владельца).
# last_open.json хранит только последние 10 — для /status; здесь — всё за OPEN_LOG_KEEP_DAYS.
OPEN_LOG_FILE = os.path.join(APP_DIR, "open_log.json")
OPEN_LOG_KEEP_DAYS = 400
OPEN_LOG_MAX_EVENTS = 50000


def _load_open_log() -> dict:
    data = {"notify_owner": False, "events": []}
    try:
        if os.path.exists(OPEN_LOG_FILE):
            with open(OPEN_LOG_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                data["notify_owner"] = bool(raw.get("notify_owner", False))
                data["events"] = [e for e in raw.get("events", []) if isinstance(e, dict) and e.get("ts")]
        else:
            # первый запуск после обновления: подхватываем то, что уже есть в last_open.json
            data["events"] = [{"uid": None, "who": e.get("who", "?"), "ts": e["when_iso"]}
                              for e in load_open_history() if e.get("when_iso")]
    except Exception as e:
        log.error("Не удалось прочитать %s (%s), начинаю с пустого журнала", OPEN_LOG_FILE, e)
    return data


def _save_open_log() -> None:
    try:
        _atomic_write_json(OPEN_LOG_FILE, open_log)
    except Exception as e:
        log.error("Не удалось сохранить журнал открытий: %s", e)


_persist_lock = threading.Lock()


def _persist_open_files(history_snapshot, log_snapshot) -> None:
    """Запись журналов в потоке: большие JSON с fsync не должны тормозить бота."""
    with _persist_lock:
        try:
            save_open_history(history_snapshot)
        except Exception as error:
            log.error("Не удалось сохранить историю открытий: %s", error)
        try:
            _atomic_write_json(OPEN_LOG_FILE, log_snapshot, indent=None)
        except Exception as error:
            log.error("Не удалось сохранить журнал открытий: %s", error)


def record_open(who: str, uid: int | None = None, *, defer_save: bool = False):
    now = datetime.now()
    open_history.append({"who": who, "when_iso": now.isoformat()})
    del open_history[:-MAX_OPEN_HISTORY]
    if not defer_save:
        save_open_history(open_history)

    events = open_log["events"]
    events.append({"uid": uid, "who": who, "ts": now.isoformat(timespec="seconds")})
    cutoff = (now - timedelta(days=OPEN_LOG_KEEP_DAYS)).isoformat(timespec="seconds")
    if events and events[0]["ts"] < cutoff:
        events[:] = [e for e in events if e["ts"] >= cutoff]
    del events[:-OPEN_LOG_MAX_EVENTS]
    if defer_save:
        return list(open_history), {**open_log, "events": list(events)}
    _save_open_log()


def format_relative_time(when_iso: str) -> str:
    """Человеко-читаемое время: 'только что', '5 мин назад', либо дата+время,
    если открывали давно."""
    try:
        when = datetime.fromisoformat(when_iso)
    except Exception:
        return when_iso

    delta = datetime.now() - when
    seconds = delta.total_seconds()

    if seconds < 60:
        return _tr("только что", "just now")
    if seconds < 3600:
        mins = int(seconds // 60)
        return _tr("{} мин назад", "{} min ago").format(mins)
    if when.date() == datetime.now().date():
        return _tr("сегодня в {}", "today at {}").format(when.strftime('%H:%M'))
    if (datetime.now().date() - when.date()).days == 1:
        return _tr("вчера в {}", "yesterday at {}").format(when.strftime('%H:%M'))
    return when.strftime("%d.%m.%Y %H:%M")

ADB_PATH = str(_config.get("adb_path", "adb.exe"))
DEVICE_ADDRESS = "emulator-5554"
PALGATE_PACKAGE = "com.bluegate.app"
GATE_NAME = str(_config.get("gate_name", "PalGate"))

# Для полного перезапуска эмулятора (не только приложения внутри него).
# ldconsole.exe лежит рядом с adb.exe в папке LDPlayer.
# Индекс инстанса узнать командой:  ldconsole.exe list2
LDCONSOLE_PATH = str(_config.get("ldconsole_path", "ldconsole.exe"))
LD_INSTANCE_INDEX = "0"
LD_BOOT_TIMEOUT = 90  # секунд ждать полной загрузки LDPlayer после перезапуска

X_TAP = int(_config.get("x_tap", 190))
Y_TAP = int(_config.get("y_tap", 316))

WAIT_AFTER_OPEN = 8
APP_CHECK_INTERVAL = 25
ADB_TIMEOUT = 20  # секунд, сколько ждём одну adb-команду, прежде чем считать её зависшей
OPEN_CARD_TTL = 60  # сек: через сколько карточка «✅ Ворота открыты» стирается сама (ошибки не стираются)
OPEN_COOLDOWN_SECONDS = 4  # минимальный промежуток между успешными открытиями — защита от случайных повторных нажатий/спама

# --- Оптимизации скорости ---
DEBUG_SCREENSHOTS = False  # скриншоты до/после тапа замедляют открытие на 1-4 сек; включай True только при отладке
STATUS_CACHE_TTL = 30      # секунд — сколько доверять последней проверке "PalGate запущен?" без нового adb-запроса
POLL_INTERVAL = 0.4        # шаг проверки при ожидании запуска PalGate вместо фиксированного sleep(1)

# --- Проверка, что ворота реально открылись, а не просто "тап отправлен" ---
LOADING_CHECK_ENABLED = True  # перед тапом смотреть, не висит ли PalGate на экране загрузки (+1-2 сек к открытию). False — отключить
LOADING_MAX_WAIT = 10         # сек: сколько ждать, пока PalGate дозагрузится, прежде чем считать, что он завис
POST_TAP_CHECK_DELAY = 0.8    # сек после тапа: проверить, что приложение не вылетело и нет окна ошибки Android
LD_PALGATE_LAUNCH_RETRIES = 6   # после загрузки LDPlayer Android ещё "дозревает" — monkey может падать, пробуем снова
LD_PALGATE_LAUNCH_DELAY = 5     # сек между такими попытками

# ============================================================
# Логирование — без спама от httpx/telegram
# ============================================================

LOG_FILE = os.path.join(APP_DIR, "bot.log")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(message)s",
    datefmt="%H:%M:%S",
    handlers=[
        logging.StreamHandler(),  # видно в консоли, если запущено вручную
        logging.handlers.RotatingFileHandler(
            LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=2, encoding="utf-8"
        ),  # видно в файле, если запущено скрыто (без консоли)
    ],
)
log = logging.getLogger("gate-bot")

# httpx/httpcore логируют КАЖДЫЙ сетевой запрос на уровне INFO — приглушаем их,
# иначе окно засыпает строчками "HTTP Request: POST ... 200 OK"
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("telegram").setLevel(logging.WARNING)
logging.getLogger("apscheduler").setLevel(logging.WARNING)


# ============================================================
# Пользователи
# ============================================================

USERS_BACKUP_FILE = USERS_FILE + ".bak"


def _parse_users_file(path: str) -> tuple[set[int], set[int], set[str], dict[int, str]]:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    allowed = set(data.get("allowed", []))
    blocked = set(data.get("blocked", []))
    pending_usernames = {u.lower() for u in data.get("pending_usernames", [])}
    usernames = {int(k): v for k, v in data.get("usernames", {}).items()}
    allowed.add(OWNER_ID)
    allowed -= blocked
    return allowed, blocked, pending_usernames, usernames


def load_users() -> tuple[set[int], set[int], set[str], dict[int, str]]:
    if not os.path.exists(USERS_FILE):
        return {OWNER_ID}, set(), set(), {}
    try:
        return _parse_users_file(USERS_FILE)
    except Exception as e:
        log.error("Не удалось прочитать %s (%s) — пробую резервную копию %s", USERS_FILE, e, USERS_BACKUP_FILE)
        if os.path.exists(USERS_BACKUP_FILE):
            try:
                result = _parse_users_file(USERS_BACKUP_FILE)
                log.warning("Пользователи восстановлены из резервной копии %s", USERS_BACKUP_FILE)
                return result
            except Exception as e2:
                log.error("Резервная копия %s тоже повреждена (%s)", USERS_BACKUP_FILE, e2)
        log.error("Доступ сброшен только для владельца! Проверь файлы %s и %s вручную.",
                   USERS_FILE, USERS_BACKUP_FILE)
        return {OWNER_ID}, set(), set(), {}


def save_users(allowed: set[int], blocked: set[int], pending_usernames: set[str], usernames: dict[int, str]) -> None:
    if os.path.exists(USERS_FILE):
        try:
            shutil.copyfile(USERS_FILE, USERS_BACKUP_FILE)
        except Exception as e:
            log.error("Не удалось сделать резервную копию %s: %s", USERS_FILE, e)
    _atomic_write_json(USERS_FILE, {
        "allowed": sorted(allowed),
        "blocked": sorted(blocked),
        "pending_usernames": sorted(pending_usernames),
        "usernames": {str(k): v for k, v in usernames.items()},
    })


allowed_users, blocked_users, pending_usernames, known_usernames = load_users()

# Имена (first_name + last_name) из профиля Telegram: ID -> имя. Хранятся отдельным файлом.
NAMES_FILE = USERS_FILE + ".names"


def _load_names() -> dict[int, str]:
    try:
        with open(NAMES_FILE, "r", encoding="utf-8") as f:
            return {int(k): str(v) for k, v in json.load(f).items() if str(v).strip()}
    except Exception:
        return {}


known_names: dict[int, str] = _load_names()


def _save_names() -> None:
    try:
        _atomic_write_json(NAMES_FILE, {str(k): v for k, v in known_names.items()})
    except Exception as e:
        log.error("Не удалось сохранить имена пользователей: %s", e)
open_history: list[dict] = load_open_history()  # список последних открытий, свежие в конце
open_log: dict = _load_open_log()               # долгий журнал для статистики + настройка уведомлений
_last_successful_open_ts = {"ts": 0.0}  # для OPEN_COOLDOWN_SECONDS, см. handle_open_button
pending_admin_action: dict[int, str] = {}
pending_requests: set[int] = set()  # user_id -> ждёт решения владельца


# ============================================================
# ОЧИСТКА ПЕРЕПИСКИ
# ------------------------------------------------------------
# Раньше каждый ответ бота (статус, админ-панель, "перезапускаюсь"...)
# просто копился в чате — через пару дней использования переписка
# превращалась в длинную ленту одинаковых панелек. Идея: держим в чате
# только ПОСЛЕДНИЙ ответ бота — перед тем как прислать новый, стираем
# предыдущий.
#
# Своё собственное сообщение бот в приватном чате удалить может всегда;
# сообщение пользователя (например текст команды из reply-кнопки) — нет,
# Telegram такого боту не разрешает, поэтому оно и остаётся в истории —
# это ок, короткая подпись кнопки не мешает так, как мешают простыни
# с панелями статуса/админки.
#
# id последнего отправленного ботом сообщения в каждом чате сохраняем
# на диск (last_bot_reply.json), а не только в памяти — иначе, например,
# сообщение "🔄 Перезапускаюсь..." переживёт перезапуск процесса и
# останется висеть в чате навсегда: после перезапуска in-memory словарь
# обнулился бы, и стереть это сообщение было бы уже нечем.
# ============================================================
LAST_BOT_REPLY_FILE = os.path.join(APP_DIR, "last_bot_reply.json")


def _load_last_bot_reply() -> dict[int, int]:
    if not os.path.exists(LAST_BOT_REPLY_FILE):
        return {}
    try:
        with open(LAST_BOT_REPLY_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return {int(k): int(v) for k, v in raw.items()}
    except Exception as e:
        log.error("Не удалось прочитать %s (%s), начинаю с пустого", LAST_BOT_REPLY_FILE, e)
        return {}


_last_bot_reply: dict[int, int] = _load_last_bot_reply()


def _save_last_bot_reply() -> None:
    try:
        _atomic_write_json(LAST_BOT_REPLY_FILE, {str(k): v for k, v in _last_bot_reply.items()})
    except Exception as e:
        log.error("Не удалось сохранить %s: %s", LAST_BOT_REPLY_FILE, e)


_last_bot_reply_persistent: dict[int, bool] = {}

# Нижняя клавиатура «привязана» к последнему сообщению бота, которое её принесло. Если это сообщение
# удалить, Telegram убирает кнопки и поднимает обычную клавиатуру телефона. Поэтому такое сообщение
# не стираем, пока не придёт новое с клавиатурой.
_KB_CARRIER_FILE = os.path.join(APP_DIR, "kb_carrier.json")
try:
    with open(_KB_CARRIER_FILE, "r", encoding="utf-8") as _f:
        _kb_carrier: dict[int, int] = {int(k): int(v) for k, v in json.load(_f).items()}
except Exception:
    _kb_carrier = {}


def _note_kb_carrier(chat_id: int, message_id: int):
    """Запоминает новый носитель клавиатуры, возвращает id прежнего (его уже можно стереть)."""
    old = _kb_carrier.get(chat_id)
    _kb_carrier[chat_id] = message_id
    try:
        _atomic_write_json(_KB_CARRIER_FILE, {str(k): v for k, v in _kb_carrier.items()})
    except Exception:
        pass
    return old if old != message_id else None

_reply_metadata_task = None
_reply_metadata_dirty = False


async def _flush_reply_metadata():
    global _reply_metadata_dirty
    while _reply_metadata_dirty:
        _reply_metadata_dirty = False
        snapshot = {str(k): v for k, v in _last_bot_reply.items()}
        try:
            # Только некритичные ID сообщений: доступ/подписки/платежи
            # по-прежнему сохраняются прежним атомарным способом.
            await asyncio.to_thread(_atomic_write_json, LAST_BOT_REPLY_FILE, snapshot)
        except Exception as e:
            log.warning("Не удалось сохранить ID сообщений: %s", e)


def _remember_reply(chat_id: int, message_id: int, persistent: bool = False) -> None:
    global _reply_metadata_task, _reply_metadata_dirty
    _last_bot_reply[chat_id] = message_id
    _last_bot_reply_persistent[chat_id] = bool(persistent)
    _reply_metadata_dirty = True
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        _save_last_bot_reply()
        _reply_metadata_dirty = False
        return
    if _reply_metadata_task is None or _reply_metadata_task.done():
        _reply_metadata_task = run_in_background(_flush_reply_metadata())


async def _delete_previous_reply(bot, chat_id: int) -> None:
    old_id = _retirable_reply(chat_id)
    if old_id is not None:
        await _retire_reply(bot, chat_id, old_id)


async def _delete_user_message(update: Update) -> None:
    """Удаляет входящее сообщение пользователя (нажатие кнопки, команда,
    ответ на запрос админки), чтобы оно не копилось в чате рядом с ответом
    бота. В приватных чатах Telegram разрешает ботам удалять входящие
    сообщения — этим и пользуемся."""
    if update.message is None:
        return
    try:
        await update.message.delete()
    except Exception:
        pass  # старше 48ч, уже удалено и т.п. — не критично


async def _delete_stray_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Сообщение, которое не обработал ни один хендлер, не должно копиться в чате."""
    if update.message is not None and update.effective_chat and update.effective_chat.type == "private":
        await _delete_user_message(update)


_cleanup_tasks: set[asyncio.Task] = set()
_status_views: dict[tuple[int, int], str] = {}


def run_in_background(coroutine):
    task = asyncio.create_task(coroutine)
    _cleanup_tasks.add(task)
    def done(completed):
        _cleanup_tasks.discard(completed)
        if not completed.cancelled():
            error = completed.exception()
            if error:
                log.debug("Фоновая задача: %s", error)
    task.add_done_callback(done)
    return task


def _retirable_reply(chat_id: int) -> int | None:
    old = _last_bot_reply.get(chat_id)
    return None if _open_cards.get(chat_id) == old else old


async def _retire_reply(bot, chat_id: int, old_id: int | None):
    if old_id is None or _open_cards.get(chat_id) == old_id or _kb_carrier.get(chat_id) == old_id:
        return
    try:
        await bot.delete_message(chat_id=chat_id, message_id=old_id)
    except Exception:
        pass
    finally:
        _status_views.pop((chat_id, old_id), None)
        _UI_MESSAGE_KEYS.pop((chat_id, old_id), None)
        _UI_VIEW_EPOCH.pop((chat_id, old_id), None)


async def _edit_anchor(bot, chat_id: int, text, **kwargs):
    """Правит на месте сообщение-«якорь» (то, на котором держится нижняя клавиатура).
    Так в чате остаётся одно сообщение бота, а кнопки никогда не пропадают."""
    from types import SimpleNamespace
    anchor = _kb_carrier.get(chat_id)
    if (anchor is None or not _native_chat_enabled()
            or isinstance(kwargs.get("reply_markup"), ReplyKeyboardMarkup)
            or (isinstance(text, CardText) and text.card.get("kind") in ("status", "subscription"))
            or _open_cards.get(chat_id) not in (None, anchor)):
        return None
    stub = SimpleNamespace(chat_id=chat_id, message_id=anchor, photo=None, document=None)
    try:
        msg = await _edit_ui_message(bot, stub, text, **kwargs)
    except Exception as error:
        log.debug("Якорь не отредактирован, отправляю новое сообщение: %s", error)
        return None
    if msg is True or msg is None or getattr(msg, "message_id", anchor) != anchor:
        msg = stub
    return msg


async def reply_clean(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str, **kwargs):
    """Ответ правит единственное сообщение бота на месте; команда пользователя удаляется."""
    persistent = bool(kwargs.pop("persistent", False))
    chat_id = update.effective_chat.id
    async with _reply_lock(chat_id):
        edited = await _edit_anchor(context.bot, chat_id, text, **dict(kwargs))
        if edited is not None:
            old = _retirable_reply(chat_id)
            _remember_reply(chat_id, edited.message_id, persistent=persistent)
            if old not in (None, edited.message_id):
                run_in_background(_retire_reply(context.bot, chat_id, old))
            run_in_background(_delete_user_message(update))
            return edited
        old_id = _retirable_reply(chat_id)
        msg = await _send_ui_message(context.bot, chat_id, text, **kwargs)
        _remember_reply(chat_id, msg.message_id, persistent=persistent)
        run_in_background(_retire_reply(context.bot, chat_id, old_id))
        run_in_background(_delete_user_message(update))
        return msg


async def send_clean(bot, chat_id: int, text: str, **kwargs):
    persistent = bool(kwargs.pop("persistent", False))
    async with _reply_lock(chat_id):
        old_id = _retirable_reply(chat_id)
        msg = await _send_ui_message(bot, chat_id, text, **kwargs)
        _remember_reply(chat_id, msg.message_id, persistent=persistent)
        run_in_background(_retire_reply(bot, chat_id, old_id))
        return msg


async def edit_or_send_clean(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str, **kwargs):
    persistent = bool(kwargs.pop("persistent", False))
    chat_id = update.effective_chat.id
    async with _reply_lock(chat_id):
        old_id = _last_bot_reply.get(chat_id)
        if old_id is not None and _open_cards.get(chat_id) != old_id:
            try:
                msg = await _edit_ui_message(context.bot, _ui_message_stub(chat_id, old_id), text, **kwargs)
                _remember_reply(chat_id, msg.message_id, persistent=persistent)
                run_in_background(_delete_user_message(update))
                return msg
            except Exception:
                pass
        old_id = _retirable_reply(chat_id)
        msg = await _send_ui_message(context.bot, chat_id, text, **kwargs)
        _remember_reply(chat_id, msg.message_id, persistent=persistent)
        run_in_background(_retire_reply(context.bot, chat_id, old_id))
        run_in_background(_delete_user_message(update))
        return msg


# ---------- «Понятно» / «Закрыть», уведомления, которые не копятся ----------
ACK_BUTTON_TEXT = _tr("✅ Понятно", "✅ Got it")
CLOSE_BUTTON_TEXT = _tr("✖️ Закрыть", "✖️ Close")
NOTICES_FILE = os.path.join(APP_DIR, "notices.json")


def ack_kb(rows=None) -> InlineKeyboardMarkup:
    """Клавиатура уведомления: свои кнопки (если есть) + «✅ Понятно» — по нажатию сообщение удаляется."""
    return InlineKeyboardMarkup([list(r) for r in (rows or [])] + [[InlineKeyboardButton(ACK_BUTTON_TEXT, callback_data="ack")]])


def close_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(CLOSE_BUTTON_TEXT, callback_data="ack")]])


async def ack_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    key = (query.message.chat_id, query.message.message_id)
    _UI_VIEW_EPOCH[key] = _UI_VIEW_EPOCH.get(key, 0) + 1
    try:
        await query.message.delete()
        _UI_MESSAGE_KEYS.pop(key, None)
        _status_views.pop(key, None)
    except Exception:
        # слишком старое сообщение Telegram удалить не даёт — хотя бы убираем текст и кнопки
        try:
            if query.message.photo or query.message.document:
                await query.edit_message_caption(caption="✅", reply_markup=None)
            else:
                await _edit_card_query(query, "✅", reply_markup=None)
        except Exception:
            pass


def _load_notices() -> dict:
    try:
        with open(NOTICES_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


_notices: dict = _load_notices()   # "chat:kind" -> id последнего уведомления этого вида

# ---------- Включаемые функции и настройки (features.json) ----------
FEATURES_FILE = os.path.join(APP_DIR, "features.json")
_FEATURE_DEFAULTS = {"owner_shot": False, "weekly": True, "weekly_last": "", "geo": None, "admins": []}


def _load_features() -> dict:
    data = dict(_FEATURE_DEFAULTS)
    try:
        with open(FEATURES_FILE, "r", encoding="utf-8") as f:
            stored = json.load(f)
        if isinstance(stored, dict):
            data.update({k: stored[k] for k in _FEATURE_DEFAULTS if k in stored})
    except FileNotFoundError:
        pass
    except Exception as error:
        log.error("Не удалось прочитать %s (%s), беру значения по умолчанию", FEATURES_FILE, error)
    return data


_features: dict = _load_features()


def _save_features() -> None:
    try:
        _atomic_write_json(FEATURES_FILE, _features)
    except Exception as error:
        log.error("Не удалось сохранить %s: %s", FEATURES_FILE, error)


# ---------- Роли: владелец и администраторы ----------
# Владелец — один и неизменен. Администратора назначает и снимает только он.
# Администратор: одобряет вход, добавляет пользователей, управляет подписками и подтверждает оплату.
# Не может: тариф и реквизиты, удаление/блокировка, перезапуск, обновление кода, назначение админов.
def _admin_ids() -> list[int]:
    result: list[int] = []
    for raw in _features.get("admins") or []:
        try:
            uid = int(raw)
        except (TypeError, ValueError):
            continue
        if uid != OWNER_ID and uid not in result:
            result.append(uid)
    return result


def is_admin(uid: int) -> bool:
    return uid != OWNER_ID and uid in _admin_ids() and uid not in blocked_users


def is_staff(uid: int) -> bool:
    return uid == OWNER_ID or is_admin(uid)


def _staff_ids() -> list[int]:
    return [OWNER_ID] + [uid for uid in _admin_ids() if uid not in blocked_users]


def _demote_admin(uid: int) -> bool:
    ids = _admin_ids()
    if uid not in ids:
        return False
    ids.remove(uid)
    _features["admins"] = ids
    _save_features()
    pending_admin_action.pop(uid, None)
    return True


async def _audit(bot, actor: int, text: str) -> None:
    """Действия администратора видны владельцу и остаются в логе."""
    log.info("Администратор %s: %s", actor, re.sub(r"<[^>]+>", "", text))
    if actor == OWNER_ID:
        return
    try:
        await send_notice(bot, OWNER_ID, f"🛡 {display_name_html(actor)} · {text}", kind="audit")
    except Exception:
        pass


async def send_notice(bot, chat_id: int, text: str, *, kind: str | None = None, kb_rows=None, reply_kb=None):
    markup = reply_kb if reply_kb is not None else ack_kb(kb_rows)
    previous = _last_bot_reply.get(chat_id)
    try:
        if chat_id == OWNER_ID:
            msg = await _send_ui_message(bot, chat_id, text, parse_mode=ParseMode.HTML, reply_markup=markup)
        else:
            msg = await send_clean(bot, chat_id, text, parse_mode=ParseMode.HTML, reply_markup=markup)
    except Exception as error:
        log.warning("Не удалось отправить уведомление %s: %s", chat_id, error)
        return None
    if kind:
        key = f"{chat_id}:{kind}"
        old = _notices.get(key)
        _notices[key] = msg.message_id
        try:
            _atomic_write_json(NOTICES_FILE, _notices)
        except Exception as error:
            log.error("Не удалось сохранить %s: %s", NOTICES_FILE, error)
        if old and (chat_id == OWNER_ID or old != previous):
            run_in_background(_retire_reply(bot, chat_id, old))
    return msg


async def _replace_owner_msg(bot, kind: str, msg, chat_id: int | None = None) -> None:
    """Запоминает сообщение владельца (или администратора) по «виду»; прежнее сообщение этого вида
    стирается, чтобы уведомления и заявки не копились в чате."""
    chat_id = chat_id or OWNER_ID
    key = f"{chat_id}:{kind}"
    old = _notices.get(key)
    _notices[key] = msg.message_id
    try:
        _atomic_write_json(NOTICES_FILE, _notices)
    except Exception as error:
        log.error("Не удалось сохранить %s: %s", NOTICES_FILE, error)
    if old and old != msg.message_id:
        run_in_background(_retire_reply(bot, chat_id, old))


async def _drop_staff_msgs(bot, kind: str, *, keep: tuple[int, int] | None = None) -> None:
    """Стирает у владельца и всех администраторов сообщение данного вида (например заявку, которую уже
    обработал кто-то один). keep=(chat_id, message_id) — сообщение, которое прямо сейчас редактируется."""
    suffix = f":{kind}"
    victims = [(key, int(key.split(":", 1)[0])) for key in list(_notices) if key.endswith(suffix)]
    if not victims:
        return
    popped = [(chat, _notices.pop(key)) for key, chat in victims]
    try:
        _atomic_write_json(NOTICES_FILE, _notices)
    except Exception as error:
        log.error("Не удалось сохранить %s: %s", NOTICES_FILE, error)
    for chat, mid in popped:
        if keep and keep == (chat, mid):
            continue
        await _retire_reply(bot, chat, mid)


async def _purge_staff_msgs(bot, uid: int) -> None:
    """Роль снята: убираем у человека оставшиеся заявки и платёжные кнопки."""
    prefix = f"{uid}:"
    victims = [key for key in list(_notices)
               if key.startswith(prefix) and key[len(prefix):].startswith(("req:", "pay:", "payask"))]
    if not victims:
        return
    popped = [_notices.pop(key) for key in victims]
    try:
        _atomic_write_json(NOTICES_FILE, _notices)
    except Exception as error:
        log.error("Не удалось сохранить %s: %s", NOTICES_FILE, error)
    for mid in popped:
        await _retire_reply(bot, uid, mid)


async def _drop_owner_msg(bot, kind: str, *, delete: bool = True) -> None:
    """Забывает сообщение владельца данного вида; delete=True — ещё и стирает его из чата."""
    key = f"{OWNER_ID}:{kind}"
    old = _notices.pop(key, None)
    if old is None:
        return
    try:
        _atomic_write_json(NOTICES_FILE, _notices)
    except Exception as error:
        log.error("Не удалось сохранить %s: %s", NOTICES_FILE, error)
    if delete:
        await _retire_reply(bot, OWNER_ID, old)


async def _delete_msg_job(context: ContextTypes.DEFAULT_TYPE):
    chat_id, message_id = context.job.data
    if _kb_carrier.get(chat_id) == message_id:
        # Это сообщение держит нижнюю клавиатуру: не стираем, а возвращаем главный экран.
        if _open_cards.get(chat_id) is None and _last_bot_reply.get(chat_id) == message_id:
            try:
                from types import SimpleNamespace
                stub = SimpleNamespace(chat_id=chat_id, message_id=message_id, photo=None, document=None)
                await _edit_ui_message(context.bot, stub, _home_text(chat_id), reply_markup=None)
            except Exception:
                pass
        return
    try:
        await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception:
        pass


# Отмена открытия ворот: пока у пользователя выполняется open_gate(),
# сюда кладётся текущий adb-процесс и флаг отмены, чтобы кнопка "❌ Отмена"
# могла реально прервать зависшую adb-команду, а не просто скрыть сообщение.
active_procs: dict[int, subprocess.Popen] = {}
cancel_flags: dict[int, bool] = {}

# Кэш статуса PalGate — чтобы не дёргать adb лишний раз перед каждым тапом,
# если проверяли совсем недавно (см. STATUS_CACHE_TTL).
_palgate_status_cache = {"running": None, "checked_at": 0.0}

# Общий лок: пока идёт одно открытие ворот (или перезапуск LDPlayer),
# второе нажатие — от того же или другого пользователя — не запускает
# параллельный adb-тап, а сразу получает вежливый отказ.
gate_lock = asyncio.Lock()
health_scan_lock = asyncio.Lock()
_health_generation = {"v": 0}
ldplayer_restart_lock = asyncio.Lock()

# Снимок состояния заменяется целиком: читатели не видят половину проверки.
HEALTH_CACHE_TTL = 30
# Если готовность подтверждена не позже этого срока, перед тапом хватает лёгкой проверки
# (процесс + окно, ~0.3 с) вместо полного разбора экрана через uiautomator (2–5 с).
HEALTH_LIGHT_TTL = int(_config.get("health_light_ttl", 180))
HEALTH_LOADING_STUCK = 35
HEALTH_UI_TIMEOUT = 5
OPEN_REPEAT_WINDOW = 1.5
# Если приложение не отдаёт элементы экрана, используем прежнее управление
# по координатам. Свежий снимок + лёгкая проверка фокуса позволяют не ждать XML.
ALLOW_COORDINATE_FALLBACK = bool(_config.get("allow_coordinate_fallback", True))
GATE_BUTTON_TEXT = str(_config.get("gate_button_text", "")).strip()
GATE_BUTTON_RESOURCE_ID = str(_config.get("gate_button_resource_id", "")).strip()
_health_state = {"state": "unknown", "checked_at": 0.0, "detail": _tr("Проверка ещё не выполнена", "No checks yet")}
_loading_since = {"ts": None}
_tap_guard = threading.Lock()
_open_attempt = {"uid": None, "tap_attempted": False}
_maintenance_pending = {"v": False, "exit_scheduled": False}
_open_cards: dict[int, int] = {}
_open_request_times: dict[int, float] = {}
_busy_reply_times: dict[int, float] = {}
_reply_locks = weakref.WeakValueDictionary()


def _reply_lock(chat_id: int) -> asyncio.Lock:
    lock = _reply_locks.get(chat_id)
    if lock is None:
        lock = asyncio.Lock()
        _reply_locks[chat_id] = lock
    return lock


class ResponsiveUpdateProcessor(BaseUpdateProcessor):
    """Параллельные пользователи; обычные действия одного пользователя — по порядку.

    Открытие и отмена обходят пользовательскую очередь. Их защищает gate_lock,
    поэтому статус и отмена доступны, пока выполняется медленная команда.
    Платёжные/административные диалоги одного человека остаются последовательными.
    """
    def __init__(self):
        super().__init__(16)
        self._users = weakref.WeakValueDictionary()

    async def initialize(self):
        pass

    async def shutdown(self):
        self._users.clear()

    async def do_process_update(self, update, coroutine):
        user = getattr(update, "effective_user", None)
        message = getattr(update, "message", None)
        query = getattr(update, "callback_query", None)
        immediate = ((message is not None and message.text == OPEN_BUTTON_TEXT)
                     or (query is not None and ((query.data or "").startswith("cancelopen:") or query.data == "ui:open")))
        if user is None or immediate:
            await coroutine
            return
        lock = self._users.get(user.id)
        if lock is None:
            lock = asyncio.Lock()
            self._users[user.id] = lock
        async with lock:
            await coroutine


class OperationCancelled(Exception):
    """Пользователь нажал "Отмена" во время открытия ворот."""


# ============================================================
# ADB / PalGate
# ============================================================

def run_adb(*args, uid: int | None = None) -> str:
    proc = subprocess.Popen(
        [ADB_PATH, "-s", DEVICE_ADDRESS, *args],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    if uid is not None:
        active_procs[uid] = proc
    try:
        stdout, stderr = proc.communicate(timeout=ADB_TIMEOUT)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise RuntimeError(_tr(
            "adb не ответил за {} сек. (возможно, завис)",
            "adb timed out after {} s (it may have stopped responding)",
        ).format(ADB_TIMEOUT))
    finally:
        if uid is not None:
            active_procs.pop(uid, None)

    if uid is not None and cancel_flags.get(uid):
        raise OperationCancelled()

    if proc.returncode != 0:
        # Убитый нами же процесс (например, при отмене) отдаёт ненулевой код —
        # это не настоящая ошибка adb, а следствие отмены.
        if uid is not None and cancel_flags.get(uid):
            raise OperationCancelled()
        raise RuntimeError(_tr("adb ошибка: {}", "adb error: {}").format(stderr.strip()))
    return stdout


def is_palgate_running(force: bool = False) -> bool | None:
    """True/False — точно знаем; None — проверить не удалось (не путать с "работает",
    иначе падение самого эмулятора останется незамеченным, см. check_app_alive)."""
    now = time.monotonic()
    if not force and _palgate_status_cache["running"] is not None \
            and now - _palgate_status_cache["checked_at"] < STATUS_CACHE_TTL:
        return _palgate_status_cache["running"]
    try:
        result = subprocess.run(
            [ADB_PATH, "-s", DEVICE_ADDRESS, "shell", "pidof", PALGATE_PACKAGE],
            capture_output=True, text=True, timeout=ADB_TIMEOUT,
        )
        if result.returncode not in (0, 1) or result.stderr.strip():
            _palgate_status_cache["running"] = None
            return None
        running = bool(result.stdout.strip())
        _palgate_status_cache["running"] = running
        _palgate_status_cache["checked_at"] = now
        return running
    except subprocess.TimeoutExpired:
        log.error("Проверка процесса PalGate зависла (>%s сек)", ADB_TIMEOUT)
        return None
    except Exception as e:
        log.error("Не удалось проверить процесс PalGate: %s", e)
        return None


def launch_palgate(uid: int | None = None) -> None:
    run_adb("shell", "monkey", "-p", PALGATE_PACKAGE,
            "-c", "android.intent.category.LAUNCHER", "1", uid=uid)


def wait_for_ldplayer_boot(timeout: int = LD_BOOT_TIMEOUT) -> bool:
    """Ждёт, пока эмулятор полностью загрузится после (пере)запуска LDPlayer.
    Проверяет системный флаг sys.boot_completed, а не просто наличие adb-устройства —
    оно может появиться в списке до того, как Android внутри реально готов."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            result = subprocess.run(
                [ADB_PATH, "-s", DEVICE_ADDRESS, "shell", "getprop", "sys.boot_completed"],
                capture_output=True, text=True, timeout=5,
            )
            if result.stdout.strip() == "1":
                return True
        except Exception:
            pass
        time.sleep(2)
    return False


def is_emulator_up() -> bool:
    """Проверяет, виден ли сам эмулятор в adb (а не только приложение внутри него).
    Если LDPlayer вообще не запущен — adb devices его просто не покажет."""
    try:
        result = subprocess.run(
            [ADB_PATH, "devices"], capture_output=True, text=True, timeout=ADB_TIMEOUT,
        )
        for line in result.stdout.splitlines():
            if line.startswith(DEVICE_ADDRESS) and line.strip().endswith("device"):
                return True
        return False
    except Exception as e:
        log.error("Не удалось проверить список adb-устройств: %s", e)
        return False


_last_ld_error: dict = {"info": None}   # подробности последней неудачи запуска LDPlayer (для отчёта о старте)


def launch_ldplayer_and_wait() -> tuple[bool, str]:
    """Запускает LDPlayer (без quit — для случая, когда он ещё вообще не поднят,
    например сразу после включения компьютера) и ждёт полной загрузки, затем
    поднимает PalGate внутри."""
    if not os.path.exists(LDCONSOLE_PATH):
        return False, _tr("ldconsole.exe не найден по пути {}", "ldconsole.exe was not found at {}").format(LDCONSOLE_PATH)

    log.info("Запускаю LDPlayer (инстанс %s)...", LD_INSTANCE_INDEX)
    try:
        subprocess.run(
            [LDCONSOLE_PATH, "launch", "--index", LD_INSTANCE_INDEX],
            capture_output=True, text=True, timeout=ADB_TIMEOUT,
        )
    except Exception as e:
        _last_ld_error["info"] = explain_error(e)
        return False, _tr("Не удалось запустить LDPlayer: {}", "Could not start LDPlayer: {}").format(_clean_details(e))

    log.info("Жду полной загрузки LDPlayer (до %s сек)...", LD_BOOT_TIMEOUT)
    if not wait_for_ldplayer_boot():
        _last_ld_error["info"] = explain_error(GateError("emulator_down", _tr("LDPlayer не загрузился за {} сек.", "LDPlayer did not finish starting within {} s.").format(LD_BOOT_TIMEOUT)))
        return False, _tr("LDPlayer не загрузился за {} сек.", "LDPlayer did not finish starting within {} s.").format(LD_BOOT_TIMEOUT)

    log.info("LDPlayer загружен, запускаю PalGate...")
    # Сразу после boot_completed Android ещё "дозревает" (package manager и т.п.) — monkey
    # в этот момент падает с "call exit callstack, status=-4". Поэтому пробуем несколько раз.
    last_err = None
    for attempt in range(1, LD_PALGATE_LAUNCH_RETRIES + 1):
        try:
            launch_palgate()
            last_err = None
            break
        except Exception as e:
            last_err = e
            log.warning("Запуск PalGate, попытка %s/%s не удалась: %s", attempt, LD_PALGATE_LAUNCH_RETRIES, _clean_details(e))
            time.sleep(LD_PALGATE_LAUNCH_DELAY)
    if last_err is not None:
        info = explain_error(last_err)
        _last_ld_error["info"] = info
        return False, _tr(
            "LDPlayer загрузился, но PalGate не запустился: {}",
            "LDPlayer started, but PalGate failed to launch: {}",
        ).format(info['title'])
    time.sleep(3)

    _palgate_status_cache["running"] = None
    return True, _tr("LDPlayer и PalGate запущены.", "LDPlayer and PalGate are running.")


def restart_ldplayer() -> tuple[bool, str]:
    """Полный перезапуск эмулятора (quit + launch через ldconsole), а не только
    приложения внутри него. Используется, когда сам LDPlayer завис или не отвечает."""
    if not os.path.exists(LDCONSOLE_PATH):
        return False, _tr("ldconsole.exe не найден по пути {}", "ldconsole.exe was not found at {}").format(LDCONSOLE_PATH)

    log.info("Останавливаю LDPlayer (инстанс %s)...", LD_INSTANCE_INDEX)
    try:
        subprocess.run(
            [LDCONSOLE_PATH, "quit", "--index", LD_INSTANCE_INDEX],
            capture_output=True, text=True, timeout=ADB_TIMEOUT,
        )
    except Exception as e:
        log.error("Не удалось остановить LDPlayer: %s", e)

    time.sleep(3)
    _palgate_status_cache["running"] = None  # старый кэш статуса больше не актуален

    ok, msg = launch_ldplayer_and_wait()
    return ok, (_tr("✅ LDPlayer перезапущен, PalGate запущен.", "✅ LDPlayer restarted and PalGate is running.") if ok else msg)


DEBUG_DIR = os.path.join(APP_DIR, "debug_screens")


def check_adb_devices() -> None:
    try:
        result = subprocess.run([ADB_PATH, "devices"], capture_output=True, text=True, timeout=ADB_TIMEOUT)
        log.info("adb devices -> %s", " | ".join(
            line.strip() for line in result.stdout.strip().splitlines() if line.strip()
        ) or "(пусто)")
        if result.stderr.strip():
            log.error("adb devices stderr: %s", result.stderr.strip())
    except subprocess.TimeoutExpired:
        log.error("'adb devices' зависла (>%s сек)", ADB_TIMEOUT)
    except Exception as e:
        log.error("Не удалось выполнить 'adb devices': %s", e)


def save_debug_screenshot(tag: str) -> None:
    try:
        os.makedirs(DEBUG_DIR, exist_ok=True)
        result = subprocess.run(
            [ADB_PATH, "-s", DEVICE_ADDRESS, "exec-out", "screencap", "-p"],
            capture_output=True, timeout=ADB_TIMEOUT,
        )
        if result.returncode != 0 or len(result.stdout) < 1000:
            log.error("Скриншот (%s) не снят: returncode=%s, размер=%s байт",
                       tag, result.returncode, len(result.stdout))
            return
        path = os.path.join(DEBUG_DIR, f"{datetime.now().strftime('%H%M%S')}_{tag}.png")
        with open(path, "wb") as f:
            f.write(result.stdout)
    except subprocess.TimeoutExpired:
        log.error("Снятие скриншота (%s) зависло (>%s сек)", tag, ADB_TIMEOUT)
    except Exception as e:
        log.error("Ошибка при снятии скриншота (%s): %s", tag, e)



# ============================================================
# Понятные ошибки (вместо сырого вывода adb/java)
# ============================================================

class GateError(RuntimeError):
    """Ошибка открытия ворот с известным видом (kind) — см. ERROR_CATALOG."""
    def __init__(self, kind: str, detail: str = ""):
        super().__init__(detail or kind)
        self.kind = kind
        self.detail = detail


# kind -> (заголовок, причина, что делать владельцу)
ERROR_CATALOG = {
    "emulator_down": (_tr("Эмулятор не на связи", "Emulator unavailable"),
                      _tr(
                          "LDPlayer выключен, завис или не успел загрузиться после включения ПК.",
                          "LDPlayer is off, has stopped responding or is still starting after the PC booted up.",
                      ),
                      _tr("Отправь /restartld и подожди до 90 сек.", "Send /restartld and wait up to 90 seconds.")),
    "emulator_offline": (_tr("Эмулятор завис (offline)", "Emulator offline"),
                         _tr(
                             "adb видит эмулятор, но он не отвечает на команды.",
                             "adb can see the emulator, but the emulator is not responding to commands.",
                         ),
                         _tr("Отправь /restartld.", "Send /restartld.")),
    "adb_timeout": (_tr("adb не отвечает", "adb is not responding"),
                    _tr(
                        "Команда зависла: эмулятор или adb-сервер не реагирует.",
                        "The command stalled because the emulator or the adb server is not responding.",
                    ),
                    _tr(
                        "Подожди минуту и повтори. Не помогло — /restartld.",
                        "Wait a minute and try again. If the problem persists, send /restartld.",
                    )),
    "android_not_ready": (_tr("Android в эмуляторе ещё не готов", "Android is not ready in the emulator"),
                          _tr(
                              "Система не закончила загрузку (или PalGate не установлен) — приложение не удалось запустить.",
                              "PalGate could not start. Android may still be starting, or PalGate may be missing.",
                          ),
                          _tr(
                              "Подожди 1–2 мин и повтори. Повторяется — /restartld.",
                              "Wait 1–2 minutes and try again. If the problem persists, send /restartld.",
                          )),
    "app_not_started": (_tr("PalGate не запустился", "PalGate failed to start"),
                        _tr(
                            "Приложение не появилось в процессах за {} сек — упало при старте или эмулятор перегружен.",
                            "PalGate did not appear in the process list within {} s. It may have crashed on startup, or the "
                            "emulator may be overloaded.",
                        ).format(WAIT_AFTER_OPEN),
                        _tr("Отправь /restartld.", "Send /restartld.")),
    "loading": (_tr("PalGate ещё загружается", "PalGate is still loading"),
                _tr(
                    "Приложение пока не готово к открытию; порог зависания ещё не достигнут.",
                    "The app is not ready to open the gate yet. It still has time to finish loading.",
                ),
                _tr("Подожди немного и обнови статус.", "Wait a moment and refresh the status.")),
    "app_stuck_loading": (_tr("PalGate завис на загрузке", "PalGate is stuck on the loading screen"),
                          _tr(
                              "На экране приложения бесконечная загрузка — чаще всего пропал интернет в эмуляторе или сбой у "
                              "PalGate.",
                              "The app keeps loading. The emulator may have lost its internet connection, or PalGate may be "
                              "experiencing an outage.",
                          ),
                          _tr(
                              "Проверь интернет на ПК, затем /restartld.",
                              "Check the PC’s internet connection, then send /restartld.",
                          )),
    "app_error_dialog": (_tr("В PalGate вылезла ошибка Android", "Android reported a PalGate error"),
                         _tr(
                             "Приложение вылетело или не отвечает (системное окно «не отвечает / остановлено»).",
                             "The app crashed or stopped responding. Android is showing an error dialog.",
                         ),
                         _tr("Отправь /restartld.", "Send /restartld.")),
    "app_crashed": (_tr("PalGate закрылся в момент нажатия", "PalGate closed during the tap"),
                    _tr(
                        "Приложение вылетело сразу после тапа — ворота, скорее всего, не открылись.",
                        "The app crashed immediately after the tap. The gate probably did not open.",
                    ),
                    _tr(
                        "Повтори. Повторяется — /restartld.",
                        "Try again. If the problem persists, send /restartld.",
                    )),
    "adb_missing": (_tr("adb.exe не найден", "adb.exe was not found"),
                    _tr(
                        "Нет файла adb по пути из настроек (ADB_PATH).",
                        "The adb executable is missing from the configured path (ADB_PATH).",
                    ),
                    _tr(
                        "Проверь, что LDPlayer установлен, и путь ADB_PATH в gate_bot.py.",
                        "Make sure LDPlayer is installed and check ADB_PATH in gate_bot.py.",
                    )),
    "app_background": (_tr("PalGate не на переднем плане", "PalGate is not in the foreground"),
                       _tr(
                           "На экране другое приложение или системное окно.",
                           "Another app or a system dialog is on screen.",
                       ),
                       _tr(
                           "Открой главный экран PalGate с воротами PalGate.",
                           "Open the main PalGate screen that shows your gate.",
                       )),
    "wrong_screen": (_tr("Кнопка ворот не найдена", "Gate button not found"),
                     _tr(
                         "Открыт другой экран или изменилось расположение кнопки.",
                         "A different screen is open, or the button has moved.",
                     ),
                     _tr(
                         "Открой экран PalGate; проверь X_TAP/Y_TAP и настройки gate_button_text/resource_id.",
                         "Open PalGate and check X_TAP/Y_TAP and the gate_button_text/resource_id settings.",
                     )),
    "screen_unverified": (_tr("Не удалось проверить экран", "Could not check the screen"),
                          _tr(
                              "Android не вернул дерево элементов интерфейса.",
                              "Android did not return the UI element tree.",
                          ),
                          _tr(
                              "Проверь экран PalGate и доступность uiautomator.",
                              "Check the PalGate screen and make sure uiautomator is available.",
                          )),
    "generic": (_tr("Неожиданная ошибка", "Unexpected error"),
                _tr(
                    "Боту не удалось выполнить команду открытия.",
                    "The bot could not send the command to open the gate.",
                ),
                _tr("Повтори. Повторяется — смотри bot.log.", "Try again. If the problem persists, check bot.log.")),
}


def _clean_details(raw: str) -> str:
    """Выкидывает из вывода adb/monkey/java мусорные строки (arg:, at ..., java.lang...)."""
    keep = []
    for line in str(raw).splitlines():
        t = line.strip()
        if not t or t.startswith(("arg:", "args:", "data=", "at ", "java.lang", "adb ошибка: args", "adb error: args")):
            continue
        keep.append(t)
    if not keep:
        m = re.search(r"status=(-?\d+)", str(raw))
        first = next((l.strip() for l in str(raw).splitlines() if l.strip()), "")
        keep = [_tr(
            "monkey завершился с кодом {} (не смог запустить приложение)",
            "monkey exited with code {} (could not launch the app)",
        ).format(m.group(1)) if m else first]
    return " | ".join(keep[:2])[:200]


def explain_error(err) -> dict:
    """Любое исключение -> {kind, title, cause, hint, details}."""
    kind = getattr(err, "kind", None)
    raw = str(getattr(err, "detail", "") or err)
    low = raw.lower()
    if kind is None:
        if isinstance(err, FileNotFoundError):
            kind = "adb_missing"
        elif any(x in low for x in ("call exit callstack", "monkey aborted", "no activities found", "status=-4")):
            kind = "android_not_ready"
        elif "не ответил за" in low or "timed out" in low or "timeout" in low:
            kind = "adb_timeout"
        elif "offline" in low:
            kind = "emulator_offline"
        elif any(x in low for x in ("not found", "no devices", "cannot connect", "unable to connect",
                                    "refused", "device not found", "closed")):
            kind = "emulator_down"
        else:
            kind = "generic"
    title, cause, hint = ERROR_CATALOG.get(kind, ERROR_CATALOG["generic"])
    return {"kind": kind, "title": title, "cause": cause, "hint": hint,
            "details": _clean_details(raw) if raw and raw != kind else ""}


# Что видит обычный пользователь — простым языком, без слов "эмулятор/adb/LDPlayer".
OWNER_CONTACT = str(_config.get("owner_contact", "")).strip() or _tr("администратор", "administrator")
_USER_LINES = {
    "app_stuck_loading": _tr(
        "Подготовка занимает больше времени, чем обычно.\nПодожди немного и попробуй снова.",
        "Getting ready is taking longer than usual.\nWait a moment and try again.",
    ),
    "generic": _tr(
        "Что-то пошло не так.\nПодожди немного и попробуй снова.",
        "Something went wrong.\nWait a moment and try again.",
    ),
}

FAIL_STREAK_CONTACT = 5       # после стольких неудач подряд у одного пользователя показываем, куда писать
_fail_streak: dict[int, int] = {}   # uid -> сколько раз подряд не открылось (в памяти, сбрасывается удачным открытием)
_USER_LINE_DEFAULT = _tr(
    "Ворота временно недоступны.\nПожалуйста, подожди пару минут и попробуй снова.",
    "The gate is temporarily unavailable.\nPlease wait a couple of minutes and try again.",
)


def format_error_card(info: dict, for_owner: bool, streak: int = 0) -> str:
    uncertain = bool(_open_attempt.get("tap_attempted"))
    if not for_owner:
        lines = [_tr("🔴 <b>Результат пока неизвестен</b>", "🔴 <b>Outcome unknown</b>") if uncertain else _tr("🔴 <b>Не получилось отправить команду</b>", "🔴 <b>Could not send the command</b>"), "",
                 _tr(
                     "Команда могла выполниться. Проверь ворота перед повторным нажатием.",
                     "The command may have gone through. Check the gate before tapping again.",
                 ) if uncertain else _tr(
                     "Сервис открытия временно недоступен. Попробуй немного позже.",
                     "The gate service is temporarily unavailable. Please try again later.",
                 )]
        if streak >= FAIL_STREAK_CONTACT:
            lines += ["", _tr("Если доступ нужен сейчас, свяжись с владельцем: ", "If you need access now, contact the owner: ") + html.escape(OWNER_CONTACT)]
        return "\n".join(lines)
    lines = [_tr("<b>{} · Сбой открытия</b>", "<b>{} · Gate command failed</b>").format(html.escape(GATE_NAME)), "🔴 <b>" + html.escape(info["title"]) + "</b>", "",
             _tr("<b>Причина</b>", "<b>Cause</b>"), html.escape(info["cause"]), "",
             _tr("<b>Следующее действие</b>", "<b>What to do next</b>"), html.escape(info["hint"]), "",
             _tr("Граница отправки · ", "Command dispatch · ") + (_tr("пройдена; выполнение команды не исключено", "attempted, the command may have gone through") if uncertain else _tr("не пройдена; тап не отправлен", "not attempted, no tap sent"))]
    if info.get("details"):
        lines += ["", _tr("<b>Технические детали</b>", "<b>Technical details</b>"), "<code>" + html.escape(str(info["details"])[:900]) + "</code>"]
    return "\n".join(lines)


# Для каких ошибок есть смысл снимать экран (эмулятор при этом отвечает)
_SCREENSHOT_KINDS = {"app_not_started", "app_stuck_loading", "app_error_dialog",
                     "app_crashed", "android_not_ready", "generic"}
_last_fail: dict = {"info": None, "png": None, "who": ""}


def capture_screen_png() -> bytes | None:
    """Скриншот экрана эмулятора в памяти (для владельца). None — не удалось."""
    try:
        r = subprocess.run([ADB_PATH, "-s", DEVICE_ADDRESS, "exec-out", "screencap", "-p"],
                           capture_output=True, timeout=10)
        if r.returncode == 0 and len(r.stdout) > 1000 and r.stdout[:4] == b"\x89PNG":
            return r.stdout
    except Exception as e:
        log.warning("Не удалось снять скриншот для отчёта об ошибке: %s", e)
    return None


_ERROR_DIALOG_MARKERS = ("Application Error", "Application Not Responding", "isn't responding",
                         "has stopped", "keeps stopping")


def get_focus_window() -> str | None:
    """Строка mCurrentFocus из dumpsys window — какое окно сейчас в фокусе (None — не удалось узнать)."""
    try:
        out = subprocess.run(
            [ADB_PATH, "-s", DEVICE_ADDRESS, "shell", "dumpsys", "window"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=ADB_TIMEOUT,
        ).stdout
    except Exception:
        return None
    for line in out.splitlines():
        if "mCurrentFocus" in line:
            return line.strip()
    return None


def has_error_dialog(focus: str | None) -> bool:
    return bool(focus) and any(m.lower() in focus.lower() for m in _ERROR_DIALOG_MARKERS)


def is_screen_loading() -> bool | None:
    """True — на экране крутится индикатор загрузки (ProgressBar); False — нет; None — не удалось
    проверить (например, uiautomator не может снять экран из-за анимации). None НЕ считается ошибкой."""
    try:
        r = subprocess.run(
            [ADB_PATH, "-s", DEVICE_ADDRESS, "shell", "uiautomator", "dump", "/dev/tty"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
    except Exception:
        return None
    if "<hierarchy" not in r.stdout:
        return None
    return "android.widget.ProgressBar" in r.stdout


BAR = "┈┈┈┈┈┈┈┈┈┈┈┈┈┈"
OPEN_OK_PREFIX = _tr("✅ <b>Ворота открыты", "✅ <b>Open command sent")   # признак успешной отправки команды


def greeting_by_time() -> str:
    h = datetime.now().hour
    if 5 <= h < 12:
        return _tr("🌅 Доброе утро!", "🌅 Good morning!")
    if 12 <= h < 17:
        return _tr("☀️ Добрый день!", "☀️ Good afternoon!")
    if 17 <= h < 23:
        return _tr("🌆 Хорошего вечера!", "🌆 Have a good evening!")
    return _tr("🌙 Доброй ночи!", "🌙 Good night!")


def success_text(who: str) -> str:
    return (f"{OPEN_OK_PREFIX}</b>\n"
            f"{html.escape(GATE_NAME)} · {datetime.now().strftime('%H:%M')}\n"
            f"{greeting_by_time()}")


def invalidate_health(state: str = "unknown", detail: str = "") -> None:
    global _health_state
    _health_generation["v"] += 1
    _health_state = {"state": state, "checked_at": time.monotonic(), "detail": detail}
    _palgate_status_cache["running"] = None


def health_is_fresh(snapshot: dict | None = None) -> bool:
    snapshot = _health_state if snapshot is None else snapshot
    checked = snapshot.get("checked_at", 0.0)
    return bool(checked and time.monotonic() - checked <= HEALTH_CACHE_TTL)


def _xml_button_ready(root) -> bool:
    """Нужные ворота и доступная кнопка, чья область содержит координату тапа.

    Без настоящего дерева не угадываем resource-id. Владелец может уточнить
    gate_button_text / gate_button_resource_id в config.json.
    """
    nodes = list(root.iter("node"))
    def visible(n):
        return n.get("visible-to-user", "true") != "false"
    labels = " ".join(n.get("text", "") + " " + n.get("content-desc", "")
                      for n in nodes if visible(n))
    if GATE_NAME.casefold() not in labels.casefold():
        return False
    parents = {child: parent for parent in root.iter() for child in parent}
    for n in nodes:
        if not visible(n) or n.get("package", PALGATE_PACKAGE) != PALGATE_PACKAGE:
            continue
        ancestor = n
        while ancestor is not None and ancestor.get("enabled", "true") != "false":
            ancestor = parents.get(ancestor)
        if ancestor is not None:
            continue
        if GATE_BUTTON_TEXT and GATE_BUTTON_TEXT.casefold() not in (
                n.get("text", "") + " " + n.get("content-desc", "")).casefold():
            continue
        if GATE_BUTTON_RESOURCE_ID and n.get("resource-id") != GATE_BUTTON_RESOURCE_ID:
            continue
        target = n
        while target is not None:
            if target.get("enabled", "true") == "false":
                break
            bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", target.get("bounds", ""))
            if bounds and target.get("clickable") == "true":
                x1, y1, x2, y2 = map(int, bounds.groups())
                if x1 <= X_TAP < x2 and y1 <= Y_TAP < y2:
                    return True
                break
            target = parents.get(target)
    return False


def _publish_gate_health(snapshot: dict) -> dict:
    global _health_state
    _loading_since["ts"] = snapshot.get("loading_since")
    _health_state = snapshot
    return snapshot


def probe_gate_health(publish: bool = True) -> dict:
    """Полная блокирующая проверка. Вызывать в потоке.

    publish=False — пассивный read-only проход без записи общего снимка.
    Прямой publish=True используется под gate_lock при подготовке открытия.

    checked_at — начало, а не конец проверки: медленный/зависший adb не делает
    устаревшие наблюдения «свежими». Ничего не тапает и не перезапускает.
    """
    loading_since = _loading_since["ts"]
    snapshot = {"state": "unknown", "checked_at": time.monotonic(),
                "emulator": False, "booted": False, "running": False,
                "focused": False, "screen_verified": None, "detail": ""}
    def finish(state, detail=""):
        snapshot.update(state=state, detail=detail, completed_at=time.monotonic(), loading_since=loading_since)
        return _publish_gate_health(snapshot) if publish else snapshot
    try:
        result = subprocess.run([ADB_PATH, "devices"], capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=8)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "adb devices failed")
        device = next((line.split()[1] for line in result.stdout.splitlines()
                       if len(line.split()) >= 2 and line.split()[0] == DEVICE_ADDRESS), None)
        if device != "device" and ":" in DEVICE_ADDRESS:
            # TCP connect только при потере связи, не на каждое открытие.
            subprocess.run([ADB_PATH, "connect", DEVICE_ADDRESS], capture_output=True, timeout=8)
            result = subprocess.run([ADB_PATH, "devices"], capture_output=True, text=True, timeout=8)
            device = next((line.split()[1] for line in result.stdout.splitlines()
                           if len(line.split()) >= 2 and line.split()[0] == DEVICE_ADDRESS), None)
        if device is None:
            return finish("emulator_down", _tr("Устройство не найдено в adb devices", "Device not listed by adb devices"))
        if device != "device":
            return finish("emulator_offline", _tr("Состояние устройства: ", "Device state: ") + device)
        snapshot["emulator"] = True
        # Один shell вместо отдельных getprop / pidof / dumpsys.
        command = ("getprop sys.boot_completed; echo __GATE_PID__; "
                   f"pidof {PALGATE_PACKAGE}; echo __GATE_FOCUS__; dumpsys window")
        result = subprocess.run([ADB_PATH, "-s", DEVICE_ADDRESS, "shell", command],
                                capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=8)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "adb shell failed")
        boot, sep, rest = result.stdout.partition("__GATE_PID__")
        pid, focus_sep, windows = rest.partition("__GATE_FOCUS__")
        if not sep or not focus_sep:
            return finish("adb_timeout", _tr("Неполный ответ проверки Android", "Incomplete response from the Android check"))
        snapshot["booted"] = boot.strip() == "1"
        if not snapshot["booted"]:
            return finish("android_not_ready", "sys.boot_completed != 1")
        snapshot["running"] = bool(re.fullmatch(r"\d+(?:\s+\d+)*", pid.strip()))
        if not snapshot["running"]:
            loading_since = None
            return finish("app_not_started", _tr("Процесс PalGate отсутствует", "PalGate process not found"))
        focus = next((line.strip() for line in windows.splitlines() if "mCurrentFocus" in line), "")
        snapshot["focus"] = focus
        if has_error_dialog(focus):
            return finish("app_error_dialog", focus)
        snapshot["focused"] = PALGATE_PACKAGE in focus
        if not snapshot["focused"]:
            loading_since = None
            return finish("app_background", focus or _tr("mCurrentFocus не получен", "Android did not return mCurrentFocus"))
        try:
            # Файл вместо /dev/tty: этот способ работает и без TTY у adb shell.
            # У каждого прохода своё имя; старое дерево не может попасть в результат.
            dump_path = "/sdcard/gate_bot_ui_" + secrets.token_hex(6) + ".xml"
            command = (f"rm -f {dump_path}; uiautomator dump --compressed {dump_path} "
                       f">/dev/null 2>&1 && cat {dump_path}; rm -f {dump_path}")
            xml_result = subprocess.run(
                [ADB_PATH, "-s", DEVICE_ADDRESS, "shell", command],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=HEALTH_UI_TIMEOUT)
            start = xml_result.stdout.find("<hierarchy")
            end = xml_result.stdout.rfind("</hierarchy>")
            root = ET.fromstring(xml_result.stdout[start:end + len("</hierarchy>")]) if start >= 0 and end >= 0 else None
        except (subprocess.TimeoutExpired, ET.ParseError):
            root = None
        if root is None:
            loading_since = None
            state = "ready_limited" if ALLOW_COORDINATE_FALLBACK else "screen_unverified"
            return finish(state, _tr(
                "Режим управления по координатам; распознавание элементов недоступно",
                "Using coordinates because screen element detection is unavailable",
            ) if ALLOW_COORDINATE_FALLBACK
                          else _tr(
                              "Распознавание элементов экрана недоступно",
                              "Screen element detection is unavailable",
                          ))
        nodes = [n for n in root.iter("node") if n.get("visible-to-user", "true") != "false"]
        if any("ProgressBar" in n.get("class", "") for n in nodes):
            now = time.monotonic()
            if loading_since is None:
                loading_since = now
            stuck = now - loading_since >= HEALTH_LOADING_STUCK
            return finish("app_stuck_loading" if stuck else "loading", _tr("На экране ProgressBar", "A ProgressBar is visible"))
        loading_since = None
        if not _xml_button_ready(root):
            # Некоторые экраны рисуются одним canvas: дерево есть, но подписей
            # нет. Это та же ограниченная проверка, что и недоступный XML.
            has_labels = any((n.get("text", "") + n.get("content-desc", "")).strip() for n in nodes)
            if not has_labels and not (GATE_BUTTON_TEXT or GATE_BUTTON_RESOURCE_ID):
                state = "ready_limited" if ALLOW_COORDINATE_FALLBACK else "screen_unverified"
                return finish(state, _tr(
                    "Режим управления по координатам; экран не отдаёт подписи элементов",
                    "Using coordinates because the screen provides no element labels",
                ) if ALLOW_COORDINATE_FALLBACK
                              else _tr("Экран не отдаёт подписи элементов", "The screen provides no element labels"))
            snapshot["screen_verified"] = False
            return finish("wrong_screen", _tr("Нет подтверждённой кнопки ворот в точке тапа", "No confirmed gate button at the tap coordinates"))
        snapshot["screen_verified"] = True
        return finish("ready")
    except FileNotFoundError as e:
        return finish("adb_missing", str(e))
    except subprocess.TimeoutExpired as e:
        return finish("adb_timeout", str(e))
    except Exception as e:
        return finish("generic", _clean_details(e))


async def device_worker(func, *args):
    """Отмена async-задачи не освобождает Android-лок раньше живого потока."""
    worker = asyncio.create_task(asyncio.to_thread(func, *args))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        # to_thread нельзя остановить cancel(): дожидаемся завершения I/O,
        # прежде чем вызывающий код выйдет из async with gate_lock.
        try:
            await worker
        finally:
            raise


async def refresh_gate_health() -> dict:
    """Один read-only проход на всех; устаревший результат не затирает открытие."""
    requested_at = time.monotonic()
    async with health_scan_lock:
        if _health_state.get("completed_at", 0) >= requested_at:
            return _health_state
        if (gate_lock.locked() or _open_attempt["uid"] is not None
                or _maintenance_pending["v"]):
            return _health_state
        generation = _health_generation["v"]
        snapshot = await device_worker(probe_gate_health, False)
        # Пока adb работал, могли отправить тап, отменить/перезапустить систему.
        # Такой снимок не доказывает её текущее состояние.
        if (generation != _health_generation["v"] or gate_lock.locked()
                or _open_attempt["uid"] is not None or _maintenance_pending["v"]):
            return _health_state
        return _publish_gate_health(snapshot)


def _health_error(snapshot: dict) -> GateError:
    state = snapshot["state"]
    if state in ("ready", "ready_limited", "unknown", "recovering"):
        state = "screen_unverified"
    return GateError(state, snapshot.get("detail", ""))


def _send_gate_tap(uid: int | None) -> None:
    # Та же короткая блокировка у отмены: после перехода границы отправки
    # никогда не обещаем «отменено» и не разрешаем немедленный повтор.
    with _tap_guard:
        if uid is not None and cancel_flags.get(uid):
            raise OperationCancelled()
        _open_attempt["tap_attempted"] = True
        previous_ts = _last_successful_open_ts["ts"]
        _last_successful_open_ts["ts"] = time.monotonic()
        try:
            proc = subprocess.Popen(
                [ADB_PATH, "-s", DEVICE_ADDRESS, "shell", "input", "tap", str(X_TAP), str(Y_TAP)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        except OSError:
            # Popen не создал процесс — команда заведомо не отправлялась.
            _open_attempt["tap_attempted"] = False
            _last_successful_open_ts["ts"] = previous_ts
            raise
    try:
        _, stderr = proc.communicate(timeout=ADB_TIMEOUT)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise GateError("adb_timeout", _tr(
            "Ответ на тап не получен; команда могла выполниться, повтор не отправлялся",
            "No response to the tap. The command may have gone through, so the bot did not retry.",
        ))
    if proc.returncode:
        raise RuntimeError(_tr("adb ошибка: ", "adb error: ") + stderr.strip())


def open_gate(who: str = _tr("консоль", "console"), uid: int | None = None) -> str:
    """Подготовить экран и отправить ровно один тап. Постпроверка — отдельно.

    Свежая доказанная готовность: один adb input tap. Никаких повторов тапа
    при таймауте: фактическое выполнение команды в этом случае неизвестно.
    """
    def check_cancelled():
        if uid is not None and cancel_flags.get(uid):
            raise OperationCancelled()
    try:
        check_cancelled()
        snapshot = _health_state
        fast_ready = health_is_fresh(snapshot) and snapshot["state"] == "ready"
        age = time.monotonic() - snapshot.get("checked_at", 0.0)
        light_check = ((snapshot["state"] == "ready_limited" and ALLOW_COORDINATE_FALLBACK and age <= HEALTH_CACHE_TTL)
                       or (snapshot["state"] in ("ready", "ready_limited") and age <= HEALTH_LIGHT_TTL))
        if not fast_ready and light_check:
            running, focus = read_runtime_state()
            fast_ready = running is True and focus is not None and PALGATE_PACKAGE in focus and not has_error_dialog(focus)
        if not fast_ready:
            snapshot = probe_gate_health()
            check_cancelled()
            if snapshot["state"] in ("app_not_started", "app_background"):
                launch_palgate(uid=uid)
                deadline = time.monotonic() + WAIT_AFTER_OPEN
                while time.monotonic() < deadline:
                    check_cancelled()
                    time.sleep(POLL_INTERVAL)
                    snapshot = probe_gate_health()
                    if snapshot["state"] not in ("app_not_started", "app_background", "loading", "wrong_screen", "screen_unverified"):
                        break
            elif snapshot["state"] == "loading":
                deadline = time.monotonic() + LOADING_MAX_WAIT
                while snapshot["state"] == "loading" and time.monotonic() < deadline:
                    check_cancelled()
                    time.sleep(POLL_INTERVAL)
                    snapshot = probe_gate_health()
            if snapshot["state"] not in ("ready", "ready_limited"):
                raise _health_error(snapshot)
            if snapshot["state"] == "ready_limited":
                log.debug("Открытие в режиме управления по координатам")
        check_cancelled()
        if DEBUG_SCREENSHOTS:
            save_debug_screenshot("before_tap")
        check_cancelled()
        _send_gate_tap(uid)
        if DEBUG_SCREENSHOTS:
            save_debug_screenshot("after_tap")
        # Историю пишет event loop, не рабочий поток: нет гонок JSON с админкой.
        return success_text(who)
    except OperationCancelled:
        return _tr("✖️ <b>Открытие отменено</b>", "✖️ <b>Opening canceled</b>")
    except Exception as e:
        info = explain_error(e)
        invalidate_health(info["kind"], info["details"])
        log.error("Ошибка открытия [%s]: %s", info["kind"], e)
        _last_fail.update(info=info, who=who, png=None)
        streak = 0
        if uid is not None:
            streak = _fail_streak[uid] = _fail_streak.get(uid, 0) + 1
        return format_error_card(info, for_owner=(uid is None or uid == OWNER_ID), streak=streak)


def read_runtime_state() -> tuple[bool | None, str | None]:
    """Процесс и активное окно одним adb shell; без загрузки дерева экрана."""
    try:
        result = subprocess.run(
            [ADB_PATH, "-s", DEVICE_ADDRESS, "shell",
             f"pidof {PALGATE_PACKAGE}; echo __GATE_FOCUS__; dumpsys window"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3)
        pid, sep, windows = result.stdout.partition("__GATE_FOCUS__")
        running = bool(re.fullmatch(r"\d+(?:\s+\d+)*", pid.strip())) if sep and result.returncode == 0 else None
        focus = next((line.strip() for line in windows.splitlines() if "mCurrentFocus" in line), None)
    except Exception:
        running, focus = None, None
    return running, focus


def post_tap_health() -> dict | None:
    """Постпроверка приложения; положение физических ворот она не определяет."""
    running, focus = read_runtime_state()
    if running is False:
        error = GateError("app_crashed", _tr("Процесс PalGate исчез после команды", "The PalGate process ended after the command"))
    elif running is None or focus is None:
        error = GateError("adb_timeout", _tr(
            "Не удалось проверить состояние после команды; повтор не отправлялся",
            "Could not check the app after the command. The bot did not retry.",
        ))
    elif has_error_dialog(focus):
        error = GateError("app_error_dialog", focus)
    elif PALGATE_PACKAGE not in focus:
        error = GateError("app_background", focus)
    else:
        return None
    info = explain_error(error)
    invalidate_health(info["kind"], info["details"])
    _last_fail.update(info=info, who="", png=None)
    return info


# ============================================================
# Telegram-бот
# ============================================================

OPEN_BUTTON_TEXT = _tr("🚪 Открыть {}", "🚪 Open {}").format(GATE_NAME)
STATUS_BUTTON_TEXT = _tr("📊 Статус", "📊 Status")
ADMIN_BUTTON_TEXT = _tr("⚙️ Админка", "⚙️ Admin panel")
MOD_BUTTON_TEXT = _tr("🛡 Модерация", "🛡 Moderation")
STATS_BUTTON_TEXT = _tr("📈 Статистика", "📈 Statistics")


def main_keyboard(user_id: int):
    """Кнопки внизу вместо обычной клавиатуры. Подробности бот присылает в чат."""
    rows = [[_kbutton(OPEN_BUTTON_TEXT, "success")]]
    if user_id == OWNER_ID:
        rows += [[KeyboardButton(STATUS_BUTTON_TEXT), KeyboardButton(STATS_BUTTON_TEXT)],
                 [KeyboardButton(ADMIN_BUTTON_TEXT)]]
    else:
        rows.append([KeyboardButton(STATUS_BUTTON_TEXT),
                     KeyboardButton(SUB_BUTTON_TEXT if sub_active(user_id) else SUB_BUY_BUTTON_TEXT)])
        if is_admin(user_id):
            rows.append([KeyboardButton(MOD_BUTTON_TEXT)])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True, one_time_keyboard=False,
                               is_persistent=True, input_field_placeholder=_tr("Выбери действие кнопками ниже", "Choose an action below"))


async def _drop_reply_keyboard(bot, chat_id: int) -> None:
    """Один раз убирает старую нижнюю клавиатуру у тех, у кого она осталась с прошлой версии."""
    try:
        msg = await bot.send_message(chat_id=chat_id, text="⌛", reply_markup=ReplyKeyboardRemove())
        await msg.delete()
    except Exception:
        pass


WELCOME_TEXT = (
    _tr(
        "👋 <b>Привет!</b>\nЭто бот открытия ворот <b>{}</b>.\n{}\n🚪 Кнопка <b>«Открыть {}»</b> внизу — "
        "нажми, и ворота откроются\n📊 <b>Статус</b> — проверить, всё ли работает\n💳 <b>Подписка</b> — срок "
        "доступа и оплата",
        "👋 <b>Welcome!</b>\nUse this bot to open the <b>{}</b> gate.\n{}\n🚪 Tap <b>Open {}</b> below to open"
        " the gate\n📊 <b>Status</b> — check that everything is working\n💳 <b>Subscription</b> — check your "
        "access period and pay",
    ).format(GATE_NAME, BAR, GATE_NAME)
)
WELCOME_TEXT_OWNER = (
    _tr(
        "👋 <b>Привет!</b>\nЭто бот открытия ворот <b>{}</b>.\n{}\n🚪 Кнопка <b>«Открыть {}»</b> внизу — "
        "нажми, и ворота откроются\n📊 <b>Статус</b> — проверить, всё ли работает",
        "👋 <b>Welcome!</b>\nUse this bot to open the <b>{}</b> gate.\n{}\n🚪 Tap <b>Open {}</b> below to open"
        " the gate\n📊 <b>Status</b> — check that everything is working",
    ).format(GATE_NAME, BAR, GATE_NAME)
)

HELP_TEXT = (
    _tr(
        "📖 <b>Справка</b>\n{}\n/start — показать кнопки внизу экрана\n/status — проверить, работает ли всё\n"
        "/history — последние открытия ворот (у владельца — статистика)\n💳 Подписка — статус и оплата "
        "(кнопка внизу)\n/whoami — узнать свой Telegram ID\n/help — эта справка\n\n👑 <b>Только для "
        "владельца</b>\n{}\n📈 Статистика — кто и когда открывал ворота (кнопка внизу, или /stats)\n/admin — "
        "панель управления (кнопки)\n/adduser ID_или_@username — дать доступ\n/removeuser ID_или_@username "
        "— забрать доступ\n/users — список пользователей\n/sub ID_или_@username +30 | -7 | 25.12.2026 | "
        "free | off — подписка вручную\n/setqr ссылка — QR MBank для оплаты\n/setprice 150 30 — цена и срок"
        " (дни)\n/setpay — подпись получателя вручную\n/restartld — полный перезапуск LDPlayer, если "
        "эмулятор завис\n/restart — перезапустить бота (например, после обновления кода)",
        "📖 <b>Help</b>\n{}\n/start — show the buttons at the bottom of the screen\n/status — check that "
        "everything is working\n/history — recent gate commands (statistics for the owner)\n💳 Subscription "
        "— check your status and pay using the button below\n/whoami — see your Telegram ID\n/help — show "
        "this guide\n\n👑 <b>Owner only</b>\n{}\n📈 Statistics — see who opened the gate and when (button below"
        " or /stats)\n/admin — open the admin panel\n/adduser ID_or_@username — grant access\n/removeuser "
        "ID_or_@username — revoke access\n/users — list users\n/sub ID_or_@username +30 | -7 | 25.12.2026 |"
        " free | off — manage a subscription manually\n/setqr URL — set the MBank payment QR code\n"
        "/setprice 150 30 — set the price and duration in days\n/setpay — enter the recipient name "
        "manually\n/restartld — restart LDPlayer if the emulator stops responding\n/restart — restart the "
        "bot, for example after a code update",
    ).format(BAR, BAR)
)


def user_display_name(user) -> str:
    name = user.full_name or _tr("Без имени", "Unnamed user")
    if user.username:
        name += f" (@{user.username})"
    return name


def remember_username(user) -> None:
    """Запоминаем @username по ID при каждом контакте с пользователем —
    это единственный способ потом отобразить его в списке по логину,
    Telegram Bot API не даёт узнать username по ID напрямую."""
    if user.username and known_usernames.get(user.id) != user.username:
        known_usernames[user.id] = user.username
        save_users(allowed_users, blocked_users, pending_usernames, known_usernames)
    full = (getattr(user, "full_name", None) or " ".join(
        p for p in (getattr(user, "first_name", None), getattr(user, "last_name", None)) if p)).strip()
    if full and known_names.get(user.id) != full:
        known_names[user.id] = full
        _save_names()


def resolve_username_to_id(username: str) -> int | None:
    uname = username.lstrip("@").lower()
    for uid, stored in known_usernames.items():
        if stored.lower() == uname:
            return uid
    return None


def display_name_for(uid: int) -> str:
    """Имя из профиля Telegram; если его нет — @username; если и его нет — ID."""
    name = known_names.get(uid)
    if name:
        return name
    uname = known_usernames.get(uid)
    return f"@{uname}" if uname else f"ID {uid}"


def display_name_html(uid: int) -> str:
    """Кликабельное имя для HTML-сообщений бота: ведёт в профиль пользователя."""
    return f'<a href="tg://user?id={int(uid)}">{html.escape(display_name_for(uid))}</a>'


async def refresh_unknown_usernames(bot) -> None:
    """Активно спрашивает Telegram username по ID для тех, кого бот ещё не знает
    по логину (например, добавили давно, до появления этой фичи). Работает только
    для тех, кто уже хоть раз писал боту — иначе Telegram не отдаёт chat по ID."""
    changed = False
    names_changed = False
    for uid in (allowed_users | blocked_users) - (set(known_usernames) & set(known_names)):
        try:
            chat = await bot.get_chat(uid)
            if chat.username and uid not in known_usernames:
                known_usernames[uid] = chat.username
                changed = True
            full = (chat.full_name or "").strip()
            if full and uid not in known_names:
                known_names[uid] = full
                names_changed = True
        except Exception as e:
            log.debug("Не удалось получить профиль для %s: %s", uid, e)
    if changed:
        save_users(allowed_users, blocked_users, pending_usernames, known_usernames)
    if names_changed:
        _save_names()


def parse_identifier(identifier: str) -> tuple[str, str] | tuple[str, int]:
    """Разбирает то, что ввёл владелец: @username / просто username / числовой ID.
    Общая логика для add_user_identifier() и removeuser(), чтобы не дублировать
    один и тот же if/else в двух местах.
    Возвращает ('username', normalized_lowercase_name) или ('id', int)."""
    identifier = identifier.strip()
    if identifier.startswith("@") or not identifier.lstrip("-").isdigit():
        return "username", identifier.lstrip("@").lower()
    return "id", int(identifier)


def add_user_identifier(identifier: str) -> str:
    """Добавляет пользователя по @username или по числовому ID.
    Если это username и человек уже писал боту раньше — доступ выдаётся сразу.
    Если ещё не писал — уходит в лист ожидания и активируется автоматически
    первым же его /start (см. start())."""
    kind, value = parse_identifier(identifier)

    if kind == "username":
        uname = value
        if not uname:
            return _tr(
                "Некорректный ввод. Пришли @username или числовой ID.",
                "Invalid input. Send a @username or a numeric ID.",
            )

        existing_id = resolve_username_to_id(uname)
        if existing_id is not None:
            if existing_id in blocked_users:
                return _tr(
                    "⚠️ Пользователь @{} заблокирован. Сначала разблокируй в админ-панели.",
                    "⚠️ @{} is blocked. Unblock this user in the admin panel first.",
                ).format(uname)
            allowed_users.add(existing_id)
            pending_usernames.discard(uname)
            save_users(allowed_users, blocked_users, pending_usernames, known_usernames)
            log.info("Добавлен пользователь @%s (id=%s)", uname, existing_id)
            return _tr("✅ Пользователь @{} добавлен.", "✅ Added @{}.").format(uname)

        pending_usernames.add(uname)
        save_users(allowed_users, blocked_users, pending_usernames, known_usernames)
        log.info("Пользователь @%s добавлен в лист ожидания", uname)
        return (_tr(
            "⏳ @{} ещё не писал боту, поэтому его Telegram ID неизвестен Telegram API.\nДобавил в лист "
            "ожидания — доступ откроется автоматически, как только он нажмёт /start.",
            "⏳ @{} has not contacted the bot yet, so the Telegram API cannot provide their ID.\nThey are on "
            "the waiting list and will get access automatically when they send /start.",
        ).format(uname))

    new_id = value
    if new_id in blocked_users:
        return _tr(
            "⚠️ Пользователь <code>{}</code> заблокирован. Сначала разблокируй в админ-панели.",
            "⚠️ User <code>{}</code> is blocked. Unblock this user in the admin panel first.",
        ).format(new_id)
    allowed_users.add(new_id)
    save_users(allowed_users, blocked_users, pending_usernames, known_usernames)
    log.info("Добавлен пользователь %s", new_id)
    return _tr("✅ Пользователь <code>{}</code> добавлен.", "✅ Added user <code>{}</code>.").format(new_id)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    user_id = user.id
    remember_username(user)
    if user_id in blocked_users:
        return

    if context.args and context.args[0].lower() in ("open", "gate", "go") and user_id in allowed_users:
        await handle_open_button(update, context)   # ярлык с главного экрана: как нажатие большой кнопки
        return

    if user_id not in allowed_users:
        uname = (user.username or "").lower()
        if uname and uname in pending_usernames:
            pending_usernames.discard(uname)
            allowed_users.add(user_id)
            save_users(allowed_users, blocked_users, pending_usernames, known_usernames)
            log.info("Доступ по @%s подтверждён автоматически (id=%s)", uname, user_id)
            await reply_clean(update, context, _tr(
                "✅ Доступ подтверждён!\nВладелец уже добавил тебя по @username.",
                "✅ Access granted!\nThe owner already added you by @username.",
            ))
            # проваливаемся дальше, чтобы сразу показать приветствие и кнопки
        elif user_id in pending_requests:
            await reply_clean(update, context,
                _tr(
                    "⏳ Заявка уже отправлена владельцу.\nЖди подтверждения — я напишу, как только он ответит.",
                    "⏳ The owner already has your request.\nI’ll let you know as soon as they respond.",
                )
            )
            return
        else:
            pending_requests.add(user_id)
            _handled_requests.pop(user_id, None)
            await reply_clean(update, context,
                _tr(
                    "📨 <b>Заявка на доступ отправлена владельцу</b>\nЖди подтверждения — я напишу, как только он "
                    "ответит.\n\nТвой ID: <code>{}</code>",
                    "📨 <b>Access request sent to the owner</b>\nI’ll let you know as soon as they respond.\n\nYour ID: "
                    "<code>{}</code>",
                ).format(user_id),
                parse_mode=ParseMode.HTML,
            )
            for staff_id in _staff_ids():
                try:
                    req_msg = await context.bot.send_message(
                        chat_id=staff_id,
                        text=(
                            _tr(
                                "🙋 <b>Запрос доступа</b>\n{}\nID: <code>{}</code>",
                                "🙋 <b>Access request</b>\n{}\nID: <code>{}</code>",
                            ).format(user_display_name(user), user_id)
                        ),
                        parse_mode=ParseMode.HTML,
                        reply_markup=_style_markup(InlineKeyboardMarkup([[
                            InlineKeyboardButton(_tr("✅ Разрешить", "✅ Approve"), callback_data=f"req:approve:{user_id}"),
                            InlineKeyboardButton(_tr("❌ Отклонить", "❌ Decline"), callback_data=f"req:reject:{user_id}"),
                        ]])),
                    )
                    await _replace_owner_msg(context.bot, f"req:{user_id}", req_msg, chat_id=staff_id)
                except Exception as e:
                    log.error("Не удалось отправить заявку %s: %s", staff_id, e)
            return

    await _show_home(update, context)


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if uid in blocked_users or uid not in allowed_users:
        await reply_clean(update, context, _tr(
            "<b>Доступ к воротам</b>\nОтправь /start, чтобы передать заявку владельцу.",
            "<b>Gate access</b>\nSend /start to request access from the owner.",
        ), parse_mode=ParseMode.HTML)
        return
    text = (_tr(
        "<b>{} · Как пользоваться</b>\n\n<b>Открыть ворота</b>\nНажми большую кнопку внизу. Подтверждение "
        "отправки появится в этом чате.\n\n<b>Проверить доступ</b>\n«Статус» показывает готовность сервиса. "
        "«Подписка» — срок и продление.\n\n<b>Личный кабинет</b>\n«Панель» возле поля ввода открывает Mini "
        "App: доступ, подписка и твоя история.\n\n/start — вернуть нижние кнопки\n/history — твои последние "
        "команды\n/whoami — твой Telegram ID\n/shortcut — ярлык «Открыть ворота» на главный экран",
        "<b>{} · How to use the bot</b>\n\n<b>Open the gate</b>\nTap the large button below. This chat will "
        "confirm when the command is sent.\n\n<b>Check your access</b>\nStatus shows whether the service is "
        "ready. Subscription shows when your access expires and how to renew it.\n\n<b>Your account</b>\nTap"
        " Panel next to the message field to open the Mini App and see your access, subscription and "
        "history.\n\n/start — restore the buttons at the bottom\n/history — see your recent commands\n/whoami"
        " — see your Telegram ID\n/shortcut — add an Open gate shortcut to your home screen",
    ).format(html.escape(GATE_NAME)))
    if _features.get("geo"):
        text += (_tr(
            "\n\n<b>Подсказка у ворот</b>\nПоделись «живой» геопозицией в этом чате — когда подъедешь, бот сам "
            "предложит открыть ворота одной кнопкой.",
            "\n\n<b>Nearby gate reminder</b>\nShare your live location in this chat. When you approach the gate,"
            " the bot will offer to open it with one tap.",
        ))
    if uid == OWNER_ID:
        text += (_tr(
            "\n\n<b>Для владельца</b>\n/admin — пользователи, платежи и обновление\n/status — состояние "
            "устройства и сервисов\n/miniapp — проверить подключение панели\n/chatstyle native — текст Telegram"
            "\n/chatstyle cards — графические карточки\n/restartld — перезапуск LDPlayer\n/restart — перезапуск "
            "бота\n/setgate — точка ворот для подсказки «Вы рядом»\n/weekly — недельная сводка сейчас",
            "\n\n<b>For the owner</b>\n/admin — manage users, payments and updates\n/status — check the device "
            "and services\n/miniapp — check the panel connection\n/chatstyle native — use Telegram text\n"
            "/chatstyle cards — use graphical cards\n/restartld — restart LDPlayer\n/restart — restart the bot\n"
            "/setgate — set the gate location for nearby reminders\n/weekly — get the weekly summary now",
        ))
    elif is_admin(uid):
        text += (_tr(
            "\n\n<b>Для администратора</b>\n/mod — заявки, пользователи и подписки\n/sub ID +30 — быстро продлить"
            " подписку\n/adduser — добавить пользователя",
            "\n\n<b>For administrators</b>\n/mod — manage requests, users and subscriptions\n/sub ID +30 — extend"
            " a subscription by 30 days\n/adduser — add a user",
        ))
    await reply_clean(update, context, text, parse_mode=ParseMode.HTML, reply_markup=main_keyboard(uid))


def _running_line(running: bool | None) -> str:
    if running is True:
        return _tr("🟢 <b>Работает</b>", "🟢 <b>Running</b>")
    if running is False:
        return _tr("🔴 <b>Не запущено</b>", "🔴 <b>Not running</b>")
    return _tr(
        "⚠️ <b>Не удалось проверить</b> (возможно, упал эмулятор)",
        "⚠️ <b>Check failed</b> (the emulator may have crashed)",
    )


def status_kb(uid: int | None = None) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(_tr("🔄 Обновить", "🔄 Refresh"), callback_data="scr:status"),
             InlineKeyboardButton(CLOSE_BUTTON_TEXT, callback_data="ack")]]
    return InlineKeyboardMarkup(rows)


_HEALTH_LABELS = {
    "ready": _tr("🟢 Готов к открытию", "🟢 Ready to open"),
    "ready_limited": _tr("🟢 Работает · управление по координатам", "🟢 Ready · using coordinates"),
    "unknown": _tr("🟡 Ожидается проверка", "🟡 Awaiting check"),
    "recovering": _tr("🟡 Восстанавливается", "🟡 Recovering"),
    "loading": _tr("🟡 Приложение загружается", "🟡 App loading"),
    "app_stuck_loading": _tr("🟠 Приложение зависло на загрузке", "🟠 App stuck on the loading screen"),
    "app_background": _tr("🟠 PalGate не на экране", "🟠 PalGate is not on screen"),
    "wrong_screen": _tr("🟠 Нужная кнопка не найдена", "🟠 Gate button not found"),
    "screen_unverified": _tr("🟠 Экран не удалось проверить", "🟠 Could not check the screen"),
    "app_error_dialog": _tr("🔴 Окно ошибки Android", "🔴 Android error dialog"),
    "app_not_started": _tr("🔴 PalGate не запущен", "🔴 PalGate is not running"),
    "app_crashed": _tr("🔴 PalGate закрылся", "🔴 PalGate closed"),
    "emulator_down": _tr("🔴 Эмулятор не отвечает", "🔴 Emulator not responding"),
    "emulator_offline": _tr("🔴 Эмулятор offline", "🔴 Emulator offline"),
    "adb_missing": _tr("⚠️ adb недоступен", "⚠️ adb unavailable"),
    "adb_timeout": _tr("⚠️ adb не отвечает", "⚠️ adb not responding"),
    "android_not_ready": _tr("🟡 Android загружается", "🟡 Android is starting"),
    "generic": _tr("🔴 Ошибка проверки", "🔴 Check failed"),
}


async def build_status_text(uid: int) -> str:
    gate = _status_gate_info()
    snapshot = dict(_health_state)
    busy = _open_attempt["uid"] is not None or _maintenance_pending["v"] or gate_lock.locked()
    fresh = health_is_fresh(snapshot)
    if busy:
        gate = dict(gate, title=_tr("Выполняется операция", "Operation in progress"), tone="blue",
                    hint=_tr(
                        "Дождись завершения. Повторный запрос открытия сейчас недоступен.",
                        "Please wait for the current operation to finish before requesting another opening.",
                    ))
    elif not fresh:
        gate = dict(gate, title=_tr("Нет свежих данных", "No recent data"), tone="amber",
                    hint=_tr(
                        "Готовность не подтверждена. Нажми «Обновить статус».",
                        "Readiness is unconfirmed. Tap “Refresh status”.",
                    ))
    details = []
    for key, label, yes, no in (
        ("emulator", _tr("Связь с устройством", "Device connection"), _tr("Есть", "Connected"), _tr("Нет связи", "Disconnected")),
        ("booted", "Android", _tr("Загружен", "Ready"), _tr("Не готов", "Not ready")),
        ("running", _tr("Приложение PalGate", "PalGate app"), _tr("Запущено", "Running"), _tr("Не запущено", "Not running")),
        ("focused", _tr("Экран PalGate", "PalGate screen"), _tr("Активен", "Active"), _tr("Не активен", "Inactive")),
        ("screen_verified", _tr("Кнопка ворот", "Gate button"), _tr("Распознана", "Detected"), _tr("Не найдена", "Not found")),
    ):
        value = snapshot.get(key)
        # Later checks are not performed when an earlier prerequisite fails.
        prerequisites = {"booted": ("emulator",), "running": ("emulator", "booted"),
                         "focused": ("emulator", "booted", "running"),
                         "screen_verified": ("emulator", "booted", "running", "focused")}
        checked = fresh and not any(snapshot.get(k) is not True for k in prerequisites.get(key, ()))
        status = (yes if value is True else no if value is False else _tr("Не проверена", "Not checked")) if checked else _tr("Нет свежих данных", "No recent data") if not fresh else _tr("Не проверено", "Not checked")
        if key == "screen_verified" and checked and value is None and snapshot.get("state") == "ready_limited":
            status = _tr("По координатам", "Using coordinates")
        tone = ("green" if value is True else "red" if value is False else "amber") if checked else "amber"
        details.append(dict(label=label, value=status, tone=tone))
    if uid == OWNER_ID:
        membership = dict(title=_tr("Полный доступ", "Full access"), tone="green", lines=[_tr("Владелец · без ограничения срока", "Owner · no expiration")])
    else:
        membership = _status_subscription_info(uid)
        details = []
    text = (_tr("<b>{} · Статус</b>\n\n<b>{}</b>\n{}\n{}", "<b>{} · Status</b>\n\n<b>{}</b>\n{}\n{}").format(html.escape(GATE_NAME), html.escape(gate['title']), html.escape(gate['hint']), html.escape(gate['checked']))
            + (_tr("\n\n<b>Система</b>\n", "\n\n<b>System</b>\n") + "\n".join(f"{r['label']}: {r['value']}" for r in details) if details else "")
            + _tr("\n\n<b>Доступ</b>\n{}\n", "\n\n<b>Access</b>\n{}\n").format(html.escape(membership['title']))
            + "\n".join(html.escape(line) for line in membership['lines'])
            + _tr(
                "\n\nФизическое положение ворот не отслеживается.",
                "\n\nThe bot cannot detect the gate’s physical position.",
            ))
    card = CardText(text, kind="status", gate=gate, details=details, membership=membership,
                    audience="owner" if uid == OWNER_ID else "user", access=_access_editorial(uid),
                    operations=_owner_dashboard_data() if uid == OWNER_ID else None,
                    screen_mode=(_tr(
                        "Режим по координатам: экран не подтверждает нужную кнопку.",
                        "Using coordinates because the screen does not confirm the gate button.",
                    ) if snapshot.get("state") == "ready_limited" else "") if uid == OWNER_ID else "")
    card.menu_uid = uid
    return card



def build_diagnostics_text(uid: int) -> str:
    if uid != OWNER_ID:
        return _tr("⛔ Диагностика доступна только владельцу.", "⛔ Only the owner can view diagnostics.")
    snap = dict(_health_state)
    fresh = health_is_fresh(snap)
    checked = snap.get("checked_at", 0.0)
    age = _tr("{} сек. назад", "{} s ago").format(int(max(0, time.monotonic() - checked))) if checked else _tr("не выполнялась", "never run")
    esc = lambda x: html.escape(str(x))
    lines = [_tr("💎 <b>{}</b> · Диагностика", "💎 <b>{}</b> · Diagnostics").format(esc(GATE_NAME)), "", _HEALTH_LABELS.get(snap.get("state"), _tr("🟡 Состояние не определено", "🟡 Status unknown")),
             _tr("<i>Проверка · ", "<i>Last check · ") + age + (_tr(" · данные устарели", " · outdated") if not fresh else "") + "</i>", ""]
    pre = {"booted": ("emulator",), "running": ("emulator", "booted"), "focused": ("emulator", "booted", "running"),
           "screen_verified": ("emulator", "booted", "running", "focused")}
    chain = []
    for key, label in (("emulator", _tr("ADB / устройство", "ADB / device")), ("booted", "Android"), ("running", _tr("Процесс PalGate", "PalGate process")),
                       ("focused", _tr("Активное окно", "Active window")), ("screen_verified", _tr("Кнопка ворот", "Gate button"))):
        ran = fresh and all(snap.get(k) is True for k in pre.get(key, ()))
        val = snap.get(key)
        icon = "▫️" if not ran else "✅" if val is True else "❌" if val is False else "▫️"
        chain.append(f"{icon} {esc(label)}")
    lines += ["<blockquote>" + "\n".join(chain) + "</blockquote>", "", _tr("<b>Параметры</b>", "<b>Settings</b>"),
              _tr("<blockquote>Режим · ", "<blockquote>Mode · ") + (_tr("координатный резерв разрешён", "coordinate fallback enabled") if ALLOW_COORDINATE_FALLBACK else _tr("только по распознаванию экрана", "screen detection only")) + "\n"
              + _tr("Тап · <code>", "Tap · <code>") + esc(f"{X_TAP}, {Y_TAP}") + _tr("</code>\nУстройство · <code>", "</code>\nDevice · <code>") + esc(DEVICE_ADDRESS)
              + _tr("</code>\nПакет · <code>", "</code>\nPackage · <code>") + esc(PALGATE_PACKAGE) + "</code></blockquote>"]
    if snap.get("focus"):
        lines += ["", _tr("<b>Активное окно</b>", "<b>Active window</b>"), "<code>" + esc(snap["focus"][:300]) + "</code>"]
    if snap.get("detail"):
        lines += ["", _tr("<b>Результат проверки</b>", "<b>Check result</b>"), "<code>" + esc(snap["detail"][:650]) + "</code>"]
    data = _owner_dashboard_data()
    lines += ["", f"📱 Mini App — {esc(data['tunnel'].lower())}", _tr("🔧 Неудачных восстановлений подряд: {}", "🔧 Consecutive failed recovery attempts: {}").format(data['recovery']),
              "", _tr(
                  "<i>Проверяется готовность приложения отправить команду. Датчика положения ворот нет.</i>",
                  "<i>This checks whether the app is ready to send a command. There is no gate position sensor.</i>",
              )]
    return "\n".join(lines)


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if uid in blocked_users or uid not in allowed_users:
        return
    # Check once, then deliver one final card. No cached card + background resend.
    await refresh_gate_health()
    if uid in blocked_users or uid not in allowed_users:
        return
    text = await build_status_text(uid)
    await reply_clean(update, context, text, parse_mode=ParseMode.HTML,
                      reply_markup=_section_keyboard(uid, "status"))


async def screen_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    uid = query.from_user.id
    if uid in blocked_users or uid not in allowed_users:
        await query.answer(_tr("Нет доступа.", "Access denied."), show_alert=True)
        return
    if query.data in ("scr:diag", "scr:diagrefresh") and uid != OWNER_ID:
        await query.answer(_tr("Только для владельца.", "Owner only."), show_alert=True)
        return
    await query.answer()
    if query.data in ("scr:diag", "scr:diagrefresh"):
        await diagnostics_button(update, context)
    else:
        await status(update, context)


async def _refresh_status_card(query, uid: int, diagnostics: bool, keyboard, view_token: str, view_epoch=None):
    await refresh_gate_health()
    if uid in blocked_users or uid not in allowed_users or not sub_active(uid):
        return
    text = build_diagnostics_text(uid) if diagnostics else await build_status_text(uid)
    # Не затираем карточкой статуса экран, открытый пользователем за время проверки.
    card_key = (query.message.chat_id, query.message.message_id)
    if (_last_bot_reply.get(query.message.chat_id) != query.message.message_id
            or _status_views.get(card_key) != view_token
            or (view_epoch is not None and _UI_VIEW_EPOCH.get(card_key, 0) != view_epoch)):

        return
    try:
        await _edit_card_query(query, text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
    except Exception:
        pass


async def history_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if uid == OWNER_ID:
        await stats_open(update, context)
        return
    if uid in blocked_users or uid not in allowed_users:
        return
    events = [e for e in reversed(open_log["events"]) if e.get("uid") == uid][:10]
    lines = [_tr("💎 <b>{}</b> · История", "💎 <b>{}</b> · History").format(html.escape(GATE_NAME)), ""]
    rows = []
    for event in events:
        try:
            rows.append("↗ " + datetime.fromisoformat(event["ts"]).strftime("%d.%m  %H:%M") + _tr(" · команда отправлена", " · command sent"))
        except (ValueError, KeyError):
            continue
    if rows:
        lines += ["<blockquote>" + "\n".join(rows) + "</blockquote>", "", _tr(
            "<i>История показывает отправку команды, а не положение ворот.</i>",
            "<i>History shows when commands were sent. The gate’s physical position is unknown.</i>",
        )]
    else:
        lines.append(_tr(
            "Пока пусто. После первого открытия здесь появятся дата и время.",
            "No history yet. The date and time will appear here after your first opening command.",
        ))
    await reply_clean(update, context, "\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=main_keyboard(uid))


async def notify_owner_gate_opened(context: ContextTypes.DEFAULT_TYPE, opener) -> None:
    """Присылает владельцу короткое уведомление о том, кто открыл ворота."""
    if opener.id == OWNER_ID or not open_log.get("notify_owner"):
        return  # по умолчанию выключено: всё видно в «📈 Статистика»
    display_name = opener.full_name or (f"@{opener.username}" if opener.username else str(opener.id))
    when = datetime.now().strftime("%H:%M")
    text = _tr("🔔 {}: отправлена команда открытия · {}", "🔔 {}: open command sent · {}").format(display_name, when)
    try:
        await send_notice(context.bot, OWNER_ID, html.escape(text), kind="open")
    except Exception as e:
        log.error("Не удалось отправить уведомление владельцу об открытии: %s", e)


async def notify_owner_gate_failed(context: ContextTypes.DEFAULT_TYPE, user) -> None:
    """Владельцу — технический отчёт о неудачном открытии + скриншот экрана эмулятора.
    Обычные пользователи этого не видят. Если ошибка у самого владельца, карточка
    уже в чате, поэтому шлём только скриншот."""
    info, png = _last_fail.get("info"), _last_fail.get("png")
    _last_fail.update(info=None, png=None)
    if not info:
        return
    try:
        if user.id == OWNER_ID:
            if png:
                sent = await context.bot.send_photo(chat_id=OWNER_ID, photo=io.BytesIO(png),
                                                    caption=_tr(
                                                        "📸 Экран эмулятора в момент ошибки",
                                                        "📸 Emulator screen at the time of the error",
                                                    ), reply_markup=ack_kb())
                await _replace_owner_msg(context.bot, "failpic", sent)
            return
        name = user.full_name or (f"@{user.username}" if user.username else str(user.id))
        text = (_tr(
            "🚨 <b>Открытие у пользователя не подтверждено</b>\n👤 {} · 🕒 {}\n▬▬▬▬▬▬▬▬▬▬▬▬\n⚠️ <b>{}</b>\n<i>{}</i>"
            "\n🛠 {}",
            "🚨 <b>Could not confirm the user’s opening command</b>\n👤 {} · 🕒 {}\n▬▬▬▬▬▬▬▬▬▬▬▬\n⚠️ <b>{}</b>\n"
            "<i>{}</i>\n🛠 {}",
        ).format(html.escape(name), datetime.now().strftime('%H:%M'), html.escape(info['title']), html.escape(info['cause']), html.escape(info['hint']))
                + (f"\n🔎 <code>{html.escape(info['details'])}</code>" if info.get("details") else ""))
        if png and len(text) <= 1000:
            sent = await context.bot.send_photo(chat_id=OWNER_ID, photo=io.BytesIO(png),
                                                caption=text, parse_mode=ParseMode.HTML, reply_markup=ack_kb())
            await _replace_owner_msg(context.bot, "fail", sent)
        else:
            sent = await context.bot.send_message(chat_id=OWNER_ID, text=text, parse_mode=ParseMode.HTML, reply_markup=ack_kb())
            await _replace_owner_msg(context.bot, "fail", sent)
            if png:
                sent = await context.bot.send_photo(chat_id=OWNER_ID, photo=io.BytesIO(png),
                                                    caption=_tr(
                                                        "📸 Экран эмулятора в момент ошибки",
                                                        "📸 Emulator screen at the time of the error",
                                                    ), reply_markup=ack_kb())
                await _replace_owner_msg(context.bot, "failpic", sent)
    except Exception as e:
        log.error("Не удалось отправить владельцу отчёт об ошибке открытия: %s", e)


async def _edit_open_card(context, message, text: str):
    try:
        updated = await _edit_ui_message(context.bot, message, text, parse_mode=ParseMode.HTML)
        updated = message if updated is True else updated
    except Exception as error:
        log.debug("Карточка открытия не отредактирована: %s", error)
        try:
            updated = await send_clean(context.bot, message.chat_id, text, parse_mode=ParseMode.HTML)
        except Exception:
            log.warning("Не удалось доставить результат открытия", exc_info=True)
            return message
    if updated.message_id != message.message_id:
        if _open_cards.get(message.chat_id) == message.message_id:
            _open_cards[message.chat_id] = updated.message_id
        run_in_background(_retire_reply(context.bot, message.chat_id, message.message_id))
    return updated


async def _owner_open_shot(context, who: str) -> None:
    """По желанию владельца: снимок экрана эмулятора после открытия (заменяет предыдущий)."""
    if not _features.get("owner_shot"):
        return
    try:
        png = await device_worker(capture_screen_png)
        if not png:
            return
        msg = await context.bot.send_photo(
            chat_id=OWNER_ID, photo=io.BytesIO(png), parse_mode=ParseMode.HTML, reply_markup=ack_kb(),
            caption=_tr("🚪 Ворота открыты · {} · {}", "🚪 Open command sent · {} · {}").format(html.escape(str(who)), f'{datetime.now():%H:%M:%S}'))
        await _replace_owner_msg(context.bot, "openshot", msg)
    except Exception as error:
        log.debug("Снимок после открытия не отправлен: %s", error)


async def _record_open_safe(who: str, uid: int) -> None:
    try:
        snapshot = record_open(who, uid, defer_save=True)
        await asyncio.to_thread(_persist_open_files, *snapshot)
    except Exception:
        log.error("Команда отправлена, но журнал не сохранён", exc_info=True)


async def handle_open_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    permission = gate_permission(user.id, allowed_users, blocked_users, sub_active)
    if permission is GatePermission.DENIED:
        await reply_clean(update, context, _tr("⛔ Нет доступа\nПопроси владельца добавить тебя.", "⛔ Access denied\nAsk the owner to add you."))
        return
    if permission is GatePermission.SUBSCRIPTION_REQUIRED:
        await reply_clean(update, context, sub_gate_text(user.id), parse_mode=ParseMode.HTML,
                          reply_markup=main_keyboard(user.id), persistent=True)
        return
    now = time.monotonic()
    if update.message is not None and update.message.date:
        lag = (datetime.now(update.message.date.tzinfo) - update.message.date).total_seconds()
        log.info("⏱ нажатие: Telegram доставил примерно за %.1f с", max(0.0, lag))
    if _open_attempt["uid"] == user.id:
        # Повтор не удаляет/заменяет активную карточку и не отправляет второй тап.
        run_in_background(_delete_user_message(update))
        return
    if _open_attempt["uid"] is not None or ldplayer_restart_lock.locked() or _maintenance_pending["v"]:
        if now - _busy_reply_times.get(user.id, 0) >= OPEN_REPEAT_WINDOW:
            _busy_reply_times[user.id] = now
            await reply_clean(update, context,
                              _tr(
                                  "⏳ <b>Сейчас выполняется другая операция</b>\nПодожди немного и нажми ещё раз.",
                                  "⏳ <b>Another operation is in progress</b>\nWait a moment and tap again.",
                              ),
                              parse_mode=ParseMode.HTML)
        else:
            run_in_background(_delete_user_message(update))
        return
    remaining = OPEN_COOLDOWN_SECONDS - (now - _last_successful_open_ts["ts"])
    if remaining > 0:
        if now - _open_request_times.get(user.id, 0) < OPEN_REPEAT_WINDOW:
            run_in_background(_delete_user_message(update))
        else:
            _open_request_times[user.id] = now
            await reply_clean(update, context, _tr("⏳ Команда уже отправлена. Подожди ещё {} сек.", "⏳ Command already sent. Wait another {} s.").format(max(1, int(remaining + 0.999))))
        return

    # Резервируем операцию до первого await. Если идёт фоновая проверка,
    # одно нажатие дождётся её; повторные нажатия не создают очередь тапов.
    token = secrets.token_hex(4)
    _health_generation["v"] += 1
    _open_attempt.update(uid=user.id, token=token, tap_attempted=False)
    _open_request_times[user.id] = now
    cancel_flags[user.id] = False
    progress_msg = None
    progress_task = None
    stage_task = None
    stage = {"done": False}
    t0 = time.monotonic()
    try:
        remember_username(user)
        cancel_kb = InlineKeyboardMarkup([[InlineKeyboardButton(
            _tr("✖️ Отмена", "✖️ Cancel"), callback_data=f"cancelopen:{user.id}:{token}")]])
        async def show_progress():
            try:
                msg = await reply_clean(update, context,
                    _tr(
                        "🔓 <b>Открываем «{}»…</b>\nПожалуйста, подожди немного.",
                        "🔓 <b>Opening “{}”…</b>\nPlease wait a moment.",
                    ).format(GATE_NAME),
                    reply_markup=cancel_kb, parse_mode=ParseMode.HTML)
                _open_cards[msg.chat_id] = msg.message_id
                return msg
            except Exception:
                log.warning("Не удалось показать анимацию открытия", exc_info=True)
                return None

        # Start UI and hardware independently: Telegram delivery never gates the tap.
        progress_task = asyncio.create_task(show_progress())
        card_lock = asyncio.Lock()

        async def show_result(result):
            nonlocal progress_msg
            stage["done"] = True
            if progress_msg is None:
                progress_msg = await progress_task
            async with card_lock:
                if progress_msg is not None:
                    progress_msg = await _edit_open_card(context, progress_msg, result)
                else:
                    try:
                        progress_msg = await reply_clean(update, context, result, parse_mode=ParseMode.HTML)
                    except Exception:
                        log.warning("Команда обработана, но ответ не доставлен", exc_info=True)

        async def show_stage():
            """Как только команда уходит на ворота, отмена невозможна: убираем кнопку и пишем, что происходит."""
            nonlocal progress_msg
            try:
                for _ in range(150):
                    await asyncio.sleep(0.2)
                    if stage["done"]:
                        return
                    if _open_attempt.get("tap_attempted") and _open_attempt.get("token") == token:
                        break
                else:
                    return
                msg = progress_msg if progress_msg is not None else (
                    progress_task.result() if progress_task.done() and not progress_task.cancelled() else None)
                if msg is None:
                    return
                async with card_lock:
                    if stage["done"]:
                        return
                    updated = await _edit_open_card(
                        context, msg, _tr(
                            "📡 <b>Отправляю команду на «{}»…</b>\nОтмена уже невозможна.",
                            "📡 <b>Sending the command to “{}”…</b>\nYou can no longer cancel.",
                        ).format(GATE_NAME))
                    if updated is not None and not stage["done"]:
                        progress_msg = updated
            except Exception:
                log.debug("Промежуточный статус не показан", exc_info=True)

        stage_task = asyncio.create_task(show_stage())
        async with gate_lock:
            _last_fail.update(info=None, png=None)
            # Права могли измениться, пока владелец/фон готовил устройство.
            if gate_permission(user.id, allowed_users, blocked_users, sub_active) is not GatePermission.GRANTED:
                await show_result(_tr("🔒 Доступ к открытию сейчас недоступен.", "🔒 You cannot open the gate right now."))
                return
            who = f"@{user.username}" if user.username else user.first_name
            result = await device_worker(open_gate, who, user.id)
            success = result.startswith(OPEN_OK_PREFIX)
            if success:
                _fail_streak.pop(user.id, None)
                await show_result(result)
                log.info("⏱ открытие (%s): результат показан через %d мс", who, (time.monotonic() - t0) * 1000)
                run_in_background(_record_open_safe(who, user.id))
                await asyncio.sleep(POST_TAP_CHECK_DELAY)
                info = await device_worker(post_tap_health)
                if info:
                    _fail_streak[user.id] = _fail_streak.get(user.id, 0) + 1
                    result = format_error_card(info, user.id == OWNER_ID, _fail_streak[user.id])
                    await show_result(result)
                    success = False
            if not success and progress_msg is None:
                await show_result(result)
            if success:
                if progress_msg is not None:
                    context.job_queue.run_once(_delete_msg_job, OPEN_CARD_TTL,
                                               data=(progress_msg.chat_id, progress_msg.message_id))
                run_in_background(notify_owner_gate_opened(context, user))
                run_in_background(_owner_open_shot(context, who))
            elif result.startswith("🔴"):
                if (_last_fail.get("info") or {}).get("kind") in _SCREENSHOT_KINDS:
                    _last_fail["png"] = await device_worker(capture_screen_png)
                await notify_owner_gate_failed(context, user)
    finally:
        stage["done"] = True
        if stage_task is not None:
            stage_task.cancel()
        if progress_task is not None and not progress_task.done():
            try:
                progress_msg = await asyncio.shield(progress_task)
            except BaseException:
                pass
        if progress_msg is not None:
            _open_cards.pop(progress_msg.chat_id, None)
            if _last_bot_reply.get(progress_msg.chat_id) != progress_msg.message_id:
                run_in_background(_retire_reply(context.bot, progress_msg.chat_id, progress_msg.message_id))
        with _tap_guard:
            cancel_flags.pop(user.id, None)
            active_procs.pop(user.id, None)
            _open_attempt.update(uid=None, token=None, tap_attempted=False)


# ---------- Недельная сводка владельцу ----------
_WEEKDAYS_RU = (_tr("понедельник", "Monday"), _tr("вторник", "Tuesday"), _tr("среда", "Wednesday"), _tr("четверг", "Thursday"), _tr("пятница", "Friday"), _tr("суббота", "Saturday"), _tr("воскресенье", "Sunday"))


def build_weekly_summary(now: datetime | None = None) -> str:
    from collections import Counter
    now = now or datetime.now()
    cur_from = (now - timedelta(days=7)).isoformat(timespec="seconds")
    prev_from = (now - timedelta(days=14)).isoformat(timespec="seconds")
    events = open_log.get("events", [])
    cur = [e for e in events if e["ts"] >= cur_from]
    prev = [e for e in events if prev_from <= e["ts"] < cur_from]
    delta = len(cur) - len(prev)
    trend = _tr(" ({}{} к прошлой неделе)", " ({}{} vs. last week)").format('+' if delta > 0 else '', delta) if (cur or prev) else ""
    lines = [_tr("📅 <b>Итоги недели · {}</b>", "📅 <b>Weekly summary · {}</b>").format(html.escape(GATE_NAME)), BAR, _tr("🚪 Открытий: <b>{}</b>{}", "🚪 Open commands: <b>{}</b>{}").format(len(cur), trend)]
    if cur:
        people: dict = {}
        for e in cur:
            key = e.get("uid") if e.get("uid") is not None else e.get("who")
            people.setdefault(key, [0, e.get("who")])[0] += 1
        lines.append(_tr("👥 Открывали ворота: <b>{}</b> чел.", "👥 People who used the gate: <b>{}</b>").format(len(people)))
        top = sorted(people.items(), key=lambda kv: -kv[1][0])[:3]
        for medal, (key, (count, who)) in zip(("🥇", "🥈", "🥉"), top):
            name = display_name_html(key) if isinstance(key, int) else html.escape(str(who))
            lines.append(f"{medal} {name} — {count}")
        moments = [datetime.fromisoformat(e["ts"]) for e in cur]
        day = Counter(m.weekday() for m in moments).most_common(1)[0][0]
        hour = Counter(m.hour for m in moments).most_common(1)[0][0]
        lines.append(_tr("📈 Чаще всего: {}, около {}:00", "📈 Busiest time: {}, around {}:00").format(_WEEKDAYS_RU[day], f'{hour:02d}'))
    paid = [p for p in subs.get("payments", []) if p.get("status") == "paid" and p.get("paid_at", "") >= cur_from]
    if paid:
        lines.append(_tr("💳 Оплат: <b>{}</b> на {} сом", "💳 Payments: <b>{}</b> totaling {} KGS").format(len(paid), _fmt_amount(sum((float(p['amount']) for p in paid)))))
    soon = now + timedelta(days=7)
    expiring = 0
    for uid in allowed_users:
        rec = subs["users"].get(str(uid)) or {}
        until = sub_until(uid)
        if uid != OWNER_ID and not rec.get("free") and until and now < until <= soon:
            expiring += 1
    if expiring:
        lines.append(_tr("⏳ Подписка закончится на этой неделе: <b>{}</b>", "⏳ Subscriptions expiring this week: <b>{}</b>").format(expiring))
    return "\n".join(lines)


async def weekly_summary_job(context: ContextTypes.DEFAULT_TYPE):
    if not _features.get("weekly", True):
        return
    now = datetime.now()
    year, week, _ = now.isocalendar()
    key = f"{year}-W{week:02d}"
    if not _features.get("weekly_last"):
        _features["weekly_last"] = key      # первая сводка — в ближайший понедельник
        _save_features()
        return
    monday = (now - timedelta(days=now.weekday())).replace(hour=9, minute=0, second=0, microsecond=0)
    if now < monday or _features["weekly_last"] == key:
        return
    if await send_notice(context.bot, OWNER_ID, build_weekly_summary(now), kind="weekly") is not None:
        _features["weekly_last"] = key
        _save_features()


async def weekly_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _delete_user_message(update)
    if update.effective_user.id == OWNER_ID:
        await send_notice(context.bot, OWNER_ID, build_weekly_summary(), kind="weekly")


# ---------- «Вы рядом с воротами» по геопозиции ----------
NEAR_COOLDOWN = 15 * 60
_geo_pending = {"v": None}
_geo_state: dict[int, dict] = {}


def _distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * 6371000.0 * math.asin(math.sqrt(a))


async def setgate_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _delete_user_message(update)
    if update.effective_user.id != OWNER_ID:
        return
    arg = (context.args[0].lower() if context.args else "")
    if arg in ("off", "выкл"):
        _features["geo"] = None
        _geo_pending["v"] = None
        _save_features()
        await send_notice(context.bot, OWNER_ID, _tr("📍 Подсказка «Вы рядом» выключена.", "📍 Nearby gate reminders are off."), kind="geo")
        return
    current = (_features.get("geo") or {}).get("radius", 70)
    radius = max(30, min(500, int(arg))) if arg.isdigit() else current
    _geo_pending["v"] = radius
    await send_notice(
        context.bot, OWNER_ID,
        _tr(
            "📍 <b>Точка ворот</b>\nОтправь геопозицию: скрепка → «Геопозиция» → выбери точку у ворот (или "
            "встань рядом и отправь текущую).\nРадиус срабатывания: <b>{} м</b>. Изменить радиус: "
            "<code>/setgate 100</code>, выключить: <code>/setgate off</code>.",
            "📍 <b>Gate location</b>\nTap the paperclip → Location → select the gate on the map. You can also "
            "stand by the gate and send your current location.\nReminder radius: <b>{} m</b>. To change it, "
            "send <code>/setgate 100</code>. To turn reminders off, send <code>/setgate off</code>.",
        ).format(radius), kind="geo")


async def handle_location(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg, user = update.effective_message, update.effective_user
    if msg is None or user is None or msg.location is None:
        return
    loc = msg.location
    is_edit = update.edited_message is not None
    keep = bool(loc.live_period) or is_edit      # живую геопозицию не удаляем — иначе трансляция оборвётся

    async def tidy():
        if not keep:
            await _delete_user_message(update)

    if user.id == OWNER_ID and _geo_pending["v"] is not None and not is_edit:
        radius, _geo_pending["v"] = _geo_pending["v"], None
        _features["geo"] = {"lat": loc.latitude, "lon": loc.longitude, "radius": radius}
        _save_features()
        await _delete_user_message(update)
        await send_notice(context.bot, OWNER_ID, _tr(
            "📍 Точка ворот сохранена. Радиус срабатывания: <b>{} м</b>.",
            "📍 Gate location saved. Reminder radius: <b>{} m</b>.",
        ).format(radius), kind="geo")
        return
    geo = _features.get("geo")
    if not geo or user.id in blocked_users or user.id not in allowed_users or not sub_active(user.id):
        await tidy()
        return
    accuracy = getattr(loc, "horizontal_accuracy", None)
    if accuracy is not None and accuracy > 150:
        return
    distance = _distance_m(loc.latitude, loc.longitude, geo["lat"], geo["lon"])
    radius = geo.get("radius", 70)
    state = _geo_state.setdefault(user.id, {"near": False, "last": None})
    if distance <= radius:
        if not state["near"]:
            state["near"] = True
            if state["last"] is None or time.monotonic() - state["last"] >= NEAR_COOLDOWN:
                state["last"] = time.monotonic()
                await send_notice(
                    context.bot, update.effective_chat.id,
                    _tr("📍 <b>Вы рядом с воротами</b>\nОткрыть «{}»?", "📍 <b>You’re near the gate</b>\nOpen “{}”?").format(html.escape(GATE_NAME)),
                    kind="near", kb_rows=[[InlineKeyboardButton(_tr("🚪 Открыть", "🚪 Open"), callback_data="near:open")]])
    elif distance > radius * 1.6:
        state["near"] = False
    await tidy()


async def near_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    try:
        await query.answer(_tr("Открываю…", "Opening…"))
    except Exception:
        pass
    try:
        await query.message.delete()
    except Exception:
        pass
    await handle_open_button(update, context)


# ---------- Ярлык на главный экран: /start open ----------
async def shortcut_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if uid in blocked_users or uid not in allowed_users:
        await _delete_user_message(update)
        return
    uname = context.bot.username or ""
    web = f"https://t.me/{uname}?start=open"
    app_link = f"tg://resolve?domain={uname}&start=open"
    text = (_tr(
        "📲 <b>Ярлык «Открыть ворота» на главный экран</b>\nНажал иконку — Telegram открывает чат, а бот "
        "сразу открывает ворота. Не зависит от Mini App и адреса туннеля, работает после перезапуска "
        "телефона и Telegram.\n\n<b>Ссылка</b> (нажми, чтобы скопировать):\n<code>{}</code>\n\n<b>Android:</b>"
        " открой ссылку в Chrome → меню ⋮ → «Добавить на главный экран».\n<b>iPhone:</b> приложение "
        "«Команды» → новая команда «Открыть URL» → <code>{}</code> → «Добавить на экран Домой».\n\nЕсли "
        "Telegram покажет кнопку START, нажми её один раз — дальше ворота будут открываться сразу.\n\nЕсть "
        "и второй способ: в чате нажми «⚡ Быстрый запуск» (под сообщением с панелью) и в открывшемся окне"
        " выбери «📲 Ярлык» — такой ярлык открывает ворота сам.",
        "📲 <b>Add an Open gate shortcut to your home screen</b>\nTap the icon to open this Telegram chat "
        "and send the gate command immediately. The shortcut works independently of the Mini App and "
        "tunnel address, even after restarting your phone or Telegram.\n\n<b>Link</b> (tap to copy):\n"
        "<code>{}</code>\n\n<b>Android:</b> Open the link in Chrome → ⋮ menu → Add to Home screen.\n"
        "<b>iPhone:</b> Open Shortcuts → create a shortcut with Open URLs → <code>{}</code> → Add to Home"
        " Screen.\n\nIf Telegram shows a START button, tap it once. Future taps on the shortcut will send "
        "the command immediately.\n\nYou can also tap “⚡ Quick launch” below the panel message in this "
        "chat, then choose “📲 Shortcut”. This shortcut also sends the command immediately.",
    ).format(web, app_link))
    await reply_clean(update, context, text, parse_mode=ParseMode.HTML)


async def cancel_open_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    parts = query.data.split(":")
    if len(parts) != 3 or not parts[1].isdigit():
        await query.answer(_tr("Эта кнопка уже устарела.", "This button has expired."))
        return
    uid = int(parts[1])
    if query.from_user.id != uid:
        await query.answer(_tr("Это не твоя операция.", "This operation belongs to another user."), show_alert=True)
        return
    proc = None
    with _tap_guard:
        if _open_attempt["uid"] != uid or _open_attempt.get("token") != parts[2]:
            answer = _tr("Уже завершено.", "Already completed.")
        elif _open_attempt["tap_attempted"]:
            answer = _tr(
                "Команда уже отправляется — отменить её нельзя.",
                "The command is being sent and can no longer be canceled.",
            )
        else:
            cancel_flags[uid] = True
            proc = active_procs.get(uid)
            answer = _tr("Отменяем…", "Canceling…")
    if proc is not None:
        try:
            proc.kill()
        except OSError:
            pass
    await query.answer(answer)
    try:
        await query.edit_message_reply_markup(reply_markup=None)
    except Exception:
        pass


async def on_error(update, context: ContextTypes.DEFAULT_TYPE):
    log.error("Необработанная ошибка бота: %s", context.error, exc_info=context.error)


async def log_all_updates(update: Update, context: ContextTypes.DEFAULT_TYPE):
    kind = "callback" if update.callback_query else ("message" if update.message else "другое")
    who = update.effective_user.id if update.effective_user else "?"
    log.info("📩 Обновление от Telegram: тип=%s, от=%s", kind, who)


async def whoami(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await reply_clean(update, context, _tr("Твой Telegram ID: <code>{}</code>", "Your Telegram ID: <code>{}</code>").format(update.effective_user.id), parse_mode=ParseMode.HTML)


async def adduser(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_staff(update.effective_user.id):
        await reply_clean(update, context, _tr(
            "Эта команда только для владельца и администраторов.",
            "Only the owner and administrators can use this command.",
        ))
        return
    if not context.args:
        await reply_clean(update, context, _tr("Использование: /adduser ID  или  /adduser @username", "Usage: /adduser ID  or  /adduser @username"))
        return
    result = add_user_identifier(context.args[0])
    await _audit(context.bot, update.effective_user.id, _tr("добавил(а) пользователя: {}", "added a user: {}").format(html.escape(context.args[0][:60])))
    await reply_clean(update, context, result, parse_mode=ParseMode.HTML)


async def removeuser(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        await reply_clean(update, context, _tr("Эта команда только для владельца бота.", "Only the bot owner can use this command."))
        return
    if not context.args:
        await reply_clean(update, context, _tr(
            "Использование: /removeuser ID  или  /removeuser @username",
            "Usage: /removeuser ID  or  /removeuser @username",
        ))
        return

    kind, value = parse_identifier(context.args[0])
    if kind == "username":
        uname = value
        if uname in pending_usernames:
            pending_usernames.discard(uname)
            save_users(allowed_users, blocked_users, pending_usernames, known_usernames)
            await reply_clean(update, context, _tr("🗑 @{} убран из листа ожидания.", "🗑 Removed @{} from the waiting list.").format(uname))
            return
        rem_id = resolve_username_to_id(uname)
        if rem_id is None:
            await reply_clean(update, context, _tr(
                "Не нашёл @{} — он ещё не писал боту и не в листе ожидания.",
                "Could not find @{}. They have not contacted the bot and are not on the waiting list.",
            ).format(uname))
            return
    else:
        rem_id = value

    if rem_id == OWNER_ID:
        await reply_clean(update, context, _tr("Владельца удалить нельзя.", "You cannot remove the owner."))
        return
    allowed_users.discard(rem_id)
    _demote_admin(rem_id)
    save_users(allowed_users, blocked_users, pending_usernames, known_usernames)
    log.info("Удалён пользователь %s", rem_id)
    await reply_clean(update, context, _tr("🗑 Пользователь {} удалён.", "🗑 Removed user {}.").format(display_name_for(rem_id)))


async def list_users(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_staff(update.effective_user.id):
        await reply_clean(update, context, _tr(
            "Эта команда только для владельца и администраторов.",
            "Only the owner and administrators can use this command.",
        ))
        return
    await refresh_unknown_usernames(context.bot)
    await reply_clean(update, context, format_user_list(), parse_mode=ParseMode.HTML)


async def restart_ld(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        await reply_clean(update, context, _tr("Эта команда только для владельца бота.", "Only the bot owner can use this command."))
        return

    if ldplayer_restart_lock.locked():
        await reply_clean(update, context, _tr("⏳ Перезапуск LDPlayer уже идёт, подожди.", "⏳ LDPlayer is already restarting. Please wait."))
        return

    if gate_lock.locked() or _open_attempt["uid"] is not None:
        await reply_clean(update, context, _tr(
            "⏳ Сейчас открываются ворота, подожди пару секунд и попробуй снова.",
            "⏳ The gate is opening. Wait a couple of seconds and try again.",
        ))
        return

    async with ldplayer_restart_lock, gate_lock:
        await context.bot.send_chat_action(chat_id=update.effective_chat.id, action="typing")
        msg = await reply_clean(update, context,
            _tr(
                "🔄 Перезапускаю LDPlayer... это может занять до {} сек.",
                "🔄 Restarting LDPlayer… This may take up to {} s.",
            ).format(LD_BOOT_TIMEOUT)
        )
        invalidate_health("recovering", _tr("Перезапуск LDPlayer владельцем", "Owner requested an LDPlayer restart"))
        ok, text = await device_worker(restart_ldplayer)
        await device_worker(probe_gate_health)
        try:
            await _edit_ui_message(context.bot, msg, ("✅ " if ok else "❌ ") + text)
        except Exception:
            await reply_clean(update, context, text)
        log.info("Перезапуск LDPlayer запрошен владельцем: %s", "успешно" if ok else "неудачно")


async def restart_bot(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id == OWNER_ID:
        await _maintenance_action(update, context, _restart_bot)
    else:
        await _restart_bot(update, context)


async def _restart_bot(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Перезапускает сам процесс бота (не LDPlayer) — например, после того как
    в код внесли изменения. Сам бот себя не перечитывает "на лету": он просто
    завершает процесс, а run_bot_loop.bat (внешний цикл в отдельном окне)
    видит, что процесс закрылся, и через несколько секунд запускает python
    заново — уже с обновлённым gate_bot.py. Если бот запущен не через
    run_bot_loop.bat (например, напрямую python gate_bot.py), эта команда
    просто остановит бота и его придётся поднимать вручную."""
    if update.effective_user.id != OWNER_ID:
        await reply_clean(update, context, _tr("Эта команда только для владельца бота.", "Only the bot owner can use this command."))
        return
    if _open_attempt["uid"] is not None:
        await reply_clean(update, context, _tr("⏳ Сначала дождись завершения команды открытия.", "⏳ Wait for the open command to finish first."))
        return
    await reply_clean(update, context,
        _tr(
            "🔄 Перезапускаюсь, чтобы подхватить обновления кода...\nЧерез несколько секунд пришлю сообщение, "
            "что снова на связи.",
            "🔄 Restarting to apply the code updates…\nI’ll let you know in a few seconds when I’m back online.",
        )
    )
    log.info("Перезапуск бота запрошен владельцем (подхват обновлений кода).")
    mark_stop(_tr("перезапуск командой /restart", "restart via /restart"))
    schedule_bot_restart()


_alive_alert_state = {"already_notified": False}

# Сколько проверок подряд PalGate должен быть "не в порядке", прежде чем эскалировать
# восстановление на следующий уровень. Проверки идут раз в APP_CHECK_INTERVAL секунд,
# Порог 2 — рестарт adb, порог 4 — полный рестарт LDPlayer. Фактическое
# время зависит от длительности проверки/восстановления, а не только от интервала.
ADB_SERVER_RESTART_AFTER_FAILURES = 2
LD_RESTART_AFTER_FAILURES = 4

# Не пытаться перезапускать LDPlayer чаще, чем раз в это время — без кулдауна
# бот при затяжной аппаратной/системной проблеме дёргал бы полный рестарт
# эмулятора каждую минуту бесконечно, ничего не решая.
LD_RESTART_COOLDOWN = 600  # секунд

_recovery_state = {"consecutive_failures": 0, "last_ld_restart_attempt": 0.0}


def restart_adb_server() -> bool:
    """Убивает и поднимает adb-сервер заново. Лечит частый в проде на Windows случай,
    когда сам эмулятор жив, но adb-сервер на хосте рассинхронизировался с ним
    (adb devices пустой/врёт), — без необходимости трогать сам LDPlayer."""
    try:
        subprocess.run([ADB_PATH, "kill-server"], capture_output=True, text=True, timeout=ADB_TIMEOUT)
        time.sleep(1)
        subprocess.run([ADB_PATH, "start-server"], capture_output=True, text=True, timeout=ADB_TIMEOUT)
        time.sleep(1)
        return is_emulator_up()
    except Exception as e:
        log.error("Не удалось перезапустить adb-сервер: %s", e)
        return False


async def _notify_owner(context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
    try:
        await send_notice(context.bot, OWNER_ID, html.escape(text), kind="alive")
    except Exception as e:
        log.error("Не удалось отправить уведомление владельцу: %s", e)


def recover_palgate(state: str) -> None:
    """Один ремонт приложения без единого тапа по воротам."""
    if state in ("app_stuck_loading", "app_error_dialog", "app_crashed"):
        run_adb("shell", "am", "force-stop", PALGATE_PACKAGE)
        _loading_since["ts"] = None
    launch_palgate()
    time.sleep(1.5)


async def _keepalive_job(context: ContextTypes.DEFAULT_TYPE):
    """Дешёвый запрос, чтобы соединение с Telegram оставалось тёплым и ответ не ждал рукопожатия."""
    try:
        await context.bot.get_me()
    except Exception:
        pass


async def check_app_alive(context: ContextTypes.DEFAULT_TYPE):
    if (gate_lock.locked() or ldplayer_restart_lock.locked()
            or _open_attempt["uid"] is not None or _maintenance_pending["v"]):
        return
    snapshot = await refresh_gate_health()
    if (_open_attempt["uid"] is not None or gate_lock.locked() or _maintenance_pending["v"]):
        return
    state = snapshot["state"]
    if state in ("ready", "ready_limited"):
        _recovery_state["consecutive_failures"] = 0
        _alive_alert_state["already_notified"] = False
        return
    if state in ("loading", "android_not_ready"):
        return
    notice = None
    async with gate_lock:
        if _open_attempt["uid"] is not None or _maintenance_pending["v"]:
            return
        _recovery_state["consecutive_failures"] += 1
        n = _recovery_state["consecutive_failures"]
        log.warning("Проверка ворот: %s, попытка восстановления %s", state, n)
        # Неверный экран нельзя лечить перезапуском всего эмулятора бесконечно.
        if state in ("wrong_screen", "screen_unverified", "adb_missing"):
            if not _alive_alert_state["already_notified"]:
                _alive_alert_state["already_notified"] = True
                notice = _tr(
                    "⚠️ {}. {} Проверь настройки и экран PalGate.",
                    "⚠️ {}. {} Check the settings and the PalGate screen.",
                ).format(_HEALTH_LABELS.get(state, state), snapshot.get('detail', ''))
        else:
            invalidate_health("recovering", _tr("Автоматическое восстановление", "Automatic recovery"))
            try:
                await device_worker(recover_palgate, state)
            except Exception as e:
                log.warning("Перезапуск PalGate не помог: %s", e)
            snapshot = await device_worker(probe_gate_health)
            # Лестница опирается на весь снимок, а не только на наличие процесса.
            if snapshot["state"] not in ("ready", "ready_limited", "loading") and n == ADB_SERVER_RESTART_AFTER_FAILURES:
                await device_worker(restart_adb_server)
                try:
                    await device_worker(recover_palgate, snapshot["state"])
                except Exception as e:
                    log.warning("Восстановление после adb: %s", e)
                snapshot = await device_worker(probe_gate_health)
            since = time.monotonic() - _recovery_state["last_ld_restart_attempt"]
            if (snapshot["state"] not in ("ready", "ready_limited", "loading")
                    and n >= LD_RESTART_AFTER_FAILURES and since >= LD_RESTART_COOLDOWN):
                _recovery_state["last_ld_restart_attempt"] = time.monotonic()
                async with ldplayer_restart_lock:
                    await device_worker(restart_ldplayer)
                snapshot = await device_worker(probe_gate_health)
            if snapshot["state"] in ("ready", "ready_limited"):
                _recovery_state["consecutive_failures"] = 0
                _alive_alert_state["already_notified"] = False
                notice = _tr(
                    "🔄 Доступ к воротам восстановлен автоматически. PalGate снова готов.",
                    "🔄 Gate access was restored automatically. PalGate is ready again.",
                )
            elif snapshot["state"] != "loading" and not _alive_alert_state["already_notified"]:
                _alive_alert_state["already_notified"] = True
                notice = (_tr(
                    "⚠️ Ворота временно недоступны: {}. {} Проверь компьютер или отправь /restartld.",
                    "⚠️ The gate is temporarily unavailable. {}. {} Check the computer or send /restartld.",
                ).format(_HEALTH_LABELS.get(snapshot['state'], snapshot['state']), snapshot.get('detail', '')))
    if notice:
        await _notify_owner(context, notice)


# ============================================================
# Админ-панель (кнопки внутри Telegram)
# ============================================================

def admin_menu_keyboard():
    on = bool(open_log.get("notify_owner"))
    rows = [
        [InlineKeyboardButton(_tr("👥 Пользователи", "👥 Users"), callback_data="adm:users"),
         InlineKeyboardButton(_tr("💳 Подписки", "💳 Subscriptions"), callback_data="sub:menu")],
        [InlineKeyboardButton(_tr("🛡 Администраторы", "🛡 Administrators"), callback_data="adm:admins")],
        [InlineKeyboardButton(_tr("💾 Бэкап", "💾 Backup"), callback_data="adm:backup"),
         InlineKeyboardButton(_tr("🆙 Обновить код", "🆙 Update code"), callback_data="adm:update")],
        [InlineKeyboardButton(_tr("🔔 Уведомлять об открытиях: {}", "🔔 Gate opening alerts: {}").format(_tr('вкл', 'on') if on else _tr('выкл', 'off')), callback_data="adm:notify")],
        [InlineKeyboardButton(_tr("📸 Фото экрана после открытия: {}", "📸 Screenshot after opening: {}").format(_tr('вкл', 'on') if _features.get('owner_shot') else _tr('выкл', 'off')), callback_data="adm:shot")],
        [InlineKeyboardButton(_tr("📅 Недельная сводка: {}", "📅 Weekly summary: {}").format(_tr('вкл', 'on') if _features.get('weekly', True) else _tr('выкл', 'off')), callback_data="adm:weekly")],
        [InlineKeyboardButton(_tr("🔎 Диагностика", "🔎 Diagnostics"), callback_data="scr:diag"),
         InlineKeyboardButton(_tr("🔄 Перезапустить бота", "🔄 Restart bot"), callback_data="adm:restart")],
        [InlineKeyboardButton(CLOSE_BUTTON_TEXT, callback_data="ack")],
    ]
    return InlineKeyboardMarkup(rows)


def admin_users_keyboard():
    """Подменю «Пользователи»: всё про доступ в одном месте."""
    rows = [
        [InlineKeyboardButton(_tr("➕ Добавить", "➕ Add"), callback_data="adm:add"),
         InlineKeyboardButton(_tr("➖ Удалить", "➖ Remove"), callback_data="adm:remove")],
        [InlineKeyboardButton(_tr("🚫 Заблокировать", "🚫 Block"), callback_data="adm:block"),
         InlineKeyboardButton(_tr("🔓 Разблокировать", "🔓 Unblock"), callback_data="adm:unblock")],
    ]
    if pending_usernames:
        rows.append([InlineKeyboardButton(_tr("⏳ Лист ожидания", "⏳ Waiting list"), callback_data="adm:pending")])
    rows.append([InlineKeyboardButton(_tr("‹ Назад", "‹ Back"), callback_data="adm:menu")])
    return InlineKeyboardMarkup(rows)


def _admin_header_text() -> str:
    return _owner_panel_text()


def admin_back_keyboard(to: str = "adm:menu"):
    return InlineKeyboardMarkup([[InlineKeyboardButton(_tr("‹ Назад", "‹ Back"), callback_data=to)]])


def format_user_list() -> str:
    members = sorted(allowed_users - blocked_users - {OWNER_ID})
    lines = [_tr("💎 <b>{}</b> · Пользователи", "💎 <b>{}</b> · Users").format(html.escape(GATE_NAME)), "", "👑 " + display_name_html(OWNER_ID) + _tr(" · владелец", " · owner"), ""]
    if members:
        rows = []
        for uid in members:
            a = _access_editorial(uid)
            lamp = "🟢" if a["active"] else "🟡"
            rows.append(f"{lamp} {display_name_html(uid)} — {html.escape(a['heading'].lower())}\n      <code>{uid}</code>")
        lines += [_tr("<b>Допущены · {}</b>", "<b>Allowed · {}</b>").format(len(members)), "<blockquote expandable>" + "\n".join(rows) + "</blockquote>"]
    else:
        lines.append(_tr(
            "Пока нет пользователей. Добавь человека по ID или @username.",
            "No users yet. Add someone by ID or @username.",
        ))
    if blocked_users:
        lines += ["", _tr("<b>Заблокированы · {}</b>", "<b>Blocked · {}</b>").format(len(blocked_users)),
                  "<blockquote>" + "\n".join(f"🚫 {display_name_html(u)} · <code>{u}</code>" for u in sorted(blocked_users)) + "</blockquote>"]
    if pending_usernames:
        lines += ["", _tr("<b>Ждут первого входа</b>", "<b>Waiting for first sign-in</b>"), "\n".join("⏳ @" + html.escape(n) for n in sorted(pending_usernames)),
                  _tr(
                      "<i>Доступ привяжется после их первого /start.</i>",
                      "<i>Access starts when they first send /start.</i>",
                  )]
    return "\n".join(lines)


async def admin_open(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    await reply_clean(update, context,
        admin_header(),
        parse_mode=ParseMode.HTML, reply_markup=admin_menu_keyboard(),
    )


def mod_header() -> str:
    reviews = sum(1 for p in subs.get("payments", []) if p.get("status") == "review")
    members = len(allowed_users - blocked_users - {OWNER_ID})
    return (_tr(
        "🛡 <b>Модерация · {}</b>\n{}\nПользователей: <b>{}</b>\nЗаявок ждут решения: <b>{}</b>\nПлатежей на "
        "проверке: <b>{}</b>\n\nЗдесь можно одобрять вход и управлять подписками.",
        "🛡 <b>Moderation · {}</b>\n{}\nUsers: <b>{}</b>\nPending requests: <b>{}</b>\nPayments under review: "
        "<b>{}</b>\n\nApprove access requests and manage subscriptions here.",
    ).format(html.escape(GATE_NAME), BAR, members, len(pending_requests), reviews))


def mod_menu_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(_tr("📨 Заявки", "📨 Requests"), callback_data="mod:reqs"),
         InlineKeyboardButton(_tr("👥 Пользователи", "👥 Users"), callback_data="mod:users")],
        [InlineKeyboardButton(_tr("💳 Подписки", "💳 Subscriptions"), callback_data="sub:menu")],
        [InlineKeyboardButton(CLOSE_BUTTON_TEXT, callback_data="ack")],
    ])


def mod_users_keyboard():
    return InlineKeyboardMarkup([[InlineKeyboardButton(_tr("➕ Добавить", "➕ Add"), callback_data="mod:add")],
                                 [InlineKeyboardButton(_tr("‹ Назад", "‹ Back"), callback_data="mod:menu")]])


async def mod_open(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_staff(uid):
        await _delete_user_message(update)
        return
    pending_admin_action.pop(uid, None)
    await reply_clean(update, context, mod_header(), parse_mode=ParseMode.HTML, reply_markup=mod_menu_keyboard())


async def mod_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    actor = query.from_user.id
    if not is_staff(actor):
        await query.answer(_tr("Нет прав.", "Permission denied."), show_alert=True)
        return
    await query.answer()
    data = query.data
    if data == "mod:menu":
        pending_admin_action.pop(actor, None)
        await _edit_card_query(query, mod_header(), parse_mode=ParseMode.HTML, reply_markup=mod_menu_keyboard())
    elif data == "mod:users":
        await refresh_unknown_usernames(context.bot)
        await _edit_card_query(query, format_user_list(), parse_mode=ParseMode.HTML, reply_markup=mod_users_keyboard())
    elif data == "mod:add":
        pending_admin_action[actor] = "add"
        await _edit_card_query(query,
            _tr(
                "➕ Пришли следующим сообщением @username или числовой Telegram ID.\n\nЕсли человек ещё не писал "
                "боту, по @username он попадёт в лист ожидания и получит доступ автоматически, как только нажмёт "
                "/start.",
                "➕ Send the person's @username or numeric Telegram ID in your next message.\n\nIf they haven't "
                "contacted the bot yet, adding their @username puts them on the waiting list. They'll get access "
                "automatically when they send /start.",
            ),
            reply_markup=admin_back_keyboard("mod:users"))
    elif data == "mod:reqs":
        if not pending_requests:
            await _edit_card_query(query, _tr("📨 Новых заявок нет.", "📨 No new requests."), reply_markup=admin_back_keyboard("mod:menu"))
            return
        rows = [[InlineKeyboardButton(f"✅ {display_name_for(u)}", callback_data=f"req:approve:{u}"),
                 InlineKeyboardButton("❌", callback_data=f"req:reject:{u}")] for u in sorted(pending_requests)]
        rows.append([InlineKeyboardButton(_tr("‹ Назад", "‹ Back"), callback_data="mod:menu")])
        await _edit_card_query(query, _tr("📨 <b>Заявки на вход</b>\nОдобри или отклони:", "📨 <b>Access requests</b>\nApprove or decline:"),
                               parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(rows))


def admins_card_text() -> str:
    ids = _admin_ids()
    lines = [_tr("🛡 <b>Администраторы</b>", "🛡 <b>Administrators</b>"), BAR,
             _tr(
                 "Администратор может: одобрять вход, добавлять пользователей, продлевать и завершать подписки, "
                 "выдавать бессрочный доступ, подтверждать оплату.",
                 "Administrators can approve requests, add users, extend or end subscriptions, grant permanent "
                 "access and confirm payments.",
             ),
             _tr(
                 "Не может: менять тариф и реквизиты, удалять и блокировать пользователей, перезапускать бота, "
                 "обновлять код, назначать других администраторов.",
                 "Only the owner can change the plan or payment details, remove or block users, restart the bot, "
                 "update the code or appoint other administrators.",
             ),
             _tr(
                 "Все его действия приходят тебе отдельным сообщением.",
                 "You'll receive a separate message for each action they take.",
             ), ""]
    if ids:
        lines += [_tr("<b>Сейчас назначены:</b>", "<b>Current administrators:</b>")] + [f"• {display_name_html(u)} · <code>{u}</code>" for u in ids]
    else:
        lines.append(_tr("Пока никто не назначен.", "No administrators yet."))
    return "\n".join(lines)


def admins_keyboard():
    rows = [[InlineKeyboardButton(_tr("➕ Назначить администратора", "➕ Appoint administrator"), callback_data="adm:admnew")]]
    rows += [[InlineKeyboardButton(_tr("➖ Снять: {}", "➖ Remove role: {}").format(display_name_for(u)), callback_data=f"admdel:{u}")] for u in _admin_ids()]
    rows.append([InlineKeyboardButton(_tr("‹ Назад", "‹ Back"), callback_data="adm:menu")])
    return InlineKeyboardMarkup(rows)


async def _maintenance_action(update, context, callback):
    if _open_attempt["uid"] is not None or _maintenance_pending["v"]:
        if update.callback_query:
            await update.callback_query.answer(_tr("Сначала дождись завершения текущей операции.", "Wait for the current operation to finish."), show_alert=True)
        else:
            await reply_clean(update, context, _tr("⏳ Сначала дождись завершения текущей операции.", "⏳ Wait for the current operation to finish."))
        return
    _maintenance_pending["v"] = True
    try:
        await callback(update, context)
    finally:
        if not _maintenance_pending["exit_scheduled"]:
            _maintenance_pending["v"] = False


def schedule_bot_restart():
    _maintenance_pending.update(v=True, exit_scheduled=True)
    asyncio.get_running_loop().call_later(1.0, lambda: os._exit(0))


async def admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if (query.from_user.id == OWNER_ID
            and query.data in ("adm:restore:y", "adm:update:y", "adm:restart:confirm")):
        await _maintenance_action(update, context, _admin_callback)
    else:
        await _admin_callback(update, context)


async def _admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query.from_user.id != OWNER_ID:
        await query.answer(_tr("Только для владельца.", "Owner only."), show_alert=True)
        return
    await query.answer()
    data = query.data
    if data in ("adm:restore:y", "adm:update:y", "adm:restart:confirm") and _open_attempt["uid"] is not None:
        await send_notice(context.bot, OWNER_ID, _tr("⏳ Сначала дождись завершения команды открытия.", "⏳ Wait for the open command to finish first."), kind="warn")
        return

    if data == "adm:menu":
        await _edit_card_query(query,
            admin_header(),
            parse_mode=ParseMode.HTML, reply_markup=admin_menu_keyboard(),
        )

    elif data in ("adm:users", "adm:list"):
        await refresh_unknown_usernames(context.bot)
        await _edit_card_query(query, format_user_list(), parse_mode=ParseMode.HTML, reply_markup=admin_users_keyboard())

    elif data == "adm:notify":
        open_log["notify_owner"] = not open_log.get("notify_owner")
        _save_open_log()
        await _edit_card_query(query, admin_header(), parse_mode=ParseMode.HTML, reply_markup=admin_menu_keyboard())

    elif data in ("adm:shot", "adm:weekly"):
        flag = "owner_shot" if data == "adm:shot" else "weekly"
        _features[flag] = not _features.get(flag, flag == "weekly")
        _save_features()
        await _edit_card_query(query, admin_header(), parse_mode=ParseMode.HTML, reply_markup=admin_menu_keyboard())

    elif data == "adm:admins":
        await _edit_card_query(query, admins_card_text(), parse_mode=ParseMode.HTML, reply_markup=admins_keyboard())

    elif data == "adm:admnew":
        await refresh_unknown_usernames(context.bot)
        candidates = sorted(allowed_users - blocked_users - {OWNER_ID} - set(_admin_ids()))
        if not candidates:
            await _edit_card_query(query, _tr(
                "🤷 Некого назначать: сначала добавь пользователей в разделе «Пользователи».",
                "🤷 No candidates yet. Add someone under Users first.",
            ),
                                   reply_markup=admin_back_keyboard("adm:admins"))
            return
        kb = [[InlineKeyboardButton(f"🛡 {display_name_for(u)}", callback_data=f"admadd:{u}")] for u in candidates]
        kb.append([InlineKeyboardButton(_tr("‹ Назад", "‹ Back"), callback_data="adm:admins")])
        await _edit_card_query(query, _tr("🛡 Кого назначить администратором?", "🛡 Who should become an administrator?"), reply_markup=InlineKeyboardMarkup(kb))

    elif data.startswith("admadd:"):
        uid = int(data.split(":")[1])
        if uid == OWNER_ID or uid in blocked_users or uid not in allowed_users:
            await _edit_card_query(query, _tr("Этого пользователя назначить нельзя.", "This user cannot become an administrator."), reply_markup=admin_back_keyboard("adm:admins"))
            return
        if not data.endswith(":y"):
            await _edit_card_query(query,
                _tr(
                    "🛡 <b>Назначить {} администратором?</b>\nОн сможет одобрять вход и управлять подписками "
                    "пользователей.",
                    "🛡 <b>Make {} an administrator?</b>\nThey'll be able to approve access requests and manage "
                    "subscriptions.",
                ).format(display_name_html(uid)),
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton(_tr("✅ Да, назначить", "✅ Yes, appoint"), callback_data=f"admadd:{uid}:y")],
                    [InlineKeyboardButton(_tr("‹ Отмена", "‹ Cancel"), callback_data="adm:admnew")]]))
            return
        if uid not in _admin_ids():
            _features["admins"] = _admin_ids() + [uid]
            _save_features()
            log.info("Назначен администратор %s", uid)
            await send_notice(context.bot, uid,
                              _tr(
                                  "🛡 <b>Вас назначили администратором</b>\nТеперь можно одобрять вход и управлять подписками. "
                                  "Нажмите /start — внизу появится кнопка «🛡 Модерация».",
                                  "🛡 <b>You're now an administrator</b>\nYou can approve access requests and manage subscriptions. "
                                  "Send /start to see the “🛡 Moderation” button below.",
                              ), kind="role")
        await _edit_card_query(query, admins_card_text(), parse_mode=ParseMode.HTML, reply_markup=admins_keyboard())

    elif data.startswith("admdel:"):
        uid = int(data.split(":")[1])
        if not data.endswith(":y"):
            await _edit_card_query(query,
                _tr("➖ <b>Снять {} с роли администратора?</b>", "➖ <b>Remove {} as an administrator?</b>").format(display_name_html(uid)),
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton(_tr("✅ Да, снять", "✅ Yes, remove role"), callback_data=f"admdel:{uid}:y")],
                    [InlineKeyboardButton(_tr("‹ Отмена", "‹ Cancel"), callback_data="adm:admins")]]))
            return
        if _demote_admin(uid):
            log.info("Снят администратор %s", uid)
            await _purge_staff_msgs(context.bot, uid)
            await send_notice(context.bot, uid, _tr(
                "Роль администратора снята. Нажмите /start, чтобы обновить кнопки.",
                "Your administrator role was removed. Send /start to refresh the buttons.",
            ), kind="role")
        await _edit_card_query(query, admins_card_text(), parse_mode=ParseMode.HTML, reply_markup=admins_keyboard())

    elif data == "adm:add":
        pending_admin_action[query.from_user.id] = "add"
        await _edit_card_query(query,
            _tr(
                "➕ Пришли следующим сообщением @username или числовой Telegram ID.\n\nЕсли человек ещё не писал "
                "боту, по @username он попадёт в лист ожидания и получит доступ автоматически, как только нажмёт "
                "/start.",
                "➕ Send the person's @username or numeric Telegram ID in your next message.\n\nIf they haven't "
                "contacted the bot yet, adding their @username puts them on the waiting list. They'll get access "
                "automatically when they send /start.",
            ),
            reply_markup=admin_back_keyboard("adm:users"),
        )

    elif data == "adm:remove":
        await refresh_unknown_usernames(context.bot)
        candidates = sorted(allowed_users - {OWNER_ID})
        if not candidates:
            await _edit_card_query(query, _tr("🤷 Удалять некого — список пуст.", "🤷 The list is empty. There's no one to remove."), reply_markup=admin_back_keyboard("adm:users"))
            return
        kb = [[InlineKeyboardButton(f"➖ {display_name_for(uid)}", callback_data=f"admrm:{uid}")] for uid in candidates]
        kb.append([InlineKeyboardButton(_tr("‹ Назад", "‹ Back"), callback_data="adm:users")])
        await _edit_card_query(query, _tr("➖ Кого удалить?", "➖ Who do you want to remove?"), reply_markup=InlineKeyboardMarkup(kb))

    elif data == "adm:block":
        await refresh_unknown_usernames(context.bot)
        candidates = sorted(allowed_users - {OWNER_ID})
        if not candidates:
            await _edit_card_query(query, _tr("🤷 Блокировать некого — список пуст.", "🤷 The list is empty. There's no one to block."), reply_markup=admin_back_keyboard("adm:users"))
            return
        kb = [[InlineKeyboardButton(f"🚫 {display_name_for(uid)}", callback_data=f"admblock:{uid}")] for uid in candidates]
        kb.append([InlineKeyboardButton(_tr("‹ Назад", "‹ Back"), callback_data="adm:users")])
        await _edit_card_query(query, _tr("🚫 Кого заблокировать?", "🚫 Who do you want to block?"), reply_markup=InlineKeyboardMarkup(kb))

    elif data == "adm:unblock":
        await refresh_unknown_usernames(context.bot)
        if not blocked_users:
            await _edit_card_query(query, _tr("✅ Заблокированных нет.", "✅ No blocked users."), reply_markup=admin_back_keyboard("adm:users"))
            return
        kb = [[InlineKeyboardButton(f"🔓 {display_name_for(uid)}", callback_data=f"admunblock:{uid}")] for uid in sorted(blocked_users)]
        kb.append([InlineKeyboardButton(_tr("‹ Назад", "‹ Back"), callback_data="adm:users")])
        await _edit_card_query(query, _tr("🔓 Кого разблокировать?", "🔓 Who do you want to unblock?"), reply_markup=InlineKeyboardMarkup(kb))

    elif data == "adm:pending":
        if not pending_usernames:
            await _edit_card_query(query, _tr("✅ Лист ожидания пуст.", "✅ The waiting list is empty."), reply_markup=admin_back_keyboard("adm:users"))
            return
        kb = [[InlineKeyboardButton(f"❌ @{uname}", callback_data=f"admpendrm:{uname}")] for uname in sorted(pending_usernames)]
        kb.append([InlineKeyboardButton(_tr("‹ Назад", "‹ Back"), callback_data="adm:users")])
        await _edit_card_query(query,
            _tr(
                "⏳ Эти люди ещё не писали боту. Нажми на @username, чтобы убрать из листа ожидания:",
                "⏳ These people haven't contacted the bot yet. Tap a @username to remove it from the waiting list:",
            ),
            reply_markup=InlineKeyboardMarkup(kb),
        )

    elif data == "adm:backup":
        text, kb = backup_screen()
        await _edit_card_query(query, text, parse_mode=ParseMode.HTML, reply_markup=kb)

    elif data == "adm:backup:freq":
        cur = backup_every_days()
        nxt = BACKUP_FREQ_CYCLE[(BACKUP_FREQ_CYCLE.index(cur) + 1) % len(BACKUP_FREQ_CYCLE)]
        _save_backup_state(every_days=nxt)
        text, kb = backup_screen()
        await _edit_card_query(query, text, parse_mode=ParseMode.HTML, reply_markup=kb)

    elif data == "adm:backup:send":
        ok = await send_backup(context.bot, manual=True)
        if not ok:
            await send_notice(context.bot, OWNER_ID, _tr(
                "⚠️ Не получилось собрать или отправить бэкап — подробности в bot.log.",
                "⚠️ Could not create or send the backup. See bot.log for details.",
            ), kind="warn")

    elif data == "adm:restore:n":
        pending_restore.clear()
        await _edit_card_query(query, _tr("✖️ Восстановление отменено, ничего не изменено.", "✖️ Restore canceled. No changes made."), reply_markup=admin_back_keyboard())

    elif data == "adm:restore:y":
        files = pending_restore.get("files")
        if not files:
            await _edit_card_query(query, _tr(
                "⌛ Файл бэкапа уже не актуален — пришли его заново.",
                "⌛ This backup upload has expired. Send the file again.",
            ), reply_markup=admin_back_keyboard())
            return
        await _edit_card_query(query, _tr(
            "⏳ Сначала сохраняю текущее состояние на случай отката…",
            "⏳ Saving the current data in case you need to roll back…",
        ))
        if not await send_backup(context.bot, manual=True):
            await _edit_card_query(query, _tr(
                "⚠️ Не удалось сохранить текущее состояние — восстановление остановлено, ничего не изменено.",
                "⚠️ Could not save the current data. Restore stopped before any changes were made.",
            ),
                                          reply_markup=admin_back_keyboard())
            return
        _restoring["v"] = True
        try:
            for name, raw in files.items():
                path = os.path.join(APP_DIR, name)
                tmp = path + ".restore.tmp"
                with open(tmp, "wb") as f:
                    f.write(raw)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, path)
        except Exception as e:
            _restoring["v"] = False
            log.error("Восстановление из бэкапа не удалось: %s", e)
            await _edit_card_query(query, _tr(
                "⚠️ Ошибка при записи файлов: {}\nПрошлое состояние лежит в файле выше — можно прислать его обратно.",
                "⚠️ Could not write the files: {}\nThe file above contains your previous data. Send it back to "
                "restore it.",
            ).format(html.escape(str(e))),
                                          reply_markup=admin_back_keyboard())
            return
        pending_restore.clear()
        log.info("Данные восстановлены из бэкапа: %s", ", ".join(files))
        await _edit_card_query(query, _tr(
            "✅ <b>Данные восстановлены.</b>\nПерезапускаюсь, чтобы подхватить их — через несколько секунд "
            "пришлю отчёт.",
            "✅ <b>Data restored.</b>\nRestarting to load the restored data. You'll get a report in a few seconds.",
        ),
                                      parse_mode=ParseMode.HTML)
        mark_stop(_tr("восстановление из бэкапа", "backup restore"))
        schedule_bot_restart()

    elif data == "adm:update":
        if getattr(sys, "frozen", False):
            await _edit_card_query(query, _tr(
                "⚠️ Бот собран в .exe — обновление кода файлом недоступно. Нужен запуск через python gate_bot.py.",
                "⚠️ This bot runs as an .exe and cannot accept code updates by file. Start it with python "
                "gate_bot.py.",
            ),
                                          reply_markup=admin_back_keyboard())
            return
        pending_update.clear()
        pending_admin_action[OWNER_ID] = "update_code"
        await _edit_card_query(query,
            _tr(
                "🆙 <b>Обновление кода</b>\n{}\nПришли сюда новый файл <b>.py</b> (как документ, скрепкой). Я "
                "проверю его, покажу, что изменилось, и спрошу подтверждение.\n\n🛟 Прошлая версия сохранится. Если "
                "новая не запустится — вернусь на прошлую сам.",
                "🆙 <b>Update code</b>\n{}\nAttach the new <b>.py</b> file as a document. I'll check it, show you "
                "the changes and ask for confirmation.\n\n🛟 I'll save the current version and restore it "
                "automatically if the new version fails to start.",
            ).format(BAR),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(_tr("✖️ Отмена", "✖️ Cancel"), callback_data="adm:update:n")]]))

    elif data == "adm:update:n":
        pending_update.clear()
        if pending_admin_action.get(OWNER_ID) == "update_code":
            pending_admin_action.pop(OWNER_ID, None)
        await _edit_card_query(query, _tr("✖️ Обновление отменено, код не менялся.", "✖️ Update canceled. The code is unchanged."), reply_markup=admin_back_keyboard())

    elif data == "adm:update:y":
        raw = pending_update.get("code")
        if not raw:
            await _edit_card_query(query, _tr("⌛ Файл уже не актуален — пришли его заново.", "⌛ This upload has expired. Send the file again."), reply_markup=admin_back_keyboard())
            return
        try:
            install_code_update(raw)
        except Exception as e:
            log.error("Обновление кода не удалось: %s", e)
            try:
                os.remove(_UPDATE_MARK)
            except OSError:
                pass
            await _edit_card_query(query, _tr(
                "⚠️ Не удалось записать файл: {}\nКод не изменён.",
                "⚠️ Could not write the file: {}\nThe code is unchanged.",
            ).format(html.escape(str(e))),
                                          reply_markup=admin_back_keyboard())
            return
        pending_update.clear()
        pending_admin_action.pop(OWNER_ID, None)
        log.info("Код бота обновлён из Telegram (%d байт).", len(raw))
        await _edit_card_query(query, _tr(
            "✅ <b>Код обновлён.</b>\nПерезапускаюсь — через несколько секунд пришлю отчёт.",
            "✅ <b>Code updated.</b>\nRestarting now. You'll get a report in a few seconds.",
        ),
                                      parse_mode=ParseMode.HTML)
        mark_stop(_tr("обновление кода из Telegram", "code update via Telegram"))
        schedule_bot_restart()

    elif data == "adm:restart":
        kb = [
            [InlineKeyboardButton(_tr("✅ Да, перезапустить", "✅ Yes, restart"), callback_data="adm:restart:confirm")],
            [InlineKeyboardButton(_tr("‹ Назад", "‹ Back"), callback_data="adm:menu")],
        ]
        await _edit_card_query(query,
            _tr(
                "🔄 <b>Перезапустить бота?</b>\nОн на несколько секунд отключится от Telegram и поднимется заново с"
                " обновлённым кодом (если запущен через run_bot_loop.bat).",
                "🔄 <b>Restart the bot?</b>\nThe bot will disconnect from Telegram for a few seconds. If you "
                "launched it with run_bot_loop.bat, it will restart with the updated code.",
            ),
            parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(kb),
        )

    elif data == "adm:restart:confirm":
        await _edit_card_query(query,
            _tr(
                "🔄 Перезапускаюсь, чтобы подхватить обновления кода…\nЧерез несколько секунд пришлю отчёт, что "
                "снова на связи.",
                "🔄 Restarting to load the updated code…\nI'll let you know when I'm back online in a few seconds.",
            )
        )
        log.info("Перезапуск бота запрошен владельцем через админ-панель.")
        mark_stop(_tr("перезапуск кнопкой в админке", "restart from the admin panel"))
        schedule_bot_restart()

    elif data.startswith("admpendrm:"):
        uname = data.split(":", 1)[1]
        pending_usernames.discard(uname)
        save_users(allowed_users, blocked_users, pending_usernames, known_usernames)
        log.info("Убран из листа ожидания: @%s", uname)
        await _edit_card_query(query, _tr("🗑 @{} убран из листа ожидания.", "🗑 Removed @{} from the waiting list.").format(uname), reply_markup=admin_back_keyboard("adm:users"))

    elif data.startswith("admrm:"):
        uid = int(data.split(":")[1])
        name = display_name_for(uid)
        name_link = display_name_html(uid)
        if not data.endswith(":y"):
            await _edit_card_query(query,
                _tr(
                    "🗑 <b>Удалить пользователя {}?</b>\nОн потеряет доступ к боту.",
                    "🗑 <b>Remove user {}?</b>\nThey'll lose access to the bot.",
                ).format(name_link),
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton(_tr("✅ Да, удалить", "✅ Yes, remove"), callback_data=f"admrm:{uid}:y")],
                    [InlineKeyboardButton(_tr("‹ Отмена", "‹ Cancel"), callback_data="adm:users")]]))
            return
        allowed_users.discard(uid)
        _demote_admin(uid)
        save_users(allowed_users, blocked_users, pending_usernames, known_usernames)
        log.info("Удалён пользователь %s (админ-панель)", uid)
        await _edit_card_query(query, _tr("🗑 Пользователь {} удалён.", "🗑 Removed user {}.").format(name),
                                       parse_mode=ParseMode.HTML, reply_markup=admin_back_keyboard("adm:users"))

    elif data.startswith("admblock:"):
        uid = int(data.split(":")[1])
        name = display_name_for(uid)
        name_link = display_name_html(uid)
        if not data.endswith(":y"):
            await _edit_card_query(query,
                _tr(
                    "🚫 <b>Заблокировать {}?</b>\nДоступ пропадёт, пока ты не разблокируешь.",
                    "🚫 <b>Block {}?</b>\nThey'll lose access until you unblock them.",
                ).format(name_link),
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton(_tr("✅ Да, заблокировать", "✅ Yes, block"), callback_data=f"admblock:{uid}:y")],
                    [InlineKeyboardButton(_tr("‹ Отмена", "‹ Cancel"), callback_data="adm:users")]]))
            return
        allowed_users.discard(uid)
        _demote_admin(uid)
        blocked_users.add(uid)
        save_users(allowed_users, blocked_users, pending_usernames, known_usernames)
        log.info("Заблокирован пользователь %s", uid)
        await _edit_card_query(query, _tr("🚫 Пользователь {} заблокирован.", "🚫 User {} is blocked.").format(name),
                                       parse_mode=ParseMode.HTML, reply_markup=admin_back_keyboard("adm:users"))

    elif data.startswith("admunblock:"):
        uid = int(data.split(":")[1])
        name = display_name_for(uid)
        blocked_users.discard(uid)
        save_users(allowed_users, blocked_users, pending_usernames, known_usernames)
        log.info("Разблокирован пользователь %s", uid)
        await _edit_card_query(query,
            _tr(
                "✅ Пользователь {} разблокирован.\nЧтобы вернуть доступ — добавь его через ➕.",
                "✅ User {} is unblocked.\nTap ➕ to add them again and restore access.",
            ).format(name),
            parse_mode=ParseMode.HTML, reply_markup=admin_back_keyboard("adm:users"),
        )


_handled_requests: dict[int, float] = {}   # uid -> когда заявку обработали (защита от двойного нажатия)


async def request_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    actor = query.from_user.id
    if not is_staff(actor):
        await query.answer(_tr("Нет прав.", "Permission denied."), show_alert=True)
        return

    _, action, uid_str = query.data.split(":")
    uid = int(uid_str)
    if time.monotonic() - _handled_requests.get(uid, -1e9) < 600:
        await query.answer(_tr("Эту заявку уже обработали.", "This request has already been processed."), show_alert=True)
        try:
            await query.message.delete()
        except Exception:
            pass
        return
    _handled_requests[uid] = time.monotonic()
    pending_requests.discard(uid)
    # у остальных (владелец/админы) такая же заявка уже не нужна; это сообщение сейчас отредактируем
    await _drop_staff_msgs(context.bot, f"req:{uid}", keep=(query.message.chat_id, query.message.message_id))

    if action == "approve":
        allowed_users.add(uid)
        save_users(allowed_users, blocked_users, pending_usernames, known_usernames)
        log.info("Заявка одобрена: %s (решил %s)", uid, actor)
        await _audit(context.bot, actor, _tr("одобрил(а) заявку: {}", "approved the request from {}").format(display_name_html(uid)))
        await query.answer(_tr("Одобрено", "Approved"))
        await _edit_card_query(query, _tr("✅ Пользователь <code>{}</code> получил доступ.", "✅ User <code>{}</code> now has access.").format(uid), parse_mode=ParseMode.HTML,
                                      reply_markup=ack_kb())
        await send_notice(context.bot, uid, _tr(
            "🎉 <b>Доступ открыт!</b>\nНажми /start, чтобы появились кнопки управления.",
            "🎉 <b>Access granted!</b>\nSend /start to see the controls.",
        ),
                          kind="acc")
    else:
        log.info("Заявка отклонена: %s (решил %s)", uid, actor)
        await _audit(context.bot, actor, _tr("отклонил(а) заявку: {}", "declined the request from {}").format(display_name_html(uid)))
        await query.answer(_tr("Отклонено", "Declined"))
        await _edit_card_query(query, _tr("❌ Пользователю <code>{}</code> отказано в доступе.", "❌ Access denied for user <code>{}</code>.").format(uid), parse_mode=ParseMode.HTML,
                                      reply_markup=ack_kb())
        await send_notice(context.bot, uid,
                          _tr(
                              "😔 К сожалению, доступ не одобрен.\nЕсли это ошибка — напиши владельцу: {}",
                              "😔 Your access request was declined.\nIf you think this was a mistake, contact the owner: {}",
                          ).format(OWNER_CONTACT), kind="acc")


async def handle_pending_admin_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if is_staff(user_id) and pending_admin_action.get(user_id) == "add":
        pending_admin_action.pop(user_id, None)
        text = (update.message.text or "").strip()
        users_kb = admin_users_keyboard() if user_id == OWNER_ID else mod_users_keyboard()

        if not text:
            await edit_or_send_clean(update, context, _tr(
                "Пусто. Открой раздел «Пользователи» → ➕ Добавить и попробуй снова.",
                "Empty message. Go to Users → ➕ Add and try again.",
            ),
                                      reply_markup=users_kb)
            return

        result = add_user_identifier(text)
        await _audit(context.bot, user_id, _tr("добавил(а) пользователя: {}", "added a user: {}").format(html.escape(text[:60])))
        await edit_or_send_clean(update, context, result, parse_mode=ParseMode.HTML, reply_markup=users_kb)
        return

    # Подписки: ввод даты для продления либо пересланное владельцем SMS/уведомление о зачислении.
    if is_staff(user_id) and await handle_owner_sub_text(update, context):
        return

    # Любой другой "случайный" текст (не команда, не кнопка, не ожидаемый ввод) —
    # раньше просто молча оставался висеть в чате навсегда. Заблокированным/чужим
    # не отвечаем из соображений безопасности, но само сообщение всё равно чистим,
    # чтобы не копилось. Своим/разрешённым — короткая подсказка, тоже без накопления.
    if user_id in blocked_users or user_id not in allowed_users:
        await _delete_user_message(update)
        return
    await _delete_user_message(update)


_startup_info: dict = {"reason": "", "ld": "already", "downtime": "", "crash": None}

RUN_STATE_FILE = os.path.join(APP_DIR, "run_state.json")   # "бот жив" / причина последней остановки
CRASH_FILE = os.path.join(APP_DIR, "last_crash.json")       # последняя необработанная ошибка, уронившая бота


def _read_json_safe(path: str):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _write_run_state(**fields) -> None:
    try:
        state = _read_json_safe(RUN_STATE_FILE) or {}
        state.update(fields)
        _atomic_write_json(RUN_STATE_FILE, state)
    except Exception as e:
        log.warning("Не удалось записать %s: %s", RUN_STATE_FILE, e)


def mark_stop(reason: str) -> None:
    """Бот останавливается сам и знает почему (рестарт командой, Ctrl+C и т.п.)."""
    _write_run_state(clean=True, reason=reason, stopped=datetime.now().isoformat(timespec="seconds"))


def heartbeat() -> None:
    _write_run_state(last_alive=datetime.now().isoformat(timespec="seconds"))


async def heartbeat_job(context) -> None:
    heartbeat()


def explain_crash(exc_type: str, msg: str) -> str:
    low = f"{exc_type} {msg}".lower()
    if any(x in low for x in ("getaddrinfo", "networkerror", "connecterror", "timedout", "connecttimeout", "network is unreachable")):
        return _tr(
            "Нет связи с Telegram — интернет/DNS ещё не поднялся (обычно сразу после включения ПК или обрыв "
            "сети)",
            "Can't reach Telegram. The connection or DNS may still be starting after a reboot or network outage.",
        )
    if "conflict" in low:
        return _tr(
            "Запущена вторая копия бота (Telegram Conflict) — закрой лишнее окно/процесс",
            "Another copy of the bot is running (Telegram Conflict). Close the extra window or stop the other"
            " process.",
        )
    if "invalidtoken" in low or "unauthorized" in low:
        return _tr(
            "Telegram не принял токен бота — проверь bot_token в config.json",
            "Telegram rejected the bot token. Check bot_token in config.json.",
        )
    return f"{exc_type}: {msg}"[:250]


def record_crash(exc: BaseException) -> None:
    """Сохраняет, чем именно упал бот, чтобы при следующем старте сообщить это владельцу."""
    try:
        prev = _read_json_safe(CRASH_FILE) or {}
        sig = f"{type(exc).__name__}: {exc}"[:300]
        same = prev.get("sig") == sig
        _atomic_write_json(CRASH_FILE, {
            "sig": sig,
            "type": type(exc).__name__,
            "msg": str(exc)[:300],
            "first": prev.get("first") if same else datetime.now().isoformat(timespec="seconds"),
            "last": datetime.now().isoformat(timespec="seconds"),
            "count": (prev.get("count", 1) + 1) if same else 1,
        })
        _write_run_state(clean=False, reason="crash")
    except Exception:
        pass


def _fmt_ts(iso: str | None) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%d.%m %H:%M")
    except Exception:
        return "?"


def detect_start_reason(emulator_was_down: bool) -> None:
    """Выясняет, почему бот сейчас стартует, и заполняет _startup_info."""
    prev = _read_json_safe(RUN_STATE_FILE)
    crash = _read_json_safe(CRASH_FILE)
    now = datetime.now()
    _startup_info["downtime"] = ""
    _startup_info["crash"] = None

    last_alive = prev.get("last_alive") if prev else None
    if crash:
        _startup_info["crash"] = crash
        n = int(crash.get("count", 1))
        _startup_info["reason"] = (_tr("💥 Бот упал с ошибкой и был поднят автоматически", "💥 The bot crashed and restarted automatically")
                                   + (_tr(" (падал {} раз подряд)", " (consecutive crashes: {})").format(n) if n > 1 else ""))
        try:
            os.remove(CRASH_FILE)
        except OSError:
            pass
    elif prev is None:
        _startup_info["reason"] = _tr("🆕 Первый запуск (или удалён run_state.json)", "🆕 First launch or run_state.json was deleted")
    elif prev.get("clean"):
        _startup_info["reason"] = f"🔄 {prev.get('reason', _tr("плановый перезапуск", "scheduled restart"))}"
    elif emulator_was_down:
        _startup_info["reason"] = (_tr(
            "⚡ Предыдущий сеанс оборвался без предупреждения, эмулятор тоже выключен — скорее всего, ПК "
            "выключился или перезагрузился (питание, обновление Windows)",
            "⚡ The last session ended unexpectedly and the emulator was off. The PC may have shut down or "
            "restarted due to power loss or a Windows update.",
        ))
    else:
        _startup_info["reason"] = (_tr(
            "🪟 Предыдущий сеанс оборвался без предупреждения, но эмулятор работал — закрыли окно бота или "
            "процесс был убит",
            "🪟 The last session ended unexpectedly while the emulator was running. The bot window may have "
            "been closed or the process stopped.",
        ))

    stopped = (prev or {}).get("stopped") or last_alive
    if stopped:
        try:
            mins = int((now - datetime.fromisoformat(stopped)).total_seconds() // 60)
            if mins >= 1:
                if mins >= 1440:
                    span = _tr("{} д {} ч", "{} d {} h").format(mins // 1440, mins % 1440 // 60)
                elif mins >= 60:
                    span = _tr("{} ч {} мин", "{} h {} min").format(mins // 60, mins % 60)
                else:
                    span = _tr("{} мин", "{} min").format(mins)
                _startup_info["downtime"] = (f"{_fmt_ts(stopped)} → {now.strftime('%d.%m %H:%M')} (~{span})")
        except Exception:
            pass

    _write_run_state(clean=False, reason="", started=now.isoformat(timespec="seconds"),
                     pid=os.getpid(), last_alive=now.isoformat(timespec="seconds"), stopped=None)


async def notify_owner_startup(app) -> None:
    """post_init-хук python-telegram-bot: шлёт владельцу отчёт о запуске сразу после
    успешного подключения к Telegram: почему бот стартовал, сколько не был на связи
    и в каком состоянии эмулятор/PalGate — с конкретной причиной, если что-то не поднялось.
    Через send_clean — если перед этим висело "🔄 Перезапускаюсь...", оно
    стирается и заменяется этим отчётом, а не остаётся рядом."""
    try:
        bar = "▬▬▬▬▬▬▬▬▬▬▬▬"
        ld = _startup_info.get("ld", "already")
        ld_err = _last_ld_error.get("info")
        problem = (ld == "failed")
        crash = _startup_info.get("crash")

        lines = [_tr("🟡 <b>Бот запущен, но есть проблема</b>", "🟡 <b>Bot started with a warning</b>") if problem else _tr("🟢 <b>Бот запущен</b>", "🟢 <b>Bot started</b>"), bar]
        lines.append(f"🕒 {datetime.now().strftime('%d.%m.%Y %H:%M')}")
        if _startup_info.get("reason"):
            lines.append(_tr("📌 <b>Причина запуска:</b> {}", "📌 <b>Startup reason:</b> {}").format(html.escape(_startup_info['reason'])))
        if crash:
            lines.append(_tr("🧨 <b>Чем упал:</b> {}", "🧨 <b>Crash details:</b> {}").format(html.escape(explain_crash(crash.get('type', ''), crash.get('msg', '')))))
            lines.append(f"<code>{html.escape((crash.get('type', '') + ': ' + crash.get('msg', ''))[:200])}</code>")
        if _startup_info.get("downtime"):
            lines.append(_tr("⏱ <b>Не было на связи:</b> {}", "⏱ <b>Time offline:</b> {}").format(html.escape(_startup_info['downtime'])))
        lines.append(bar)
        if ld == "already":
            lines.append(_tr("📱 <b>LDPlayer:</b> ✅ работал", "📱 <b>LDPlayer:</b> ✅ already running"))
        elif ld == "started":
            lines.append(_tr(
                "📱 <b>LDPlayer:</b> 🔄 был выключен — поднят автоматически, PalGate запущен ✅",
                "📱 <b>LDPlayer:</b> 🔄 was off. Started automatically with PalGate ✅",
            ))
        else:
            lines.append(_tr("📱 <b>LDPlayer:</b> ❌ поднять не удалось", "📱 <b>LDPlayer:</b> ❌ could not start"))
            if ld_err:
                lines.append(f"⚠️ <b>{html.escape(ld_err['title'])}</b>")
                lines.append(f"<i>{html.escape(ld_err['cause'])}</i>")
                lines.append(_tr("🛠 <b>Что делать:</b> {}", "🛠 <b>Next step:</b> {}").format(html.escape(ld_err['hint'])))
                if ld_err.get("details"):
                    lines.append(f"🔎 <code>{html.escape(ld_err['details'])}</code>")
            else:
                lines.append(_tr("🛠 Отправь /restartld", "🛠 Send /restartld"))
        await send_clean(app.bot, OWNER_ID, "\n".join(lines), parse_mode=ParseMode.HTML)
    except Exception as e:
        log.error("Не удалось отправить уведомление о запуске владельцу: %s", e)


# ============================================================
# ПОДПИСКА
# ------------------------------------------------------------
# 150 сом / 30 дней, оплата переводом на MBank.
#
# Как работает:
#   1. Пользователь жмёт «💳 Подписка» — бот показывает QR MBank (получатель
#      подставляется сам), кнопку «Открыть в MBank» и сумму, которую надо ввести.
#   2. Пользователь нажимает «✅ Я оплатил» → владельцу приходит запрос с кнопками
#      «✅ Подтвердить / ❌ Отклонить» (пользователь может приложить скриншот чека).
#      Подтвердил — подписка продлевается, пользователь получает уведомление.
#      (Дополнительно, если владелец пришлёт боту текст SMS/уведомления о зачислении,
#      платёж с такой суммой засчитается сам — необязательно.)
#
# Всё хранится в subscriptions.json рядом с allowed_users.json.
# Существующая логика доступа (allowed_users) не меняется: подписка —
# это дополнительная проверка только на кнопку «Открыть ворота».
# ============================================================

SUBS_FILE = os.path.join(APP_DIR, "subscriptions.json")
SUBS_BACKUP_FILE = SUBS_FILE + ".bak"

SUB_BUTTON_TEXT = _tr("💳 Подписка", "💳 Subscription")
SUB_BUY_BUTTON_TEXT = _tr("💳 Оформить подписку", "💳 Subscribe")   # единственная кнопка у тех, у кого нет активной подписки
SUB_TRIAL_DAYS_MIGRATION = 30   # пробный период всем, кто уже был в allowed_users на момент обновления
SUB_ANNOUNCE = True             # один раз разослать существующим пользователям сообщение об обновлении
PAY_TTL_HOURS = 24              # сколько живёт неоплаченный платёж (сумма «держится» за пользователем)
REMIND_DAYS = (3, 1)            # за сколько дней напоминать об окончании
INCOMING_KEEP_HOURS = 72        # сколько хранить зафиксированные поступления для сопоставления
PAYMENTS_POLL_INTERVAL = 30     # сек: сопоставление платежей (+ чтение уведомлений, если включено)
SUBS_JOB_INTERVAL = 3600        # сек: проверка сроков/напоминания

DEFAULT_SUB_SETTINGS = {
    "price": 150,
    "days": 30,
    "phone": "",            # номер MBank, куда переводят (задаётся /setpay)
    "holder": "",
    "unique_kopecks": False,  # 150.37 вместо 150 — однозначное сопоставление, если MBank принимает копейки
    "adb_poll": False,        # читать уведомления MBank из LDPlayer
    "qr_link": "",
    "notif_hint": "mbank|mb_kyrgyz|maanavan",  # regexp по имени пакета приложения MBank
}


def _subs_default() -> dict:
    return {
        "users": {},        # "uid" -> {until, trial, free, notified:{}}
        "payments": [],     # ожидающие/завершённые платежи
        "incoming": [],     # зафиксированные поступления денег
        "settings": dict(DEFAULT_SUB_SETTINGS),
        "seen_keys": [],    # ключи уже обработанных уведомлений (дедупликация)
        "announced": False,
    }


_subs_broken = {"v": False}   # если файл подписок не удалось прочитать — не запираем людей, а пускаем всех
_subs_migrated = {"v": False}


def _parse_subs(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    base = _subs_default()
    base.update({k: v for k, v in data.items() if k in base})
    merged = dict(DEFAULT_SUB_SETTINGS)
    merged.update(base.get("settings") or {})
    base["settings"] = merged
    return base


def load_subs() -> dict:
    if not os.path.exists(SUBS_FILE):
        data = _subs_default()
        until = (datetime.now() + timedelta(days=SUB_TRIAL_DAYS_MIGRATION)).isoformat(timespec="seconds")
        for uid in sorted(allowed_users):
            if uid != OWNER_ID:
                data["users"][str(uid)] = {"until": until, "trial": True, "free": False, "notified": {}}
        _atomic_write_json(SUBS_FILE, data)
        _subs_migrated["v"] = True
        log.info("Создан %s: пробный период %s дн. для %s пользователей",
                 SUBS_FILE, SUB_TRIAL_DAYS_MIGRATION, len(data["users"]))
        return data
    for path in (SUBS_FILE, SUBS_BACKUP_FILE):
        try:
            return _parse_subs(path)
        except Exception as e:
            log.error("Не удалось прочитать %s: %s", path, e)
    log.error("Файл подписок повреждён и резервная копия тоже — подписки временно ОТКЛЮЧЕНЫ (пускаю всех).")
    _subs_broken["v"] = True
    return _subs_default()


def save_subs() -> None:
    if _subs_broken["v"]:
        return
    if os.path.exists(SUBS_FILE):
        try:
            shutil.copyfile(SUBS_FILE, SUBS_BACKUP_FILE)
        except Exception as e:
            log.error("Не удалось сделать резервную копию %s: %s", SUBS_FILE, e)
    _atomic_write_json(SUBS_FILE, subs)


subs: dict = load_subs()


# ---------- форматирование ----------

def _fmt_dt(dt: datetime) -> str:
    return dt.strftime("%d.%m.%Y %H:%M")


def _fmt_amount(a: float) -> str:
    return f"{a:.2f}" if abs(a - round(a)) > 0.004 else str(int(round(a)))


def _fmt_left(delta: timedelta) -> str:
    secs = int(delta.total_seconds())
    if secs >= 86400:
        return _tr("{} дн.", "{} d").format(secs // 86400)
    if secs >= 3600:
        return _tr("{} ч.", "{} h").format(secs // 3600)
    return _tr("{} мин.", "{} min").format(max(secs // 60, 1))


def sub_until(uid: int) -> datetime | None:
    rec = subs["users"].get(str(uid))
    if not rec or not rec.get("until"):
        return None
    try:
        return datetime.fromisoformat(rec["until"])
    except Exception:
        return None


def sub_active(uid: int) -> bool:
    if uid == OWNER_ID or _subs_broken["v"]:
        return True
    rec = subs["users"].get(str(uid))
    if not rec:
        return False
    if rec.get("free"):
        return True
    until = sub_until(uid)
    return bool(until and until > datetime.now())


def sub_status_text(uid: int) -> str:
    if uid == OWNER_ID:
        return _tr("👑 Владелец — бессрочно", "👑 Owner · Permanent access")
    rec = subs["users"].get(str(uid))
    if rec and rec.get("free"):
        return _tr("♾ Бессрочный доступ", "♾ Permanent access")
    until = sub_until(uid)
    if not until:
        return _tr("🔒 Подписки нет", "🔒 No subscription")
    now = datetime.now()
    if until > now:
        label = _tr("🎁 Пробный период до", "🎁 Trial ends") if rec.get("trial") else _tr("✅ Подписка активна до", "✅ Subscription active until")
        return _tr("{} <b>{}</b> (осталось {})", "{} <b>{}</b> ({} left)").format(label, _fmt_dt(until), _fmt_left(until - now))
    return _tr("🔒 Подписка закончилась {}", "🔒 Subscription expired on {}").format(_fmt_dt(until))


def _price_text() -> str:
    s = subs["settings"]
    return _tr("{} сом / {} дн.", "{} KGS / {} days").format(_fmt_amount(float(s['price'])), int(s['days']))


# ---------- операции над подпиской ----------

def _rec(uid: int) -> dict:
    return subs["users"].setdefault(str(uid), {"until": None, "trial": False, "free": False, "notified": {}})


def sub_extend(uid: int, days: float, *, trial: bool = False) -> datetime:
    """Добавляет дни к остатку (если подписка ещё идёт) или считает от текущего момента."""
    rec = _rec(uid)
    now = datetime.now()
    base = now
    cur = sub_until(uid)
    if cur and cur > now:
        base = cur
    new = base + timedelta(days=days)
    rec.update({"until": new.isoformat(timespec="seconds"), "free": False, "trial": trial, "notified": {}})
    save_subs()
    return new


def sub_set_until(uid: int, when: datetime) -> None:
    rec = _rec(uid)
    rec.update({"until": when.isoformat(timespec="seconds"), "free": False, "trial": False, "notified": {}})
    save_subs()


def sub_set_free(uid: int, free: bool) -> None:
    rec = _rec(uid)
    rec["free"] = free
    rec["notified"] = {}
    save_subs()


def sub_end_now(uid: int) -> None:
    rec = _rec(uid)
    rec.update({"until": datetime.now().isoformat(timespec="seconds"), "free": False, "trial": False,
                "notified": {"exp": True}})  # владелец сам закончил — второе сообщение «закончилась» не шлём
    save_subs()


# ---------- бэкап в чат владельцу ----------
BACKUP_FILES = ("allowed_users.json", "subscriptions.json", "open_log.json", "last_open.json")
BACKUP_DEFAULT_DAYS = 30                 # по умолчанию раз в месяц; меняется кнопкой в админке
BACKUP_FREQ_CYCLE = (30, 7, 1, 0)        # по кругу: месяц → неделя → каждый день → выключен
BACKUP_FREQ_LABEL = {30: _tr("раз в месяц", "monthly"), 7: _tr("раз в неделю", "weekly"), 1: _tr("каждый день", "daily"), 0: _tr("выключен", "off")}
BACKUP_STATE_FILE = os.path.join(APP_DIR, "backup_state.json")


def make_backup_zip() -> bytes:
    """Архив с данными бота. config.json (токен) намеренно не включаем — он не должен лежать в переписке."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for fname in BACKUP_FILES:
            path = os.path.join(APP_DIR, fname)
            if os.path.exists(path):
                zf.write(path, arcname=fname)
    return buf.getvalue()


def _backup_state() -> dict:
    try:
        with open(BACKUP_STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_backup_state(**fields) -> None:
    st = _backup_state()
    st.update(fields)
    _atomic_write_json(BACKUP_STATE_FILE, st)


def _last_backup_at() -> datetime | None:
    try:
        return datetime.fromisoformat(_backup_state()["last"])
    except Exception:
        return None


def backup_every_days() -> int:
    d = _backup_state().get("every_days", BACKUP_DEFAULT_DAYS)
    return d if d in BACKUP_FREQ_LABEL else BACKUP_DEFAULT_DAYS


def backup_screen():
    last = _last_backup_at()
    days = backup_every_days()
    text = (_tr(
        "💾 <b>Бэкап и восстановление</b>\n{}\n🕒 Последний бэкап: <b>{}</b>\n🔁 Авто-бэкап в этот чат: "
        "<b>{}</b>\n\n📥 <b>Восстановить:</b> просто пришли сюда zip-файл бэкапа — я покажу, что в нём, и "
        "спрошу подтверждение.",
        "💾 <b>Backup and restore</b>\n{}\n🕒 Last backup: <b>{}</b>\n🔁 Automatic backups to this chat: "
        "<b>{}</b>\n\n📥 <b>Restore:</b> send the backup ZIP file here. I'll show you its contents and ask "
        "for confirmation.",
    ).format(BAR, last.strftime('%d.%m.%Y %H:%M') if last else _tr('ещё не отправлялся', 'no backups sent yet'), BACKUP_FREQ_LABEL[days]))
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(_tr("📤 Прислать бэкап сейчас", "📤 Send backup now"), callback_data="adm:backup:send")],
        [InlineKeyboardButton(_tr("🔁 Авто-бэкап: {}", "🔁 Automatic backups: {}").format(BACKUP_FREQ_LABEL[days]), callback_data="adm:backup:freq")],
        [InlineKeyboardButton(_tr("‹ Назад", "‹ Back"), callback_data="adm:menu")]])
    return text, kb


async def send_backup(bot, *, manual: bool) -> bool:
    now = datetime.now()
    try:
        data = make_backup_zip()
        users_total = len(allowed_users - {OWNER_ID})
        active = sum(1 for u in allowed_users if u != OWNER_ID and sub_active(u))
        caption = (_tr(
            "💾 Бэкап · {}\n👥 Пользователей: {} · с активной подпиской: {}\n🚪 Открываний в журнале: {}\n\n"
            "Восстановление: распакуй файлы в папку бота и перезапусти его.",
            "💾 Backup · {}\n👥 Users: {} · active subscriptions: {}\n🚪 Gate openings logged: {}\n\nTo restore, "
            "extract the files into the bot folder and restart the bot.",
        ).format(now.strftime('%d.%m.%Y %H:%M'), users_total, active, len(open_log['events'])))
        old_id = _backup_state().get("msg_id")
        msg = await bot.send_document(chat_id=OWNER_ID, document=io.BytesIO(data),
                                      filename=f"pallgate_backup_{now.strftime('%Y-%m-%d_%H%M')}.zip",
                                      caption=caption, reply_markup=close_kb())
        _save_backup_state(last=now.isoformat(timespec="seconds"), msg_id=msg.message_id)
        if old_id:
            try:
                await bot.delete_message(chat_id=OWNER_ID, message_id=old_id)   # в чате остаётся только последний бэкап
            except Exception:
                pass
        log.info("Бэкап отправлен владельцу (%s, %d байт)", "вручную" if manual else "авто", len(data))
        return True
    except Exception as e:
        log.error("Не удалось отправить бэкап: %s", e)
        return False


pending_restore: dict = {}   # {"files": {имя: байты}} — загруженный бэкап, ждёт подтверждения
RESTORE_MAX_BYTES = 5 * 1024 * 1024


def validate_backup_zip(raw: bytes) -> tuple[dict[str, bytes] | None, str]:
    """Проверяет архив бэкапа. Возвращает ({имя: содержимое}, описание) или (None, причина отказа).
    Берём только известные файлы по точному имени — ничего лишнего и никаких путей из архива."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except Exception:
        return None, _tr("это не zip-архив", "this file is not a ZIP archive")
    files: dict[str, bytes] = {}
    for info in zf.infolist():
        name = info.filename
        if name not in BACKUP_FILES:
            continue
        if info.file_size > RESTORE_MAX_BYTES:
            return None, _tr("файл {} слишком большой", "file {} is too large").format(name)
        data = zf.read(name)
        try:
            parsed = json.loads(data.decode("utf-8"))
        except Exception:
            return None, _tr("файл {} повреждён (не читается как JSON)", "file {} is corrupt or contains invalid JSON").format(name)
        ok = isinstance(parsed, dict)
        if name == "subscriptions.json":
            ok = ok and isinstance(parsed.get("users"), dict)
        elif name == "allowed_users.json":
            ok = ok and isinstance(parsed.get("allowed"), list)
        elif name == "open_log.json":
            ok = ok and isinstance(parsed.get("events"), list)
        if not ok:
            return None, _tr("файл {} имеет неожиданный формат", "file {} has an unexpected format").format(name)
        files[name] = data
    if not files:
        return None, _tr("в архиве нет файлов бэкапа этого бота", "the archive contains no backup files for this bot")
    lines = []
    if "allowed_users.json" in files:
        lines.append(_tr("👥 Пользователей с доступом: <b>{}</b>", "👥 Users with access: <b>{}</b>").format(len(json.loads(files['allowed_users.json'])['allowed'])))
    if "subscriptions.json" in files:
        sj = json.loads(files["subscriptions.json"])
        lines.append(_tr("💳 Подписок: <b>{}</b> · платежей: <b>{}</b>", "💳 Subscriptions: <b>{}</b> · payments: <b>{}</b>").format(len(sj['users']), len(sj.get('payments', []))))
    if "open_log.json" in files:
        lines.append(_tr("🚪 Открываний в журнале: <b>{}</b>", "🚪 Gate openings logged: <b>{}</b>").format(len(json.loads(files['open_log.json'])['events'])))
    return files, "\n".join(lines)


async def handle_backup_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Владелец прислал zip — предлагаем восстановить данные из него."""
    if update.effective_user.id != OWNER_ID:
        return
    doc = update.message.document
    if doc.file_size and doc.file_size > RESTORE_MAX_BYTES:
        await reply_clean(update, context, _tr("⚠️ Файл слишком большой для бэкапа этого бота.", "⚠️ This file is too large for a bot backup."))
        return
    try:
        tg_file = await context.bot.get_file(doc.file_id)
        raw = bytes(await tg_file.download_as_bytearray())
    except Exception as e:
        log.error("Не удалось скачать присланный бэкап: %s", e)
        await reply_clean(update, context, _tr("⚠️ Не получилось скачать файл. Попробуй ещё раз.", "⚠️ Could not download the file. Try again."))
        return
    files, info = validate_backup_zip(raw)
    if files is None:
        await reply_clean(update, context, _tr("⚠️ Это не подходящий бэкап: {}.", "⚠️ Invalid backup: {}.").format(info))
        return
    pending_restore.clear()
    pending_restore["files"] = files
    await reply_clean(
        update, context,
        _tr(
            "📥 <b>Восстановить из бэкапа?</b>\n{}\n📎 {}\n{}\n\n⚠️ Текущие данные будут заменены. Перед этим я "
            "пришлю бэкап текущего состояния — на случай, если нужно откатить.",
            "📥 <b>Restore from backup?</b>\n{}\n📎 {}\n{}\n\n⚠️ This will replace the current data. I'll send you a"
            " backup first in case you need to roll back.",
        ).format(BAR, html.escape(doc.file_name or 'backup.zip'), info),
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton(_tr("✅ Восстановить", "✅ Restore"), callback_data="adm:restore:y")],
            [InlineKeyboardButton(_tr("✖️ Отмена", "✖️ Cancel"), callback_data="adm:restore:n")]]))


# ---------- обновление кода файлом из Telegram (только владелец) ----------

pending_update: dict = {}   # {"code": байты, "name": имя} — присланный код, ждёт подтверждения
CODE_MAX_BYTES = 5 * 1024 * 1024
CODE_BACKUPS_KEEP = 5


def validate_code_upload(raw: bytes) -> tuple[bool, str]:
    """Проверка присланного .py до установки: кодировка, синтаксис, что это вообще этот бот."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return False, _tr("файл не в кодировке UTF-8", "file encoding must be UTF-8")
    try:
        tree = ast.parse(text)
    except SyntaxError as e:
        return False, _tr("синтаксическая ошибка в строке {}: {}", "syntax error on line {}: {}").format(e.lineno, e.msg)
    funcs = {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    if "main" not in funcs or "OWNER_ID" not in text:
        return False, _tr(
            "это не похоже на код этого бота (нет main() или OWNER_ID)",
            "this file is missing main() or OWNER_ID and does not look like this bot's code",
        )
    return True, ""


def install_code_update(raw: bytes) -> None:
    """Сохраняет прошлую версию, ставит новую атомарно и включает защиту от неудачного старта."""
    with open(_SELF_PATH, "rb") as f:
        old = f.read()
    shutil.copyfile(_SELF_PATH, _CODE_BAK)
    os.makedirs(_CODE_BAK_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    with open(os.path.join(_CODE_BAK_DIR, f"gate_bot_{stamp}.py"), "wb") as f:
        f.write(old)
    olds = sorted(n for n in os.listdir(_CODE_BAK_DIR) if n.startswith("gate_bot_") and n.endswith(".py"))
    for n in olds[:-CODE_BACKUPS_KEEP]:
        try:
            os.remove(os.path.join(_CODE_BAK_DIR, n))
        except OSError:
            pass
    with open(_UPDATE_MARK, "w", encoding="utf-8") as f:
        json.dump({"starts": 0, "at": datetime.now().isoformat(timespec="seconds")}, f)
    tmp = _SELF_PATH + ".new"
    with open(tmp, "wb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, _SELF_PATH)


async def notify_update_result(app) -> None:
    """После старта сообщает владельцу: обновление встало или произошёл откат."""
    text = None
    try:
        if os.path.exists(_UPDATE_NOTICE):
            os.remove(_UPDATE_NOTICE)
            text = (_tr(
                "↩️ <b>Новая версия кода не запустилась — вернул прошлую.</b>\nБот работает на старом коде. "
                "Проверь присланный файл (подробности в bot.log).",
                "↩️ <b>The new version failed to start. Restored the previous version.</b>\nThe bot is running "
                "again. Check the file you sent and see bot.log for details.",
            ))
        elif os.path.exists(_UPDATE_MARK):
            os.remove(_UPDATE_MARK)
            text = _tr(
                "✅ <b>Обновление кода установлено, бот запущен на новой версии.</b>",
                "✅ <b>Code updated. The bot is running the new version.</b>",
            )
        if text:
            await send_notice(app.bot, OWNER_ID, text, kind="upd")
    except Exception as e:
        log.warning("Не удалось отправить отчёт об обновлении кода: %s", e)


async def handle_code_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Владелец прислал .py — после проверки предлагаем установить как новую версию бота."""
    if update.effective_user.id != OWNER_ID:
        return
    if pending_admin_action.get(OWNER_ID) != "update_code":
        await reply_clean(update, context, _tr(
            "ℹ️ Чтобы обновить код: ⚙️ Админка → 🆙 Обновить код бота, и потом пришли файл.",
            "ℹ️ To update the code, go to ⚙️ Admin panel → 🆙 Update code and send the file.",
        ),
                          reply_markup=close_kb())
        return
    doc = update.message.document
    if doc.file_size and doc.file_size > CODE_MAX_BYTES:
        await reply_clean(update, context, _tr("⚠️ Файл слишком большой для кода бота.", "⚠️ This file is too large for a bot update."), reply_markup=close_kb())
        return
    try:
        tg_file = await context.bot.get_file(doc.file_id)
        raw = bytes(await tg_file.download_as_bytearray())
    except Exception as e:
        log.error("Не удалось скачать присланный код: %s", e)
        await reply_clean(update, context, _tr("⚠️ Не получилось скачать файл. Попробуй ещё раз.", "⚠️ Could not download the file. Try again."), reply_markup=close_kb())
        return
    ok, err = validate_code_upload(raw)
    if not ok:
        await reply_clean(update, context, _tr(
            "⚠️ Файл не подходит: {}.\nКод не менялся — можно прислать исправленный.",
            "⚠️ Invalid file: {}.\nThe code is unchanged. Send a corrected file.",
        ).format(html.escape(err)),
                          parse_mode=ParseMode.HTML, reply_markup=close_kb())
        return
    try:
        with open(_SELF_PATH, "rb") as f:
            cur = f.read().decode("utf-8-sig", errors="replace").splitlines()
        new = raw.decode("utf-8-sig").splitlines()
        added = removed = 0
        for ln in difflib.unified_diff(cur, new, lineterm="", n=0):
            if ln.startswith("+") and not ln.startswith("+++"):
                added += 1
            elif ln.startswith("-") and not ln.startswith("---"):
                removed += 1
        diff_line = _tr("📝 Изменения: <b>+{}</b> / <b>−{}</b> строк", "📝 Changed lines: <b>+{}</b> / <b>−{}</b>").format(added, removed) if (added or removed) else _tr("📝 Файл <b>идентичен</b> текущему коду", "📝 The file is <b>identical</b> to the current code")
        size_line = _tr("📏 Строк: <b>{}</b> → <b>{}</b>", "📏 Lines: <b>{}</b> → <b>{}</b>").format(len(cur), len(new))
    except Exception:
        diff_line = size_line = _tr("📝 Сравнить с текущим кодом не удалось", "📝 Could not compare the file with the current code")
    pending_update.clear()
    pending_update["code"] = raw
    pending_update["name"] = doc.file_name or "gate_bot.py"
    await reply_clean(
        update, context,
        _tr(
            "🆙 <b>Установить новую версию?</b>\n{}\n📎 {}\n{}\n{}\n✅ Синтаксис проверен.\n\nПрошлая версия "
            "сохранится, бот перезапустится. Если новый код не запустится — вернусь на прошлый сам.",
            "🆙 <b>Install the new version?</b>\n{}\n📎 {}\n{}\n{}\n✅ Syntax checked.\n\nI'll save the previous "
            "version and restart. If the new version fails to start, I'll restore the previous one "
            "automatically.",
        ).format(BAR, html.escape(pending_update['name']), size_line, diff_line),
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton(_tr("✅ Установить и перезапустить", "✅ Install and restart"), callback_data="adm:update:y")],
            [InlineKeyboardButton(_tr("✖️ Отмена", "✖️ Cancel"), callback_data="adm:update:n")]]))


async def backup_job(context: ContextTypes.DEFAULT_TYPE):
    days = backup_every_days()
    if days == 0:
        return
    last = _last_backup_at()
    if last and datetime.now() - last < timedelta(days=days):
        return
    await send_backup(context.bot, manual=False)


def _sub_snapshot(uid: int) -> dict:
    rec = subs["users"].get(str(uid)) or {}
    return {"active": sub_active(uid), "free": bool(rec.get("free")), "until": sub_until(uid)}


async def notify_sub_change(bot, uid: int, before: dict) -> None:
    """Сообщает пользователю, что владелец изменил его подписку (продлил, сократил,
    закончил, сделал/убрал бессрочный доступ). Сравнивает состояние до и после
    ручной операции, поэтому работает для любых способов: кнопки, /sub, ввод даты."""
    if uid == OWNER_ID or uid in blocked_users:
        return
    after = _sub_snapshot(uid)
    b_until, a_until = before["until"], after["until"]
    kb = main_keyboard(uid)
    text = None

    if after["free"] and not before["free"]:
        text = (_tr(
            "♾ <b>Тебе открыт бессрочный доступ</b>\n{}\nВладелец сделал твою подписку бессрочной — платить "
            "больше не нужно.",
            "♾ <b>You now have permanent access</b>\n{}\nThe owner granted permanent access. No further "
            "payments are needed.",
        ).format(BAR))
    elif before["free"] and not after["free"]:
        if after["active"]:
            text = (_tr(
                "ℹ️ <b>Бессрочный доступ отключён</b>\n{}\nТеперь подписка действует до <b>{}</b>.",
                "ℹ️ <b>Permanent access removed</b>\n{}\nYour subscription is now valid until <b>{}</b>.",
            ).format(BAR, _fmt_dt(a_until)))
        else:
            text = (_tr(
                "🔒 <b>Бессрочный доступ отключён</b>\n{}\nОтправка команд открытия недоступна до продления. "
                "Оформить подписку: <b>{}</b>.\n\n👇 Нажми «{}» внизу",
                "🔒 <b>Permanent access removed</b>\n{}\nRenew your subscription to open the gate again. Plan: "
                "<b>{}</b>.\n\n👇 Tap “{}” below",
            ).format(BAR, _price_text(), SUB_BUY_BUTTON_TEXT))
    elif b_until != a_until and not after["free"]:
        if after["active"]:
            if b_until is None or not before["active"] or (a_until and a_until > b_until):
                text = (_tr(
                    "🎁 <b>Подписка продлена</b>\n{}\nТеперь она действует до <b>{}</b>.",
                    "🎁 <b>Subscription extended</b>\n{}\nYour subscription is now valid until <b>{}</b>.",
                ).format(BAR, _fmt_dt(a_until)))
            else:
                text = (_tr(
                    "ℹ️ <b>Срок подписки изменён</b>\n{}\nВладелец сократил подписку — теперь она действует до <b>{}</b>.",
                    "ℹ️ <b>Subscription period changed</b>\n{}\nThe owner shortened your subscription. It now ends on "
                    "<b>{}</b>.",
                ).format(BAR, _fmt_dt(a_until)))
        elif before["active"]:
            text = (_tr(
                "🔒 <b>Подписка завершена владельцем</b>\n{}\nОтправка команд открытия недоступна до продления. "
                "Чтобы вернуть доступ — оформи подписку (<b>{}</b>).\n\n👇 Нажми «{}» внизу",
                "🔒 <b>The owner ended your subscription</b>\n{}\nRenew your subscription to open the gate again "
                "(<b>{}</b>).\n\n👇 Tap “{}” below",
            ).format(BAR, _price_text(), SUB_BUY_BUTTON_TEXT))
            # отдельное «подписка закончилась» от фонового задания уже не нужно
            rec = subs["users"].get(str(uid))
            if rec is not None:
                rec.setdefault("notified", {})["exp"] = True
                save_subs()
    if text:
        # если меняется набор нижних кнопок — шлём с клавиатурой (без «Понятно»), иначе с «Понятно»
        await send_notice(bot, uid, text, kind="sub", reply_kb=kb if before["active"] != after["active"] else None)


# ---------- платежи ----------

def _payment_fresh(p: dict) -> bool:
    try:
        return datetime.fromisoformat(p["created"]) + timedelta(hours=PAY_TTL_HOURS) > datetime.now()
    except Exception:
        return False


def _open_payment(uid: int) -> dict | None:
    for p in reversed(subs["payments"]):
        if p["uid"] == uid and p["status"] in ("pending", "review") and _payment_fresh(p):
            return p
    return None


def _find_payment(pid: str) -> dict | None:
    for p in subs["payments"]:
        if p["id"] == pid:
            return p
    return None


def _new_amount() -> float:
    fixed = qr_amount(subs["settings"].get("qr_link", ""))
    if fixed:  # сумма уже зашита в QR — ждём именно её
        return fixed
    price = float(subs["settings"]["price"])
    if not subs["settings"].get("unique_kopecks"):
        return price
    used = {int(round(p["amount"] * 100)) % 100
            for p in subs["payments"] if p["status"] in ("pending", "review") and _payment_fresh(p)}
    for _ in range(100):
        tag = random.randint(1, 99)
        if tag not in used:
            return round(price + tag / 100, 2)
    return price


def _create_payment(uid: int) -> dict:
    p = {
        "id": secrets.token_hex(3),
        "uid": uid,
        "amount": _new_amount(),
        "created": datetime.now().isoformat(timespec="seconds"),
        "status": "pending",
    }
    subs["payments"].append(p)
    save_subs()
    return p


def complete_payment(p: dict, via: str) -> datetime:
    p["was_active"] = sub_active(p["uid"])   # для _notify_paid: меняется ли нижняя клавиатура
    p["status"] = "paid"
    p["paid_at"] = datetime.now().isoformat(timespec="seconds")
    p["via"] = via
    # если для этого платежа уже зафиксировано поступление — гасим его, чтобы не засчитать дважды
    for inc in subs["incoming"]:
        if not inc.get("used") and abs(inc["amount"] - p["amount"]) < 0.005:
            inc["used"] = True
            inc["pid"] = p["id"]
            break
    return sub_extend(p["uid"], int(subs["settings"]["days"]))


async def _notify_paid(bot, p: dict, new_until: datetime, via: str) -> None:
    uid = p["uid"]
    await _drop_staff_msgs(bot, f"pay:{p['id']}")   # запрос подтверждения уже не нужен
    await send_notice(bot, uid,
        _tr(
            "<b>{} · Оплата подтверждена</b>\n🟢 <b>Доступ продлён</b>\n\nДействует до <b>{}</b>.\nОткрывай ворота"
            " нижней кнопкой — доступ уже обновлён.",
            "<b>{} · Payment confirmed</b>\n🟢 <b>Access extended</b>\n\nValid until <b>{}</b>.\nUse the button "
            "below to open the gate.",
        ).format(html.escape(GATE_NAME), _fmt_dt(new_until)),
        kind="sub", reply_kb=main_keyboard(uid))
    if via != "owner":
        label = _tr("автоматическое сопоставление", "automatic matching") if via == "auto" else html.escape(via)
        await _notify_owner_html(bot, _tr(
            "<b>Платёж подтверждён</b>\n{}\nСумма · <b>{} сом</b>\nСрок · до {}\nМетод · {}",
            "<b>Payment confirmed</b>\n{}\nAmount · <b>{} KGS</b>\nValid until · {}\nMethod · {}",
        ).format(display_name_html(uid), _fmt_amount(p['amount']), _fmt_dt(new_until), label))


async def _notify_owner_html(bot, text: str, *, kind: str | None = None, **kwargs) -> None:
    """Информационные уведомления («✅ Понятно») заменяют друг друга — в чате одно такое сообщение.
    Сообщения со своими кнопками (оплата) живут по своему kind и заменяются только им же."""
    try:
        if "reply_markup" not in kwargs:
            await send_notice(bot, OWNER_ID, text, kind=kind or "info")
            return
        kwargs["reply_markup"] = _style_markup(kwargs["reply_markup"])
        for staff_id in _staff_ids():
            try:
                msg = await bot.send_message(chat_id=staff_id, text=text, parse_mode=ParseMode.HTML, **kwargs)
                if kind:
                    await _replace_owner_msg(bot, kind, msg, chat_id=staff_id)
            except Exception as e:
                log.error("Не удалось отправить уведомление %s: %s", staff_id, e)
    except Exception as e:
        log.error("Не удалось отправить уведомление владельцу: %s", e)


# ---------- разбор уведомлений банка ----------

_IN_WORDS = re.compile(r"поступил|поступлен|пополнен|зачисл|получен|получил|входящ|перевод\s+от|принял|credited|received|deposit", re.I)
_OUT_WORDS = re.compile(r"списан|снят|покупк|оплачен|отправлен|исходящ|debited|withdraw", re.I)
_AMT_RE = re.compile(
    r"(?<![\d.,])(\d{1,3}(?:[\s\u00a0\u202f]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)\s*(?:KGS|сом\w*|с\b|⃀)",
    re.I,
)
_SENDER_RE = re.compile(r"от\s+([A-ZА-ЯЁ][\w.\-]*(?:\s+[A-ZА-ЯЁ][\w.\-]*){0,2})")


def parse_incoming_payment(text: str) -> tuple[float, str] | None:
    """Достаёт (сумма, отправитель) из текста SMS/уведомления о ЗАЧИСЛЕНИИ.
    Исходящие операции (списание, покупка) игнорируются. Формат MBank не проверялся
    на реальных данных — проверь владельцем командой /paytest <текст уведомления>."""
    if not text:
        return None
    if not _IN_WORDS.search(text):
        return None
    if _OUT_WORDS.search(text) and not re.search(r"поступил|пополнен|зачисл|credited|received", text, re.I):
        return None
    m = _AMT_RE.search(text)
    if not m:
        return None
    raw = re.sub(r"[\s\u00a0\u202f]", "", m.group(1)).replace(",", ".")
    try:
        amount = float(raw)
    except ValueError:
        return None
    sm = _SENDER_RE.search(text)
    return amount, (sm.group(1).strip() if sm else "")


def record_incoming(amount: float, sender: str, source: str, key: str) -> dict | None:
    """Запоминает поступление. None — такое уведомление уже обрабатывали."""
    if key in subs["seen_keys"]:
        return None
    subs["seen_keys"].append(key)
    del subs["seen_keys"][:-400]
    inc = {"amount": round(amount, 2), "sender": sender, "source": source,
           "ts": datetime.now().isoformat(timespec="seconds"), "used": False}
    subs["incoming"].append(inc)
    save_subs()
    return inc


async def match_incoming(bot) -> int:
    """Сопоставляет неиспользованные поступления с ожидающими платежами по сумме.
    Однозначное совпадение — продлеваем автоматически. Несколько кандидатов
    с одной суммой — не гадаем, а спрашиваем владельца."""
    done = 0
    for inc in subs["incoming"]:
        if inc.get("used"):
            continue
        try:
            inc_ts = datetime.fromisoformat(inc["ts"])
        except Exception:
            continue
        cands = []
        for p in subs["payments"]:
            if p["status"] not in ("pending", "review") or not _payment_fresh(p):
                continue
            if abs(p["amount"] - inc["amount"]) >= 0.005:
                continue
            if inc_ts < datetime.fromisoformat(p["created"]) - timedelta(minutes=5):
                continue
            cands.append(p)
        if len(cands) == 1:
            p = cands[0]
            new_until = complete_payment(p, "auto")
            inc["used"] = True
            inc["pid"] = p["id"]
            save_subs()
            await _notify_paid(bot, p, new_until, "auto")
            done += 1
        elif len(cands) > 1 and not inc.get("asked"):
            inc["asked"] = True
            save_subs()
            kb = [[InlineKeyboardButton(f"✅ {display_name_for(p['uid'])}", callback_data=f"payok:{p['id']}")] for p in cands]
            await _notify_owner_html(
                bot, kind="payask", text=
                _tr(
                    "⚠️ Поступило {} сом, а ждут оплаты сразу несколько человек. Кому засчитать?",
                    "⚠️ Received {} KGS, but several payments match this amount. Who should get credit?",
                ).format(_fmt_amount(inc['amount'])), reply_markup=InlineKeyboardMarkup(kb))
    return done


def _housekeeping() -> None:
    now = datetime.now()
    for p in subs["payments"]:
        if p["status"] == "pending" and not _payment_fresh(p):
            p["status"] = "expired"
    del subs["payments"][:-200]
    keep_from = now - timedelta(hours=INCOMING_KEEP_HOURS)
    subs["incoming"] = [i for i in subs["incoming"] if datetime.fromisoformat(i["ts"]) > keep_from][-300:]


# ---------- чтение уведомлений MBank из LDPlayer (опционально) ----------

def _read_notifications_blocking() -> list[tuple[str, str]]:
    """[(ключ, текст)] — уведомления пакетов, подходящих под notif_hint."""
    hint = re.compile(subs["settings"].get("notif_hint") or "mbank", re.I)
    out = run_adb("shell", "dumpsys", "notification", "--noredact")
    res: list[tuple[str, str]] = []

    def clean(v: str) -> str:
        v = v.strip()
        m = re.match(r"^\w+ \((.*)\)$", v)
        return m.group(1) if m else v

    for block in out.split("NotificationRecord(")[1:]:
        pm = re.search(r"pkg=(\S+)", block)
        pkg = pm.group(1) if pm else ""
        if not hint.search(pkg):
            continue
        parts = []
        for field in ("title", "text", "bigText"):
            fm = re.search(rf"android\.{field}=(.*)", block)
            if fm:
                parts.append(clean(fm.group(1)))
        text = " ".join(p for p in parts if p).strip()
        if not text:
            continue
        wm = re.search(r"when=(\d+)", block)
        key = hashlib.sha1(f"{pkg}|{text}|{wm.group(1) if wm else ''}".encode("utf-8")).hexdigest()[:16]
        res.append((key, text))
    return res


async def payments_job(context: ContextTypes.DEFAULT_TYPE):
    try:
        s = subs["settings"]
        if (s.get("adb_poll") and not gate_lock.locked() and not ldplayer_restart_lock.locked()
                and _open_attempt["uid"] is None and not _maintenance_pending["v"]):
            try:
                async with gate_lock:
                    items = await device_worker(_read_notifications_blocking)
            except Exception as e:
                log.debug("Чтение уведомлений не удалось: %s", e)
                items = []
            for key, text in items:
                parsed = parse_incoming_payment(text)
                if parsed is None:
                    continue
                if record_incoming(parsed[0], parsed[1], "adb", "adb:" + key):
                    log.info("Зафиксировано поступление %s сом (adb)", parsed[0])
        _housekeeping()
        await match_incoming(context.bot)
        save_subs()
    except Exception as e:
        log.error("payments_job: %s", e, exc_info=True)


# ---------- экран оплаты и кнопки пользователя ----------

def _tlv_parse(text: str) -> list[tuple[str, str]]:
    out, i = [], 0
    while i + 4 <= len(text):
        tag, ln = text[i:i + 2], int(text[i + 2:i + 4])
        out.append((tag, text[i + 4:i + 4 + ln]))
        i += 4 + ln
    return out


def qr_payload_of(link: str) -> str:
    return unquote(link.split("#", 1)[1]) if "#" in link else ""


def qr_requisites() -> tuple[str, str]:
    """(номер, имя) — из /setpay, а если не задано — из самой ссылки QR (best effort)."""
    s = subs["settings"]
    phone, holder = s.get("phone", ""), s.get("holder", "")
    try:
        for tag, val in _tlv_parse(qr_payload_of(s.get("qr_link", ""))):
            if tag == "59" and not holder:
                holder = val
            if tag == "32":
                for st, sv in _tlv_parse(val):
                    if st == "10" and not phone and sv.isdigit() and len(sv) == 12:
                        phone = f"+{sv[:3]} {sv[3:6]} {sv[6:9]} {sv[9:]}"
    except Exception:
        pass
    return phone, holder


def qr_amount(link: str) -> float | None:
    """Сумма, зашитая в QR (поле 54, в тыйынах), либо None."""
    try:
        for tag, val in _tlv_parse(qr_payload_of(link)):
            if tag == "54":
                return int(val) / 100
    except Exception:
        pass
    return None


def qr_png(link: str) -> bytes | None:
    if qrcode is None:
        return None
    try:
        buf = io.BytesIO()
        qrcode.make(link, box_size=8, border=4).save(buf, format="PNG")
        return buf.getvalue()
    except Exception as e:
        log.warning("Не удалось нарисовать QR: %s", e)
        return None


def build_pay_screen(uid: int):
    settings = subs["settings"]
    link = settings.get("qr_link") or ""
    phone, holder = qr_requisites()
    if not link.startswith("https://app.mbank.kg/qr/#") and not phone:
        return (_tr(
            "<b>{} · Оплата</b>\nРеквизиты пока не подключены. Напиши владельцу: {}",
            "<b>{} · Payment</b>\nPayment details aren't set up yet. Contact the owner: {}",
        ).format(html.escape(GATE_NAME), html.escape(OWNER_CONTACT)), None, None)
    payment = _open_payment(uid) or _create_payment(uid)
    amount = _fmt_amount(payment["amount"])
    esc = lambda value: html.escape(str(value))
    who = esc(holder or _tr("указан в MBank", "shown in MBank"))
    lines = [_tr("💎 <b>{}</b> · Оплата доступа", "💎 <b>{}</b> · Pay for access").format(esc(GATE_NAME)), "", _tr("💰 <b>{} сом</b> · {} дней", "💰 <b>{} KGS</b> · {} days").format(amount, int(settings['days'])), "",
             _tr(
                 "<blockquote><b>1 ·</b> Переведи точную сумму\nПолучатель: <b>",
                 "<blockquote><b>1 ·</b> Transfer the exact amount\nRecipient: <b>",
             ) + who + "</b>"
             + ((_tr("\nНомер: <code>", "\nNumber: <code>") + esc(phone) + "</code>") if phone else "")
             + ("" if (link and qr_amount(link)) else _tr("\nСумму <b>{} сом</b> введи вручную", "\nEnter <b>{} KGS</b> manually").format(amount))
             + _tr(
                 "\n\n<b>2 ·</b> Вернись и нажми «Я оплатил»\n<i>можно приложить чек</i>\n\n<b>3 ·</b> Владелец "
                 "подтвердит — пришлём срок доступа</blockquote>",
                 "\n\n<b>2 ·</b> Come back and tap “I've paid”\n<i>You can attach a receipt.</i>\n\n<b>3 ·</b> Once the"
                 " owner confirms payment, we'll send your new expiry date.</blockquote>",
             ),
             "", _tr(
                 "Открой MBank кнопкой ниже и проверь получателя перед переводом.",
                 "Open MBank below and check the recipient before transferring money.",
             ) if link else "",
             _tr(
                 "<i>Если подписка идёт, дни добавятся к остатку · платёж ",
                 "<i>If your subscription is active, we'll add the extra days to your remaining time · payment ",
             ) + esc(payment["id"]) + "</i>"]
    rows = []
    if link.startswith("https://"):
        rows.append([InlineKeyboardButton(_tr("Открыть MBank ↗", "Open MBank ↗"), url=link)])
    rows += [[InlineKeyboardButton(_tr("✅ Я оплатил", "✅ I've paid"), callback_data=f"payhave:{payment['id']}")],
             [InlineKeyboardButton(_tr("Назад", "Back"), callback_data="paynav:back"), InlineKeyboardButton(_tr("Отменить заявку", "Cancel request"), callback_data=f"paycancel:{payment['id']}")]]
    png = qr_png(link) if link else None
    card = CardText("\n".join(lines), kind="payment", amount=amount, duration=_tr("{} дней", "{} days").format(int(settings['days'])), holder=holder, phone=phone,
                    qr=base64.b64encode(png).decode() if png else "")
    return card, InlineKeyboardMarkup(rows), png


async def deliver_pay_screen(bot, chat_id: int, uid: int, *, update: Update | None = None, old_message=None) -> bool:
    """Сначала показываем оплату; предыдущую карточку удаляем после доставки."""
    text, kb, png = build_pay_screen(uid)
    async with _reply_lock(chat_id):
        old_id = _retirable_reply(chat_id)
        msg = None
        try:
            if isinstance(text, CardText) and (VISUAL_ENABLED or _native_chat_enabled()):
                msg = await _send_ui_message(bot, chat_id, text, parse_mode=ParseMode.HTML, reply_markup=kb)
            elif png:
                msg = await bot.send_photo(chat_id=chat_id, photo=io.BytesIO(png), caption=text,
                                           parse_mode=ParseMode.HTML, reply_markup=kb)
            else:
                msg = await bot.send_message(chat_id=chat_id, text=text, parse_mode=ParseMode.HTML, reply_markup=kb)
        except Exception as e:
            # Раньше любая такая ошибка (слишком длинная подпись, невалидная ссылка в кнопке) молча
            # убивала экран оплаты — для пользователя это выглядело как "кнопки не работают".
            log.error("Экран оплаты не отправился (%s) — пробую упрощённый вариант", e)
            kb2 = kb
            if kb is not None:
                kb2 = InlineKeyboardMarkup([r for r in kb.inline_keyboard if not any(getattr(b, "url", None) for b in r)])
            try:
                msg = await bot.send_message(chat_id=chat_id, text=text, parse_mode=ParseMode.HTML, reply_markup=kb2)
            except Exception as e2:
                log.error("Упрощённый экран оплаты тоже не отправился: %s", e2)
                msg = await bot.send_message(chat_id=chat_id, text=_tr(
                    "⚠️ Не получилось показать оплату. Попробуй ещё раз через минуту.",
                    "⚠️ Could not load payment details. Try again in a minute.",
                ))
        _remember_reply(chat_id, msg.message_id)
        run_in_background(_retire_reply(bot, chat_id, old_id))
        if old_message is not None and old_message.message_id != old_id:
            run_in_background(_retire_reply(bot, chat_id, old_message.message_id))
        if update is not None:
            run_in_background(_delete_user_message(update))
        return kb is not None


def renew_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(_tr("💳 Продлить · {}", "💳 Renew · {}").format(_price_text()), callback_data="paynow")]])


def _sub_gate_text_plain(uid: int) -> str:
    a = _access_editorial(uid)
    lines = [_tr("<b>{} · Доступ</b>", "<b>{} · Access</b>").format(html.escape(GATE_NAME)), _tr("🔒 <b>Для открытия нужна подписка</b>", "🔒 <b>A subscription is required to open the gate</b>"), "", html.escape(a["summary"])]
    if a["review"]:
        lines += ["", _tr(
            "Твой платёж уже на проверке. После подтверждения напишем сюда; повторно оплачивать не нужно.",
            "Your payment is under review. We'll notify you here after confirmation. You don't need to pay "
            "again.",
        )]
    else:
        lines += ["", _tr("<b>Условия</b>", "<b>Terms</b>"), html.escape(a["price"]), _tr(
            "Открой «Подписку», получи реквизиты и следуй шагам оплаты.",
            "Open Subscription to get the payment details and follow the instructions.",
        )]
    return "\n".join(lines)


def sub_active_screen(uid: int):
    """Экран «💳 Подписка» для пользователя с действующей подпиской: статус + «Продлить» + «Закрыть»."""
    rec = subs["users"].get(str(uid)) or {}
    if rec.get("free"):
        text = _tr(
            "💳 <b>Подписка</b>\n{}\n{}\n\nОплачивать ничего не нужно 👍",
            "💳 <b>Subscription</b>\n{}\n{}\n\nNo payment needed 👍",
        ).format(BAR, sub_status_text(uid))
        rows = []
    else:
        text = (_tr(
            "💳 <b>Подписка</b>\n{}\n{}\n\nХочешь продлить? Оплаченные дни (<b>{}</b>) добавятся к остатку — "
            "ничего не пропадёт.",
            "💳 <b>Subscription</b>\n{}\n{}\n\nWant to renew? We'll add the extra days (<b>{}</b>) to your "
            "remaining time.",
        ).format(BAR, sub_status_text(uid), _price_text()))
        rows = [list(r) for r in renew_keyboard().inline_keyboard]
    rows.append([InlineKeyboardButton(CLOSE_BUTTON_TEXT, callback_data="ack")])
    return _ui_subscription(uid, text), InlineKeyboardMarkup(rows)


async def deliver_sub_status(bot, chat_id: int, uid: int) -> None:
    text, kb = sub_active_screen(uid)
    await send_clean(bot, chat_id, text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def sub_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    remember_username(user)
    if user.id in blocked_users or user.id not in allowed_users:
        await reply_clean(update, context, _tr("⛔ Нет доступа\nПопроси владельца добавить тебя.", "⛔ Access denied\nAsk the owner to add you."))
        return
    if user.id == OWNER_ID:
        text = _ui_subscription(user.id, _tr("👑 Владелец · Бессрочный доступ", "👑 Owner · Permanent access"))
    else:
        text, _ = sub_active_screen(user.id)
    await reply_clean(update, context, text, parse_mode=ParseMode.HTML,
                      reply_markup=_section_keyboard(user.id, "subscription"))


async def _edit_any(query, text: str, **kwargs):
    try:
        known = (query.message.chat_id, query.message.message_id) in _UI_MESSAGE_KEYS
        photos = getattr(query.message, "photo", None)
        if known or not (photos or getattr(query.message, "document", None)):
            return await _edit_card_query(query, text, **kwargs)
        return await query.edit_message_caption(caption=text, **kwargs)
    except Exception as e:
        log.debug("Сообщение не отредактировано: %s", e)


async def pay_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    uid = query.from_user.id
    action, _, pid = query.data.partition(":")

    # ----- действия владельца над платежом -----
    if action in ("payok", "payno"):
        if not is_staff(uid):
            await query.answer(_tr("Нет прав.", "Permission denied."), show_alert=True)
            return
        p = _find_payment(pid)
        if not p or p["status"] in ("paid", "rejected"):
            await query.answer(_tr("Уже обработано.", "Already processed."), show_alert=True)
            return
        if p["status"] == "cancelled":
            await query.answer(_tr("Пользователь отозвал этот платёж.", "The user withdrew this payment request."), show_alert=True)
            return
        if uid != OWNER_ID and p["uid"] == uid:
            await query.answer(_tr("Свою оплату подтверждает только владелец.", "Only the owner can confirm their own payment."), show_alert=True)
            return
        name = display_name_for(p["uid"])
        # у остальных сообщение об этой оплате уже не нужно; это сообщение сейчас отредактируем
        await _drop_staff_msgs(context.bot, f"pay:{p['id']}", keep=(query.message.chat_id, query.message.message_id))
        if action == "payok":
            await _audit(context.bot, uid, _tr("подтвердил(а) оплату {}", "confirmed payment {}").format(html.escape(name)))
            new_until = complete_payment(p, "owner")
            await query.answer(_tr("Подтверждено", "Confirmed"))
            await _edit_any(query, _tr(
                "✅ Оплата {} подтверждена. Подписка до {}.",
                "✅ Payment {} confirmed. Subscription valid until {}.",
            ).format(name, _fmt_dt(new_until)),
                            reply_markup=ack_kb())
            await _notify_paid(context.bot, p, new_until, "owner")
        else:
            p["status"] = "rejected"
            save_subs()
            await _audit(context.bot, uid, _tr("отклонил(а) оплату {}", "declined payment {}").format(html.escape(name)))
            await query.answer(_tr("Отклонено", "Declined"))
            await _edit_any(query, _tr("❌ Оплата {} отклонена.", "❌ Payment {} declined.").format(name), reply_markup=ack_kb())
            await send_notice(context.bot, p["uid"],
                              _tr(
                                  "❌ <b>Оплата не подтверждена</b>\nЕсли ты точно перевёл — напиши владельцу: {}",
                                  "❌ <b>Payment not confirmed</b>\nIf you sent the money, contact the owner: {}",
                              ).format(OWNER_CONTACT),
                              kind="sub")
        return

    # ----- действия пользователя -----
    if uid in blocked_users or uid not in allowed_users:
        await query.answer(_tr("Нет доступа.", "Access denied."), show_alert=True)
        return

    if action == "paynow":
        await query.answer()
        await deliver_pay_screen(context.bot, query.message.chat_id, uid, old_message=query.message)
        return

    if action == "paynav":
        await query.answer()
        chat_id = query.message.chat_id
        try:
            await query.message.delete()
        except Exception:
            pass
        if uid != OWNER_ID and sub_active(uid):
            await deliver_sub_status(context.bot, chat_id, uid)   # назад на «💳 Подписка»
        return

    p = _find_payment(pid)
    if not p or p["uid"] != uid:
        await query.answer(_tr("Платёж не найден — открой «💳 Подписка» заново.", "Payment not found. Open “💳 Subscription” again."), show_alert=True)
        return

    if action == "paycancel":
        if p["status"] in ("pending", "review"):
            p["status"] = "cancelled"
            save_subs()
            await _drop_staff_msgs(context.bot, f"pay:{p['id']}")   # подтверждать больше нечего
        await query.answer(_tr("Отменено", "Canceled"))
        await _edit_any(query, _tr(
            "✖️ Платёж отменён.\nКогда будешь готов — нажми «💳 Подписка» внизу.",
            "✖️ Payment request canceled.\nWhen you're ready, tap “💳 Subscription” below.",
        ), reply_markup=ack_kb())
        return

    if action == "payhave":
        if p["status"] == "paid":
            await query.answer(_tr("Этот платёж уже засчитан ✅", "This payment has already been credited ✅"), show_alert=True)
            return
        if p["status"] not in ("pending", "review") or not _payment_fresh(p):
            await query.answer(_tr("Платёж устарел — открой «💳 Подписка» заново.", "Payment expired. Open “💳 Subscription” again."), show_alert=True)
            return
        await match_incoming(context.bot)  # вдруг владелец уже присылал боту текст о зачислении
        if p["status"] == "paid":
            await query.answer(_tr("Оплата найдена ✅", "Payment found ✅"))
            await _edit_any(query, _tr("✅ <b>Оплата найдена!</b>\nПодписка продлена.", "✅ <b>Payment found!</b>\nSubscription extended."), parse_mode=ParseMode.HTML, reply_markup=ack_kb())
            return
        p["status"] = "review"
        p.setdefault("review_at", datetime.now().isoformat(timespec="seconds"))
        first = not p.get("notified")
        p["notified"] = True
        save_subs()
        if first:
            await _notify_owner_html(
                context.bot, kind=f"pay:{p['id']}", text=
                _tr(
                    "🧾 {} нажал(а) «Я оплатил»\nСумма: <b>{} сом</b> · платёж {}\nПроверь поступление в MBank и подтверди:",
                    "🧾 {} tapped “I've paid”\nAmount: <b>{} KGS</b> · payment {}\nCheck the transfer in MBank and confirm:",
                ).format(display_name_html(uid), _fmt_amount(p['amount']), p['id']),
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton(_tr("✅ Подтвердить", "✅ Confirm"), callback_data=f"payok:{p['id']}"),
                    InlineKeyboardButton(_tr("❌ Отклонить", "❌ Decline"), callback_data=f"payno:{p['id']}"),
                ]]))
        await query.answer(_tr("Отправил владельцу", "Sent to owner"))
        await _edit_any(
            query,
            _tr(
                "🧾 <b>Платёж на проверке</b>\n\nВладелец сверит перевод. После подтверждения пришлём новый срок "
                "доступа.\nПовторно переводить деньги не нужно.\n\nЕсли есть чек, отправь его сюда — он поможет при "
                "проверке.",
                "🧾 <b>Payment under review</b>\n\nThe owner will check the transfer. Once confirmed, we'll send "
                "your new expiry date.\nYou don't need to pay again.\n\nIf you have a receipt, send it here to help "
                "verify your payment.",
            ),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(_tr("✖️ Отозвать платёж", "✖️ Withdraw payment request"), callback_data=f"paycancel:{p['id']}")]]),
        )


async def handle_receipt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Скриншот чека от пользователя → владельцу с кнопками ✅/❌."""
    user = update.effective_user
    msg = update.message
    if user.id in blocked_users or user.id not in allowed_users or user.id == OWNER_ID:
        await _delete_user_message(update)   # не копим чужие/лишние фото в чате
        return
    p = _open_payment(user.id)
    if not p:
        await reply_clean(update, context, _tr(
            "ℹ️ Сначала открой «💳 Подписка» и получи сумму для перевода.",
            "ℹ️ Open “💳 Subscription” first to get the amount to transfer.",
        ))
        return
    p["status"] = "review"
    p.setdefault("review_at", datetime.now().isoformat(timespec="seconds"))
    p["notified"] = True  # владелец получает чек с кнопками — отдельное сообщение при «Я оплатил» уже не нужно
    save_subs()
    caption = (_tr("🧾 Чек от {}\nОжидается: {} сом · платёж {}", "🧾 Receipt from {}\nExpected: {} KGS · payment {}").format(display_name_for(user.id), _fmt_amount(p['amount']), p['id']))
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton(_tr("✅ Подтвердить", "✅ Confirm"), callback_data=f"payok:{p['id']}"),
        InlineKeyboardButton(_tr("❌ Отклонить", "❌ Decline"), callback_data=f"payno:{p['id']}"),
    ]])
    try:
        for staff_id in _staff_ids():
            try:
                if msg.photo:
                    sent = await context.bot.send_photo(staff_id, msg.photo[-1].file_id, caption=caption, reply_markup=_style_markup(kb))
                else:
                    sent = await context.bot.send_document(staff_id, msg.document.file_id, caption=caption, reply_markup=_style_markup(kb))
                await _replace_owner_msg(context.bot, f"pay:{p['id']}", sent, chat_id=staff_id)
            except Exception as error:
                log.warning("Квитанция не отправлена %s: %s", staff_id, error)
    except Exception as e:
        log.error("Не удалось переслать чек владельцу: %s", e)
        await reply_clean(update, context, _tr(
            "⚠️ Не получилось отправить чек владельцу, попробуй ещё раз.",
            "⚠️ Could not send the receipt to the owner. Try again.",
        ))
        return
    await reply_clean(update, context, _tr(
        "📨 Чек отправлен владельцу.\nКак только он подтвердит — подписка включится, я напишу.",
        "📨 Receipt sent to the owner.\nWe'll activate your subscription and notify you once the owner "
        "confirms payment.",
    ))


# ---------- напоминания и истечение ----------

async def subscription_job(context: ContextTypes.DEFAULT_TYPE):
    now = datetime.now()
    changed = False
    for uid_s, rec in list(subs["users"].items()):
        try:
            uid = int(uid_s)
            if rec.get("free") or uid == OWNER_ID or uid in blocked_users:
                continue
            until = sub_until(uid)
            if not until:
                continue
            n = rec.setdefault("notified", {})
            rem = until - now
            trial = bool(rec.get("trial"))
            what = _tr("Пробный период", "Trial") if trial else _tr("Подписка", "Subscription")
            ended = _tr("закончился", "expired") if trial else _tr("закончилась", "expired")
            if rem.total_seconds() <= 0:
                if not n.get("exp"):
                    n["exp"] = True
                    changed = True
                    await send_notice(context.bot, uid,
                                      _tr(
                                          "🔒 <b>{} {}</b>\n{}\nКнопка открытия ворот временно отключена. Продли за <b>{}</b> — доступ "
                                          "вернётся сразу после оплаты.\n\n👇 Нажми «{}» внизу",
                                          "🔒 <b>{} {}</b>\n{}\nThe gate button is temporarily disabled. Renew for <b>{}</b> to restore access"
                                          " as soon as payment is confirmed.\n\n👇 Tap “{}” below",
                                      ).format(what, ended, BAR, _price_text(), SUB_BUY_BUTTON_TEXT),
                                      kind="sub", reply_kb=main_keyboard(uid))
                    await _notify_owner_html(context.bot, _tr("ℹ️ У {} закончилась подписка.", "ℹ️ The subscription for {} has expired.").format(display_name_html(uid)))
                continue
            reached = [d for d in REMIND_DAYS if rem <= timedelta(days=d)]
            if reached:
                thr = min(reached)
                if not n.get(f"d{thr}"):
                    for d in REMIND_DAYS:
                        if d >= thr:
                            n[f"d{d}"] = True
                    changed = True
                    when = _tr("завтра", "tomorrow") if thr == 1 else _tr("через {}", "in {}").format(_fmt_left(rem))
                    await send_notice(context.bot, uid,
                                      _tr(
                                          "⏰ <b>{} заканчивается {}</b>\n{}\nДо {}.\n\nПродли заранее — оплаченные дни добавятся к остатку, "
                                          "ничего не пропадёт.",
                                          "⏰ <b>{} expires {}</b>\n{}\nValid until {}.\n\nRenew early to add the extra days to your remaining "
                                          "time.",
                                      ).format(what, when, BAR, _fmt_dt(until)),
                                      kind="sub", kb_rows=renew_keyboard().inline_keyboard)
        except Exception as e:
            log.error("subscription_job для %s: %s", uid_s, e)
    for p in subs["payments"]:
        if p["status"] == "review" and p.get("notified") and not p.get("reminded"):
            try:
                since = datetime.fromisoformat(p.get("review_at") or p["created"])
            except Exception:
                continue
            if now - since > timedelta(hours=2):
                p["reminded"] = True
                changed = True
                await _notify_owner_html(
                    context.bot, kind=f"pay:{p['id']}", text=
                    _tr(
                        "⏰ {} ждёт подтверждения оплаты уже больше 2 часов ({} сом).",
                        "⏰ {} has been waiting over 2 hours for payment confirmation ({} KGS).",
                    ).format(display_name_html(p['uid']), _fmt_amount(p['amount'])),
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton(_tr("✅ Подтвердить", "✅ Confirm"), callback_data=f"payok:{p['id']}"),
                        InlineKeyboardButton(_tr("❌ Отклонить", "❌ Decline"), callback_data=f"payno:{p['id']}"),
                    ]]))
    if changed:
        save_subs()


async def _safe_send(bot, uid: int, text: str, kb=None) -> None:
    try:
        await bot.send_message(chat_id=uid, text=text, parse_mode=ParseMode.HTML, reply_markup=kb)
    except Exception as e:
        log.warning("Не удалось отправить сообщение %s: %s", uid, e)


async def announce_subscriptions(app) -> None:
    """Один раз после обновления: рассылка существующим пользователям + свежая клавиатура с кнопкой «💳 Подписка»."""
    if not SUB_ANNOUNCE or subs.get("announced") or not _subs_migrated["v"]:
        return
    subs["announced"] = True
    save_subs()
    sent = 0
    for uid_s, rec in subs["users"].items():
        uid = int(uid_s)
        until = sub_until(uid)
        if uid in blocked_users or not until:
            continue
        try:
            await app.bot.send_message(
                chat_id=uid, parse_mode=ParseMode.HTML, reply_markup=main_keyboard(uid),
                text=(_tr(
                    "🔔 <b>Обновление бота</b>\n\nДоступ к воротам теперь по подписке: <b>{}</b>, оплата через MBank.\n🎁 "
                    "Тебе включён пробный период — до <b>{}</b>.\n\nСтатус и оплата — кнопка «💳 Подписка» внизу.",
                    "🔔 <b>Bot update</b>\n\nGate access now requires a subscription. Pay <b>{}</b> via MBank.\n🎁 Your "
                    "free trial runs until <b>{}</b>.\n\nTap “💳 Subscription” below to check your status or pay.",
                ).format(_price_text(), _fmt_dt(until))))
            sent += 1
        except Exception as e:
            log.warning("Не удалось разослать анонс %s: %s", uid, e)
    _qr_set = str(subs["settings"].get("qr_link", "")).startswith("https://app.mbank.kg/qr/#")
    await _notify_owner_html(app.bot, _tr(
        "📣 Подписки включены. Разослал анонс {} пользователям, пробный период {} дн.",
        "📣 Subscriptions enabled. Sent the announcement to {} users. Trial period: {} days.",
    ).format(sent, SUB_TRIAL_DAYS_MIGRATION)
                                      + ("" if _qr_set else
                                         _tr(
                                             "\nНе забудь задать QR оплаты: /setqr <ссылка из MBank>",
                                             "\nRemember to set the payment QR code: /setqr <MBank link>",
                                         )))


_watchdog_tasks: list = []


async def _loop_watchdog():
    """Сторож: если бот «замирал» или потоки были заняты, это попадёт в лог с точным временем."""
    ticks = 0
    while True:
        started = time.monotonic()
        await asyncio.sleep(0.5)
        late = time.monotonic() - started - 0.5
        if late > 1.5:
            log.warning("⚠️ Бот не отвечал %.1f с — что-то надолго заняло его", late)
        ticks += 1
        if ticks % 10 == 0:   # раз в ~5 с проверяем, свободны ли рабочие потоки
            probe = time.monotonic()
            await asyncio.to_thread(lambda: None)
            wait = time.monotonic() - probe
            if wait > 1.5:
                log.warning("⚠️ Рабочие потоки заняты: команда ждала очереди %.1f с", wait)


async def _post_init(app) -> None:
    _watchdog_tasks.append(asyncio.create_task(_loop_watchdog()))
    if miniapp_server is not None:
        try:
            await miniapp_server.setup(sys.modules[__name__], app)
        except Exception as exc:
            log.exception("Mini App не запущен; кнопка открытия в чате продолжает работать")
            try:
                await send_notice(app.bot, OWNER_ID, _tr("⚠️ Не удалось запустить сервер Mini App: ", "⚠️ Could not start the Mini App server: ") + html.escape(str(exc)[:450]) + _tr("\nОткрытие в чате продолжает работать.", "\nYou can still open the gate from the chat."), kind="boot")
            except Exception:
                pass
    elif _miniapp_boot_error:
        try:
            await send_notice(app.bot, OWNER_ID, _tr("⚠️ Mini App не распакован: ", "⚠️ Could not unpack the Mini App: ") + html.escape(_miniapp_boot_error[:450]) + _tr("\nОткрытие в чате продолжает работать.", "\nYou can still open the gate from the chat."), kind="boot")
        except Exception:
            pass
    await refresh_gate_health()
    try:
        await app.bot.set_my_commands([BotCommand("start", _tr("Показать кнопки меню", "Show menu buttons"))])
    except Exception as e:
        log.warning("Не удалось задать меню команд: %s", e)
    await notify_owner_startup(app)
    await announce_subscriptions(app)
    await notify_update_result(app)
    if Image is None:
        await send_notice(app.bot, OWNER_ID, _tr(
            "ℹ️ Для оформления GateBridge нужен Pillow. Выполни: python -m pip install Pillow. Пока включён "
            "текстовый режим.",
            "ℹ️ GateBridge needs Pillow to display graphics. Run python -m pip install Pillow. Text mode is "
            "active for now.",
        ), kind="boot")


# ---------- админка подписок (только владелец) ----------

def _sub_user_line(uid: int) -> str:
    rec = subs["users"].get(str(uid))
    if rec and rec.get("free"):
        return _tr("♾ бессрочно", "♾ permanent")
    until = sub_until(uid)
    if not until:
        return _tr("нет", "none")
    now = datetime.now()
    if until > now:
        return _tr("{} до {}", "{} until {}").format('🎁' if rec.get('trial') else '✅', until.strftime('%d.%m'))
    return _tr("🔒 с {}", "🔒 since {}").format(until.strftime('%d.%m'))


def sub_menu_content(viewer: int = OWNER_ID):
    data = _owner_dashboard_data()
    shown = lambda key: data[key] if data[key] is not None else "—"
    hidden = {OWNER_ID} | ({viewer} if viewer != OWNER_ID else set())
    uids = sorted(allowed_users - hidden, key=lambda uid: (sub_until(uid) or datetime.min))
    lines = [_tr("<b>{} · Подписки пользователей</b>", "<b>{} · User subscriptions</b>").format(html.escape(GATE_NAME)), "",
             _tr("Доступ активен · <b>{}</b>", "Active access · <b>{}</b>").format(shown('active')), _tr("Нужно оформить или продлить · <b>{}</b>", "Need to subscribe or renew · <b>{}</b>").format(shown('inactive')),
             _tr("Платежи на проверке · <b>{}</b>", "Payments under review · <b>{}</b>").format(shown('reviews')), "", _tr("<b>Тариф</b>", "<b>Plan</b>"), html.escape(_price_text()), "",
             _tr(
                 "Выбери пользователя: изменить срок, выдать бессрочный доступ или завершить подписку.",
                 "Choose a user to change the expiry date, grant permanent access or end a subscription.",
             )]
    kb = [[InlineKeyboardButton(f"{display_name_for(uid)} · {_sub_user_line(uid)}", callback_data=f"sub:u:{uid}")] for uid in uids]
    if not uids:
        lines += ["", _tr(
            "Пользователей пока нет. Добавление — в разделе «Пользователи».",
            "No users yet. Add people under Users.",
        )]
    if viewer == OWNER_ID:
        kb += [[InlineKeyboardButton(_tr("Реквизиты и тариф", "Payment details and plan"), callback_data="sub:set")], [InlineKeyboardButton(_tr("Назад в управление", "Back to admin panel"), callback_data="adm:menu")]]
    else:
        kb += [[InlineKeyboardButton(_tr("Назад в модерацию", "Back to moderation"), callback_data="mod:menu")]]
    return "\n".join(lines), InlineKeyboardMarkup(kb)


def sub_user_card(uid: int):
    rec = subs["users"].get(str(uid)) or {}
    a = _access_editorial(uid)
    mine = [event for event in open_log["events"] if event.get("uid") == uid]
    last = _tr("пока нет", "none yet")
    if mine:
        try:
            last = _fmt_dt(datetime.fromisoformat(mine[-1]["ts"]))
        except (ValueError, KeyError):
            last = _tr("дата недоступна", "date unavailable")
    lines = [f"<b>{display_name_html(uid)}</b>", f"Telegram ID · <code>{uid}</code>", "",
             _tr("<b>Доступ</b>", "<b>Access</b>"), html.escape(a["heading"]), html.escape(a["summary"])]
    if uid in blocked_users:
        lines += [_tr(
            "Пользователь заблокирован: подписка сама по себе не разрешает открытие.",
            "This user is blocked. A subscription alone does not grant access.",
        )]
    if a["review"]:
        lines += ["", _tr(
            "🧾 Есть платёж на проверке. Подтверждение — в сообщении с платёжными кнопками.",
            "🧾 A payment is under review. Use the buttons in the payment message to confirm it.",
        )]
    lines += ["", _tr("<b>Активность</b>", "<b>Activity</b>"), _tr("Отправлено команд · {}", "Commands sent · {}").format(len(mine)), _tr("Последняя · ", "Last command · ") + last,
              "", _tr(
                  "Изменения срока сохраняются сразу. Об изменении доступа бот уведомляет незаблокированных "
                  "пользователей.",
                  "Changes take effect immediately. The bot notifies users of access changes unless they're blocked.",
              )]
    kb = [[InlineKeyboardButton(_tr("+30 дней", "+30 days"), callback_data=f"sub:add:{uid}:30"), InlineKeyboardButton(_tr("+7 дней", "+7 days"), callback_data=f"sub:add:{uid}:7"), InlineKeyboardButton(_tr("−7 дней", "−7 days"), callback_data=f"sub:add:{uid}:-7")],
          [InlineKeyboardButton(_tr("Указать дату окончания", "Set expiry date"), callback_data=f"sub:date:{uid}")],
          [InlineKeyboardButton(_tr("Убрать бессрочный доступ", "Remove permanent access") if rec.get("free") else _tr("Сделать бессрочным", "Grant permanent access"), callback_data=f"sub:free:{uid}")],
          [InlineKeyboardButton(_tr("Завершить подписку сейчас", "End subscription now"), callback_data=f"sub:end:{uid}")],
          [InlineKeyboardButton(_tr("Назад к пользователям", "Back to users"), callback_data="sub:menu")]]
    return "\n".join(lines), InlineKeyboardMarkup(kb)


def sub_settings_content():
    settings = subs["settings"]
    phone, holder = qr_requisites()
    link = str(settings.get("qr_link", ""))
    qr_ok = link.startswith("https://app.mbank.kg/qr/#")
    esc = lambda value: html.escape(str(value))
    lines = [_tr("<b>{} · Тариф и реквизиты</b>", "<b>{} · Plan and payment details</b>").format(esc(GATE_NAME)), "", _tr("<b>Стоимость доступа</b>", "<b>Price</b>"),
             _tr("{} сом · {} дней", "{} KGS · {} days").format(_fmt_amount(float(settings['price'])), int(settings['days'])), "", _tr("<b>Получатель</b>", "<b>Recipient</b>"),
             esc(holder or _tr("не указан", "not set")), "<code>" + esc(phone or _tr("номер не указан", "number not set")) + "</code>",
             "QR MBank · " + (_tr("подключён", "enabled") if qr_ok else _tr("не подключён", "disabled"))]
    fixed = qr_amount(link) if qr_ok else None
    if fixed:
        lines += [_tr("Сумма внутри QR · {} сом", "QR code amount · {} KGS").format(_fmt_amount(fixed)), _tr(
            "Сумма QR имеет приоритет при выставлении платежа. После смены тарифа проверь QR.",
            "The amount in the QR code takes priority. Check the code after changing the price.",
        )]
    lines += ["", _tr("<b>Подтверждение оплаты</b>", "<b>Payment confirmation</b>"), _tr(
        "Пользователь сообщает об оплате. Владелец сверяет поступление и подтверждает платёж.",
        "The user reports payment. The owner checks the transfer and confirms it.",
    ),
              _tr("Чтение уведомлений MBank · ", "Read MBank notifications · ") + (_tr("включено", "on") if settings.get("adb_poll") else _tr("выключено", "off")),
              _tr("Уникальные копейки · ", "Unique fractional amounts · ") + (_tr("включены", "on") if settings.get("unique_kopecks") else _tr("выключены", "off")),
              "", _tr("<b>Изменить настройки</b>", "<b>Change settings</b>"), _tr(
                  "<code>/setprice 150 30</code> · цена и срок",
                  "<code>/setprice 150 30</code> · price and duration",
              ), _tr("<code>/setqr ссылка</code> · QR из MBank", "<code>/setqr link</code> · QR link from MBank"), _tr(
                  "<code>/setpay +996… Имя</code> · номер и подпись",
                  "<code>/setpay +996… Name</code> · number and recipient",
              )]
    kb = InlineKeyboardMarkup([[InlineKeyboardButton(_tr("Уникальные копейки: ", "Unique fractional amounts: ") + (_tr("вкл", "on") if settings.get("unique_kopecks") else _tr("выкл", "off")), callback_data="sub:tog:unique_kopecks")], [InlineKeyboardButton(_tr("Назад к подпискам", "Back to subscriptions"), callback_data="sub:menu")]])
    return "\n".join(lines), kb


def _parse_date_input(text: str) -> tuple[str, datetime | float] | None:
    """'+10' / '-3' → ('delta', дни); '25.12.2026' [ЧЧ:ММ] → ('date', datetime)."""
    t = text.strip()
    if re.fullmatch(r"[+-]\d+", t):
        return "delta", float(t)
    for fmt in ("%d.%m.%Y %H:%M", "%d.%m.%Y", "%d.%m.%y"):
        try:
            d = datetime.strptime(t, fmt)
            if fmt != "%d.%m.%Y %H:%M":
                d = d.replace(hour=23, minute=59)
            return "date", d
        except ValueError:
            continue
    return None


async def sub_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    viewer = query.from_user.id
    if not is_staff(viewer):
        await query.answer(_tr("Нет прав.", "Permission denied."), show_alert=True)
        return
    parts = query.data.split(":")
    act = parts[1]
    if viewer != OWNER_ID:
        if act in ("set", "tog"):
            await query.answer(_tr(
                "Тариф и реквизиты меняет только владелец.",
                "Only the owner can change the plan and payment details.",
            ), show_alert=True)
            return
        if act in ("u", "add", "date", "free", "end") and int(parts[2]) in (OWNER_ID, viewer):
            await query.answer(_tr("Это действие недоступно администратору.", "Administrators can't perform this action."), show_alert=True)
            return
    await query.answer()

    async def show(text, kb):
        await _edit_card_query(query, text, parse_mode=ParseMode.HTML, reply_markup=kb)

    async def confirm(uid, question, yes_data, yes_label):
        await show(_tr(
            "{}\n{}\nСейчас: {}\n\nПользователь получит уведомление об изменении.",
            "{}\n{}\nCurrent status: {}\n\nThe user will be notified of the change.",
        ).format(question, BAR, sub_status_text(uid)),
                   InlineKeyboardMarkup([[InlineKeyboardButton(f"✅ {yes_label}", callback_data=yes_data)],
                                         [InlineKeyboardButton(_tr("‹ Отмена", "‹ Cancel"), callback_data=f"sub:u:{uid}")]]))

    if act == "menu":
        await refresh_unknown_usernames(context.bot)
        await show(*sub_menu_content(viewer))
    elif act == "set":
        await show(*sub_settings_content())
    elif act == "tog":
        key = parts[2]
        if key in ("unique_kopecks",):
            subs["settings"][key] = not subs["settings"].get(key)
            save_subs()
        await show(*sub_settings_content())
    elif act == "u":
        await show(*sub_user_card(int(parts[2])))
    elif act == "add":
        uid, days = int(parts[2]), float(parts[3])
        if days < 0 and parts[-1] != "y":
            await confirm(uid, _tr("➖ <b>Убрать {} дн. подписки</b> у {}?", "➖ <b>Remove {} days</b> from the subscription for {}?").format(f'{abs(days):g}', display_name_html(uid)),
                          f"sub:add:{uid}:{parts[3]}:y", _tr("Да, убрать", "Yes, remove"))
            return
        before = _sub_snapshot(uid)
        sub_extend(uid, days)
        await notify_sub_change(context.bot, uid, before)
        await _audit(context.bot, viewer, _tr("изменил(а) подписку {}: {}", "changed the subscription for {}: {}").format(display_name_html(uid), sub_status_text(uid)))
        await show(*sub_user_card(uid))
    elif act == "date":
        uid = int(parts[2])
        pending_admin_action[query.from_user.id] = f"subdate:{uid}"
        await _edit_card_query(query,
            _tr(
                "Для {} пришли дату окончания в формате <code>ДД.ММ.ГГГГ</code> (или <code>ДД.ММ.ГГГГ "
                "ЧЧ:ММ</code>), либо сдвиг в днях: <code>+10</code> / <code>-3</code>.",
                "Send the expiry date for {} as <code>DD.MM.YYYY</code> or <code>DD.MM.YYYY HH:MM</code>, or "
                "adjust the number of days with <code>+10</code> / <code>-3</code>.",
            ).format(display_name_for(uid)),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(_tr("‹ Отмена", "‹ Cancel"), callback_data=f"sub:u:{uid}")]]),
        )
    elif act == "free":
        uid = int(parts[2])
        if (subs["users"].get(str(uid)) or {}).get("free") and parts[-1] != "y":
            await confirm(uid, _tr("♾ <b>Убрать бессрочный доступ</b> у {}?", "♾ <b>Remove permanent access</b> for {}?").format(display_name_html(uid)),
                          f"sub:free:{uid}:y", _tr("Да, убрать", "Yes, remove"))
            return
        before = _sub_snapshot(uid)
        sub_set_free(uid, not (subs["users"].get(str(uid)) or {}).get("free"))
        await notify_sub_change(context.bot, uid, before)
        await _audit(context.bot, viewer, _tr("изменил(а) подписку {}: {}", "changed the subscription for {}: {}").format(display_name_html(uid), sub_status_text(uid)))
        await show(*sub_user_card(uid))
    elif act == "end":
        uid = int(parts[2])
        if parts[-1] != "y":
            await confirm(uid, _tr("⛔ <b>Закончить подписку сейчас</b> у {}?", "⛔ <b>End the subscription now</b> for {}?").format(display_name_html(uid)),
                          f"sub:end:{uid}:y", _tr("Да, закончить", "Yes, end it"))
            return
        before = _sub_snapshot(uid)
        sub_end_now(uid)
        await notify_sub_change(context.bot, uid, before)
        await _audit(context.bot, viewer, _tr("изменил(а) подписку {}: {}", "changed the subscription for {}: {}").format(display_name_html(uid), sub_status_text(uid)))
        await show(*sub_user_card(uid))


async def handle_owner_sub_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Текст от владельца: ввод даты для подписки либо пересланное SMS/уведомление о зачислении.
    True — сообщение обработано."""
    text = (update.message.text or "").strip()
    actor = update.effective_user.id
    act = pending_admin_action.get(actor, "")

    if act.startswith("subdate:"):
        pending_admin_action.pop(actor, None)
        uid = int(act.split(":")[1])
        if actor != OWNER_ID and uid in (OWNER_ID, actor):
            await _delete_user_message(update)
            return True
        parsed = _parse_date_input(text)
        if not parsed:
            await edit_or_send_clean(update, context, _tr("🤔 Не понял формат. Пример: 25.12.2026 или +10.", "🤔 Invalid format. Try 25.12.2026 or +10."),
                                     reply_markup=sub_user_card(uid)[1])
            return True
        kind, val = parsed
        before = _sub_snapshot(uid)
        if kind == "delta":
            sub_extend(uid, val)
        else:
            sub_set_until(uid, val)
        await notify_sub_change(context.bot, uid, before)
        await _audit(context.bot, actor, _tr("изменил(а) подписку {}: {}", "changed the subscription for {}: {}").format(display_name_html(uid), sub_status_text(uid)))
        t, kb = sub_user_card(uid)
        await edit_or_send_clean(update, context, t, parse_mode=ParseMode.HTML, reply_markup=kb)
        return True

    if act or actor != OWNER_ID:
        return False

    parsed = parse_incoming_payment(text)
    if parsed is None:
        return False
    amount, sender = parsed
    key = f"owner:{update.message.message_id}:{hashlib.sha1(text.encode('utf-8')).hexdigest()[:10]}"
    if record_incoming(amount, sender, "owner", key) is None:
        return True
    done = await match_incoming(context.bot)
    if done:
        note = _tr("✅ Сопоставил с платежом — подписка продлена.", "✅ Payment matched. Subscription extended.")
    else:
        note = (_tr(
            "Подходящего ожидающего платежа с такой суммой нет (или их несколько — тогда спрошу отдельно). "
            "Поступление хранится {} ч. и засчитается, как только кто-то начнёт оплату.",
            "No single pending payment matches this amount. If several match, I'll ask you to choose. I'll "
            "keep the transfer for {} h and credit it when a matching payment starts.",
        ).format(INCOMING_KEEP_HOURS))
    await reply_clean(update, context, _tr("💰 Зафиксировал поступление <b>{}</b> сом{}.\n{}", "💰 Received <b>{}</b> KGS{}.\n{}").format(_fmt_amount(amount), _tr(' от ', ' from ') + html.escape(sender) if sender else '', note),
                      parse_mode=ParseMode.HTML)
    return True


# ---------- команды владельца ----------

async def setpay_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    if not context.args:
        await reply_clean(update, context, _tr(
            "Использование: /setpay +996XXXXXXXXX Имя Ф.",
            "Usage: /setpay +996XXXXXXXXX First name and last initial",
        ))
        return
    subs["settings"]["phone"] = context.args[0]
    subs["settings"]["holder"] = " ".join(context.args[1:])
    save_subs()
    await reply_clean(update, context, _tr("✅ Реквизиты сохранены: {} {}", "✅ Payment details saved: {} {}").format(context.args[0], ' '.join(context.args[1:])))


async def setqr_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    link = (context.args[0] if context.args else "").strip()
    if not link.startswith("https://app.mbank.kg/qr/#"):
        await reply_clean(update, context,
                          _tr(
                              "Использование: /setqr https://app.mbank.kg/qr/#…Ссылку даёт QR из MBank (отсканируй его любым "
                              "сканером и скопируй текст).",
                              "Usage: /setqr https://app.mbank.kg/qr/#… Scan the MBank QR code and copy the link.",
                          ))
        return
    subs["settings"]["qr_link"] = link
    save_subs()
    phone, holder = qr_requisites()
    amt = qr_amount(link)
    await reply_clean(update, context, _tr(
        "✅ QR сохранён. Получатель: {} {}. Сумма в QR: {}",
        "✅ QR code saved. Recipient: {} {}. QR code amount: {}",
    ).format(holder, phone, _fmt_amount(amt) + _tr(' сом', ' KGS') if amt else _tr('нет (вводится руками)', 'none (enter manually)')))


async def setprice_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    try:
        price = float(context.args[0].replace(",", "."))
        days = int(context.args[1]) if len(context.args) > 1 else int(subs["settings"]["days"])
        if price <= 0 or days <= 0:
            raise ValueError
    except Exception:
        await reply_clean(update, context, _tr(
            "Использование: /setprice 150 [дней]. Пример: /setprice 150 30",
            "Usage: /setprice 150 [days]. Example: /setprice 150 30",
        ))
        return
    subs["settings"]["price"] = price
    subs["settings"]["days"] = days
    save_subs()
    fixed = qr_amount(subs["settings"].get("qr_link", ""))
    warn = (_tr(
        "\n⚠️ В QR зашито {} сом — для новой цены сделай QR в MBank и пришли через /setqr.",
        "\n⚠️ The QR code specifies {} KGS. Create a new QR code in MBank for the updated price and send "
        "it via /setqr.",
    ).format(_fmt_amount(fixed))
            if fixed and abs(fixed - price) > 0.004 else "")
    await reply_clean(update, context, _tr("✅ Теперь: {} (для новых платежей).{}", "✅ New plan: {} (for new payments).{}").format(_price_text(), warn))


async def paytest_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    text = " ".join(context.args)
    if not text:
        await reply_clean(update, context, _tr(
            "Использование: /paytest <текст SMS/уведомления MBank о зачислении>",
            "Usage: /paytest <MBank deposit SMS or notification text>",
        ))
        return
    parsed = parse_incoming_payment(text)
    if parsed:
        await reply_clean(update, context, _tr("✅ Распознал зачисление: {} сом{}", "✅ Incoming transfer detected: {} KGS{}").format(_fmt_amount(parsed[0]), _tr(', от ', ', from ') + parsed[1] if parsed[1] else ''))
    else:
        await reply_clean(update, context, _tr(
            "❌ Не распознал как зачисление. Пришли мне точный текст уведомления — подстрою разбор.",
            "❌ Couldn't identify an incoming transfer. Send the exact notification text to help improve "
            "detection.",
        ))


async def sub_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/sub <id|@user> <+N|-N|ДД.ММ.ГГГГ|free|off> — быстрое ручное управление."""
    actor = update.effective_user.id
    if not is_staff(actor):
        return
    usage = _tr(
        "Использование: /sub ID_или_@username  +30 | -7 | 25.12.2026 | free | off | unfree",
        "Usage: /sub ID_or_@username  +30 | -7 | 25.12.2026 | free | off | unfree",
    )
    if len(context.args) < 2:
        await reply_clean(update, context, usage)
        return
    kind, value = parse_identifier(context.args[0])
    uid = value if kind == "id" else resolve_username_to_id(value)
    if uid is None:
        await reply_clean(update, context, _tr(
            "Не знаю такого пользователя — он ещё не писал боту. Используй числовой ID.",
            "Unknown user. They haven't contacted the bot yet. Use their numeric ID.",
        ))
        return
    if actor != OWNER_ID and uid in (OWNER_ID, actor):
        await reply_clean(update, context, _tr("Это действие недоступно администратору.", "Administrators can't perform this action."))
        return
    arg = context.args[1].lower()
    before = _sub_snapshot(uid)
    if arg == "free":
        sub_set_free(uid, True)
    elif arg == "unfree":
        sub_set_free(uid, False)
    elif arg == "off":
        sub_end_now(uid)
    else:
        parsed = _parse_date_input(arg)
        if not parsed:
            await reply_clean(update, context, usage)
            return
        if parsed[0] == "delta":
            sub_extend(uid, parsed[1])
        else:
            sub_set_until(uid, parsed[1])
    await notify_sub_change(context.bot, uid, before)
    await _audit(context.bot, actor, _tr("изменил(а) подписку {}: {}", "changed the subscription for {}: {}").format(display_name_html(uid), sub_status_text(uid)))
    await reply_clean(update, context, f"{display_name_html(uid)}: {sub_status_text(uid)}", parse_mode=ParseMode.HTML)


# ============================================================
# 📈 Статистика открываний (только владелец)
# ============================================================

_WEEKDAYS = (_tr("Пн", "Mon"), _tr("Вт", "Tue"), _tr("Ср", "Wed"), _tr("Чт", "Thu"), _tr("Пт", "Fri"), _tr("Сб", "Sat"), _tr("Вс", "Sun"))
_MONTHS = (_tr("январь", "January"), _tr("февраль", "February"), _tr("март", "March"), _tr("апрель", "April"), _tr("май", "May"), _tr("июнь", "June"), _tr("июль", "July"), _tr("август", "August"),
           _tr("сентябрь", "September"), _tr("октябрь", "October"), _tr("ноябрь", "November"), _tr("декабрь", "December"))
STATS_PERIODS = {"t": _tr("Сегодня", "Today"), "y": _tr("Вчера", "Yesterday"), "w": _tr("7 дней", "7 days"), "m": _tr("30 дней", "30 days"), "a": _tr("Всё время", "All time")}
STATS_PAGE_SIZE = 15


def _stats_range(period: str) -> tuple[datetime, datetime, str]:
    now = datetime.now()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "y":
        start, end = today - timedelta(days=1), today
        title = _tr("Вчера, {} ({})", "Yesterday, {} ({})").format(start.strftime('%d.%m.%Y'), _WEEKDAYS[start.weekday()])
    elif period == "w":
        start, end = today - timedelta(days=6), now
        title = _tr("7 дней: {} — {}", "7 days: {} — {}").format(start.strftime('%d.%m'), now.strftime('%d.%m.%Y'))
    elif period == "m":
        start, end = today - timedelta(days=29), now
        title = _tr("30 дней: {} — {}", "30 days: {} — {}").format(start.strftime('%d.%m'), now.strftime('%d.%m.%Y'))
    elif period == "a":
        start, end = datetime.min, now
        title = _tr("Всё время", "All time")
    else:
        start, end = today, now
        title = _tr("Сегодня, {} ({})", "Today, {} ({})").format(today.strftime('%d.%m.%Y'), _WEEKDAYS[today.weekday()])
    return start, end, title


def _stats_events(period: str) -> tuple[list[tuple[datetime, dict]], str]:
    start, end, title = _stats_range(period)
    out = []
    for e in open_log["events"]:
        try:
            ts = datetime.fromisoformat(e["ts"])
        except Exception:
            continue
        if start <= ts <= end:
            out.append((ts, e))
    out.sort(key=lambda x: x[0])
    return out, title


def _event_key(e: dict):
    return e.get("uid") if e.get("uid") is not None else e.get("who", "?")


def _event_name(e: dict) -> str:
    uid = e.get("uid")
    if uid is not None:
        if uid in known_names or uid in known_usernames:
            return display_name_html(uid) + (" 👑" if uid == OWNER_ID else "")
        return html.escape(str(e.get("who") or f"ID {uid}")) + (" 👑" if uid == OWNER_ID else "")
    return html.escape(str(e.get("who", "?")))


def _bar(value: int, maximum: int, width: int = 8) -> str:
    """Цветные квадраты без «пустой» части: 🟦 — обычное значение, 🟩 — максимум (лидер/пик).
    Нулевое значение — маленькая точка. Эмодзи рисуются одинаково на всех устройствах и темах."""
    if value <= 0 or maximum <= 0:
        return "▫️"
    n = max(1, round(width * value / maximum))
    return ("🟩" if value >= maximum else "🟦") * n


_MEDALS = ("🥇", "🥈", "🥉")


def _rank(i: int) -> str:
    return _MEDALS[i - 1] if 1 <= i <= 3 else f"<b>{i}.</b>"


def _plural(n: int, one: str, few: str, many: str) -> str:
    n10, n100 = n % 10, n % 100
    if n10 == 1 and n100 != 11:
        return one
    if 2 <= n10 <= 4 and not 12 <= n100 <= 14:
        return few
    return many


def user_open_stats(uid: int) -> dict:
    """Сводка открываний одного человека за всё время / 30 дн / 7 дн / сегодня."""
    now = datetime.now()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    mine = []
    for e in open_log["events"]:
        if e.get("uid") != uid:
            continue
        try:
            mine.append(datetime.fromisoformat(e["ts"]))
        except Exception:
            pass
    mine.sort()
    res = {"total": len(mine), "today": 0, "week": 0, "month": 0, "first": None, "last": None,
           "peak_hour": None, "per_week": 0.0, "recent": mine[-5:][::-1]}
    if not mine:
        return res
    res["first"], res["last"] = mine[0], mine[-1]
    res["today"] = sum(1 for t in mine if t >= today)
    res["week"] = sum(1 for t in mine if t >= today - timedelta(days=6))
    res["month"] = sum(1 for t in mine if t >= today - timedelta(days=29))
    hours = [0] * 24
    for t in mine:
        hours[t.hour] += 1
    res["peak_hour"] = max(range(24), key=lambda h: hours[h])
    res["per_week"] = len(mine) / max(1.0, (now - mine[0]).total_seconds() / (7 * 86400))
    return res


def user_open_line(uid: int) -> str:
    """Короткая строка для карточки пользователя в «Подписках»."""
    st = user_open_stats(uid)
    if not st["total"]:
        return _tr("🚪 Ворота ещё не открывал(а)", "🚪 No open commands yet")
    return (_tr(
        "🚪 Открытий: всего <b>{}</b> · за 30 дн <b>{}</b> · последнее {}",
        "🚪 Open commands: <b>{}</b> total · <b>{}</b> in 30 days · last {}",
    ).format(st['total'], st['month'], format_relative_time(st['last'].isoformat())))


def stats_person_text(uid: int) -> str:
    name = display_name_html(uid) + (" 👑" if uid == OWNER_ID else "")
    st = user_open_stats(uid)
    lines = [f"👤 <b>{name}</b> <code>[{uid}]</code>", BAR, f"💳 {sub_status_text(uid)}", ""]
    if not st["total"]:
        lines.append(_tr("🚪 Ворота ещё не открывал(а).", "🚪 No open commands yet."))
        return "\n".join(lines)
    lines += [
        _tr("🚪 Всего открытий: <b>{}</b>", "🚪 Total open commands: <b>{}</b>").format(st['total']),
        _tr(
            "📆 Сегодня: <b>{}</b> · 7 дней: <b>{}</b> · 30 дней: <b>{}</b>",
            "📆 Today: <b>{}</b> · 7 days: <b>{}</b> · 30 days: <b>{}</b>",
        ).format(st['today'], st['week'], st['month']),
        _tr("📈 В среднем: <b>{}</b> в неделю", "📈 Average: <b>{}</b> per week").format(f"{st['per_week']:.1f}"),
        _tr("🔥 Чаще всего около <b>{}:00–{}:00</b>", "🔥 Most frequent around <b>{}:00–{}:00</b>").format(f"{st['peak_hour']:02d}", f"{(st['peak_hour'] + 1) % 24:02d}"),
        _tr("🕒 Первое: {} · последнее: {}", "🕒 First: {} · last: {}").format(st['first'].strftime('%d.%m.%Y'), format_relative_time(st['last'].isoformat())),
        "", BAR, _tr("🕓 <b>Последние открытия</b>", "🕓 <b>Recent open commands</b>"),
    ]
    for t in st["recent"]:
        lines.append(f"<code>{t.strftime('%d.%m %H:%M')}</code> · {_WEEKDAYS[t.weekday()]}")
    return "\n".join(lines)


def _people_rows(period: str) -> list[dict]:
    """Все, кто есть в доступе, плюс те, кто открывал, но уже удалён. Сортировка по числу открытий за период."""
    events, _ = _stats_events(period)
    in_period: dict = {}
    for _, e in events:
        in_period[_event_key(e)] = in_period.get(_event_key(e), 0) + 1
    total: dict = {}
    names: dict = {}
    last: dict = {}
    for e in open_log["events"]:
        k = _event_key(e)
        total[k] = total.get(k, 0) + 1
        names[k] = _event_name(e)
        last[k] = e["ts"]
    keys = set(total) | set(allowed_users)
    rows = []
    for k in keys:
        rows.append({"key": k, "uid": k if isinstance(k, int) else None,
                     "name": names.get(k) or display_name_html(k) + (" 👑" if k == OWNER_ID else ""),
                     "period": in_period.get(k, 0), "total": total.get(k, 0), "last": last.get(k)})
    rows.sort(key=lambda r: (-r["period"], -r["total"], r["name"]))
    return rows


def _people_in(events) -> dict:
    """Кто и сколько раз открывал в переданных событиях (events отсортированы по времени)."""
    people: dict = {}
    for ts, e in events:
        pr = people.setdefault(_event_key(e), {"n": 0, "name": _event_name(e), "last": ts, "uid": e.get("uid")})
        pr["n"] += 1
        pr["last"] = ts
    return people


def stats_summary_text(period: str) -> str:
    events, title = _stats_events(period)
    lines = [_tr("💎 <b>{}</b> · Статистика", "💎 <b>{}</b> · Statistics").format(html.escape(GATE_NAME)), "📅 " + html.escape(title), ""]
    if not events:
        return "\n".join(lines + [_tr("За этот период команды открытия не отправлялись.", "No open commands were sent during this period.")])
    people = _people_in(events)
    lines += [_tr("🚪 <b>{}</b> открытий   👥 <b>{}</b> чел.", "🚪 Commands: <b>{}</b>   👥 People: <b>{}</b>").format(len(events), len(people)), _tr("🕒 Последнее · ", "🕒 Latest · ") + events[-1][0].strftime("%d.%m %H:%M"), ""]
    ranked = sorted(people.values(), key=lambda row: (-row["n"], row["name"]))
    top = ranked[:6]
    peak = top[0]["n"]
    rows = [f"{_rank(i)} {row['name']} · <b>{row['n']}</b>  {_bar(row['n'], peak, 6)}" for i, row in enumerate(top, 1)]
    lines += ["<blockquote>" + "\n".join(rows) + "</blockquote>"]
    if len(ranked) > 6:
        lines.append(_tr("…и ещё {}", "…and {} more").format(len(ranked) - 6))
    lines += ["", _tr(
        "<i>Считаются отправленные команды, не физическое открытие.</i>",
        "<i>Only commands sent are counted. The gate position is unknown.</i>",
    )]
    return "\n".join(lines)


def stats_details_text(period: str) -> str:
    """Экран «Подробнее»: график активности и итоги за всё время."""
    events, title = _stats_events(period)
    lines = [_tr("📊 <b>Подробно</b>", "📊 <b>Details</b>"), BAR, f"📅 {title}"]
    if not events:
        lines += ["", _tr("Открываний за этот период не было.", "No open commands during this period.")]
    else:
        by_hour = [0] * 24
        for ts, _ in events:
            by_hour[ts.hour] += 1
        peak_h = max(range(24), key=lambda h: by_hour[h])
        lines += ["", _tr("🔥 Чаще всего: <b>{}:00–{}:00</b> ({})", "🔥 Busiest time: <b>{}:00–{}:00</b> ({})").format(f'{peak_h:02d}', f'{(peak_h + 1) % 24:02d}', by_hour[peak_h]), ""]

        if period in ("t", "y"):
            lines.append(_tr("⏰ <b>По часам</b>", "⏰ <b>Hourly</b>"))
            mx = max(by_hour)
            for h in (h for h in range(24) if by_hour[h]):
                lines.append(f"<code>{h:02d}:00</code>  {_bar(by_hour[h], mx)} <b>{by_hour[h]}</b>")
        elif period in ("w", "m"):
            start, end, _t = _stats_range(period)
            per_day: dict = {}
            for ts, _e in events:
                per_day[ts.date()] = per_day.get(ts.date(), 0) + 1
            mx = max(per_day.values())
            lines.append(_tr("📆 <b>По дням</b>", "📆 <b>Daily</b>"))
            d = start.date()
            while d <= end.date():
                n = per_day.get(d, 0)
                lines.append(f"<code>{d.strftime('%d.%m')} {_WEEKDAYS[d.weekday()]}</code>  {_bar(n, mx)}{f' <b>{n}</b>' if n else ''}")
                d += timedelta(days=1)
        else:
            per_month: dict = {}
            for ts, _e in events:
                per_month[(ts.year, ts.month)] = per_month.get((ts.year, ts.month), 0) + 1
            mx = max(per_month.values())
            lines.append(_tr("🗓 <b>По месяцам</b>", "🗓 <b>Monthly</b>"))
            for (y, m), n in sorted(per_month.items())[-12:]:
                lines.append(f"<code>{_MONTHS[m - 1][:3].capitalize()} {y}</code>  {_bar(n, mx)} <b>{n}</b>")

    if period != "a":
        all_ev = open_log["events"]
        lines += ["", _tr("📦 За всё время: <b>{}</b> · людей: <b>{}</b>", "📦 All time: <b>{}</b> · people: <b>{}</b>").format(len(all_ev), len({_event_key(e) for e in all_ev}))]
    lines += ["", _tr("👇 Нажми на имя — карточка человека.", "👇 Tap a name to view their profile.")] if _people_buttons(period) else []
    return "\n".join(lines)


def _people_buttons(period: str, limit: int = 6) -> list:
    """Те, кто открывал в выбранном периоде (для кнопок-карточек на экране «Подробнее»)."""
    return [r for r in _people_rows(period) if r["uid"] is not None and r["period"] > 0][:limit]


def stats_journal_text(period: str, page: int) -> tuple[str, int, int]:
    """Журнал «кто и во сколько»: свежие сверху, по дням. Возвращает (текст, страница, всего страниц)."""
    events, title = _stats_events(period)
    events.reverse()
    pages = max(1, (len(events) + STATS_PAGE_SIZE - 1) // STATS_PAGE_SIZE)
    page = min(max(page, 0), pages - 1)
    chunk = events[page * STATS_PAGE_SIZE:(page + 1) * STATS_PAGE_SIZE]
    lines = [_tr("📋 <b>Журнал открываний</b>", "📋 <b>Open command log</b>"), BAR, f"📅 <b>{title}</b>"]
    if not events:
        lines += ["", _tr("Открываний за этот период не было.", "No open commands during this period.")]
        return "\n".join(lines), 0, 1
    lines.append(_tr("Всего: <b>{}</b>", "Total: <b>{}</b>").format(len(events)) + (_tr(" · стр. {}/{}", " · page {}/{}").format(page + 1, pages) if pages > 1 else ""))
    cur_day = None
    for ts, e in chunk:
        if ts.date() != cur_day:
            cur_day = ts.date()
            lines += ["", f"📅 <b>{ts.strftime('%d.%m.%Y')}</b>, {_WEEKDAYS[ts.weekday()]}"]
        lines.append(f"<code>{ts.strftime('%H:%M')}</code> · {_event_name(e)}")
    return "\n".join(lines), page, pages


def stats_keyboard(period: str, view: str, page: int = 0, pages: int = 1, people=None) -> InlineKeyboardMarkup:
    def pb(code: str, label: str | None = None) -> InlineKeyboardButton:
        label = label or STATS_PERIODS[code]
        return InlineKeyboardButton(f"• {label} •" if code == period else label, callback_data=f"st:{code}:{view}:0")

    rows = [[pb("t"), pb("y")], [pb("w"), pb("m"), pb("a")]]
    if view == "d":
        pair = []
        for r in (people or []):
            label = re.sub(r"<[^>]+>", "", html.unescape(r["name"]))[:20]
            pair.append(InlineKeyboardButton(f"👤 {label} · {r['period']}", callback_data=f"st:u:{r['uid']}:{period}"))
            if len(pair) == 2:
                rows.append(pair)
                pair = []
        if pair:
            rows.append(pair)
        rows.append([InlineKeyboardButton(_tr("📋 Журнал", "📋 Log"), callback_data=f"st:{period}:j:0"),
                     InlineKeyboardButton(_tr("‹ Сводка", "‹ Summary"), callback_data=f"st:{period}:s:0")])
    elif view == "j":
        if pages > 1:
            rows.append([
                InlineKeyboardButton(_tr("‹ Новее", "‹ Newer"), callback_data=f"st:{period}:j:{page - 1}") if page > 0
                else InlineKeyboardButton("·", callback_data="st:noop"),
                InlineKeyboardButton(f"{page + 1}/{pages}", callback_data="st:noop"),
                InlineKeyboardButton(_tr("Старее ›", "Older ›"), callback_data=f"st:{period}:j:{page + 1}") if page < pages - 1
                else InlineKeyboardButton("·", callback_data="st:noop"),
            ])
        rows.append([InlineKeyboardButton(_tr("📊 Подробнее", "📊 Details"), callback_data=f"st:{period}:d:0"),
                     InlineKeyboardButton(_tr("‹ Сводка", "‹ Summary"), callback_data=f"st:{period}:s:0")])
    else:
        rows.append([InlineKeyboardButton(_tr("📋 Журнал", "📋 Log"), callback_data=f"st:{period}:j:0"),
                     InlineKeyboardButton(_tr("📊 Подробнее", "📊 Details"), callback_data=f"st:{period}:d:0")])
    rows.append([InlineKeyboardButton(CLOSE_BUTTON_TEXT, callback_data="ack")])
    return InlineKeyboardMarkup(rows)


def stats_content(period: str = "t", view: str = "s", page: int = 0):
    if period not in STATS_PERIODS:
        period = "t"
    if view == "p":   # старый вид «По людям» (кнопка в давних сообщениях) — теперь это «Подробнее»
        view = "d"
    if view == "j":
        text, page, pages = stats_journal_text(period, page)
        return text, stats_keyboard(period, "j", page, pages)
    if view == "d":
        return stats_details_text(period), stats_keyboard(period, "d", people=_people_buttons(period))
    return _ui_stats(stats_summary_text(period), period), stats_keyboard(period, "s")


async def stats_open(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    text, kb = stats_content("t", "s")
    await reply_clean(update, context, text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def stats_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query.from_user.id != OWNER_ID:
        await query.answer(_tr("Только для владельца.", "Owner only."), show_alert=True)
        return
    parts = query.data.split(":")
    if parts[1] == "noop":
        await query.answer()
        return
    if parts[1] == "u":
        await query.answer()
        uid = int(parts[2])
        period = parts[3] if len(parts) > 3 and parts[3] in STATS_PERIODS else "t"
        try:
            await _edit_card_query(query,
                stats_person_text(uid), parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(_tr("‹ Назад", "‹ Back"), callback_data=f"st:{period}:d:0"),
                                                InlineKeyboardButton(CLOSE_BUTTON_TEXT, callback_data="ack")]]))
        except Exception as e:
            log.debug("Статистика: карточка человека не отредактировалась: %s", e)
        return
    if parts[1] == "notify":
        open_log["notify_owner"] = not open_log.get("notify_owner")
        _save_open_log()
        await query.answer(_tr("Уведомления включены", "Notifications on") if open_log["notify_owner"] else _tr("Уведомления выключены", "Notifications off"))
        # перерисовываем то, что сейчас открыто — период/вид берём из текущей клавиатуры
        period, view, page = "t", "s", 0
        try:
            for row in query.message.reply_markup.inline_keyboard:
                for b in row:
                    if b.text.startswith("• "):
                        period = b.callback_data.split(":")[1]
                        view = b.callback_data.split(":")[2]
        except Exception:
            pass
        parts = ["st", period, view, "0"]
    else:
        await query.answer()
    period = parts[1]
    view = parts[2] if len(parts) > 2 else "s"
    try:
        page = int(parts[3]) if len(parts) > 3 else 0
    except ValueError:
        page = 0
    text, kb = stats_content(period, view, page)
    try:
        await _edit_card_query(query, text, parse_mode=ParseMode.HTML, reply_markup=kb)
    except Exception as e:
        log.debug("Статистика: сообщение не изменилось/не отредактировалось: %s", e)


# ============================================================
# GateBridge — оформление. Доступ, платежи и ADB остаются в своих обработчиках.
# ============================================================
VISUAL_ENABLED = bool(_config.get("visual_ui", True)) and Image is not None
_CHAT_STYLE_FILE = os.path.join(APP_DIR, "chat_ui.json")
_chat_ui_state = _read_json_safe(_CHAT_STYLE_FILE) or {}
if not isinstance(_chat_ui_state, dict):
    _chat_ui_state = {}


def _native_chat_enabled():
    return _chat_ui_state.get("style", "native") != "cards"



def _access_editorial(uid):
    """Personal access summary. No device details or other users' data."""
    rec = subs["users"].get(str(uid)) or {}
    owner = uid == OWNER_ID
    free = owner or bool(rec.get("free"))
    until = sub_until(uid)
    active = sub_active(uid)
    if owner:
        state, heading, summary = "owner", _tr("Доступ владельца", "Owner access"), _tr("Бессрочно · без оплаты", "Permanent · free")
    elif _subs_broken["v"]:
        state, heading, summary = "unknown", _tr("Проверяем данные доступа", "Checking access details"), _tr("Доступ временно сохранён", "Temporary access retained")
    elif free:
        state, heading, summary = "free", _tr("Бессрочный доступ", "Permanent access"), _tr("Оплата и продление не требуются", "No payment or renewal required")
    elif until and active:
        state = "trial" if rec.get("trial") else "active"
        heading = _tr("Пробный доступ", "Trial access") if state == "trial" else _tr("Подписка активна", "Active subscription")
        summary = _tr("До ", "Until ") + _fmt_dt(until)
    elif until:
        state, heading, summary = "expired", _tr("Срок доступа истёк", "Access expired"), _tr("Действовал до ", "Valid until ") + _fmt_dt(until)
    else:
        state, heading, summary = "none", _tr("Доступ ещё не оформлен", "No access yet"), _tr("Подписка нужна для открытия ворот", "A subscription is required to open the gate")
    remaining = _fmt_left(until - datetime.now()) if until and active and not free else ""
    review = any(p.get("uid") == uid and p.get("status") == "review" and _payment_fresh(p) for p in subs.get("payments", []))
    return dict(state=state, heading=heading, summary=summary, remaining=remaining,
                active=active, free=free, owner=owner, review=review, price=_price_text())


def _owner_dashboard_data():
    """Owner-only operational summary. Reads memory; does not probe ADB or the network."""
    uids = allowed_users - blocked_users - {OWNER_ID}
    active = sum(sub_active(uid) for uid in uids)
    reviews = sum(p.get("status") == "review" and _payment_fresh(p) for p in subs.get("payments", []))
    bridge = globals().get("_miniapp_bridge")
    checked = getattr(bridge, "last_tunnel_check", 0.0) if bridge else 0.0
    online = getattr(bridge, "tunnel_online", None) if bridge else None
    if bridge is None:
        tunnel = _tr("Не запущен", "Not running")
    elif online is None:
        tunnel = _tr("Подключается", "Connecting")
    elif not checked or time.monotonic() - checked >= 150:
        tunnel = _tr("Статус устарел", "Out of date")
    else:
        tunnel = _tr("На связи", "Online") if online else _tr("Нет соединения", "Offline")
    reliable = not _subs_broken["v"]
    return dict(users=len(uids), active=active if reliable else None, inactive=len(uids)-active if reliable else None, blocked=len(blocked_users),
                requests=len(pending_requests), reviews=reviews if reliable else None, tunnel=tunnel, subscription_data_ok=reliable,
                recovery=int(_recovery_state.get("consecutive_failures", 0)))


def _owner_panel_text():
    data = _owner_dashboard_data()
    n = lambda k: data[k] if data[k] is not None else "—"
    gate = _status_gate_info()
    lamp = {"green": "🟢", "amber": "🟡", "red": "🔴", "blue": "⏳"}.get(gate["tone"], "•")
    lines = [_tr("💎 <b>{}</b> · Управление", "💎 <b>{}</b> · Management").format(html.escape(GATE_NAME)), "",
             f"{lamp} <b>{html.escape(gate['title'])}</b>", "",
             _tr(
                 "<blockquote>👥 Активны <b>{}</b> · без подписки <b>{}</b> · блок <b>{}</b>\n🧾 Платежи на проверке "
                 "<b>{}</b> · заявок <b>{}</b>\n📱 Mini App — {}</blockquote>",
                 "<blockquote>👥 Active <b>{}</b> · no subscription <b>{}</b> · blocked <b>{}</b>\n🧾 Pending "
                 "payments <b>{}</b> · requests <b>{}</b>\n📱 Mini App — {}</blockquote>",
             ).format(n('active'), n('inactive'), data['blocked'], n('reviews'), data['requests'], html.escape(data['tunnel'].lower()))]
    if not data["subscription_data_ok"]:
        lines += ["", _tr(
            "⚠️ Данные подписок недоступны. Проверь subscriptions.json или резервную копию.",
            "⚠️ Subscription data unavailable. Check subscriptions.json or the backup.",
        )]
    lines += ["", _tr("Выбери раздел 👇", "Choose a section 👇")]
    return "\n".join(lines)


def _native_chat_text(value):
    if not isinstance(value, CardText):
        return str(value)
    m = value.card
    esc = lambda text: html.escape(str(text))
    dot = {"green": "🟢", "amber": "🟡", "red": "🔴", "blue": "⏳"}
    kind = m.get("kind")
    if kind == "main":
        a = m.get("access") or {}
        lamp = dot.get(m.get("tone"), "•")
        lines = [f"💎 <b>{esc(GATE_NAME)}</b>" + (_tr(" · владелец", " · owner") if m.get("audience") == "owner" else ""),
                 f"{lamp} <b>{esc(m['title'])}</b>", esc(m.get("footer", "")), ""]
        if m.get("audience") == "owner":
            d = m.get("operations") or {}
            cnt = lambda k: d.get(k) if d.get(k) is not None else "—"
            events = []
            for e in open_log["events"]:
                try:
                    events.append((datetime.fromisoformat(e["ts"]), e))
                except Exception:
                    pass
            today = sum(1 for t, _ in events if t.date() == datetime.now().date())
            last = f"{_event_name(events[-1][1])} · {format_relative_time(events[-1][0].isoformat())}" if events else _tr("ещё не было", "none yet")
            lines += [_tr("👥 Доступ активен: <b>{}</b> из <b>{}</b>", "👥 Active access: <b>{}</b> of <b>{}</b>").format(cnt('active'), cnt('users')),
                      _tr("🚪 Открытий сегодня: <b>{}</b>", "🚪 Open commands today: <b>{}</b>").format(today), _tr("🕒 Последнее: {}", "🕒 Latest: {}").format(last)]
            attention = []
            if d.get("reviews"):
                attention.append(_tr("🧾 Платежей на проверке: <b>{}</b>", "🧾 Pending payments: <b>{}</b>").format(d['reviews']))
            if d.get("requests"):
                attention.append(_tr("🙋 Заявок на доступ: <b>{}</b>", "🙋 Access requests: <b>{}</b>").format(d['requests']))
            if d.get("subscription_data_ok") is False:
                attention.append(_tr("⚠️ Данные подписок недоступны", "⚠️ Subscription data unavailable"))
            if attention:
                lines += ["", _tr("<b>Требует внимания</b>", "<b>Needs attention</b>")] + attention
            lines += ["", f"📱 Mini App: {esc(d.get('tunnel', '—'))}"]
        elif a:
            lines.append(f"💳 <b>{esc(a['heading'])}</b>")
            lines.append(esc(a["summary"]) + (_tr(" · осталось {}", " · time left: {}").format(esc(a['remaining'])) if a.get("remaining") else ""))
            if a.get("review"):
                lines.append(_tr("🧾 Платёж на проверке", "🧾 Payment under review"))
        return "\n".join(lines)
    if kind == "status":
        gate = m["gate"]
        owner = m.get("audience") == "owner" or bool(m.get("details"))
        a = m.get("access") or {}
        mark = {"green": "✅", "amber": "⚠️", "red": "❌"}
        lines = [f"💎 <b>{esc(GATE_NAME)}</b> · {_tr("Система", "System") if owner else _tr("Статус", "Status")}", "",
                 dot.get(gate["tone"], "•") + " <b>" + esc(gate["title"]) + "</b>"]
        if not owner or gate["tone"] != "green":
            lines.append(esc(gate["hint"]))
        lines.append("<i>" + esc(gate["checked"]) + "</i>")
        if owner:
            chain = "\n".join(f"{mark.get(r['tone'], '▫️')} {esc(r['label'])} — {esc(r['value'].lower())}" for r in m.get("details", []))
            if chain:
                lines += ["", "<blockquote>" + chain + "</blockquote>"]
            op = m.get("operations") or {}
            if op:
                lines += ["", f"📱 Mini App — {esc(op['tunnel'].lower())}", _tr("🔧 Попыток восстановления подряд: {}", "🔧 Consecutive recovery attempts: {}").format(op['recovery'])]
            if m.get("screen_mode"):
                lines += ["", "ℹ️ " + esc(m["screen_mode"])]
        else:
            body = f"💳 <b>{esc(a.get('heading', m['membership']['title']))}</b>\n" + esc(a.get("summary", " · ".join(m["membership"]["lines"])))
            if a.get("remaining"):
                body += _tr(" · осталось ", " · time left: ") + esc(a["remaining"])
            lines += ["", "<blockquote>" + body + "</blockquote>"]
            if a.get("review"):
                lines.append(_tr(
                    "🧾 Платёж на проверке — напишем после подтверждения.",
                    "🧾 Payment under review. We’ll let you know when it’s confirmed.",
                ))
            elif a and not a["active"]:
                lines.append(_tr("Открой «Подписку», чтобы вернуть доступ.", "Open Subscription to restore access."))
        lines += ["", _tr(
            "<i>Положение ворот не отслеживается: показана готовность отправить команду.</i>",
            "<i>This shows readiness to send a command. Gate position is unknown.</i>",
        )]
        return "\n".join(lines)
    if kind == "subscription":
        a = m.get("access")
        head = _tr("💎 <b>{}</b> · Подписка", "💎 <b>{}</b> · Subscription").format(esc(GATE_NAME))
        if not a:
            return f"{head}\n\n<b>{esc(m.get('title', ''))}</b>\n{esc(m.get('until', ''))}\n\n{esc(m.get('price', ''))}"
        if a["owner"]:
            d = _owner_dashboard_data()
            k = lambda key: d[key] if d[key] is not None else "—"
            return (_tr(
                "{}\n\n👑 <b>Доступ владельца</b>\nБез срока и оплаты\n\n<blockquote>👥 Активны <b>{}</b> · без подписки"
                " <b>{}</b>\n🧾 На проверке <b>{}</b>\n💰 Тариф · {}</blockquote>\n\nСрок каждого человека меняется в "
                "«Админка → Подписки» или в панели.",
                "{}\n\n👑 <b>Owner access</b>\nPermanent and free\n\n<blockquote>👥 Active <b>{}</b> · no subscription "
                "<b>{}</b>\n🧾 Under review <b>{}</b>\n💰 Rate · {}</blockquote>\n\nChange access periods in Admin → "
                "Subscriptions or in the panel.",
            ).format(head, k('active'), k('inactive'), k('reviews'), esc(_price_text())))
        if a["state"] == "free":
            return _tr(
                "{}\n\n♾ <b>Бессрочный доступ</b>\nОплачивать и продлевать ничего не нужно.",
                "{}\n\n♾ <b>Permanent access</b>\nNo payment or renewal required.",
            ).format(head)
        if a["state"] == "unknown":
            return _tr(
                "{}\n\n🟡 <b>Данные временно недоступны</b>\nДоступ сохранён. Повторно платить не нужно.",
                "{}\n\n🟡 <b>Data temporarily unavailable</b>\nYou still have access. No need to pay again.",
            ).format(head)
        frac = max(0.0, min(1.0, float(m.get("fraction", 0)))) if a["active"] else 0.0
        filled = round(frac * 10)
        meter = "▰" * filled + "▱" * (10 - filled)
        lines = [head, "", ("🟢 " if a["active"] else "🟡 ") + "<b>" + esc(a["heading"]) + "</b>", ""]
        if a["active"]:
            lines += [f"<code>{meter}</code>  <b>{esc(a['remaining'])}</b>", esc(a["summary"])]
        else:
            lines += [esc(a["summary"])]
        if a["review"]:
            lines += ["", _tr(
                "<blockquote>🧾 <b>Платёж проверяется</b>\nВладелец сверит перевод и мы пришлём новый срок. "
                "Повторно платить не нужно.</blockquote>",
                "<blockquote>🧾 <b>Payment under review</b>\nWe’ll send your new expiry date once the owner "
                "confirms payment. No need to pay again.</blockquote>",
            )]
        else:
            lines += ["", "<blockquote>💳 " + (_tr("<b>Продление</b>", "<b>Renewal</b>") if a["active"] else _tr("<b>Оформление доступа</b>", "<b>Get access</b>")) + " · " + esc(a["price"]) + "\n"
                      + (_tr(
                          "Оплаченные дни добавятся к остатку.",
                          "Purchased days will be added to your remaining time.",
                      ) if a["active"] else _tr(
                          "Доступ включится после подтверждения оплаты.",
                          "Access starts once payment is confirmed.",
                      )) + "</blockquote>",
                      _tr("Кнопка «", "Tap “") + (SUB_RENEW_BUTTON if a["active"] else SUB_BUY_BUTTON_TEXT) + _tr("» внизу — реквизиты.", "” below for payment details.")]
        return "\n".join(lines)
    return str(value)


async def chat_style_command(update, context):
    if update.effective_user.id != OWNER_ID:
        return
    chosen = (context.args[0].lower() if context.args else "")
    if chosen not in ("native", "cards"):
        await reply_clean(update, context, _tr(
            "Оформление чата: /chatstyle native — сообщения Telegram; /chatstyle cards — графические карточки.",
            "Chat style: /chatstyle native for Telegram messages or /chatstyle cards for graphic cards.",
        ), reply_markup=main_keyboard(OWNER_ID))
        return
    _chat_ui_state["style"] = chosen
    _atomic_write_json(_CHAT_STYLE_FILE, _chat_ui_state)
    await _show_home(update, context)

_UI_RENDER_CACHE = OrderedDict()
_UI_FILE_CACHE_PATH = os.path.join(APP_DIR, "ui_media_cache.json")
_UI_FILE_IDS = _read_json_safe(_UI_FILE_CACHE_PATH) or {}
if not isinstance(_UI_FILE_IDS, dict):
    _UI_FILE_IDS = {}
_UI_MESSAGE_KEYS: dict[tuple[int, int], tuple[str, str]] = {}
_UI_RENDER_LOCK = threading.RLock()
_UI_FILE_LOCK = asyncio.Lock()
_UI_FONT_CACHE = {}
_UI_BACKGROUND = None
_UI_VIEW_EPOCH: dict[tuple[int, int], int] = {}


class CardText(str):
    """Тот же доступный текст для fallback + данные графического представления."""
    def __new__(cls, text, **model):
        value = super().__new__(cls, text)
        value.card = model
        return value


def _ui_plain(text):
    text = re.sub(r"<[^>]+>", "", str(text))
    text = html.unescape(text)
    return "".join(c for c in text if c in "\n\t∞" or 32 <= ord(c) < 0x2100 or 0x400 <= ord(c) <= 0x52f).strip()


def _ui_font(size, bold=False):
    key = (size, bold)
    if key not in _UI_FONT_CACHE:
        data = _UI_FONT_BOLD if bold else _UI_FONT_REGULAR
        _UI_FONT_CACHE[key] = ImageFont.truetype(io.BytesIO(zlib.decompress(base64.b64decode(data))), size)
    return _UI_FONT_CACHE[key]


def _ui_fit(draw, text, width, size, bold=False, minimum=22):
    text = _ui_plain(text)
    while size > minimum and draw.textlength(text, font=_ui_font(size, bold)) > width:
        size -= 1
    return _ui_font(size, bold)


def _ui_lines(draw, text, width, size=27, bold=False):
    result = []
    font = _ui_font(size, bold)
    for raw in _ui_plain(text).splitlines():
        if not raw.strip():
            result.append("")
            continue
        line = ""
        for word in raw.split():
            test = (line + " " + word).strip()
            if draw.textlength(test, font=font) <= width:
                line = test
            else:
                if line:
                    result.append(line)
                # Long IDs/paths must not run out of the image.
                while draw.textlength(word, font=font) > width and len(word) > 1:
                    split = 1
                    while split < len(word) and draw.textlength(word[:split + 1], font=font) <= width:
                        split += 1
                    result.append(word[:split])
                    word = word[split:]
                line = word
        result.append(line)
    return result


def _ui_base(height=570, section="", tone="green"):
    image = Image.new("RGB", (960, height), "#101817")
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((1, 1, 958, height - 2), radius=30, outline="#31423b", width=2)
    draw.rounded_rectangle((43, 29, 88, 74), radius=13, fill="#192321", outline="#31423b", width=2)
    draw.text((55, 32), "G", font=_ui_font(29, True), fill="#a3edb8")
    draw.text((107, 35), "GateBridge", font=_ui_font(27, True), fill="#eaf3ef")
    label = _ui_plain(section)
    font = _ui_font(23)
    draw.text((911 - draw.textlength(label, font=font), 41), label, font=font, fill="#a4b6ad")
    colors = {"green":"#a3edb8", "amber":"#dfbc7f", "red":"#ee9b91", "blue":"#a5d6c4"}
    return image, draw, colors.get(tone, colors["blue"])


def _ui_text(draw, xy, text, width=860, size=38, bold=False, fill="#eaf3ef"):
    font = _ui_fit(draw, text, width, size, bold)
    draw.text(xy, _ui_plain(text), font=font, fill=fill)


def _ui_gate_mark(draw, x, y, color="#a7bdcc", size=90):
    draw.line((x, y + size, x, y + 16, x + size, y, x + size, y + size), fill=color, width=4)
    draw.line((x, y + size, x + size, y + size), fill=color, width=3)
    for i in range(1, 6):
        xx = x + size * i // 6
        draw.line((xx, y + 16 - 16 * i // 6, xx, y + size), fill=color, width=3)


def _ui_render(model):
    global _UI_BACKGROUND
    with _UI_RENDER_LOCK:
        kind = model.get("kind", "utility")
        if kind == "main":
            image, draw, color = _ui_base(610, _tr("Личный доступ", "Personal access"), model.get("tone", "green"))
            if _UI_BACKGROUND is None:
                _UI_BACKGROUND = Image.open(io.BytesIO(base64.b64decode(_UI_HERO))).convert("RGB").resize((960, 640), Image.Resampling.LANCZOS)
            hero = _UI_BACKGROUND.crop((0, 110, 960, 460)).resize((864, 288), Image.Resampling.LANCZOS)
            tint = Image.new("RGBA", hero.size, (16, 35, 27, 40))
            hero = Image.alpha_composite(hero.convert("RGBA"), tint).convert("RGB")
            mask = Image.new("L", hero.size)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, 863, 287), radius=23, fill=255)
            image.paste(hero, (48, 108), mask)
            draw.ellipse((50, 433, 65, 448), fill=color)
            _ui_text(draw, (83, 416), model.get("title", _tr("Готовы к открытию", "Ready to open")), 810, 45, True)
            _ui_text(draw, (49, 483), model.get("subtitle", _tr("Кнопка открытия — внизу чата", "Tap Open below the chat")), 855, 29, fill="#a4b6ad")
            draw.line((49, 545, 909, 545), fill="#31423b", width=2)
            _ui_text(draw, (49, 566), model.get("footer", ""), 855, 27, fill="#a4b6ad")
        elif kind == "status":
            gate, membership = model["gate"], model["membership"]
            colors = {"green":"#a3edb8", "amber":"#dfbc7f", "red":"#ee9b91", "blue":"#a5d6c4"}
            details = model.get("details", [])
            measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
            hint_lines = _ui_lines(measure, gate["hint"], 855, 30)[:3]
            checked_y = 205 + 38 * len(hint_lines)
            detail_top = checked_y + 60
            access_top = detail_top + (71 + 59 * len(details) if details else 0)
            access_lines = membership["lines"][:2]
            footer_y = access_top + 119 + 34 * len(access_lines)
            image, draw, color = _ui_base(footer_y + 52, _tr("Статус", "Status"), gate["tone"])
            draw.ellipse((49, 132, 65, 148), fill=color)
            _ui_text(draw, (83, 115), gate["title"], 820, 44, True)
            for i, line in enumerate(hint_lines):
                _ui_text(draw, (49, 191 + 38*i), line, 855, 30, fill="#eaf3ef")
            _ui_text(draw, (49, checked_y), gate["checked"], 855, 28, fill="#a4b6ad")
            if details:
                draw.line((49, detail_top, 909, detail_top), fill="#31423b", width=2)
                _ui_text(draw, (49, detail_top + 23), _tr("Состояние системы", "System status"), 855, 27, fill="#a4b6ad")
                for i, row in enumerate(details):
                    y = detail_top + 75 + 59 * i
                    _ui_text(draw, (49, y), row["label"], 460, 28)
                    f = _ui_fit(draw, row["value"], 360, 28)
                    draw.text((909 - draw.textlength(row["value"], font=f), y), row["value"], font=f, fill=colors[row["tone"]])
            draw.line((49, access_top, 909, access_top), fill="#31423b", width=2)
            _ui_text(draw, (49, access_top + 23), _tr("Ваш доступ", "Your access") if details else _tr("Подписка", "Subscription"), 855, 27, fill="#a4b6ad")
            _ui_text(draw, (49, access_top + 62), membership["title"], 855, 36, True, fill=colors[membership["tone"]])
            for i, line in enumerate(access_lines):
                _ui_text(draw, (49, access_top + 112 + 34*i), line, 855, 29, fill="#a4b6ad")
            _ui_text(draw, (49, footer_y), _tr("Положение ворот не отслеживается", "Gate position unknown"), 855, 26, fill="#a4b6ad")
        elif kind == "subscription":
            image, draw, color = _ui_base(460, _tr("Подписка", "Subscription"), model.get("tone", "green"))
            draw.ellipse((50, 132, 65, 147), fill=color)
            _ui_text(draw, (83, 114), model["title"], 810, 43, True)
            value = str(model.get("value", "—"))
            _ui_text(draw, (46, 181), value, 390, 104, True, fill=color)
            _ui_text(draw, (440, 223), model.get("value_label", _tr("дней осталось", "days left")), 465, 28, fill="#a4b6ad")
            _ui_text(draw, (49, 315), model.get("until", ""), 855, 28)
            draw.line((49, 379, 909, 379), fill="#31423b", width=2)
            _ui_text(draw, (49, 405), model.get("price", ""), 855, 29, fill="#a4b6ad")
        elif kind == "payment":
            image, draw, color = _ui_base(650, _tr("Оплата", "Payment"), "blue")
            _ui_text(draw, (49, 119), _tr("Продлить доступ", "Renew access"), 470, 42, True)
            _ui_text(draw, (49, 212), model["amount"] + _tr(" сом", " KGS"), 470, 64, True)
            _ui_text(draw, (51, 305), model["duration"], 460, 30, fill="#a4b6ad")
            # Целочисленный масштаб модулей + белое поле: QR остаётся настоящим.
            if model.get("qr"):
                qr = Image.open(io.BytesIO(base64.b64decode(model["qr"]))).convert("RGB")
                modules = max(1, qr.width // 8)
                side = modules * max(1, 368 // modules)
                qr = qr.resize((side, side), Image.Resampling.NEAREST)
                draw.rounded_rectangle((542, 123, 910, 491), radius=12, fill="white")
                image.paste(qr, (726 - side // 2, 307 - side // 2))
            else:
                _ui_gate_mark(draw, 668, 190, size=130)
            _ui_text(draw, (49, 403), model.get("holder", ""), 470, 24, fill="#a4b6ad")
            _ui_text(draw, (49, 446), model.get("phone", ""), 470, 22, fill="#a4b6ad")
            draw.line((49, 535, 909, 535), fill="#31423b")
            _ui_text(draw, (49, 563), _tr("После перевода нажми «Я оплатил»", "Tap “I paid” after the transfer"), 850, 28)
        elif kind == "stats":
            image, draw, color = _ui_base(610, _tr("Статистика · владелец", "Statistics · owner"), "blue")
            _ui_text(draw, (49, 116), _tr("Запросы открытия", "Open requests"), 850, 42, True)
            _ui_text(draw, (49, 171), model.get("selected", ""), 850, 21, fill="#a4b6ad")
            for i, (label, number) in enumerate(model.get("metrics", [])):
                x = 49 + 295 * i
                _ui_text(draw, (x, 205), label, 250, 25, fill="#a4b6ad")
                _ui_text(draw, (x, 250), number, 250, 65, True)
            draw.line((49, 365, 909, 365), fill="#31423b")
            _ui_text(draw, (49, 392), _tr("Последние запросы", "Recent requests"), size=25, bold=True)
            for i, line in enumerate(model.get("recent", [])[:3]):
                _ui_text(draw, (49, 444 + 44*i), line, 850, 23, fill="#a4b6ad")
        elif kind == "admin":
            image, draw, color = _ui_base(370, _tr("Управление · владелец", "Management · owner"), "blue")
            _ui_text(draw, (49, 123), _tr("Панель владельца", "Owner panel"), 700, 46, True)
            _ui_text(draw, (49, 213), _tr("Пользователи, доступ и настройки", "Users, access and settings"), 750, 25, fill="#a4b6ad")
            _ui_text(draw, (49, 292), model.get("summary", ""), 850, 23, fill="#a4b6ad")
            _ui_gate_mark(draw, 817, 123, size=78)
        elif kind == "notice":
            measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
            notice_lines = _ui_lines(measure, model.get("subtitle", ""), 860, 25)[:3]
            image, draw, color = _ui_base(245 + 37 * max(0, len(notice_lines) - 1), model.get("section", _tr("Уведомление", "Notification")), model.get("tone", "blue"))
            draw.ellipse((49, 139, 66, 156), fill=color)
            _ui_text(draw, (88, 117), model.get("title", "GateBridge"), 790, 42, True)
            y = 198
            for line in notice_lines:
                _ui_text(draw, (49, y), line, 860, 25, fill="#a4b6ad")
                y += 37
        else:
            # Служебные инструкции остаются текстом под компактным фирменным заголовком:
            # ID, команды и реквизиты можно выделить и скопировать.
            image, draw, color = _ui_base(195, model.get("section", "GateBridge"), model.get("tone", "blue"))
            draw.ellipse((49, 123, 63, 137), fill=color)
            _ui_text(draw, (81, 104), model.get("title", _tr("Управление", "Management")), 820, 39, True)
        buf = io.BytesIO()
        if kind in ("payment", "status", "stats", "subscription"):
            image.save(buf, format="PNG", optimize=True)
        else:
            image.save(buf, format="JPEG", quality=88, optimize=True)
        return buf.getvalue()


def _ui_generic(text):
    plain = _ui_plain(text)
    lines = [line for line in plain.splitlines() if line.strip() and "┈" not in line and "▬" not in line]
    first = lines[0] if lines else "GateBridge"
    if first.startswith((_tr("Открываем", "Opening"), _tr("Открытие отменено", "Opening canceled"), _tr("Ворота открыты", "Open command sent"), _tr("Команда отправлена", "Command sent"), _tr("Запрос отправлен", "Request sent"))):
        tone = "green" if (_tr("отправлен", "sent") in first or _tr("открыты", "Open command sent") in first) else "amber" if _tr("отмен", "cancel") in first else "blue"
        return {"kind":"notice", "section":_tr("Система ворот", "Gate system"), "title":first,
                "subtitle":"\n".join(lines[1:3]), "tone":tone}, ""
    section = _tr("Диагностика", "Diagnostics") if _tr("Диагностика", "Diagnostics") in first else _tr("Подписки", "Subscriptions") if _tr("Подписк", "Subscription") in first else _tr("Управление", "Management")
    tone = "red" if str(text).startswith(("🔴", "❌", "⛔")) else "amber" if str(text).startswith(("⚠️", "⏳", "⏰")) else "green" if str(text).startswith(("✅", "🎉")) else "blue"
    return {"kind":"utility", "section":section, "title":first[:70], "tone":tone}, str(text)


def _ui_packet(text):
    model = dict(text.card) if isinstance(text, CardText) else None
    if model is None:
        model, caption = _ui_generic(text)
    else:
        caption = model.pop("caption", "")
    # Never truncate copyable instructions / long journals to the Telegram caption limit.
    if len(str(caption)) > 1000:
        return None
    key = hashlib.sha256(("gatebridge-ui-" + _UI_STYLE_KEY + ":" + hashlib.sha256(BOT_TOKEN.encode()).hexdigest()[:12]
                          + json.dumps(model, ensure_ascii=False, sort_keys=True)).encode()).hexdigest()
    return key, model, str(caption)


async def _ui_media(text):
    packet = _ui_packet(text)
    if not VISUAL_ENABLED or packet is None:
        return None
    key, model, caption = packet
    cached_id = _UI_FILE_IDS.get(key)
    if cached_id:
        return key, cached_id, caption
    raw = _UI_RENDER_CACHE.get(key)
    if raw is None:
        raw = await asyncio.to_thread(_ui_render, model)
        _UI_RENDER_CACHE[key] = raw
        _UI_RENDER_CACHE.move_to_end(key)
        while len(_UI_RENDER_CACHE) > 64:
            _UI_RENDER_CACHE.popitem(last=False)
    return key, raw, caption


async def _ui_save_file_ids():
    async with _UI_FILE_LOCK:
        snapshot = dict(_UI_FILE_IDS)
        await asyncio.to_thread(_atomic_write_json, _UI_FILE_CACHE_PATH, snapshot)


def _ui_remember_photo(message, key, caption):
    photos = getattr(message, "photo", None)
    if photos and isinstance(photos[-1].file_id, str):
        changed = _UI_FILE_IDS.get(key) != photos[-1].file_id
        _UI_FILE_IDS[key] = photos[-1].file_id
        while len(_UI_FILE_IDS) > 256:
            _UI_FILE_IDS.pop(next(iter(_UI_FILE_IDS)))
        if changed:
            run_in_background(_ui_save_file_ids())
    if hasattr(message, "chat_id"):
        _UI_MESSAGE_KEYS[(message.chat_id, message.message_id)] = (key, caption)


BUTTON_STYLES = {"on": bool(_config.get("button_styles", True))}
_STYLE_BY_CALLBACK = (
    ("payok", "success"), ("req:approve", "success"), ("payhave", "success"), ("ui:open", "success"),
    ("near:open", "success"), ("payno", "danger"), ("req:reject", "danger"), ("paycancel", "danger"),
    ("cancelopen", "danger"), ("paynow", "primary"),
)


def _button_style(button) -> str | None:
    data = getattr(button, "callback_data", None) or ""
    for prefix, style in _STYLE_BY_CALLBACK:
        if data.startswith(prefix):
            return style
    return None


def _style_markup(markup):
    """Цвет кнопок (Bot API 9.4: зелёная/красная/синяя). Старые клиенты просто игнорируют поле."""
    if not BUTTON_STYLES["on"] or not isinstance(markup, InlineKeyboardMarkup):
        return markup
    rows, changed = [], False
    for row in markup.inline_keyboard:
        new_row = []
        for button in row:
            style = None if (getattr(button, "style", None) or button.api_kwargs.get("style")) else _button_style(button)
            if style:
                try:
                    data = button.to_dict()
                    data["style"] = style
                    button = InlineKeyboardButton.de_json(data, None)
                    changed = True
                except Exception:
                    pass
            new_row.append(button)
        rows.append(new_row)
    return InlineKeyboardMarkup(rows) if changed else markup


def _kbutton(text: str, style: str | None = None) -> KeyboardButton:
    if style and BUTTON_STYLES["on"]:
        try:
            return KeyboardButton(text, style=style)
        except TypeError:
            try:
                return KeyboardButton(text, api_kwargs={"style": style})
            except Exception:
                pass
    return KeyboardButton(text)


def _styles_rejected(exc) -> bool:
    text = str(exc).lower()
    return BUTTON_STYLES["on"] and "style" in text and any(w in text for w in ("button", "keyboard", "markup"))


def _unstyled_kwargs(kwargs: dict) -> dict:
    clean = dict(kwargs)
    markup = clean.get("reply_markup")
    if isinstance(markup, InlineKeyboardMarkup):
        data = markup.to_dict()
        for row in data.get("inline_keyboard", []):
            for button in row:
                button.pop("style", None)
        clean["reply_markup"] = InlineKeyboardMarkup.de_json(data, None)
    elif isinstance(markup, ReplyKeyboardMarkup):
        clean["reply_markup"] = ReplyKeyboardMarkup(
            [[KeyboardButton(button if isinstance(button, str) else button.text) for button in row]
             for row in markup.keyboard],
            resize_keyboard=markup.resize_keyboard, one_time_keyboard=markup.one_time_keyboard,
            is_persistent=markup.is_persistent, input_field_placeholder=markup.input_field_placeholder,
            selective=markup.selective)
    return clean


def _ui_keyboard(keyboard):
    return _style_markup(_ui_keyboard_base(keyboard))


def _ui_keyboard_base(keyboard):
    if not isinstance(keyboard, InlineKeyboardMarkup):
        return keyboard
    if any((b.callback_data or "").startswith("cancelopen:") or getattr(b, "web_app", None)
           for row in keyboard.inline_keyboard for b in row):
        return keyboard
    rows = []
    for row in keyboard.inline_keyboard:
        actions = [b for b in row if b.callback_data != "ui:home"
                   and not (b.callback_data == "ack" and _tr("Закрыть", "Close") in b.text)]
        if actions:
            rows.append(actions)
    rows.append([InlineKeyboardButton(_tr("⌂ На главную", "⌂ Home"), callback_data="ui:home")])
    return InlineKeyboardMarkup(rows)


async def _send_ui_message(bot, chat_id, text, **kwargs):
    msg = await _send_ui_message_raw(bot, chat_id, text, **kwargs)
    section = (isinstance(text, CardText) and text.card.get("kind") in ("status", "subscription")
               and getattr(text, "menu_uid", None) is not None)
    if section or isinstance(kwargs.get("reply_markup"), ReplyKeyboardMarkup):
        old = _note_kb_carrier(chat_id, msg.message_id)
        if old is not None:
            run_in_background(_retire_reply(bot, chat_id, old))
    return msg


async def _send_ui_message_raw(bot, chat_id, text, **kwargs):
    menu_uid = getattr(text, "menu_uid", None)
    native_section = isinstance(text, CardText) and text.card.get("kind") in ("status", "subscription") and menu_uid is not None
    if native_section:
        kwargs["reply_markup"] = _section_keyboard(menu_uid, text.card["kind"])
    if "reply_markup" in kwargs:
        kwargs["reply_markup"] = _ui_keyboard(kwargs["reply_markup"])
    if _native_chat_enabled():
        if isinstance(text, CardText):
            kwargs.setdefault("parse_mode", ParseMode.HTML)
        try:
            return await bot.send_message(chat_id=chat_id, text=_native_chat_text(text), **kwargs)
        except Exception as exc:
            if not _styles_rejected(exc):
                raise
            BUTTON_STYLES["on"] = False
            log.warning("Telegram не принял цвета кнопок, отключаю их: %s", exc)
            return await bot.send_message(chat_id=chat_id, text=_native_chat_text(text), **_unstyled_kwargs(kwargs))
    media = None
    try:
        media = await _ui_media(text)
        if media:
            key, photo, caption = media
            options = dict(kwargs)
            options.pop("parse_mode", None)
            options["reply_markup"] = _ui_keyboard(options.get("reply_markup"))
            try:
                msg = await bot.send_photo(chat_id=chat_id, photo=photo, caption=caption or None,
                                           parse_mode=ParseMode.HTML if caption else None, **options)
            except Exception:
                if not isinstance(photo, str):
                    raise
                _UI_FILE_IDS.pop(key, None)
                fresh = await _ui_media(text)
                msg = await bot.send_photo(chat_id=chat_id, photo=fresh[1], caption=caption or None,
                                           parse_mode=ParseMode.HTML if caption else None, **options)
            _ui_remember_photo(msg, key, caption)
            return msg
    except Exception as e:
        log.warning("Графическая карточка недоступна, использую текст: %s", e)
    return await bot.send_message(chat_id=chat_id, text=str(text), **kwargs)


async def _edit_ui_message(bot, message, text, **kwargs):
    if _native_chat_enabled():
        menu_uid = getattr(text, "menu_uid", None)
        if isinstance(text, CardText) and text.card.get("kind") in ("status", "subscription") and menu_uid is not None:
            kwargs["reply_markup"] = _section_keyboard(menu_uid, text.card["kind"])
        # A Telegram photo cannot be converted to text, and reply keyboards need a new message.
        if (getattr(message, "photo", None) or getattr(message, "document", None)
                or isinstance(kwargs.get("reply_markup"), ReplyKeyboardMarkup)):
            async with _reply_lock(message.chat_id):
                old = _retirable_reply(message.chat_id)
                updated = await _send_ui_message(bot, message.chat_id, text, **kwargs)
                _remember_reply(message.chat_id, updated.message_id)
                run_in_background(_retire_reply(bot, message.chat_id, old))
                if old != message.message_id:
                    run_in_background(_retire_reply(bot, message.chat_id, message.message_id))
                return updated
        if isinstance(text, CardText):
            kwargs.setdefault("parse_mode", ParseMode.HTML)
        if "reply_markup" in kwargs:
            kwargs["reply_markup"] = _ui_keyboard(kwargs["reply_markup"])
        else:
            # Clear cancellation once the command crosses its sending boundary.
            kwargs["reply_markup"] = InlineKeyboardMarkup([])
        try:
            return await bot.edit_message_text(chat_id=message.chat_id, message_id=message.message_id,
                                               text=_native_chat_text(text), **kwargs)
        except Exception as exc:
            if "not modified" in str(exc).lower():
                return message
            if _styles_rejected(exc):
                BUTTON_STYLES["on"] = False
                log.warning("Telegram не принял цвета кнопок, отключаю их: %s", exc)
                return await bot.edit_message_text(chat_id=message.chat_id, message_id=message.message_id,
                                                   text=_native_chat_text(text), **_unstyled_kwargs(kwargs))
            raise
    menu_uid = getattr(text, "menu_uid", None)
    native_section = isinstance(text, CardText) and text.card.get("kind") in ("status", "subscription") and menu_uid is not None
    if native_section:
        # editMessageMedia accepts inline markup only. Send a new keyboard carrier first.
        async with _reply_lock(message.chat_id):
            old = _retirable_reply(message.chat_id)
            updated = await _send_ui_message(bot, message.chat_id, text, **kwargs)
            _remember_reply(message.chat_id, updated.message_id)
            run_in_background(_retire_reply(bot, message.chat_id, old))
            if old != message.message_id:
                run_in_background(_retire_reply(bot, message.chat_id, message.message_id))
            return updated
    if "reply_markup" in kwargs:
        kwargs["reply_markup"] = _ui_keyboard(kwargs["reply_markup"])
    try:
        media = await _ui_media(text)
    except Exception as error:
        log.warning("Не удалось собрать карточку: %s", error)
        media = None
    if media:
        try:
            key, photo, caption = media
            options = dict(kwargs)
            options.pop("parse_mode", None)
            options["reply_markup"] = _ui_keyboard(options.get("reply_markup"))
            if _UI_MESSAGE_KEYS.get((message.chat_id, message.message_id)) == (key, caption):
                if getattr(message, "reply_markup", None) == options.get("reply_markup"):
                    return message
                return await bot.edit_message_reply_markup(chat_id=message.chat_id, message_id=message.message_id,
                                                           reply_markup=options.get("reply_markup"))
            try:
                msg = await bot.edit_message_media(chat_id=message.chat_id, message_id=message.message_id,
                    media=InputMediaPhoto(photo, caption=caption or None,
                                          parse_mode=ParseMode.HTML if caption else None), **options)
            except Exception as error:
                if not isinstance(photo, str) or "not modified" in str(error).lower():
                    raise
                _UI_FILE_IDS.pop(key, None)
                fresh = await _ui_media(text)
                msg = await bot.edit_message_media(chat_id=message.chat_id, message_id=message.message_id,
                    media=InputMediaPhoto(fresh[1], caption=caption or None,
                                          parse_mode=ParseMode.HTML if caption else None), **options)
            if msg is not True:
                _ui_remember_photo(msg, key, caption)
            return msg
        except Exception as error:
            if "not modified" in str(error).lower():
                return message
            log.warning("Не удалось обновить изображение: %s", error)
    if getattr(message, "photo", None) or getattr(message, "document", None):
        known_ui = (message.chat_id, message.message_id) in _UI_MESSAGE_KEYS
        if len(str(text)) <= 1000 and not known_ui:
            return await bot.edit_message_caption(chat_id=message.chat_id, message_id=message.message_id,
                                                  caption=str(text), **kwargs)
        # Long diagnostics need a text message; retain full content, retire old image.
        msg = await bot.send_message(chat_id=message.chat_id, text=str(text), **kwargs)
        _remember_reply(message.chat_id, msg.message_id)
        run_in_background(_retire_reply(bot, message.chat_id, message.message_id))
        return msg
    return await bot.edit_message_text(chat_id=message.chat_id, message_id=message.message_id, text=str(text), **kwargs)


async def _edit_card_query(query, text, **kwargs):
    if "reply_markup" in kwargs:
        kwargs["reply_markup"] = _ui_keyboard(kwargs["reply_markup"])
    key = (query.message.chat_id, query.message.message_id)
    _UI_VIEW_EPOCH[key] = _UI_VIEW_EPOCH.get(key, 0) + 1
    if not VISUAL_ENABLED and not _native_chat_enabled():
        if getattr(query.message, "photo", None) or getattr(query.message, "document", None):
            return await query.edit_message_caption(caption=str(text), **kwargs)
        return await query.edit_message_text(text, **kwargs)
    old_id = _retirable_reply(query.message.chat_id)
    msg = await _edit_ui_message(query.get_bot(), query.message, text, **kwargs)
    if msg is not True:
        _remember_reply(query.message.chat_id, msg.message_id)
        if old_id is not None and old_id != msg.message_id:
            run_in_background(_retire_reply(query.get_bot(), query.message.chat_id, old_id))
    return msg


def _ui_system():
    snap = _health_state
    state = snap["state"]
    if _open_attempt["uid"] is not None:
        return _tr("Открываем ворота", "Opening the gate"), _tr("Пожалуйста, подожди немного", "Please wait a moment"), "blue", _tr("Выполняется запрос", "Processing request")
    if not health_is_fresh(snap) or state == "unknown":
        return _tr("Проверяем состояние", "Checking status"), _tr("Обновляем связь с системой", "Reconnecting to the system"), "amber", _tr("Проверяем", "Checking")
    if state == "ready" or (state == "ready_limited" and ALLOW_COORDINATE_FALLBACK):
        return _tr("Работает", "Online"), _tr("Можно открывать ворота", "Ready to open the gate"), "green", _tr("Недавно", "Recently")
    return _tr("Временно недоступна", "Temporarily unavailable"), _tr("Пожалуйста, попробуй немного позже", "Please try again later"), "amber", _tr("Недавно", "Recently")


def _home_text(uid):
    gate = _status_gate_info()
    access = _access_editorial(uid)
    busy = _open_attempt["uid"] is not None or _maintenance_pending["v"]
    title, tone = gate["title"], gate["tone"]
    if busy:
        title, tone = _tr("Выполняется запрос", "Processing request"), "blue"
    elif not access["active"]:
        title, tone = _tr("Доступ ждёт продления", "Renewal required") if access["state"] == "expired" else _tr("Оформи доступ к воротам", "Get gate access"), "amber"
    fallback = _tr("<b>{} · Личный кабинет</b>\n{}", "<b>{} · My account</b>\n{}").format(html.escape(GATE_NAME), html.escape(title))
    return CardText(fallback, kind="main", title=title, subtitle=_tr("Открытие — кнопкой ниже", "Tap the button below to open"),
                    tone=tone, footer=gate["checked"], audience="owner" if uid == OWNER_ID else "user",
                    access=access, operations=_owner_dashboard_data() if uid == OWNER_ID else None)


def _home_keyboard(uid):
    return main_keyboard(uid)


def _ui_subscription(uid, fallback):
    until = sub_until(uid)
    active = sub_active(uid)
    rec = subs["users"].get(str(uid)) or {}
    free = uid == OWNER_ID or rec.get("free")
    days = max(0, int(((until - datetime.now()).total_seconds() + 86399) // 86400)) if until else 0
    title = _tr("Пробный период", "Trial") if active and rec.get("trial") and not free else _tr("Доступ активен", "Access active") if active else _tr("Подписка закончилась", "Subscription expired") if until else _tr("Подписки нет", "No subscription")
    unknown = active and not free and until is None
    card = CardText(fallback, kind="subscription", title=title, tone="green" if active else "amber",
        value="∞" if free else "—" if unknown else str(days), value_label=_tr("без ограничений", "unlimited") if free else _tr("доступ разрешён", "access granted") if unknown else _tr("дней осталось", "days left"),
        until=_tr("Бессрочный доступ", "Permanent access") if free else _tr("Статус подписки уточняется", "Checking subscription status") if unknown else _tr("До {}", "Until {}").format(_fmt_dt(until)) if until else _tr("Оформи доступ к воротам", "Get gate access"),
        price=_tr("Оплачивать ничего не нужно", "No payment required") if free else _tr("Продление · ", "Renew · ") + _price_text(),
        fraction=1 if free else min(1, days/max(1, int(subs['settings']['days']))))
    card.card["access"] = _access_editorial(uid)
    card.card["audience"] = "owner" if uid == OWNER_ID else "user"
    card.menu_uid = uid
    return card


def _ui_stats(fallback, period="t"):
    metrics = [(label, str(len(_stats_events(period)[0]))) for period,label in (("t",_tr("Сегодня", "Today")),("w",_tr("7 дней", "7 days")),("m",_tr("30 дней", "30 days")))]
    recent = []
    events, selected_label = _stats_events(period)
    for _, event in list(reversed(events))[:3]:
        try:
            when = datetime.fromisoformat(event["ts"]).strftime("%d.%m · %H:%M")
        except Exception:
            when = "—"
        recent.append(when + _tr(" · Запрос отправлен", " · Request sent"))
    return CardText(fallback, kind="stats", metrics=metrics, recent=recent or [_tr("За этот период запросов нет", "No requests in this period")],
                    selected=_tr("{} · {} запросов", "{} · {} requests").format(selected_label, len(events)))


async def _show_home(update, context):
    uid = update.effective_user.id
    previous = _last_bot_reply.get(update.effective_chat.id)
    query = update.callback_query
    if query:
        key = (query.message.chat_id, query.message.message_id)
        _UI_VIEW_EPOCH[key] = _UI_VIEW_EPOCH.get(key, 0) + 1
        _status_views.pop(key, None)
    message = await reply_clean(update, context, _home_text(uid), reply_markup=_home_keyboard(uid))
    if query and query.message.message_id != previous:
        run_in_background(_retire_reply(context.bot, query.message.chat_id, query.message.message_id))
    return message


async def ui_callback(update, context):
    query = update.callback_query
    uid = query.from_user.id
    if uid in blocked_users or uid not in allowed_users:
        await query.answer(_tr("Нет доступа.", "Access denied."), show_alert=True)
        return
    action = query.data.partition(":")[2]
    if action in ("admin", "stats") and uid != OWNER_ID:
        await query.answer(_tr("Только для владельца.", "Owner only."), show_alert=True)
        return
    await query.answer()
    if action in ("home", "refresh"):
        if uid == OWNER_ID:
            pending_admin_action.pop(uid, None)
        message = await _show_home(update, context)
        if action == "refresh":
            epoch = _UI_VIEW_EPOCH.get((message.chat_id, message.message_id), 0)
            run_in_background(_ui_refresh_home(update, context, epoch, message))
    elif action == "open":
        await handle_open_button(update, context)
    elif action == "status":
        await status(update, context)
    elif action == "subscription":
        await sub_button(update, context)
    elif action == "stats":
        text, kb = stats_content("t", "s")
        await _edit_card_query(query, text, parse_mode=ParseMode.HTML, reply_markup=kb)
    elif action == "admin":
        await _edit_card_query(query, admin_header(), parse_mode=ParseMode.HTML, reply_markup=admin_menu_keyboard())


async def _ui_refresh_home(update, context, epoch, message=None):
    await refresh_gate_health()
    message = message if message is not None else update.callback_query.message
    key = (message.chat_id, message.message_id)
    uid = update.callback_query.from_user.id
    if (_UI_VIEW_EPOCH.get(key, 0) != epoch or uid in blocked_users or uid not in allowed_users
            or _last_bot_reply.get(message.chat_id) != message.message_id):
        return
    await _edit_ui_message(context.bot, message, _home_text(uid), reply_markup=None)


def _ui_message_stub(chat_id, message_id):
    from types import SimpleNamespace
    known = (chat_id, message_id) in _UI_MESSAGE_KEYS
    return SimpleNamespace(chat_id=chat_id, message_id=message_id, photo=[True] if known else None, document=None)


def admin_header():
    return CardText(_owner_panel_text(), kind="admin", summary=_tr("Доступы · платежи · система", "Access · payments · system"))


def sub_gate_text(uid):
    return _ui_subscription(uid, _sub_gate_text_plain(uid))

# Встроенные ресурсы GateBridge: иллюстрация и шрифты с кириллицей.
_UI_HERO = (
    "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"
    "aM0A6MUhtQTigDNFB9aAKA//2Q=="
)
_UI_FONT_LICENSE = 'Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/\nUpstream-Name: DejaVu fonts\nUpstream-Author: Stepan Roh <src@users.sourceforge.net> (original author),\n                  see /usr/share/doc/fonts-dejavu-core/AUTHORS for full list\nSource: https://dejavu-fonts.github.io/\n\nFiles: *\nCopyright: Copyright (c) 2003 by Bitstream, Inc. All Rights Reserved. \n Bitstream Vera is a trademark of Bitstream, Inc.\n DejaVu changes are in public domain.\nLicense: bitstream-vera\n Permission is hereby granted, free of charge, to any person obtaining a copy\n of the fonts accompanying this license ("Fonts") and associated\n documentation files (the "Font Software"), to reproduce and distribute the\n Font Software, including without limitation the rights to use, copy, merge,\n publish, distribute, and/or sell copies of the Font Software, and to permit\n persons to whom the Font Software is furnished to do so, subject to the\n following conditions:\n .\n The above copyright and trademark notices and this permission notice shall\n be included in all copies of one or more of the Font Software typefaces.\n .\n The Font Software may be modified, altered, or added to, and in particular\n the designs of glyphs or characters in the Fonts may be modified and\n additional glyphs or characters may be added to the Fonts, only if the fonts\n are renamed to names not containing either the words "Bitstream" or the word\n "Vera".\n .\n This License becomes null and void to the extent applicable to Fonts or Font\n Software that has been modified and is distributed under the "Bitstream\n Vera" names.\n .\n The Font Software may be sold as part of a larger software package but no\n copy of one or more of the Font Software typefaces may be sold by itself.\n .\n THE FONT SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS\n OR IMPLIED, INCLUDING BUT NOT LIMITED TO ANY WARRANTIES OF MERCHANTABILITY,\n FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT OF COPYRIGHT, PATENT,\n TRADEMARK, OR OTHER RIGHT. IN NO EVENT SHALL BITSTREAM OR THE GNOME\n FOUNDATION BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, INCLUDING\n ANY GENERAL, SPECIAL, INDIRECT, INCIDENTAL, OR CONSEQUENTIAL DAMAGES,\n WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF\n THE USE OR INABILITY TO USE THE FONT SOFTWARE OR FROM OTHER DEALINGS IN THE\n FONT SOFTWARE.\n .\n Except as contained in this notice, the names of Gnome, the Gnome\n Foundation, and Bitstream Inc., shall not be used in advertising or\n otherwise to promote the sale, use or other dealings in this Font Software\n without prior written authorization from the Gnome Foundation or Bitstream\n Inc., respectively. For further information, contact: fonts at gnome dot\n org.\n\nFiles: debian/*\nCopyright: (C) 2005-2006 Peter Cernak <pce@users.sourceforge.net> \n           (C) 2006-2011 Davide Viti <zinosat@tiscali.it>\n           (C) 2011-2013 Christian Perrier <bubulle@debian.org>\n           (C) 2013 Fabian Greffrath <fabian+debian@greffrath.com>\nLicense: GPL-2+\n This program is free software; you can redistribute it\n and/or modify it under the terms of the GNU General Public\n License as published by the Free Software Foundation; either\n version 2 of the License, or (at your option) any later\n version.\n .\n This program is distributed in the hope that it will be\n useful, but WITHOUT ANY WARRANTY; without even the implied\n warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR\n PURPOSE.  See the GNU General Public License for more\n details.\n .\n You should have received a copy of the GNU General Public\n License along with this package; if not, write to the Free\n Software Foundation, Inc., 51 Franklin St, Fifth Floor,\n Boston, MA  02110-1301 USA\n .\n On Debian systems, the full text of the GNU General Public\n License version 2 can be found in the file\n /usr/share/common-licenses/GPL-2\'.\n'
_UI_FONT_REGULAR = (
    "eNrUvHdAVVfWN7zL6bc3eu9gAUFUFOWKvaNiQQVREbug2NFgiaCxYMNeiFGjaAwxxoDBxMQWg6aMmozRTGIkMZkQ4yRmYhAO39rngiUzz/t873/fx2Xffe8p"
    "u6z6W2vvcxFGCFnhjUMBvbr36Gn/m9tvCHsHwNGRvVIGDf3nhYrW8H0BQt4v9ho6LNmY31JCuF09QsQ8oGtq76pO9hsIJ+jh+6NBQ6Njp0+1RCKED8P9wyfM"
    "GJdb7NxyFiF9b/j+4oR5cwLQFN8E6PAbuEbNzp00Y1bbeVPh/BU4f3TSuLxcJMILe9vhu37S9IXZOR1WEIS8JIQa3SZPHJcVntZ/ENzbEs63mwwHDPvkRvie"
    "Bd9DJs+Ys+Da48Y1MBb4qvSenjNh3IkHc/MRskN/fNiMcQtyhUZhFly/Ci4ImDluxsTwnzu/i7AnzBdfz83Jm9N4C41C2OshO587e2JuJ/Ff8NEA8+cnI0Yr"
    "klHRa/0Lm8aaEn9H/jAs+Pum7rOE5vqPz+v7G9Pk2/BV0obB/uA+cYbqi5BR/ePzusHGNK2lZ/7IJnaEbKKpqAWajPRwpxntgBYQ5yBuUHMIc0a8AfEwjjh+"
    "BzTp56rpFyibWOFenUCpxBHCLUWEQpNTm9tOye6RhZwoIMhPsKt2vFOcge/CYd51lrsK9wPFaDyOp8fRBeEk2su7ozJxJ5oldEbLSBy6QP1ROZQDHEKd4fxN"
    "uH4vuYuyoL5FTkBT7qgIyh0oW6HshpIFhbVTDOUwlDVQlsG1D6DsZW00Fy4JbYZpFvELkZlfgi7zW1GeEAm1EV3mdqLLQhx859BlMoaVxq18EhyfC8fvwTX1"
    "UPdHedw1V80XwzE7KuLuNtbxt9AJ1qb4I+rO56POcKwe6jFsLmzMUF/S+keNtTCvMu4eyod7T3PZaBbUs7haNIt8hqLZZ96KTpME9D5JaLzF7Xd9FqvRaXac"
    "+067/jS7jvaF7y1QDg1G7eHcca4K6LUGDYe6E/vMxaGRvDtG5ATmWN1ES432QJ9jjEZQMqAMYdfAuMZA+QIUzptegHl+56Idoz07BuduQDnHjtF4lAFlPAhK"
    "Htx/nNGf8Qe+B8Px1XB/Jtz/vvg+Wt1UxgPtizW6/5cC85MYLxgfni3Ah05Q9gMvVKgF4I/SzIf/KCexJ9TZGi+eKYwX3BfQngL0Arr/tyLegjrbxYdnC/Dg"
    "EtB/A9T/gPJQo38TH/5aNP5+h3ozXjxbGC80XkPNeAljnMv9Ex3QZCgVlUogWxqva5va2odGAp3fh3IJyn0op6A8QKg+nRuKVgpvgvw20Ufo21jH3XHJMZNF"
    "l9wigcmudBalSmNc1/DHXfLLfYOCmXw/kX8o7H7BiSay9qS9KIIPhPbrXdez++D6VCb/7D6NzlAzHWB9MtnX2ryLFjK5F9rB8cXodWk9tHUWrj+CEkWTqx+4"
    "Pkd6BV0DvVml0f0XlMu9DXRpC/K8Ck1j8xfjUU+uK1rJx8ExKNwNqH1Rf0GGulOT/HfS5F/THQ7a1+T+C2gL5J6fDcdPo63iEHRaXA3XvYq6CIPhGOsnC3hU"
    "BXT9FM1p5i+YpWjWPzvHdKlJ7x4yfogdUH8xBtpoD9fcaBoP4yX0Ly4AOgAfhCjkx2ciP/ElmJcK8i4js9Adxcm9YP5U4zXTo2lSe6DFdvQ+6Eke8HC08CXI"
    "PEWxTednAf3N/BD43lSLD1CemAj0KIV+LGiWnIvmSQloe3O/Gu3Z/HnUCaHHXyLUIEJ501X+/IiO/ONzOvLRSKE10H0q9LsEBQINwjS+MdoBzzW6Z6NeXCXq"
    "wKnwvTM6zfjPeMBkQOMD8F+b+9M6EOrOMP5Y4VUUpclSH/S+5IsuixzUh6AeCnQQQB7XAH2bx8nkhPGK6WKVyz5qtGS2EvgmLmysE+YgnskO49+zNdM3sQjZ"
    "+WvI1FwzOX8y1iRtbO8J8agdn45aN49Jk8XZMPemtkQv4EEs4y8cA/nXbHBTzewPswGaHwC50HT0mfo/6AJ6y/RU0xEmq031E37+pWayr8kY6Io2/7/UzWNs"
    "5gvTGSa3zfxpptOTegnaCPycJenRRrEVyMkVuP4hOsrPhPvfQkelzaideBi1ZrZFPAO0AL/G94LxRIMtKEc8sz+aLQHdZvolj0Kp4m8g7+HQzj9BDrqiVeJd"
    "NEezUeBrmF9jvqVZDqSDcH0X1F/jd3+Y90iY/zyQKw2IMHjnqskrLnSEh2t+GzH/gwFHoCvov/5pfv6u5s+zoA3wO1rRAAnznXD/cSgnmmsuFOzrswWhBK1U"
    "4DhWyGuolh+BaqENdu9t9H/4Y+NSqtAsw7doFv4MRZAGFMFFoohnP5NTSEfj0F4o74O9P0e/RZsZpmBjE2Y2vsoKQY1l0F9nGMdXeLi6ugnPlIuZqC//FdrM"
    "Cq3T5siwwN+bSmfwwb7sfvaZ7kAb2dy1Nk/iDlw5quMHogj4nM0K87XCODh/EuVquAgKvoT+r/7ATycxnkDpJg1B7aAt1t5coQzdhjGUP1/Iuv889vS4AJwW"
    "EDrsqp/9jA7rFqAsKHObbZimDysA6yiuIla5Cvi3L8B+5UF9CmrA+PWfQIFZ1X8PZaDwJt7WbM+QS6wY8rTDO9ZqDuVC7QFYloLwvYAa+dCArICcgGMBZwLd"
    "AjcEbgrya2xkSBt0F94Cpj5/pvFO49n6v915dOe3OxV3Dt9J+eaLbz7/pt9fsfPTv7dFgecowahlgLmchPbJKncOHhnwYVpgq5Z/+RpgFgPKUUq5YWFARWNj"
    "ykjOm08r533KaahUzoUG3/mfTt5p1bJfysiA8oYe3Zta7ZHZHY4NHQkf2Tc4DMd7dNfOsU7L+VD475NZHjBhcsBL5peCO75kntixFaogS52Nj1VaZ6d/htJH"
    "sfSPrfTfRvq7Sh+q9LdQ+quR/msrfRBKf3mpK/+LSu9vpT9vpbV19Kc6+k+V/tiR/pBM76n0+1j6Xc1Q/ruttAYurBlK734bzd+to99G0zsq/UalX8fSf9jp"
    "V1vpbZXestIvl9Cb79C/q/RzuPzzJfTG9V78jSX0ei967W/e/DWV/s2bfqbST1X6iUo/VunVrfRKtR9/RaXVfvSjWHpZpRdXWviLPvSCGz2v0nMq/UCl76v0"
    "rErfU+m7Kj2j0iqVvqPS0xZaWRjKV6q04u13+AqVvn0qnX/7Hfr2Uu7UW6H8qXRnIz3l5N4KpSdV+uZWekKlb6i0XKWvq/R4Fn3NSI8dDeWPZdGjZVb+aCgt"
    "s9IjMOgjdfSwSl9V6SGVHrTSAyp9Zb+RfyWW7jfSl7NoKVxSupXuU+nePXp+r0r36OnuXZ787iy6a6eZ3+VJd5rpDoVuV+m2rQZ+m0q3GmgJ3FSylW7ZbOS3"
    "RNDNRrqpjm7c8A6/UaUbitP5De/QDUu54vWhfHE6LXZy60PpOpWuXdOaX6vSNa3pSzDNl7rS1at0/Go7XaWjRXCgKIsWAqUKQ+lKC31RpSuWW/gVKl1uoctU"
    "ulSlBSp1Nr6wZAn/gkqXLKGLs2h+qoPPD6WLVLpQpQuMdL6ezlPoXJXOqaN5dXR2HZ1VR3NVmqPSmSqdHkinqXSqJZmfOpROUenkJXQSfMlW6USVZql0gkrH"
    "q3RcR5pZRzP0NF2lo1U6SqVpIxU+rY6OVOgIN09+RCwdrtJh0POwZJrqoEOxmR/qQYfY6eC+Nn6wSlN0dJBKBw4w8wNVOsBM+6u0H5zpp9K+fcx8Xxvt42vg"
    "+5hpbwPtpdKeW2mPrbS7SruRVny3Opr8Du3ajzpVmqTSLp2tfBc77Zxo4jtbaWInA5/obDTRTgbaUaUJKu3Q3s53qKPt25n59nbaLl7HtzPTeB1t60fjDDS2"
    "jY6PVWkbHY2J1vExBhqto61byXxrM20l05axtEVUKN8ii0ZFWvmoUBpppRHhoXxEVxoeSsNCdXyYiYbqaIhKg1UaZKKBMM9AKw3Iov511A+m4JdFfQ3UByjo"
    "o1LvOuqVTD3hi6dKPbKoO1DKXaVucJObJ3Wo1K5Sm0qtcIFVpRaYqyWZmpdQUxY1qtSgd+MNKtXD1Xo3qlOpYqaySiW4TFKpaKdCFuXgJAcS4KBwlKpgtcw8"
    "aUWxmSKV4gqctXIdbvH/hz/0/+nR+eJ4VIGq4fU+KkO78SH4lg2uYhYcKSUn0Eo0F46cw9V4NWkFxw5BVHcNrixC1bQMME5fFAdHEbrJE/QQp6KT0EYCtuME"
    "EYAaN5A7yQ3hKrh73FXUnsvjrnKZXB6Oo/v54fwhKAn0ArGiy8gfVeCvUR46TX+kcbSK684Z0df0Ki1D30EvDJpVo2J0AOXDWOw4BxWQfDIEjlzir6Kd8MqB"
    "81fxXnwNRncar0A30HbKkd5oL74B86pG/0YraCopAPcbR7Jh/Jegratw/07Auoi/gRWkkhZwDEYPfY3X3n1pK/6G9nqACqDnVIh/KwS7GAy9MIodwudwrbAZ"
    "laJrdAydRW/hlVwwd5jrjYpdFKCZqBja3snuEbLxQpg7e+Wz1sl8LhOXoR+5THE8tH2BzQj6PEmGwIyyURWU+YIZ5tQJr6SrYaTsrC+6KvblouF+aEFcArNG"
    "KAcw0VT4lI+OoxOoFd2KiqElbb5Ce/7fcOdu7g7MuRivI/9GV2l3FImyuftAa4AfaOsTaNAGevwbXkLMtDudQQ/STzlfrhc3gVvIreNOcA/5FnyZ4CfkC1+K"
    "PcSXxN+kdGmxdED6RsZyovyqMkmp0SXqinQXdb/r/fWz9aX68/rHhvWGcmMr4zLjRZNgmm76t3m2ucxcaxljTbCusdba+tkW2UptH9lq7dgeaX/PoXMMd+x3"
    "07uNdKtye+Qe4J7ufsP9N49Ujw0edzxjPAs8T3lN9NrvVeM916fIt49fa78t/sTf07/Y/zP/zwK8AgoCvgzMDvwjyCvo3WCv4KMhniEvhOwMKQ8dHpofeir0"
    "57DEsJ1h74d7hfcOTw9fF14Z3hCRFTEn4sWILZHmSJ/IiMjOkamR06J0UfOilketj9oZdTTqTNTlqBtR30f90WJMi7wWBS3WtChtUdni05ZtW37a8nbLH1o2"
    "tvJqFdZqSqv61sbWAa1jWvdsPb71suiM6KnR86KXR2+OPhBdHl0VfTX6HzGnYj6IuRrz95gfYtQ29jbJbepjxVhrbFBsx9gesVtij8Z+FhcR92LcjbY92m5o"
    "+0G8PT49/vt2tnYj261v93P74Paj2n/QQd/Bo8PkDq91qEwwJbgn+CeEJ0Qn5CecS3jcUexo6+jfsV/HoR03ddzZ8VTH+k5cpyWdbia2ThyQuC3xUuIniV8k"
    "ft2ZdFY6Wzt7dR7d+a3OZzr/2MW9S/cui7pUdrnQpTFpWNJJJ3bKzhnO087Pu3p2Dey6vWtdcpvklOTtyZe66bq169al27huU7rN6rap287uxu5u3bt2f6H7"
    "0e53evj1iOoxrseJnlzP/j1H9Hy156NeXK/hvTJ6Zfea2Wter3O9Db2H9c7sPa33vN77+xj7uPWZ2Od4n9/7tuo7qO/Mvrv7XurXqd9r/f7ZP6z/7gHKgMQB"
    "MwfMG/DCgAMDqgd8MeDuwPiB8wf+OmjyoAWDVg3aMmjfoJ9TElLGphxNuZDy95SfBiuDjw6RhziGBA6ZOeTdIT8PjRmaMnTW0NKhn6a6pWakbkg9m1qd+nnq"
    "o2Gew7oMGz9s1bDXhjUM7z/8xeGVw/85wmvExBFvjIwauW3kKyNfH3k7TUwzpaWnLU3bn3Yx7Z+jgkaljdo86uZoNDp0dOroMaMvj+k5ZvOYr8fcG/PbmMb0"
    "VukZ6S+ml6V/nxGU4czIyNiR8c1YYWyLsXFj+4xNG5s7du3YLWN3j31t7LtjL479eOyXY78b+6+xDZlypj3TJzMkMyYzMbN3ZmrmtMxlmaszN2buyTyceTLz"
    "vczqzM8zv838OfPPcdw48zjvcV3HTRqXN65g3PnxyviE8ZPHF49/e/xvE2ImbJtQnzU966uJ7SdumfhddtvsxOyV2VcmmScNnrRl0u5JBybVTA6enDq5aPLb"
    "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"
    "pcNUbQA6UVdD5wWVc/8k9M8PKv8f5xVwQQ=="
)
_UI_FONT_BOLD = (
    "eNrcvXlclUX7MD5zz72f/XAWDnCAIxwWEdkEBFSOuCFu5IKgoKiIK6Kplamp7WWkZRqa5ZqZmZGaqalpYZua+oj1mJn5uFWS9fSYGcL4XnOfg0vfnt/7vp/P"
    "76/3jHPPvc5y7dc1M4gwQsgCBx6Ze3Xv0dO2xPE5QnQq3C3uVThg0OCPp7SD688QsrbrNWhInrEyYRXC5msIceYBg5JSq14KWowQroX3i8ZUjZq6yPfSfoR0"
    "F+D68TEPzIjssitFRsi2B94fXDl1XNVwbtKvCOnHw/PN40ZNn4okSIhWwLV+3ORZlS5XzksIhekR+r7j+LGjKuIm9u0E9YfB84zxcMP4jnIVrgfDdfT4qhkP"
    "7V91EPqLoU7l2uTqMaNC44tSEXKaYUDNVaMemip/JCbC84fg/cgpo6rGttN3vR+h5u5wj06tnj7j1mk0DNrvzp5PvX/s1Dmj1l5GyGBDSHoDMdhwI3YOTRnz"
    "zUhTp99RBAwFft83Hc9qLf+4v3mL6YgyDt6VEYf8P/hOqqJuhMyeP+7/M9V0RKvprh83l93h5pL+KAE9hPTwpRn5oAYk/Mx5oOQR5pdye5AAd9KE5VBluL8k"
    "X6NKzgrf6mRCRJ7j+PmII1DlxNa6Cyt7VKBIFNkmXLRRG14hVeHzcFvwP+WPwPcAMbIBR/AJ6GNxO1oovIBWyzzKE5vQbG46+phsRHWQ1/NJKB6enyIqqiID"
    "UTWUx7lGqOoFNBryZchrIT8DuRTya5DnBa7nQp5I0tBFyAtYHa2ZX49qYJhPiSlIFV1oj3AWVYrroXzQn8UX4Hor2sM1sXyrRkyD+/CedB2ewX0R+i+c8Zdi"
    "PDz7GC0RZkJd8+Ae1CmfQJ3FBBQrHLrVKBxBpWwsrM9QLoT2j/IMBgiNECpRsbAbbeb3aWWpUIWKyWz4jp1vRZu5fSzf2iMM9J/LRWgTuy/M83/H3iO/wfcf"
    "wzhPoFB4tlrIRBFSBcoX4lEEnLv4jawujLhGzLOSjb8V9gCfLRqcnKgAShd7B/plhHxQRjiUfwzgmYBe0+APsNfuwTPIW7V7CwAnC9AwIJQq4TzU5UQLGH7g"
    "WoT7s+H7mfD9ATkfVQTyeAZ7De5/k+UtgFfARSseWjPgweHHBSKQu0LbnlY8/I+8HcZ4BCVquLgra7i4DOUBgBuD+99keTQq1nBRdW8GHJwM4OIilFEa/Fvx"
    "8JfM4AJlfw0Xd2fAhYYzKFld4iE0ntGp1uf26CV1AIyP4boqUFckKgE4PwW5DvJ5yOshHwC5EcnPQFPEa/BOAD6ShFQhQMeMFgOw6spoV+mERiiq/x3x2QD9"
    "JqAcrQzQv8YDjL4j0WxWn3IIhQvvAH9sDbzPvnsdjbib/lnJeEBrk9E+1Cn9AveB7qXJ8M6D6HXlX2iP+grU+zjgviDQzln0mFIB5/HoMQ3uyyCbgYbbA0we"
    "QNPZ+KGdcH4DqhBeAXixPAXyt2ga9GOz8FQA7k9p9K/xDr8OyQyu0q9omkb3V+HZI+hxeR7wzD+hXoLipE5wz6S9/4z0KZxHodzbON6B4lj7Wl3AS35coyiG"
    "D+kqGiZtgPe/R3FaP17x45C1L++D8QIexF3Q1/MoTmawfB9thn6YxY0oTf0O7ZFvQPtMXkCflfNwDX0AvFcDDu+TlyOrPBdZW59DqQqLtWutVJJRuVwCdFkL"
    "7VxGxbouaIYyGu4F2mWw1+i1I8pE6GYK0MZWhFps/vznWlL8x/2k+IYsbYR+zYB+uFAyfwFhDW+MFqG/bNzCIJTNF6O2IqOnYWgzwz/DAaMBhgdN/sHYGR0E"
    "ymQojXIEShVXAmw3QP0PADz+ASVFm9VkGGcUwOFVNF08Azhp7SfQiYYrxosMhoFSk5WAN/kSyADQYYx2GP7uKYHf5AxkEh+GdwIlo/PWvmp9VKHNV1CGOA0l"
    "aPQJOLo99kBd8hWgxwf88pTRP6PB1pLJHyYDNL4CutB49K7yf8AF+JbxqdYW0MXt8g4+7ykZ7TP6Y7wSGPe9ZaCPrXhhPKPRbSt+AnC6XbrQYv4MGqb0RIsl"
    "LxomX0OfS6VojbgafS4sRGuUX1CG3AYlMNkih0K/3od+hAJ/LQB+nQx4APmjyRLgbcZfam80Ql6IpslPQrtfQftvoMfgu1yt/6BrmF5juqWVDtQoeP8h+K4V"
    "3wFYM/0m+3WcVnLrkGaW4CJNbyPQEQiDHYEOo7/9aXoeMrw7BeqYIvuzZpCwOuH7E5CZrlnCSiEPnYC8B/ISVsI76ZDTBDeOZZnbBDZCEVoLdawF3VeH/j9+"
    "rF+6J1CeKRjlcWEojiwBvldR3N3nwD9HSV/0GuQDIEteEnhUw/Qa65u4+tZ+lrm1t5bKYLswfYmL6PiAPbNQ7oJ6imtAB0LmQ0FuONE+eGeFluF9sFVOsu/h"
    "fDI/HXWGPldodW7HHYWH0DlxAYoDHfMKXHNM14p/wvPtaCo7Zxl/iv6vfqCnOwov3DoFsPYpq1EPqIvVN1PchPa0yhuNhpldchUlQI6VGyFDCfLmIMiaKijX"
    "+2VP81OQAb7NqyHL8j6uoJUmkJ8EmJVogyPWSh4xGz8Y7E4ChPIIuiV4IysiqyM3R+71ODyLPS+2Cb91i1nFaDXPzMmJ9z65de7W/uZ/nLtx7j/ndp7beK7w"
    "+6+//+r7Pn+1c+/83pdEgSccRu0izXWct3dFne++4sjPSjyJ7f5yGWmWIutQYZ1hVuTOW7cKi/lQoaROCKsjXrmO90ad+28PzyW261NYHLkTx/XoHqi2R3l3"
    "uDmoGE7ZFdyG+z26a89Yq3WCF/71Lq+LHDM+8lnzs1HZz5rHZid2fZybj2MQRQR7kQWO0diDspGAoxFYQTgKOeDYJnCvjfYeOyc4UnsegT6AYziqgKNbexqG"
    "XHAMReFwDNHuuLRjsHZ0akeHdrRjGzJCrXbtip0THKSdW7WjCRvRXHhu0q7YOcEGrEfPwT2Dds+A9iMe67EOlcA99oTAcT7c02EVxcA99oTA0Qf32B2CFe1L"
    "WTtK4I2wI/tC3Ppye6FrEBa1cQnakdfeItqIOO0O1o7Id2suudWFUEqab7YTmim52Y40UfLnjV7Cn3PJjV7kjyZynZLfKblGyX8+IL9R8m9KfqXkl3BylZKf"
    "G1XhZ0oaVdLo46/8pApXUslPKvmxifzwgkP4gZLLTeRSE7kIFxcpuUDJeUr+Rck5Sr6n5Cwl3zWRM98GC2cqyLfB5PTqcOF0BfnmlFf4pomc8pJ/HvcK/2wi"
    "X39lE752kK9OmoWvbOSkmTSc0AkNkeSEjvwD3vhHEzkO9R/3kmMv6YVjUeTolzbhaAz58ohV+NJGjljJYXh82E0O2cgXn38gfEHJ55+VCZ9/QD6fz3/mu/Wp"
    "V/isjHzm4z/1kk8oOVhB6hebhXpKPg4jH1FygJL9H2YL+5vIh2+HCh9mk317Q4R9qWTvHouwN4Ts+cAk7LGQD3brhQ9MZLee7ILGdlGyk5L37WSHlbxHyXZK"
    "tlGy1UnedZE6B3kH6nmniWyBYksTeRvefzuUbIZi81zyFiWbYsiblGyk5A1KNlDyukrWU7JurVFYR8laI1nr49cAoNY0kdXwyepwsgqKVU3kNRj8a2HkVUpW"
    "vvKBsJKSV1aUCa98QF6Zz69Y5BVWlJEVPn45JbVAHbWUvNyeLIMPl4X7bpGl8OnSSPKSniyBW0v6kBeheJGSFwAOLzjIYjNZ5CXPU1JDyXOULKTkWUqeoeTp"
    "p7zC05Q85SVPUvIEJY+nkseWkUcpWUDJfBeZp5JHKJlLyRxKZjeRh5vILEoefGCD8CAlD2wgM2eECjObyIxQMr2J3D+XTKNkanU7obodmdJEqprI5CYyiZKJ"
    "lEygZPwYvTA+lYyjpDKVjK1QhbGUVKikwsePGa0KY/RktEpGlduFUctIObYI5XYyUiUjKCmjpBSuSykZPixUGE7JMLgaFkpKKCluIkMpKYJr360iSoZQMjic"
    "DLKRgfe5hIFN5D54cJ+LFA5wCYVNZEB/izDARfpbSL9w0rePTehrJ30KLEIfGynobRQKLKS3keQ3kV49bUIvO+lpIz2aSPduRqG7iXQzkryuXiGviXSFOrt6"
    "iS/XJPgoye1iFHJNpIuRdO5kEDo7SCcDyakg2ZRk2UhHSjKDSEZ6iJDhJekdbEJ6CEnfz3dQDUIHG+kwn09L1QtpNpLm41P1JCV5g5BCSTLUn7yBJOlJ+yCS"
    "2C5bSGwi7exeoV02SaggbStIPCVxdhLrtAix4SQmknjDSXQUACAhOpxEWUgbZBDaNBGPiXh8fKSNRKgkPJy4w1yC20vCTEFCmIuE7QSZ8QIfaiAhrj5CyFzi"
    "gkZdfUgwJU4LcUBrjiZih3t2L7FVkCALsVJigWsLJeYKYjKaBVMQMe3njWZinM8b4ImhiehTiQ6GpnMQ3XxeNRDVxyuUyJRIlIiCKoiUCCoRfDzfREgFKCSL"
    "wFGQXgYBWwgyELwTVzxRgxP+3/ihhP93f26EK3EarkR70I9gO3ZGa1ETiQBLh0OVcJeVm/Fg1AjPR8ObC/gn8GAoq8Ba5OD5PP4Is4twGhqNpsGZl1+P96Dd"
    "6CJ8vQDXCPnCMPa2P1wH6brwMf5VyOKywE+t4jvzW/kF/FZ4YyZfyS9AdXDM4o7zK/nZ/FF+NipmPcN9WWb9QCtwAdgNK7gVuDt24e7cERZNgKe5eAXOEQ4J"
    "h9BJdBIXwpub0YOcij/Fv+EkXIy3wlfX0XUcAVfpXDq+ii9Dj2vB3iwGa3gFWgR2QS2M8Aj0+yL6DU0HO70SLRJOcgnCSfQxOoe+hvsITcTMAnSTROEkpF/R"
    "RjQRIHMOc8JJ0SZ5+EruBmrEj3EbuBs4CnOQrDgCoDmCHOHL+U/5Z+ApQAfs3jQSQfLgWMreEE7iFdCLc2IlngXvsTQb2mnkPuZ2whj3oTMwLmidK+VmcyvQ"
    "GbwF74YeI/QE3sKXS6PBCl8hrgD/6iqDDTrOHQF4FGrwWIgWgm94nRfRr6QvLuc3Moghr3AAI+yRCkQrWoYLpMdgJIhkotlg0SL0OUbCAX+Ct2TRjZbxseQ1"
    "6DvHzW2FG56FjnBZZDRaqaUleCdagnai6ZpxHBMwV+NRX7QFd8Tvc2u4XdwlYiHDyONkLdlFjpLLfDxfxH8qtBUmCrtFm1gg7pQsUgdppPS49Lr0mRwtH1Oq"
    "lMOqUx2u1qi7dEG6vrqpujf1or6NfqP+liHf8IThirHc+B9TpKnUtM38nMVredpy3PIfq97a3lporbC+EhQdNC1ot02yldo22PX2AfaH7NsdDkeaY63jorOt"
    "8yHnp8Ek+B2X7Cp0HQ15J3RhWM+wtW7idrlnu/dC+iF8UPjqiOSIXRHfgkX/jifPc6yNrk1smy5tLkU5ooZEPRd1Ibogekb0Z9HXvQZvb+/D3oMxXIw1pk1M"
    "aszimJUxG2N2xhyJ+Sn2fFxZ3IS4mXEL4mriVsXVxR2Ia4i7Gl8dPzv+qfgl8avit8efaKtv+0Xbr9r+q+1vCaaEqIQX2pnahbaLbZfWrnu7wnaViQmJmYnd"
    "EgckDk+sSpyXuDhxXeLe9vPaL2z/cvt17be1r29/MklJ2pL0YdKhpO+Sfkm6mVyQXJQ8PflYSmLKsykfp1xP9abOTj2ZZkrrlPZs2j86jO1Q02FduiV9Wvrc"
    "9GfSP0r/MiM0IyojISMtIydjasaajKMZpzMuZ/wnU59pyxycWZr5YOb7mR92TO+4vOPxjmeyYrMGZQ3PGpM1Kasma2nWq1mvZ13KzssuyJ6ZvTb7aI6Qk5iT"
    "lTMrZ33OzU7dOvXp9G6n5s7OzkWdR3T+vktSl8ou93f5rMv13I65FbmTc5/PXZb7Wu6+3E982b483xTfCt+nvuaukV3bdR3bdXHXH/I65nXPK8x7NO/5vEt5"
    "V/Ou59FuYrfsbuO6Lem2qttb3d7vdrx7ZPe47kO7P9H9kx5qj3Y9+vWY02NTj7M9g3oO7vliL9RrRq/Xe33V67tel/Ll/Pj89Pyu+evyb/Qe2ftU7x97/1nA"
    "F5gLOhdMKXip4PuCpj6mPlF98vp807dT3/y+g/s+1XdX3yv9Uvrd129av5p+G/ud7a/r36X/tP5z+z/df3P/Y/3/GOAe0G3AxAE1A94ZcHTAL4X6wvjCMYVL"
    "7pPvm37fvPsW3vf6ffvu++S+swPRwKiBvQdWDawZuHngN4OkQdmDJg96adDKQZcGRw2ePvj9wR8OPjT46yHmIblDJg15acgHQ84WcUXRRQOL5hW9UXS4qKHo"
    "56KWoSFDY4a2H5oxNG/ooKHDh44ZWj109tCnhi4ZumropqFbh+4e+snQfwz9buhPxUpxSHGb4rbFGcV5xf2LS4rHFk8rnlv8TPHS4jXFbxfvKj5efLn4P8W3"
    "ShJKhpbMK9lScmoYGtZ22KBhq4b9ODxj+OPDDwy/VdqxdGrpQ6WbSk+VCWWpZWVlY8uqyl4q21PWOCJsRL8Rj4/4YKQ00jTSOTJiZOzIQSPnjvxw5B/lGeUT"
    "yx8vf+1/m94r31veUH5lFDfKNco7KmVU4ajqUc+PWj3qxGhxdMfRg0c/OvqT0TfGSGPsYxLGDB/zP34VpoqXKtZVvFPxYcWXFd9U/FTRPDZibLexpWMnjF0/"
    "9u2xn429MPbPSrUyuDKncnBlVeWsyicqX6zcXPlp5eVx0jjzuLbj0sfNHvfcuA/G1Y/7bbxpfNT4/PEPjF84vm78TxPECXH/NXWfcGhC88TuE1+Z+J9J+ZNq"
    "J12a3Gby/MmnqzxVL1bdmOKa0n3KN9VCdXb1I9WvV++pPlV9c2oYaMMIUHZPgeYQkIIifCbynLgQ1cg8kTAnItXc0KkxNSsrBSVdaG5Mxh4L8RCLx+IB9TQ+"
    "jdI0PJ7WCidbPqYj8NqWw3Ql05wfk01kPNRIkITCfSYBP8+zGSCe43mRyObm5m8bU5D5GlQMRmeUlsj4nw/9DPWAEmOZ1bIQITFe2IdCUQTq40txCfjFMKcU"
    "ZNK9GG5XCFpkMUSEu8NCQ4KdjiCrxWwyGvSqIvsjDiGiLdLccNjJ+t3pQmpDJ2grcEzGxBOURjx2j5ajgrSc7tEyhptkUTmWR50Zhe10Rw8cRuvKz5TTG+Vn"
    "y+mPOL8nvYgHluNCeqMnloV9dB5eQOedpFe/pgvwPJa/xtaTeEHLJnqVRV9W0xOCKNpQFGqLUtB0X26YKnpDgy1OW7TOncAHi0q7KE5YJi5t51wWvDR0idXW"
    "bgnidHHYnYQEoxgXbVHAMU8IDSIoSXRGppob6psbnJ2anZ0amust1iz4ByOsb4Tb1xrNv1+1ZEGyOrP8j6xZWck4irTHsZZw7LTEtsfpHTJycZodruzsrjMc"
    "222iRCxGKB1Bli7wQgwJXYvn/lQ9/coszy+f/34er634bCz8i6RHrv2xtteQ/r8OHVpIT+BEoX08FnNyeZwptt3+5rbPlcvn5TahtG2SQM+JcR+8v/Mg+C5Y"
    "4Huk53Sj79KfcF5e925AZXm3zksfgz2iQ07AbSxKQ2N86aG6kBCXSxccHOpFr+rbv9pmedyrIeKr+uXB1tqwkJUdXCkJoQqR7Yoim1LkCCVBNnk7mL+tb4Rh"
    "X73Oxs0gYb6Qeq3TBe2O+Wpyn0HFkln4meWSNriNCENMS82AEcamOmDYUW1iABxg+qR57rp23vWemNarf7/8/L79eu3+6qvdu7/+usV7hrz+3c2a3SdP7mY5"
    "v3///Px+/bnxs++fPnv29Ptnb/zn3r2nT+/dc6r5hGg4tXfvN9/s3Xtq45z7p8+dO/3+OYyqZ986L66H0cegZJzhK9Fjg86kyKpJVuR2ie2T+IRkE8YoDsfH"
    "mhBG3uRYGfO8LlGxIT78BXfiGqNnlfu1kJXGWl6JbYuisRsoXpcc7ba1jTa4nTwWFGdbg0WfYm5urG9oaDR/clUjBT85WLI0evnkwvVLACAzgE2jFGeWH1bG"
    "n+H0dgGQE9hZSZutcixGZb7HRWQiJl5RTKpRp8Tqkh0I7EXepbhVty4s2YuS1CSdNyZXzdX5pD5qH12fpD7Jw/Awbog0TB2mGxJX2r40uTh1ZGoFmsCNk8ql"
    "CeoEXUXM/NR2ik6NdelCYtvqsnTpYcnu5PD0CB9XoOsd2ztuKB7KleqGx46DTybr7GW4TMFdcKZH5CTsiTXiqEgEaMvUaDst1eG0tMdRGg6JRtSAyUwSgZen"
    "Zwo401Q9Bntp8egJPzxK/6QfLFrbNo6eGH5w0oiNhf2GpLzcNW/Tg91mpJKztEvPLVN20AuT6L6qnt2x/fSL5yamT8xeV+9205+S2+dktBlKTyQ92Gv62vh4"
    "wBLIO1ynyTu7T8XPs8g0zxEeUMDEXKMm5HBdQLzB+3X0N8KDNWtg8hatl9YZJczLSGfhzUaQjvWpViZwzZq8jeHSO1jZaO02K+Hp18tfXFKL4+fPn0d/+wMD"
    "reEDv/9Mc86codlsDcJ6+ht3Q6s5zGdA68V1RoOkWkREjCA5Uhtbqw3KsKZ34GI9Dqvdxknr58MPx9cueXE5/e0q/uTMGXzw599p7unTtNsfrNZ4LosXgWYt"
    "qKcvzmzQqYrEg5BV9TIRXrfojSutsl4limghmHDIxOsUg2gFxVGf+i1kpyaRGCTqU+EfozZswJIXgCLEJuJMwZJm8fIi3YEL+tJtm+jWvri/dtiE+/EH3t5S"
    "s5NuxMU7a7a8XbMDF9ONO6BHpxASTgs8yJA2PjOSyBsK3iDIPLJyqqhnLTd3qgdCv9YJSgA/CHpoDQS8hRzn1JbrV1uuc6rAt1xrbLnG6Rs5PRtlFT3DZeHH"
    "QEK5fHryJtooEh5cqCARINZwOAA4qCEq6Dge/8fJCvwYPUoX4pns22q8hzvPnQUKsL7PvYU28RjxAHE/+uEjTzU3o+U57iw9w94+DoKAtUSQ5X20kWON+Ikl"
    "yf/ycaZUoXptxcitPK5Ro62g9zmgLA5hklSvIfLa4WRwOaM443ct/z4jnPyzismX0bfOC0kB6RrlC1I2m8hm+0pTbTBy6J2iw2oLhpY0wrzARGcyNscAu1jM"
    "jFGwGXkikUU7ki0T5syZOHHO7Img4fbTb+gpuh/7cCyOwT6uEQdfvEh/oBd/+AEH0xpahZfg6XgGXkKr2PguA3Z46LOK4nx2soXntgg1EtqiyMFiCEHBAtYB"
    "bBrr/SNOvdbYoA1bsHg9zLL4FQ+m6/BwPAUPvtmIVXIwH4v5N9Ppdah5LUL8WRhdMFroi0duXuCd2BHsFgTeKwQj42KTbrN1JY/e4YLtAjLKDjsONRKX+ds+"
    "dYbBxbsQubW/Ywlo0EYm+LJutw5X9whATV/4YjhnW0dbJyHI6BSCnU5ncBvUxtkmOB2lO9OD81CB0NPZM9hUhsow6zfWlCfAUgI1mhbJM8XK9edeuPkx5+nd"
    "s2bmsK8efpQ+jPU4/pEvcCiYEaH4XN4j3SfM79cX5yckNp54+MS7MMJnbp3nr8II41BfXwKybw5SlqnvGjaLkcsi3g3bHFQXtVKsjXcEuWzI7HLEmB0kwhYR"
    "qYTHm5svAEAbGv3SXkPvBWYT0N9BzgPHMU3Pe9rEMFPAr90ScLr/5J4+k90vv0o3093TL0+bfHLc8nVvrFux9oXnn32kbN+I+7+fDNrS8yzxxh5Y+t1lrxfH"
    "Z2ROHFM54cbwsqIRbeNxSGTkh/sfewOosFRbw3QSzgyomy8SewzEgDyEGLyI6KQtAiY1CtarYKfJvN4GQg9YtjFVQ8kFZnBaAwjhA9pbYYYZyIkoRiAW7jc6"
    "DG/w4c0nT9KXWibytS2LyJbmgfRH+is24wKA4mvABRy070adfW14yb00ZLNkXmZZatssbTVw76AaQ204aYOw06FGIHM4GBKgLs1XA1xxiQGNXoBOMG60M9Ag"
    "uw3dAz0GtFNkb8sD7UpAwOBk+h79Zt6fsx8+Peq5NWueG7RnsnCSXrysN9Bfrv1Gr6ak4qSePZ+Z+cDTCYmMS+dB/6KEq8Cl0SjTFxGENjvEzWH6ZYal5s1t"
    "VobVevVKiIt4g0JczohoL+PYC+ar9Vr3GFKvfsVQepelgv1aT4Kupmpd9bNxqoO7OBZ+lWPH4gdGbizcvN+ct2L4Reyin9Ab9Aw9gGfiHuM+4s49FvhxR2hj"
    "YsKHe1JS6LVTv9Kz+Bk8Ad+P34hklAm8dxVgKqIePqfg4gjHuwjhvAKAk4DZTTCSzN/6bW6QevdYX1slgnGZTyeRECGGpJOeRCgL8tixB3ue4ce27KbPcLEt"
    "KcLJUzd5fjfIurkAH6smxaJQEurliwvWx25G4uZwVJcIHB5emxxsV/QkOsTUNsQeo4SExpIQU4wnOhnYAKQbA5G11SS81niB2TpZ90LMywyGaI+fT/3MERkN"
    "JkRQ6wsATu7zyTNmTJ50//10ztPP4hBAswmHLHy69hUQht8B+L5+5bcxpcNGjx5WOoZb+cCUKTNnTqmeOS9+07y9nxzcN29TfNu9i787f/67xXvxkJLy8pKS"
    "keUM9xNhbEbAfbAf95Jrs4qW4aX8ZqDFzeaVjlpvmFcKCXKiNiEGDff1zc0X/AOpb2XnTD8dZoL50wbMn1Z8t4nBrX2HgR4p3Thw835L9xXDLtLLOAtLOBr7"
    "6LN094T9eN7YSiCKykoPtiUAvlNTse6bf+M29AFaS5+nJRHc1ccee/Txxx997DHo8UXodn++XPPnwnxGbiPaxm8UBczxKAjcOeBXJkoDmo6li3gCfZllvpzO"
    "pRtAkUEtC0C/slqYn+n1BcmgX5mS3aYSXnM1g1StKk1rgq8JusmvbQMV3gCNy2oNaF3eyGpllkBn4TT/KVBlhM8sMLNEIO+J26FGxEvM6NE0ZSMYHQpnx+lY"
    "ON3cidQ3UYEjR+h2uqMJH23ER1n/TuFY4TQ5HRilAb3B7RDf4GUB80jWjBmoqKFRMwLsWjolcKyeJkpOX/n257/2RRTAFhL49/B2SQRASayK230JSsesM1oN"
    "5CA50kRTGmlKE8gu0PHAZxFA+27kQfm+WHeIwPGiy4SeCze/YFqqXxNUE74wUhQUHOJCCucwRSAuHLfR/PQGJv8DCgAQwkTFz6DcmMXl0Vy/e3RUKqN9EwYz"
    "WQAQcwfpy3kTfVnp5UX37amc9VnZNYz6j/B1b+vHJL6RMnDe6OwOpe17DuiWh7Pbxn364ehXSrK69Ek84Pf6n6IrpWphNfBsPzTZl603kQ7JffulmYJdSijZ"
    "aUpLVna67Mk7Te9nRu+0v99tUf+0Dn1DxGB92xDU1hoeHxLX2xrXNr5D5/7MOABNBhRgpp0+sWqaGsCm3aq/agY5nWoJODXsmIzvYlnMOCIm4Aqkp/k92tiY"
    "aDZmzYZ2OnjGOE6Rj2oTHeu3rjOiARbMFwYWiiK5E4aVTJw0rHgCXhH+RMnmr//5VskT4cfnPJ+dM5Ke3zCjYdhLr08aW4HJkkeaSybNpadqd9Gd8+c/+fQj"
    "j+AB27/HU2b36Ud3069judDZzy96eFZNDR3Wa8Cfn33WVNjrsZY+QZ+/WvFO74cf75wzmn7+3lJ6s2L0uBGFa0eNe2zuXNx7LxjBc+c8/daa0Rcfof+mDQyu"
    "KkJiLMhdCc6oz4fcoiC5RVFQ3bIqAB2wc87NEwxZdhOeqG5F5XniVXm0ReZrRE5VZEljDUUkYHptjSC4rD4QG2EU45fV8s8Bn0/yS+277jBzaH6wmqQWqZXq"
    "PDQPz5PnKTPUZ9VV6oeQjkI6q5qtcpgSoffKbZVIfW++p9BLzleKSQlfJAwVx5MJfKUwTizXz0Cz8cP8TGG2PEN5hn9SeFJ+RlnOLxOWyiuUHfIu5RA6iA9y"
    "h6SP5CPKKfQV/oo7JZ2Uv1GSNEOLeLCWCN+zZcNIOpeLx4e4eDq3ZSNefhib6a/CyaYEzssNZNGXPWCFPAOQk8FziUSFPq8V7TLtE3eF1Ci7gkVwG6zhepMS"
    "HMpLxBGud9jNksNFPCBxUxuYVdgaRvEzE6SsZJ+C2pjbJLUpbMPjMhwwoyxBrSd+KyseHA6/LWUdPmLE8JP/mjFzxsx/cflznqbf0q9aFnB5OBM7K8mSwv79"
    "7qP1LdNHjxk1is7iXNEf1fyzQTi552jVcpAmlaAnSkEOuFCOL0RvVpCDGMDm20LMW5SVpDYkKFGPxIQQM/iLreY8rTcf9Pc5eXtS6MhQDpd5NQ/Zbwz4fWPG"
    "BYwFhNKJl+bShbQv3o5nzr00cdKx6V82Nn45/dikgZkd8Ro8FlfiNR0z6aHe3emNHy7TG917AzUCTMUsDaZO1N5nR/uVGrzfIXMOFQmJ5vbIoRC/hwFypxVy"
    "yVsLXaD+sSXAphjA4/T7niJAi+v8bOOfN35u+R0vw4NxvwcnVFZOeIjWQZrIb22e9tPZ737AUaNmjKU33niT/jF2xigm96Ef/Dnohw4l+2z8fnEftx/VyPtV"
    "LCiATUT0Ghrr61txl7zDbCg0TDUA6bdqKZb28KaW+7lxLcu59TdPg8l2hv4EeZPfT2NtHII2FJTgs9xuQ8BaA6q/Ac3Y0arXFeqm6u6p/nbldF5r1S1PBTDb"
    "pEn4Pj6vK8TRityQXWG30RsWHupK0aehpKBEMSEc2gJznmnGes1tgxRANMP11pERAF4viLQApvl7Mc3MZqFpMf3idQ3de/CjS7Fl1tw/5lz689czncbFX+GK"
    "q3v21FA+Ab/GUN6rJ731y8+Umsy4DZtG1GAhXNfg3cUXxO2X9/GoRhUBEqCIboNbMwQ6XesE8PDZWazIJJhEk2SSCw3lAPtVBvUv0McLuI4sgtryGQNRy6dc"
    "FnDvLACSv0Wus+b5tnsfHeBYK+Al96kzDe5TZx48HNw5hHwdS/xuM95hFnxCoUC0+vewOpkkgHpu1dBKrR4d6uoL0nFI2i98hGr0gixih6j1/H/UWd8Y8KE0"
    "MmaVG3xAPVrlTEdohMwaOU6P9O/00Gxoag94H4046slH/T0Xp2n+7wKwc8DSIOiAAvYSL8psFDo/5WjeDiht0M6+IofgEM36TiRH6kv6SMNJsVAmVZNxTGKK"
    "46Vy/TzykDRPmqp/gn9S3CQ5Y7lULkfO4/rIg7kSoVgeKZdzlUKVPJV7CATrPPlZoUZ+Sw4q08CNPeA+YT+0E/CHLSnERcNbtmgQP8t5Wjo3X+X6tmy/m6sE"
    "5PTpGLXz2EEQEUHIMDhfaDXxWFUaw9zsD6yifScxqaBHX/rSSIYkS1wG5mRWEE5RFZyhqopXlTiCZACGTlBkwmFBFVN4NQUB6Tf7Ba4fIvW3I5KtWkhu9SNM"
    "mh9RqXAm2aREcHYpQo5Q7GoCl8vlcwO4vlJfdShXIpWo47lqqVpdyi2WFytvcnVSnRrCYx58eQd2EbOxLfaSbJxOBmAf6SUXySVKoXE8HkfGyhOVcuMT8rPK"
    "y3IwaJwgBjvm3UdpAPwJBFQR/pG+RDdeoxvpEuFk8zkS0ZTAd28+Tbw399zNKQqa43NLGWxmPQOMDy8b/AFZELHEpfBSil+CaMEH/6iz7vJ5eW2sEou6dlBF"
    "pHOJHXEvXCAW4RKxUDcOjxfLdbvxDtHo4kKkLlya1BsG75OGcMOkSm6CpNMQj7V5GtbtLVwErqIDW85pPUY8gh6jZm2VA8gisTIQL0r1BYlbrGiLfqW1NlhJ"
    "NGWSRHvCX+JFPh1yOYPMriRXrksAmR4QMiyeSFpjR3AklXUffVT37kcfvYvH41o6HtyK5XQcXs6fos2NV2gz5q80Yh47aQVdSpfRCrwST8ST8Eq/htG0toqC"
    "UIrPod8i6bagGiXIIGHZnMjrZGAhm1/ctOoYLYS0FdkxGzZTvTzwqOe2vtnDzcNunAKOw3nKZmxOTn344alA/D9daWlp4vfRkVUVFZMZLOhJDRYmFIpG+0IM"
    "ji3IvEVaiWqNYUYVG4JciWpmUCKfENaq4DTL1C+RgYnbyXrkdunN7liU5C7SDzJU6ssND+ofBMlnkPQluhJDia04eKJuguEhvQwYEqJuA8zGgtkaLB0BWC4K"
    "p4toJV6OxwFYln79BU6kL9DzdR/t2w5ADcW1eDIDFwD2hWb6UimtE3kA7K+3/HAN6Gmk6ekw9JQvNTSEC3O5HU5HsNvpdHhdDjUIbVHELfoap+oICibmMJeI"
    "eAPIc6dZkRw64vYLKRilMyvAmAzK2pzSXa69f34gOIxxZURocKgrJCQ0NCQsw57h6GHv4SiyFzkKw8faxzrKw023DSYX57Hc9rydQR4Cyoo7O2vChFlr6Tyu"
    "L47FQYsWD5jrO04rd2ROG0Fyh42rLKYL6PUW0MaffPXSvkTrvAW0GE+fOhD4bQlo00TAWix6w9cWeXlbsEXVhUfwdvwxb/84eIuF3+JdaamNC1d1EaESCnUZ"
    "bZKrTZz528b6hkY2iZYViJeB/XTRfPG22ZfsGzw1Hme5s8KzIrIiC8ILIgoii9Uyd2n4iIgRkcM8E8Oq3dXh1RHjI6sjp3hm6GboZxjmRMyJnONZpntZ/0r4"
    "ioiVkSs8G3Qb9BsMm9ybwjdFbIrc5IkrY4ZQ6xxFRGtcLjrWojkmAJ8k7A9NpPL8odk/jX/28ZKZ6//8Bz1NTzxP/7VoEdbNeeTJ4U8v/f4ojsTG2ZgXNtD6"
    "zI59Czt1C/akHt7zx78z0nGPvv0G9+/ZN9yT/I+tZ3/1ApTAixAmal5Ems8o+kV7R7BjOgrg3PapU0EBGjUFKGhKVYvNXmMTtFt9yh2lrQrl1ELnUTOzZ272"
    "57cyeQfw/xhqtkDNTotOBmdX2G+sVVCNVXaoWUzjWW/LkNRrTMwn7/AFTQ1aFeS3lvzum8UT4AXQLbOeeXYWaNePwI/6gH4EImvBrlWrdpF5zQvox/QLnIE7"
    "+0ek+UUieswXS1gsmHNjTmAF4kQkYje84GVCV2C+OBY0J3z7IgQOc8D9AaH793oG+9ohzsxFcnUcD2KHOHEwCeadQoQcKfdCvXA+yed7CAXiUFxMFsmWVkWB"
    "PSp+DD+HF+LHWr6m6aAet/L9NSsEdUZIXsI0JK7yFYhu0JACdBk0pJqhU6HvSgb0XJfBEU7NUFRCOM5NOD28DqPQe1UwIkSmOGW9Drw5/7p6nYQMDHfKYIa/"
    "4X3qdOygv2PGHG5VqKl/r0//btyHiWqHkdsEs2BWvWokpGxQrtlCrpCmJkPyaWkEN0IYpe7k3lXrIIUInAoqXVEEnah3cMHEybsEu2xTQnQh+lgujsTycQI4"
    "hvokYwZYBKl8qpAsJkvJcqrSAcafa+xNevL5Qg+lQMe8vGHcMDKEHyIMFAdKA+VhyhBdmb4aVeNqbgoZz4+XxsrjlUnqFN0EfbX+QfKg/JDygO4h/dPSE/Iz"
    "+ve53WQHv1N4V96n79OKFw01cOiMp4E6Rng6ZA5Poatpd/Cyr9HugKmP+c4sg2asvvkCw1gskA+n2Y2/+nrwbkZEbsACc7x1SKe4ZQWxQlVAuctuSRKBBtlO"
    "C6BC5AVPG/GqdIDH2pmkw5Kgb2U0E8OT5Q631X9bf9v2CWDqLvf7HoTdQVSxTExEVJASQcxKEolRIpVOJE0ZSQqVRWS+8iGpUywKJ4LNqaihnI23yaFqAgLf"
    "mI8WvXICYDWdT5ez1ULDWDRRrDbs4t7j35N3qyEAND/I/P9IMyfSarqObqBVcGbEL4Il0hO/xDW1iJhSjmviTtMIfA4sbbZP+Kymc5b64u7lSMLJSGa0LGsc"
    "KXISny04ULaktFKwgQHFpAFFCogg6/8Zj3qBtJI5H1fIlQO/quCIguwPIV7clqTjbJKsDlCrVUZYJGAIW2z4dTDkBuMNLZ9qVnAjZ2te3bKQ0+by2NzFNM1+"
    "AxuAME6VAe+cVwaZSfYLYL+CghVVECURokkEUQLYu+3p3rvmwBchEJ1sJyGyl8TLGSRLztX1JPnyAF0RGamr1pn8QXCLJx17pvOXm8+Sjk1XiKcZzMcfmzPp"
    "mR8J2+iuzRe7RRvAJcJn5uvF9Vw9Wgd+KLEgM1tOczhVm50MhCbZbGcdV0UvY1fLEtF2rmn1ub/MIyLM5hEJvjOPKOA0zBlbfjvDmfaJS/7UZvEWanPJNv8a"
    "HmhxPbS8TkYWaBdUxmEt6KA1itnEKmTuRssS7KKXoe3fzgnlrNWjZKNwUZPRwT6V8BjVSAQLIIYP+xsG3Co4Cv5hcpIz/5tW0nG/caBcWk6AvXOCS9T21VM3"
    "jyiLyxq3M9BzScwPbjicjO2edGbG0tP79sF7I/ir3BKxEt7r/z7+BB3kMfiL2sQt4AX5iYypuL2Iv7Uf3uch+TpaMjuWYPbwb+5vD+FCCFfGuodn4ZB6ukis"
    "pE+zPyzAoeJb5/mD/GzQQl70qq+tIiJXhA79w3lUXGU8Zok8HHEobFXUF5ZaPYpykmCDYtB1jiAGW04MC+iDYk21+E1X/4TOpavXr2YFrI6+SbGdIzt7cmP7"
    "RfbzlEWWeaaAefFI5COeqbHPRT7neTXyVc/bkW979kbu9dhTw5MjuoX7IgaFF0aMCS+PeCJ8fsSS8MURa8NXR2wNr4swM2ujddajM/YCmgIB0mhP2j1Tf9za"
    "qdOG3zf2WRbrzd++YMspbMJtTjz5/PRPhkz/YQZOwgZ8o29B934vVMU/1bJgQ2XZobUHd4YNGdC+PbaEuX9hK57BDhgB9KIDi7OjL1Rcoz9mQmvstaYvQtcF"
    "H3ORPKsvWK8YQsyaaQmGgOZQavNtV5O3DwgvD2fhqrvmL4g2mwVWAXQ4ltE1QdNnzZo+ffbs2QXbZx7FKr1+dOb2AroCV17euHr1xjdXrXqTOzm6jL5PWyC9"
    "XzZ6LXQHMMpwlQ64cqFMXwg6jBt442FDg7rGwq9xAopCpDwDsuXcG0m7dtX8O3RrZOg8FkW7Y7Fp8ZS7Ymp8eu8lA5a98caywS/7Br89lB6nm8BDTCp+i+9M"
    "v01NfufVV99JTaGnIyJwJrZDymTL7VApmwOCzpn9sHKuQceMljXCMbnW+AVeR2w8MnC+kDxdDoMVoxYmXi5cu9BovnAHVpp/p+GT9SUt1UHuBt4GtoigYOvM"
    "o/Q6Vo/O2LaWwe7+WbPIHq74z8a1Y0pxb0wg9S5r/pxBj2U/XQsqz9ZWh6JuPg+y/xMrh+UGYZUefx28yvqFvjYs1M7JdgPqzhlMOWFa/+rvmmpjkLvK4o/u"
    "XDfrpN3jn6q6A7RIJPgpT1CbPzCsfG7az3PngU15jL6D++A2WMad6eIHy8c/aubSKh95pFt32picgtOxE1txNv1oSeXcmVMC+pnUAAyD0H2+MLOA9fIaEa9C"
    "64ziNpULkpCkCAZDD5PO5p/+b7VvdUy5dGps7lRf7w/tXkhlk02p2mI5nzBfmi9z0Gvonxv7rd4oSxqbUCA1n/TthFPpl3TF1q2HvxJtVzK797+FmleTcgwi"
    "5x0Nr7SnYORnAVbjUB9fTJiJIPthR4NrldUN7KB8YdgWtcb6DTpGYvTIYPTZI/PEnPhWicD6csGPZfr7VeaYAKrblrcNRHG1iT5tWsPjn+trnYwmd01rkg2A"
    "8iP0GtYfmbm1AEjgLbpnQv2YEduH161vrJ7z0PSpc+bsG12KuzXdxF1Lx2xottDf6PlID3ZmpK9YT8T1y1asWr902XqA72bQg1aArxOl+4INPMLqaesx+xfm"
    "dUbMGVAvi8FgMrPggJ+TOzVCv5lMS95e7prv8pNnuqVDTKyfczRIMoZ2CFZaazDb89tPnc9Y974dUz76nNvUUlSNly+ZEhIV+/byllOirWXj6LKr2j4KxLFe"
    "sFm5ePBczqBt/DpOwNAh8z1zjz6lUClXpirzFf6Ov7IZV7I26Aq+/OZq0Ua/RdytPbSnVqMO/PzOPheLCK4SjFCv8I1+nVmQRQM26JHZrFXu15CalGKr5Vgr"
    "lnLLVMt8i78VmxhYRhFo7Z9H3u1S2TfQ4vZzP18pfUpE0GwAnrOgXRU957NpUcFtaF1rWNCAzPeGBS+wsGC5i7jAknaJOVJv0lsaRsrEYmmkFhicRx7gHxBn"
    "S0+TJ/inhIXSKrJUWCa+Iu0iIQ7OIWTL3bleQoFcxJXJ48AuGis8yE3lHhDmyE9xTwsL5Re5l4VXZPu9AULoP16JV7ec4frT/rQPXSHamt/Fr4AwXYtP0ET/"
    "GALYCH8freNYt2+vXALQCOXCVGG+EECABnzR9mcjG/0mhKTtIFe8aIIvPtRuVXgJRYpSsOl05LEo8kX4tjBgWZtVLxvEfJvBmh8RanCbY/yxWeBaN+Pa5k7M"
    "3ggseu3U6QJb65mqLXllM5w+U0Rscmxh7NTY+bGLY9+JlcqwRm92jfBalZ3H4peQlsDKDpDgu7t/MPXAF7QW4579K6s5WusbOG4qXI7Pe2vcjK1kw/iqq+db"
    "irh8Q1jIg5M2rmr5hsvfPenNV1tO8eXrR5ZPbcWtFUb3V17Z9ve8cuF/zyv2/w2vvPJCK69ALxirBGR3LPSCxfISfUHiGitao/+CxfLyTH1Jnj3nL7G8HZlB"
    "ua5ezAu/e2XE3WE87sCDc+c+OHPOnJlAID3AGT9Lv6O7cC8y+601a95iGSP6GW2E9BnuiG2QOrKebKZFwgjoCdNvOT73Hf32hbEWf0e2uUG3+TQtd5c1YL5w"
    "4a8qznsbFAE7IOiujnJWBpO7TIH1bBEuqLm1LdtFdf1dhgDJZLZBQMOVQt+YjNb5+xawU4IBXa5tod+Zat2aleIDe+Uu7dvat7tMlbthFnSXFmby2cPtBlV7"
    "P/Rl1m0V7JfHteTBVm3bknBbCfcCUfzn9QAlkUaAnAVsFYfFCM4lIvt1Lxm/ULZJqmhAstnKmCKIMYWsLWfTJCBb7VUfmA7/KxE5SWNSWdKzSxm0emyba20b"
    "R5Ic9ndfb2nmy3dOGUsE1u5EsJFGQ7ux6Fufz6DnjLqM8IhwQZRkReDVjIiIcK8/qqbZT7bD9obgVRZ+lfeLO5G1QaEDjTapsE2/OG3xceOFe2NrvzOLyvp3"
    "a43ZCmMdiyCOUBRFVXQ6vc6gmISoEH2IIcQYbGont1faq+117fXtDfGRWXKOkqPm6LL12YY+SoFaoCvQ52tx1t3ybmW3ulu3W7/b4DWKRskoGxWjatBlGnLj"
    "R8YrLLZwV+iNd/x1SZw/9MbWDvDO6V+NrBzTZ1QuDtpHb9Cm6p/nTjo3Y8LE3lW5v+y/1jzmG7Dvfk1OTktPaK9Tola/tW17VBQ2d+iQnZWcZJDD176+dXM4"
    "g2so4HO98BpYKVW+EKMgm8gaC94mr0GqrFM4BVjAbDUOtt01CaWFBvrUWTVrxahZK/V3rJX6RrZvQpuV8gXnotwgtlGRmMwmSyFXSArt5Vw58Q+UKUCbIwdO"
    "wN5nRoyFS8PT6KIupTvpkYZ3t24VXqMf3ULU2z/zFnq3AZ/GCHeBHq8GKSLy5dq8cygYMFh/2nbMWWvG26wih4JMBksvkGnmED9v+IXxhdQ7Ei10PrOYg4D6"
    "bCye7fQD97atGrMaj+eMFkcvkGlMQdz3XtVHh/B2bvPU4fTn9k89GBoVs3k5F39z9VpNqmEEBrPggv6I6MRf43zknjjf2XvifKv+z+J8c9hOT7MWR2AxhCKu"
    "kpvPLeZWc3WBtB/SMUjfa+lXSC4BgeYjKvBCEA4jIXwMisYJJJ7PQB1wFsnik+WeqCcGjc2Xyw+JT+GnyVPC0+IytAwvJ8v5pcIKcSPZgXeR6DtxwwhQvU7s"
    "wONoL/ogX97cRMSbq9no80FvumH0evzoX+KGHfxxww4sbtiBxQ07/Ne44dm/jRuyUNT/HyHDS3Y1Uk3n0oVktZcWHBypTlbnqRr4BEgqgFA4rh5TAYDCL6rT"
    "wdnAw7EKZtEM1VgVm+rQxeBoLkGIF9vKCUq0zqtPMqajdNyByxGyxWwpU+6ozzX24vxhwl5yvr6EFPFF8nBlsK5EP9JYyZXzo4VysVwqlyvUct1Mbio/XZgq"
    "TpWmyjPUqTpAgfi4/IzypG6hfpHxJfkV/WLjBu5NsoF/U3hdflPZoNukB4SIO+Rd+k9wPfmC/1w8yZ0iX/PfCBflH5VLup/0wzVkhWL2D3t02JOPS/fsxQmQ"
    "S+kpOmvvHjoLENdM+Baea765mnDNNEC9KuBPh2f5ev63yOHd0cU7UcTWMCKPz6qSdoYFCevuDSNa2cF2x7Opb/gfscT/AxR+AyJEMZMIJZIkKWmkk9KN9FUG"
    "klJlNJmsTCcPKwvIfFKjLFJeRovJYvKyuFJZpawm7yh1hKUPFZb2k/3kqHJUOUaOkbPKWeV78j35RflF+QP9Sv4QbympQJi8XiZqEBfGh8lBaoQBkM4nyNEq"
    "IJrPkTuoyYbuXB++j9xdrTY8ieZzi/hnxEXyfPVltJRbwS8XV8jL1DfEOu5D/kOZ0dVR/qi8X/0aHePO8v8Uz8rH1Mvoe+4X/gfxF/l79U90Xcz2hzNDNRsX"
    "sIY/pZPx7Is/4NlQbqRPNP9Jn+A6c1F0O+7bcrblAB5NX2N85wJPzgp4M+EMXzeTG5mAy/QGYmRrzf8qhEzwFrCbyWtUObOA1FXyNwRtM5uMOkVmEgmkvLkV"
    "aXfhy7/UwJnVOi+ibdD5bxgDZSlrqFp/R2CxkOdYbgb3JIislzShtf0uodUQEFrBPFaIIACFSYLswHbBLtqlaCFajJYYj3UkGWKGlGXMMvVAPXABKeB7CD3E"
    "cdxY8UnuSeFJ8WnD08aXuWXgXCw3LDdu5DaRTfybxjdN7+E9ZCdfp9SpH+p2GXYZP+MOGQ4ZPzd9xV3ksm4LNiP2+0e52AUSLhFUTCWN77X3laNThw9yAl+0"
    "yNyNmxkfLL2S3SfCH3vlewLUFfSML0QLu2oBWC/oy21kDYu98vie2Ovh1P8ae+1ewhVJE7hKaRb3gPS4tESSgchlMwbYEfBaBLMuhsTLSToWlC2QR+qel1+T"
    "3yV7ZSBiGQhYPk8aZZc2kNYQ7UxyvGUr17/ZwfVvOcSXN7WsuIWauEoEnEq38lvBL4pGI3wpLpNdJ3qVELPdrRMiPQQp9bpzqB5/b68PWud1u/SKKkQ7gjgb"
    "inRZVJPgNTd0OgwaPpVZS8xmsvq36bB1RWw2Msu/plMLCAh20KCdcevqfTjLyAkEK7TZVDdbDMlvPfXNZ5Of79z5+cmffXOqR82QYVOqS4bUVJ2rO7B/2cyz"
    "M5YdOfDOuaHPb3j1eVfo8ys3LBoKI+CpG18W3WxPyg4tBsrx5obGQKCV7V+6fF5032B/X+zu0Zb7UiO8oQ69SQ7V2V0mXogkKLTeBaON+t5Ub1nnDXOFyHYT"
    "jrLyKCTCDgayjteGm9rc6bDfPNSGd894/Qs7tTEnC4FBZrbHt0ftYIO8M+oE6FDP54YMq64eNuS5nnePvGroog0rnw91Pf/qhueHnnvnwJFlM87OXLb/QB1b"
    "q4u3CqfJQHAso3xAE6F6FMS/Eap/IygcmcL9W3caGr9tNO/XwI7tzHSJjWGJuZHpzLB2OliCDgqnJ24rn7TIKEumV0YUbx49aStcmSR2VfQmGXitsEe2SIjY"
    "ud+g26d92N+hiKALuacCK6Lb+CyctvNW2qYSTua1vbffBvbemq9pm28tQZ4gCzPscEQa5tKYiwo1dMZr6YiWj/lpuIKy9RNb6Kf8M0It2EtRaKivfbDNIpoN"
    "SCcdlht0lsPmBsMaW4RujSf8C1utI9qmkyLteskshTsRyQuNNjc0N3QCUvQHqP2rGzqxdedaPPT2ijOs7a1zMms6AYN3zaJ7CYxMopGlA/Ja0oLCMbevf79+"
    "/fGhgkVdTSUvZw16MVtdS5vAFQKfeC3utYQMa7dkctVLbUkW/TY5tWUCTk2ip8Mj6QUcGQd2OHcNg0UdQc8RN5PHc0EyXBZ+BXva5/M4gJfZknkriFp+s2ul"
    "Wb/ZJhuRQdFJIaYguyWMLbZmRrO2Po+Nhvm7qdoIoPN+H8CNtckSi7avJD0t3ZzBwrmne77U74FpeCYANuTmsvMffURxUOl7wm76r9iYuY9t+oXuZs4c7vnL"
    "Jmy6Ecp83QLUmT/KH9R2KtT4gm1WPViGpnAUxvEeJdRO3B4cpIsmXVXsAt4JRh4cgtoiO1zpcLAvxpQcZgtyh9r5YCuXrIbrrTqFYF5Esda5tjnBjySiueoc"
    "Mdn8bWNjanMjs7edt+WB078ApSHwSKNVTX74t9wlYynWvy8yMzbT6XcFM52Sf8+vU4rVrPHMu2LGeOvR5UfDwsLDjy8/mjy5c8bkrKO1R91h7vCjK462n5ib"
    "PXnD8PnzSofPfwTr4U7KpNzcye2PrDga7g4Ng+vMKRm5E5KOLv8SrnfMKy2dN6+07BGmSVncSziJgtF2X57ZbbFamDq1ssJs0hv0RrfBoPeaDDoe/eEUbcof"
    "Vp3ZUMMpesFE7FZkmQKukwOHGKaoQpVEXNpC90YWm2vURKUlEMRt6NTciT2yWP/b2jHQ0qjM104wqmabMdQcbUwwZxizzT2Nvc2qGTyoSEjJJp9pPqTFpjpI"
    "bB2VPwic7kmPhUNgKtnukeweoT/Noo/RbPxJCp2Eo+m7eBE8i8SLaR320okp+FO8mpbj1R/lFe3nQmkaPtJycX9RHvA9T9fiy8Ch/p0GeozAZZFB5IqcrI2O"
    "sV1DvfkTTfAG+YXv+fNCbYvKXW9G7MjoznirM7kBHJGGctEkX8cQnxOl8NkddBZvAh+K+dDwH5z8DykrnT5dZ09CiDezQ7ZHsnRGUml7T6mt83BkbJ85PCTO"
    "xzZRQ2uNDSzCGaCfrNb91PXMcT9oPghiOes279sDLrTTEdg/rh3ZJE16wJGOjfHvNb+9KzcgL/z7y2eOeS2rT989IYZ/rJo2s1+f304Oea9y+o6srv23Rwcd"
    "Wl09rU/Xi58P3k5XdO82e0fXns8KO87HxqYkdRugE0renjtzVXL8tN4vvOF2/xyfkBrXs8AoD9326PgVaWnVfRavdbc8EdY3tdvoPOeADt0mMigdFHJIjpii"
    "wbqUrXz5N49+lcG0w1a2raO54fafIkB3eUSaaR2kTRbKyKf9oW8WbAlMFurZZKGsTRbK7Ll2PyjNHuWFfPDKFbzwyhUx5fr169pfAETiReEIcEEK6o3yfXFG"
    "i4qcvEH9xYL5X5xXQi6l/hxzyXKli1Rpa1dsQGM6jo0sto3vXsDYuhmInO1KS2q8Sq82AyJo/V+RoE1I2e/a9RAL6skPbf+8i38HRHscm3pnzfXdWx+EhKzq"
    "rGnzHrnfN71918e6nKD0RI/5V2cdG8p+Rcdnzf5SOys+OqsWS1VVkydXVdE/a2vpn/5zLPGVX3uj5t8//ZHoqJMO508fffyj/X344OjDs44OLSoaAmezHj46"
    "tLhoxRT4smlFLb1ZVTUFzrFQuwKLcA64eQ3PJD8CLRNkRPFolc8cHRtpUHl3VKjVrJpCeW4nlrciPrSrEUvIjEE3aquSBWRHUZigSLiyY97njF3ZFkUFY5OB"
    "D3WHEcky3RQlTQ9uC7Cs19aXZt2mbNCoF8w/X71w/ctWsr+zntrnzuVzhRwxR8qRcw25xhxnTnCOKzckNzQ3LMdtZBah555Z1ajWWVUwxgKBZs1CcNSRxOYT"
    "+MQT4/OyS+7H+t8znxvxwvp//OuZkiFDNwwofbPP9//kOn/G1XfokpZ9/1DHYOqb1zf/yRk1j9s65kRFbQ8Lewco+DX0DD+RjwV9bkDp2xROx3+Ag9hf0MdW"
    "n8nI6QUFqdIsPUGzBCMQdKcGLSbuH6R/WSm2G7TtRv6CW0hPg4AKIofptyC2gvjY386c+Q1P242nB060fVU4AuyjGm0lsMq/wSGRWMH0Njf4jcJ6bSVwlIVt"
    "grpy80dS0/IiXvB/uxOav80dThSJOqC+aLSvY2LbhNiQq8nBVz1X0KX0n/WXUhOudI1t245EJycGh/LhroRoqyc8xTUuLbwyeoy1OGesWJw2plc/P79oU3mW"
    "2+oxEP1h3MP2TFr9mwD/lj9IlP3uvw4BQi0CR8W295s1+L8wD4/+hlG2RkX1H9AvoW7LhPL4Xu7qi5Nist36kzjlv/CPkPZ33EJPHU3v0CH12QdnFU21OAqz"
    "z5zs35WuJN1x5n9lI4D+QaEYpB2bn+nxHofuwB6MeHRnkd9etsLBv9LhjlAz/t0KCEbpB7kHWp4Vtf/OAW0lFaSvQJEO7Ga2x+1S8GV0SR+uFFtLSHFouLY/"
    "rnWb3F/+4kZAV7QyCofyK8b0zq8Y2yvv4eSklJTE5Dndaz48IJRW5OePHtMrv2JtWlLyQ927zUpMTvuwpuaAtkPv9q5/E2rvCxZ+l8gb6HcF698wGrjJPLLq"
    "5cmqaNZ0aOvMYAOb6m28528AMP19198BaLmu7ePj6WuN9DU8uhGP/l/EvQl8k8XWMD7zrEmapNm7N0nTNi21NN0p0BIqlK3QIqXsULay75QdCiKiQAVZy6JQ"
    "8CoXkQsFQZGlKsoVCi4XFEQQBVwRvYqK0Ez/M/M8WVrKve/7/b/f7xPTJJN5Zs6cOXPOmTPnnHnwwx2SD4DZxmpprPkQtwFIkeYk0DzYEMSHasEb0FbLaIOO"
    "whgs0aPdwYZtYVLQ+TNmSGPOSfoNr4/w3dsNp7zpNmTt5ANi/+Y/wDtVDE6mPzJPYhwEVXAbnO4ZBnNyM7q1y3uupN+uHi8e6jKa7bR7M1RlFiek5SWnHI2I"
    "WDKl69xSMvcDmSrWQCPH+7mDbI5IpUYAZqNK8waMqRWskccwoEboAAIG1ujY5o0hfyZe9wxrsioTMcCnLgQGkN+9TYDGQue8T/I/JOibBpH7QGeKB5e//0Hv"
    "9Z3yF7cfNnbC9O4lIwb2Ks6YX9BxU79XDgzkygyTey9ZEmLZFxvnbufOfTYlPTk5POJlvWHquM5lZIc5ibvD7qS+PNlHmP+VL88hMzQz5HTGDh3MchiBVp8i"
    "Tju4zj5Uwu/Euy0byHfbDcFqJctDY5iVFa5EWqpV8CC4Zg9TagxBVmLdplFgWDOixhmSVeY25SauQ4tjrDGSedvvtxoohCWt2qnfB8eNKh8zCo61Ow12Y+aQ"
    "5AHTHCnLB3QfG41KBLWnYua0aTOZlR5jlzYq9f0QS48+RUUpLmTAcC5pbMeNwvqyBsS7DZwCVAmMFvBBIhzKikMJiyeq2ilJPUu7e6qeJGWSkihRv2FmMKM4"
    "cfxE/TXI8Rf/KhfEv/5ie4VdqT3xHck8wQhMDvusxJ0B5888QTiEL/UE+yyNrYUCmsKcBQAYQaZbrSL0ZFQCHas0YSlQLyVQuFBP7AOEteC5MNG5MOF/0lzY"
    "vfSSAr304mQGts2eX+kqz4BpfextOyYl541PGTZIo6nWBbdOCH+CXPwC5tOV9yVQgexDDMeK4AS04S0ySbPMASWmXzW/JUixTHiaBctILombp2iA9F2qw9IN"
    "gDFdL2Zmp+vTzfaqD7+69XW9p5LNYZQZO1I9A1/Ao68gAcQ06oH4+ud0VAEtVAA1VigsGCcC5LCSwbi1YFuk2qjUhFWwxgplJMW8V7Levkt5XEDmIDZQKyDH"
    "k/kX//zj00///PN9NrvhA7itZNCgkj6DBvG/XDtx4osvTpy41tDzn+zHi2bOXLBg5sxFhL+9jSV9lU/Sq3kVGyjpeQVUi3AuCxRzVSImg/Z4p37b0FTSK4mA"
    "T2boX8jsgD8hIxb1V5Ad/ojMWNh/wTlR1VG0mgh67wfQ2AhGNd4Qd/O/6JzMSG6eZxR+b89uBEAngLnfe3+/RX+Xyp1gOvcZruf9fewjn5+hJSOrQpM5K157"
    "JKa5p7uVHNMMaEAzWBW90qauMX5uOxgjhTVbaEhzsJKxxOB974UL0oGXL68F3pL8pLtLtvI0sNkbxOz3zYqJ9QY7k4wi8Fs4ruMkd5uMstLex0fPPjv4bqMU"
    "2CwFqTPlqb0XjWqbPjiloLhTPnq/VcLpEyO39m+bW5j8LhyFx0b9zMUJhngQg0ckMhU8gBUtlM9oqVwvMrP4UFgBhAPBKl37VN/vM3y/z8S/zwe6Q0K8mRWT"
    "3LzL3CGeGZLaQkvTeQNuyXZI0GtJTfMa7Xb9VG2l3q0t0tu0KXqd1qpXDSF7HenJScAAooEdznf3YaPkIwV7lNWOl5iNfOajyNGDKFijBFGwR9nsoijE2UVg"
    "YfdZI7/WWFZbeWg32kCYzioaeU4lsAwM66uDxr4qKMRgzQKvtwt35IhzvfeNnD28/82nd0gKhpz/UWyxzD5iKPuIwf8k9uGuw+q9BYSk2FPsbe1T7JVsJVdp"
    "rbQdVh7WHzUeMe0377fsDzkSejTsaPjJiJORJ6OORp+0n7RHCFAphMAwweqwKW0qW1BKcIouRW8z2kwpoSlhKeG26Bhrks3m6Ax6iH3BQLFMWaYqC5oSPEU3"
    "RV9mLDNNCZ0SNiW8LLrcOs5W5pgJKti53DxxvnWmbRlYIS6zrrBtAFtEYvreH7RffVJ7Mvik7qR+v3G/6WToybCT4Uei9kcftB6zdZLOHlgStezdCWNqjQuI"
    "V8e/cQrGihYOlcKZrSGWV2bN3G1Bs3tmZfXslZnVszvcXM+/cb8rDW5+I6ZHUsXu3RUphfOzepIaPR9sJ7HO9BYqRZjk3wtq3NkwijOCKI4zGvAHfZSRM8YB"
    "gVPUqXT7oFCnOsFVqeugQWvQYx2RNwaJlmCGV2qMKRewEkDyr0hHSKeIUxdNFBZgVOGbzJwcfNAC93eHsXj2zDCMi4f94NPgaSxiD8LX9a8b1AQrehgQCKon"
    "SJrfCOBctJB/3jODKfdsIQGGyLAOVXEXPS8yIyDwB+fCoWgnXh/laAqJkMbrI5asQDAHzgCEG9EoRrpu4qUVyx2iK7N5+YxHlM9qqZysP1IOlG7eHew24iVK"
    "+rKQKFVapxWtU8GOwnVEN+vmoFSDKM61ATVmPFSDxTV+D6gxi12AawQdUtgghqfbyLa0Vkdc60hArem0VtghGCQAManHfl3v/m+RM0AgYKW+zYBUQhV2zAcK"
    "aVymFWxwW6Phm5EsqNNU8XXhaiFcyzFAmWxqHcUBS4TmKZvk8Ya3UNKp+Z0/7nza/k6ay90f2IvtZXY2BaYwKWwKlxKZEpUSnWItgkVMEVvEFUUWRRVFF1mH"
    "wWHMMHYYNyxyWNSw6GHW7XA7s53dzm2P3B61PXq79SQ8yZxkT3JkqZ6MPmmVYqFIVp+WA8PJD0zxjz8+S8PD/4AbYF9YOGfsmDFj59Lw8An79nG16CRqQIcf"
    "DhJnJkFOwj7/hzgJYy2Fzu1MPpPOLY17pNh0yVy9V4vlMx5RPqtJ+SSpnHLzMXhWdIeC02PMhJu7Y4rSJW7epAXKzctxzdhDwdERpGbYjoh/RC+OWB09NaIy"
    "ujhiWLQtIiUaRARHqzGRYGYNEvlD3BU8wSnuSJUC44eBQMGzQUpysi/yHAsVDFDQ7Gf1afRQUfrgUjKiEjqVMFsJ+UOoF6zdjXqhXrthLf0Da7l0/L14N9xP"
    "/9CfYS2myeTGw8JGwYoVLyNIAt+586Ks4Zqkx4wqJeBYW7gm0cS2io8OZ/fFa/aFb4uvfizpsVamEJ0t2kGrCIkhuijBKiQ7snXJIUmPUdezOikvZUigtJCc"
    "0XR1ujo5TWGIZKTJcbmnguQQEKbSJbcyO6Pi7SnJOebsqCx7TmKH5C5RA8ylkSX2AQkDEsebR4eNiRxtHx83PiEsNDQk1hmVmJgV1Saxh6kgqrOtW+JA01Bz"
    "n8jSqFJbib00ZlDCeOVo43jTRPPwyHLbSPuEhDnKzcpq1R5lNCFIoqoaZGcgGkNvCSHcW8qgINnPJfdb0ckMzlja58A7wbqe6U8+sf8drRb90L07idnccq/8"
    "9LQPehaSwNfNjeVnpsEZee0g92OnitR1bXNQw233tNboh1H3N5Egzh49T884PbJxC4mDLSo6O41QLYmpo7SSJVOnU+JIzcpntFROdQ431TksvKRzNP99Ov3d"
    "dkgZaoZEk9hh/kfoGvP20KnmytAy85RQrIOEqgjVSjE99Mm2EvfizuEnNW7lVOUU5TBlsJIbQjmNN2pXjWX2Kneodh/Q7OPZKmgOVgvAkKzUYB7DsBbq7OcP"
    "3L1JVGrvhk5NjK5a2fIqHZIfBxYqVSz4nyxVHgMhkPhHYArlXNDFuFgXVwyp8xO3A+5gdrA7uP1wP7Of3c+Zhshe8vp0KSqY9XIaJpembvWFBdOQYMggxF9E"
    "DZ4ff/AwR9GQSSNHU6sKiWwYK5jwuh3vzmidEKMRea1dAFxSyPbQiO2mpO3sLlN1SkyIPZRNiNNoowXV8LjWCcOFYdEafWu8mUylgd6Yyq/ekVJxhkiDR3d0"
    "6CJxiSO+vhoQAkJT0orSpqZtTxPwDpNmp4qSNFtrC1tv2Vkt2+vutxdX1UMBqjetSR3SeeaEW992XNG9zYysrv2zRxT0L1n5PCwbNJo4Jg+89sX1z7uoenWP"
    "y8mIc/+94vixsNC7EZFdc1I6ZTtTlw+c+WJa3wGTJz04RKQOjXMRyvH851MZ2xEcBS2Vz3xE+Zkm5TlSuV4E50g5UBwK6uCyikmpvhqpvifHBj4pRvierKdP"
    "6t2axfGL04rii9I6xHdIEwgVsqSuAnDz8Q5KD/JAvTu/TV6WzhoNxE+ywCWrsz7+gkOzPevD5FaG+ryz7djt1s9CI8xnXK2qO4g6lQCSQ21ZOlU80ERn6zQ2"
    "lcaQ3q4DSX1ArarU9J6TYwhINXvqZkN7PK2nvkHt78oJVSUfTHevPEOesYO7p6Gnscg91DDUOMw92TDZOMVd6a4yVBlfMLxgXON+zfCa8bjhuNGSluvKy891"
    "5z2RW5w3Ircsb2nu4ry1uWvyXsrdkVebuz+PhvHIMRN+u7Pk3hxC09PpA8MsYmKdD0X5CKtnl41ZrPN8JYX5eIbO/nL4xstdetbPg0qY23BUu7WKxGE0LjqI"
    "/uw6+suV73ztDwBi9pCYi1o5/IfpHhnVs6hnEXoH/eGLz5gwasKo93bLEUF01tAUEnODZ62TpJuBN7yzyasofRTI9HS5xfKZjyg/06Q8VSrXE2rB5UQ3mxo5"
    "1SbpZo0Xqbc6ebaO1unYOFuuw7k5WX8j/rZhAXVm0jpYO5sqa2eNJPvZZwE1zjQOxTWaa2cOXGszhUeqNZbW+s/aGfXXFsiNTwngd/eAeGeCMy42LiHBGeOI"
    "sdqsdpvNGmO3sdbMhOCEyCgmOjM4OCEuwRkfh0utCkc0G+xgayKUNebqCMeuxGBnPGtQ2+wONjQhLsbKRQvqfIOQH0oDTC7QQH6DLxcriTghGzQqbr2qvZT7"
    "MiRN1Gk/wDs0+aX9gCr63hQpx0EiNR4ngkTZeOzOKrfDlFbZ1qyYDq2KWk3hpvBThCniFMUUy5QQaS+FN258pVApVioqLZUhlaGVYZXhxLcGBpxiETdqrPtJ"
    "rucZVNo6eWec0x4SF8Kz1dkTMyoqn5xesUCzq2K8zxM9GSpa94o9gVbGwfRjsGwKnONA7zHfRkQsm7t+96s1yYPh+mdQ43qvf/q3UKnRXpm9ZPiZmdOXlMnz"
    "zxsoXyqi9HUO/OqjLyed9WKZTj9rsXxmS+WESsBJcj3dgUi1JIGl33N8v5ObMgj/U6bGsD7+h2uk+mqM9daIjiA1MHe7DEr5K9w+epYZBFzHAAdDMKtjYIhb"
    "D1SvCIqX1cp5PJyvmMcBogcSyzfNu9twgaZ6lbdavN1sZ96G6egceaFQYv6GK9FZrj86u+Q2iZ9s3Mkncm/Lmt8b7jxrVLik9pkSkzS2cKr3aWri2ZrwM/HV"
    "SUmPhUTbHDqs/EmKX5RDlxgiWHX5jkIhP6SdrPnpm6t+kuOwV/cLcF0gmp+7LchUtcPaXqa9Ddb2uoECVQ9zl6hO9q6Jg8ylUSX2vgnjwARzedRo++gES2ZU"
    "28TOUd0T+0YNTRinGh01KUFJOGZglgXZ/PgoTY7tH9UjZfZCUexqLXJVLBBFT7vHO8EuMGb8wR7rJlUV0NiHiYd7rp/KdoqMeLUmsWPEyujoV2uSHo/y3Oz1"
    "z/kk8OGxx14cvaH4zCJCbMnJW4fiOaW+1JQqSiUORKiL7v3C5b1fkxqUniT6a/7kGXCBcp1omx5CH9eRaqX6ao2ltRSHdLYoRqIq6sdI2xkot78N+CI05AjE"
    "du4oGpxBwzSqFWfgNXZXyxEatx+KgojzBXb9LyM0xBMkxKulEA0f1Kk+qMdSqOX4I5qJMvoI+PJ/En9EAr/IeMfKeW7MIBp0c2ssJERGmx2SLJqTrETE371N"
    "CNJtCKkz6xVckMjtC9pmjdinr7YSY6/uLk23r7tAugE2nS3F1sFGUsBlSP5g+qzYdDlsxhmvh3bqF5adxV2ct/CbBX8unAv1G+CT8BjNg/O3S2e4Mk+70Jzh"
    "+w8Mb8vmvrBoSUEXmJndBo1Am8ge4HwdrEdoes8nn+wJmmQE7uB2qOqVH2nqhG2JwFJnTLTW2z6KrHNUJ7YyKa26ZDYsOV4ncfsLp07Vy2ZqDHQO/eDyJhYJ"
    "SJIuudEFxrUS2yk8vnwFOUCZeH360BNDFq147vmdW3a9smvzmIsTp307Ax1Fe19g42JeWVp30mZD3yS2Glo6ZNC9ceUjx2dnoc/i4r69tuFtoo15cwtpsPZu"
    "BW53kNWYzGaHGJJVSTZCUw3kiM4dbK0znrBF7BPwnmGbUG2T94MkpC8I2ENEnT3F3sFOcg35MazLzoIxoiDa453xUEZ2NlvuzzV0rr7+HBx7YHhOKPMexrTn"
    "enDR8AP7hxcF8794Uw6dP09SDp0/j75/sud0jG3P8f3jn3xy/H6C8/WNx/lP8G4mBoA43DTxaEmCmYSBmiH1+jObRMFOHAL1+Aure/GJ3n1Kdr0FUz0h3Puo"
    "ctkTi0p77dmDNmzdurV629Yt72ZmjizPyPwdDoWO+6hXkNk+dczqazNnRFtzYUz3+HiaReVr5QLcYyTunhwpSWOSs6JweMiZEvfmKuCS9rnPrmifKydIObZj"
    "O8meBpew25ichiVvFhUXF71JTjVpqpRtW2Guw7Oc5FYjudBo7CPxRgeY1KXIx8/BQZoLDS8lksTtlGxk90Y70sRtizXNoh19kY6+KEfQLHa4i1sTYWYYTXAn"
    "s0YBSZywb42ZgRmaL9FwYjm0+IyhOtKb21iq5YsfNmbapdTGeknPpeqBZEHN7s929oUPQxfsjV7HOsE99C6cKoUPJ1H1FJpcqegs+h7dQe/DPCl8mA2IlTOB"
    "KJDnDjLr89lCiy5f2S7aT5s68yW9Xh0eXiOoa8AZoTpaIk4MIGY4h7PFDtYuIuunTPLXR5dGLxfAsrZJ8By0VuTFBsMPg+Py5iJHUEpexew8Fze/eRxdI+ib"
    "VliY1hdNmNSxb9+OmEYGoK7cCTx7mCqVj6LFdB+54name86yH6OhO0slcjw6Y8bMaRMnjB+zWSbXL+ESCDBBKkPs08pXX5sx02AkSb0jIgm9ZmaQlbCcu8PO"
    "FcqxmpHlDuJ4chgrcozgS+FAQmuaHMiKdMMu0iQe1LUgHTqcogMu/xWC2tOna8lp7FckN8R+PootFgowdxjnVmOOC7TiEgVcAqQTTmq/8rstUIcsSf3UUvVT"
    "C7Sy+glkhywt7VhLQ6aoWqonfvkk+6AVWKFVtCoUQ4zp0i4pne6P9q8OGtmnz8ig1cK+bdv2CQUF3bsXrNm8GVPyDe4rNkqMoJGUjx+n17aaYRTGeqhbFRwq"
    "LDW0BUvVoU3cHZogIZTCEor/yUgIMPmL3nMADAFc2DMru5C8trwya9Yr5MUjUkCs+9L3V+i9DnwEO1jIwbLrA7cpRK9jTXhRATaSDws1aVRK3nQMRoJIGAF4"
    "GOkO1rxn1UMdUIQsDlMsVlkpPmWLC/FE8OYI1nv9RJuAbqWgWwnDltBYosTjVjJKVq0m3prqYLVOrVcb1Ea1SW0OtgSHBIcGhwWHK6PDQTgkGTOksL2I4Ahd"
    "hD7CEGGMMEWYrRZriDXUGmYND49OMAdBop7JztRR0EExImtpuTCdooZhsjkhJSw2fuWYIbHdEnMtccGxCeTz43xJHMNZ89opnlkfEZ0UrHPn4E+h5PwU0+pF"
    "6jUggjiivIisYjHv4hl+mFgkMqKUuOTCkPohsnXUBdNZByFQuPTyvV1M8rfol31Sig/0DGAabNydxgy5PQCNDtZhdEA0/Z1d99Z+tg/94q0J52CETW68wf6K"
    "+Ukq6O6O0dSrL+hqFGfSIi6FpjnrEy44ah6rTksPUztNGs6qSWmX5hXSp3xCurYyFA65LQnqQ7p0kE6cGDCGMjOys6ivOfX4E6nfJZXa0kcq+cx4fy9L7tET"
    "s9vMnPldvwEDB7Xf025YdpuctIoFs5bkPZ7fcWbPvkO7DBw8ZDB6gH5ZxAwO6+AevqlLV7U69OcImyO21WMx0dfjnO3bJjhNltiGSK1232tT18j5M4RtmO+E"
    "g1J3CO7UIApKDmg1kYb8EK1Go8zn2kWQATXIRhJvDmq8K2E0Gg0j6IJqwphqs3AwQrKbUC/dFJq6NIWkjoMMz+l1Rrug12Fpameys/Q6p92g18XFsvNisJAr"
    "OAXTn1w1g4fl/IxVT8L0U6gAHYU8+gpCpgQCmID5JjrNMPADlI3/5sA2t9GlRuDZC6H/HEfnZCr4bFhhEMgNFU3Kp3P7vOUksxgqF0ZgWYz39HE6zFvJ+UQ2"
    "CUOQAwACjq3wxJiFEdWbaB7QvFxR0JljY1uj9agSneBqkZ5R1ZWPfh59v2IFdDz++JNL12VnhztMRs9yrhY6yIHW7IpbPkgmYkhmcG/CWRiSWxQSbw7gUNDR"
    "rQyxgGS9EJQURhKVNBD9zh1qqQMntDqjVsEq9Eae3acw7tNuU1SHNUsHTG+hIcsrWy94U5eE6Ck3susZVn/m0mcffvqnNxnwn59++NmlM3qmhuk/55sqdHYK"
    "rIHlcDSsmYLOVn0zB13FEMtZ9zCkGV5ckiyr+HsrEHBapRPAavLdm4UV/55E9x9D8TblY5orirj3+zIpE6mmY3h9rCEMeq22wpi5U6fMW7TFcwtdecdzFYJR"
    "nHMLjKAbWGHokEFDUBW6zx0c7LmChDbQkQITmI4w3HP6y1/ufClZphXzaE8RuCfaDbnrxB5gF06kRmLhL9zLorlT/3oXi8ULcIncB7qFO34Maxhvk56GctNI"
    "mlqpdZqqVspER+glnIwkhCQcaIlWuM8wKaDKh0iE3YZpAGVO+dtDtCHjVZgoTsQ7oduyxT8HzvKdaxG7/A/yCcFUehLQDpffoeW/0/LZfCSsIPolOinn7wWB"
    "567sj+gLz+9yGt6TsCPJ6MrV3k/yeh/QGYsBoElezjDgdJsNbypO6N7UVIE3g7ScxaLUWdRsuJSW0590Gfq0Eb3Ri3BJYWGtc7Pats2c9zXyLOHGeUIRjKhZ"
    "u7YGCsmpQwa5ksmUSjmTK8b/cme8fBpL+jeQuJaHctVydbAKMJwFkly1t+ulKyjSaY/HuDjPYClfIbl/C50U/kafMgGXW81YgnQaE2tR6U1m3Rf1xKGhnigf"
    "7iC2Lqgq2KgBpjp9Ct7+1qfdpdffYfLk8yAlThmFzAG4Ax33XB3bluv8L3S1IRJdhQ529SDP4kOdzzLPwPAHvTzbYEd0khnlXel0FPF0FNFYl3sNw2ME69xB"
    "GpWgDNIKFj1vorE/F6TMYm5NnEarwmqXgq8CwUEp7f3xuW6LOipIE6XSKoNUiiilGKXSaLVKrVIp6tq3534iB/UK3U+87qcB4AgnQpVBo9fq2kv/oNto4DVG"
    "Xg34IMirGF7J4o2Arltb/790OWGaFPdAsmc4YTQz0nMNrmfSMNWkwfWea8xI1B/1qUWVtagPW8mUeqqZsfS1p2EJU/EuOU5817OS6JKYZyT8P7jbhmzOaT72"
    "u/Rum23rfpg48eLmXbteefuNun88t+KZ5/7o/Dh0DsWaeU/v5TbxsU0ut0mNgeEhifRymyYZfnPdUWyWUqFUZHEsF0dc1d6GvJJTsKlAkcr/twy/EmbJH/4P"
    "tM7zFXoCTmKsJG81SWsmZeoFLaz12XwbaU0T3kDX9AB3ELmoQgjIxS2TTlCcQskzHEuydftjgt0WMUpQRGFQacAxE8UrlEoO/3uIbIwBk0+yPg+Ehzz/YKbj"
    "Ge/wPs2dRyZ6V8MzzIIzqBfJwoZh/Z56L9qOKC2CysJDLXEaJ4vqiKqOr4J1QEGyBZHlmUW5vMTzh6Jyzol54pV3oCMS9mBSYTjGQ+0gzxeIl3BAMkzjddPa"
    "jxP6PZF+l20N+LsLBM4RvbGEqxOrGIG1AM4ikgsoKTQkoa0LyosYT4CchJx0+qAXf7EJx0n19kH9TQTibyJxSJJTFX/PpH1S3ov71IHcgzpBrSceUngKxDih"
    "LlhTxafcTKNBqm6DNgqog4KjdDqgJatXrQ7iRd1POkwWP2G0D4gTfEpHtpSDcVdCuzlob8H4VXaF6PkWroU9YD5cf69v1iTo6BwczBV5+jO7icUFY+kZmm9P"
    "gxX4tu5gMdkYxmktFlUwSI6kVpcL7ds3tG9PeZxWxe3TWbVVoUHsPktYaAphObq7X9B7OU2WEL0W8hl4UeVBaDdzRGngzfbMWPIhDt7dunv3Vk4kfz3tsbyc"
    "Aoej7eh5PIHPEy9qOIX5a+PTWqavdvnGjcu1nle1T7PT10fjPfh3+N/P0bW10VAPQ/E/QzTGpJxrE2MyR5o9zKX/TSk71m0QmKogBWbwQCng6bMwlMAv0DvZ"
    "MGeuv9veleidRsyT+fP370jy7AG6KokzwoBJq3/D8/MWbjUY0ybUWLSiRdARB0Oy1T+irmNOaMUqLDgIp7dLWTOoby8V3m09f5w4B5d0Hwon4tbb/vAtPIN+"
    "uj2XmXM/SaI2ZRyFN85tVDFCFVDU8YyFVVmCcCcSwDTUiNw41r69K9D3iT8Af4NL/tyEkYjfoYOIXwluGRMqG4U52R0SFCxUsUCN22ah1hIst66TW5cRQjCC"
    "e0jXN/GvUsZhdPx5Uu6EdkSkkhdBuDMGjMLUE001JXOATgYD9STuENHFvsbTbGQnI5+CtMSriLF7cbtUN5LX7HP8RV08QNSKe4nv3UyTCAFJbotyn0m1T1+F"
    "N6ymYCOXHKQyWvT0EolARwHiJxCgTcRhFYLOOtEnfLoEW7i2hkKzhKoTfmXiNFYhiA2sYjzB6VK8judiORQCgJEakvAI6eZKn5VuA+RIwLmUasCeYUyNrBvD"
    "CngIFaKVf34Kl2MdGDqwZgwzp6Bhnkw0bAodVeMNxW+4VROwgSx3tHkft80esU9VbTfVBZ8wVOmjk8XQZC0INloM8iUj7SU+dJfYl29TFT0rO8vus3I6pdvO"
    "AlOsMw2RR4/CMX4759GjkSep8e+wnG+dnf/g+HGvifP48Qee3XjcL8OhgWnXCbRL8RxMonNtwXxCaeItepCs1IToaCggsX2p4rh1JmGdrsqolHJ/E951xByl"
    "skQpVUrMsG7rbg+gkdh6LGWVknGZzokDMt3Hza2rmzsO5cCZhV9DI3Qy41HlUnSIA2MGwsr+D7Yw85I+23D95v0kJtNz1nvKz83HHCAfeG2JeUI/rB+1wvBp"
    "g9QJ+SGFMfkGDRvVLokYE29joseKpluvrVHuSoqrCbfWRBlMZ8Krk7B6kJNDTMgNd1xGaQOdnRVH7vzhMWMVs3xmRH1GoL/2ZDG47YTVs+CPaTnFhWjeqwUz"
    "leuuUsvdMXSNWO6YsbMWLpw1a8ECZtIrjz9+avFtV6KTU14zxQS7ijYMCjTfxcN4b34sYgffi3W+w3j/LN1Dk+xWsxqLWhOpEzUGne+6GSKrdTUKm1hjOKiv"
    "saVIlnuXdxmavZfMmKHdG6BEbEh25q08tzvv768Tu+/raAsD//ryiZ4jJ/1wx3OeOZqelpb2AYrv0CEv7z67uGrrEzMiI54fv3O7N9OUh0afE/25Bh7E+rMG"
    "6Jrqz2a7fi/bG5m5sqsN9BavGeiWwOKntJL+HKwRiDO6hgvSNtOfdTXcQaVGMGprgnz6szEPEju2lzVBh1kn2v8xvYz959FG0DC1EbBTG/rAIgjiPXDchYYd"
    "nlvkpkQmgimzouc/8Z76Uyop8GrP4iUMjRG86tOeNY/Wng/+H2vP0K0MV5C8VBoFNwSLdJOo0jAiO+T/nlYNH6DH4DNwPt5pz4fP4M8P0HNo50C0ZSDayWyG"
    "p9FqkrwJv3I8Y+CZfqgKzuiHsjAORuGVE8vNx5TV3q3iirVRxQagDLV743kwAizEzC5sDzpjt9UAe0h96IXw7eZqu47a2y/cpu8uSXOWmCAhMFHKjuXUS8vD"
    "7oC2l9ZNuP3evMOfNXx35U/0C7p6+dD1ZWuXousvMkfdj43pDFnX6k3vp+d+9do+vAaGFqWtlKiM+5lm9GjvNsYpWKVwEKOEE1kNEDWCromGfFPWkN0qNkOp"
    "VCgyOKxRU61ogF9V5n5GW9AmtArjaRw53GNKPHu5Ms9epkQ6zed+FqIN8VBFJc5ZcL7xkpyfr5iee0z1acrygcfDmvLB/zNNmZAIG8yqFMEiJpHDZgYwKgU7"
    "JFCBJgkWV+PJjWF4PLmbR5PjSbQMzqdz+mEZonnHp2FYXSTzDLC5dUE1wkFYA5QqjRikEaDOq0r7NOjsLOlkiCwlZtqBhGj2n2hLQ+dVEMRWDIBHjjzYwZbF"
    "oW6LUYM3T+FVkk0KdHeb6H0sCjxepaAWNZwKI4RcxPLFbcn1O02+hcVtYDIUKiWbQW51yVDCDBXl/n51lWZFIrYEB0uGuK2hAb6Ath7/8QQZnucjxoUnaT4a"
    "DF/yLJNh4K7QucC6nbKG4cBBEet3Gt4/JV9IFwndxB9cgfcFEfyNJKe66AWKulK458EOeBk5fR4YlDcUg8B+pB1AjXgQ7wA05I4LXYs7AO6Kt1mCsoYdXBmh"
    "JymPIW6zt88XLZN+70T7UOA+ttA+wjFXF2vAQR7iTgRiZ26ol69QMMp5JhTcWjQebUXjKDNll3rPubky3N5AQCTFNFQqVtIcobEgBfRw65LzDbGx4VguO9Vs"
    "vrWdi0CeRrJz0OQs7tBWQk1I+EeRcaBGE/tRcMyZ0GvmyOqgXS4StHbzbhrecaTpvkm7k+aLxszWx2OMZnmP650YMMGbujCEx6vfe3T/Qse5cztOyM3NheXj"
    "n5fO758fj7bgzzSb4fPjGS3+dQKuJWU07A4bujMvoOhu3iP9bqgV/LSbN8twt7e6I66793xfzoqFxz1Amit0i9/gpQkFFhx8DbGriZjbahh1gL5fj/XnNN+c"
    "EVHCbWgIkcjiKLlUlytroNPnuUXafQrPz0a6lqxY49doCcvxavyHmRq1RjxIc0f4FX6zlDJPz7rQmo0vw/K2hXW49QMH9sHi07UD4CdSVjZMW+L7FF5J3z8I"
    "FDU8o2FVmiDSxX/U97nbcCYsv/cNbha/Q8BigpOgljGhWEwhxvq+oGIOBqsVWDgDDW5a0GC2yeha1PcTYYC2jwWsuPivx+Qe8AuLVy9iZOQwIAHPwQGqlZjI"
    "KbesXfA0RBZLAJ3gYN8tKi4qxkoFWsx8c/bG739+dZ1qEtfZpVdRv1fQ+pdkDyoB41jnBHXcUyTmC0ZLHiYY96/j9omWb3fr+RpN0EFMrUBj4NWaIJ2s4NPE"
    "1kTPoXq9mex5iW0tTbISOuxseYKz+PXXixISPAWw/OyNefPnz7vh+RAO7WCNvm+zsh1Rvz4lhw8/8YTsKVGOJaEFIxIr9LYAfV4v6flQDT/XrEbnV+/ZB1Ng"
    "KdqDPt6/e8mOrRs1KJbZ1GPzCBibhz7wfIo+yINxIzf2BVJec3EiPdW2gTy3NjpfVRiar2cNcphoQ/sv0m4T5xi30VzD6jXiGVNEjUZfw4CDmmpTys27F6g3"
    "A5YxlJelP6TiB+qgmMGtNW3cCGP8J8YbN5jWEaddOREr5nod6p57zqttrl5Th/L82VgJvB0w3ufRebWAnkSz1+hBfnPNvsYk1OgO/kfN3h1Mw68UrMgyJA2/"
    "OKSZsp9Fd8YOFn5fNGjJkkFFmB3H9V302b8ZO9qy6D6DurphcF7Dm/DL1FfHb9+GGfVmNMbnuTkJy2hR9qxbD8RAj065fCx4j/KGBMwjB2KeiKnKmElVRzNl"
    "YAaMQxJyLFn5SLLuhFpM7b8g3Yt1H/yGnv15wZwhc/osRlswtZK921V0+ST6CX2H3kOHHJ8aP/70zUWvbT7NLpVpmEugMPGyl9TTmKf7M8eHgn5uJQiB+YJe"
    "3U46f0mj5y+hNVBfb7hgEuuFC1yNEn5mqgk+o5TOX7xZ5HW3D4Sauh3gYLfi/gdDoZsJaTPAdWhYeGU4jVN+xLEMW4tiNRu37liye783qfy+Pas3b16tgZ/D"
    "8303jkRX8rw55fPQFyM298DjkLO4Yr5aAuRxkXzN+Ht3EOClqhPAP+ipjJwLG//eg65ZLIXEFZh2iJcUgF4+IGsXdqpt+DYksDf7z803fv/9BoJY30Azse7B"
    "9SC7kKWYRil38Goesi7iyabcQ+YNYiGl0fAA3hMSaLGgXfNDi4r7FC7djCARzRKbJ33KfIiIfkkNkNkRpFzNLRAPlABq8eaBfphUaEZlVF1SMn1RIKGMGHLn"
    "Bjp87KupgRTCF1MKUcsU8i6lWknjnOTTODvid9HnwUY0UbOsiW6UNFF0S9Z+QKBQYDs1AjRWVm/G+QUZFjf0FFDRH+/V0/AzFuko0i4J8yx9hpNx2i0hBjxB"
    "NDyAngQ74/UZRszuBFYw6xhXzpixGVlw/sTREzOy08d2hB1m5c/ZsN5z4G7rlLnzDqCG59bP6TIVujuOyYAzJ42btuvf/371k0mzoebIdtix4Olq9O0JVF57"
    "4Nhrrw0deuANuL4eBm2vLEAntx9B30rrlpwOY5r6mNLQKCwP+mBoDfS8zRx4wpZJJoP1GpZYMcCAhK5hprcExripfYnTVxAbEqeHsTt2oC8afpesS7LUepa/"
    "LLcuO1IEINK3TaYS63csKtBu2B8j9h2UJ+2RmSO7Xz/4CrsJApiPTjQCTzeJLOlNVuJGepMYkJzKZJc4ZzwrmWIo8/a6zxE3Hz2XZek/p37GRxPIXaqrrhyJ"
    "GkesMdOTdnzuu1N1VqcoZiszd/OIpzp1Q2ez23z8D2iRPLJ+2PKRdL/qU4WTpBtHsawRzJjftCLUYfY6EGHuIM2qMxCMEB8c7An4HJpiSi3ZWFLYw13Sr7Qf"
    "+vjVZdGtyYpxWZ98Fab071vat9v6XhtLkpnXfivM6BcWRu6k0AVvnfsuKsArqOex2VuDdVZyY0W/VIxlHV6f16k9UwtAIoQOatUheU8Z8Tp6Ft09gKoPoLvo"
    "WZaB9fqLFxml50/ywqMqxMr/SEIH6ZgOKiil0zYoCh3k/l5jEBQq0HsfPY/urf0Qvcs8B53Cls0kex154S3DZahA9yQ7oeo8PRuzNIVCmmoCjep8IDSwwPMX"
    "wT/zIoxrAhc5qJXuF/XDh1eu4jS1HViawudtHcOpOO2HE4roacqD7kOxCcSEtDAOc+G7PsjL8djLMeQRhI/aXXZyGuwiqrYomF12HZ5SrBISGoNGu1COqifk"
    "DUWf9G07AW2qn1aDuvG1qPuOafUecA8Ff7+spxXFw09tXZd9Dyecn57O/OlRpk8/D6shyQ7UH68HzAPxJ3L6bDdC2rrUuJ72q3eQbtkKtPkguoxOvNR7CjrC"
    "bUOHpxTvQid6JHW8nteqkF2KzngOQtO2nk6mveeUs+c2dLumb6oZnYJtzSl9pblQhuIRMeTcEkPNumQ8yQPRtzBIIRTD/wvS0inpgY7Iw2oyXAfLwn94Tvum"
    "hwwNbWgy6In1Dq/MOEJH6qAj5ZtDEDBaM+7eJfBkyEVoOp21u8jTfNQYGWTgK33T99DAa2DkeprVCJVyd8QlgDjkmiijdcRI3jfEN8csOTKRBJHE2NjOa6d2"
    "ZKZZ0m2ZGXZiVMlm043EEEnrO2KCIafX8Rx3Z8/mTzPWxvcemfV467daL1g6amjrAvs6578rXioorPIM6VBwqusl3cAI2B7de+vE6lVbD64siY1pNcIVmaBs"
    "rSuDNehnmAEPn5s/WduvS6hGn/GJU8WzmYWn15QOaZ0+YFmc5h5z9FAfGJ4QDFehhd+Pio5XzOWTfkvFyuVfnYvJ2HqjmeyvgppoDI8cm8M3OMyP0tKbjY/U"
    "EDObjNApDZGYkdhf543b7ay0FY1NTHVUOcZM7Vv8WOfQ1NSwiyOq8jsPie3SJS4nNWtLxh4h1wy5onadXlw6Yvg2eZypEVEasbVuOGx95U+Yt6NvN9XgYpMi"
    "yFkbpeBgSudjw4pKYGxC9qgI5XVmcltraLufw9WwyjtQDibdTf75/fRcMk4DXu/zZS8NCjGU1zk9Kkk3SpAr5rcNCx4Yg+rQbLQYv7rAMdDyHlx8anfXzn3e"
    "HZHF7RfZ0oZPyC2ENE1354a34Cf/zO2uIz2gUsUwwfjfehjm72Gbv4dR3h7YeVIPWKshPXBvPugi9dDklPNd0NTm8U/Jcwnzna1YgmH+bbRDo4H0JwkJ+WrC"
    "3yfvfXt2u2i3eXorvC7oDYXMazDjGTOqY1XTH5yR8MRPp3c30DZoplOzPBwDgXV38Y6DI7LahmulQRAg4SfXpun+TeGWPUe2Um+muXwq8WaCBRRa2rJQjneK"
    "H/KFAODyLtTqUYYKlEH03tVYcoYKia5pY4mXt8FuM1p4icDILgkLe7OOkp8S4mWeBDPTQig5Up5nzDJy/1q+A91BP21/5pnt0AgN259Bs0Kc06Y7Qxj2wDRn"
    "CP8OSszvPWr3h6YYu2ZQQqoz3o7FRvmhdvOZH9CVq+gB5K7BWBh3FfKo4dqqtV0XLuiyLrw8XD8pBh1Y0HUto3uQ9WqPgT/CcPv4Uf3Yjzzf7YGTaeQhKlBk"
    "YKxpQBTxiAJUHXPG6+iUs74RSAL9UcCPeX7Tl9c3Pf/8putfbrppsg8ZajeZ7EOH2E18Pgb7iZEy2M40P9hsJIrfe/DgXvg5/ovGbCiYNq1gw8bO06Z1Zk63"
    "BCq98VeRhrEdB7phOIka4SKHaHri6eZyYMCIK7HLIbvZ211Y2zDEkBLvAEhJlvSclxHg5zjHE9aYmIFw3Nn6+nNo88BYm72X3RY7kPrin4XjBsbETC12xw7c"
    "P3z48LIDgxy26JJom2PQgTL8ff/AWP4XbbD9+AlUiw4cOx6jxf/FHD8Gi2CvE8ftwej5yJjZcy5fmjPLTn6xz5pz6fKc2THyOZGwGuM9GQzClNMMSAnMpoC6"
    "RO8Qs11eZyR7QLE8dsLr8Nhd3kZczB+Zc3Kxpjg7TVToYiPzI2N1CjGrIi8vL3dWjjo4DpfEBd/JgRmrd+16Dp1tp6JFNpPAZ6Ezq196aQ3MzPRWY2eXlL5Y"
    "U9pXqTTo1Wq9QansW1rzYmmJVvp6ccW2729ve1ZNvgWbePHZbbe/37ZC/hGvo5mNN1QfiJN08cx4kosH9lcwhOBgqVgAnfj3ssZbSkbYjn+fIP0umhrTyO9C"
    "fzBA4iKK/mIX/Ps8aq9J8/ISYRv/J1618xpNaD8uT5d8EFEp9UEMk3csPsrwKsLkeJLdB9egxSlo9vuff+5XfW/fhg5POtxz4iM4CJZ/LGu76N61f2ItCe+u"
    "sVQlu+tIvAckLfsaJqptvH/JMPdgItqMLm178VWvLtu9W9HGkj7dCu97BsM9azdBAZq3yRpsaGi//i+sfoKIM5DdeJxrxX6LdTwAScpb+nKSdLj0xR4YdmnO"
    "JfIa/+u4y9KnYeygXYs+WvjSwo8WvL7q8MKPFtJvAD5I5S439hbWkTwSZPn66UU+YcQr3Z6VHUB1lLTIP0fDEEapNlsiwvPCIyxmdVAQ/WJlhrZYzJeHhUSZ"
    "pO+mqIhoawT9Fm4JKLRGS4UANtTyJIsi8aMHegfFGZHFWem21SF71nU/OmbYE08egf35qDWxg4w7NS7MeKHHxL2D4oUuhFNDF96VOfCCMcd6TNCwDq5Fd/iv"
    "Rz+1fB4MrEkSf+v4zLRsR6YdxaM7a+E6aOC/Rl/BecufAvCvndxxoBR6EiigwZ7Gc3HmWGesM178a+da+NLTsDNMgxmo62301ZP/quZuwbHzZ8KdIYOnieoP"
    "geLP6WgtqxMnUn97kke5HegC+oBhuC1Ha5Kw0ZEHbZbAz/z/j/K4gM/o+dVBI1+mIQCwzb4HywO/KbnAb/cGBH4TRgR++2vPo39ruBT4Da2VgwzYbvKHNfJ7"
    "wxvNCrjrzQq870BxT+F5l5muSAY8xpge4ywKYy2RUqY905jO4r0j6zBCZ3ZcCA9DRN4ZB0Unm22E2SFGkYV6R1wmD/XpvDnOcwr9+6XjT6BfYTB+Y9vWzYOl"
    "y9DN+/a6eWjPMhgJc+rmTnl6N1dG3+5334vqoFvM2wvdqE7oSN/uvUML+e9olQc76Btva94SezCwJ+IdgkrFWeIEzIXm+73apDMXIV+IxuULZMvJqcZLmNO7"
    "ZK8RC8lqA11mL/MmeWIy0zERu9LNRr+HCJMru5QS68KqVXDJqlLZS4Trf0xyKuX6v/PWW+807PN6iRB5gomeW8G/CMzARuwLegfuyGeMprfo2P2dmJmw2trN"
    "Xz1ZUbH4BoK1tbB8aVFCQoKzeClX1gj+3r/o8MGi/uR6QJj3IN9m7dDObrsv+7+8SH3kiJVNtoZgEeVyZkOsFhCdkYxNEF0hInuPmzf14sXC7IrxMHLVlwhV"
    "ksvsqzfDslnj2WMG26iJaFj4yEWobaHnPn+xctEPx2aNXBRwA5ee+FvDLCeGF3MGHZaMFtKPURBpxBCxj0lqqQXLf9rhhTDYPvebXCzXZrSKe3rDyU4lFQMH"
    "0ls2uw8cWPHhsmXLDOLUDfCpriN3lJT0LUHvlPRltDsWen4KgymtR0hXb7VO+dtLnvsvmRXLF3o9dUUSEhTh1nACcdVlOcECqSveF9IxWb3L6xVwjGWw1BjM"
    "X4Rpnlcf9PJ6KvBbpOdZgboq8IKGXgDY9Hny2svMvEocFmBbz/fEZwGSzCV8BMW33+ZGZ5KPwOLjBMpHlceOcXFcLfoSXfWsZSZDB9MJP9cKw0321hrJGkNP"
    "8RzEqMg5kRmWoL1oy969bG926a2rqAN8+yp8R/LYKvfGDkIXDRDQ/4cgAiaXhgi0FEFA/JYl5/D3WwggIB7N1J5YwB3FMEb7enMRWvVdD0FUHskKyhgge24i"
    "/u/cwbzywsLy59AW4tnBVM+afePQV7Nn/Th4+eHlg1Efroy0G41OUr/kUAAC3RXSicOm41GewHDbabQ4oWVfYM9L6CrxMG/iERyNblH/jea9mPUBvTzkGdFn"
    "N9qibtk3AnW6SoynAQ4SmKMsR1OI3zHed8wh0Qh4t/Q91XhGoSnEc0IXD+Y4yW5E6fM9nEi9OIGx+aB9HrDwb+fISAN9YD2vygOUPWHJmSbxOQhoxzcsnyMA"
    "HLCXjCXQFcA7BK8/gNfL10Dbydanm+X7Gh16CaL5G2E3n1fuio3zJZAWwcf3wN7UNdeAjsKRCzFQAZ4QRqm1zHRzNvUwNTv0Tgmw8slveV0U7k2GMmDDv1tc"
    "S70U3L/ARVCGzCVDRtsyp+Mm/B4teJ1g0FatauYwvGoVf7HPO+i1AKdhru4dGrdH7OsmuS2y1pq0RRBGQn6aek+8+KJgmn4O6QI8KLiL53BrWKNVQAyZlq54"
    "f0t2PdP7ISdmz1fN3JhJ/AWQzhKERdTXicjVROhvCH5OaPghbw5yLtrEnYNSkziT+m+CpgnvMPe5CxejxWiJFL5LPFYln0y/sVKiIqGTREVxrmYNcFfhGKwX"
    "V/vPRq4iBaYc36mIRD2KLTLva/K01+OZ9Ex434Ne/n4lzoJH/77M/QKfNHs9JUiXhPs1LPT3eFXmgMqVuM/Y/xEHxIj445E8kPpkt300F5R8tSU+KC6l2X3/"
    "Mx+keLvyECeknh8pD/FCMjjcKPF7a7whjub/DTpgvRTA1mxmRh6XnhbNmU1aRgxIvSMlAI6lCcLpvSis2RTN4J/j8vAzrRlHjJYhJVxWm+FdE6Ny+k5b2afX"
    "wuEFyebQrNIO0T1S8kant56TW3xkUMnlJXvQN2emDdrXsDNnwhNpmcNXlPYqB43WhFClJjLZFpUYoTE7kmGSa9pTm/vnr1g6s19aWsnU+ZVtO69f/1xeuGgJ"
    "R5+GmJPa57Se+SGM2r0Dhnw4n0dX1Z1n75k2cv/SQtPKhGHl49Kzpw7Myek/Mb3TgnG9yUin4X3gfm4eHilmGMaMPCZgENl04PhTNCO5IEqJj1lHTGvGKb3x"
    "3nHirdu04i3XV+eUtolsVTipk7V7mLNTWmTm+BfHDX9hau7Y2QkjWmX1i9fHJbeJyxk1DGtgQ8bO6lxxsaaME6MTw4JM0XH6+GwmYemlbf3ZRsBn9qt4vMeC"
    "fq5gTWT3AWPbDdk+o2PO2LUD5tf10Gk0pl9VerWossRHRsSFqko2f9o9Ir+gS7SrUytTWb9/+HNFEhlAskRiGfAbCMhTRGXDG9QmZZRjAE8S3/6Hzunm0DX7"
    "JNLxZUgvrVcpXIt4A6Fb1BtIHbBWyZEXy9F1Sjx/1qLxdI1iTnHVm12N+r23BYG3jikJFyS8htjT/TdnadAd+cqsCjQNriYR/XILhD8oIeHBZnsmUYcJq+K/"
    "9Jy+dg1VXr3qOQ3/BktgCX+xYUdd3e+/19WxZZ7bjCmwT6kFynszyT/aggFpYDj6Bt1B/4bBSC1BwpU9qOhQt2ZNXQduJYGG3saNpSYj8zmihTmUlFmSMfDt"
    "30dXJ6Nd6GU0iRGQFq6FXWABXI8/UfxBhBjmPnMFWeFXnjgSfIwlp4r6wIA42lYQbYhcvMeN2YW2mMmlbXC3/yI3ie2NQC/6b3KT51BxqGXey86n/BbP5f33"
    "vXMpBQo0nU/xvAxHwLPylCKMjHK05UG2PK2EV3inlkYbYM7fjp4BEY4kPUqM6Hp7FDTJd0cR5vcWpahKzx8nxo6GS2TeR6IMvNJg9oxv4copo1e4Kc+jUuEp"
    "jCHiuxsRQGnN2iZeTNxGSnhb0JqNfXvDcoFX66KjYut8cmJQ6T6YUNJjrCvJEBaspfLCGyMRK1nTmrfpwmqzrKnjnZHL4WK+eyMQ7vCNWOpjdXpjc7CJOwuT"
    "cz+JmXsgwC/L0VIvIS6slTTtZMwr/gGE2CcPIogfNLnZANTM119LDoHHAqM9LFR+tRSXycQzKgx8k5hMIgAx5CQeU4acCEV/pijiK9GNnnMHY4nwCf8LxlQy"
    "2WERtx4SvGxqdmbL4tHR8/oQS5xdNmrBq49tqIdj4Zj6c+yDdSRHzPwFC+c++8wGtOjae5ZaKuXS4WmauoQmian+bdP58/XI/ULlYoejCzqbHRn54WHYunrT"
    "h736jezTgZGSxTBAhXl3CN71RdH5y6JO7oGZ4WzASa6PSzebLHYpOA5OsME4GAMVMLfhLV82DfQROhc686cf+7DDpFQae45Bc5OEbzDs40vnXAVD+tJ8Ghgb"
    "aDnFhoJohdA7UL5FtBBNLLYJZtgpvrGifhJuys81wU33Xli7/ukfPuyw1XTM0wlizqGOfsQEi+hFWO7YeQQme9FDZkuFjlDM0HgxOZeevRmCZNAIgXixxL1C"
    "x482PIylyu7dGsG707eEEDxJKfKaISlUK6KPYFbE2FUyrlqIk6bxnzQGfbbwE41B/85bLl4SCrBcOsvoqFxSyLuTchKVK62c9P+iW2G9/ubIR2hWWO9Lgif/"
    "0/7S8yVjlzQrnsFr1err8RGaFe7NyDTTqzCPHAGfa2GPSXZKZDxZqFQcJ69SzMlc0vG+WccyPHE3wjsv/nvMIMNRI2ZllejKgtmeb37L78c5aYg0OSOrHYSy"
    "0WvomBFakl+7wXCQHL+BJFQqdMBQWyiHNLugA1I3JlbgZadp7hJuEW9nuqEtL00qQ63eTy1gp16lbbJL89FRdPs3PQQxs/fA8gvefT2JKDQ3yQqQGaDP/+HD"
    "s1+l98f+w+98ar28byee2MT30ofNzEDdXkajX7k3SQiE7/nUewpVqThL2h02cQGVcBmo5FNxh/HoV/MfkDVVKkFTKuRjaB5uhWAuUOHHL4o1n8bfsFBuA8s7"
    "ym+pvGtR1Ol9kXTNJB2e2MV4gkqbS7r7SSRqWpJ3VF5QeZfZkqiTotldD0k6DPnmqw3NBd2DHXiLfU/Gn+JNaQ9LNngO2hTJriMhUMzBa2X3XbQbrYM/YA2q"
    "FMrUyHVquMLGPTiGNaqvWGsTTIqdpP01bo+6xOupf7yESv6q7BkvuclTXHqd4yVneQmfTXz3enqjTQWnOI9wBGiGGUYBfI05QughkwLoSabpqaBSQZJautlK"
    "AIe4fBlVc8kT4PPGP40CuTQLCG62CFdocr/A1/+b+wUCc7VCpkmuVjkLPYb5ae+ZEsnHir+/3CzjxmySS92XiUPy/aTcjuTxxJCKUp48AmmqfMMEOfnWCeBt"
    "/xO05dPA97uUy4NvRVomy8PvVYpbHgvWUj76ajO+O124+RDfpfUh8vJdYkMisetyrpDXaH3ZhkSibwSXLh6MfaxRsiHhUjl/GK51in6XMzfh7x8ERHQX4V6m"
    "wDawHS7/weuvyf0shJNycBEIuD1VYAQ4HV0b2ntgfWl0Fym0Kn80NJ3ZX/63ucYDM1FCXZNMlNLTqf/ND8HfP4W3nM7G0YAsmRK8b1N436LlNCJTxm41HV8j"
    "Lace3bg+xm4hqW2lpVKOCwl7kRR7vwN/1kAJexso9swB9SVoImnrgfUlaDZQaJrXn9NCfeK/cL5Jfappyu0X0vp/0XKq5crt76D1w7wWRpq5QhWwMyCWYGkj"
    "QMy+3uBc2SsQ3aKRekr/PoSac6luT2y4VJ3nyq56Y27pzHvoqcp0QSedqhAvfTqnUdKKhTspLG1RZ2obDw/YI3nlEZZuzQzlsHz85HMH8sYl2ANN5uj5RvDh"
    "jDk/Zj42xW87R49T23mE13ZubtKus5klHY7xNgz9RvVT/mZ91nUn1n+IZU8PgJ3BMjgtO2CnKcBunt963UplWtpsonLomN3CXrOA+wPDGYLbk+AjWqp/w2mB"
    "Fu6PMZM+PrguycU8aLbvbAe76c7NmPdjjHM5HB64+yxGXSwUWimunUArg0j9gaQP8As0zAfeMNgPvQFfRlMk0PGno+w0ZhSFcxtq8KyjkE+CXMCd8lKrBEq8"
    "75duN3dkwlnouAzfWw/+wLilV5zDvn8ye+BhAh3qfhWlk80yPHeVaMZrcGtD5GhseuIln7rHEQ8IugvDuxjm/tdfz8ts2zYLBa+tgREILvEsQbdIiDWckewa"
    "NCQ1+fQv4yuIxK4YL/mRc6nU9zOMSOz0zMBG06W9HRbiTNelS4udCQkJaHjFk19txtIa3lhccf2+zd6ug9U273BRf/j3Bzv6FxEosSR5mZ6qpGJ4Y4iHM3XQ"
    "eChXInGTxYq8MdDfJtPFVP5r/TMS5Ivb506YKKdPvIQub3/MVjJ+3EU6ujYzxrvbR80YDzV0MFI2xeI3vNkUtyZlL83NZTbiAQ9LaV3SexcZKeZ056iVlOx7"
    "mnQKYyRQ/H6BTYHF5Maclcbf+fG4OAZ8uTwu4vEeXae9NXQCRccTWQm9ixOz4BPVi+DnEk7a5ExAzgpb4vCU1v1HvUUR5Fk7oU9ubvEkqEe19c/NxvTxAcZV"
    "G7wXI/7iUuZKyf8l3pdHUfZNoD4KzbHHTupTsmvLzue7dFmxaMiJodOvT4SONc937rx8U1Gv3C5l5fle1P325nZ4uDwj815y6yGlQ1slwnCbrWz4iaUlfWKc"
    "ZcM25bvaFBce8+HuabIeaqhtcT65hQD65kZChYSlAGjlm7bl00kvvOyv+a5uT0hIuX1r81OP5y2ZtaAiLadN9rB2e9oPGjig33czZ7bJnrgkuwOcmumM8iNm"
    "3tiq9s6469Exj7WKddgifg5Vq7t22TTc3SEsqkNXgjWsA0/GWGtFNDeX/r8izmUmvJu7gyofjS/C0f8TjpZ50glWUCk/AGMl6eGeW0BCNJS7Zn9FRx81/LmL"
    "iHSATzxixNFrpg73zKX7r8YbynS8rqyUTwdsu5ovK6DnxgZsv/AiGtPRt4jQOy1sw6Tl4ycBmAVzyc6s8YY4C68YYqHQNyMC4njlkrdpLrpPc2Vyp7ISi+UZ"
    "RwmLqr2bNawuPz+pOIDyZz9XDz9stnGjd1/QzKpYKkvxRCSea6m8n9W3RISuTN9e5UpWUi/SdVdMbH8s8h20tNR1XOCujGSKeYBpiUhVHQ33onYQEtrDyL61"
    "GK/8A88CtA31+e4anAOT7t6798Pv0+fcyJuPd2ulniq4C++2Zp5/jyRdQw9+/GbJM6+8DvvK+fi4QdwwKltJGIieuPAQ6OWO0kJc5niHDc7eO2gDBr3yZfRv"
    "9MHOF2DIZ/trD6HdjP1ALUxf9cHZ1bMhucndtGld8e3hxF6KV+d70pkvbDL9eLdrA1KqHna+l31u3y7NPDGfcrWel8hk9z5CJ/vtzVvJZDODqSGVWFIxPvbK"
    "2kDLOKdmVZZrgu9NxLLKLkWTp/ZsPs3Eeu7NjIxn9h2qb8k5GPH3j+hMD8U79u+lHbs31xCmZOm2oYCcQx/TTfv8JpmHjqHv0W3oePpJzk4zEJG4bKz9ueSz"
    "am/ctcmn0AQGYNPUuPHxgVHYJElu67g1bKE/FnsoADSzix86ZcD/MnSJXu0F6zJTfFrNBRTrh1VSZTyCpNrAN3zwYpV9oqTZeOGNoE0TPYG1+8DdLekyWK+R"
    "NIXdn6EFfsglfcbztmRdhw4v/FJevSE0wxKlF4xU6QYnvCOXtTGMaqzV0qtVPHuo28qCUJjqG01kNfoRYX33BBo26Z8TYUhl+T64joyEWTjbc1/yYRGPYL4o"
    "Eg9BECPoLGlZOiNmEpLbCumJnpKwAjvjm/nzv5n70zLUaw1Zomtg7bIO9p+940J2dvbf0Tt/3w3dnjf/dpL6qJz8W88RMIcOrdskOSOKQk8zokTTdSWFOvJy"
    "ThOf3wgkd7n58ptUktwm3D3PdGaMZzO5sWwpOoQVzZkrXpIznfS9ftN/bxnJdcLMa30BsKAD5kJv4LFZQQLx20r3RlRmNb/Mg4b9sEY/PFQidJBDLTuMnPOQ"
    "6fbvc2IW3e8pxWRykv1WjsGMaGLC3Tr5NTRGDtN8gZpx6TnZRXmfLXmFDsayScvNxd+foN9zMZbW8Rfx9zb0e1e834ii0V/9QaC3Ajlasodk22GI3Sn6Tt+h"
    "E2uh5qJn4SG0/V/om86jfIfwcAnsfIWvLlqFqv/VqVw+iCfn8rDnlUC/BdJuOm3XEdButpPpfz6tG3wG3dl6IWOY70Aell/eyBWmFaAHWzMGeT0EytCy8xtl"
    "/qBchGFN9POH/3Ja7eUZjzyvDmQintOPPrWWFqnEVagHTFwAVyFARMEmNlbqFRbAYh46wA5gNqhN81PsgAwQ3rN5J/X/8OUw/U8H9Mck6+F/PqOXonceOWI5"
    "U6b3lN7epPeWxurP9tDyWb0U9dl8pDQXhOx1Mevh01v+D/msjXoVeE9vfR4Et6gNNKipvwN3RT5Do73KR3w0P8T/7rZzvFbk2gaBkWz5k+F+3sGQu9aMbwIG"
    "mg/RBlLe9z8+mXv9QQ+mFiGpNrv2P9dmYxu+8NcWW6hdH1BbjL3nrQ3gfgV4ZG2avALcA7RyYyPkUBSbKkTp4sEQaksYAqXoYoCiONB4B5e7abmbRIrh1v/F"
    "9mdW0pybEW+S0Eq3kq0SWA7ooaD7osF7rTOeKGM6yzjR3hsXR7H9YRQsQyT6dQl+Osf7NEueBuRpqAcCSeXgHxHrMN6CJfhh/iK6gXZAmk9hXaPAFMKlgU/v"
    "bvZ0g/fpe7Dkm3+Nhkv9T/v7xjRhdLB6eHHUxRve9okphSGj45bROkEg6SgQ6Ah1eIhqOkSlCgp6UY0HWn+hXocunJdv65XHK/3l7HTUSPAOnp5mo1syEoi0"
    "xb1M8feipGPBXLdKrVSJegHSIanpkHRf3GnSC3EFlv/CkpsXR8P79M0/CvQV2gmHkl4wtrgCiq2mvex+dC/kzkgZfzAQi1InXmT6Omk6EhmrDvqXU42+ePNl"
    "/GoOGTH7QZDZ2I59l67pVm6LgrvFCDdAlYq5qWb78bBU2U+kd97cbGh/U7qdi9wFLWVslU/tYSnsTk+NDqMvoR13svTOg4+5FHLXe7rcthF0cNt1uG214pZW"
    "UOEODMxNk8akF9l+StyLvl9wEDDhbkg/7W+m+a4CI3cxpwV26O00sGO5c/LuBQC1v4OWwoV34Kk75MZtJ3yelaxRhiOG74VQ9RAQqpOS4ZMUGVnZ0pVfNPWX"
    "KLkbtcZPZaZnPtmt29K0jMys9PSl3bs9iTkpc7/7k2npmVlpGUu6dV+anp5FfpL66MgVcPspTbv0LrwFcLJW2JGdgsgueCcmAxWmAFbi0DvJfeB4EmnuL/wb"
    "d4j+Jkq/Qm8NLNXlelJdltQVh8p1g4DDrVdwYLdKYCADlIyCZziyIuQcKTQjlwvKDUKJUeP27u99uG3aPuY1+xmBCWWfxbQ5+0vcFchvvBFUSm/0liII0kEH"
    "0AMscD+eHpSWlpoa5HKlx7nBC+roF1ptDn0htkB4IUO9ua3LUJ0Wu60wvdvjqfYIpSJYySrMjyty7QpnrrKbwpwdoXAqkwt1X9zEBH/7po7e8fbHHX3gHXDt"
    "aY4dXEpm33tHro7ejhuQ2MMZcFH4I8sdMJ0N+B4SUE95umuvXl27FBZ2OXrx0zePXvrs3nukoGvPXrjg4lH8gsuvsn+7pj/66adHj3722dEuvXp27VrYkxk7"
    "fzq5c2f6/N2Xjh+/cuX4sctMmwXTZyxcOGP6gt2Xjx///PPjxy//9Zug8di8FXZ7HwGYAWC8ar+neLWAGJCMtT436AR6gn6YepqOQyeDzbdcLNWmpbE2XGqL"
    "15EBM9LnzIxY3++agc3G6kloafBrevZCjXDmxYto1UVmMBn8WTjz00/Rqs/gped69VxTGDh29HTToflKArGBnv78czjvfj1FhvR7qvwA8QblyuCP9IZlQEyu"
    "Ca9BC/oSl1WglZge8a/sCJLrkmlF7e6t4GwqE3E5dxmXO6US/+/MHSm7ib9VckQNf9yJeYOFNCs/zY6hrSbTp5LhgiatSuVOqZz8Lrf6IQrjtaA9XeOOON4B"
    "ee0ZvAF59QxjRWEPHjAOXOdF8Cyzkt42bz2GFzdHHN+g4bDIsGAuL2KGkybdF5HjgmYNuVGeWYmuwDhk5Jzk+ng47Sjp6W3cyj5vKzyWF3IrPLmpXiSXkHlb"
    "MUq30r9NL6VvchU9PTHDizhdqNE5wSawELyN34Mb32WqyDszgI+W3qlWEczdZ6rwE1WYG80mmAVM42T6CwN/ofGk5BcrplkRRNBYET1mm5lZJO+VKJnx0jjv"
    "pfFY00vXO5hRyXmtYU8T2hQ0tHzuP4fchdIN8WgTHAsh9zt6Kjmvb2pBZw/L/IuNyYdtWyWcPjli64CcvB7JniskBwDRfvieHBCCJL1HdAHYWIcihOuNw4ic"
    "480CZ4t1ZlrwX+H6n+hx1B11+P0n+B48Ct+vqelTXNynpnNBZ+LRVyfEC9fF8VQ64qXCiZlZ+G+IcP0OaosKULuffsc4PAyP/ynEF+BH6LPkuQ3IygyDnxPe"
    "HEJutVBCx/0rKxj3CnQd2lbMQhvYt5ADxWBIExsPKQRhN8Yc7sNDfB+DOPKOOTUDwRt4Vt+D77LtmKteKfAeM8uzgrmKvsH9oLGNNxhyHxULktxGkAkxS89k"
    "ARsHqpltHAux/kuUqps3mzJDEUP0xnX25etRAnEoBvvRr2yUYJK1ba/ENDMcDPOsYyahb2EYU+Kp/EqM+cpTOZQ8sRL9ytzzPZHpla7wJfQtM8mzDobh91pm"
    "yVf3rn3FLBlKaKoAz8M9vJeNB7ajhD5s7CW6ejB9CCapXKIbtqpJuZ+ibPB3up5GNUL2CDeMeHaSjLHZZtZuJIarUe/evffSPfTr5VGvvjKVG2Y0Xn4wn3s8"
    "mDgcghON7bga2QedEpzowooO+ce8/xnkrtWfOH6Cv/jdidorYQ21gvjXX8L/19uzgEdRXX3uvbOzu0k22U2ySSCvzTuEAEsSCEjANU2g8givGB5VYCFBHiEJ"
    "ARUUecknyCMGQasYKyAtiIAIWFK1KiVSsPxqKy/7wf/Xn2rbH0TaKlJIZv9zz8xulhB89v/n7D175s59nHPvmfuamXs24W24iT0ipitjsXTt9DTGnKV38nrf"
    "zxvOnFnLqX+nPl8Z05bHmOzZN8rO/qb4WY78Qhov0HChO2P1GP/O5X3kuCB/+Z2cPcL4e3LitXyjHCJI3cB7RxUHI82kG7/FFE9q5/hW2ifUGhgFy5fnBlWe"
    "vMpm4i3yiPa+tobdx3qjhmD/LPcVIs03z8L2qVB+Ycr70Rtz1b4/ixWqFxz09pKNmTOwMExZPVihyZHvyIi6yUes0K4yy0Dtyirty4EslNAqFjKwU19T7Zo1"
    "czdon7GoDXPXrKlbz6K0z9a3hnXiSesYvmKliFoPO+yUbSi2L8J3VbYvvmoh54OVbJ+5SYwhi1xOOdYyZsVyPZ4+ik9itJBrbtr8aeOu3znDQmL/tnbF2Y1b"
    "Pml85j9jo/Fk+Wkx5otRpbepQqgDR4wlUlUHDtNLKBrbhvHYZmPZfIVjUNYPjpoWmWz6e1ZYDG5zVqEbddydVRhLr10WxprdeJfIb7TePHpm3WntA9b7zLoz"
    "SJ5hvbUPTq9j/9LeR6+G00fPNEiv9z5qOHP0dAPqwsfwlvJTUzdjNAZRWH/SyXr8mE26xibJYTYfyYbi8LROYuGSWO9p1FF6/6VUUV/TWT+mwLPQXe1i2mnk"
    "ENE+h/bno3zGcq8tZ7ltLFc7wXJ5uf6vncAEEV/fLTE2lDhAfMK0z1QcSClKT8ufjt/xFpb7lJ7G9Ur8f9ufpjZIYrFC4tZGouv0tLncoUi+fdc+ghXoTsrx"
    "pSIRDskfbuuNA0wFKrVt6gZsxQPyRAUNTyVUSt1Xjkjc9hzdB+jETm2pXGIwqdrSa/O1pSgP1GGrUmLkKVPC+s3oIIte37KuZT2nOJVHbxSMbbvc1sDrL/P6"
    "JzqXTbtbvz6vbd1l2QNKOfubHgjUd9AayO9pNG048bD2sHRtj8tRu9IhniG181ax9XLTLni1C/Kvdb92Acu4H28SPU1yTURqgVvkC3e+Q76YniZfKn/r888j"
    "rz722KfaQlOC9muutl17duvWHbL/+sh33mTBfqU31HsGxCU4oafIUb/KtiQ7voro3XOP6JKwx9kknk6JyMvJThUZKd1cDktehDWse3K3SDXM1S0jxm6Og7A8"
    "+4mWPGkfp0WaE6WfbnHUQYZvW/L+/EVrizSNcynvXNGlPH0s787QX45NK8zXjWoj0RfaLSWaU8wpZIg7Fgl9bdZkmfx+nXZNe2bYR+OnMjxeG79sBKtiat37"
    "k0c3T1uyvwePr9CiuLy0e4J2Mu/lxdNeLR9T2I+ZvjwcnpyQ6Io4fIVx+Ul82ciH7j9sT0+3JTsOP/jgyJFSU3EMYRpIq+uJN6yuK3YlJc14S1++55/myOdb"
    "MuQSuzaRve+3Z17GdmtjtSV/wkN5U3t55IEyFntSyz3V8Mn58580sFhZ1zjYsBYZOWTIdh9SVTkAL5DflhX0TXGSVXHmiFZT+mB3A8agXeqDpU/9oEH1g67e"
    "yfbw5GaWO86ljWn7uFk7Mc6l7mI5O3dqp3byxW3LxVO1782d+x7f0wp859GGc4MGXF+GI40KIvnpw9qulhZW3jbpKPWxsF+9XRmNvcyyA9yqQoj9xInjeR6r"
    "h3usbu6WhuY9cjtlBqppuxoip8RYscftx92eMIvVChazxbwdY5tN9tYii2ov8oQJzplQhLIdBykB773hODCB/YJbrHK/5gOW7VaKdPGA2M4p3MUJUX1YrBkF"
    "jTVXssfWH1FWXl94ZD0vWitPLh+R33Xdh9yOCnALqp/bkXykdTKfrHNrxfkumNTtpv9bbnEYm1WIrUdWoTpKe2D9kesLlZXI7tG18kSyi/fiG3DQdEkJxfFw"
    "LhTq76sHvmtOzbzxRQW5xBDD8gr9u66wVLNhVzBTlA8dUPZA4z3Tpo1/csTcwgFxN55q766evWrOxB69p/IvApRvTd875z5w6PUltZ6Su/KDT7Qx7/7z9sET"
    "py5irxkEliztbmEqkjY1TKlZbnqR3K2/S08bLaSoZq5vAmMYRpNPQAtEptwGj+Sx7POubn2u8fHnrq3Blmn1wvLRi5inbGT5joXzZs1c/5vD62fNmrdw++iy"
    "0ez2RaPLF6xO9Nzvwd+LG6+fPH923V3XtCvHtM/cuT3c7h65bhb7LlO+mrDu3PmT1ze8KPWUdtfA8VCBvkuc03iEKb+vdreXoWRTvZlNDGcZXFGQV1V3btT9"
    "1XNW/mPlmQdGnauryiuoYPl9czIb+699tvSeinF3D25q6NOYmdNXmbKs+ZXN55c2DCstHTZs9bCGpec3v9K8rPKd5sU+GDrG5nCEjx7KYHHzO5VBFsWt9PWx"
    "fGKGDYc9kzlT9Ek57YZKT4n1x038kLGtKJvc9vKUQfN2BFuqPLWw4I2j4qGXtDdfeokVv8SfOZuWljFGO9p2xjBSOaipal23OY8Y7zmtw3yzYDDOCeKttpjw"
    "bnHRSxJUW0ppclp5tlwllDvhHj9+vLVIbpzpiEtwbUmx8+dtWS84zSn7uybJ7Z7JNJydFoPIwF0iSyF9TPGfOYI+36YrYt2R4UlJbNP06adYJJF52nvaJm26"
    "tmnfPvRUoy/EJ5SUlR0cN54IH/h3wcUpHnpimXVHPStG3gV0gUmeKLWLVbGBLZQtibDaokqdjvKufu6RdX2r8KgYK48M38LPhZieV+CF6JD99jDJP4azf3Yp"
    "L1KaTnVcjn87fm/8UoS6+CnxnniL3OzTIb+0TQ0ShQRBOT6Sw4ehR4bdxjXtp9ps7ad79x5H7rWzLP1CYUnZ9SCuXzbeLCOuneDxOExgCRE2tiTMYrOXRoaX"
    "xxgctxr82qMsSkToFqvyPLzgsO63cWJWLpBKVnVe2pnSWeIP8d8iJ5eGF8mZlSzO42r0vy6auhX6S9HghUteLHLPzRzoCRWeLuFdutvc9pjcJZBktXWNXpKs"
    "2tJLUzPLewWV4xfSOLlUBGfX5LQtPc+loyp0t+WgLqTvj0tM6VWkawOpwzfpQ9qNKiEf196oFsMSE/VSFUGaodwtS7yjflwP7JHs1xDtrF7aFlna3WCEJzbO"
    "YetuD18CiShdzJIk1ZZWmpJRnhMs3UW5+bcnsmtS6pa0SFTybi/EmtP22xNcfsE6V3Oqh29UdKNe8IwqpjNdl/XUqboDb33HBL4Bpis0xkvw2BT4u8otpkiF"
    "RYLFrq/IymUbaRzTmZaBrvWdCxfYmgsXTFfwkHvCzFEu+coohX6vAs7YhfHM60SL22+MVSErogqCYUXUJo2xSkOsvaAXU++Rrypq+SxeO99iuqLJN/Fbt2Gq"
    "d5uu4tzwsCc0OirWLi2cWrvaX2cJ0kYFS/BEpVjTo1kUdLWFWOK7Lk2yLA1JJ+Om0np8pGHglKyq5JFp0/79A/ykEz/pCAY/d/utmoZGhNpDHaGRoVHW6NCY"
    "sNgwsmYaER+REJEYkRSRbE3z2zW90aJpfEx8bDxZNE2OT05ITkxOSk7umtZdDY8J5x2tm/YJNnDaJz9a1dd4Nd5PmHskuLLX8NnjMoZmDXBm2TOy5EnmYFNy"
    "Gle6FuWppmjTrOVd4rLCI4r6q0gvi5F7/iiXtA3+GmDfvgYE1oDAGhBYA1FprO0/jrRo52UFMAumuhJrYCGmqkKpx6qAiRuWflv0cm1pL86ORn49UWRrVyFL"
    "u4qs4l6KFSs5Spr+bZvOCv5Lmv6VGW3ZIut6L+Y0CnOywVhPmIJzjZts/7bkHXff0rJvYkfLvpSjuZell7WXLfwedoOV39a9jzunDB8+xfm4fdfGjbtMVwYW"
    "FQ1ctlJarG7djHxcNe4FlycCFGG2sJHidsGFyWwYiw3YipU6K1LoQY7U21cC2kubfmJqFkxtipGatBcr5WdtabKM+RPtJa2XNh+qjlOXm4eQrSWzO82dJTch"
    "C/5Xly8oKvpDEbkF5iGXF+BxOfibH7v+zYr+7VX7Fz8BS3Jsj/GtSsCa3M1f/HRMw/je52ltN5nYuIvN179RGd32sm5lw/jeRz5zmYiSMkWuCrlp3VXSDGKY"
    "26A5WNhggxbgYmUGrQTRJohjNQatQhJ7FH4EtThnXgj1MBPuhRkwH1yQDdOw7XVBHrgR8pGaiiFcUIxh5sM8dPVQBV6Yg6NbF9wJNRi+J1J3QDWCC8YE0ppH"
    "Z1X4X4Vx7kdciSFDvkWufQO5lmNO92NeszBODYaWfHgxznfLsQSpWRivAucSLsxpBtIytSqK4SWJXJhKDeI6DDMV052J4VwYvxZz99K1jumMpVTmIUe1GL7y"
    "FlddgesVxNU8TKuWcspD3vJxhhAczx+rRyCWrG06fGfIckVnB9Y+cJ9P1i2ehQV8w/Bc3s9HEBj8gZUDQzWbAIJN5Pl4XxTwAuC8Dx+E9O38DqSL+VSkK/lM"
    "xNW8GvEcPlffqwnl/zGWjFIyeHg5dJ22sL4a0u+tr5oN6dXe+TVYawpx6aM1Kp1i1CzqNKfVXT67qr4Gwud462fL94soBJDjoCp/pdDS1gdD3rH1hYvMJXMn"
    "roH2o3XINz1xzD0A+SmGn2A38zTCIPgFbIfbYS/CHdCMUIySv426JmUvgVMIpXAGYTD8EWEIfAz/g/JcZCEwhoWxFJjLMlk3WMnyWH9Yw4rYQNjAitkQeJJ5"
    "mReeZTPYTGhi1Ww+/IwtZothO3uGPQM7WBNrghfZZrYZdrLX2OvwEjvGjsFu9gH7Pexhn7BPYC/7C/sLvML+xi7APnaZ/R1eZf9k/4SD7Ev2JXJqQnli0NGb"
    "d+iy0fXEvv8O5SFg2kiJ2/YQXitx6+8R/4r37AQS+CI+mM3n2TybPSiqeQyPYUvZo/w2tlZs5R6xVUxnT/Dh7Gn2M7ZNLGY72V7eIMr5PvZLUczeIPoL9htR"
    "LsrZUfaeOCCK0f8Ev8T+yP7EPmUXxQr+JvuH2MquYhxNHOAKD+F2mQ+fRLkvwrxTebb4MXIzCfMs4LeJavyfxD18MB/Ox/DxYjGeVfJZCHX8foyxXETyVbyB"
    "b+SbxAK+GfMs47/gu8QOsUfUIw8Sivk+3szfFEnIQQt/l3+AcIqf5X8VC0Qc/2/+V36Jf4FwTYBQRZiIFHEYNh0lPiByhJv++4oiTPvHogzPdhiuXEwUU5DD"
    "6egOYG4y3AKxWKzAvFeLRvGUaKKQe8QBYMJquox4K+G5ErNFRNdKzN8iehDhLhIr08n/E8Kfks9EinWJ8GS1F/r0knXKXyR8l8RsNYU/QT5NEot9RJdLrGQR"
    "fYhSmEThJ1OYx8nnQco9hvAuSmcf4WPk8y7ha4RTCa+jq68RHUf4K8ITCLuJ58+JdhCdTrSLYo0iOl5Pgbg6TTRpqSBZeDLh3xE+R3gK4ScJtxB+guTqT/RP"
    "KO6zRD9C+FXCE0nSSVRikynfB8l/CHFVQrHeJv/HiL5KtF5i0RTGbPocfSg8P0hxP6KrVDuKidKvJPo6YYXC/JbSGUeYcuGllD6lyTdQCgWEKwi/QCE/pDB6"
    "7Z8i+id6rSHmRgvHQ+yytQtZG7qW+r9ODu1DbDln+7b5JkjqOx+Z5DLbPXxe3yHffb5tSBXdHNx3UHcdfEugXrpbZeLb7WtE3Ajf5+h1E7/f/RhmuK9NwTf7"
    "2yfoO6s77aDvkPahr9Hn7DTUKim7UQIPI95EdKN+DWE3wSbI1DCUtvtWORnU96lf8JUZ/9t0F5xi+9kNWHJ6TD/XIaAnnWiDttt3UPvU50Xq0C04uK+jzmjd"
    "0DkNmTKlXHp+gRjyq9yDN+vZNx/aKt9ZbRVpZGecHOu0ZDP1a0FX+2terBPvD9C4r7/fgrnYFqBucX+0h/gWtb3th7GnndU+1I6hPns7u/+0q9pl7TJRl33J"
    "0mGOyT4b5Xy3r8iX6/Ng+zFQhtRdgK9D/57i0676ZqPbJnWqoybrJYi8nw3cYwfb6xr9/SDbsGRdR3wTZMuJLV6n5dbe2qE2dszroB86+E/4upayow4G53TD"
    "NUNPcNr3Id5hZVi2naRHEpT4qeAWDOUtCcBseV/oPcXNZfb/f3ydLsja+579RPCxDl3Ft+Tm2NfUCrYJN7a6sgy1H16CFYFWZ0K7xvxbyvZh3f3b0vPeqi39"
    "nun52/ub+qCb77DvlK7zhrYvM9Dr36IV+Q4tjuzZPvXJHmvTD2m3Ommbb9mz3HIkx6AIwnH+l4Yz2gzIwhFhLvTAWXVvyIN8KIA+0BcKoR/0h9tw7luMM9jh"
    "MBbGwXiYCEthGSyHR2AFPAoroRGegA2wEZ6Ep3Bm/AxsgmehCZ6DzbAFtsILsA1+Dr+Gt7gFZ26RPJrH4Jg0B3NORR7SEDgt3grkIgNHqFkIJuQmG1TkKBfM"
    "yFUP2nvKDVbkrjfOw/MQQpHLfJy1FyDYkNs+KE1fhAjkuhDsyHk/nLv3R4hECW6DKJRiAESjJMXgRGmG4Bx4OEIsSjVWWoFD6ILSjcf5/kSEeJRyBXL4KEI0"
    "SrkSOWxEUFDap5ATuQqQgNI2YY7PIUShvD/HlH+NEA9vIcSjvHZIRJkjIQnljoZkOXOFJJS4EHm2GSufHFOIwNTjMT2FysVEJaJCdwQzSW4hOa0kZwjJGUpy"
    "hpGcNpIznOSMIAntUILggMEIkTAUIQpGIETDKAQnyRwD5Qix2IJU3FJ+E8mfQPKrJLmFJE8kyUNJ8giUfDNKtQXBjjX+c6R/gZAM2xEcsAPBBS8iRMJOeAnp"
    "fQgpsB/BCQfgl0jLFZRU+BVCGryGEAevwxtIB5emgzsgnUozgzu5EzKpNLOMtaIjcBGiaa3oQW+9dyo0e+vn1EDz1HrvTGie5q2Zh3hGVT1iuZK04t6qWqRp"
    "PelnM7w1GGZG1VT0me2t8UJztbfWJfH8Gtg5xzt/BjTXzJY+tfd650Bz/X01GHL+9Jp7Ec+Q6QetRWHtjhhW4gL72DHF8pmsfy2KB61SQYdVKnmIadPm1EF0"
    "9cx7vdC1unaaXGn0X2NGOLm6FYJl+Cbj8mMUfV6HpZpJINftFsBq8h0Kw1g2y2F3sQo2jslnoTZawxLwIwQBpQiC7gIBdyIIGQNjDkcdEXAXgsD6fwrx0/A8"
    "CEwrG+erOSyH1sbG0wqdYvCkr9YJ8mHGmiAY62xyZU1lM2U4JoJW2/rSvwn1Nxq1KxWy+VziZwSvo/+hvBbTHcHl/nND+RzEQyivIYF0Oeq7Am9jvb9Nq42K"
    "X+b/BTYp48k="
)


STATUS_REFRESH_BUTTON = _tr("🔄 Обновить статус", "🔄 Refresh status")
SECTION_HOME_BUTTON = _tr("⌂ На главную", "⌂ Home")
SUB_RENEW_BUTTON = _tr("💳 Продлить подписку", "💳 Renew subscription")
SECTION_DIAGNOSTICS_BUTTON = _tr("🔎 Диагностика", "🔎 Diagnostics")


def _section_keyboard(uid, section):
    rows = [[_kbutton(OPEN_BUTTON_TEXT, "success")]]
    if section == "status":
        rows.append([KeyboardButton(STATUS_REFRESH_BUTTON), KeyboardButton(SECTION_HOME_BUTTON)])
    else:
        rec = subs["users"].get(str(uid)) or {}
        if uid != OWNER_ID and not rec.get("free"):
            rows.append([KeyboardButton(SUB_RENEW_BUTTON if sub_active(uid) else SUB_BUY_BUTTON_TEXT)])
        rows.append([KeyboardButton(STATUS_BUTTON_TEXT), KeyboardButton(SECTION_HOME_BUTTON)])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True, one_time_keyboard=False,
                               is_persistent=True, input_field_placeholder=_tr("Выбери действие кнопками ниже", "Choose an action below"))


def _status_gate_info():
    snapshot = dict(_health_state)
    state = snapshot.get("state", "unknown")
    checked = snapshot.get("checked_at", 0)
    if checked:
        age = max(0, int(time.monotonic() - checked))
        stamp = _tr("Проверено только что", "Checked just now") if age < 1 else _tr("Проверено {} сек. назад", "Checked {} sec ago").format(age) if age < 60 else _tr("Последняя проверка: {} мин. назад", "Last checked {} min ago").format(age // 60)
    else:
        stamp = _tr("Проверка ещё не выполнена", "No checks yet")
    if not health_is_fresh(snapshot) or state == "unknown":
        return dict(title=_tr("Проверяем состояние", "Checking status"), tone="amber",
                    hint=_tr(
                        "Нет свежего подтверждения готовности. Обнови статус.",
                        "No recent status. Refresh to check readiness.",
                    ), checked=stamp)
    inconsistent = any(snapshot.get(k) is False for k in ("emulator", "booted", "running", "focused", "screen_verified"))
    ready = state == "ready" or (state == "ready_limited" and ALLOW_COORDINATE_FALLBACK)
    if ready and not inconsistent:
        if _open_attempt["uid"] is not None:
            return dict(title=_tr("Обрабатывается запрос", "Processing request"), tone="blue", hint=_tr("Пожалуйста, подожди немного.", "Please wait a moment."), checked=stamp)
        return dict(title=_tr("Можно открывать ворота", "Ready to open the gate"), tone="green", hint=_tr("Кнопка внизу отправит команду открытия.", "Tap the button below to send the open command."), checked=stamp)
    waiting = state in ("loading", "recovering", "android_not_ready")
    return dict(title=_tr("Временно недоступны", "Temporarily unavailable"), tone="amber" if waiting else "red",
                hint=_tr("Восстанавливаем связь. Попробуй немного позже.", "Reconnecting. Please try again later.") if waiting else _tr(
                    "Сейчас открыть ворота через бота не получится. Попробуй позже.",
                    "The bot can’t open the gate right now. Please try again later.",
                ), checked=stamp)


def _status_subscription_info(uid):
    a = _access_editorial(uid)
    lines = [a["summary"]]
    if a["remaining"]:
        lines.append(_tr("Осталось · ", "Time left · ") + a["remaining"])
    if a["review"]:
        lines.append(_tr("Платёж на проверке", "Payment under review"))
    return dict(title=a["heading"], tone="green" if a["active"] and a["state"] != "unknown" else "amber", lines=lines)




async def section_home_button(update, context):
    uid = update.effective_user.id
    if uid in blocked_users or uid not in allowed_users:
        return
    await _show_home(update, context)


async def pay_button(update, context):
    user = update.effective_user
    if user.id in blocked_users or user.id not in allowed_users:
        return
    if _subs_broken["v"] or user.id == OWNER_ID or (subs["users"].get(str(user.id)) or {}).get("free"):
        await sub_button(update, context)
        return
    configured = await deliver_pay_screen(context.bot, update.effective_chat.id, user.id, update=update)
    if not configured:
        await _notify_owner_html(context.bot, _tr(
            "⚠️ {} хочет оплатить подписку, но реквизиты не заданы.",
            "⚠️ {} wants to pay for a subscription, but payment details are missing.",
        ).format(display_name_html(user.id)))


async def diagnostics_button(update, context):
    uid = update.effective_user.id
    if uid != OWNER_ID:
        return
    await reply_clean(update, context, build_diagnostics_text(uid), parse_mode=ParseMode.HTML,
                      reply_markup=_section_keyboard(uid, "status"))

_UI_STYLE_KEY = hashlib.sha256((_UI_HERO + _UI_FONT_REGULAR + _UI_FONT_BOLD).encode()
    + _ui_render.__code__.co_code + repr(_ui_render.__code__.co_consts).encode()).hexdigest()[:16]

def main():
    print("=" * 50)
    print(_tr("  GateBridge — ворота «{}»", "  GateBridge — gate “{}”").format(GATE_NAME))
    print(_tr("  Для остановки нажми Ctrl+C в этом окне", "  Press Ctrl+C in this window to stop"))
    print("=" * 50)

    # Если бот стартует сразу после включения компьютера (автозагрузка),
    # LDPlayer сам по себе может быть ещё не запущен. Проверяем и поднимаем
    # его перед тем, как начать слушать Telegram — иначе первое открытие
    # ворот после перезагрузки просто упадёт с ошибкой adb.
    emulator_was_down = not is_emulator_up()
    detect_start_reason(emulator_was_down)
    if emulator_was_down:
        log.info("LDPlayer не запущен — поднимаю перед стартом бота...")
        ok, msg = launch_ldplayer_and_wait()
        if ok:
            log.info("LDPlayer готов, продолжаю запуск бота.")
            _startup_info["ld"] = "started"
        else:
            log.error("Не удалось поднять LDPlayer автоматически: %s", msg)
            log.error("Бот всё равно запустится — можно поднять эмулятор вручную "
                       "или командой /restartld из Telegram.")
            _startup_info["ld"] = "failed"
    else:
        log.info("LDPlayer уже запущен, пропускаю авто-старт эмулятора.")
        _startup_info["ld"] = "already"

    builder = ApplicationBuilder().token(BOT_TOKEN).concurrent_updates(ResponsiveUpdateProcessor())
    try:
        # По умолчанию httpx закрывает простаивающее соединение через 5 с — каждый ответ после паузы
        # платил за новое TLS-рукопожатие с Telegram. Держим соединения тёплыми.
        import httpx
        from telegram.request import HTTPXRequest
        limits = httpx.Limits(max_connections=32, max_keepalive_connections=32, keepalive_expiry=120.0)
        builder = builder.request(HTTPXRequest(connection_pool_size=32, pool_timeout=5,
                                               httpx_kwargs={"limits": limits}))
    except Exception as error:
        log.warning("Не удалось настроить долгие соединения (%s), использую стандартные", error)
        builder = builder.connection_pool_size(32).pool_timeout(5)
    app = (builder.post_init(_post_init)
           .post_shutdown(miniapp_server.shutdown if miniapp_server else None).build())
    app.add_handler(TypeHandler(Update, log_all_updates), group=-1)
    if miniapp_server is not None:
        app.add_handler(CommandHandler("miniapp", miniapp_server.menu_command))
    app.add_handler(CommandHandler("chatstyle", chat_style_command))
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("history", history_cmd))
    app.add_handler(CommandHandler("stats", stats_open))
    app.add_handler(CommandHandler("whoami", whoami))
    app.add_handler(CommandHandler("adduser", adduser))
    app.add_handler(CommandHandler("removeuser", removeuser))
    app.add_handler(CommandHandler("users", list_users))
    app.add_handler(CommandHandler("admin", admin_open))
    app.add_handler(CommandHandler("restartld", restart_ld))
    app.add_handler(CommandHandler("restart", restart_bot))
    app.add_handler(CommandHandler("sub", sub_cmd))
    app.add_handler(CommandHandler("setpay", setpay_cmd))
    app.add_handler(CommandHandler("setqr", setqr_cmd))
    app.add_handler(CommandHandler("setprice", setprice_cmd))
    app.add_handler(CommandHandler("paytest", paytest_cmd))
    app.add_handler(CommandHandler("shortcut", shortcut_cmd))
    app.add_handler(CommandHandler("setgate", setgate_cmd))
    app.add_handler(CommandHandler("weekly", weekly_cmd))
    app.add_handler(MessageHandler(filters.Regex(f"^{re.escape(OPEN_BUTTON_TEXT)}$"), handle_open_button))
    app.add_handler(MessageHandler(filters.Regex(f"^{re.escape(STATUS_BUTTON_TEXT)}$"), status))
    app.add_handler(MessageHandler(filters.Regex(f"^{re.escape(ADMIN_BUTTON_TEXT)}$"), admin_open))
    app.add_handler(MessageHandler(filters.Regex(f"^{re.escape(MOD_BUTTON_TEXT)}$"), mod_open))
    app.add_handler(CommandHandler("mod", mod_open))
    app.add_handler(MessageHandler(filters.Regex(f"^{re.escape(STATS_BUTTON_TEXT)}$"), stats_open))
    app.add_handler(MessageHandler(filters.Regex(f"^{re.escape(SUB_BUTTON_TEXT)}$"), sub_button))
    app.add_handler(MessageHandler(filters.Regex(f"^{re.escape(SUB_BUY_BUTTON_TEXT)}$"), pay_button))
    app.add_handler(MessageHandler(filters.Regex(f"^{re.escape(SUB_RENEW_BUTTON)}$"), pay_button))
    app.add_handler(MessageHandler(filters.Regex(f"^{re.escape(STATUS_REFRESH_BUTTON)}$"), status))
    app.add_handler(MessageHandler(filters.Regex(f"^{re.escape(SECTION_HOME_BUTTON)}$"), section_home_button))
    app.add_handler(MessageHandler(filters.Regex(f"^{re.escape(SECTION_DIAGNOSTICS_BUTTON)}$"), diagnostics_button))
    app.add_handler(MessageHandler(filters.User(OWNER_ID) & (filters.Document.ZIP | filters.Document.FileExtension("zip")),
                                   handle_backup_file))
    app.add_handler(MessageHandler(filters.User(OWNER_ID) & filters.Document.FileExtension("py"), handle_code_file))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.IMAGE, handle_receipt))
    app.add_handler(MessageHandler(filters.LOCATION, handle_location))
    app.add_handler(CallbackQueryHandler(ui_callback, pattern="^ui:"))
    app.add_handler(CallbackQueryHandler(pay_callback, pattern="^pay(now|have|cancel|ok|no|nav)"))
    app.add_handler(CallbackQueryHandler(ack_callback, pattern="^ack$"))
    app.add_handler(CallbackQueryHandler(screen_callback, pattern="^scr:"))
    app.add_handler(CallbackQueryHandler(sub_callback, pattern="^sub:"))
    app.add_handler(CallbackQueryHandler(mod_callback, pattern="^mod:"))
    app.add_handler(CallbackQueryHandler(stats_callback, pattern="^st:"))
    app.add_handler(CallbackQueryHandler(admin_callback, pattern="^adm"))
    app.add_handler(CallbackQueryHandler(request_callback, pattern="^req:"))
    app.add_handler(CallbackQueryHandler(cancel_open_callback, pattern="^cancelopen:"))
    app.add_handler(CallbackQueryHandler(near_callback, pattern="^near:open$"))
    app.add_error_handler(on_error)
    app.job_queue.run_repeating(check_app_alive, interval=APP_CHECK_INTERVAL, first=APP_CHECK_INTERVAL)
    app.job_queue.run_repeating(heartbeat_job, interval=60, first=60)
    app.job_queue.run_repeating(payments_job, interval=PAYMENTS_POLL_INTERVAL, first=15)
    app.job_queue.run_repeating(subscription_job, interval=SUBS_JOB_INTERVAL, first=30)
    app.job_queue.run_repeating(backup_job, interval=3600, first=120)
    app.job_queue.run_repeating(weekly_summary_job, interval=1800, first=120)
    app.job_queue.run_repeating(_keepalive_job, interval=40, first=20)

    # Ловит только ожидаемый ввод (например ID при "Добавить по ID"),
    # поэтому регистрируется последним и не мешает остальным кнопкам.
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_pending_admin_input))
    # Всё остальное (неизвестные команды, стикеры, голосовые, чужие файлы) — просто стираем из чата.
    app.add_handler(MessageHandler(filters.ALL, _delete_stray_message))

    log.info("Бот запускается... (сбрасываю webhook и застрявшие апдейты)")
    app.run_polling(drop_pending_updates=True)
    log.info("Бот остановлен.")
    mark_stop(_tr(
        "штатная остановка (Ctrl+C) — бот перезапущен циклом",
        "normal shutdown (Ctrl+C) — restarted by the bot loop",
    ))


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException as _e:
        # Раньше трейс терялся вместе с окном — теперь пишем в bot.log и запоминаем причину,
        # чтобы после перезапуска бот сказал владельцу, чем именно упал.
        log.critical("Бот упал: %s", _e, exc_info=True)
        record_crash(_e)
        raise
