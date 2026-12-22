"""
Телеграм-бот для тир-тестов Fortnite.

Установка:  pip install aiogram aiosqlite
Запуск:     BOT_TOKEN=123:ABC ADMIN_IDS=11111,22222 python tier_bot.py

Как работает:
1. Игрок выбирает категорию (Аим бокс, ПВП, Пис контроль, Эдиты, Билды...).
2. Выбирает тестера из списка (список тестеров задаёт админ).
3. Тестер получает заявку, принимает её, вы играете.
4. Тестер нажимает "Выставить оценку" и выбирает ранг от F до S+.
5. Игрок получает результат, /profile показывает его ранги.

Админ-команды:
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
from html import escape

import aiosqlite
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}
DB_PATH = os.getenv("DB_PATH", "tiers.db")

# Ранги от худшего к лучшему. Меняй как хочешь.
RANKS = ["F", "E", "D", "C", "B", "A", "S", "S+"]
DEFAULT_CATEGORIES = ["Аим бокс", "ПВП", "Пис контроль", "Эдиты", "Билды"]

router = Router()


# ---------- База данных ----------
async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript(
            """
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
            """
        )
        for name in DEFAULT_CATEGORIES:
            await db.execute("INSERT OR IGNORE INTO categories(name) VALUES(?)", (name,))
        await db.commit()


async def q(sql, args=(), one=False, commit=False):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(sql, args)
        if commit:
            await db.commit()
            return cur.lastrowid
        rows = await cur.fetchall()
        return (rows[0] if rows else None) if one else rows


# ---------- Утилиты ----------
def is_admin(uid: int) -> bool:
    return uid in ADMIN_IDS


def mention(uid: int, name: str) -> str:
    return f'<a href="tg://user?id={uid}">{escape(name)}</a>'


async def cat_by_name(name: str):
    return await q("SELECT * FROM categories WHERE name = ? COLLATE NOCASE", (name,), one=True)


async def categories_kb() -> InlineKeyboardMarkup | None:
    cats = await q("SELECT * FROM categories ORDER BY id")
    if not cats:
        return None
    kb = InlineKeyboardBuilder()
    for c in cats:
        kb.button(text=c["name"], callback_data=f"cat:{c['id']}")
    kb.adjust(2)
    return kb.as_markup()


# ---------- Игрок ----------
@router.message(CommandStart())
async def start(m: Message):
    kb = await categories_kb()
    if not kb:
        return await m.answer("Категорий пока нет. Админ ещё не настроил бота.")
    await m.answer("🎮 <b>Тир-тест Fortnite</b>\nВыбери категорию:", reply_markup=kb)


@router.callback_query(F.data == "menu")
async def back_menu(c: CallbackQuery):
    kb = await categories_kb()
    await c.message.edit_text("🎮 <b>Тир-тест Fortnite</b>\nВыбери категорию:", reply_markup=kb)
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


@router.message(Command("profile"))
async def profile(m: Message):
    rows = await q(
        """SELECT c.name, r.grade FROM requests r
           JOIN categories c ON c.id = r.cat_id
           WHERE r.player_id=? AND r.status='done'
           ORDER BY r.id DESC""",
        (m.from_user.id,),
    )
    if not rows:
        return await m.answer("У тебя пока нет результатов. Жми /start и пройди тир-тест!")
    latest = {}
    for r in rows:
        latest.setdefault(r["name"], r["grade"])
    lines = [f"• {escape(n)}: <b>{g}</b>" for n, g in latest.items()]
    await m.answer("🏆 <b>Твои ранги</b>\n" + "\n".join(lines))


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
        f"<b>{grade}</b> в «{cat_name}»."
    )
    try:
        await c.bot.send_message(
            req["player_id"],
            f"🏆 Твой результат тир-теста\nКатегория: <b>{cat_name}</b>\nРанг: <b>{grade}</b>\n\n"
            f"Все ранги: /profile",
        )
    except Exception:
        pass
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


# ---------- Запуск ----------
async def main():
    if not BOT_TOKEN:
        raise SystemExit("Задай BOT_TOKEN в переменной окружения.")
    logging.basicConfig(level=logging.INFO)
    await init_db()
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_router(router)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
