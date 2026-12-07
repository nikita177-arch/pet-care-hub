import os
import asyncio
import logging
import sqlite3
import html
from datetime import datetime
from zoneinfo import ZoneInfo
from contextlib import asynccontextmanager, contextmanager

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, Command
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Message, Update, ReplyKeyboardMarkup, KeyboardButton
from fastapi import FastAPI, Request, HTTPException

# ---------- Configuration ----------
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("pet-care-hub")

BOT_TOKEN = os.getenv("BOT_TOKEN")
HOST = os.getenv("RENDER_EXTERNAL_HOSTNAME")
WEBHOOK_URL = os.getenv("WEBHOOK_URL") or (
    f"https://{HOST}/webhook" if HOST else None
)
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip()
DB_PATH = os.getenv("DATABASE_PATH", "/var/data/petcare.db")
PORT = int(os.getenv("PORT", "10000"))
TZ = ZoneInfo(os.getenv("TZ", "Europe/Moscow"))

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is not set")
if not WEBHOOK_URL:
    raise RuntimeError(
        "Webhook URL is missing. Set RENDER_EXTERNAL_HOSTNAME in Render "
        "or provide WEBHOOK_URL, for example https://your-service.onrender.com/webhook"
    )

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())

# ---------- Database ----------
@contextmanager
def db():
    # Create the parent directory if a persistent disk is mounted.
    parent = os.path.dirname(DB_PATH)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def init_db():
    with db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS pets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            species TEXT NOT NULL,
            breed TEXT NOT NULL,
            age TEXT NOT NULL,
            weight TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            pet_id INTEGER NOT NULL,
            file_id TEXT NOT NULL,
            filename TEXT NOT NULL,
            file_type TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS appointments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            pet_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            place TEXT NOT NULL,
            visit_at TEXT NOT NULL,
            note TEXT NOT NULL,
            notified INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS reminders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            pet_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            remind_at TEXT NOT NULL,
            note TEXT NOT NULL,
            sent INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_pets_user ON pets(user_id);
        CREATE INDEX IF NOT EXISTS idx_docs_user ON documents(user_id);
        CREATE INDEX IF NOT EXISTS idx_appointments_due ON appointments(notified, visit_at);
        CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(sent, remind_at);
        """)

def now_local():
    return datetime.now(TZ)

def parse_date(value):
    return datetime.strptime(value.strip(), "%d.%m.%Y").date()

def parse_datetime(date_value, time_value):
    d = parse_date(date_value)
    t = datetime.strptime(time_value.strip(), "%H:%M").time()
    return datetime.combine(d, t, tzinfo=TZ)

def esc(value):
    return html.escape(str(value or ""), quote=False)

def list_pets(user_id):
    with db() as conn:
        return conn.execute(
            "SELECT * FROM pets WHERE user_id=? ORDER BY id", (user_id,)
        ).fetchall()

def get_pet(user_id, pet_id):
    with db() as conn:
        return conn.execute(
            "SELECT * FROM pets WHERE user_id=? AND id=?",
            (user_id, pet_id),
        ).fetchone()

def pet_choices_text(user_id):
    pets = list_pets(user_id)
    if not pets:
        return None
    return "\n".join(f"{p['id']} — {esc(p['name'])}" for p in pets)

async def ask_pet(message: Message, state: FSMContext):
    choices = pet_choices_text(message.from_user.id)
    if not choices:
        await state.clear()
        await message.answer(
            "Сначала добавь питомца через «➕ Добавить питомца».",
            reply_markup=main_keyboard,
        )
        return False
    await message.answer(
        "Выбери питомца, отправив его номер:\n\n" + choices,
        reply_markup=cancel_keyboard,
    )
    return True

# ---------- Keyboards ----------
main_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="🐾 Мои питомцы"), KeyboardButton(text="➕ Добавить питомца")],
        [KeyboardButton(text="📁 Документы"), KeyboardButton(text="🩺 Записи")],
        [KeyboardButton(text="🔔 Напоминания"), KeyboardButton(text="📋 История")],
        [KeyboardButton(text="ℹ️ Помощь")],
    ],
    resize_keyboard=True,
)
cancel_keyboard = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="❌ Отмена")]],
    resize_keyboard=True,
)

# ---------- Conversation states ----------
class PetForm(StatesGroup):
    name = State()
    species = State()
    breed = State()
    age = State()
    weight = State()

class DocumentForm(StatesGroup):
    pet = State()
    file = State()

class AppointmentForm(StatesGroup):
    pet = State()
    kind = State()
    place = State()
    date = State()
    time = State()
    note = State()

class ReminderForm(StatesGroup):
    pet = State()
    kind = State()
    date = State()
    time = State()
    note = State()


@dp.message()
async def debug_message(message: Message):
    log.info(
        "DEBUG: received message text=%r user_id=%s",
        message.text,
        message.from_user.id if message.from_user else None
    )
    await message.answer(
        f"Получено сообщение: {message.text!r}"
    )
    
# ---------- Common handlers ----------
@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    log.info("Received /start from user_id=%s", message.from_user.id)
    await message.answer(
        "🌸 <b>Добро пожаловать в Pet Care Hub!</b>\n\n"
        "Твой помощник по уходу за питомцами.\n"
        "Здесь можно вести карточки животных, хранить документы, "
        "планировать визиты и создавать напоминания.\n\n"
        "Выбери раздел в меню 👇",
        reply_markup=main_keyboard,
    )

@dp.message(Command("menu"))
@dp.message(F.text == "🏠 Главное меню")
async def menu(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Главное меню Pet Care Hub 🐾", reply_markup=main_keyboard)

@dp.message(Command("help"))
@dp.message(F.text == "ℹ️ Помощь")
async def help_message(message: Message):
    await message.answer(
        "<b>Pet Care Hub — помощь</b>\n\n"
        "🐾 Мои питомцы — список животных.\n"
        "➕ Добавить питомца — создание карточки.\n"
        "📁 Документы — сохранение файлов и фото.\n"
        "🩺 Записи — планирование визита.\n"
        "🔔 Напоминания — прививки, лекарства и уход.\n"
        "📋 История — записи и напоминания.\n\n"
        "Для отмены нажми «❌ Отмена» или отправь /cancel."
    )

@dp.message(Command("cancel"))
@dp.message(F.text == "❌ Отмена")
async def cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Действие отменено. Возвращаемся в меню.", reply_markup=main_keyboard)

# ---------- Pets ----------
@dp.message(F.text == "➕ Добавить питомца")
async def add_pet(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(PetForm.name)
    await message.answer("🐾 Как зовут питомца?", reply_markup=cancel_keyboard)

@dp.message(PetForm.name)
async def pet_name(message: Message, state: FSMContext):
    if not message.text or not message.text.strip():
        await message.answer("Пожалуйста, введи имя текстом.")
        return
    await state.update_data(name=message.text.strip()[:50])
    await state.set_state(PetForm.species)
    await message.answer("Кто это? Например: собака, кошка, попугай.")

@dp.message(PetForm.species)
async def pet_species(message: Message, state: FSMContext):
    if not message.text or not message.text.strip():
        await message.answer("Укажи вид питомца текстом.")
        return
    await state.update_data(species=message.text.strip()[:40])
    await state.set_state(PetForm.breed)
    await message.answer("Укажи породу. Если неизвестна, напиши «Не знаю».")

@dp.message(PetForm.breed)
async def pet_breed(message: Message, state: FSMContext):
    if not message.text or not message.text.strip():
        await message.answer("Укажи породу или напиши «Не знаю».")
        return
    await state.update_data(breed=message.text.strip()[:60])
    await state.set_state(PetForm.age)
    await message.answer("Сколько лет питомцу? Например: 2 года или дата рождения.")

@dp.message(PetForm.age)
async def pet_age(message: Message, state: FSMContext):
    if not message.text or not message.text.strip():
        await message.answer("Укажи возраст текстом.")
        return
    await state.update_data(age=message.text.strip()[:30])
    await state.set_state(PetForm.weight)
    await message.answer("Укажи вес в кг. Например: 4.5 или «Не знаю».")

@dp.message(PetForm.weight)
async def pet_weight(message: Message, state: FSMContext):
    if not message.text or not message.text.strip():
        await message.answer("Укажи вес или напиши «Не знаю».")
        return
    data = await state.get_data()
    created = now_local().isoformat()
    with db() as conn:
        cur = conn.execute(
            """INSERT INTO pets(user_id,name,species,breed,age,weight,created_at)
               VALUES(?,?,?,?,?,?,?)""",
            (
                message.from_user.id, data["name"], data["species"],
                data["breed"], data["age"], message.text.strip()[:20], created
            ),
        )
        pet_id = cur.lastrowid
    await state.clear()
    await message.answer(
        f"🎉 Питомец <b>{esc(data['name'])}</b> добавлен!\n\n"
        f"Вид: {esc(data['species'])}\nПорода: {esc(data['breed'])}\n"
        f"Возраст: {esc(data['age'])}\nВес: {esc(message.text.strip())} кг\n"
        f"Номер карточки: #{pet_id}",
        reply_markup=main_keyboard,
    )

@dp.message(F.text == "🐾 Мои питомцы")
async def my_pets(message: Message):
    pets = list_pets(message.from_user.id)
    if not pets:
        await message.answer("Питомцев пока нет. Нажми «➕ Добавить питомца».", reply_markup=main_keyboard)
        return
    lines = ["🐾 <b>Твои питомцы:</b>\n"]
    for p in pets:
        lines.append(
            f"#{p['id']} — <b>{esc(p['name'])}</b>\n"
            f"{esc(p['species'])}, {esc(p['breed'])}\n"
            f"Возраст: {esc(p['age'])}; вес: {esc(p['weight'])} кг"
        )
    await message.answer("\n\n".join(lines), reply_markup=main_keyboard)

@dp.message(Command("delete_pet"))
async def delete_pet(message: Message, state: FSMContext):
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Чтобы удалить карточку, отправь команду /delete_pet НОМЕР\nНапример: /delete_pet 2")
        return
    pet_id = int(parts[1])
    with db() as conn:
        pet = conn.execute(
            "SELECT name FROM pets WHERE id=? AND user_id=?",
            (pet_id, message.from_user.id),
        ).fetchone()
        if not pet:
            await message.answer("Питомец с таким номером не найден.")
            return
        conn.execute("DELETE FROM pets WHERE id=? AND user_id=?", (pet_id, message.from_user.id))
        conn.execute("DELETE FROM documents WHERE pet_id=? AND user_id=?", (pet_id, message.from_user.id))
        conn.execute("DELETE FROM appointments WHERE pet_id=? AND user_id=?", (pet_id, message.from_user.id))
        conn.execute("DELETE FROM reminders WHERE pet_id=? AND user_id=?", (pet_id, message.from_user.id))
    await message.answer(f"Карточка «{esc(pet['name'])}» и связанные записи удалены.", reply_markup=main_keyboard)

# ---------- Documents ----------
@dp.message(F.text == "📁 Документы")
async def documents_start(message: Message, state: FSMContext):
    await state.clear()
    if await ask_pet(message, state):
        await state.set_state(DocumentForm.pet)

@dp.message(DocumentForm.pet)
async def document_pet(message: Message, state: FSMContext):
    if not message.text or not message.text.strip().isdigit():
        await message.answer("Введи номер питомца цифрами.")
        return
    pet_id = int(message.text.strip())
    if not get_pet(message.from_user.id, pet_id):
        await message.answer("Такого питомца нет. Попробуй ещё раз.")
        return
    await state.update_data(pet_id=pet_id)
    await state.set_state(DocumentForm.file)
    await message.answer("📎 Отправь документ или фотографию: паспорт, анализ, справку и т. п.")

@dp.message(DocumentForm.file, F.document | F.photo)
async def document_upload(message: Message, state: FSMContext):
    data = await state.get_data()
    if message.document:
        file_id = message.document.file_id
        filename = message.document.file_name or "Документ"
        file_type = "Файл"
    else:
        file_id = message.photo[-1].file_id
        filename = "Фотография"
        file_type = "Фото"
    with db() as conn:
        conn.execute(
            """INSERT INTO documents(user_id,pet_id,file_id,filename,file_type,created_at)
               VALUES(?,?,?,?,?,?)""",
            (message.from_user.id, data["pet_id"], file_id, filename, file_type, now_local().isoformat()),
        )
    await state.clear()
    await message.answer("✅ Документ сохранён.", reply_markup=main_keyboard)

@dp.message(DocumentForm.file)
async def document_wrong_file(message: Message):
    await message.answer("Пожалуйста, пришли фотографию или файл (например PDF).")

@dp.message(Command("documents"))
async def documents_list(message: Message):
    with db() as conn:
        docs = conn.execute(
            "SELECT d.*, p.name AS pet_name FROM documents d "
            "LEFT JOIN pets p ON p.id=d.pet_id AND p.user_id=d.user_id "
            "WHERE d.user_id=? ORDER BY d.id DESC",
            (message.from_user.id,),
        ).fetchall()
    if not docs:
        await message.answer("Документов пока нет.")
        return
    lines = ["📁 <b>Документы:</b>\n"]
    for d in docs:
        lines.append(
            f"#{d['id']} — {esc(d['filename'])}\n"
            f"Питомец: {esc(d['pet_name'] or 'не найден')}; {esc(d['file_type'])}"
        )
    await message.answer("\n\n".join(lines))

# ---------- Appointments ----------
@dp.message(F.text == "🩺 Записи")
async def appointment_start(message: Message, state: FSMContext):
    await state.clear()
    if await ask_pet(message, state):
        await state.set_state(AppointmentForm.pet)

@dp.message(AppointmentForm.pet)
async def appointment_pet(message: Message, state: FSMContext):
    if not message.text or not message.text.strip().isdigit():
        await message.answer("Введи номер питомца цифрами.")
        return
    pet_id = int(message.text.strip())
    if not get_pet(message.from_user.id, pet_id):
        await message.answer("Такого питомца нет.")
        return
    await state.update_data(pet_id=pet_id)
    await state.set_state(AppointmentForm.kind)
    await message.answer("К кому записываем? Например: ветеринар или грумер.")

@dp.message(AppointmentForm.kind)
async def appointment_kind(message: Message, state: FSMContext):
    if not message.text or not message.text.strip():
        await message.answer("Укажи специалиста текстом.")
        return
    await state.update_data(kind=message.text.strip()[:50])
    await state.set_state(AppointmentForm.place)
    await message.answer("Название клиники или салона?")

@dp.message(AppointmentForm.place)
async def appointment_place(message: Message, state: FSMContext):
    if not message.text or not message.text.strip():
        await message.answer("Укажи название клиники или салона.")
        return
    await state.update_data(place=message.text.strip()[:100])
    await state.set_state(AppointmentForm.date)
    await message.answer("Дата визита ДД.ММ.ГГГГ, например 25.12.2026.")

@dp.message(AppointmentForm.date)
async def appointment_date(message: Message, state: FSMContext):
    try:
        if not message.text:
            raise ValueError
        parse_date(message.text)
    except ValueError:
        await message.answer("Неверная дата. Используй формат ДД.ММ.ГГГГ.")
        return
    await state.update_data(date=message.text.strip())
    await state.set_state(AppointmentForm.time)
    await message.answer("Время визита ЧЧ:ММ, например 14:30.")

@dp.message(AppointmentForm.time)
async def appointment_time(message: Message, state: FSMContext):
    data = await state.get_data()
    try:
        if not message.text:
            raise ValueError
        when = parse_datetime(data["date"], message.text)
    except (ValueError, KeyError):
        await message.answer("Неверное время. Используй формат ЧЧ:ММ, например 14:30.")
        return
    if when <= now_local():
        await message.answer("Дата и время должны быть в будущем.")
        return
    await state.update_data(time=message.text.strip())
    await state.set_state(AppointmentForm.note)
    await message.answer("Комментарий к визиту или напиши «Нет».")

@dp.message(AppointmentForm.note)
async def appointment_note(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Напиши комментарий или «Нет».")
        return
    data = await state.get_data()
    note = message.text.strip()[:200]
    visit_at = parse_datetime(data["date"], data["time"]).isoformat()
    with db() as conn:
        cur = conn.execute(
            """INSERT INTO appointments(user_id,pet_id,kind,place,visit_at,note)
               VALUES(?,?,?,?,?,?)""",
            (message.from_user.id, data["pet_id"], data["kind"], data["place"], visit_at, note),
        )
        appointment_id = cur.lastrowid
    await state.clear()
    await message.answer(
        f"✅ Запись сохранена!\n\nСпециалист: {esc(data['kind'])}\n"
        f"Место: {esc(data['place'])}\nДата: {esc(data['date'])} в {esc(data['time'])}\n"
        f"Комментарий: {esc(note)}\nНомер записи: #{appointment_id}",
        reply_markup=main_keyboard,
    )

# ---------- Reminders ----------
@dp.message(F.text == "🔔 Напоминания")
async def reminder_start(message: Message, state: FSMContext):
    await state.clear()
    if await ask_pet(message, state):
        await state.set_state(ReminderForm.pet)

@dp.message(ReminderForm.pet)
async def reminder_pet(message: Message, state: FSMContext):
    if not message.text or not message.text.strip().isdigit():
        await message.answer("Введи номер питомца цифрами.")
        return
    pet_id = int(message.text.strip())
    if not get_pet(message.from_user.id, pet_id):
        await message.answer("Такого питомца нет.")
        return
    await state.update_data(pet_id=pet_id)
    await state.set_state(ReminderForm.kind)
    await message.answer("О чём напомнить? Например: прививка, лекарство, обработка от клещей.")

@dp.message(ReminderForm.kind)
async def reminder_kind(message: Message, state: FSMContext):
    if not message.text or not message.text.strip():
        await message.answer("Напиши, о чём напомнить.")
        return
    await state.update_data(kind=message.text.strip()[:100])
    await state.set_state(ReminderForm.date)
    await message.answer("На какую дату? ДД.ММ.ГГГГ")

@dp.message(ReminderForm.date)
async def reminder_date(message: Message, state: FSMContext):
    try:
        if not message.text:
            raise ValueError
        parse_date(message.text)
    except ValueError:
        await message.answer("Неверная дата. Пример: 25.12.2026.")
        return
    await state.update_data(date=message.text.strip())
    await state.set_state(ReminderForm.time)
    await message.answer("Во сколько напомнить? ЧЧ:ММ, например 09:00.")

@dp.message(ReminderForm.time)
async def reminder_time(message: Message, state: FSMContext):
    data = await state.get_data()
    try:
        if not message.text:
            raise ValueError
        when = parse_datetime(data["date"], message.text)
    except (ValueError, KeyError):
        await message.answer("Неверное время. Пример: 09:00.")
        return
    if when <= now_local():
        await message.answer("Выбери дату и время в будущем.")
        return
    await state.update_data(time=message.text.strip())
    await state.set_state(ReminderForm.note)
    await message.answer("Добавь пояснение или напиши «Нет».")

@dp.message(ReminderForm.note)
async def reminder_note(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Напиши пояснение или «Нет».")
        return
    data = await state.get_data()
    note = message.text.strip()[:200]
    remind_at = parse_datetime(data["date"], data["time"]).isoformat()
    with db() as conn:
        cur = conn.execute(
            """INSERT INTO reminders(user_id,pet_id,kind,remind_at,note)
               VALUES(?,?,?,?,?)""",
            (message.from_user.id, data["pet_id"], data["kind"], remind_at, note),
        )
        reminder_id = cur.lastrowid
    pet = get_pet(message.from_user.id, data["pet_id"])
    await state.clear()
    await message.answer(
        f"🔔 Напоминание сохранено!\n\nПитомец: {esc(pet['name'])}\n"
        f"Событие: {esc(data['kind'])}\nДата: {esc(data['date'])} в {esc(data['time'])}\n"
        f"Комментарий: {esc(note)}\nНомер: #{reminder_id}",
        reply_markup=main_keyboard,
    )

@dp.message(Command("reminders"))
async def reminders_list(message: Message):
    with db() as conn:
        rows = conn.execute(
            """SELECT r.*, p.name AS pet_name FROM reminders r
               LEFT JOIN pets p ON p.id=r.pet_id AND p.user_id=r.user_id
               WHERE r.user_id=? ORDER BY r.remind_at""",
            (message.from_user.id,),
        ).fetchall()
    if not rows:
        await message.answer("Напоминаний пока нет.")
        return
    lines = ["🔔 <b>Твои напоминания:</b>\n"]
    for r in rows:
        when = datetime.fromisoformat(r["remind_at"]).astimezone(TZ).strftime("%d.%m.%Y в %H:%M")
        status = "Отправлено" if r["sent"] else "Ожидает"
        lines.append(f"#{r['id']} — {esc(r['pet_name'] or 'питомец')}\n{esc(r['kind'])}: {when}\n{status}")
    await message.answer("\n\n".join(lines))

# ---------- History ----------
@dp.message(F.text == "📋 История")
async def history(message: Message):
    user_id = message.from_user.id
    with db() as conn:
        appointments = conn.execute(
            """SELECT a.*, p.name AS pet_name FROM appointments a
               LEFT JOIN pets p ON p.id=a.pet_id AND p.user_id=a.user_id
               WHERE a.user_id=? ORDER BY a.visit_at DESC""",
            (user_id,),
        ).fetchall()
        reminders = conn.execute(
            """SELECT r.*, p.name AS pet_name FROM reminders r
               LEFT JOIN pets p ON p.id=r.pet_id AND p.user_id=r.user_id
               WHERE r.user_id=? ORDER BY r.remind_at DESC""",
            (user_id,),
        ).fetchall()
    lines = ["📋 <b>История Pet Care Hub</b>\n"]
    for a in appointments:
        when = datetime.fromisoformat(a["visit_at"]).astimezone(TZ).strftime("%d.%m.%Y %H:%M")
        lines.append(f"🩺 {esc(a['pet_name'] or 'Питомец')}: {esc(a['kind'])} — {esc(a['place'])}, {when}")
    for r in reminders:
        when = datetime.fromisoformat(r["remind_at"]).astimezone(TZ).strftime("%d.%m.%Y %H:%M")
        lines.append(f"🔔 {esc(r['pet_name'] or 'Питомец')}: {esc(r['kind'])} — {when}")
    if len(lines) == 1:
        lines.append("Пока событий нет. Добавь запись или напоминание.")
    await message.answer("\n\n".join(lines))

# ---------- Background reminders ----------
async def reminder_worker():
    while True:
        try:
            now_iso = now_local().isoformat()
            with db() as conn:
                due = conn.execute(
                    """SELECT r.*, p.name AS pet_name FROM reminders r
                       LEFT JOIN pets p ON p.id=r.pet_id AND p.user_id=r.user_id
                       WHERE r.sent=0 AND r.remind_at<=?""",
                    (now_iso,),
                ).fetchall()
                # Mark first to reduce duplicate sends if the worker overlaps/restarts.
                for row in due:
                    conn.execute("UPDATE reminders SET sent=1 WHERE id=?", (row["id"],))
            for row in due:
                try:
                    when = datetime.fromisoformat(row["remind_at"]).astimezone(TZ)
                    await bot.send_message(
                        row["user_id"],
                        f"🔔 <b>Напоминание Pet Care Hub!</b>\n\n"
                        f"Пора: {esc(row['kind'])}\nПитомец: {esc(row['pet_name'] or 'питомец')}\n"
                        f"Дата: {when.strftime('%d.%m.%Y в %H:%M')}\n"
                        f"Комментарий: {esc(row['note'])}",
                    )
                except Exception:
                    log.exception("Could not send reminder id=%s", row["id"])
                    with db() as conn:
                        conn.execute("UPDATE reminders SET sent=0 WHERE id=?", (row["id"],))
        except Exception:
            log.exception("Reminder worker failed")
        await asyncio.sleep(20)

# ---------- FastAPI / Telegram webhook ----------
@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    me = await bot.get_me()
    log.info("Telegram bot authenticated: @%s (id=%s)", me.username, me.id)
    await bot.set_webhook(
        WEBHOOK_URL,
        secret_token=WEBHOOK_SECRET or None,
        allowed_updates=dp.resolve_used_update_types(),
        drop_pending_updates=False,
    )
    log.info("Webhook configured: %s", WEBHOOK_URL)
    worker = asyncio.create_task(reminder_worker())
    log.info("Pet Care Hub started")
    try:
        yield
    finally:
        worker.cancel()
        try:
            await worker
        except asyncio.CancelledError:
            pass
        try:
            await bot.delete_webhook()
        finally:
            await bot.session.close()

app = FastAPI(lifespan=lifespan)

@app.get("/")
async def home():
    return {
        "service": "Pet Care Hub",
        "status": "running",
        "bot": "connected",
        "webhook": WEBHOOK_URL,
    }

@app.get("/health")
async def health():
    return {"ok": True}

@app.post("/webhook")
async def webhook(request: Request):
    if WEBHOOK_SECRET:
        received = request.headers.get("X-Telegram-Bot-Api-Secret-Token")
        if received != WEBHOOK_SECRET:
            raise HTTPException(status_code=403, detail="Invalid webhook secret")
    try:
        payload = await request.json()
        update = Update.model_validate(payload, context={"bot": bot})
        await dp.feed_update(bot, update)
        return {"ok": True}
    except HTTPException:
        raise
    except Exception:
        log.exception("Failed to process Telegram update")
        raise HTTPException(status_code=500, detail="Update processing failed")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=PORT)
