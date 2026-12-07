import os
from contextlib import asynccontextmanager

from aiogram import Bot, Dispatcher
from aiogram.filters import CommandStart
from aiogram.types import Message, Update, ReplyKeyboardMarkup, KeyboardButton

from fastapi import FastAPI, Request, HTTPException

TOKEN = os.getenv("BOT_TOKEN")
HOST = os.getenv("RENDER_EXTERNAL_HOSTNAME")

if not TOKEN:
    raise RuntimeError("Не задан BOT_TOKEN")

if not HOST:
    raise RuntimeError("Не найден адрес Render")

WEBHOOK_PATH = "/webhook"
WEBHOOK_URL = f"https://{HOST}{WEBHOOK_PATH}"

bot = Bot(token=TOKEN)
dp = Dispatcher()

keyboard = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="🐾 Мои питомцы")],
        [KeyboardButton(text="➕ Добавить питомца")],
        [KeyboardButton(text="📁 Документы")],
        [KeyboardButton(text="🩺 Запись к врачу")],
    ],
    resize_keyboard=True
)


@dp.message(CommandStart())
async def start(message: Message):
    await message.answer(
        "Привет! 🐾 Добро пожаловать в Pet Care Hub!\n\n"
        "Твой помощник в заботе о домашних питомцах.",
        reply_markup=keyboard
    )


@dp.message()
async def menu(message: Message):
    await message.answer(
        f"Ты выбрал: {message.text}\n\n"
        "Скоро здесь появится полноценная функция! ❤️"
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    await bot.set_webhook(WEBHOOK_URL)
    yield
    await bot.delete_webhook()
    await bot.session.close()


app = FastAPI(lifespan=lifespan)


@app.post(WEBHOOK_PATH)
async def webhook(request: Request):
    data = await request.json()
    update = Update.model_validate(data, context={"bot": bot})
    await dp.feed_update(bot, update)
    return {"ok": True}
