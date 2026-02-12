import asyncio
import csv
import os
from datetime import datetime, date, time, timedelta

import pytz
from dotenv import load_dotenv

from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import CommandStart
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import ReplyKeyboardBuilder, InlineKeyboardBuilder
from aiogram.types import FSInputFile
from apscheduler.schedulers.asyncio import AsyncIOScheduler

# =========================
# CONFIG
# =========================
load_dotenv()

TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))

if not TOKEN:
    raise RuntimeError("BOT_TOKEN не найден в .env")
if ADMIN_ID == 0:
    raise RuntimeError("ADMIN_ID не найден в .env или равен 0")

serbia_tz = pytz.timezone("Europe/Belgrade")

# Event settings (фиксируем год, чтобы не улетало в 2025)
EVENT_DATE = date(2026, 2, 26)
EVENT_START = time(18, 0)   # 18:00 Belgrade
EVENT_END = time(21, 0)     # 21:00 Belgrade

EVENT_TITLE = "Продукт и маркетинг в геймдеве"
EVENT_HOST = "G5 Games"
EVENT_CITY = "Белград"
EVENT_VENUE = "CDT Hub"
EVENT_ADDRESS = "Кнеза Милоша 12"
MAPS_URL = "https://www.google.com/maps/search/?api=1&query=CDT%20Hub%2C%20Kneza%20Milo%C5%A1a%2012%2C%20Belgrade"

# Calendar links (Google template + Apple ICS)
GOOGLE_CALENDAR_URL = (
    "https://calendar.google.com/calendar/render?action=TEMPLATE"
    "&text=G5+Games+Meetup:+%D0%9F%D1%80%D0%BE%D0%B4%D1%83%D0%BA%D1%82+%D0%B8+%D0%BC%D0%B0%D1%80%D0%BA%D0%B5%D1%82%D0%B8%D0%BD%D0%B3+%D0%B2+%D0%B3%D0%B5%D0%B9%D0%BC%D0%B4%D0%B5%D0%B2%D0%B5"
    "&dates=20260226T180000/20260226T210000"
    "&ctz=Europe/Belgrade"
    "&details=%D0%9C%D0%B8%D1%82%D0%B0%D0%BF+G5+Games+%D0%BE+%D0%BF%D1%80%D0%BE%D0%B4%D1%83%D0%BA%D1%82%D0%B5+%D0%B8+%D0%BC%D0%B0%D1%80%D0%BA%D0%B5%D1%82%D0%B8%D0%BD%D0%B3%D0%B5+%D0%B2+%D0%B3%D0%B5%D0%B9%D0%BC%D0%B4%D0%B5%D0%B2%D0%B5."
    "&location=CDT+Hub,+Kneza+Milo%C5%A1a+12,+Belgrade"
)

APPLE_CALENDAR_URL = "https://drive.google.com/uc?export=download&id=1BKnQSLKEAEJdg_bmufhHrXSqfPmyNJkf"

bot = Bot(token=TOKEN)
dp = Dispatcher()

scheduler = AsyncIOScheduler(
    job_defaults={
        "misfire_grace_time": 600,
        "coalesce": True
    },
    timezone=serbia_tz
)

registered_users = set()
declined_users = set()


# =========================
# FSM
# =========================
class Registration(StatesGroup):
    full_name = State()
    email = State()
    position = State()
    custom_position = State()
    company = State()
    experience = State()
    job_search = State()
    know_g5 = State()


# =========================
# Storage helpers
# =========================
REG_FILE = "registrations.csv"
CONFIRM_FILE = "confirmed_list.csv"


def load_data():
    # registered users
    if os.path.exists(REG_FILE):
        with open(REG_FILE, "r", encoding="utf-8") as f:
            reader = csv.reader(f)
            next(reader, None)
            for row in reader:
                if row and row[0].isdigit():
                    registered_users.add(int(row[0]))

    # declined users
    if os.path.exists(CONFIRM_FILE):
        with open(CONFIRM_FILE, "r", encoding="utf-8") as f:
            reader = csv.reader(f)
            next(reader, None)
            for row in reader:
                # ["Timestamp","UserID","Username","Status"]
                if row and len(row) >= 4 and row[3] == "Не придет" and str(row[1]).isdigit():
                    declined_users.add(int(row[1]))


def belgrade_dt(d: date, t: time) -> datetime:
    """Создает timezone-aware datetime в Europe/Belgrade."""
    naive = datetime(d.year, d.month, d.day, t.hour, t.minute, 0)
    return serbia_tz.localize(naive)


def ensure_csv_header(path: str, header: list[str]):
    if not os.path.isfile(path):
        with open(path, "a", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(header)


# =========================
# Reminders
# =========================
async def send_reminder_confirmation():
    kb = InlineKeyboardBuilder()
    # порядок как ты просил: ❌ потом ✅ (можно поменять местами, если надо)
    kb.row(types.InlineKeyboardButton(text="❌ Изменились планы", callback_data="confirm_no"))
    kb.row(types.InlineKeyboardButton(text="✅ Я буду!", callback_data="confirm_yes"))

    text = (
        f"🔔 Уже завтра митап от {EVENT_HOST}: «{EVENT_TITLE}»\n\n"
        f"📅 26 февраля, 18:00\n"
        f"📍 {EVENT_VENUE}, {EVENT_ADDRESS} — "
        f"<a href=\"{MAPS_URL}\">Google Maps</a>\n\n"
        "Подскажите, пожалуйста, сможете ли вы прийти?"
    )

    for user_id in list(registered_users):
        try:
            await bot.send_message(user_id, text, reply_markup=kb.as_markup(), parse_mode="HTML")
            await asyncio.sleep(0.05)
        except Exception as e:
            print(f"Ошибка напоминания-подтверждения для {user_id}: {e}")


async def send_reminder_3h_before():
    text = (
        f"🚀 Мы начинаем сегодня в 18:00 — митап от {EVENT_HOST}: «{EVENT_TITLE}»\n"
        f"До скорой встречи в <a href=\"{MAPS_URL}\">{EVENT_VENUE}</a>!"
    )

    for user_id in list(registered_users):
        if user_id in declined_users:
            continue
        try:
            await bot.send_message(user_id, text, parse_mode="HTML")
            await asyncio.sleep(0.05)
        except Exception as e:
            print(f"Ошибка напоминания-3ч для {user_id}: {e}")


def schedule_reminders():
    """Ставит 2 джобы строго на нужные даты/время (Белград)."""
    rem1 = belgrade_dt(date(2026, 2, 25), time(18, 0))  # за сутки, 18:00
    rem2 = belgrade_dt(date(2026, 2, 26), time(15, 0))  # за 3 часа, 15:00

    # на всякий случай: если ты перезапускаешь бота — старые джобы не дублируем
    for job_id in ("rem_confirm_20260225_1800", "rem_3h_20260226_1500"):
        try:
            scheduler.remove_job(job_id)
        except Exception:
            pass

    scheduler.add_job(send_reminder_confirmation, "date", run_date=rem1, id="rem_confirm_20260225_1800")
    scheduler.add_job(send_reminder_3h_before, "date", run_date=rem2, id="rem_3h_20260226_1500")

    print(f"Запланировано: подтверждение участия на {rem1.isoformat()}")
    print(f"Запланировано: напоминание за 3 часа на {rem2.isoformat()}")


# =========================
# Handlers
# =========================
@dp.callback_query(F.data.startswith("confirm_"))
async def process_attendance(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    username = f"@{callback.from_user.username}" if callback.from_user.username else "None"

    if callback.data == "confirm_no":
        status = "Не придет"
        declined_users.add(user_id)
        msg = (
            "Понимаем, планы меняются 🙂\n"
            "Спасибо, что предупредили!\n\n"
            "Следите за анонсами будущих митапов в @g5careers."
        )
    else:
        status = "Будет"
        msg = (
            "Отлично! Мы отметили, что вы придете.\n"
            "До встречи на митапе 👋"
        )
        declined_users.discard(user_id)

    ensure_csv_header(CONFIRM_FILE, ["Timestamp", "UserID", "Username", "Status"])
    with open(CONFIRM_FILE, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow([
            datetime.now(serbia_tz).strftime("%Y-%m-%d %H:%M"),
            user_id,
            username,
            status
        ])

    await callback.message.answer(msg)
    await callback.answer()


@dp.message(CommandStart())
async def cmd_start(message: types.Message, state: FSMContext):
    await message.answer(
        "Здравствуйте! 👋\n\n"
        f"Вы регистрируетесь на митап от {EVENT_HOST}:\n"
        f"«{EVENT_TITLE}».\n\n"
        "(1/7) Введите ваши имя и фамилию:"
    )
    await state.set_state(Registration.full_name)


@dp.message(Registration.full_name)
async def process_name(message: types.Message, state: FSMContext):
    await state.update_data(full_name=message.text.strip())
    await message.answer("(2/7) Введите ваш e-mail:")
    await state.set_state(Registration.email)


@dp.message(Registration.email)
async def process_email(message: types.Message, state: FSMContext):
    txt = message.text.strip()
    if "@" not in txt or txt.startswith("@") or txt.endswith("@"):
        await message.answer("Пожалуйста, введите корректный e-mail (с символом @):")
        return

    await state.update_data(email=txt)

    kb = ReplyKeyboardBuilder()
    directions = [
        "🎮 Game Design",
        "📊 Product / Analytics",
        "🎨 Art / Design",
        "💻 Development",
        "📢 Marketing",
        "🧪 QA",
        "🧠 Management / Lead",
        "📚 HR / Recruitment",
        "✏️ Другое"
    ]
    for d in directions:
        kb.add(types.KeyboardButton(text=d))

    await message.answer(
        "(3/7) В каком направлении вы сейчас работаете?",
        reply_markup=kb.adjust(2).as_markup(resize_keyboard=True)
    )
    await state.set_state(Registration.position)


@dp.message(Registration.position)
async def process_pos(message: types.Message, state: FSMContext):
    if message.text == "✏️ Другое":
        await message.answer(
            "Пожалуйста, укажите ваше направление вручную:",
            reply_markup=types.ReplyKeyboardRemove()
        )
        await state.set_state(Registration.custom_position)
        return

    await state.update_data(position=message.text)
    await message.answer(
        "(4/7) В какой компании вы работаете?",
        reply_markup=types.ReplyKeyboardRemove()
    )
    await state.set_state(Registration.company)


@dp.message(Registration.custom_position)
async def process_custom_position(message: types.Message, state: FSMContext):
    await state.update_data(position=message.text.strip())
    await message.answer("(4/7) В какой компании вы работаете?")
    await state.set_state(Registration.company)


@dp.message(Registration.company)
async def process_company(message: types.Message, state: FSMContext):
    await state.update_data(company=message.text.strip())

    kb = ReplyKeyboardBuilder()
    for i in ["нет опыта", "менее 1 года", "1-3 года", "3-6 лет", "более 6 лет"]:
        kb.add(types.KeyboardButton(text=i))

    await message.answer(
        "(5/7) Ваш опыт работы в геймдеве:",
        reply_markup=kb.adjust(2).as_markup(resize_keyboard=True)
    )
    await state.set_state(Registration.experience)


@dp.message(Registration.experience)
async def process_exp(message: types.Message, state: FSMContext):
    await state.update_data(experience=message.text)

    kb = ReplyKeyboardBuilder().add(
        types.KeyboardButton(text="Да"),
        types.KeyboardButton(text="Нет")
    )
    await message.answer(
        "(6/7) Вы рассматриваете новые рабочие предложения?",
        reply_markup=kb.as_markup(resize_keyboard=True)
    )
    await state.set_state(Registration.job_search)


@dp.message(Registration.job_search)
async def process_job_search(message: types.Message, state: FSMContext):
    await state.update_data(job_search=message.text)

    kb = ReplyKeyboardBuilder().add(
        types.KeyboardButton(text="Да"),
        types.KeyboardButton(text="Нет")
    )
    await message.answer(
        "(7/7) Знали ли вы про компанию G5 Games ранее?",
        reply_markup=kb.as_markup(resize_keyboard=True)
    )
    await state.set_state(Registration.know_g5)


@dp.message(Registration.know_g5)
async def finish(message: types.Message, state: FSMContext):
    await state.update_data(know_g5=message.text)
    data = await state.get_data()

    user_id = message.from_user.id
    username = f"@{message.from_user.username}" if message.from_user.username else "None"
    registered_users.add(user_id)

    ensure_csv_header(
        REG_FILE,
        ["ID", "Username", "Имя", "Email", "Направление", "Компания", "Опыт", "Ищет работу", "Знал про G5"]
    )
    with open(REG_FILE, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow([
            user_id,
            username,
            data.get("full_name", ""),
            data.get("email", ""),
            data.get("position", ""),
            data.get("company", ""),
            data.get("experience", ""),
            data.get("job_search", ""),
            data.get("know_g5", "")
        ])

    # calendar buttons
    builder = InlineKeyboardBuilder()
    builder.row(types.InlineKeyboardButton(text="🗓 Google Календарь", url=GOOGLE_CALENDAR_URL))
    builder.row(types.InlineKeyboardButton(text="🍎 Apple Календарь", url=APPLE_CALENDAR_URL))

    await message.answer(
        f"{data.get('full_name','Спасибо')}, спасибо за регистрацию! 🎉\n\n"
        f"Ждем вас на митапе от {EVENT_HOST}:\n"
        f"«{EVENT_TITLE}»\n"
        "26 февраля в 18:00, Белград.",
        reply_markup=types.ReplyKeyboardRemove()
    )
    await message.answer("Добавьте событие в календарь:", reply_markup=builder.as_markup())
    await state.clear()


@dp.message(F.text == "/get_data")
async def get_data_files(message: types.Message):
    if message.from_user.id == ADMIN_ID:
        for f_name in [REG_FILE, CONFIRM_FILE]:
            if os.path.exists(f_name):
                await message.answer_document(FSInputFile(f_name))
    else:
        await message.answer("Извините, у вас нет прав.")


# =========================
# Main
# =========================
async def main():
    await bot.delete_webhook(drop_pending_updates=True)

    load_data()

    scheduler.start()
    schedule_reminders()

    me = await bot.get_me()
    print(f"Запущен бот: @{me.username} (id={me.id})")
    print("Готов принимать сообщения. Напиши /start в Telegram.")

    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
