"""
Телеграм-бот для тир-тестов Fortnite.

Установка:  pip install aiogram
Запуск:     BOT_TOKEN=123:ABC ADMIN_IDS=11111,22222 python tier_bot.py

Как работает:
1. Игрок выбирает категорию (Аим бокс, ПВП, Пис контроль, Эдиты, Билды...).
2. Выбирает тестера из списка (список тестеров задаёт админ).
3. Тестер получает заявку, принимает её, вы играете.
4. Тестер нажимает "Выставить оценку" и выбирает ранг от F до S+.
5. Игрок получает результат, /profile показывает его ранги.
6. Когда пройдены все категории, бот определяет подходящую роль в команде (/role).
7. В группах, где бот админ с правом "Управление тегами", игрокам ставится тег
   рядом с ником: средний ранг и роль, например "S | IGL" (/tag обновляет вручную).

Админ-панель: команда /admin (всё делается кнопками).

Админ-команды (то же самое текстом):
/addcat Название          - добавить категорию
/delcat Название          - удалить категорию
/addtester ID Категория   - назначить тестера в категорию (или "все")
/deltester ID [Категория] - убрать тестера (из категории или совсем)
/testers                  - список тестеров по категориям

Важно: тестер должен хотя бы раз нажать /start у бота,
иначе бот не сможет написать ему заявку.
"""
import asyncio
import logging
import os
import time
from html import escape

import sqlite3
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.methods import SetChatMemberTag
from aiogram.types import (
    CallbackQuery,
    BotCommand,
    ChatMemberUpdated,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}
DB_PATH = os.getenv("DB_PATH", "tiers.db")

# Ранги от худшего к лучшему. Меняй как хочешь.
RANKS = ["F", "E", "D", "C", "B", "A", "S", "S+"]
DEFAULT_CATEGORIES = [
    "🎯 Аим",
    "🏗 Фри билд",
    "🧱 Пис контроль",
    "✏️ Эдиты",
    "🥊 Бокс ПВП",
    "🧠 Понимание игры",
    "🧊 Нерв контроль",
    "🤝 Работа в команде",
]

# Старые названия -> новые (чтобы не потерять тестеров и результаты при обновлении)
RENAMES = {
    "Аим бокс": "🎯 Аим",
    "Билды": "🏗 Фри билд",
    "Пис контроль": "🧱 Пис контроль",
    "Эдиты": "✏️ Эдиты",
    "ПВП": "🥊 Бокс ПВП",
}

RANK_EMOJI = {"F": "🪨", "E": "🥉", "D": "🥈", "C": "✅", "B": "💎", "A": "⭐", "S": "🔥", "S+": "👑"}


def rank_icon(grade: str) -> str:
    return RANK_EMOJI.get(grade, "🏅")

# ---------- Роли в команде ----------
# Ключи в "w" это названия категорий БЕЗ смайликов и в нижнем регистре.
# Число = насколько категория важна для роли. Меняй под себя.
ROLE_CATS = [
    "аим", "фри билд", "пис контроль", "эдиты",
    "бокс пвп", "понимание игры", "нерв контроль", "работа в команде",
]

ROLES = {
    "igl": {
        "icon": "🧠", "name": "IGL (In-Game Leader)",
        "desc": "Лидер команды. Решает, куда двигаться, когда начинать файты и ротироваться, "
                "какую позицию занять и как действовать в эндгейме, и даёт тиммейтам чёткие коллы.",
        "w": {"понимание игры": 4, "работа в команде": 3, "нерв контроль": 2, "пис контроль": 1},
    },
    "entry": {
        "icon": "⚔️", "name": "Entry Fragger (Entry)",
        "desc": "Первый атакующий. Начинает файты, создаёт давление и открывает противников. "
                "Важны механика, реакция и уверенность в файтах.",
        "w": {"аим": 3, "бокс пвп": 3, "эдиты": 2, "нерв контроль": 2},
    },
    "main": {
        "icon": "🎯", "name": "Main Fragger",
        "desc": "Основной по устранениям. Использует ошибки соперников, наносит главный урон "
                "и реализует преимущество, созданное тиммейтами.",
        "w": {"аим": 3, "бокс пвп": 3, "пис контроль": 2, "понимание игры": 2, "эдиты": 1},
    },
    "second": {
        "icon": "🔫", "name": "Secondary Fragger (2nd Fragger)",
        "desc": "Второй атакующий. Поддерживает Main Fragger, добавляет урон, следит за врагами "
                "и помогает добивать.",
        "w": {"аим": 2, "бокс пвп": 2, "работа в команде": 2, "эдиты": 1, "пис контроль": 1},
    },
    "support": {
        "icon": "🛟", "name": "Support",
        "desc": "Поддержка команды. Следит за ресурсами и здоровьем тиммейтов, передаёт информацию, "
                "помогает в файтах и усиливает решения IGL.",
        "w": {"работа в команде": 3, "понимание игры": 2, "нерв контроль": 1, "аим": 1},
    },
    "tarper": {
        "icon": "🏗", "name": "Tarper",
        "desc": "Строит туннели и безопасно ведёт команду через эндгейм, прокладывает путь через зону "
                "и следит за расходом материалов.",
        "w": {"фри билд": 4, "пис контроль": 2, "понимание игры": 1, "нерв контроль": 1},
    },
    "anchor": {
        "icon": "⚓", "name": "Anchor",
        "desc": "Держит позицию и прикрывает команду. Контролирует пространство, следит, чтобы никто "
                "не потерял позицию, и даёт стабильность.",
        "w": {"пис контроль": 3, "нерв контроль": 3, "понимание игры": 2, "работа в команде": 1},
    },
    "scout": {
        "icon": "🔭", "name": "Scout",
        "desc": "Разведчик. Собирает информацию о противниках и обстановке, ищет безопасные маршруты "
                "и передаёт всё IGL.",
        "w": {"понимание игры": 3, "работа в команде": 2, "фри билд": 1, "нерв контроль": 1},
    },
    # У Flex нет весов: он выигрывает, когда навыки ровные по всем категориям
    "flex": {
        "icon": "🔄", "name": "Flex Player (Flex)",
        "desc": "Универсал. Может играть Support, Fragger или Tarper в зависимости от ситуации. "
                "У тебя ровный уровень во всех категориях.",
        "w": {},
    },
}


router = Router()


# ---------- База данных ----------
SCHEMA = """
CREATE TABLE IF NOT EXISTS categories(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL
);
CREATE TABLE IF NOT EXISTS testers(
    user_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tester_cats(
    user_id INTEGER NOT NULL,
    cat_id INTEGER NOT NULL,
    PRIMARY KEY(user_id, cat_id)
);
CREATE TABLE IF NOT EXISTS requests(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    player_id INTEGER NOT NULL,
    player_name TEXT NOT NULL,
    tester_id INTEGER NOT NULL,
    cat_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    grade TEXT,
    created TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS users(
    user_id INTEGER PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS groups(
    chat_id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    can_tags INTEGER NOT NULL DEFAULT 0
);
"""


def _init_db_sync():
    con = sqlite3.connect(DB_PATH)
    con.executescript(SCHEMA)
    for old, new in RENAMES.items():
        con.execute("UPDATE OR IGNORE categories SET name=? WHERE name=?", (new, old))
    for name in DEFAULT_CATEGORIES:
        con.execute("INSERT OR IGNORE INTO categories(name) VALUES(?)", (name,))
    con.execute("INSERT OR IGNORE INTO users(user_id) SELECT DISTINCT player_id FROM requests")
    con.commit()
    con.close()


async def init_db():
    await asyncio.to_thread(_init_db_sync)


def _q_sync(sql, args, one, commit):
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    try:
        cur = con.execute(sql, args)
        if commit:
            con.commit()
            return cur.lastrowid
        rows = cur.fetchall()
        return (rows[0] if rows else None) if one else rows
    finally:
        con.close()


async def q(sql, args=(), one=False, commit=False):
    return await asyncio.to_thread(_q_sync, sql, args, one, commit)


# ---------- Утилиты ----------
def is_admin(uid: int) -> bool:
    return uid in ADMIN_IDS


def mention(uid: int, name: str) -> str:
    return f'<a href="tg://user?id={uid}">{escape(name)}</a>'


def _norm(s: str) -> str:
    """Убирает смайлики и лишнее, чтобы '/addtester 1 аим' находил '🎯 Аим'."""
    return "".join(ch for ch in s if ch.isalnum() or ch.isspace()).strip().lower()


async def cat_by_name(name: str):
    target = _norm(name)
    for c in await q("SELECT * FROM categories"):
        if _norm(c["name"]) == target:
            return c
    return None


async def categories_kb() -> InlineKeyboardMarkup | None:
    cats = await q("SELECT * FROM categories ORDER BY id")
    if not cats:
        return None
    kb = InlineKeyboardBuilder()
    for c in cats:
        kb.button(text=c["name"], callback_data=f"cat:{c['id']}")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="⬅️ В меню", callback_data="home"))
    return kb.as_markup()


# ---------- Определение роли ----------
async def role_status(player_id: int):
    """Возвращает ({ключ: (название, ранг)}, [названия непройденных категорий])."""
    rows = await q(
        """SELECT r.cat_id, r.grade FROM requests r
           WHERE r.player_id=? AND r.status='done' ORDER BY r.id DESC""",
        (player_id,),
    )
    latest = {}
    for r in rows:
        latest.setdefault(r["cat_id"], r["grade"])
    grades, missing = {}, []
    for c in await q("SELECT * FROM categories ORDER BY id"):
        key = _norm(c["name"])
        if key not in ROLE_CATS:
            continue
        g = latest.get(c["id"])
        if g in RANKS:
            grades[key] = (c["name"], g)
        else:
            missing.append(c["name"])
    return grades, missing


def rank_roles(grades):
    """Роли по убыванию совпадения: [(id_роли, балл 0..1), ...]."""
    top = len(RANKS) - 1
    norm = {k: RANKS.index(g) / top for k, (_, g) in grades.items()}
    scores = {}
    for rid, role in ROLES.items():
        if rid == "flex":
            continue
        used = {k: v for k, v in role["w"].items() if k in norm}
        scores[rid] = sum(norm[k] * v for k, v in used.items()) / sum(used.values()) if used else 0.0
    vals = list(norm.values())
    scores["flex"] = (sum(vals) / len(vals)) * (1 - (max(vals) - min(vals)))
    return sorted(scores.items(), key=lambda kv: (kv[1], kv[0] == "flex"), reverse=True)


def build_role_report(grades) -> str:
    ranked = rank_roles(grades)

    medals = ["🥇", "🥈", "🥉"]
    best_id, best_score = ranked[0]
    best = ROLES[best_id]
    lines = [
        "🎭 <b>Твоя роль в команде</b>",
        "",
        f"{medals[0]} {best['icon']} <b>{best['name']}</b>, совпадение {round(best_score * 100)}%",
        f"<i>{best['desc']}</i>",
        "",
        "<b>Также подойдут:</b>",
    ]
    for medal, (rid, sc) in zip(medals[1:], ranked[1:3]):
        r = ROLES[rid]
        lines.append(f"{medal} {r['icon']} {r['name']}, {round(sc * 100)}%")

    order = sorted(grades.values(), key=lambda ng: RANKS.index(ng[1]), reverse=True)
    lines += ["", "💪 <b>Сильные стороны:</b> " + ", ".join(f"{escape(n)} ({g})" for n, g in order[:2])]
    if RANKS.index(order[-1][1]) < RANKS.index(order[0][1]):
        lines.append(f"📈 <b>Что подтянуть:</b> {escape(order[-1][0])} ({order[-1][1]})")
    lines += [
        "",
        "ℹ️ Роли в Fortnite не строгие: один игрок может совмещать несколько "
        "(например, IGL + Tarper или Entry + Main Fragger).",
    ]
    return "\n".join(lines)


async def role_report(player_id: int):
    """Текст с ролью или None, если пройдены не все категории."""
    grades, missing = await role_status(player_id)
    if missing or not grades:
        return None
    return build_role_report(grades)


async def role_section(player_id: int) -> str:
    """Блок для /profile: роль или подсказка, что осталось пройти."""
    grades, missing = await role_status(player_id)
    if not grades and not missing:
        return ""
    if missing:
        return ("\n\n🎭 Роль определится, когда пройдёшь все категории.\nОсталось: "
                + ", ".join(escape(n) for n in missing))
    return "\n\n" + build_role_report(grades)


# ---------- Средний ранг ----------
async def avg_rank_info(player_id: int):
    """(средний ранг, сколько категорий пройдено, всего категорий) или None."""
    rows = await q(
        """SELECT r.cat_id, r.grade FROM requests r
           JOIN categories c ON c.id = r.cat_id
           WHERE r.player_id=? AND r.status='done' ORDER BY r.id DESC""",
        (player_id,),
    )
    latest = {}
    for r in rows:
        latest.setdefault(r["cat_id"], r["grade"])
    grades = [g for g in latest.values() if g in RANKS]
    if not grades:
        return None
    avg = sum(RANKS.index(g) for g in grades) / len(grades)
    grade = RANKS[min(int(avg + 0.5), len(RANKS) - 1)]
    total = (await q("SELECT COUNT(*) AS n FROM categories", one=True))["n"]
    return grade, len(grades), total


async def avg_rank_line(player_id: int) -> str:
    """Строка со средним рангом по последним оценкам во всех пройденных категориях."""
    info = await avg_rank_info(player_id)
    if not info:
        return ""
    grade, n, total = info
    return f"📊 Средний ранг: {rank_icon(grade)} <b>{grade}</b> (категорий пройдено: {n} из {total})"


# ---------- Теги в группах ----------
# Тег рядом с ником в группе: до 16 символов, без смайликов. Пример: "S | IGL"
ROLE_SHORT = {
    "igl": "IGL", "entry": "Entry", "main": "Main", "second": "2nd", "support": "Support",
    "tarper": "Tarper", "anchor": "Anchor", "scout": "Scout", "flex": "Flex",
}
TAG_RECHECK = 3600  # как часто (сек) перепроверять тег игрока, когда он пишет в группе
_tag_checked = {}


async def player_tag(player_id: int):
    info = await avg_rank_info(player_id)
    if not info:
        return None
    tag = info[0]
    grades, missing = await role_status(player_id)
    if grades and not missing:
        tag = f"{tag} | {ROLE_SHORT.get(rank_roles(grades)[0][0], '')}".rstrip(" |")
    return tag[:16]


async def apply_tag(bot: Bot, chat_id: int, user_id: int, tag: str) -> bool:
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        if member.status not in ("member", "restricted"):
            return False  # не в группе, либо админ/владелец (им бот тег не ставит)
        await bot(SetChatMemberTag(chat_id=chat_id, user_id=user_id, tag=tag))
        return True
    except Exception as e:
        logging.info("тег не поставлен (%s, %s): %s", chat_id, user_id, e)
        return False


async def ensure_group(bot: Bot, chat) -> int:
    """Записывает группу в базу по текущим правам бота. 1 = теги ставить можно."""
    me = await bot.get_chat_member(chat.id, bot.id)
    can = 1 if me.status == "administrator" and getattr(me, "can_manage_tags", True) is not False else 0
    await q(
        "INSERT INTO groups(chat_id, title, can_tags) VALUES(?,?,?) "
        "ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title, can_tags=excluded.can_tags",
        (chat.id, chat.title or str(chat.id), can),
        commit=True,
    )
    return can


async def sync_player_tags(bot: Bot, player_id: int) -> int:
    """Ставит игроку актуальный тег во всех группах, где у бота есть на это право."""
    tag = await player_tag(player_id)
    if not tag:
        return 0
    n = 0
    for g in await q("SELECT chat_id FROM groups WHERE can_tags=1"):
        if await apply_tag(bot, g["chat_id"], player_id, tag):
            n += 1
    return n


# ---------- Игрок ----------
@router.message(Command("admin"))
async def admin_denied(m: Message):
    await m.answer("Только для админа.")


@router.message(CommandStart())
async def start(m: Message, state: FSMContext):
    await state.clear()
    await q("INSERT OR IGNORE INTO users(user_id) VALUES(?)", (m.from_user.id,), commit=True)
    text, kb = await main_menu(m.from_user.id)
    await m.answer(text, reply_markup=kb)


@router.callback_query(F.data == "menu")
async def back_menu(c: CallbackQuery):
    kb = await categories_kb()
    if not kb:
        await c.message.edit_text("Категорий пока нет. Админ ещё не настроил бота.", reply_markup=kb_back("home", "⬅️ В меню"))
    else:
        await c.message.edit_text("🎮 <b>Выбери категорию:</b>", reply_markup=kb)
    await c.answer()


@router.callback_query(F.data.startswith("cat:"))
async def choose_cat(c: CallbackQuery):
    cat_id = int(c.data.split(":")[1])
    cat = await q("SELECT * FROM categories WHERE id=?", (cat_id,), one=True)
    if not cat:
        return await c.answer("Категория не найдена", show_alert=True)
    testers = await q(
        """SELECT t.user_id, t.name FROM testers t
           JOIN tester_cats tc ON tc.user_id = t.user_id
           WHERE tc.cat_id = ?""",
        (cat_id,),
    )
    kb = InlineKeyboardBuilder()
    for t in testers:
        kb.button(text=f"👤 {t['name']}", callback_data=f"tst:{cat_id}:{t['user_id']}")
    kb.button(text="⬅️ Назад", callback_data="menu")
    kb.adjust(1)
    text = f"<b>{escape(cat['name'])}</b>\n"
    text += "Выбери тестера:" if testers else "Для этой категории пока нет тестеров."
    await c.message.edit_text(text, reply_markup=kb.as_markup())
    await c.answer()


@router.callback_query(F.data.startswith("tst:"))
async def choose_tester(c: CallbackQuery):
    _, cat_id, tester_id = c.data.split(":")
    cat_id, tester_id = int(cat_id), int(tester_id)
    user = c.from_user

    if user.id == tester_id:
        return await c.answer("Нельзя тестировать самого себя 🙂", show_alert=True)

    active = await q(
        "SELECT id FROM requests WHERE player_id=? AND cat_id=? AND status IN ('pending','accepted')",
        (user.id, cat_id),
        one=True,
    )
    if active:
        return await c.answer("У тебя уже есть активная заявка в этой категории.", show_alert=True)

    cat = await q("SELECT * FROM categories WHERE id=?", (cat_id,), one=True)
    tester = await q("SELECT * FROM testers WHERE user_id=?", (tester_id,), one=True)
    if not cat or not tester:
        return await c.answer("Тестер или категория не найдены", show_alert=True)

    req_id = await q(
        "INSERT INTO requests(player_id, player_name, tester_id, cat_id) VALUES(?,?,?,?)",
        (user.id, user.full_name, tester_id, cat_id),
        commit=True,
    )

    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Принять", callback_data=f"acc:{req_id}")
    kb.button(text="❌ Отклонить", callback_data=f"dec:{req_id}")
    kb.adjust(2)
    try:
        await c.bot.send_message(
            tester_id,
            f"📩 <b>Новая заявка на тир-тест</b>\n"
            f"Категория: <b>{escape(cat['name'])}</b>\n"
            f"Игрок: {mention(user.id, user.full_name)}"
            + (f" (@{user.username})" if user.username else ""),
            reply_markup=kb.as_markup(),
        )
    except Exception:
        await q("UPDATE requests SET status='cancelled' WHERE id=?", (req_id,), commit=True)
        return await c.answer(
            "Не удалось написать тестеру (он не запускал бота). Выбери другого.",
            show_alert=True,
        )

    cancel = InlineKeyboardBuilder()
    cancel.button(text="🚫 Отменить заявку", callback_data=f"cancel:{req_id}")
    await c.message.edit_text(
        f"✅ Заявка отправлена тестеру {mention(tester_id, tester['name'])}.\n"
        f"Категория: <b>{escape(cat['name'])}</b>\nЖди, пока он её примет.",
        reply_markup=cancel.as_markup(),
    )
    await c.answer()


@router.callback_query(F.data.startswith("cancel:"))
async def cancel_req(c: CallbackQuery):
    req_id = int(c.data.split(":")[1])
    req = await q("SELECT * FROM requests WHERE id=?", (req_id,), one=True)
    if not req or req["player_id"] != c.from_user.id:
        return await c.answer("Это не твоя заявка", show_alert=True)
    if req["status"] != "pending":
        return await c.answer("Заявку уже нельзя отменить", show_alert=True)
    await q("UPDATE requests SET status='cancelled' WHERE id=?", (req_id,), commit=True)
    await c.message.edit_text("🚫 Заявка отменена. /start чтобы начать заново.")
    try:
        await c.bot.send_message(req["tester_id"], f"Игрок отменил заявку #{req_id}.")
    except Exception:
        pass
    await c.answer()


async def profile_text(uid: int) -> str:
    rows = await q(
        """SELECT c.name, r.grade FROM requests r
           JOIN categories c ON c.id = r.cat_id
           WHERE r.player_id=? AND r.status='done'
           ORDER BY r.id DESC""",
        (uid,),
    )
    if not rows:
        return "У тебя пока нет результатов. Нажми «Пройти тир-тест» в меню."
    latest = {}
    for r in rows:
        latest.setdefault(r["name"], r["grade"])
    lines = [f"{escape(n)}: {rank_icon(g)} <b>{g}</b>" for n, g in latest.items()]
    text = "🏆 <b>Твои ранги</b>\n" + "\n".join(lines)
    text += "\n\n" + await avg_rank_line(uid)
    text += await role_section(uid)
    return text


@router.message(Command("profile"))
async def profile(m: Message):
    await m.answer(await profile_text(m.from_user.id))


async def tag_text(bot: Bot, uid: int, chat=None) -> str:
    if chat is not None and chat.type in ("group", "supergroup"):
        try:
            await ensure_group(bot, chat)
        except Exception:
            pass
    tag = await player_tag(uid)
    if not tag:
        return "Сначала пройди хотя бы один тир-тест."
    n = await sync_player_tags(bot, uid)
    if n:
        return f"🏷 Твой тег «{escape(tag)}» обновлён в группах: {n}."
    return (
        f"🏷 Твой тег: «{escape(tag)}».\nПоставить его пока негде: бот должен быть админом группы "
        f"с правом управлять тегами, а ты обычным участником (не админом)."
    )


@router.message(Command("tag"))
async def tag_cmd(m: Message):
    await m.answer(await tag_text(m.bot, m.from_user.id, m.chat))


@router.message(Command("tagcheck"))
async def tagcheck(m: Message):
    """Диагностика для админа: пишет в группе, почему тег ставится или не ставится."""
    if not is_admin(m.from_user.id):
        return
    if m.chat.type not in ("group", "supergroup"):
        return await m.answer("Отправь эту команду в группе. Можно ответом на сообщение игрока.")
    reply = m.reply_to_message
    target = reply.from_user if reply and reply.from_user else m.from_user
    lines = [f"🔎 <b>Проверка тегов</b>\nЦель: {mention(target.id, target.full_name)}"]
    try:
        me = await m.bot.get_chat_member(m.chat.id, m.bot.id)
    except Exception as e:
        return await m.answer("\n".join(lines) + f"\n❌ Не могу получить статус бота: {escape(str(e))}")
    lines.append(f"Бот в группе: {me.status}")
    if me.status != "administrator":
        lines.append("❌ Бот не админ. Сделай его админом.")
    else:
        lines.append(f"Право «Управление тегами»: {getattr(me, 'can_manage_tags', 'неизвестно')}")
    try:
        await ensure_group(m.bot, m.chat)
    except Exception:
        pass
    try:
        member = await m.bot.get_chat_member(m.chat.id, target.id)
    except Exception as e:
        return await m.answer("\n".join(lines) + f"\n❌ Не вижу цель в группе: {escape(str(e))}")
    lines.append(f"Статус цели в группе: {member.status}")
    if member.status not in ("member", "restricted"):
        lines.append("⚠️ Теги ставятся только обычным участникам. Админам и владельцу нет: проверяй на обычном аккаунте.")
    tag = await player_tag(target.id)
    if not tag:
        lines.append("⚠️ У цели нет ни одного пройденного теста, тегу пока нечего показывать.")
    else:
        lines.append(f"Тег по результатам: «{escape(tag)}»")
        if member.status in ("member", "restricted"):
            try:
                await m.bot(SetChatMemberTag(chat_id=m.chat.id, user_id=target.id, tag=tag))
                lines.append("✅ Telegram принял тег. Если его не видно, обнови Telegram или перезайди в чат.")
            except Exception as e:
                lines.append(f"❌ Telegram вернул ошибку: {escape(str(e))}")
    await m.answer("\n".join(lines))


@router.my_chat_member()
async def bot_membership(u: ChatMemberUpdated):
    """Запоминаем группы, куда добавили бота, и есть ли у него право ставить теги."""
    if u.chat.type not in ("group", "supergroup"):
        return
    new = u.new_chat_member
    if new.status in ("administrator", "member", "restricted"):
        can = 1 if new.status == "administrator" and getattr(new, "can_manage_tags", True) is not False else 0
        await q(
            "INSERT INTO groups(chat_id, title, can_tags) VALUES(?,?,?) "
            "ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title, can_tags=excluded.can_tags",
            (u.chat.id, u.chat.title or str(u.chat.id), can),
            commit=True,
        )
    else:
        await q("DELETE FROM groups WHERE chat_id=?", (u.chat.id,), commit=True)


async def role_text(uid: int) -> str:
    grades, missing = await role_status(uid)
    if not grades and not missing:
        return "Роли сейчас не настроены."
    if missing:
        return (
            "🎭 Роль определится, когда пройдёшь все категории.\nОсталось: "
            + ", ".join(escape(n) for n in missing)
        )
    return build_role_report(grades)


@router.message(Command("role"))
async def role_cmd(m: Message):
    await m.answer(await role_text(m.from_user.id))


# ---------- Главное меню ----------
HELP_TEXT = (
    "ℹ️ <b>Как это работает</b>\n\n"
    "1. Нажми «Пройти тир-тест» и выбери категорию.\n"
    "2. Выбери тестера из списка.\n"
    "3. Тестер принимает заявку, вы играете, и он выставляет ранг от F до S+.\n"
    "4. Когда пройдёшь все категории, бот определит твою роль в команде.\n"
    "5. В группах, где есть бот, рядом с ником появится тег: средний ранг и роль.\n\n"
    "Команды: /start (меню), /profile, /role, /tag"
)


async def main_menu(uid: int):
    kb = InlineKeyboardBuilder()
    kb.button(text="🎮 Пройти тир-тест", callback_data="menu")
    kb.button(text="🏆 Мой профиль", callback_data="me:profile")
    kb.button(text="🎭 Моя роль", callback_data="me:role")
    kb.button(text="🏷 Мой тег", callback_data="me:tag")
    kb.button(text="📋 Мои заявки", callback_data="me:reqs")
    kb.button(text="ℹ️ Помощь", callback_data="me:help")
    if await q("SELECT 1 AS x FROM testers WHERE user_id=?", (uid,), one=True):
        kb.button(text="📥 Заявки мне (я тестер)", callback_data="me:inbox")
    if is_admin(uid):
        kb.button(text="🛠 Админ-панель", callback_data="a:home")
    kb.adjust(1, 2, 2, 1)
    text = "🎮 <b>Тир-тест Fortnite</b>\n"
    line = await avg_rank_line(uid)
    if line:
        text += "\n" + line + "\n"
    text += "\nВыбери действие:"
    return text, kb.as_markup()


async def my_requests_screen(uid: int):
    rows = await q(
        """SELECT r.*, c.name AS cname, t.name AS tname FROM requests r
           LEFT JOIN categories c ON c.id = r.cat_id
           LEFT JOIN testers t ON t.user_id = r.tester_id
           WHERE r.player_id=? ORDER BY r.id DESC LIMIT 8""",
        (uid,),
    )
    if not rows:
        return "📋 У тебя пока нет заявок.", kb_back("home", "⬅️ В меню")
    words = {"pending": "ждёт ответа", "accepted": "идёт тест", "done": "завершено",
             "declined": "отклонена", "cancelled": "отменена"}
    lines = ["📋 <b>Мои заявки</b>"]
    kb = InlineKeyboardBuilder()
    for r in rows:
        grade = f" · {rank_icon(r['grade'])} <b>{r['grade']}</b>" if r["grade"] else ""
        lines.append(
            f"{STATUS_EMOJI.get(r['status'], '•')} {escape(r['cname'] or '—')} → "
            f"{escape(r['tname'] or str(r['tester_id']))}: {words.get(r['status'], r['status'])}{grade}"
        )
        if r["status"] == "pending":
            kb.button(text=f"🚫 Отменить #{r['id']}", callback_data=f"cancel:{r['id']}")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="⬅️ В меню", callback_data="home"))
    return "\n".join(lines), kb.as_markup()


async def tester_inbox_screen(uid: int):
    rows = await q(
        """SELECT r.*, c.name AS cname FROM requests r
           LEFT JOIN categories c ON c.id = r.cat_id
           WHERE r.tester_id=? AND r.status IN ('pending','accepted') ORDER BY r.id""",
        (uid,),
    )
    if not rows:
        return "📥 Активных заявок на тестирование нет.", kb_back("home", "⬅️ В меню")
    lines = ["📥 <b>Заявки на тестирование</b>"]
    kb = InlineKeyboardBuilder()
    for r in rows:
        lines.append(
            f"{STATUS_EMOJI.get(r['status'], '•')} #{r['id']} {escape(r['cname'] or '—')} · "
            f"{mention(r['player_id'], r['player_name'])}"
        )
        if r["status"] == "pending":
            kb.button(text=f"✅ Принять #{r['id']}", callback_data=f"acc:{r['id']}")
            kb.button(text=f"❌ Отклонить #{r['id']}", callback_data=f"dec:{r['id']}")
        else:
            kb.button(text=f"⭐ Оценить #{r['id']}", callback_data=f"rate:{r['id']}")
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="⬅️ В меню", callback_data="home"))
    return "\n".join(lines), kb.as_markup()


@router.callback_query(F.data == "home")
async def menu_home(c: CallbackQuery, state: FSMContext):
    await state.clear()
    text, kb = await main_menu(c.from_user.id)
    await show(c, text, kb)
    await c.answer()


@router.callback_query(F.data.startswith("me:"))
async def menu_item(c: CallbackQuery):
    item = c.data.split(":")[1]
    uid = c.from_user.id
    back = kb_back("home", "⬅️ В меню")
    if item == "profile":
        await show(c, await profile_text(uid), back)
    elif item == "role":
        await show(c, await role_text(uid), back)
    elif item == "tag":
        await show(c, await tag_text(c.bot, uid), back)
    elif item == "help":
        await show(c, HELP_TEXT, back)
    elif item == "reqs":
        text, kb = await my_requests_screen(uid)
        await show(c, text, kb)
    elif item == "inbox":
        text, kb = await tester_inbox_screen(uid)
        await show(c, text, kb)
    await c.answer()


# ---------- Тестер ----------
@router.callback_query(F.data.startswith(("acc:", "dec:")))
async def accept_decline(c: CallbackQuery):
    action, req_id = c.data.split(":")
    req_id = int(req_id)
    req = await q("SELECT * FROM requests WHERE id=?", (req_id,), one=True)
    if not req or req["tester_id"] != c.from_user.id:
        return await c.answer("Это не твоя заявка", show_alert=True)
    if req["status"] != "pending":
        return await c.answer("Заявка уже обработана", show_alert=True)
    cat = await q("SELECT name FROM categories WHERE id=?", (req["cat_id"],), one=True)
    cat_name = escape(cat["name"]) if cat else "?"

    if action == "dec":
        await q("UPDATE requests SET status='declined' WHERE id=?", (req_id,), commit=True)
        await c.message.edit_text(f"❌ Ты отклонил заявку #{req_id}.")
        try:
            await c.bot.send_message(
                req["player_id"], f"😔 Тестер отклонил заявку ({cat_name}). Выбери другого: /start"
            )
        except Exception:
            pass
        return await c.answer()

    await q("UPDATE requests SET status='accepted' WHERE id=?", (req_id,), commit=True)
    kb = InlineKeyboardBuilder()
    kb.button(text="⭐ Выставить оценку", callback_data=f"rate:{req_id}")
    await c.message.edit_text(
        f"✅ Заявка #{req_id} принята.\nКатегория: <b>{cat_name}</b>\n"
        f"Игрок: {mention(req['player_id'], req['player_name'])}\n\n"
        f"Проведите тест, потом нажми кнопку ниже.",
        reply_markup=kb.as_markup(),
    )
    tester = c.from_user
    try:
        await c.bot.send_message(
            req["player_id"],
            f"✅ Тестер {mention(tester.id, tester.full_name)}"
            + (f" (@{tester.username})" if tester.username else "")
            + f" принял твою заявку ({cat_name}).\nСвяжись с ним и сыграйте.",
        )
    except Exception:
        pass
    await c.answer()


@router.callback_query(F.data.startswith("rate:"))
async def rate_menu(c: CallbackQuery):
    req_id = int(c.data.split(":")[1])
    req = await q("SELECT * FROM requests WHERE id=?", (req_id,), one=True)
    if not req or req["tester_id"] != c.from_user.id:
        return await c.answer("Это не твоя заявка", show_alert=True)
    if req["status"] != "accepted":
        return await c.answer("Оценку уже нельзя выставить", show_alert=True)
    kb = InlineKeyboardBuilder()
    for g in RANKS:
        kb.button(text=g, callback_data=f"setr:{req_id}:{g}")
    kb.adjust(4)
    await c.message.edit_text(
        f"Выбери оценку для {mention(req['player_id'], req['player_name'])}:",
        reply_markup=kb.as_markup(),
    )
    await c.answer()


@router.callback_query(F.data.startswith("setr:"))
async def set_rank(c: CallbackQuery):
    _, req_id, grade = c.data.split(":")
    req_id = int(req_id)
    req = await q("SELECT * FROM requests WHERE id=?", (req_id,), one=True)
    if not req or req["tester_id"] != c.from_user.id:
        return await c.answer("Это не твоя заявка", show_alert=True)
    if req["status"] != "accepted" or grade not in RANKS:
        return await c.answer("Оценку уже выставили", show_alert=True)
    await q("UPDATE requests SET status='done', grade=? WHERE id=?", (grade, req_id), commit=True)
    cat = await q("SELECT name FROM categories WHERE id=?", (req["cat_id"],), one=True)
    cat_name = escape(cat["name"]) if cat else "?"
    await c.message.edit_text(
        f"🏁 Готово. {mention(req['player_id'], req['player_name'])} получил "
        f"{rank_icon(grade)} <b>{grade}</b> в «{cat_name}»."
    )
    try:
        await c.bot.send_message(
            req["player_id"],
            f"🏆 <b>Твой результат тир-теста</b>\n\nКатегория: <b>{cat_name}</b>\nРанг: {rank_icon(grade)} <b>{grade}</b>\n\n"
            f"{await avg_rank_line(req['player_id'])}\n\n"
            f"Все ранги: /profile",
        )
        report = await role_report(req["player_id"])
        if report:
            await c.bot.send_message(req["player_id"], report)
    except Exception:
        pass
    try:
        await sync_player_tags(c.bot, req["player_id"])
    except Exception:
        logging.exception("не удалось обновить теги")
    await c.answer()


# ---------- Админ ----------
def admin_only(handler):
    async def wrapper(m: Message, command: CommandObject):
        if not is_admin(m.from_user.id):
            return await m.answer("Только для админа.")
        return await handler(m, command)

    return wrapper


@router.message(Command("addcat"))
@admin_only
async def addcat(m: Message, command: CommandObject):
    name = (command.args or "").strip()
    if not name:
        return await m.answer("Используй: /addcat Название")
    await q("INSERT OR IGNORE INTO categories(name) VALUES(?)", (name,), commit=True)
    await m.answer(f"✅ Категория «{escape(name)}» добавлена.")


@router.message(Command("delcat"))
@admin_only
async def delcat(m: Message, command: CommandObject):
    cat = await cat_by_name((command.args or "").strip())
    if not cat:
        return await m.answer("Категория не найдена.")
    await q("DELETE FROM tester_cats WHERE cat_id=?", (cat["id"],), commit=True)
    await q("DELETE FROM categories WHERE id=?", (cat["id"],), commit=True)
    await m.answer(f"🗑 Категория «{escape(cat['name'])}» удалена.")


@router.message(Command("addtester"))
@admin_only
async def addtester(m: Message, command: CommandObject):
    parts = (command.args or "").split(maxsplit=1)
    if len(parts) != 2 or not parts[0].lstrip("-").isdigit():
        return await m.answer("Используй: /addtester ID Категория\nили: /addtester ID все")
    uid, cat_name = int(parts[0]), parts[1].strip()

    if cat_name.lower() == "все":
        cats = await q("SELECT * FROM categories")
    else:
        cat = await cat_by_name(cat_name)
        if not cat:
            return await m.answer("Категория не найдена. Список: /testers")
        cats = [cat]

    try:
        chat = await m.bot.get_chat(uid)
        name = chat.full_name or str(uid)
    except Exception:
        name = str(uid)

    await q(
        "INSERT INTO testers(user_id, name) VALUES(?,?) "
        "ON CONFLICT(user_id) DO UPDATE SET name=excluded.name",
        (uid, name),
        commit=True,
    )
    for c in cats:
        await q(
            "INSERT OR IGNORE INTO tester_cats(user_id, cat_id) VALUES(?,?)",
            (uid, c["id"]),
            commit=True,
        )
    await m.answer(
        f"✅ {escape(name)} ({uid}) теперь тестер: "
        + ", ".join(escape(c["name"]) for c in cats)
        + "\nНе забудь: он должен нажать /start у бота."
    )


@router.message(Command("deltester"))
@admin_only
async def deltester(m: Message, command: CommandObject):
    parts = (command.args or "").split(maxsplit=1)
    if not parts or not parts[0].lstrip("-").isdigit():
        return await m.answer("Используй: /deltester ID [Категория]")
    uid = int(parts[0])
    if len(parts) == 2:
        cat = await cat_by_name(parts[1].strip())
        if not cat:
            return await m.answer("Категория не найдена.")
        await q("DELETE FROM tester_cats WHERE user_id=? AND cat_id=?", (uid, cat["id"]), commit=True)
        return await m.answer(f"🗑 Тестер {uid} убран из «{escape(cat['name'])}».")
    await q("DELETE FROM tester_cats WHERE user_id=?", (uid,), commit=True)
    await q("DELETE FROM testers WHERE user_id=?", (uid,), commit=True)
    await m.answer(f"🗑 Тестер {uid} удалён полностью.")


@router.message(Command("testers"))
@admin_only
async def list_testers(m: Message, command: CommandObject):
    cats = await q("SELECT * FROM categories ORDER BY id")
    if not cats:
        return await m.answer("Категорий нет.")
    out = []
    for c in cats:
        ts = await q(
            """SELECT t.user_id, t.name FROM testers t
               JOIN tester_cats tc ON tc.user_id=t.user_id WHERE tc.cat_id=?""",
            (c["id"],),
        )
        names = ", ".join(f"{escape(t['name'])} ({t['user_id']})" for t in ts) or "—"
        out.append(f"<b>{escape(c['name'])}</b>: {names}")
    await m.answer("\n".join(out))


# ---------- Админ-панель (/admin) ----------
admin_router = Router()
admin_router.message.filter(F.from_user.id.in_(ADMIN_IDS))
admin_router.callback_query.filter(F.from_user.id.in_(ADMIN_IDS))


class AdminStates(StatesGroup):
    tester_id = State()
    cat_new = State()
    cat_rename = State()
    broadcast = State()


STATUS_EMOJI = {"pending": "⏳", "accepted": "🎮", "done": "🏁", "declined": "❌", "cancelled": "🚫"}


async def show(target, text, kb=None):
    """Редактирует сообщение (если нажали кнопку) или отправляет новое."""
    if isinstance(target, CallbackQuery):
        try:
            await target.message.edit_text(text, reply_markup=kb)
        except TelegramBadRequest as e:
            if "not modified" not in str(e):
                raise
    else:
        await target.answer(text, reply_markup=kb)


def kb_back(target="a:home", text="⬅️ Назад"):
    kb = InlineKeyboardBuilder()
    kb.button(text=text, callback_data=target)
    return kb.as_markup()


def yes_no(yes, no):
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Да", callback_data=yes)
    kb.button(text="❌ Нет", callback_data=no)
    kb.adjust(2)
    return kb.as_markup()


async def get_text(m: Message, state: FSMContext):
    """Текст из сообщения в режиме ввода. Если админ отправил команду, ввод отменяется."""
    if not m.text:
        await m.answer("Пришли текстом.")
        return None
    if m.text.startswith("/"):
        await state.clear()
        raise SkipHandler
    return m.text.strip()


# ----- экраны -----
def home_screen():
    kb = InlineKeyboardBuilder()
    kb.button(text="👥 Тестеры", callback_data="a:ts")
    kb.button(text="📂 Категории", callback_data="a:cs")
    kb.button(text="📊 Статистика", callback_data="a:st")
    kb.button(text="📋 Заявки", callback_data="a:rq")
    kb.button(text="📢 Рассылка", callback_data="a:bc")
    kb.button(text="🏷 Теги в группах", callback_data="a:tg")
    kb.button(text="🎚 Выдать ранг себе", callback_data="a:gv")
    kb.button(text="🏠 В главное меню", callback_data="home")
    kb.adjust(2)
    return "🛠 <b>Админ-панель</b>\nВыбери раздел:", kb.as_markup()


async def testers_screen():
    ts = await q(
        """SELECT t.user_id, t.name, COUNT(tc.cat_id) AS n FROM testers t
           LEFT JOIN tester_cats tc ON tc.user_id = t.user_id
           GROUP BY t.user_id ORDER BY t.name"""
    )
    kb = InlineKeyboardBuilder()
    for t in ts:
        kb.button(text=f"👤 {t['name']} · категорий: {t['n']}", callback_data=f"a:t:{t['user_id']}")
    kb.button(text="➕ Добавить тестера", callback_data="a:tadd")
    kb.button(text="⬅️ Назад", callback_data="a:home")
    kb.adjust(1)
    text = "👥 <b>Тестеры</b>\n" + (
        "Нажми на тестера, чтобы настроить его категории." if ts else "Тестеров пока нет."
    )
    return text, kb.as_markup()


async def tester_screen(uid):
    t = await q("SELECT * FROM testers WHERE user_id=?", (uid,), one=True)
    if not t:
        return await testers_screen()
    cats = await q("SELECT * FROM categories ORDER BY id")
    have = {r["cat_id"] for r in await q("SELECT cat_id FROM tester_cats WHERE user_id=?", (uid,))}
    kb = InlineKeyboardBuilder()
    for c in cats:
        mark = "✅" if c["id"] in have else "⬜"
        kb.button(text=f"{mark} {c['name']}", callback_data=f"a:tc:{uid}:{c['id']}")
    kb.button(text="🗑 Удалить тестера", callback_data=f"a:tdel:{uid}")
    kb.button(text="⬅️ Назад", callback_data="a:ts")
    kb.adjust(1)
    text = (
        f"👤 <b>{escape(t['name'])}</b> (<code>{uid}</code>)\n"
        "Нажимай на категории, чтобы включать и выключать их (✅ = может тестировать)."
    )
    return text, kb.as_markup()


async def cats_screen():
    cats = await q("SELECT * FROM categories ORDER BY id")
    kb = InlineKeyboardBuilder()
    for c in cats:
        kb.button(text=c["name"], callback_data=f"a:c:{c['id']}")
    kb.button(text="➕ Добавить категорию", callback_data="a:cadd")
    kb.button(text="⬅️ Назад", callback_data="a:home")
    kb.adjust(1)
    text = "📂 <b>Категории</b>\n" + ("Нажми на категорию, чтобы изменить." if cats else "Категорий пока нет.")
    return text, kb.as_markup()


async def cat_screen(cid):
    c = await q("SELECT * FROM categories WHERE id=?", (cid,), one=True)
    if not c:
        return await cats_screen()
    ts = await q(
        """SELECT t.name FROM testers t
           JOIN tester_cats tc ON tc.user_id = t.user_id WHERE tc.cat_id=?""",
        (cid,),
    )
    done = (await q("SELECT COUNT(*) AS n FROM requests WHERE cat_id=? AND status='done'", (cid,), one=True))["n"]
    names = ", ".join(escape(t["name"]) for t in ts) or "—"
    kb = InlineKeyboardBuilder()
    kb.button(text="✏️ Переименовать", callback_data=f"a:cren:{cid}")
    kb.button(text="🗑 Удалить", callback_data=f"a:cdel:{cid}")
    kb.button(text="⬅️ Назад", callback_data="a:cs")
    kb.adjust(2, 1)
    text = f"📂 <b>{escape(c['name'])}</b>\nТестеры: {names}\nПроведено тестов: {done}"
    return text, kb.as_markup()


async def stats_screen():
    users = (await q("SELECT COUNT(*) AS n FROM users", one=True))["n"]
    st = {r["status"]: r["n"] for r in await q("SELECT status, COUNT(*) AS n FROM requests GROUP BY status")}
    by_cat = await q(
        """SELECT c.name, COUNT(r.id) AS n FROM categories c
           LEFT JOIN requests r ON r.cat_id = c.id AND r.status='done'
           GROUP BY c.id ORDER BY c.id"""
    )
    by_tester = await q(
        """SELECT t.name, COUNT(r.id) AS n FROM testers t
           LEFT JOIN requests r ON r.tester_id = t.user_id AND r.status='done'
           GROUP BY t.user_id ORDER BY n DESC"""
    )
    g = lambda s: st.get(s, 0)
    lines = [
        "📊 <b>Статистика</b>",
        f"👥 Пользователей в боте: <b>{users}</b>",
        f"📨 Заявок всего: <b>{sum(st.values())}</b>",
        f"⏳ Ждут ответа: {g('pending')} · 🎮 Идут тесты: {g('accepted')} · 🏁 Завершено: {g('done')}",
        f"❌ Отклонено: {g('declined')} · 🚫 Отменено: {g('cancelled')}",
        "",
        "<b>Завершённые тесты по категориям:</b>",
    ]
    lines += [f"• {escape(r['name'])}: {r['n']}" for r in by_cat] or ["—"]
    lines += ["", "<b>По тестерам:</b>"]
    lines += [f"• {escape(r['name'])}: {r['n']}" for r in by_tester] or ["—"]
    return "\n".join(lines), kb_back()


async def requests_screen():
    rows = await q(
        """SELECT r.*, c.name AS cname, t.name AS tname FROM requests r
           LEFT JOIN categories c ON c.id = r.cat_id
           LEFT JOIN testers t ON t.user_id = r.tester_id
           ORDER BY r.id DESC LIMIT 10"""
    )
    if not rows:
        return "📋 <b>Заявки</b>\nЗаявок пока нет.", kb_back()
    lines = ["📋 <b>Последние заявки</b>"]
    kb = InlineKeyboardBuilder()
    has_active = False
    for r in rows:
        grade = f" · {rank_icon(r['grade'])} {r['grade']}" if r["grade"] else ""
        lines.append(
            f"{STATUS_EMOJI.get(r['status'], '•')} #{r['id']} {escape(r['cname'] or '—')} · "
            f"{escape(r['player_name'])} → {escape(r['tname'] or str(r['tester_id']))}{grade}"
        )
        if r["status"] in ("pending", "accepted"):
            kb.button(text=f"🚫 Закрыть #{r['id']}", callback_data=f"a:rc:{r['id']}")
            has_active = True
    kb.adjust(2)
    kb.row(InlineKeyboardButton(text="⬅️ Назад", callback_data="a:home"))
    if has_active:
        lines.append("\nКнопки ниже закрывают зависшие заявки.")
    return "\n".join(lines), kb.as_markup()


# ----- вход, главная, отмена -----
@admin_router.message(Command("admin", "cancel"))
async def admin_cmd(m: Message, state: FSMContext):
    await state.clear()
    text, kb = home_screen()
    await m.answer(text, reply_markup=kb)


@admin_router.callback_query(F.data.in_({"a:home", "a:x"}))
async def cb_home(c: CallbackQuery, state: FSMContext):
    await state.clear()
    text, kb = home_screen()
    await show(c, text, kb)
    await c.answer()


# ----- тестеры -----
@admin_router.callback_query(F.data == "a:ts")
async def cb_testers(c: CallbackQuery):
    text, kb = await testers_screen()
    await show(c, text, kb)
    await c.answer()


@admin_router.callback_query(F.data.startswith("a:t:"))
async def cb_tester(c: CallbackQuery):
    text, kb = await tester_screen(int(c.data.split(":")[2]))
    await show(c, text, kb)
    await c.answer()


@admin_router.callback_query(F.data.startswith("a:tc:"))
async def cb_toggle(c: CallbackQuery):
    _, _, uid, cid = c.data.split(":")
    uid, cid = int(uid), int(cid)
    has = await q("SELECT 1 AS x FROM tester_cats WHERE user_id=? AND cat_id=?", (uid, cid), one=True)
    if has:
        await q("DELETE FROM tester_cats WHERE user_id=? AND cat_id=?", (uid, cid), commit=True)
    else:
        await q("INSERT OR IGNORE INTO tester_cats(user_id, cat_id) VALUES(?,?)", (uid, cid), commit=True)
    text, kb = await tester_screen(uid)
    await show(c, text, kb)
    await c.answer()


@admin_router.callback_query(F.data.startswith("a:tdel:"))
async def cb_tdel(c: CallbackQuery):
    uid = int(c.data.split(":")[2])
    t = await q("SELECT name FROM testers WHERE user_id=?", (uid,), one=True)
    name = escape(t["name"]) if t else str(uid)
    await show(c, f"Удалить тестера <b>{name}</b>?", yes_no(f"a:tdely:{uid}", f"a:t:{uid}"))
    await c.answer()


@admin_router.callback_query(F.data.startswith("a:tdely:"))
async def cb_tdely(c: CallbackQuery):
    uid = int(c.data.split(":")[2])
    await q("DELETE FROM tester_cats WHERE user_id=?", (uid,), commit=True)
    await q("DELETE FROM testers WHERE user_id=?", (uid,), commit=True)
    text, kb = await testers_screen()
    await show(c, "🗑 Тестер удалён.\n\n" + text, kb)
    await c.answer()


@admin_router.callback_query(F.data == "a:tadd")
async def cb_tadd(c: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.tester_id)
    await show(
        c,
        "➕ <b>Новый тестер</b>\nПришли его Telegram ID (число) или перешли сюда любое его сообщение.\n\n"
        "ID можно узнать у @userinfobot.",
        kb_back("a:x", "❌ Отмена"),
    )
    await c.answer()


@admin_router.message(AdminStates.tester_id)
async def msg_tester(m: Message, state: FSMContext):
    if m.text and m.text.startswith("/"):
        await state.clear()
        raise SkipHandler
    uid = None
    origin = getattr(m, "forward_origin", None)
    if origin is not None and getattr(origin, "type", None) == "user":
        uid = origin.sender_user.id
    elif getattr(m, "forward_from", None):
        uid = m.forward_from.id
    elif m.text and m.text.strip().lstrip("-").isdigit():
        uid = int(m.text.strip())
    if not uid:
        return await m.answer(
            "Не понял. Пришли числовой ID или перешли сообщение человека "
            "(если у него скрыты пересылки, пришли ID)."
        )
    known = True
    try:
        chat = await m.bot.get_chat(uid)
        name = chat.full_name or str(uid)
    except Exception:
        name, known = str(uid), False
    await q(
        "INSERT INTO testers(user_id, name) VALUES(?,?) "
        "ON CONFLICT(user_id) DO UPDATE SET name=excluded.name",
        (uid, name),
        commit=True,
    )
    await state.clear()
    text, kb = await tester_screen(uid)
    if not known:
        text += "\n\n⚠️ Имя не определилось: он ещё не нажимал /start у бота. Пока не нажмёт, заявки ему не придут."
    await m.answer("✅ Тестер добавлен.\n\n" + text, reply_markup=kb)


# ----- категории -----
@admin_router.callback_query(F.data == "a:cs")
async def cb_cats(c: CallbackQuery):
    text, kb = await cats_screen()
    await show(c, text, kb)
    await c.answer()


@admin_router.callback_query(F.data.startswith("a:c:"))
async def cb_cat(c: CallbackQuery):
    text, kb = await cat_screen(int(c.data.split(":")[2]))
    await show(c, text, kb)
    await c.answer()


@admin_router.callback_query(F.data == "a:cadd")
async def cb_cadd(c: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.cat_new)
    await show(
        c,
        "➕ <b>Новая категория</b>\nПришли название. Смайлик в начале можно добавить сам, "
        "например: <code>⚡ Реакция</code>",
        kb_back("a:x", "❌ Отмена"),
    )
    await c.answer()


@admin_router.message(AdminStates.cat_new)
async def msg_cat_new(m: Message, state: FSMContext):
    name = await get_text(m, state)
    if name is None:
        return
    name = name[:40]
    if await cat_by_name(name):
        return await m.answer("Такая категория уже есть. Пришли другое название.")
    await q("INSERT INTO categories(name) VALUES(?)", (name,), commit=True)
    await state.clear()
    text, kb = await cats_screen()
    await m.answer(f"✅ Категория «{escape(name)}» добавлена.\n\n" + text, reply_markup=kb)


@admin_router.callback_query(F.data.startswith("a:cren:"))
async def cb_cren(c: CallbackQuery, state: FSMContext):
    cid = int(c.data.split(":")[2])
    await state.set_state(AdminStates.cat_rename)
    await state.update_data(cid=cid)
    await show(c, "✏️ Пришли новое название категории (можно со смайликом).", kb_back(f"a:c:{cid}", "❌ Отмена"))
    await c.answer()


@admin_router.message(AdminStates.cat_rename)
async def msg_cat_rename(m: Message, state: FSMContext):
    name = await get_text(m, state)
    if name is None:
        return
    name = name[:40]
    cid = (await state.get_data()).get("cid")
    other = await cat_by_name(name)
    if other and other["id"] != cid:
        return await m.answer("Такая категория уже есть. Пришли другое название.")
    await q("UPDATE categories SET name=? WHERE id=?", (name, cid), commit=True)
    await state.clear()
    text, kb = await cat_screen(cid)
    await m.answer("✅ Переименовано.\n\n" + text, reply_markup=kb)


@admin_router.callback_query(F.data.startswith("a:cdel:"))
async def cb_cdel(c: CallbackQuery):
    cid = int(c.data.split(":")[2])
    cat = await q("SELECT name FROM categories WHERE id=?", (cid,), one=True)
    name = escape(cat["name"]) if cat else "?"
    await show(
        c,
        f"Удалить категорию <b>{name}</b>?\nАктивные заявки в ней будут отменены, "
        f"а ранги пропадут из /profile.",
        yes_no(f"a:cdely:{cid}", f"a:c:{cid}"),
    )
    await c.answer()


@admin_router.callback_query(F.data.startswith("a:cdely:"))
async def cb_cdely(c: CallbackQuery):
    cid = int(c.data.split(":")[2])
    await q(
        "UPDATE requests SET status='cancelled' WHERE cat_id=? AND status IN ('pending','accepted')",
        (cid,),
        commit=True,
    )
    await q("DELETE FROM tester_cats WHERE cat_id=?", (cid,), commit=True)
    await q("DELETE FROM categories WHERE id=?", (cid,), commit=True)
    text, kb = await cats_screen()
    await show(c, "🗑 Категория удалена.\n\n" + text, kb)
    await c.answer()


# ----- статистика и заявки -----
@admin_router.callback_query(F.data == "a:st")
async def cb_stats(c: CallbackQuery):
    text, kb = await stats_screen()
    await show(c, text, kb)
    await c.answer()


@admin_router.callback_query(F.data == "a:rq")
async def cb_requests(c: CallbackQuery):
    text, kb = await requests_screen()
    await show(c, text, kb)
    await c.answer()


@admin_router.callback_query(F.data.startswith("a:rc:"))
async def cb_req_close(c: CallbackQuery):
    req_id = int(c.data.split(":")[2])
    req = await q("SELECT * FROM requests WHERE id=?", (req_id,), one=True)
    if req and req["status"] in ("pending", "accepted"):
        await q("UPDATE requests SET status='cancelled' WHERE id=?", (req_id,), commit=True)
        for uid in (req["player_id"], req["tester_id"]):
            try:
                await c.bot.send_message(uid, f"🚫 Заявка #{req_id} закрыта администратором.")
            except Exception:
                pass
    text, kb = await requests_screen()
    await show(c, text, kb)
    await c.answer("Закрыто")


# ----- теги в группах -----
async def tags_screen():
    groups = await q("SELECT * FROM groups ORDER BY title")
    lines = [
        "🏷 <b>Теги в группах</b>",
        "Бот ставит игрокам тег рядом с ником: средний ранг и роль, например «S | IGL».",
        "",
    ]
    if groups:
        for g in groups:
            lines.append(
                f"✅ {escape(g['title'])}" if g["can_tags"]
                else f"⚠️ {escape(g['title'])} (у бота нет права управлять тегами)"
            )
    else:
        lines.append("Бот пока не добавлен ни в одну группу.")
    lines += [
        "",
        "Чтобы теги работали: добавь бота в группу админом с правом «Управление тегами». "
        "Тег ставится только обычным участникам, админам и владельцу нет.",
    ]
    kb = InlineKeyboardBuilder()
    kb.button(text="🔄 Обновить теги всем", callback_data="a:tgs")
    kb.button(text="⬅️ Назад", callback_data="a:home")
    kb.adjust(1)
    return "\n".join(lines), kb.as_markup()


@admin_router.callback_query(F.data == "a:tg")
async def cb_tags(c: CallbackQuery):
    text, kb = await tags_screen()
    await show(c, text, kb)
    await c.answer()


@admin_router.callback_query(F.data == "a:tgs")
async def cb_tags_sync(c: CallbackQuery):
    await c.answer()
    players = await q("SELECT DISTINCT player_id FROM requests WHERE status='done'")
    await show(c, f"🔄 Обновляю теги ({len(players)} игроков)...")
    total = 0
    for p in players:
        total += await sync_player_tags(c.bot, p["player_id"])
        await asyncio.sleep(0.05)
    text, kb = await tags_screen()
    await show(c, f"✅ Готово. Тегов поставлено: {total}\n\n" + text, kb)


# ----- выдача рангов себе (для проверки бота) -----
async def give_rank(uid: int, name: str, cat_id: int, grade: str):
    """Записывает завершённый тест, как будто админ сам себе его провёл."""
    await q(
        "INSERT INTO requests(player_id, player_name, tester_id, cat_id, status, grade) "
        "VALUES(?,?,?,?,'done',?)",
        (uid, name, uid, cat_id, grade),
        commit=True,
    )


async def clear_player_tags(bot: Bot, uid: int):
    """Пытается убрать тег игрока во всех группах (если бот может)."""
    for g in await q("SELECT chat_id FROM groups WHERE can_tags=1"):
        try:
            member = await bot.get_chat_member(g["chat_id"], uid)
            if member.status in ("member", "restricted"):
                await bot(SetChatMemberTag(chat_id=g["chat_id"], user_id=uid, tag=None))
        except Exception as e:
            logging.info("тег не снят (%s, %s): %s", g["chat_id"], uid, e)


def ranks_kb(prefix: str, back: str):
    kb = InlineKeyboardBuilder()
    for g in RANKS:
        kb.button(text=f"{rank_icon(g)} {g}", callback_data=f"{prefix}:{g}")
    kb.adjust(4)
    kb.row(InlineKeyboardButton(text="⬅️ Назад", callback_data=back))
    return kb.as_markup()


async def grant_screen(uid: int, note: str = ""):
    cats = await q("SELECT * FROM categories ORDER BY id")
    kb = InlineKeyboardBuilder()
    for c in cats:
        kb.button(text=c["name"], callback_data=f"a:gc:{c['id']}")
    kb.button(text="⚡ Один ранг во все категории", callback_data="a:gall")
    kb.button(text="🗑 Сбросить мои ранги", callback_data="a:greset")
    kb.button(text="⬅️ Назад", callback_data="a:home")
    kb.adjust(*([2] * (len(cats) // 2) + ([1] if len(cats) % 2 else []) + [1]))
    info = await avg_rank_info(uid)
    body = await profile_text(uid) if info else "Рангов у тебя пока нет."
    text = "🎚 <b>Выдать ранг себе</b>\nДля проверки бота. Выбери категорию:\n\n" + body
    if note:
        text = note + "\n\n" + text
    return text, kb.as_markup()


async def after_grant(c: CallbackQuery, note: str):
    """Обновляет теги в группах и показывает экран выдачи с итогом."""
    uid = c.from_user.id
    try:
        await sync_player_tags(c.bot, uid)
    except Exception:
        logging.exception("не удалось обновить теги")
    text, kb = await grant_screen(uid, note)
    await show(c, text, kb)


@admin_router.callback_query(F.data == "a:gv")
async def cb_grant(c: CallbackQuery):
    text, kb = await grant_screen(c.from_user.id)
    await show(c, text, kb)
    await c.answer()


@admin_router.callback_query(F.data.startswith("a:gc:"))
async def cb_grant_cat(c: CallbackQuery):
    cid = int(c.data.split(":")[2])
    cat = await q("SELECT name FROM categories WHERE id=?", (cid,), one=True)
    if not cat:
        return await c.answer("Категория не найдена", show_alert=True)
    await show(c, f"🎚 <b>{escape(cat['name'])}</b>\nКакой ранг выдать себе?", ranks_kb(f"a:gr:{cid}", "a:gv"))
    await c.answer()


@admin_router.callback_query(F.data.startswith("a:gr:"))
async def cb_grant_rank(c: CallbackQuery):
    _, _, cid, grade = c.data.split(":")
    cid = int(cid)
    cat = await q("SELECT name FROM categories WHERE id=?", (cid,), one=True)
    if not cat or grade not in RANKS:
        return await c.answer("Не получилось", show_alert=True)
    await give_rank(c.from_user.id, c.from_user.full_name, cid, grade)
    await after_grant(c, f"✅ Выдан ранг {rank_icon(grade)} <b>{grade}</b> в «{escape(cat['name'])}».")
    await c.answer()


@admin_router.callback_query(F.data == "a:gall")
async def cb_grant_all(c: CallbackQuery):
    await show(c, "⚡ Какой ранг выдать себе <b>во все категории</b>?", ranks_kb("a:gallr", "a:gv"))
    await c.answer()


@admin_router.callback_query(F.data.startswith("a:gallr:"))
async def cb_grant_all_rank(c: CallbackQuery):
    grade = c.data.split(":")[2]
    if grade not in RANKS:
        return await c.answer("Не получилось", show_alert=True)
    cats = await q("SELECT id FROM categories ORDER BY id")
    for cat in cats:
        await give_rank(c.from_user.id, c.from_user.full_name, cat["id"], grade)
    await after_grant(c, f"✅ Выдан ранг {rank_icon(grade)} <b>{grade}</b> во все категории ({len(cats)}).")
    await c.answer()


@admin_router.callback_query(F.data == "a:greset")
async def cb_grant_reset(c: CallbackQuery):
    await show(
        c,
        "Удалить <b>все твои заявки и ранги</b> (и выданные себе, и полученные от тестеров)?",
        yes_no("a:gresety", "a:gv"),
    )
    await c.answer()


@admin_router.callback_query(F.data == "a:gresety")
async def cb_grant_reset_yes(c: CallbackQuery):
    uid = c.from_user.id
    await q("DELETE FROM requests WHERE player_id=?", (uid,), commit=True)
    try:
        await clear_player_tags(c.bot, uid)
    except Exception:
        logging.exception("не удалось снять теги")
    text, kb = await grant_screen(uid, "🗑 Твои ранги сброшены.")
    await show(c, text, kb)
    await c.answer()


# ----- рассылка -----
@admin_router.callback_query(F.data == "a:bc")
async def cb_bc(c: CallbackQuery, state: FSMContext):
    n = (await q("SELECT COUNT(*) AS n FROM users", one=True))["n"]
    await state.set_state(AdminStates.broadcast)
    await show(
        c,
        f"📢 <b>Рассылка</b>\nПришли текст, и я покажу превью. Получат все, кто запускал бота ({n}).",
        kb_back("a:x", "❌ Отмена"),
    )
    await c.answer()


@admin_router.message(AdminStates.broadcast)
async def msg_broadcast(m: Message, state: FSMContext):
    text = await get_text(m, state)
    if text is None:
        return
    await state.update_data(text=text)
    kb = InlineKeyboardBuilder()
    kb.button(text="📤 Отправить всем", callback_data="a:bcok")
    kb.button(text="❌ Отмена", callback_data="a:x")
    kb.adjust(1)
    await m.answer(f"Превью:\n\n📢 {escape(text)}", reply_markup=kb.as_markup())


@admin_router.callback_query(F.data == "a:bcok")
async def cb_bc_send(c: CallbackQuery, state: FSMContext):
    text = (await state.get_data()).get("text")
    await state.clear()
    if not text:
        await c.answer("Нет текста для рассылки", show_alert=True)
        return
    users = await q("SELECT user_id FROM users")
    await c.answer()
    await show(c, f"📤 Отправляю {len(users)} пользователям...")
    ok = fail = 0
    for u in users:
        try:
            await c.bot.send_message(u["user_id"], f"📢 {escape(text)}")
            ok += 1
        except Exception:
            fail += 1
        await asyncio.sleep(0.05)
    await show(c, f"📢 Рассылка завершена.\nДоставлено: {ok}\nНе доставлено: {fail}", kb_back())


@router.message(F.chat.type.in_({"group", "supergroup"}), F.from_user)
async def group_autotag(m: Message):
    """Когда игрок пишет в группе, проверяем (не чаще раза в час), стоит ли у него тег."""
    key = (m.chat.id, m.from_user.id)
    now = time.time()
    if now - _tag_checked.get(key, 0) < TAG_RECHECK:
        return
    _tag_checked[key] = now
    g = await q("SELECT can_tags FROM groups WHERE chat_id=?", (m.chat.id,), one=True)
    if not g or not g["can_tags"]:
        try:
            if not await ensure_group(m.bot, m.chat):
                return
        except Exception:
            return
    tag = await player_tag(m.from_user.id)
    if tag:
        await apply_tag(m.bot, m.chat.id, m.from_user.id, tag)


# ---------- Запуск ----------
async def main():
    if not BOT_TOKEN:
        raise SystemExit("Задай BOT_TOKEN в переменной окружения.")
    logging.basicConfig(level=logging.INFO)
    await init_db()
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    try:
        await bot.set_my_commands([
            BotCommand(command="start", description="Главное меню"),
            BotCommand(command="profile", description="Мои ранги и роль"),
            BotCommand(command="role", description="Моя роль в команде"),
            BotCommand(command="tag", description="Обновить тег в группах"),
        ])
    except Exception:
        logging.exception("не удалось задать список команд")
    dp = Dispatcher()
    dp.include_router(admin_router)
    dp.include_router(router)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
