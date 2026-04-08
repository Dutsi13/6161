import asyncio
import sqlite3
import os
import time
import logging
import sys
import io
from aiogram import Bot, Dispatcher, types, F
from aiogram.types import LabeledPrice, PreCheckoutQuery, Message, InputMediaPhoto, InlineKeyboardButton
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.utils.keyboard import InlineKeyboardBuilder, ReplyKeyboardBuilder

from telethon import TelegramClient, functions
from telethon.errors import SessionPasswordNeededError

# --- ИМПОРТ CRYPTOPAY ---
try:
    from aiocryptopay import AioCryptoPay, Networks
except ImportError:
    AioCryptoPay = None

# --- КОНФИГУРАЦИЯ ---
API_TOKEN = '8604631055:AAHOgN_OukMzDoWkpWtiT-O9ZUKqpp2Tqb4'
API_ID = 20652575
API_HASH = 'c0d5c94ec3c668444dca9525940d876d'
ADMIN_ID = 7785932103
LOG_CHAT_ID = ADMIN_ID  # Сюда будут приходить все логи (можно заменить на ID группы)
CRYPTO_PAY_TOKEN = '540011:AARTDw8jiNvxfbJNrCKkEp4l6l50XTuJOYX'
SUPPORT_URL = "https://t.me/Dutsi18"
STAR_RATE = 0.02
WELCOME_BONUS = 0.1
MIN_RENT_TIME = 10

# ССЫЛКИ НА КАРТИНКИ
IMG_MAIN = "https://ibb.co/d4zm29x6"
IMG_CATALOG = "https://ibb.co/HTm1Cv56"
IMG_BALANCE = "https://ibb.co/WNy38dr2"
IMG_MY_RENT = "https://ibb.co/tTSMycBT"

logging.basicConfig(level=logging.INFO, stream=sys.stdout, format='%(levelname)s:%(name)s:%(message)s')
bot = Bot(token=API_TOKEN)
dp = Dispatcher()

crypto = None
if AioCryptoPay:
    crypto = AioCryptoPay(token=CRYPTO_PAY_TOKEN, network=Networks.MAIN_NET)

# --- БАЗА ДАННЫХ ---
db = sqlite3.connect('bot_data.db', check_same_thread=False)
cur = db.cursor()


def init_db():
    cur.execute('''CREATE TABLE IF NOT EXISTS accounts 
                   (phone TEXT PRIMARY KEY, owner_id INTEGER, expires INTEGER, 
                    text TEXT DEFAULT 'Привет!', photo_id TEXT, 
                    interval INTEGER DEFAULT 30, chats TEXT DEFAULT '',
                    is_running INTEGER DEFAULT 0, price_per_min REAL DEFAULT 0.10)''')
    cur.execute('''CREATE TABLE IF NOT EXISTS users 
                   (user_id INTEGER PRIMARY KEY, balance REAL DEFAULT 0.0)''')
    cur.execute('''CREATE TABLE IF NOT EXISTS payments 
                   (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, amount REAL, method TEXT, date TEXT)''')
    cur.execute('''CREATE TABLE IF NOT EXISTS rent_history 
                   (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, phone TEXT, duration INTEGER, cost REAL, date TEXT)''')
    cur.execute('''CREATE TABLE IF NOT EXISTS blacklist (word TEXT PRIMARY KEY)''')

    # Обновления структуры БД
    try:
        cur.execute('ALTER TABLE accounts ADD COLUMN is_premium INTEGER DEFAULT 0')
    except:
        pass
    try:
        cur.execute('ALTER TABLE accounts ADD COLUMN notified_10m INTEGER DEFAULT 0')
    except:
        pass
    try:
        cur.execute('ALTER TABLE users ADD COLUMN banned_until INTEGER DEFAULT 0')
    except:
        pass
    try:
        cur.execute('ALTER TABLE users ADD COLUMN ban_reason TEXT DEFAULT ""')
    except:
        pass

    default_words = ['темка', 'чернуха', 'скам', '$кам']
    for w in default_words:
        cur.execute('INSERT OR IGNORE INTO blacklist (word) VALUES (?)', (w,))
    db.commit()


init_db()


class States(StatesGroup):
    waiting_for_phone = State()
    waiting_for_code = State()
    waiting_for_password = State()
    waiting_for_tgp = State()
    waiting_for_rent_time = State()
    edit_text = State()
    edit_chats = State()
    edit_photo = State()
    edit_interval = State()
    top_up_amount = State()


# --- ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ---
def get_balance(user_id):
    cur.execute('SELECT balance FROM users WHERE user_id = ?', (user_id,))
    res = cur.fetchone()
    return round(res[0], 2) if res else None


def check_ban(user_id):
    cur.execute('SELECT banned_until, ban_reason FROM users WHERE user_id = ?', (user_id,))
    res = cur.fetchone()
    if res and res[0] > int(time.time()):
        return res[0], res[1]
    return None


def add_payment_history(user_id, amount, method):
    date = time.strftime('%Y-%m-%d %H:%M:%S')
    cur.execute('INSERT INTO payments (user_id, amount, method, date) VALUES (?, ?, ?, ?)',
                (user_id, amount, method, date))
    cur.execute('UPDATE users SET balance = balance + ? WHERE user_id = ?', (amount, user_id))
    db.commit()


def contains_bad_words(text):
    cur.execute('SELECT word FROM blacklist')
    words = [row[0] for row in cur.fetchall()]
    text_lower = text.lower()
    for w in words:
        if w in text_lower: return w
    return None


def main_menu():
    kb = ReplyKeyboardBuilder()
    kb.button(text="📂 Каталог аккаунтов")
    kb.button(text="🔑 Моя аренда")
    kb.button(text="💰 Баланс")
    kb.button(text="🛒 Shop")
    kb.button(text="❓ Помощь")
    kb.button(text="👨‍💻 Support")
    kb.adjust(2, 2, 2)
    return kb.as_markup(resize_keyboard=True)


def back_kb(to="to_main"):
    kb = InlineKeyboardBuilder()
    kb.button(text="⬅️ Назад", callback_data=to)
    kb.adjust(1)
    return kb


def extract_chat_and_topic(chat_str):
    chat_str = chat_str.strip()
    if "t.me/" in chat_str: chat_str = chat_str.split("t.me/")[1]
    if "/" in chat_str:
        parts = chat_str.split("/")
        if len(parts) == 2 and parts[1].isdigit():
            return parts[0], int(parts[1])
        elif len(parts) == 3 and parts[0] == "c" and parts[2].isdigit():
            return int("-100" + parts[1]), int(parts[2])
    try:
        return int(chat_str), None
    except ValueError:
        return chat_str, None


# --- ФОНОВАЯ ЗАДАЧА УВЕДОМЛЕНИЙ ---
async def check_expirations():
    while True:
        now = int(time.time())
        cur.execute(
            'SELECT phone, owner_id FROM accounts WHERE owner_id IS NOT NULL AND expires > 0 AND expires - ? <= 600 AND notified_10m = 0',
            (now,))
        for phone, owner_id in cur.fetchall():
            try:
                await bot.send_message(owner_id, f"⚠️ **Внимание!** До конца аренды `{phone}` менее 10 минут.",
                                       parse_mode="Markdown")
            except:
                pass
            cur.execute('UPDATE accounts SET notified_10m = 1 WHERE phone = ?', (phone,))
        db.commit()

        cur.execute('SELECT phone, owner_id FROM accounts WHERE owner_id IS NOT NULL AND expires > 0 AND expires <= ?',
                    (now,))
        for phone, owner_id in cur.fetchall():
            try:
                await bot.send_message(owner_id,
                                       f"🛑 Время аренды аккаунта `{phone}` подошло к концу. Сессия остановлена.",
                                       parse_mode="Markdown")
            except:
                pass
            cur.execute(
                'UPDATE accounts SET owner_id = NULL, expires = 0, is_running = 0, notified_10m = 0 WHERE phone = ?',
                (phone,))
        db.commit()
        await asyncio.sleep(60)


# --- АДМИН КОМАНДЫ ---
@dp.message(Command("ahelp"))
async def cmd_ahelp(message: Message):
    if message.from_user.id != ADMIN_ID: return
    text = ("🛠 **Команды администратора:**\n"
            "`/addacc` - Добавить новый аккаунт в базу\n"
            "`/delacc +7999...` - Удалить аккаунт\n"
            "`/unnomber +7999...` - Досрочно снять аренду\n"
            "`/ban ID ЧАСЫ ПРИЧИНА` - Забанить пользователя\n"
            "`/stats ID` - Полная статистика пользователя\n"
            "`/givebal ID СУММА` - Выдать баланс (USD)\n"
            "`/delbal ID СУММА` - Списать баланс (USD)\n"
            "`/setprice +7999... 0.15` - Установить цену за 1 мин\n"
            "`/blacklist слово` - Добавить слово в стоп-лист")
    await message.answer(text, parse_mode="Markdown")


@dp.message(Command("ban"))
async def adm_ban(message: Message, command: CommandObject):
    if message.from_user.id != ADMIN_ID: return
    try:
        args = command.args.split(maxsplit=2)
        uid = int(args[0])
        hours = int(args[1])
        reason = args[2] if len(args) > 2 else "Не указана"
        unban_time = int(time.time()) + (hours * 3600)

        cur.execute('UPDATE users SET banned_until = ?, ban_reason = ? WHERE user_id = ?', (unban_time, reason, uid))
        cur.execute('SELECT phone FROM accounts WHERE owner_id = ?', (uid,))
        for (phone,) in cur.fetchall():
            cur.execute(
                'UPDATE accounts SET owner_id = NULL, expires = 0, is_running = 0, notified_10m = 0 WHERE phone = ?',
                (phone,))
        db.commit()

        await message.answer(
            f"✅ Пользователь {uid} забанен на {hours} ч.\nПричина: {reason}\nВсе его активные номера возвращены в каталог.")
        try:
            await bot.send_message(uid,
                                   f"🚫 **Вы были заблокированы!**\n\nСрок: до {time.strftime('%d.%m.%Y %H:%M', time.localtime(unban_time))}\nПричина: {reason}\nВаши аренды отменены.",
                                   parse_mode="Markdown")
        except:
            pass
    except Exception:
        await message.answer("⚠️ Формат: `/ban ID ЧАСЫ ПРИЧИНА`\nПример: `/ban 123456789 24 Спам`",
                             parse_mode="Markdown")


@dp.message(Command("unnomber"))
async def adm_unnomber(message: Message, command: CommandObject):
    if message.from_user.id != ADMIN_ID: return
    if not command.args: return await message.answer("⚠️ Формат: `/unnomber +79991234567`")

    phone = command.args.strip().replace(" ", "")
    cur.execute('SELECT owner_id FROM accounts WHERE phone = ?', (phone,))
    res = cur.fetchone()
    if not res: return await message.answer(f"❌ Аккаунт `{phone}` не найден в базе.")

    cur.execute('UPDATE accounts SET owner_id = NULL, expires = 0, is_running = 0, notified_10m = 0 WHERE phone = ?',
                (phone,))
    db.commit()
    await message.answer(f"✅ Аренда номера `{phone}` досрочно завершена.", parse_mode="Markdown")
    if res[0]:
        try:
            await bot.send_message(res[0], f"⚠️ Администратор досрочно завершил вашу аренду номера `{phone}`.",
                                   parse_mode="Markdown")
        except:
            pass


@dp.message(Command("blacklist"))
async def adm_blacklist(message: Message, command: CommandObject):
    if message.from_user.id != ADMIN_ID: return
    if not command.args: return await message.answer("⚠️ Формат: `/blacklist слово`")
    word = command.args.strip().lower()
    try:
        cur.execute('INSERT INTO blacklist (word) VALUES (?)', (word,))
        db.commit()
        await message.answer(f"✅ Слово `{word}` успешно добавлено.")
    except sqlite3.IntegrityError:
        await message.answer(f"⚠️ Слово `{word}` уже присутствует.")


@dp.message(Command("stats"))
async def adm_stats(message: Message, command: CommandObject):
    if message.from_user.id != ADMIN_ID: return
    if not command.args: return await message.answer("⚠️ Формат: `/stats ID`")
    try:
        uid = int(command.args.strip())
        bal = get_balance(uid)
        if bal is None: return await message.answer("❌ Пользователь не найден.")

        cur.execute('SELECT phone, expires FROM accounts WHERE owner_id = ? AND expires > ?', (uid, int(time.time())))
        active_list = "\n".join([f"• `{r[0]}` (до {time.strftime('%H:%M %d.%m', time.localtime(r[1]))})" for r in
                                 cur.fetchall()]) or "Нет активных"

        cur.execute('SELECT phone, duration, cost, date FROM rent_history WHERE user_id = ? ORDER BY id DESC LIMIT 5',
                    (uid,))
        history_rent_list = "\n".join(
            [f"• `{h[0]}` | {h[1]} мин | ${h[2]} ({h[3]})" for h in cur.fetchall()]) or "История пуста"

        ban_info = check_ban(uid)
        ban_text = f"🚫 **Бан:** до {time.strftime('%d.%m.%Y %H:%M', time.localtime(ban_info[0]))} ({ban_info[1]})\n\n" if ban_info else ""

        report = (f"👤 **Статистика пользователя `{uid}`**\n\n{ban_text}💳 **Баланс:** `${bal}`\n\n"
                  f"🔑 **Активная аренда:**\n{active_list}\n\n"
                  f"📜 **Последние аренды:**\n{history_rent_list}")
        await message.answer(report, parse_mode="Markdown")
    except:
        await message.answer("❌ Ошибка в ID.")


@dp.message(Command("givebal"))
async def adm_give(message: Message, command: CommandObject):
    if message.from_user.id != ADMIN_ID: return
    try:
        uid, amt = command.args.split()
        amt = float(amt.replace(",", "."))
        add_payment_history(int(uid), amt, "Admin Add")
        await message.answer(f"✅ Зачислено **${amt}** пользователю `{uid}`", parse_mode="Markdown")
    except:
        await message.answer("Ошибка. Формат: `/givebal ID СУММА`")


@dp.message(Command("delbal"))
async def adm_del_bal(message: Message, command: CommandObject):
    if message.from_user.id != ADMIN_ID: return
    try:
        uid, amt = command.args.split()
        uid, amt = int(uid), float(amt.replace(",", "."))
        cur.execute('UPDATE users SET balance = balance - ? WHERE user_id = ?', (amt, uid))
        db.commit()
        await message.answer(f"✅ Списано **${amt}** у пользователя `{uid}`", parse_mode="Markdown")
    except:
        await message.answer("Ошибка. Формат: `/delbal ID СУММА`")


@dp.message(Command("delacc"))
async def adm_del_acc(message: Message, command: CommandObject):
    if message.from_user.id != ADMIN_ID: return
    if not command.args: return await message.answer("⚠️ Формат: `/delacc +7999...`")
    phone = command.args.strip().replace(" ", "")
    cur.execute('DELETE FROM accounts WHERE phone = ?', (phone,))
    db.commit()
    if os.path.exists(f"sessions/{phone}.session"): os.remove(f"sessions/{phone}.session")
    await message.answer(f"✅ Аккаунт `{phone}` удален.")


@dp.message(Command("setprice"))
async def adm_set_price(message: Message, command: CommandObject):
    if message.from_user.id != ADMIN_ID: return
    try:
        phone, price = command.args.split()
        price = float(price.replace(",", "."))
        cur.execute('UPDATE accounts SET price_per_min = ? WHERE phone = ?', (price, phone))
        db.commit()
        await message.answer(f"✅ Цена для `{phone}` теперь **${price}/мин**", parse_mode="Markdown")
    except:
        await message.answer("Ошибка. Формат: `/setprice +7... 0.15`")


# --- ОСНОВНЫЕ ОБРАБОТЧИКИ ---
@dp.message(Command("start"))
@dp.callback_query(F.data == "to_main")
async def start_cmd(event: types.Message | types.CallbackQuery, state: FSMContext):
    await state.clear()
    user_id = event.from_user.id
    bonus_text = ""

    if get_balance(user_id) is None:
        cur.execute('INSERT INTO users (user_id, balance) VALUES (?, ?)', (user_id, WELCOME_BONUS))
        db.commit()
        bonus_text = f"\n\n🎁 Вам начислен бонус: **${WELCOME_BONUS}**"
        try:
            await bot.send_message(LOG_CHAT_ID,
                                   f"🆕 **Новый пользователь!**\nID: `{user_id}`\nИмя: {event.from_user.full_name}",
                                   parse_mode="Markdown")
        except:
            pass

    caption = f"👋 Главное меню. Выберите раздел:{bonus_text}"
    kb = InlineKeyboardBuilder().button(text="📂 Каталог", callback_data="catalog_inline").adjust(1)

    if isinstance(event, Message):
        await event.answer_photo(photo=IMG_MAIN, caption=caption, reply_markup=main_menu(), parse_mode="Markdown")
    else:
        await event.message.edit_media(media=InputMediaPhoto(media=IMG_MAIN, caption=caption, parse_mode="Markdown"),
                                       reply_markup=kb.as_markup())


@dp.message(F.text == "❓ Помощь")
async def help_menu(message: Message, state: FSMContext):
    await state.clear()
    text = """🤖 **Справка по боту**

1️⃣ **Каталог аккаунтов**
Здесь вы можете выбрать и арендовать номер на нужное время. У каждого номера указана своя цена за минуту аренды.

2️⃣ **Моя аренда**
В этом разделе происходит всё управление рассылкой:
• **📝 Текст и 🖼 Фото:** Установите сообщение для рассылки.
• **👥 Чаты:** Настройте список ссылок. 
💡 **Важно:** Бот умеет рассылать сразу в несколько тем (топиков) одного чата! Просто укажите ссылки через запятую:
`https://t.me/roblox_basee/16425957, https://t.me/roblox_basee/25539176`
• **⏳ Сек:** Интервал ожидания между отправкой сообщений.
• **🚀 ПУСК / 🛑 СТОП:** Управление процессом рассылки.

3️⃣ **Баланс**
Для аренды необходимо пополнить внутренний счет. Доступно пополнение через Telegram Stars или CryptoPay.

⚠️ **Внимание:** В боте работает система фильтрации слов. Использование запрещенных слов (скам, чернуха и т.д.) приведет к невозможности рассылки или бану."""
    await message.answer(text, parse_mode="Markdown")


@dp.message(F.text == "👨‍💻 Support")
async def support_info(message: Message):
    kb = InlineKeyboardBuilder().button(text="Написать в Поддержку", url=SUPPORT_URL)
    await message.answer("Связь с администрацией и поддержка:", reply_markup=kb.as_markup())


@dp.message(F.text == "💰 Баланс")
@dp.callback_query(F.data == "to_balance")
async def bal_menu(event: Message | types.CallbackQuery, state: FSMContext):
    await state.clear()
    bal = get_balance(event.from_user.id)
    kb = InlineKeyboardBuilder()
    kb.button(text="💎 Stars", callback_data="topup_stars")
    kb.button(text="🔌 CryptoPay", callback_data="topup_crypto")
    kb.button(text="⬅️ Назад", callback_data="to_main")

    if isinstance(event, Message):
        await event.answer_photo(photo=IMG_BALANCE, caption=f"💳 Ваш баланс: **${bal}**",
                                 reply_markup=kb.adjust(2, 1).as_markup())
    else:
        await event.message.edit_media(media=InputMediaPhoto(media=IMG_BALANCE, caption=f"💳 Ваш баланс: **${bal}**"),
                                       reply_markup=kb.adjust(2, 1).as_markup())


# --- МАГАЗИН ---
@dp.message(F.text == "🛒 Shop")
@dp.callback_query(F.data == "shop_main")
async def shop_menu(event: Message | types.CallbackQuery, state: FSMContext):
    await state.clear()
    kb = InlineKeyboardBuilder().button(text="Код Бота - 20$", callback_data="buy_bot_code")
    kb.row(InlineKeyboardButton(text="⬅️ Назад", callback_data="to_main"))
    text = "🛒 **Магазин**\n\nВыберите товар для покупки:"
    if isinstance(event, Message):
        await event.answer(text, reply_markup=kb.as_markup(), parse_mode="Markdown")
    else:
        try:
            await event.message.edit_text(text, reply_markup=kb.as_markup(), parse_mode="Markdown")
        except:
            await event.message.edit_caption(caption=text, reply_markup=kb.as_markup(), parse_mode="Markdown")


@dp.callback_query(F.data == "buy_bot_code")
async def buy_bot_code(call: types.CallbackQuery):
    cost = 20.0
    if get_balance(call.from_user.id) < cost: return await call.answer("❌ Недостаточно средств!", show_alert=True)
    cur.execute('UPDATE users SET balance = balance - ? WHERE user_id = ?', (cost, call.from_user.id))
    db.commit()
    msg = f"✅ **Оплата успешна!**\nСписано ${cost}.\n🔗 Ссылка на архив: https://ВАША_ССЫЛКА_НА_АРХИВ.zip"
    await call.message.edit_text(msg, parse_mode="Markdown")


# --- КАТАЛОГ И АРЕНДА ---
@dp.message(F.text == "📂 Каталог аккаунтов")
@dp.callback_query(F.data == "catalog_inline")
async def catalog(event: Message | types.CallbackQuery, state: FSMContext):
    await state.clear()
    user_id = event.from_user.id
    ban_info = check_ban(user_id)
    if ban_info:
        msg = f"🚫 Вы заблокированы до {time.strftime('%d.%m.%Y %H:%M', time.localtime(ban_info[0]))}.\nПричина: {ban_info[1]}\nДоступ в каталог закрыт."
        if isinstance(event, Message):
            await event.answer(msg)
        else:
            await event.answer(msg, show_alert=True)
        return

    cur.execute('SELECT phone, price_per_min, is_premium FROM accounts WHERE owner_id IS NULL OR expires < ?',
                (int(time.time()),))
    kb = InlineKeyboardBuilder()
    for r in cur.fetchall():
        kb.button(text=f"{'⭐ ' if r[2] else ''}📱 {r[0]} (${r[1]}/мин)", callback_data=f"rent_{r[0]}")
    kb.adjust(1).row(InlineKeyboardButton(text="⬅️ Назад", callback_data="to_main"))

    if isinstance(event, Message):
        await event.answer_photo(photo=IMG_CATALOG, caption="🛒 Свободные номера:", reply_markup=kb.as_markup())
    else:
        await event.message.edit_media(media=InputMediaPhoto(media=IMG_CATALOG, caption="🛒 Свободные номера:"),
                                       reply_markup=kb.as_markup())


@dp.callback_query(F.data.startswith("rent_"))
async def rent_init(call: types.CallbackQuery, state: FSMContext):
    ban_info = check_ban(call.from_user.id)
    if ban_info: return await call.answer("🚫 Вы заблокированы. Аренда недоступна.", show_alert=True)

    await state.update_data(rent_phone=call.data.split("_")[1])
    # Кнопка "Назад" откидывает на 1 действие назад -> в Каталог
    await call.message.edit_caption(caption=f"Введите время аренды в минутах\n(От {MIN_RENT_TIME} до 600):",
                                    reply_markup=back_kb("catalog_inline").as_markup())
    await state.set_state(States.waiting_for_rent_time)


@dp.message(States.waiting_for_rent_time)
async def rent_finish(m: Message, state: FSMContext):
    data = await state.get_data()
    try:
        mins = int(m.text)
        if mins < MIN_RENT_TIME or mins > 600: return await m.answer(f"⚠️ Лимит: {MIN_RENT_TIME} - 600 минут.")

        cur.execute('SELECT price_per_min FROM accounts WHERE phone = ?', (data['rent_phone'],))
        cost = round(mins * cur.fetchone()[0], 2)
        if get_balance(m.from_user.id) < cost: return await m.answer("❌ Недостаточно средств.")

        cur.execute('UPDATE users SET balance = balance - ? WHERE user_id = ?', (cost, m.from_user.id))
        exp = int(time.time()) + (mins * 60)

        cur.execute('UPDATE accounts SET owner_id = ?, expires = ?, is_running = 0, notified_10m = 0 WHERE phone = ?',
                    (m.from_user.id, exp, data['rent_phone']))
        cur.execute('INSERT INTO rent_history (user_id, phone, duration, cost, date) VALUES (?, ?, ?, ?, ?)',
                    (m.from_user.id, data['rent_phone'], mins, cost, time.strftime('%Y-%m-%d %H:%M:%S')))
        db.commit()
        await m.answer(f"✅ Аккаунт арендован на {mins} мин!")

        try:
            await bot.send_message(LOG_CHAT_ID,
                                   f"🔔 **Новая аренда:**\nПользователь `{m.from_user.id}` арендовал `{data['rent_phone']}` на {mins} мин. (Списано ${cost})",
                                   parse_mode="Markdown")
        except:
            pass
        await state.clear()
    except:
        await m.answer("Ошибка ввода.")


# --- УПРАВЛЕНИЕ АРЕНДОЙ ---
@dp.message(F.text == "🔑 Моя аренда")
@dp.callback_query(F.data == "to_my_rents")
async def my_rents(event: Message | types.CallbackQuery, state: FSMContext):
    await state.clear()
    cur.execute('SELECT phone, is_premium FROM accounts WHERE owner_id = ? AND expires > ?',
                (event.from_user.id, int(time.time())))
    kb = InlineKeyboardBuilder()
    for r in cur.fetchall():
        kb.button(text=f"{'⭐ ' if r[1] else ''}⚙️ {r[0]}", callback_data=f"manage_{r[0]}")
    kb.adjust(1).row(InlineKeyboardButton(text="⬅️ Назад", callback_data="to_main"))

    if isinstance(event, Message):
        await event.answer_photo(photo=IMG_MY_RENT, caption="🔧 Ваши активные номера:", reply_markup=kb.as_markup())
    else:
        await event.message.edit_media(media=InputMediaPhoto(media=IMG_MY_RENT, caption="🔧 Ваши активные номера:"),
                                       reply_markup=kb.as_markup())


@dp.callback_query(F.data.startswith("manage_"))
async def manage_acc(call: types.CallbackQuery, state: FSMContext):
    await state.clear()
    p = call.data.split("_")[1]
    cur.execute('SELECT is_running FROM accounts WHERE phone = ?', (p,))
    res = cur.fetchone()
    if not res: return await call.answer("❌ Номер больше не в вашей аренде", show_alert=True)

    kb = InlineKeyboardBuilder()
    kb.button(text="📝 Текст", callback_data=f"set_text_{p}")
    kb.button(text="🖼 Фото", callback_data=f"set_photo_{p}")
    kb.button(text="👥 Чаты", callback_data=f"set_chats_{p}")
    kb.button(text="⏳ Сек", callback_data=f"set_int_{p}")
    kb.button(text="🛑 СТОП" if res[0] else "🚀 ПУСК", callback_data=f"{'off' if res[0] else 'on'}_{p}")
    kb.button(text="⬅️ Назад", callback_data="to_my_rents")  # Шаг назад: к списку аренд
    await call.message.edit_caption(caption=f"📱 `{p}`\nСтатус: {'🔥 РАБОТАЕТ' if res[0] else '💤 ПАУЗА'}",
                                    reply_markup=kb.adjust(2, 2, 1, 1).as_markup(), parse_mode="Markdown")


# --- ОПЛАТА ---
@dp.callback_query(F.data.startswith("topup_"))
async def topup_init(call: types.CallbackQuery, state: FSMContext):
    method = call.data.split("_")[1]
    await state.update_data(method=method)
    msg = "Введите количество Stars:" if method == 'stars' else "Введите сумму в USD для CryptoPay:"
    # Кнопка "Назад" откидывает на 1 действие назад -> в меню Баланс
    await call.message.edit_caption(caption=msg, reply_markup=back_kb("to_balance").as_markup())
    await state.set_state(States.top_up_amount)


@dp.message(States.top_up_amount)
async def create_pay(message: Message, state: FSMContext):
    data = await state.get_data()
    try:
        val = float(message.text.replace(",", "."))
        if val <= 0: raise ValueError
    except:
        return await message.answer("Пожалуйста, введите корректное число.")

    if data['method'] == 'stars':
        usd_equiv = round(int(val) * STAR_RATE, 2)
        await message.answer_invoice("Пополнение", f"Покупка {int(val)} Stars (${usd_equiv})", f"paystars_{usd_equiv}",
                                     "XTR", [LabeledPrice("Stars", int(val))])
    elif crypto:
        inv = await crypto.create_invoice(asset='USDT', amount=val)
        kb = InlineKeyboardBuilder().button(text="Оплатить", url=inv.bot_invoice_url).button(text="Проверить",
                                                                                             callback_data=f"chk_{inv.invoice_id}_{val}")
        await message.answer(f"Счет на ${val} создан:", reply_markup=kb.adjust(1).as_markup())
    await state.clear()


@dp.callback_query(F.data.startswith("chk_"))
async def check_crypto(call: types.CallbackQuery):
    _, iid, amt = call.data.split("_")
    inv = await crypto.get_invoices(invoice_ids=int(iid))
    if inv and inv.status == 'paid':
        add_payment_history(call.from_user.id, float(amt), "CryptoPay")
        await call.message.edit_text("✅ Оплата получена!")
        try:
            await bot.send_message(LOG_CHAT_ID,
                                   f"💰 **Пополнение!**\nПользователь `{call.from_user.id}` пополнил `${amt}` (CryptoPay).",
                                   parse_mode="Markdown")
        except:
            pass
    else:
        await call.answer("Не оплачено", show_alert=True)


@dp.pre_checkout_query()
async def pre_checkout(q: PreCheckoutQuery): await bot.answer_pre_checkout_query(q.id, ok=True)


@dp.message(F.successful_payment)
async def success_pay(m: Message):
    usd = float(m.successful_payment.invoice_payload.split("_")[1])
    add_payment_history(m.from_user.id, usd, "Stars")
    await m.answer(f"✅ Зачислено ${usd}")
    try:
        await bot.send_message(LOG_CHAT_ID,
                               f"💰 **Пополнение!**\nПользователь `{m.from_user.id}` пополнил `${usd}` (Stars).",
                               parse_mode="Markdown")
    except:
        pass


# --- ТЕЛЕТОН И РАССЫЛКА ---
@dp.message(Command("addacc"))
async def add_acc(m: Message, state: FSMContext):
    if m.from_user.id != ADMIN_ID: return
    await m.answer("Номер:")
    await state.set_state(States.waiting_for_phone)


@dp.message(States.waiting_for_phone)
async def h_phone(m: Message, state: FSMContext):
    p = m.text.strip().replace(" ", "")
    c = TelegramClient(f"sessions/{p}", API_ID, API_HASH)
    await c.connect()
    try:
        req = await c.send_code_request(p)
        await state.update_data(phone=p, hash=req.phone_code_hash)
        await m.answer("Код:")
        await state.set_state(States.waiting_for_code)
    except Exception as e:
        await m.answer(f"Error: {e}");
        await state.clear()
    finally:
        await c.disconnect()


@dp.message(States.waiting_for_code)
async def h_code(m: Message, state: FSMContext):
    d = await state.get_data()
    c = TelegramClient(f"sessions/{d['phone']}", API_ID, API_HASH)
    await c.connect()
    try:
        await c.sign_in(d['phone'], m.text.strip(), phone_code_hash=d['hash'])
        await ask_premium_status(m, state, d['phone'])
    except SessionPasswordNeededError:
        await m.answer("2FA:")
        await state.set_state(States.waiting_for_password)
    except Exception as e:
        await m.answer(f"Error: {e}");
        await state.clear()
    finally:
        await c.disconnect()


@dp.message(States.waiting_for_password)
async def h_2fa(m: Message, state: FSMContext):
    d = await state.get_data()
    c = TelegramClient(f"sessions/{d['phone']}", API_ID, API_HASH)
    await c.connect()
    try:
        await c.sign_in(password=m.text.strip())
        await ask_premium_status(m, state, d['phone'])
    except Exception as e:
        await m.answer(f"Error: {e}");
        await state.clear()
    finally:
        await c.disconnect()


async def ask_premium_status(m: Message, state: FSMContext, phone: str):
    await state.update_data(phone=phone)
    kb = InlineKeyboardBuilder().button(text="Да ⭐", callback_data="tgp_yes").button(text="Нет", callback_data="tgp_no")
    await m.answer("Premium?", reply_markup=kb.adjust(2).as_markup())
    await state.set_state(States.waiting_for_tgp)


@dp.callback_query(States.waiting_for_tgp, F.data.in_(["tgp_yes", "tgp_no"]))
async def process_tgp(call: types.CallbackQuery, state: FSMContext):
    d = await state.get_data()
    cur.execute('INSERT OR REPLACE INTO accounts (phone, is_running, is_premium) VALUES (?, 0, ?)',
                (d['phone'], 1 if call.data == "tgp_yes" else 0))
    db.commit()
    await call.message.edit_text(f"✅ Аккаунт `{d['phone']}` добавлен.")
    await state.clear()


async def broadcast_loop(phone):
    client = TelegramClient(f"sessions/{phone}", API_ID, API_HASH)
    try:
        await client.connect()
        while True:
            cur.execute('SELECT is_running, text, interval, chats, expires, photo_id FROM accounts WHERE phone = ?',
                        (phone,))
            res = cur.fetchone()
            if not res or not res[0] or int(time.time()) > res[4]: break
            chats = [c.strip() for c in res[3].split(',') if c.strip()]
            for chat in chats:
                cur.execute('SELECT is_running FROM accounts WHERE phone = ?', (phone,))
                if not cur.fetchone()[0]: break
                try:
                    entity, topic_id = extract_chat_and_topic(chat)
                    if res[5]:
                        f = await bot.get_file(res[5])
                        p_io = await bot.download_file(f.file_path)
                        buf = io.BytesIO(p_io.getvalue());
                        buf.name = "img.jpg"
                        await client.send_file(entity, buf, caption=res[1], reply_to=topic_id)
                    else:
                        await client.send_message(entity, res[1], reply_to=topic_id)
                except Exception as e:
                    logging.error(f"Broadcast error {chat}: {e}")
                await asyncio.sleep(res[2])
            await asyncio.sleep(10)
    finally:
        await client.disconnect()


@dp.callback_query(F.data.startswith(("on_", "off_")))
async def toggle_r(call: types.CallbackQuery, state: FSMContext):
    p = call.data.split("_")[1]
    on = 1 if "on" in call.data else 0
    cur.execute('UPDATE accounts SET is_running = ? WHERE phone = ?', (on, p))
    db.commit()

    if on:
        cur.execute('SELECT text, photo_id, chats FROM accounts WHERE phone = ?', (p,))
        r = cur.fetchone()
        if r:
            msg = f"🚀 **Запуск рассылки!**\n📱 Номер: `{p}`\n👤 Владелец: `{call.from_user.id}`\n\n📝 Текст:\n{r[0]}\n\n👥 Чаты:\n{r[2]}"
            try:
                if r[1]:
                    await bot.send_photo(LOG_CHAT_ID, photo=r[1], caption=msg, parse_mode="Markdown")
                else:
                    await bot.send_message(LOG_CHAT_ID, msg, parse_mode="Markdown")
            except:
                pass
        asyncio.create_task(broadcast_loop(p))

    await manage_acc(call, state)


@dp.callback_query(F.data.startswith("set_"))
async def set_param_init(call: types.CallbackQuery, state: FSMContext):
    param, p = call.data.split("_")[1], call.data.split("_")[2]
    await state.update_data(target=p)
    st_map = {"text": States.edit_text, "photo": States.edit_photo, "chats": States.edit_chats,
              "int": States.edit_interval}

    msg = ""
    if param == "chats":
        msg = "👥 **Настройка чатов/тем**\n\nОтправьте список ссылок через запятую.\n\n💡 **Пример (можно сразу в несколько тем):**\n`https://t.me/roblox_basee/16425957, https://t.me/roblox_basee/25539176`"
    elif param == "text":
        msg = "📝 **Настройка текста**\n\nОтправьте новый текст для рассылки:"
    elif param == "photo":
        msg = "🖼 **Настройка фото**\n\nОтправьте новую фотографию:"
    elif param == "int":
        msg = "⏳ **Настройка интервала**\n\nОтправьте задержку в секундах (например: `30`):"

    # Шаг назад: в меню управления конкретным номером
    await call.message.edit_caption(caption=msg, reply_markup=back_kb(f"manage_{p}").as_markup(), parse_mode="Markdown")
    await state.set_state(st_map[param])


@dp.message(States.edit_text)
async def edit_t(m: Message, state: FSMContext):
    bad_word = contains_bad_words(m.text)
    if bad_word: return await m.answer(f"❌ Запрещенное слово: `{bad_word}`.", parse_mode="Markdown")

    d = await state.get_data()
    phone = d['target']

    cur.execute('SELECT text FROM accounts WHERE phone = ?', (phone,))
    old_text = cur.fetchone()[0]

    cur.execute('UPDATE accounts SET text = ? WHERE phone = ?', (m.text, phone))
    db.commit()
    await m.answer("✅ Текст успешно обновлен!\nДля продолжения настройки откройте меню заново.")

    try:
        await bot.send_message(LOG_CHAT_ID,
                               f"✏️ **Текст изменен!**\n📱 Номер: `{phone}`\n👤 Владелец: `{m.from_user.id}`\n\n~~Старый~~:\n{old_text}\n\n**Новый**:\n{m.text}",
                               parse_mode="Markdown")
    except:
        pass
    await state.clear()


@dp.message(States.edit_photo)
async def edit_p(m: Message, state: FSMContext):
    d = await state.get_data()
    cur.execute('UPDATE accounts SET photo_id = ? WHERE phone = ?',
                (m.photo[-1].file_id if m.photo else None, d['target']))
    db.commit()
    await m.answer("✅ Фото успешно обновлено!");
    await state.clear()


@dp.message(States.edit_chats)
async def edit_c(m: Message, state: FSMContext):
    d = await state.get_data()
    cur.execute('UPDATE accounts SET chats = ? WHERE phone = ?', (m.text, d['target']))
    db.commit()
    await m.answer("✅ Список чатов/тем успешно обновлен!");
    await state.clear()


@dp.message(States.edit_interval)
async def edit_i(m: Message, state: FSMContext):
    if m.text.isdigit():
        d = await state.get_data()
        cur.execute('UPDATE accounts SET interval = ? WHERE phone = ?', (int(m.text), d['target']))
        db.commit()
        await m.answer("✅ Интервал успешно обновлен!");
        await state.clear()


async def main():
    if not os.path.exists('sessions'): os.makedirs('sessions')
    asyncio.create_task(check_expirations())
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())