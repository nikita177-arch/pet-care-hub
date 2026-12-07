import os
import asyncio
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from contextlib import asynccontextmanager
from typing import Any

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, Command
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message, Update, ReplyKeyboardMarkup, KeyboardButton
)
from fastapi import FastAPI, Request, HTTPException

# ============================================================
# PET CARE HUB — DEMO EDITION
# No database. All demo data lives in Python memory and is lost
# whenever the Render service restarts.
# ============================================================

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
PORT = int(os.getenv("PORT", "10000"))
TZ = ZoneInfo(os.getenv("TZ", "Europe/Moscow"))

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is not set")
if not WEBHOOK_URL:
    raise RuntimeError("WEBHOOK_URL or RENDER_EXTERNAL_HOSTNAME is required")

from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

bot = Bot(
    token=BOT_TOKEN,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML)
)

dp = Dispatcher(storage=MemoryStorage())

# In-memory storage, isolated by Telegram user ID.
# Shape: DATA[user_id] = {"pets": [], "documents": [], ...}
DATA: dict[int, dict[str, Any]] = {}

def user_data(user_id: int) -> dict[str, Any]:
    if user_id not in DATA:
        DATA[user_id] = {
            "pets": [],
            "documents": [],
            "appointments": [],
            "reminders": [],
            "weights": [],
            "expenses": [],
            "next_pet_id": 1,
            "next_item_id": 1,
        }
    return DATA[user_id]

def next_id(data: dict[str, Any], key: str = "next_item_id") -> int:
    result = data[key]
    data[key] += 1
    return result

def now() -> datetime:
    return datetime.now(TZ)

def esc(value: Any) -> str:
    text = str(value if value is not None else "")
    return (text.replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;").replace('"', "&quot;"))

def parse_date(value: str):
    return datetime.strptime(value.strip(), "%d.%m.%Y").date()

def parse_future_datetime(date_text: str, time_text: str) -> datetime:
    day = parse_date(date_text)
    clock = datetime.strptime(time_text.strip(), "%H:%M").time()
    result = datetime.combine(day, clock, tzinfo=TZ)
    if result <= now():
        raise ValueError("Дата и время должны быть в будущем.")
    return result

def get_pet(data: dict[str, Any], pet_id: int):
    return next((p for p in data["pets"] if p["id"] == pet_id), None)

def pet_list_text(data: dict[str, Any]) -> str:
    if not data["pets"]:
        return "Питомцев пока нет. Сначала добавь питомца."
    rows = []
    for p in data["pets"]:
        rows.append(
            f"#{p['id']} — <b>{esc(p['name'])}</b>\n"
            f"{esc(p['species'])} · {esc(p['breed'])}\n"
            f"Возраст: {esc(p['age'])} · Вес: {esc(p['weight'])} кг"
        )
    return "\n\n".join(rows)

def main_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🐾 Мои питомцы"), KeyboardButton(text="➕ Добавить питомца")],
            [KeyboardButton(text="📁 Документы"), KeyboardButton(text="🩺 Записи")],
            [KeyboardButton(text="🔔 Напоминания"), KeyboardButton(text="📋 История")],
            [KeyboardButton(text="⚖️ Вес и расходы"), KeyboardButton(text="🏥 Специалисты")],
            [KeyboardButton(text="ℹ️ Помощь")],
        ],
        resize_keyboard=True,
    )

def cancel_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ Отмена"), KeyboardButton(text="🏠 Меню")]],
        resize_keyboard=True,
    )

# Demo provider directory. These are sample entries, not real bookings.
PROVIDERS = [
    {"id": 1, "kind": "Ветеринар", "name": "ВетКлиника Лапа", "service": "Осмотр, вакцинация, анализы", "address": "Демо-адрес, не реальная клиника"},
    {"id": 2, "kind": "Ветеринар", "name": "Айболит+", "service": "Терапевт, консультации", "address": "Демо-адрес, не реальная клиника"},
    {"id": 3, "kind": "Грумер", "name": "Пушистый стиль", "service": "Стрижка, мытьё, уход", "address": "Демо-адрес, не реальный салон"},
    {"id": 4, "kind": "Грумер", "name": "Мокрый нос", "service": "Экспресс-груминг, когти", "address": "Демо-адрес, не реальный салон"},
]

class PetForm(StatesGroup):
    name = State()
    species = State()
    breed = State()
    age = State()
    weight = State()
    notes = State()

class DocumentForm(StatesGroup):
    pet = State()
    title = State()
    file = State()

class AppointmentForm(StatesGroup):
    pet = State()
    kind = State()
    provider = State()
    date = State()
    time = State()
    note = State()

class ReminderForm(StatesGroup):
    pet = State()
    kind = State()
    date = State()
    time = State()
    note = State()

class WeightForm(StatesGroup):
    pet = State()
    value = State()

class ExpenseForm(StatesGroup):
    pet = State()
    amount = State()
    category = State()
    note = State()

# -------------------- Common navigation --------------------

@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    user_data(message.from_user.id)
    await message.answer(
        "🌸 <b>Добро пожаловать в Pet Care Hub — DEMO!</b>\n\n"
        "Это демонстрационный кабинет владельца питомцев.\n"
        "Можно создавать карточки, добавлять документы, планировать визиты, "
        "вести напоминания, вес и расходы.\n\n"
        "⚠️ Данные хранятся только в оперативной памяти и исчезнут после "
        "перезапуска демо-сервиса.\n\nВыбери раздел 👇",
        reply_markup=main_keyboard(),
    )

@dp.message(Command("menu"))
@dp.message(F.text.in_({"🏠 Меню", "🏠 Главное меню"}))
async def menu(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Главное меню Pet Care Hub 🐾", reply_markup=main_keyboard())

@dp.message(Command("cancel"))
@dp.message(F.text == "❌ Отмена")
async def cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Действие отменено.", reply_markup=main_keyboard())

@dp.message(F.text == "ℹ️ Помощь")
@dp.message(Command("help"))
async def help_message(message: Message):
    await message.answer(
        "<b>Как пользоваться демоверсией</b>\n\n"
        "➕ Добавить питомца — создать карточку.\n"
        "🐾 Мои питомцы — список и подробности.\n"
        "📁 Документы — прикрепить файл или фото к питомцу.\n"
        "🩺 Записи — создать демо-запись к специалисту.\n"
        "🔔 Напоминания — запланировать событие.\n"
        "⚖️ Вес и расходы — вести динамику веса и траты.\n"
        "🏥 Специалисты — посмотреть демонстрационный каталог.\n"
        "📋 История — общая лента событий.\n\n"
        "Для выхода из любого сценария нажми «❌ Отмена» или «🏠 Меню»."
    )

# -------------------- Pets --------------------

@dp.message(F.text == "➕ Добавить питомца")
async def add_pet(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(PetForm.name)
    await message.answer("🐾 Как зовут питомца?", reply_markup=cancel_keyboard())

@dp.message(PetForm.name)
async def pet_name(message: Message, state: FSMContext):
    if not message.text or not message.text.strip():
        await message.answer("Введи имя текстом.")
        return
    await state.update_data(name=message.text.strip()[:50])
    await state.set_state(PetForm.species)
    await message.answer("Кто это? Например: собака, кошка, попугай.")

@dp.message(PetForm.species)
async def pet_species(message: Message, state: FSMContext):
    if not message.text or not message.text.strip():
        await message.answer("Укажи вид питомца.")
        return
    await state.update_data(species=message.text.strip()[:40])
    await state.set_state(PetForm.breed)
    await message.answer("Укажи породу. Если неизвестна — напиши «Не знаю».")

@dp.message(PetForm.breed)
async def pet_breed(message: Message, state: FSMContext):
    if not message.text or not message.text.strip():
        await message.answer("Укажи породу или напиши «Не знаю».")
        return
    await state.update_data(breed=message.text.strip()[:60])
    await state.set_state(PetForm.age)
    await message.answer("Возраст или дата рождения питомца? Например: 2 года.")

@dp.message(PetForm.age)
async def pet_age(message: Message, state: FSMContext):
    if not message.text or not message.text.strip():
        await message.answer("Укажи возраст текстом.")
        return
    await state.update_data(age=message.text.strip()[:40])
    await state.set_state(PetForm.weight)
    await message.answer("Текущий вес в кг. Например: 4.5. Если не знаешь — 0.")

@dp.message(PetForm.weight)
async def pet_weight(message: Message, state: FSMContext):
    try:
        value = float((message.text or "").replace(",", ".").strip())
        if value < 0 or value > 300:
            raise ValueError
    except ValueError:
        await message.answer("Введи вес числом от 0 до 300 кг. Например: 4.5.")
        return
    await state.update_data(weight=value)
    await state.set_state(PetForm.notes)
    await message.answer("Особенности, аллергии или питание? Если нечего добавить — напиши «Нет».")

@dp.message(PetForm.notes)
async def pet_notes(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Напиши текстом или «Нет».")
        return
    form = await state.get_data()
    data = user_data(message.from_user.id)
    pet_id = data["next_pet_id"]
    data["next_pet_id"] += 1
    pet = {
        "id": pet_id, "name": form["name"], "species": form["species"],
        "breed": form["breed"], "age": form["age"], "weight": form["weight"],
        "notes": message.text.strip()[:500], "created_at": now().isoformat(),
    }
    data["pets"].append(pet)
    if pet["weight"] > 0:
        data["weights"].append({
            "id": next_id(data), "pet_id": pet_id, "value": pet["weight"],
            "date": now().date().isoformat(), "created_at": now().isoformat()
        })
    await state.clear()
    await message.answer(
        f"🎉 Карточка создана!\n\n<b>{esc(pet['name'])}</b>\n"
        f"{esc(pet['species'])}, {esc(pet['breed'])}\n"
        f"Возраст: {esc(pet['age'])}\nВес: {pet['weight']:g} кг\n"
        f"Особенности: {esc(pet['notes'])}\n\nID карточки: #{pet_id}",
        reply_markup=main_keyboard(),
    )

@dp.message(F.text == "🐾 Мои питомцы")
async def my_pets(message: Message):
    data = user_data(message.from_user.id)
    if not data["pets"]:
        await message.answer("Питомцев пока нет. Нажми «➕ Добавить питомца».", reply_markup=main_keyboard())
        return
    await message.answer(
        "🐾 <b>Твои питомцы</b>\n\n" + pet_list_text(data) +
        "\n\nЧтобы посмотреть карточку подробнее, отправь команду /pet НОМЕР\n"
        "Чтобы удалить питомца: /delete_pet НОМЕР",
        reply_markup=main_keyboard(),
    )

@dp.message(Command("pet"))
async def pet_details(message: Message):
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Используй: /pet НОМЕР")
        return
    data = user_data(message.from_user.id)
    pet = get_pet(data, int(parts[1]))
    if not pet:
        await message.answer("Питомец не найден.")
        return
    docs = sum(1 for x in data["documents"] if x["pet_id"] == pet["id"])
    visits = sum(1 for x in data["appointments"] if x["pet_id"] == pet["id"])
    reminders = sum(1 for x in data["reminders"] if x["pet_id"] == pet["id"])
    await message.answer(
        f"🐾 <b>{esc(pet['name'])}</b> · карточка #{pet['id']}\n\n"
        f"Вид: {esc(pet['species'])}\nПорода: {esc(pet['breed'])}\n"
        f"Возраст: {esc(pet['age'])}\nВес: {pet['weight']:g} кг\n"
        f"Особенности: {esc(pet['notes'])}\n\n"
        f"Документы: {docs}\nЗаписи: {visits}\nНапоминания: {reminders}"
    )

@dp.message(Command("delete_pet"))
async def delete_pet(message: Message):
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Используй: /delete_pet НОМЕР")
        return
    data = user_data(message.from_user.id)
    pet_id = int(parts[1])
    pet = get_pet(data, pet_id)
    if not pet:
        await message.answer("Питомец не найден.")
        return
    data["pets"] = [p for p in data["pets"] if p["id"] != pet_id]
    for key in ("documents", "appointments", "reminders", "weights", "expenses"):
        data[key] = [x for x in data[key] if x["pet_id"] != pet_id]
    await message.answer(
        f"Карточка «{esc(pet['name'])}» и связанные демоданные удалены.",
        reply_markup=main_keyboard(),
    )

# -------------------- Documents --------------------

@dp.message(F.text == "📁 Документы")
async def documents_start(message: Message, state: FSMContext):
    await state.clear()
    data = user_data(message.from_user.id)
    if not data["pets"]:
        await message.answer("Сначала добавь питомца.", reply_markup=main_keyboard())
        return
    await state.set_state(DocumentForm.pet)
    await message.answer("К какому питомцу прикрепить документ?\n\n" + pet_list_text(data), reply_markup=cancel_keyboard())

@dp.message(DocumentForm.pet)
async def document_pet(message: Message, state: FSMContext):
    if not (message.text or "").strip().isdigit():
        await message.answer("Отправь номер питомца цифрами.")
        return
    data = user_data(message.from_user.id)
    pet_id = int(message.text.strip())
    if not get_pet(data, pet_id):
        await message.answer("Такого питомца нет. Попробуй ещё раз.")
        return
    await state.update_data(pet_id=pet_id)
    await state.set_state(DocumentForm.title)
    await message.answer("Как назвать документ? Например: Ветпаспорт, Анализ крови, Прививка.")

@dp.message(DocumentForm.title)
async def document_title(message: Message, state: FSMContext):
    if not message.text or not message.text.strip():
        await message.answer("Введи название документа.")
        return
    await state.update_data(title=message.text.strip()[:100])
    await state.set_state(DocumentForm.file)
    await message.answer("Теперь отправь фото или файл. В демоверсии сохраняется Telegram file_id, не сам файл в отдельном хранилище.")

@dp.message(DocumentForm.file, F.document | F.photo)
async def document_file(message: Message, state: FSMContext):
    form = await state.get_data()
    data = user_data(message.from_user.id)
    pet = get_pet(data, form["pet_id"])
    if message.document:
        file_id = message.document.file_id
        file_name = message.document.file_name or "Файл"
        file_type = message.document.mime_type or "document"
    else:
        file_id = message.photo[-1].file_id
        file_name = "Фотография"
        file_type = "photo"
    data["documents"].append({
        "id": next_id(data), "pet_id": form["pet_id"], "title": form["title"],
        "file_id": file_id, "file_name": file_name, "file_type": file_type,
        "created_at": now().isoformat()
    })
    await state.clear()
    await message.answer(
        f"✅ Документ «{esc(form['title'])}» прикреплён к питомцу {esc(pet['name'])}.\n"
        "Посмотреть список: /documents",
        reply_markup=main_keyboard(),
    )

@dp.message(DocumentForm.file)
async def document_wrong_file(message: Message):
    await message.answer("Пришли фото или файл, либо нажми «❌ Отмена».")

@dp.message(Command("documents"))
async def documents_list(message: Message):
    data = user_data(message.from_user.id)
    if not data["documents"]:
        await message.answer("Документов пока нет.")
        return
    rows = []
    for d in data["documents"]:
        pet = get_pet(data, d["pet_id"])
        rows.append(f"#{d['id']} · <b>{esc(d['title'])}</b>\nПитомец: {esc(pet['name'] if pet else 'удалён')}\nТип: {esc(d['file_name'])}")
    await message.answer("📁 <b>Документы</b>\n\n" + "\n\n".join(rows))

# -------------------- Providers and appointments --------------------

@dp.message(F.text == "🏥 Специалисты")
async def providers_list(message: Message):
    lines = ["🏥 <b>Демо-каталог специалистов</b>\n"]
    for p in PROVIDERS:
        lines.append(
            f"#{p['id']} · <b>{esc(p['name'])}</b>\n"
            f"{esc(p['kind'])}: {esc(p['service'])}\n"
            f"Адрес: {esc(p['address'])}"
        )
    lines.append("\nЭто тестовые карточки, не реальные организации. Для записи нажми «🩺 Записи».")
    await message.answer("\n\n".join(lines), reply_markup=main_keyboard())

@dp.message(F.text == "🩺 Записи")
async def appointment_start(message: Message, state: FSMContext):
    await state.clear()
    data = user_data(message.from_user.id)
    if not data["pets"]:
        await message.answer("Сначала добавь питомца.", reply_markup=main_keyboard())
        return
    await state.set_state(AppointmentForm.pet)
    await message.answer("Для кого нужна запись?\n\n" + pet_list_text(data), reply_markup=cancel_keyboard())

@dp.message(AppointmentForm.pet)
async def appointment_pet(message: Message, state: FSMContext):
    if not (message.text or "").strip().isdigit():
        await message.answer("Введи номер питомца цифрами.")
        return
    data = user_data(message.from_user.id)
    pet_id = int(message.text.strip())
    if not get_pet(data, pet_id):
        await message.answer("Питомец не найден.")
        return
    await state.update_data(pet_id=pet_id)
    await state.set_state(AppointmentForm.kind)
    await message.answer("К кому записываем? Напиши «Ветеринар» или «Грумер».")

@dp.message(AppointmentForm.kind)
async def appointment_kind(message: Message, state: FSMContext):
    value = (message.text or "").strip().lower()
    if "вет" in value:
        kind = "Ветеринар"
    elif "грум" in value:
        kind = "Грумер"
    else:
        await message.answer("Выбери тип: Ветеринар или Грумер.")
        return
    await state.update_data(kind=kind)
    matches = [p for p in PROVIDERS if p["kind"] == kind]
    text = "\n\n".join(f"#{p['id']} — {p['name']}\n{p['service']}" for p in matches)
    await state.set_state(AppointmentForm.provider)
    await message.answer("Выбери специалиста по номеру:\n\n" + text)

@dp.message(AppointmentForm.provider)
async def appointment_provider(message: Message, state: FSMContext):
    if not (message.text or "").strip().isdigit():
        await message.answer("Отправь номер специалиста.")
        return
    form = await state.get_data()
    provider = next((p for p in PROVIDERS if p["id"] == int(message.text.strip()) and p["kind"] == form["kind"]), None)
    if not provider:
        await message.answer("Нет такого специалиста в выбранной категории. Проверь номер.")
        return
    await state.update_data(provider_id=provider["id"], provider_name=provider["name"])
    await state.set_state(AppointmentForm.date)
    await message.answer("Дата визита ДД.ММ.ГГГГ, например 25.12.2026.")

@dp.message(AppointmentForm.date)
async def appointment_date(message: Message, state: FSMContext):
    try:
        parse_date(message.text or "")
    except ValueError:
        await message.answer("Неверная дата. Используй формат ДД.ММ.ГГГГ.")
        return
    await state.update_data(date=message.text.strip())
    await state.set_state(AppointmentForm.time)
    await message.answer("Время визита ЧЧ:ММ, например 14:30.")

@dp.message(AppointmentForm.time)
async def appointment_time(message: Message, state: FSMContext):
    form = await state.get_data()
    try:
        parse_future_datetime(form["date"], message.text or "")
    except ValueError as exc:
        await message.answer(str(exc) if "будущем" in str(exc) else "Неверное время. Формат ЧЧ:ММ, например 14:30.")
        return
    await state.update_data(time=message.text.strip())
    await state.set_state(AppointmentForm.note)
    await message.answer("Комментарий к визиту или напиши «Нет».")

@dp.message(AppointmentForm.note)
async def appointment_note(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Напиши комментарий текстом.")
        return
    form = await state.get_data()
    data = user_data(message.from_user.id)
    pet = get_pet(data, form["pet_id"])
    visit_at = parse_future_datetime(form["date"], form["time"])
    # Avoid accidental duplicate appointments for the same pet/time/provider.
    duplicate = any(
        a["pet_id"] == form["pet_id"] and a["visit_at"] == visit_at.isoformat()
        and a["provider_id"] == form["provider_id"]
        for a in data["appointments"]
    )
    if duplicate:
        await message.answer("Похоже, такая запись уже существует. Измени дату или время.")
        return
    appointment = {
        "id": next_id(data), "pet_id": form["pet_id"], "kind": form["kind"],
        "provider_id": form["provider_id"], "provider_name": form["provider_name"],
        "visit_at": visit_at.isoformat(), "note": message.text.strip()[:300],
        "status": "Запланирована", "created_at": now().isoformat()
    }
    data["appointments"].append(appointment)
    await state.clear()
    await message.answer(
        f"✅ <b>Демо-запись создана</b>\n\nПитомец: {esc(pet['name'])}\n"
        f"Специалист: {esc(appointment['provider_name'])}\n"
        f"Дата: {visit_at.strftime('%d.%m.%Y в %H:%M')}\n"
        f"Комментарий: {esc(appointment['note'])}\n\n"
        f"Номер записи: #{appointment['id']}\n"
        "Это запись внутри демобота, специалист не получил уведомление.",
        reply_markup=main_keyboard(),
    )

@dp.message(Command("appointments"))
async def appointments_list(message: Message):
    data = user_data(message.from_user.id)
    if not data["appointments"]:
        await message.answer("Записей пока нет.")
        return
    rows = []
    for a in sorted(data["appointments"], key=lambda x: x["visit_at"]):
        pet = get_pet(data, a["pet_id"])
        dt = datetime.fromisoformat(a["visit_at"]).strftime("%d.%m.%Y в %H:%M")
        rows.append(f"#{a['id']} · {esc(pet['name'] if pet else 'Питомец')}\n{esc(a['kind'])}: {esc(a['provider_name'])}\n{dt}\nСтатус: {esc(a['status'])}")
    await message.answer("🩺 <b>Записи</b>\n\n" + "\n\n".join(rows) + "\n\nОтменить: /cancel_visit НОМЕР")

@dp.message(Command("cancel_visit"))
async def cancel_visit(message: Message):
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Используй: /cancel_visit НОМЕР")
        return
    data = user_data(message.from_user.id)
    item = next((a for a in data["appointments"] if a["id"] == int(parts[1])), None)
    if not item:
        await message.answer("Запись не найдена.")
        return
    item["status"] = "Отменена"
    await message.answer(f"Запись #{item['id']} отменена в демоверсии.")

# -------------------- Reminders --------------------

@dp.message(F.text == "🔔 Напоминания")
async def reminder_start(message: Message, state: FSMContext):
    await state.clear()
    data = user_data(message.from_user.id)
    if not data["pets"]:
        await message.answer("Сначала добавь питомца.", reply_markup=main_keyboard())
        return
    await state.set_state(ReminderForm.pet)
    await message.answer("Для кого создать напоминание?\n\n" + pet_list_text(data), reply_markup=cancel_keyboard())

@dp.message(ReminderForm.pet)
async def reminder_pet(message: Message, state: FSMContext):
    if not (message.text or "").strip().isdigit():
        await message.answer("Введи номер питомца.")
        return
    data = user_data(message.from_user.id)
    pet_id = int(message.text.strip())
    if not get_pet(data, pet_id):
        await message.answer("Питомец не найден.")
        return
    await state.update_data(pet_id=pet_id)
    await state.set_state(ReminderForm.kind)
    await message.answer("О чём напомнить? Например: прививка, лекарство, обработка, груминг.")

@dp.message(ReminderForm.kind)
async def reminder_kind(message: Message, state: FSMContext):
    if not message.text or not message.text.strip():
        await message.answer("Напиши, о чём напомнить.")
        return
    await state.update_data(kind=message.text.strip()[:100])
    await state.set_state(ReminderForm.date)
    await message.answer("Дата напоминания ДД.ММ.ГГГГ.")

@dp.message(ReminderForm.date)
async def reminder_date(message: Message, state: FSMContext):
    try:
        parse_date(message.text or "")
    except ValueError:
        await message.answer("Неверная дата. Пример: 25.12.2026.")
        return
    await state.update_data(date=message.text.strip())
    await state.set_state(ReminderForm.time)
    await message.answer("Время ЧЧ:ММ, например 09:00.")

@dp.message(ReminderForm.time)
async def reminder_time(message: Message, state: FSMContext):
    form = await state.get_data()
    try:
        parse_future_datetime(form["date"], message.text or "")
    except ValueError as exc:
        await message.answer(str(exc) if "будущем" in str(exc) else "Неверное время. Формат ЧЧ:ММ.")
        return
    await state.update_data(time=message.text.strip())
    await state.set_state(ReminderForm.note)
    await message.answer("Комментарий или напиши «Нет».")

@dp.message(ReminderForm.note)
async def reminder_note(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Напиши комментарий текстом.")
        return
    form = await state.get_data()
    data = user_data(message.from_user.id)
    pet = get_pet(data, form["pet_id"])
    remind_at = parse_future_datetime(form["date"], form["time"])
    reminder = {
        "id": next_id(data), "pet_id": form["pet_id"], "kind": form["kind"],
        "remind_at": remind_at.isoformat(), "note": message.text.strip()[:300],
        "sent": False, "created_at": now().isoformat()
    }
    data["reminders"].append(reminder)
    await state.clear()
    await message.answer(
        f"🔔 Напоминание создано!\n\nПитомец: {esc(pet['name'])}\n"
        f"Событие: {esc(reminder['kind'])}\n"
        f"Дата: {remind_at.strftime('%d.%m.%Y в %H:%M')}\n"
        f"Комментарий: {esc(reminder['note'])}\n\n"
        "Напоминание будет отправлено, пока демосервис работает. "
        "После перезапуска данные сбросятся.",
        reply_markup=main_keyboard(),
    )

@dp.message(Command("reminders"))
async def reminders_list(message: Message):
    data = user_data(message.from_user.id)
    if not data["reminders"]:
        await message.answer("Напоминаний пока нет.")
        return
    rows = []
    for r in sorted(data["reminders"], key=lambda x: x["remind_at"]):
        pet = get_pet(data, r["pet_id"])
        dt = datetime.fromisoformat(r["remind_at"]).strftime("%d.%m.%Y в %H:%M")
        rows.append(f"#{r['id']} · {esc(pet['name'] if pet else 'Питомец')}\n{esc(r['kind'])} — {dt}\n{'Отправлено' if r['sent'] else 'Ожидает'}")
    await message.answer("🔔 <b>Напоминания</b>\n\n" + "\n\n".join(rows))

async def reminder_worker():
    while True:
        try:
            current = now()
            for user_id, data in list(DATA.items()):
                for reminder in data["reminders"]:
                    if reminder["sent"]:
                        continue
                    due = datetime.fromisoformat(reminder["remind_at"])
                    if due <= current:
                        pet = get_pet(data, reminder["pet_id"])
                        try:
                            await bot.send_message(
                                user_id,
                                f"🔔 <b>Pet Care Hub — напоминание</b>\n\n"
                                f"Питомец: {esc(pet['name'] if pet else 'Питомец')}\n"
                                f"Событие: {esc(reminder['kind'])}\n"
                                f"Комментарий: {esc(reminder['note'])}"
                            )
                            reminder["sent"] = True
                        except Exception:
                            log.exception("Failed to send demo reminder id=%s", reminder["id"])
        except Exception:
            log.exception("Reminder worker error")
        await asyncio.sleep(15)

# -------------------- Weight and expenses --------------------

@dp.message(F.text == "⚖️ Вес и расходы")
async def stats_menu(message: Message):
    await message.answer(
        "⚖️ <b>Учёт питомца</b>\n\n"
        "/add_weight — добавить измерение веса\n"
        "/weights — история веса\n"
        "/add_expense — добавить расход\n"
        "/expenses — список расходов и сумма\n\n"
        "Все значения демонстрационные и хранятся в памяти."
    )

@dp.message(Command("add_weight"))
async def add_weight_start(message: Message, state: FSMContext):
    data = user_data(message.from_user.id)
    if not data["pets"]:
        await message.answer("Сначала добавь питомца.")
        return
    await state.clear()
    await state.set_state(WeightForm.pet)
    await message.answer("Номер питомца:\n\n" + pet_list_text(data), reply_markup=cancel_keyboard())

@dp.message(WeightForm.pet)
async def add_weight_pet(message: Message, state: FSMContext):
    if not (message.text or "").strip().isdigit():
        await message.answer("Введи номер питомца.")
        return
    data = user_data(message.from_user.id)
    pet_id = int(message.text.strip())
    if not get_pet(data, pet_id):
        await message.answer("Питомец не найден.")
        return
    await state.update_data(pet_id=pet_id)
    await state.set_state(WeightForm.value)
    await message.answer("Введи вес в кг, например 4.7.")

@dp.message(WeightForm.value)
async def add_weight_value(message: Message, state: FSMContext):
    try:
        value = float((message.text or "").replace(",", ".").strip())
        if not 0 < value <= 300:
            raise ValueError
    except ValueError:
        await message.answer("Вес должен быть числом больше 0 и не более 300 кг.")
        return
    form = await state.get_data()
    data = user_data(message.from_user.id)
    data["weights"].append({
        "id": next_id(data), "pet_id": form["pet_id"], "value": value,
        "date": now().date().isoformat(), "created_at": now().isoformat()
    })
    pet = get_pet(data, form["pet_id"])
    pet["weight"] = value
    await state.clear()
    await message.answer(f"Вес {esc(pet['name'])} обновлён: {value:g} кг.", reply_markup=main_keyboard())

@dp.message(Command("weights"))
async def weights_list(message: Message):
    data = user_data(message.from_user.id)
    if not data["weights"]:
        await message.answer("Истории веса пока нет.")
        return
    rows = []
    for w in sorted(data["weights"], key=lambda x: x["created_at"], reverse=True):
        pet = get_pet(data, w["pet_id"])
        rows.append(f"{esc(pet['name'] if pet else 'Питомец')}: {w['value']:g} кг · {w['date']}")
    await message.answer("⚖️ <b>История веса</b>\n\n" + "\n".join(rows))

@dp.message(Command("add_expense"))
async def add_expense_start(message: Message, state: FSMContext):
    data = user_data(message.from_user.id)
    if not data["pets"]:
        await message.answer("Сначала добавь питомца.")
        return
    await state.clear()
    await state.set_state(ExpenseForm.pet)
    await message.answer("Для какого питомца расход?\n\n" + pet_list_text(data), reply_markup=cancel_keyboard())

@dp.message(ExpenseForm.pet)
async def expense_pet(message: Message, state: FSMContext):
    if not (message.text or "").strip().isdigit():
        await message.answer("Введи номер питомца.")
        return
    data = user_data(message.from_user.id)
    pet_id = int(message.text.strip())
    if not get_pet(data, pet_id):
        await message.answer("Питомец не найден.")
        return
    await state.update_data(pet_id=pet_id)
    await state.set_state(ExpenseForm.amount)
    await message.answer("Сумма расхода в рублях, например 2500.")

@dp.message(ExpenseForm.amount)
async def expense_amount(message: Message, state: FSMContext):
    try:
        amount = float((message.text or "").replace(",", ".").replace(" ", ""))
        if not 0 < amount <= 10000000:
            raise ValueError
    except ValueError:
        await message.answer("Введи сумму числом больше 0.")
        return
    await state.update_data(amount=amount)
    await state.set_state(ExpenseForm.category)
    await message.answer("Категория расхода? Например: ветеринар, корм, груминг, лекарства.")

@dp.message(ExpenseForm.category)
async def expense_category(message: Message, state: FSMContext):
    if not message.text or not message.text.strip():
        await message.answer("Укажи категорию.")
        return
    await state.update_data(category=message.text.strip()[:60])
    await state.set_state(ExpenseForm.note)
    await message.answer("Комментарий или название покупки. Если нет — напиши «Нет».")

@dp.message(ExpenseForm.note)
async def expense_note(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Напиши комментарий текстом.")
        return
    form = await state.get_data()
    data = user_data(message.from_user.id)
    pet = get_pet(data, form["pet_id"])
    item = {
        "id": next_id(data), "pet_id": form["pet_id"], "amount": form["amount"],
        "category": form["category"], "note": message.text.strip()[:200],
        "date": now().date().isoformat()
    }
    data["expenses"].append(item)
    await state.clear()
    await message.answer(
        f"Расход добавлен: {item['amount']:,.2f} ₽\n"
        f"Питомец: {esc(pet['name'])}\nКатегория: {esc(item['category'])}",
        reply_markup=main_keyboard(),
    )

@dp.message(Command("expenses"))
async def expenses_list(message: Message):
    data = user_data(message.from_user.id)
    if not data["expenses"]:
        await message.answer("Расходов пока нет.")
        return
    total = sum(x["amount"] for x in data["expenses"])
    rows = []
    for x in sorted(data["expenses"], key=lambda x: x["date"], reverse=True):
        pet = get_pet(data, x["pet_id"])
        rows.append(f"#{x['id']} · {esc(pet['name'] if pet else 'Питомец')}\n{x['amount']:,.2f} ₽ · {esc(x['category'])} · {x['date']}\n{esc(x['note'])}")
    await message.answer(f"💳 <b>Расходы</b>\n\nИтого: <b>{total:,.2f} ₽</b>\n\n" + "\n\n".join(rows))

# -------------------- History and dashboard --------------------

@dp.message(F.text == "📋 История")
async def history(message: Message):
    data = user_data(message.from_user.id)
    events = []
    for a in data["appointments"]:
        pet = get_pet(data, a["pet_id"])
        events.append((a["visit_at"], f"🩺 {esc(pet['name'] if pet else 'Питомец')}: {esc(a['provider_name'])} — {esc(a['status'])}"))
    for r in data["reminders"]:
        pet = get_pet(data, r["pet_id"])
        events.append((r["remind_at"], f"🔔 {esc(pet['name'] if pet else 'Питомец')}: {esc(r['kind'])}"))
    for d in data["documents"]:
        pet = get_pet(data, d["pet_id"])
        events.append((d["created_at"], f"📁 {esc(pet['name'] if pet else 'Питомец')}: документ «{esc(d['title'])}»"))
    for e in data["expenses"]:
        pet = get_pet(data, e["pet_id"])
        events.append((e["date"], f"💳 {esc(pet['name'] if pet else 'Питомец')}: {e['amount']:,.2f} ₽ — {esc(e['category'])}"))
    if not events:
        await message.answer("История пока пуста. Добавь питомца, запись или напоминание.")
        return
    events.sort(key=lambda x: x[0], reverse=True)
    await message.answer("📋 <b>История Pet Care Hub</b>\n\n" + "\n\n".join(x[1] for x in events[:30]))

@dp.message(Command("dashboard"))
async def dashboard(message: Message):
    data = user_data(message.from_user.id)
    upcoming = sum(1 for a in data["appointments"] if a["status"] == "Запланирована")
    pending = sum(1 for r in data["reminders"] if not r["sent"])
    spent = sum(x["amount"] for x in data["expenses"])
    await message.answer(
        "📊 <b>Сводка Pet Care Hub</b>\n\n"
        f"Питомцев: {len(data['pets'])}\n"
        f"Документов: {len(data['documents'])}\n"
        f"Запланированных визитов: {upcoming}\n"
        f"Ожидающих напоминаний: {pending}\n"
        f"Расходы всего: {spent:,.2f} ₽\n\n"
        "Подробные разделы доступны в главном меню."
    )

# Catch-all diagnostic handler. Specific handlers above get priority.
@dp.message()
async def fallback(message: Message):
    log.info("Unmatched message user_id=%s text=%r", message.from_user.id if message.from_user else None, message.text)
    await message.answer(
        "Не совсем понял запрос 🙈\n\n"
        "Используй кнопки меню или /menu. Для списка команд нажми «ℹ️ Помощь».",
        reply_markup=main_keyboard(),
    )

# -------------------- FastAPI / Telegram webhook --------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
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
    log.info("Pet Care Hub DEMO started; in-memory data only")
    try:
        yield
    finally:
        worker.cancel()
        try:
            await worker
        except asyncio.CancelledError:
            pass
        try:
            # Do not delete webhook on ordinary process shutdown/redeploy:
            # Render may restart the process and the new instance will reuse it.
            pass
        finally:
            await bot.session.close()

app = FastAPI(lifespan=lifespan)

@app.get("/")
async def home():
    return {
        "service": "Pet Care Hub",
        "edition": "DEMO",
        "status": "running",
        "storage": "in-memory",
        "webhook": WEBHOOK_URL,
    }

@app.get("/health")
async def health():
    return {"ok": True, "storage": "in-memory"}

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
    uvicorn.run(app, host="0.0.0.0", port=PORT)
