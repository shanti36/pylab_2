import asyncio
import logging
import os
import tempfile
import uuid
from datetime import datetime
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, KeyboardButton, Message, ReplyKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder
from dotenv import load_dotenv

load_dotenv()

import db  # noqa: E402
from gigachat_client import ask_text, extract_receipt_text  # noqa: E402
from normalizer import categorize_pending  # noqa: E402
from receipt_parser import (  # noqa: E402
    format_receipt,
    parse_date,
    parse_item_line,
    parse_receipt_json,
    to_float,
)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("receipt_bot")

bot = Bot(os.environ["TELEGRAM_BOT_TOKEN"])
dp = Dispatcher()

gigachat_lock = asyncio.Lock()

pending: dict[str, dict] = {}

CONFIRM_HINT = "\n\nВсё распознано верно?"
EDIT_HINT = "\n\nЧто исправить? Нажми на поле или позицию."
STALE = "Этот чек уже обработан или устарел. Пришли фото заново."

BTN_TOP = "🏆 Топ товаров"
BTN_MONTH = "📊 Траты за месяц"
BTN_HISTORY = "🧾 История"
BTN_DELETE = "🗑 Удалить чек"
MENU = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=BTN_TOP), KeyboardButton(text=BTN_MONTH)],
        [KeyboardButton(text=BTN_HISTORY), KeyboardButton(text=BTN_DELETE)],
    ],
    resize_keyboard=True,
)

FIELD_PROMPTS = {
    "store": "Отправь название магазина.",
    "date": "Отправь дату: ДД.ММ.ГГГГ или ГГГГ-ММ-ДД, можно со временем (например 25.12.2026 18:30).",
    "total": "Отправь итоговую сумму чека числом, например 444 или 444,50.",
    "new": "Отправь новую позицию в формате:\nназвание; количество; цена\n(количество можно пропустить: название; цена)",
}


SUMMARY_PROMPT = """Вот траты покупателя по категориям за текущий месяц (по загруженным чекам):
{stats}
Напиши короткий итог в 2-3 предложениях: на что ушло больше всего и один мягкий совет.
Опирайся только на эти данные, новых чисел не считай и не придумывай. Без markdown. Обращайся к человеку на «ты»."""


class Edit(StatesGroup):
    waiting_value = State()


def main_kb(key: str):
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Верно, сохранить", callback_data=f"ok:{key}")
    kb.button(text="✏️ Исправить", callback_data=f"edit:{key}")
    kb.adjust(2)
    return kb.as_markup()


def edit_kb(key: str, data: dict):
    kb = InlineKeyboardBuilder()
    kb.button(text="🏪 Магазин", callback_data=f"f:{key}:store")
    kb.button(text="📅 Дата", callback_data=f"f:{key}:date")
    kb.button(text="💰 Итог", callback_data=f"f:{key}:total")
    for n, it in enumerate(data["items"]):
        name = it["name"] if len(it["name"]) <= 28 else it["name"][:27] + "…"
        kb.button(text=f"{n + 1}. {name}", callback_data=f"i:{key}:{n}")
    kb.button(text="➕ Добавить позицию", callback_data=f"add:{key}")
    kb.button(text="💾 Сохранить", callback_data=f"ok:{key}")
    kb.button(text="✖️ Отмена", callback_data=f"cancel:{key}")
    kb.adjust(3, *([1] * len(data["items"])), 1, 2)
    return kb.as_markup()


async def resend_edit_menu(chat_id: int, key: str):
    entry = pending[key]
    try:
        await bot.edit_message_reply_markup(chat_id=chat_id, message_id=entry["msg_id"], reply_markup=None)
    except Exception:
        pass
    msg = await bot.send_message(
        chat_id, format_receipt(entry["data"]) + EDIT_HINT, reply_markup=edit_kb(key, entry["data"])
    )
    entry["msg_id"] = msg.message_id


async def categorize(telegram_id: int):
    try:
        async with gigachat_lock:
            await asyncio.to_thread(categorize_pending, telegram_id)
    except Exception:
        log.exception("Не удалось объединить товары")


@dp.message(CommandStart())
async def start(message: Message):
    await message.answer(
        "Привет! Пришли фото чека (именно как фото, не файлом): я распознаю позиции, "
        "ты проверишь или исправишь, и я сохраню чек.\n\n"
        "/history — последние сохранённые чеки\n"
        "/top — что ты покупаешь чаще всего\n"
        "/month — траты по категориям за этот месяц\n"
        "/delete — удалить чек",
        reply_markup=MENU,
    )


@dp.message(Command("history"))
@dp.message(F.text == BTN_HISTORY)
async def history(message: Message, state: FSMContext):
    await state.clear()
    rows = db.get_history(message.from_user.id, 5)
    if not rows:
        await message.answer("Пока нет сохранённых чеков.")
        return
    lines = [
        f"№{r['id']} · {r['purchased_at']} · {r['store'] or 'магазин не указан'} · "
        f"{r['total']:.2f} ₽ · позиций: {r['items_count']}"
        for r in rows
    ]
    await message.answer("Последние чеки:\n" + "\n".join(lines))


@dp.message(Command("top"))
@dp.message(F.text == BTN_TOP)
async def top(message: Message, state: FSMContext):
    await state.clear()
    user_id = message.from_user.id
    await categorize(user_id) 
    rows = db.get_top(user_id)
    left = len(db.get_unmatched_names(user_id))
    if not rows and not left:
        await message.answer("Пока нет сохранённых чеков.")
        return
    lines = [
        f"{n}. {r['name']} ({r['category']}) — чеков: {r['times']}, потрачено {r['spent']:.2f} ₽"
        for n, r in enumerate(rows, 1)
    ]
    if left:
        lines.append(f"\nЕщё не разобрано названий: {left}. Попробуй /top позже.")
    await message.answer("Чаще всего покупаешь:\n" + "\n".join(lines))


@dp.message(Command("month"))
@dp.message(F.text == BTN_MONTH)
async def month_stats(message: Message, state: FSMContext):
    await state.clear()
    user_id = message.from_user.id
    await categorize(user_id)
    now = datetime.now()
    rows = db.get_month_by_category(user_id, now.strftime("%Y-%m"))
    if not rows:
        await message.answer("За этот месяц чеков нет.")
        return
    lines = [f"{r['category']} — {r['spent']:.2f} ₽" for r in rows]
    total = sum(r["spent"] for r in rows)
    await message.answer(
        f"Траты за {now:%m.%Y}:\n" + "\n".join(lines) + f"\n\nВсего по позициям: {total:.2f} ₽"
    )
    try:
        async with gigachat_lock:
            summary = await asyncio.to_thread(ask_text, SUMMARY_PROMPT.format(stats="\n".join(lines)))
        await message.answer("💬 " + summary)
    except Exception:
        log.exception("Не удалось получить итог за месяц")


@dp.message(Command("delete"))
@dp.message(F.text == BTN_DELETE)
async def choose_delete(message: Message, state: FSMContext):
    await state.clear()
    rows = db.get_history(message.from_user.id, 10)
    if not rows:
        await message.answer("Удалять нечего.")
        return
    kb = InlineKeyboardBuilder()
    for r in rows:
        store = (r["store"] or "магазин не указан")[:18]
        kb.button(
            text=f"№{r['id']} · {r['purchased_at'][:10]} · {store} · {r['total']:.2f} ₽",
            callback_data=f"pick:{r['id']}",
        )
    kb.adjust(1)
    await message.answer("Какой чек удалить? Показаны последние 10.", reply_markup=kb.as_markup())


@dp.callback_query(F.data.startswith("pick:"))
async def ask_delete(call: CallbackQuery):
    receipt_id = int(call.data.split(":", 1)[1])
    kb = InlineKeyboardBuilder()
    kb.button(text="Да, удалить", callback_data=f"del:{receipt_id}")
    kb.button(text="Нет", callback_data="del:no")
    await call.message.edit_text(f"Точно удалить чек №{receipt_id}? Вернуть его будет нельзя.", reply_markup=kb.as_markup())
    await call.answer()


@dp.callback_query(F.data.startswith("del:"))
async def confirm_delete(call: CallbackQuery):
    value = call.data.split(":", 1)[1]
    await call.message.edit_reply_markup(reply_markup=None)
    if value == "no":
        await call.message.answer("Оставил чек.")
    elif db.delete_receipt(call.from_user.id, int(value)):
        await call.message.answer(f"🗑 Чек №{value} удалён.")
    else:
        await call.message.answer("Этот чек уже удалён.")
    await call.answer()


@dp.message(Command("cancel"))
async def cancel_input(message: Message, state: FSMContext):
    st = await state.get_data()
    await state.clear()
    key = st.get("key")
    if key in pending:
        await message.answer("Ввод отменён.")
        await resend_edit_menu(message.chat.id, key)
    else:
        await message.answer("Нечего отменять.")


@dp.message(F.photo)
async def on_photo(message: Message, state: FSMContext):
    await state.clear()
    status = await message.answer("Читаю чек, это займёт несколько секунд…")
    path = Path(tempfile.gettempdir()) / f"{uuid.uuid4().hex}.jpg"
    try:
        await bot.download(message.photo[-1], destination=path)
        async with gigachat_lock:
            raw = await extract_receipt_text(path)
        log.info("Ответ модели: %s", raw)
        data = parse_receipt_json(raw)
    except Exception:
        log.exception("Не удалось распознать чек")
        await status.edit_text(
            "Не получилось распознать чек. Попробуй переснять: ровно, при хорошем свете, "
            "чтобы чек занимал весь кадр."
        )
        return
    finally:
        path.unlink(missing_ok=True)

    key = uuid.uuid4().hex[:8]
    pending[key] = {"data": data, "msg_id": status.message_id}
    await status.edit_text(format_receipt(data) + CONFIRM_HINT, reply_markup=main_kb(key))


@dp.callback_query(F.data.startswith("ok:"))
async def save(call: CallbackQuery, state: FSMContext):
    key = call.data.split(":", 1)[1]
    entry = pending.get(key)
    if entry is None:
        await call.answer(STALE, show_alert=True)
        return
    data = entry["data"]
    if not data["items"]:
        await call.answer("В чеке нет позиций. Добавь хотя бы одну через «Исправить».", show_alert=True)
        return
    pending.pop(key)
    await state.clear()
    receipt_id = db.save_receipt(call.from_user.id, data)
    await call.message.edit_reply_markup(reply_markup=None)
    note = "" if data["date"] else "\nДата не была указана, поставил сегодняшнюю."
    await call.message.answer(f"✅ Чек №{receipt_id} сохранён.{note}")
    await call.answer()
    await categorize(call.from_user.id)


@dp.callback_query(F.data.startswith("edit:"))
async def open_edit_menu(call: CallbackQuery):
    key = call.data.split(":", 1)[1]
    entry = pending.get(key)
    if entry is None:
        await call.answer(STALE, show_alert=True)
        return
    await call.message.edit_text(
        format_receipt(entry["data"]) + EDIT_HINT, reply_markup=edit_kb(key, entry["data"])
    )
    await call.answer()


@dp.callback_query(F.data.startswith("f:"))
async def edit_field(call: CallbackQuery, state: FSMContext):
    _, key, field = call.data.split(":")
    if key not in pending:
        await call.answer(STALE, show_alert=True)
        return
    await state.set_state(Edit.waiting_value)
    await state.update_data(key=key, field=field)
    await call.message.answer(FIELD_PROMPTS[field] + "\n\n/cancel — отмена")
    await call.answer()


@dp.callback_query(F.data.startswith("i:"))
async def edit_item(call: CallbackQuery, state: FSMContext):
    _, key, idx_raw = call.data.split(":")
    idx = int(idx_raw)
    entry = pending.get(key)
    if entry is None or idx >= len(entry["data"]["items"]):
        await call.answer(STALE, show_alert=True)
        return
    it = entry["data"]["items"][idx]
    await state.set_state(Edit.waiting_value)
    await state.update_data(key=key, field=f"item:{idx}")
    await call.message.answer(
        f"Позиция {idx + 1}: {it['name']}; {it['quantity']:g}; {it['price']:.2f}\n\n"
        "Отправь исправленную строку в формате:\nназвание; количество; цена\n"
        "(количество можно пропустить: название; цена)\n"
        "Или отправь слово «удалить», чтобы убрать позицию.\n\n/cancel — отмена"
    )
    await call.answer()


@dp.callback_query(F.data.startswith("add:"))
async def add_item(call: CallbackQuery, state: FSMContext):
    key = call.data.split(":", 1)[1]
    if key not in pending:
        await call.answer(STALE, show_alert=True)
        return
    await state.set_state(Edit.waiting_value)
    await state.update_data(key=key, field="new")
    await call.message.answer(FIELD_PROMPTS["new"] + "\n\n/cancel — отмена")
    await call.answer()


@dp.callback_query(F.data.startswith("cancel:"))
async def cancel_receipt(call: CallbackQuery, state: FSMContext):
    key = call.data.split(":", 1)[1]
    pending.pop(key, None)
    await state.clear()
    await call.message.edit_reply_markup(reply_markup=None)
    await call.message.answer("Отменено, чек не сохранён. Можешь прислать другое фото.")
    await call.answer()


@dp.message(Edit.waiting_value, F.text)
async def apply_edit(message: Message, state: FSMContext):
    st = await state.get_data()
    key, field = st.get("key"), st.get("field")
    entry = pending.get(key)
    if entry is None:
        await state.clear()
        await message.answer(STALE)
        return
    data = entry["data"]
    text = message.text.strip()
    try:
        if field == "store":
            data["store"] = text or None
        elif field == "date":
            parsed = parse_date(text)
            if parsed is None:
                raise ValueError("Не понял дату. Примеры: 25.12.2026, 2026-12-25 18:30.")
            data["date"] = parsed
        elif field == "total":
            value = to_float(text, None)
            if value is None or value < 0:
                raise ValueError("Не понял сумму. Пришли число, например 444,50.")
            data["total"] = value
        elif field == "new":
            data["items"].append(parse_item_line(text))
        elif field.startswith("item:"):
            idx = int(field.split(":")[1])
            if text.lower() in ("удалить", "delete"):
                data["items"].pop(idx)
            else:
                data["items"][idx] = parse_item_line(text)
    except ValueError as e:
        await message.answer(f"{e}\nПопробуй ещё раз или /cancel.")
        return
    except IndexError:
        await message.answer("Такой позиции уже нет.")

    await state.clear()
    await resend_edit_menu(message.chat.id, key)


@dp.message()
async def fallback(message: Message):
    await message.answer("Пришли фото чека 📷")


async def main():
    db.init_db()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
