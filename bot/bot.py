
import os
import asyncio
import logging
from datetime import datetime
from zoneinfo import ZoneInfo
from contextlib import asynccontextmanager

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, Command
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message, Update, ReplyKeyboardMarkup, KeyboardButton
)
from fastapi import FastAPI, Request, HTTPException

# --------------------------------------------------
# НАСТРОЙКИ
# --------------------------------------------------

logging.basicConfig(level=logging.INFO)
TOKEN = os.getenv("BOT_TOKEN")
HOST = os.getenv("RENDER_EXTERNAL_HOSTNAME")
PORT = int(os.getenv("PORT", "10000"))
TZ = ZoneInfo("Europe/Moscow")

if not TOKEN:
    raise RuntimeError("Не задан BOT_TOKEN")

if not HOST:
    raise RuntimeError("Не найден адрес Render")

WEBHOOK_PATH = "/webhook"
WEBHOOK_URL = f"https://{HOST}{WEBHOOK_PATH}"

bot = Bot(token=TOKEN)
dp = Dispatcher(storage=MemoryStorage())

# Демонстрационное хранилище в оперативной памяти
users = {}
next_pet_id = 1
next_item_id = 1

# --------------------------------------------------
# КЛАВИАТУРЫ
# --------------------------------------------------

main_keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="🐾 Мои питомцы"),
         KeyboardButton(text="➕ Добавить питомца")],
        [KeyboardButton(text="📁 Документы"),
         KeyboardButton(text="🩺 Записи")],
        [KeyboardButton(text="🔔 Напоминания"),
         KeyboardButton(text="📋 История")],
        [KeyboardButton(text="ℹ️ Помощь")]
    ],
    resize_keyboard=True
)

cancel_keyboard = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="❌ Отмена")]],
    resize_keyboard=True
)

# --------------------------------------------------
# СОСТОЯНИЯ ДИАЛОГА
# --------------------------------------------------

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

class DeleteForm(StatesGroup):
    pet_id = State()

# --------------------------------------------------
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# --------------------------------------------------

def get_user(user_id):
    if user_id not in users:
        users[user_id] = {
            "pets": {},
            "documents": [],
            "appointments": [],
            "reminders": []
        }
    return users[user_id]


def get_pet_list(user_id):
    pets = get_user(user_id)["pets"]
    if not pets:
        return "Питомцев пока нет. Нажми «➕ Добавить питомца»."
    result = ["🐾 <b>Твои питомцы:</b>\n"]
    for pet_id, pet in pets.items():
        result.append(
            f"#{pet_id} — <b>{pet['name']}</b> "
            f"({pet['species']}, {pet['breed']})\n"
            f"Возраст: {pet['age']}, вес: {pet['weight']}"
        )
    return "\n\n".join(result)


def find_pet(user_id, pet_id):
    return get_user(user_id)["pets"].get(pet_id)


def parse_date(value):
    return datetime.strptime(value, "%d.%m.%Y").date()


def parse_datetime(date_value, time_value):
    d = parse_date(date_value)
    t = datetime.strptime(time_value, "%H:%M").time()
    return datetime.combine(d, t, tzinfo=TZ)


def pet_choice_text(user_id):
    pets = get_user(user_id)["pets"]
    if not pets:
        return None
    return "\n".join(
        f"{pid} — {pet['name']}" for pid, pet in pets.items()
    )


async def ask_pet(message, state):
    choices = pet_choice_text(message.from_user.id)
    if not choices:
        await message.answer(
            "Сначала добавь питомца через «➕ Добавить питомца»."
        )
        await state.clear()
        return False
    await message.answer(
        "Выбери питомца, отправив его номер:\n\n" + choices,
        reply_markup=cancel_keyboard
    )
    return True


# --------------------------------------------------
# СТАРТ И ПОМОЩЬ
# --------------------------------------------------

@dp.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    get_user(message.from_user.id)
    await message.answer(
        "🌸 <b>Добро пожаловать в Pet Care Hub!</b>\n\n"
        "Твой цифровой помощник по уходу за питомцами.\n\n"
        "Здесь можно хранить профили животных, документы, "
        "записи к специалистам и напоминания.\n\n"
        "Выбери нужный раздел в меню 👇",
        reply_markup=main_keyboard
    )


@dp.message(Command("menu"))
@dp.message(F.text == "🏠 Главное меню")
async def menu(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Главное меню Pet Care Hub 🐾",
                         reply_markup=main_keyboard)


@dp.message(Command("help"))
@dp.message(F.text == "ℹ️ Помощь")
async def help_message(message: Message):
    await message.answer(
        "<b>Pet Care Hub — помощь</b>\n\n"
        "🐾 Мои питомцы — список и карточки животных.\n"
        "➕ Добавить питомца — создание профиля.\n"
        "📁 Документы — загрузка паспортов и анализов.\n"
        "🩺 Записи — визиты к врачу и грумеру.\n"
        "🔔 Напоминания — прививки, лекарства и уход.\n"
        "📋 История — прошедшие и будущие события.\n\n"
        "Для отмены любого действия нажми «❌ Отмена»."
    )


@dp.message(F.text == "❌ Отмена")
async def cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "Действие отменено. Возвращаемся в меню.",
        reply_markup=main_keyboard
    )


# --------------------------------------------------
# ПИТОМЦЫ
# --------------------------------------------------

@dp.message(F.text == "➕ Добавить питомца")
async def add_pet(message: Message, state: FSMContext):
    await state.clear()
    await state.set_state(PetForm.name)
    await message.answer(
        "🐾 Как зовут питомца?",
        reply_markup=cancel_keyboard
    )


@dp.message(PetForm.name)
async def pet_name(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Введи имя текстом.")
        return
    await state.update_data(name=message.text.strip()[:50])
    await state.set_state(PetForm.species)
    await message.answer("Кто это? Например: собака, кошка, попугай.")


@dp.message(PetForm.species)
async def pet_species(message: Message, state: FSMContext):
    await state.update_data(species=message.text[:40])
    await state.set_state(PetForm.breed)
    await message.answer("Укажи породу. Если неизвестна, напиши «Не знаю».")


@dp.message(PetForm.breed)
async def pet_breed(message: Message, state: FSMContext):
    await state.update_data(breed=message.text[:60])
    await state.set_state(PetForm.age)
    await message.answer("Сколько лет питомцу? Например: 2 года.")


@dp.message(PetForm.age)
async def pet_age(message: Message, state: FSMContext):
    await state.update_data(age=message.text[:30])
    await state.set_state(PetForm.weight)
    await message.answer("Укажи вес в кг. Например: 4.5 или «Не знаю».")


@dp.message(PetForm.weight)
async def pet_weight(message: Message, state: FSMContext):
    global next_pet_id
    data = await state.get_data()
    data["weight"] = message.text[:20]
    user = get_user(message.from_user.id)
    pet_id = next_pet_id
    next_pet_id += 1
    user["pets"][pet_id] = {
        **data,
        "created": datetime.now(TZ).strftime("%d.%m.%Y")
    }
    await state.clear()
    await message.answer(
        f"🎉 Питомец <b>{data['name']}</b> добавлен!\n\n"
        f"Вид: {data['species']}\n"
        f"Порода: {data['breed']}\n"
        f"Возраст: {data['age']}\n"
        f"Вес: {data['weight']} кг\n"
        f"Номер карточки: #{pet_id}",
        reply_markup=main_keyboard
    )


@dp.message(F.text == "🐾 Мои питомцы")
async def my_pets(message: Message):
    await message.answer(get_pet_list(message.from_user.id),
                         reply_markup=main_keyboard)


@dp.message(Command("delete_pet"))
async def delete_pet_command(message: Message, state: FSMContext):
    await state.clear()
    if await ask_pet(message, state):
        await state.set_state(DeleteForm.pet_id)


@dp.message(DeleteForm.pet_id)
async def delete_pet(message: Message, state: FSMContext):
    user = get_user(message.from_user.id)
    try:
        pet_id = int(message.text)
    except (ValueError, TypeError):
        await message.answer("Отправь номер питомца цифрами.")
        return
    if pet_id not in user["pets"]:
        await message.answer("Питомец с таким номером не найден.")
        return
    name = user["pets"].pop(pet_id)["name"]
    user["documents"] = [
        x for x in user["documents"] if x["pet_id"] != pet_id
    ]
    user["appointments"] = [
        x for x in user["appointments"] if x["pet_id"] != pet_id
    ]
    user["reminders"] = [
        x for x in user["reminders"] if x["pet_id"] != pet_id
    ]
    await state.clear()
    await message.answer(
        f"Карточка {name} и связанные демонстрационные данные удалены.",
        reply_markup=main_keyboard
    )


# --------------------------------------------------
# ДОКУМЕНТЫ
# --------------------------------------------------

@dp.message(F.text == "📁 Документы")
async def documents_start(message: Message, state: FSMContext):
    await state.clear()
    if await ask_pet(message, state):
        await state.set_state(DocumentForm.pet)


@dp.message(DocumentForm.pet)
async def document_pet(message: Message, state: FSMContext):
    try:
        pet_id = int(message.text)
    except (ValueError, TypeError):
        await message.answer("Введи номер питомца цифрами.")
        return
    if not find_pet(message.from_user.id, pet_id):
        await message.answer("Такого питомца нет. Попробуй ещё раз.")
        return
    await state.update_data(pet_id=pet_id)
    await state.set_state(DocumentForm.file)
    await message.answer(
        "📎 Отправь документ или фотографию.\n"
        "Например: ветеринарный паспорт, анализ или справку."
    )


@dp.message(DocumentForm.file, F.document | F.photo)
async def document_upload(message: Message, state: FSMContext):
    global next_item_id
    data = await state.get_data()
    if message.document:
        file_id = message.document.file_id
        filename = message.document.file_name or "Документ"
        file_type = "Файл"
    else:
        file_id = message.photo[-1].file_id
        filename = "Фотография"
        file_type = "Фото"
    item_id = next_item_id
    next_item_id += 1
    get_user(message.from_user.id)["documents"].append({
        "id": item_id,
        "pet_id": data["pet_id"],
        "file_id": file_id,
        "name": filename,
        "type": file_type,
        "date": datetime.now(TZ).strftime("%d.%m.%Y")
    })
    await state.clear()
    await message.answer(
        "✅ Документ сохранён в демоверсии!",
        reply_markup=main_keyboard
    )


@dp.message(DocumentForm.file)
async def document_wrong_file(message: Message):
    await message.answer("Пришли PDF, другой файл или фотографию.")


@dp.message(Command("documents"))
async def documents_list(message: Message):
    docs = get_user(message.from_user.id)["documents"]
    if not docs:
        await message.answer("Документов пока нет.")
        return
    result = ["📁 <b>Документы:</b>\n"]
    for doc in docs:
        pet = find_pet(message.from_user.id, doc["pet_id"])
        pet_name = pet["name"] if pet else "Удалённый питомец"
        result.append(
            f"#{doc['id']} — {doc['name']}\n"
            f"Питомец: {pet_name}; {doc['type']}; {doc['date']}"
        )
    await message.answer("\n\n".join(result))


# --------------------------------------------------
# ЗАПИСЬ К ВРАЧУ И ГРУМЕРУ
# --------------------------------------------------

@dp.message(F.text == "🩺 Записи")
async def appointment_start(message: Message, state: FSMContext):
    await state.clear()
    if await ask_pet(message, state):
        await state.set_state(AppointmentForm.pet)


@dp.message(AppointmentForm.pet)
async def appointment_pet(message: Message, state: FSMContext):
    try:
        pet_id = int(message.text)
    except (ValueError, TypeError):
        await message.answer("Введи номер питомца цифрами.")
        return
    if not find_pet(message.from_user.id, pet_id):
        await message.answer("Такого питомца нет.")
        return
    await state.update_data(pet_id=pet_id)
    await state.set_state(AppointmentForm.kind)
    await message.answer("К кому записываем? Ветеринар или грумер?")


@dp.message(AppointmentForm.kind)
async def appointment_kind(message: Message, state: FSMContext):
    await state.update_data(kind=message.text[:50])
    await state.set_state(AppointmentForm.place)
    await message.answer("Название клиники или салона?")


@dp.message(AppointmentForm.place)
async def appointment_place(message: Message, state: FSMContext):
    await state.update_data(place=message.text[:100])
    await state.set_state(AppointmentForm.date)
    await message.answer("Дата визита в формате ДД.ММ.ГГГГ, например 25.12.2026.")


@dp.message(AppointmentForm.date)
async def appointment_date(message: Message, state: FSMContext):
    try:
        parse_date(message.text)
    except (ValueError, TypeError):
        await message.answer("Неверная дата. Пример: 25.12.2026.")
        return
    await state.update_data(date=message.text)
    await state.set_state(AppointmentForm.time)
    await message.answer("Время визита в формате ЧЧ:ММ, например 14:30.")


@dp.message(AppointmentForm.time)
async def appointment_time(message: Message, state: FSMContext):
    try:
        when = parse_datetime(
            (await state.get_data())["date"], message.text
        )
    except (ValueError, TypeError, KeyError):
        await message.answer("Неверное время. Пример: 14:30.")
        return
    if when <= datetime.now(TZ):
        await message.answer("Дата и время должны быть в будущем.")
        return
    await state.update_data(time=message.text)
    await state.set_state(AppointmentForm.note)
    await message.answer("Комментарий? Например: плановая вакцинация. Или напиши «Нет».")


@dp.message(AppointmentForm.note)
async def appointment_note(message: Message, state: FSMContext):
    global next_item_id
    data = await state.get_data()
    item_id = next_item_id
    next_item_id += 1
    get_user(message.from_user.id)["appointments"].append({
        "id": item_id,
        "pet_id": data["pet_id"],
        "kind": data["kind"],
        "place": data["place"],
        "date": data["date"],
        "time": data["time"],
        "note": message.text[:200],
        "notified": False
    })
    await state.clear()
    await message.answer(
        f"✅ Запись создана!\n\n"
        f"Специалист: {data['kind']}\n"
        f"Место: {data['place']}\n"
        f"Дата: {data['date']} в {data['time']}\n"
        f"Комментарий: {message.text}",
        reply_markup=main_keyboard
    )


# --------------------------------------------------
# НАПОМИНАНИЯ
# --------------------------------------------------

@dp.message(F.text == "🔔 Напоминания")
async def reminder_start(message: Message, state: FSMContext):
    await state.clear()
    if await ask_pet(message, state):
        await state.set_state(ReminderForm.pet)


@dp.message(ReminderForm.pet)
async def reminder_pet(message: Message, state: FSMContext):
    try:
        pet_id = int(message.text)
    except (ValueError, TypeError):
        await message.answer("Введи номер питомца цифрами.")
        return
    if not find_pet(message.from_user.id, pet_id):
        await message.answer("Такого питомца нет.")
        return
    await state.update_data(pet_id=pet_id)
    await state.set_state(ReminderForm.kind)
    await message.answer(
        "О чём напомнить?\n"
        "Например: прививка, лекарство, обработка от клещей, груминг."
    )


@dp.message(ReminderForm.kind)
async def reminder_kind(message: Message, state: FSMContext):
    await state.update_data(kind=message.text[:100])
    await state.set_state(ReminderForm.date)
    await message.answer("На какую дату? ДД.ММ.ГГГГ")


@dp.message(ReminderForm.date)
async def reminder_date(message: Message, state: FSMContext):
    try:
        parse_date(message.text)
    except (ValueError, TypeError):
        await message.answer("Неверная дата. Пример: 25.12.2026.")
        return
    await state.update_data(date=message.text)
    await state.set_state(ReminderForm.time)
    await message.answer("Во сколько напомнить? ЧЧ:ММ, например 09:00.")


@dp.message(ReminderForm.time)
async def reminder_time(message: Message, state: FSMContext):
    try:
        when = parse_datetime(
            (await state.get_data())["date"], message.text
        )
    except (ValueError, TypeError, KeyError):
        await message.answer("Неверное время. Пример: 09:00.")
        return
    if when <= datetime.now(TZ):
        await message.answer("Выбери время в будущем.")
        return
    await state.update_data(time=message.text)
    await state.set_state(ReminderForm.note)
    await message.answer("Добавь пояснение или напиши «Нет».")


@dp.message(ReminderForm.note)
async def reminder_note(message: Message, state: FSMContext):
    global next_item_id
    data = await state.get_data()
    item_id = next_item_id
    next_item_id += 1
    get_user(message.from_user.id)["reminders"].append({
        "id": item_id,
        "pet_id": data["pet_id"],
        "kind": data["kind"],
        "date": data["date"],
        "time": data["time"],
        "note": message.text[:200],
        "sent": False
    })
    await state.clear()
    await message.answer(
        f"🔔 Напоминание создано!\n\n"
        f"Питомец: {find_pet(message.from_user.id, data['pet_id'])['name']}\n"
        f"Событие: {data['kind']}\n"
        f"Дата: {data['date']} в {data['time']}\n"
        f"Комментарий: {message.text}\n\n"
        f"Бот отправит уведомление в указанное время, "
        f"пока сервис работает.",
        reply_markup=main_keyboard
    )


@dp.message(Command("reminders"))
async def reminders_list(message: Message):
    reminders = get_user(message.from_user.id)["reminders"]
    if not reminders:
        await message.answer("Активных напоминаний пока нет.")
        return
    result = ["🔔 <b>Твои напоминания:</b>\n"]
    for r in reminders:
        pet = find_pet(message.from_user.id, r["pet_id"])
        name = pet["name"] if pet else "Питомец удалён"
        status = "Отправлено" if r["sent"] else "Ожидает"
        result.append(
            f"#{r['id']} — {name}\n"
            f"{r['kind']}: {r['date']} в {r['time']}\n"
            f"{status}"
        )
    await message.answer("\n\n".join(result))


# --------------------------------------------------
# ИСТОРИЯ И ПРОСМОТР ЗАПИСЕЙ
# --------------------------------------------------

@dp.message(F.text == "📋 История")
async def history(message: Message):
    user = get_user(message.from_user.id)
    lines = ["📋 <b>История Pet Care Hub</b>\n"]
    for a in user["appointments"]:
        pet = find_pet(message.from_user.id, a["pet_id"])
        name = pet["name"] if pet else "Удалённый питомец"
        lines.append(
            f"🩺 {name}: {a['kind']} — {a['place']}, "
            f"{a['date']} {a['time']}"
        )
    for r in user["reminders"]:
        pet = find_pet(message.from_user.id, r["pet_id"])
        name = pet["name"] if pet else "Удалённый питомец"
        lines.append(
            f"🔔 {name}: {r['kind']} — {r['date']} {r['time']}"
        )
    if len(lines) == 1:
        lines.append("Пока событий нет. Добавь запись или напоминание.")
    await message.answer("\n\n".join(lines))


# --------------------------------------------------
# ФОНОВЫЕ НАПОМИНАНИЯ
# --------------------------------------------------

async def reminder_worker():
    while True:
        now = datetime.now(TZ)
        for user_id, user in list(users.items()):
            for r in user["reminders"]:
                if r["sent"]:
                    continue
                try:
                    when = parse_datetime(r["date"], r["time"])
                    if now >= when:
                        pet = user["pets"].get(r["pet_id"])
                        pet_name = pet["name"] if pet else "питомец"
                        await bot.send_message(
                            user_id,
                            f"🔔 <b>Напоминание Pet Care Hub!</b>\n\n"
                            f"Пора: {r['kind']}\n"
                            f"Питомец: {pet_name}\n"
                            f"Дата: {r['date']} в {r['time']}\n"
                            f"Комментарий: {r['note']}"
                        )
                        r["sent"] = True
                except Exception:
                    logging.exception("Ошибка отправки напоминания")
        await asyncio.sleep(30)


# --------------------------------------------------
# WEBHOOK ДЛЯ RENDER
# --------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    await bot.set_webhook(WEBHOOK_URL)
    worker = asyncio.create_task(reminder_worker())
    logging.info("Pet Care Hub started")
    try:
        yield
    finally:
        worker.cancel()
        try:
            await worker
        except asyncio.CancelledError:
            pass
        await bot.delete_webhook()
        await bot.session.close()


app = FastAPI(lifespan=lifespan)


@app.get("/")
async def home():
    return {
        "service": "Pet Care Hub",
        "status": "running",
        "demo": True
    }


@app.post(WEBHOOK_PATH)
async def webhook(request: Request):
    try:
        data = await request.json()
        update = Update.model_validate(data, context={"bot": bot})
        await dp.feed_update(bot, update)
        return {"ok": True}
    except Exception:
        logging.exception("Webhook error")
        raise HTTPException(status_code=400, detail="Invalid update")
