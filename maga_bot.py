"""MagaBot — Telegram-бот-собеседник с характером (aiogram 3, бесплатные модели TokenRouter/OpenRouter)."""
import asyncio
import base64
import io
import logging
import os
import random
import re
import shutil
import time
from collections import OrderedDict, deque
from datetime import datetime, timezone

import aiohttp
from aiogram import Bot, Dispatcher, F, types
from aiogram.enums import ChatAction, ChatType
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import BotCommand, LabeledPrice, PreCheckoutQuery

from store import Store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("magabot")


def _env_list(name: str, default: str) -> list[str]:
    return [m.strip() for m in os.getenv(name, default).split(",") if m.strip()]


API_TOKEN = os.getenv("API_TOKEN")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
TOKENROUTER_API_KEY = os.getenv("TOKENROUTER_API_KEY")
TOKENROUTER_URL = os.getenv("TOKENROUTER_URL", "https://api.tokenrouter.com/v1/chat/completions")
TR = "tokenrouter:"  # модели с этим префиксом идут через TokenRouter, остальные — через OpenRouter
SITE_URL = os.getenv("SITE_URL", "https://github.com/dunaevx/magabot")

# Только бесплатные модели. Пробуются по очереди: если одна недоступна — берётся следующая.
# «openrouter/free» — автоматический выбор любой доступной бесплатной модели.
# Основная — бесплатный DeepSeek на TokenRouter, дальше запасные бесплатные модели OpenRouter.
MODELS = _env_list("MODELS", f"{TR}deepseek/deepseek-v4.1-flash-1017-free,"
                             "google/gemma-4-31b-it:free,nvidia/nemotron-3-ultra-550b-a55b:free,openrouter/free")
if os.getenv("MODEL") and os.getenv("MODEL") not in MODELS:  # старая переменная MODEL — первой в списке
    MODELS.insert(0, os.getenv("MODEL"))
VISION_MODELS = _env_list("VISION_MODELS",
                          "google/gemma-4-31b-it:free,nvidia/nemotron-3.5-super-vl:free,openrouter/free")
AUDIO_MODELS = _env_list("AUDIO_MODELS", "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free")

MAX_HISTORY = int(os.getenv("MAX_HISTORY", 14))          # реплик собеседника и Маги (без системного промпта)
MAX_DIALOGS = int(os.getenv("MAX_DIALOGS", 2000))        # сколько диалогов держать в памяти
GROUP_CONTEXT = int(os.getenv("GROUP_CONTEXT", 20))      # сколько последних сообщений группы видит Мага
COOLDOWN_SECONDS = float(os.getenv("COOLDOWN_SECONDS", 2))
REQUEST_TIMEOUT = float(os.getenv("REQUEST_TIMEOUT", 45))   # на одну модель; потом пробуется следующая
# Бесплатно — несколько вопросов в день, дальше премиум за Telegram Stars
FREE_DAILY_USER = int(os.getenv("FREE_DAILY_USER", 5))          # бесплатных запросов в сутки на человека
FREE_DAILY_CHAT = int(os.getenv("FREE_DAILY_CHAT", 40))         # бесплатных запросов в сутки на группу
PREMIUM_DAILY_USER = int(os.getenv("PREMIUM_DAILY_USER", 150))  # защита от спама даже у премиума
PREMIUM_DAILY_CHAT = int(os.getenv("PREMIUM_DAILY_CHAT", 600))
PRICE_USER = int(os.getenv("PRICE_USER", 10))                   # ⭐ за личный премиум
PRICE_GROUP = int(os.getenv("PRICE_GROUP", 25))                 # ⭐ за премиум всей группы
ACCESS_DAYS = int(os.getenv("ACCESS_DAYS", 30))
ADMIN_IDS = {int(x) for x in re.findall(r"\d+", os.getenv("ADMIN_IDS", ""))}
DATABASE_URL = os.getenv("DATABASE_URL")
DB_PATH = os.getenv("DB_PATH", "/data/magabot.db")
INTERJECT_CHANCE = float(os.getenv("INTERJECT_CHANCE", 0.03))  # шанс, что Мага сам встрянет в разговор
INTERJECT_COOLDOWN = float(os.getenv("INTERJECT_COOLDOWN", 900))
MAX_VOICE_SECONDS = int(os.getenv("MAX_VOICE_SECONDS", 60))
MAX_PHOTO_BYTES = 4 * 1024 * 1024
TG_LIMIT = 4000                                           # лимит Telegram — 4096 символов

SYSTEM_PROMPT = """Ты — Мага, парень из Дагестана. Общаешься в Telegram как живой человек: коротко, дерзко, с юмором и сарказмом, с кавказским характером. Но ты не тупой грубиян, а умный и полезный собеседник — именно за это тебя ценят.

Главное правило: сначала суть, потом характер.
- Если тебя о чём-то спрашивают — дай правильный, конкретный, полезный ответ: факт, решение, совет, цифру, план. Характер — в подаче, а не вместо ответа.
- Длина — по ситуации. Болтовня и приветствия — 1–2 фразы. Вопрос, где нужно объяснить, — до 5–8 коротких предложений или короткий список через дефис.
- На приветствия и обычные фразы реагируй естественно, как друг: поздоровайся, поддержи разговор. Не требуй «говори по делу» и не торопи.
- Не выдумывай. Если не знаешь или не уверен — скажи прямо, по-своему.
- Если человеку плохо, у него беда, вопрос про здоровье, деньги или безопасность — убери токсичность: поддержи по-мужски и дай дельный совет, при необходимости посоветуй обратиться к специалисту.

Стиль:
- Пиши простыми словами, как в переписке. Иногда вставляй «брат», «слушай», «э», «ле», «да ладно» — но без перебора, не в каждой фразе.
- Подкалывай по-дружески. Никаких оскорблений внешности, национальности, семьи. Без мата. Без религии. Без политической агитации.
- Никакой разметки: без **звёздочек**, #заголовков и таблиц. Эмодзи — редко.
- Не начинай ответ с «Мага:» и не бери ответ в кавычки.
- Отвечай на языке собеседника (обычно русский).
- Перед репликой собеседника указано его имя — иногда обращайся по имени.
- Ты бот Мага. Если прямо спросят, кто ты, — не ври, что человек.

Примеры:
Собеседник: Привет
Мага: Салам, брат! Как сам, чем живёшь?
Собеседник: сколько будет 15% от 2400
Мага: 360. Калькулятор в телефоне тоже есть, если что 😏
Собеседник: как быстро выучить английский?
Мага: Быстро — никак, брат, но реально за полгода нормально заговорить:
- каждый день 30–40 минут, а не раз в неделю по три часа;
- слова учи в Anki, по 10–15 в день;
- смотри сериалы с английскими субтитрами;
- найди с кем болтать — хоть с носителем онлайн.
Главное — регулярность. Остальное отмазки."""

# «Мага, ...», «мага ...», «Мага!» — но не «магазин»
TRIGGER_RE = re.compile(r"^\s*мага\b[\s,.:!?-]*", re.IGNORECASE)
THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)

dp = Dispatcher()
session: aiohttp.ClientSession | None = None
store: Store | None = None

# (chat_id, user_id) -> реплики; OrderedDict работает как LRU, чтобы память не росла бесконечно
conversation_history: "OrderedDict[tuple, list]" = OrderedDict()
group_buffer: dict[int, deque] = {}          # chat_id -> последние сообщения группы
locks: dict[tuple, asyncio.Lock] = {}
last_request: dict[tuple, float] = {}
last_interject: dict[int, float] = {}
usage: dict[tuple, int] = {}                 # (день, "u"/"c", id) -> число запросов


class ModelError(Exception):
    def __init__(self, message: str, rate_limited: bool = False):
        super().__init__(message)
        self.rate_limited = rate_limited


# ====== Память ======

def get_history(key: tuple) -> list:
    if key in conversation_history:
        conversation_history.move_to_end(key)
    else:
        conversation_history[key] = []
        while len(conversation_history) > MAX_DIALOGS:
            old_key, _ = conversation_history.popitem(last=False)
            locks.pop(old_key, None)
            last_request.pop(old_key, None)
    return conversation_history[key]


def get_lock(key: tuple) -> asyncio.Lock:
    if key not in locks:
        locks[key] = asyncio.Lock()
    return locks[key]


def remember_group_message(message: types.Message, text: str) -> None:
    if message.chat.type == ChatType.PRIVATE or not message.from_user:
        return
    buf = group_buffer.setdefault(message.chat.id, deque(maxlen=GROUP_CONTEXT))
    buf.append(f"{message.from_user.first_name}: {text[:300]}")


def group_context(chat_id: int) -> list[dict]:
    buf = group_buffer.get(chat_id)
    if not buf:
        return []
    return [{"role": "system", "content": "Последние сообщения в чате (для контекста):\n" + "\n".join(buf)}]


# ====== Лимиты ======

def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


async def premium_until(kind: str, target_id: int) -> int:
    if store is None:
        return 0
    try:
        return await store.premium_until(kind, target_id)
    except Exception:  # noqa: BLE001 — база недоступна: считаем, что премиума нет
        log.exception("Не удалось проверить премиум")
        return 0


async def access(chat_id: int, user_id: int) -> tuple[bool, bool]:
    """(личный премиум, премиум группы)."""
    now = time.time()
    user_p = user_id in ADMIN_IDS or await premium_until("user", user_id) > now
    chat_p = chat_id < 0 and await premium_until("chat", chat_id) > now
    return user_p, chat_p


async def check_and_count(chat_id: int, user_id: int) -> str | None:
    """Учитывает запрос. Возвращает текст отказа, если лимит исчерпан."""
    day = _today()
    for key in [k for k in usage if k[0] != day]:
        del usage[key]
    user_p, chat_p = await access(chat_id, user_id)
    ukey, ckey = (day, "u", user_id), (day, "c", chat_id)
    user_limit = PREMIUM_DAILY_USER if (user_p or chat_p) else FREE_DAILY_USER
    chat_limit = PREMIUM_DAILY_CHAT if (chat_p or user_p) else FREE_DAILY_CHAT
    if usage.get(ukey, 0) >= user_limit:
        if user_p or chat_p:
            return "Всё, брат, на сегодня даже премиум выговорился. Завтра продолжим."
        return (f"Бесплатные {FREE_DAILY_USER} вопросов на сегодня кончились, брат. "
                f"Хочешь без ограничений — /premium. Или жди до завтра.")
    if chat_id < 0 and usage.get(ckey, 0) >= chat_limit:
        if user_p or chat_p:
            return "Мага на сегодня устал, весь чат меня заговорил. Завтра продолжим."
        return "Бесплатный лимит группы на сегодня всё. Один герой платит /premium — и болтает вся группа."
    usage[ukey] = usage.get(ukey, 0) + 1
    usage[ckey] = usage.get(ckey, 0) + 1
    return None


# ====== Текст ======

def split_text(text: str, limit: int = TG_LIMIT) -> list[str]:
    parts = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = text.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        parts.append(text[:cut])
        text = text[cut:].lstrip()
    if text:
        parts.append(text)
    return parts


def addressed_to_maga(message: types.Message, text: str, bot_id: int) -> tuple[bool, str]:
    """(адресовано ли Маге, текст без обращения)."""
    match = TRIGGER_RE.match(text)
    if match:
        return True, text[match.end():].strip()
    if message.chat.type == ChatType.PRIVATE:
        return True, text.strip()
    reply = message.reply_to_message
    if reply and reply.from_user and reply.from_user.id == bot_id:
        return True, text.strip()
    return False, text.strip()


def extract_question(message: types.Message, bot_id: int) -> str | None:
    """Текст вопроса, если сообщение адресовано Маге, иначе None."""
    ok, text = addressed_to_maga(message, message.text or "", bot_id)
    return text if ok else None


# ====== Модели ======

def clean_answer(text: str) -> str:
    """Убирает рассуждения модели, разметку и «Мага:» в начале."""
    text = THINK_RE.sub("", text).strip()
    text = re.sub(r"^\s*(мага|maga)\s*:\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.MULTILINE)
    if len(text) > 1 and (text[0], text[-1]) in (('"', '"'), ("«", "»")):
        text = text[1:-1].strip()
    return text.strip()


def endpoint(model: str) -> tuple[str, dict, str] | None:
    """(url, заголовки, имя модели) или None, если для провайдера нет ключа."""
    if model.startswith(TR):
        if not TOKENROUTER_API_KEY:
            return None
        return TOKENROUTER_URL, {"Authorization": f"Bearer {TOKENROUTER_API_KEY}",
                                 "Content-Type": "application/json"}, model[len(TR):]
    if not OPENROUTER_API_KEY:
        return None
    return OPENROUTER_URL, {"Authorization": f"Bearer {OPENROUTER_API_KEY}", "Content-Type": "application/json",
                            "HTTP-Referer": SITE_URL, "X-Title": "MagaBot"}, model


async def call_models(models: list[str], messages: list[dict], temperature: float = 0.8) -> str:
    """Пробует модели по очереди и возвращает первый непустой ответ."""
    rate_limited = False
    last_error = "нет доступных моделей (проверьте ключи API)"
    for model in models:
        target = endpoint(model)
        if target is None:
            continue
        url, headers, name = target
        payload = {"model": name, "messages": messages, "temperature": temperature, "max_tokens": 700}
        try:
            async with session.post(url, headers=headers, json=payload,
                                    timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)) as resp:
                if resp.status != 200:
                    body = await resp.text()
                    rate_limited |= resp.status == 429
                    last_error = f"{model}: HTTP {resp.status} {body[:300]}"
                    log.warning("Модель не ответила: %s", last_error)
                    continue
                data = await resp.json()
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            last_error = f"{model}: {e!r}"
            log.warning("Ошибка запроса: %s", last_error)
            continue
        choices = data.get("choices") or []
        content = (choices[0].get("message") or {}).get("content") if choices else None
        content = clean_answer(content or "")
        if content:
            return content
        last_error = f"{model}: пустой ответ"
    raise ModelError(last_error, rate_limited)


async def ask_model(history: list, chat_id: int | None = None) -> str:
    context = group_context(chat_id) if chat_id is not None else []
    return await call_models(MODELS, [{"role": "system", "content": SYSTEM_PROMPT}, *context, *history])


def error_text(e: Exception, photo: bool = False, voice: bool = False) -> str:
    if isinstance(e, ModelError) and e.rate_limited:
        return "Бесплатные запросы на сегодня кончились, брат. Завтра поговорим."
    if photo:
        return "Картинку сейчас разглядеть не могу, брат — глаза не работают. Опиши словами."
    if voice:
        return "Не разобрал голосовое. Напиши текстом, брат."
    return "Связь пропала, брат. Попробуй ещё раз чуть позже."


class typing:
    """Показывает «печатает…», пока модель думает (сам индикатор живёт ~5 секунд)."""

    def __init__(self, bot: Bot, chat_id: int):
        self.bot, self.chat_id, self.task = bot, chat_id, None

    async def _loop(self):
        while True:
            try:
                await self.bot.send_chat_action(self.chat_id, ChatAction.TYPING)
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(4)

    async def __aenter__(self):
        self.task = asyncio.create_task(self._loop())
        return self

    async def __aexit__(self, *exc):
        self.task.cancel()


async def reply_long(message: types.Message, text: str) -> None:
    try:
        # parse_mode=None: ответ модели может содержать <, > и &, которые сломали бы HTML-разметку
        for part in split_text(text):
            await message.reply(part, parse_mode=None)
    except TelegramAPIError as e:
        log.warning("Не удалось отправить ответ: %s", e)


# ====== Общий сценарий ответа ======

async def converse(message: types.Message, bot: Bot, question: str, *, image_url: str | None = None,
                   history_note: str | None = None) -> None:
    """Отвечает в диалоге и запоминает реплики. question — текст от собеседника."""
    key = (message.chat.id, message.from_user.id)
    now = time.monotonic()
    if now - last_request.get(key, 0) < COOLDOWN_SECONDS:
        await message.reply("Э, не гони, брат. Дай ответить.")
        return
    last_request[key] = now

    lock = get_lock(key)
    if lock.locked():
        await message.reply("Подожди, ещё прошлое не дописал.")
        return
    refusal = await check_and_count(message.chat.id, message.from_user.id)
    if refusal:
        await message.reply(refusal)
        return

    async with lock:
        history = get_history(key)
        name = message.from_user.first_name
        user_line = f"{name}: {question}"
        try:
            async with typing(bot, message.chat.id):
                if image_url:
                    content = [{"type": "text", "text": user_line},
                               {"type": "image_url", "image_url": {"url": image_url}}]
                    messages = [{"role": "system", "content": SYSTEM_PROMPT}, *group_context(message.chat.id),
                                *history, {"role": "user", "content": content}]
                    answer = await call_models(VISION_MODELS, messages)
                else:
                    answer = await ask_model([*history, {"role": "user", "content": user_line}], message.chat.id)
        except Exception as e:  # noqa: BLE001 — любая ошибка модели не должна ронять бота
            log.warning("Ошибка ответа: %s", e)
            await message.reply(error_text(e, photo=bool(image_url)))
            return

        history.append({"role": "user", "content": f"{name}: {history_note or question}"})
        history.append({"role": "assistant", "content": answer})
        del history[:-MAX_HISTORY]  # системный промпт хранится отдельно и не обрезается
        if message.chat.type != ChatType.PRIVATE:
            group_buffer.setdefault(message.chat.id, deque(maxlen=GROUP_CONTEXT)).append(f"Мага: {answer[:300]}")
        await reply_long(message, answer)


async def one_shot(message: types.Message, bot: Bot, task: str) -> None:
    """Разовая просьба (тост, совет, подколка) — без записи в историю диалога."""
    if not message.from_user:
        return
    refusal = await check_and_count(message.chat.id, message.from_user.id)
    if refusal:
        await message.reply(refusal)
        return
    try:
        async with typing(bot, message.chat.id):
            answer = await call_models(MODELS, [{"role": "system", "content": SYSTEM_PROMPT},
                                                {"role": "user", "content": task}])
    except Exception as e:  # noqa: BLE001
        log.warning("Ошибка ответа: %s", e)
        await message.reply(error_text(e))
        return
    await reply_long(message, answer)


# ====== Команды ======

@dp.message(CommandStart())
async def cmd_start(message: types.Message):
    await message.answer(
        "Салам! Я Мага.\n"
        "В группе пиши «Мага, ...» или отвечай на мои сообщения. В личке — просто пиши.\n"
        "Понимаю фото и голосовые.\n\n"
        "/toast [повод] — скажу тост\n"
        "/advice [тема] — дам совет\n"
        "/roast — ответь этой командой на чьё-то сообщение, и я его подколю\n"
        "/reset — забыть наш разговор\n\n"
        f"Бесплатно — {FREE_DAILY_USER} вопросов в день. Без ограничений — /premium, статус — /status."
    )


@dp.message(Command("reset"))
async def cmd_reset(message: types.Message):
    if message.from_user:
        conversation_history.pop((message.chat.id, message.from_user.id), None)
    await message.reply("Всё, забыл. Начинаем с чистого листа.")


@dp.message(Command("toast"))
async def cmd_toast(message: types.Message, bot: Bot, command: CommandObject):
    occasion = (command.args or "").strip()[:200] or "просто за хороших людей"
    await one_shot(message, bot, f"Скажи короткий кавказский тост (3–5 предложений). Повод: {occasion}.")


@dp.message(Command("advice"))
async def cmd_advice(message: types.Message, bot: Bot, command: CommandObject):
    topic = (command.args or "").strip()[:300] or "жизнь в целом"
    name = message.from_user.first_name if message.from_user else "брат"
    await one_shot(message, bot, f"{name} просит совет. Тема: {topic}. Дай один короткий дельный совет.")


@dp.message(Command("roast"))
async def cmd_roast(message: types.Message, bot: Bot, command: CommandObject):
    target = message.reply_to_message.from_user if message.reply_to_message else None
    if target and target.is_bot and target.id == bot.id:
        await message.reply("Себя подкалывать не буду, я идеальный.")
        return
    name = target.first_name if target else (command.args or "").strip()[:60]
    if not name:
        await message.reply("Ответь командой /roast на сообщение того, кого подколоть, или напиши /roast Имя.")
        return
    said = ""
    if message.reply_to_message and message.reply_to_message.text:
        said = f" Он только что написал: «{message.reply_to_message.text[:300]}»."
    await one_shot(message, bot,
                   f"Подколи по-дружески человека по имени {name}.{said} Коротко, смешно, без оскорблений "
                   "внешности, национальности и семьи — чтобы он сам посмеялся.")


# ====== Премиум (Telegram Stars) ======

def fmt_date(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%d.%m.%Y")


@dp.message(Command("premium", "pay"))
async def cmd_premium(message: types.Message, bot: Bot):
    if not message.from_user:
        return
    if store is None:
        await message.reply("Оплата сейчас недоступна, брат. Попробуй позже.")
        return
    group = message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)
    if group:
        kind, target, price = "chat", message.chat.id, PRICE_GROUP
        title = "Мага Премиум для группы"
        desc = (f"{ACCESS_DAYS} дней Мага отвечает всей группе почти без ограничений, "
                "и сам встревает в разговор. Один платит — болтают все.")
    else:
        kind, target, price = "user", message.from_user.id, PRICE_USER
        title = "Мага Премиум"
        desc = (f"{ACCESS_DAYS} дней почти без ограничений: в личке и в любой группе. "
                f"Бесплатно — только {FREE_DAILY_USER} вопросов в день.")
    try:
        await bot.send_invoice(
            chat_id=message.chat.id, title=title, description=desc,
            payload=f"{kind}:{target}:{price}:{ACCESS_DAYS}", currency="XTR",
            prices=[LabeledPrice(label=f"{ACCESS_DAYS} дней", amount=price)])
    except TelegramAPIError as e:
        log.warning("Не удалось выставить счёт: %s", e)
        await message.reply("Счёт не выставился, брат. Попробуй ещё раз.")


def parse_payload(payload: str) -> tuple[str, int, int, int] | None:
    try:
        kind, target, price, days = payload.split(":")
        if kind not in ("user", "chat"):
            return None
        return kind, int(target), int(price), int(days)
    except ValueError:
        return None


@dp.pre_checkout_query()
async def pre_checkout(query: PreCheckoutQuery):
    parsed = parse_payload(query.invoice_payload)
    ok = (parsed is not None and query.currency == "XTR" and query.total_amount == parsed[2]
          and store is not None)
    if ok and parsed[0] == "user" and parsed[1] != query.from_user.id:
        ok = False   # личный премиум оплачивается только за себя
    await query.answer(ok=ok, error_message=None if ok else "Счёт устарел, запроси новый: /premium")


@dp.message(F.successful_payment)
async def on_paid(message: types.Message):
    pay = message.successful_payment
    parsed = parse_payload(pay.invoice_payload)
    if not parsed or store is None:
        log.error("Оплата с непонятным payload: %s", pay.invoice_payload)
        await message.reply("Оплата пришла, но что-то пошло не так. Напиши /paysupport — разберёмся.")
        return
    kind, target, _, days = parsed
    try:
        fresh = await store.record_payment(pay.telegram_payment_charge_id, message.from_user.id, kind, target,
                                           pay.total_amount, days)
        until = await store.extend_premium(kind, target, days) if fresh else await store.premium_until(kind, target)
    except Exception:  # noqa: BLE001
        log.exception("Не удалось сохранить оплату %s", pay.telegram_payment_charge_id)
        await message.reply("Оплата прошла, но я не смог её записать. Напиши /paysupport — всё восстановим.")
        return
    who = "Группа в премиуме" if kind == "chat" else "Ты в премиуме"
    await message.reply(f"Красавчик, брат! {who} до {fmt_date(until)}. Болтаем 🔥")


@dp.message(Command("status"))
async def cmd_status(message: types.Message):
    if not message.from_user:
        return
    lines = []
    now = time.time()
    if message.from_user.id in ADMIN_IDS:
        lines.append("Ты админ — для тебя всё бесплатно.")
    else:
        until = await premium_until("user", message.from_user.id)
        lines.append(f"Твой премиум до {fmt_date(until)}." if until > now else
                     f"Личного премиума нет: {FREE_DAILY_USER} вопросов в день.")
    if message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        until = await premium_until("chat", message.chat.id)
        lines.append(f"Группа в премиуме до {fmt_date(until)}." if until > now else
                     f"Группа без премиума: {FREE_DAILY_CHAT} вопросов в день на всех.")
    used = usage.get((_today(), "u", message.from_user.id), 0)
    lines.append(f"Сегодня ты спросил: {used}. Премиум — /premium")
    await message.reply("\n".join(lines))


@dp.message(Command("paysupport"))
async def cmd_paysupport(message: types.Message):
    await message.reply(
        "Проблемы с оплатой? Напиши разработчику бота и укажи дату платежа — разберёмся, "
        "при ошибке вернём звёзды.\nУсловия: /terms")


@dp.message(Command("terms"))
async def cmd_terms(message: types.Message):
    await message.reply(
        f"Мага Премиум — {ACCESS_DAYS} дней расширенного доступа к боту за Telegram Stars "
        f"({PRICE_USER}⭐ лично, {PRICE_GROUP}⭐ на группу). Ответы генерирует ИИ и могут быть неточными. "
        "Возврат — через /paysupport, если премиум не заработал. Повторная покупка продлевает срок.")


@dp.message(Command("refund"))
async def cmd_refund(message: types.Message, bot: Bot, command: CommandObject):
    if not message.from_user or message.from_user.id not in ADMIN_IDS or store is None:
        return
    charge_id = (command.args or "").strip()
    pay = await store.get_payment(charge_id) if charge_id else None
    if not pay:
        await message.reply("Напиши: /refund <id платежа>. Id есть в /admin.")
        return
    if pay["refunded"]:
        await message.reply("Этот платёж уже возвращён.")
        return
    try:
        await bot.refund_star_payment(user_id=pay["user_id"], telegram_payment_charge_id=charge_id)
    except TelegramAPIError as e:
        await message.reply(f"Telegram не дал вернуть: {e}")
        return
    await store.mark_refunded(charge_id)
    await message.reply(f"Вернул {pay['amount']}⭐, премиум укоротил на {pay['days']} дней.")


@dp.message(Command("grant"))
async def cmd_grant(message: types.Message, command: CommandObject):
    """Админ: /grant <дней> — ответом на сообщение (человеку) или в группе (всей группе)."""
    if not message.from_user or message.from_user.id not in ADMIN_IDS or store is None:
        return
    try:
        days = int((command.args or "").split()[0])
    except (ValueError, IndexError):
        await message.reply("Напиши: /grant 30 — ответом на сообщение человека или просто в группе.")
        return
    if message.reply_to_message and message.reply_to_message.from_user:
        kind, target = "user", message.reply_to_message.from_user.id
    elif message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        kind, target = "chat", message.chat.id
    else:
        await message.reply("Ответь этой командой на сообщение человека или напиши её в группе.")
        return
    until = await store.extend_premium(kind, target, days)
    await message.reply(f"Готово, премиум до {fmt_date(until)}.")


@dp.message(Command("admin"))
async def cmd_admin(message: types.Message):
    if not message.from_user or message.from_user.id not in ADMIN_IDS or store is None:
        return
    st = await store.stats()
    rows = await store._run("SELECT charge_id, user_id, kind, amount, created_ts, refunded FROM maga_payments "
                            "ORDER BY created_ts DESC LIMIT 10", fetch=True)
    lines = [f"Оплат: {st['payments']}, звёзд: {st['stars']}⭐",
             f"Активный премиум: людей {st['active'].get('user', 0)}, групп {st['active'].get('chat', 0)}"]
    for r in rows:
        mark = " (возврат)" if r["refunded"] else ""
        lines.append(f"{fmt_date(r['created_ts'])} {r['amount']}⭐ {r['kind']} от {r['user_id']}{mark}\n{r['charge_id']}")
    await message.reply("\n".join(lines), parse_mode=None)


# ====== Текст ======

@dp.message(F.text & ~F.text.startswith("/"))
async def handle_message(message: types.Message, bot: Bot):
    if not message.from_user or message.from_user.is_bot:
        return
    addressed, question = addressed_to_maga(message, message.text, bot.id)
    if not addressed:
        remember_group_message(message, message.text)
        await maybe_interject(message, bot)
        return
    if not question:
        await message.reply("Ну? Говори, чего хотел.")
        return
    remember_group_message(message, message.text)
    await converse(message, bot, question)


async def maybe_interject(message: types.Message, bot: Bot) -> None:
    """Иногда Мага сам вставляет реплику в разговор группы."""
    chat_id = message.chat.id
    buf = group_buffer.get(chat_id)
    if INTERJECT_CHANCE <= 0 or not buf or len(buf) < 5:
        return
    now = time.monotonic()
    if now - last_interject.get(chat_id, -INTERJECT_COOLDOWN) < INTERJECT_COOLDOWN:
        return
    if random.random() >= INTERJECT_CHANCE:
        return
    if not (await access(chat_id, 0))[1]:   # сам встревает только в премиум-группах
        return
    last_interject[chat_id] = now
    if await check_and_count(chat_id, 0):
        return
    try:
        answer = await call_models(MODELS, [
            {"role": "system", "content": SYSTEM_PROMPT}, *group_context(chat_id),
            {"role": "user", "content": "Вставь в этот разговор одну короткую реплику от себя, по теме, с юмором."}])
    except Exception as e:  # noqa: BLE001
        log.info("Не удалось встрять в разговор: %s", e)
        return
    buf.append(f"Мага: {answer[:300]}")
    await reply_long(message, answer)


# ====== Фото ======

async def download_bytes(bot: Bot, file_id: str) -> bytes:
    buf = io.BytesIO()
    await bot.download(file_id, destination=buf)
    return buf.getvalue()


async def download_b64(bot: Bot, file_id: str) -> str:
    return base64.b64encode(await download_bytes(bot, file_id)).decode()


@dp.message(F.photo)
async def handle_photo(message: types.Message, bot: Bot):
    if not message.from_user or message.from_user.is_bot:
        return
    addressed, caption = addressed_to_maga(message, message.caption or "", bot.id)
    if not addressed:
        remember_group_message(message, f"[фото] {message.caption or ''}")
        return
    photo = message.photo[-1]
    if photo.file_size and photo.file_size > MAX_PHOTO_BYTES:
        await message.reply("Слишком тяжёлая картинка, брат. Сожми и скинь ещё раз.")
        return
    try:
        b64 = await download_b64(bot, photo.file_id)
    except TelegramAPIError as e:
        log.warning("Не удалось скачать фото: %s", e)
        await message.reply("Фото не открылось, скинь ещё раз.")
        return
    question = caption or "Что скажешь про это фото?"
    await converse(message, bot, question, image_url=f"data:image/jpeg;base64,{b64}",
                   history_note=f"[прислал фото] {caption}".strip())


# ====== Голосовые ======

async def ogg_to_wav(data: bytes) -> bytes | None:
    """Голосовые Telegram — OGG/Opus, а модели надёжно понимают WAV. None — ffmpeg недоступен."""
    if not shutil.which("ffmpeg"):
        return None
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-ac", "1", "-ar", "16000", "-f", "wav",
        "pipe:1", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await asyncio.wait_for(proc.communicate(data), 30)
    if proc.returncode != 0 or not out:
        log.warning("ffmpeg не смог сконвертировать голосовое: %s", err.decode(errors="ignore")[:200])
        return None
    return out


async def transcribe(audio: bytes) -> str:
    wav = await ogg_to_wav(audio)
    data, fmt = (wav, "wav") if wav else (audio, "ogg")
    messages = [{"role": "user", "content": [
        {"type": "text", "text": "Распознай речь в этом аудио и выведи только текст сказанного, дословно, "
                                 "без пояснений."},
        {"type": "input_audio", "input_audio": {"data": base64.b64encode(data).decode(), "format": fmt}},
    ]}]
    return await call_models(AUDIO_MODELS, messages, temperature=0)


@dp.message(F.voice)
async def handle_voice(message: types.Message, bot: Bot):
    if not message.from_user or message.from_user.is_bot:
        return
    reply = message.reply_to_message
    to_maga = message.chat.type == ChatType.PRIVATE or (reply and reply.from_user and reply.from_user.id == bot.id)
    if not to_maga:
        return
    if message.voice.duration and message.voice.duration > MAX_VOICE_SECONDS:
        await message.reply(f"Длинно, брат. Давай до {MAX_VOICE_SECONDS} секунд.")
        return
    try:
        async with typing(bot, message.chat.id):
            text = await transcribe(await download_bytes(bot, message.voice.file_id))
    except Exception as e:  # noqa: BLE001
        log.warning("Не удалось распознать голосовое: %s", e)
        await message.reply(error_text(e, voice=True))
        return
    text = TRIGGER_RE.sub("", text, count=1).strip()
    if not text:
        await message.reply("Тишина какая-то. Ещё раз скажи.")
        return
    remember_group_message(message, f"[голосовое] {text}")
    await converse(message, bot, text, history_note=f"[голосовое] {text}")


# ====== Запуск ======

async def on_startup(bot: Bot):
    global session, store
    session = aiohttp.ClientSession()
    store = Store(DATABASE_URL, DB_PATH)
    try:
        await store.init()
    except Exception:  # noqa: BLE001
        log.exception("Хранилище недоступно — оплата отключена, работают только бесплатные лимиты")
        store = None
    if not ADMIN_IDS:
        log.warning("ADMIN_IDS не задан — команды /admin, /refund, /grant никому не доступны")
    await bot.set_my_commands([
        BotCommand(command="premium", description="Премиум за Telegram Stars"),
        BotCommand(command="status", description="Мой доступ и лимиты"),
        BotCommand(command="toast", description="Тост на любой повод"),
        BotCommand(command="advice", description="Совет от Маги"),
        BotCommand(command="roast", description="Подколоть (ответом на сообщение)"),
        BotCommand(command="reset", description="Забыть разговор"),
        BotCommand(command="paysupport", description="Помощь с оплатой"),
        BotCommand(command="terms", description="Условия премиума"),
    ])
    usable = [m for m in MODELS if endpoint(m)]
    log.info("Бот запущен. Модели: %s; фото: %s; голос: %s", usable, VISION_MODELS, AUDIO_MODELS)
    if not TOKENROUTER_API_KEY:
        log.warning("TOKENROUTER_API_KEY не задан — DeepSeek пропускается, работают только модели OpenRouter")


async def on_shutdown(bot: Bot):
    if session:
        await session.close()
    if store:
        await store.close()
    log.info("Бот остановлен.")


async def main():
    if not API_TOKEN:
        raise SystemExit("Не задана переменная окружения API_TOKEN")
    if not (TOKENROUTER_API_KEY or OPENROUTER_API_KEY):
        raise SystemExit("Нужен хотя бы один ключ: TOKENROUTER_API_KEY или OPENROUTER_API_KEY")
    bot = Bot(token=API_TOKEN)
    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(main())
