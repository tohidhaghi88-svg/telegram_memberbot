"""
main.py - Telegram coin/member-order bot (webhook mode)
Requirements:
pip install python-telegram-bot==20.3 aiosqlite jdatetime

Environment variables (set these in Render -> Environment):
TOKEN            = your bot token (from @BotFather)
WEBHOOK_URL      = https://your-app-name.onrender.com
MAIN_CHANNEL_ID  = @YourMainChannel  (or numeric -100... id)
OWNER_ID         = your numeric Telegram id
PORT (optional)  = 8080 (Render sets PORT automatically)
"""

import os
import logging
import asyncio
import aiosqlite
import datetime
import jdatetime
from decimal import Decimal
from typing import Optional

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.constants import ParseMode
from telegram.ext import (
    ApplicationBuilder,
    ContextTypes,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    filters,
)

# --- Config from env ---
TOKEN = os.getenv("TOKEN", "")
WEBHOOK_URL = os.getenv("WEBHOOK_URL", "https://mycoinbot.onrender.com")
MAIN_CHANNEL_ID = os.getenv("MAIN_CHANNEL_ID", "@YOUR_MAIN_CHANNEL")
OWNER_ID = int(os.getenv("OWNER_ID", "0") or 0)

DAILY_COINS = Decimal(os.getenv("DAILY_COINS", "3"))
REFERRAL_BONUS = Decimal(os.getenv("REFERRAL_BONUS", "20"))
PRICE_PER_MEMBER = Decimal(os.getenv("PRICE_PER_MEMBER", "0.5"))
MIN_ORDER = int(os.getenv("MIN_ORDER", "30"))
MIN_TRANSFER = Decimal(os.getenv("MIN_TRANSFER", "20"))
DATABASE = os.getenv("DATABASE", "bot_db.sqlite3")
# -----------------------

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ---------- Database helpers --------------
async def init_db():
    async with aiosqlite.connect(DATABASE) as db:
        await db.execute("""
        CREATE TABLE IF NOT EXISTS users(
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            mention TEXT,
            coins REAL DEFAULT 0,
            joined_at TEXT,
            referrals INTEGER DEFAULT 0,
            ref_by INTEGER DEFAULT NULL
        )""")
        await db.execute("""
        CREATE TABLE IF NOT EXISTS orders(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id INTEGER,
            chat_link TEXT,
            chat_title TEXT,
            chat_description TEXT,
            requested INTEGER,
            done INTEGER DEFAULT 0,
            price_per_member REAL DEFAULT 0.5,
            created_at TEXT,
            main_message_id INTEGER DEFAULT NULL,
            posted_chat_id TEXT DEFAULT NULL
        )""")
        await db.execute("""
        CREATE TABLE IF NOT EXISTS texts(
            key TEXT PRIMARY KEY,
            content TEXT
        )""")
        await db.execute("""
        CREATE TABLE IF NOT EXISTS daily(
            user_id INTEGER PRIMARY KEY,
            last_claim TEXT
        )""")
        await db.commit()
    logger.info("Database initialized.")

async def ensure_user(user_id: int, username: Optional[str]):
    async with aiosqlite.connect(DATABASE) as db:
        cur = await db.execute("SELECT user_id FROM users WHERE user_id=?", (user_id,))
        row = await cur.fetchone()
        if not row:
            joined = jdatetime.datetime.fromgregorian(datetime=datetime.datetime.utcnow())
            mention = f"[{username or 'user'}](tg://user?id={user_id})"
            await db.execute(
                "INSERT INTO users(user_id,username,mention,coins,joined_at) VALUES(?,?,?,?,?)",
                (user_id, username or "", mention, 0.0, joined.strftime("%Y-%m-%d")),
            )
            await db.commit()

async def add_coins(user_id: int, amount: Decimal):
    async with aiosqlite.connect(DATABASE) as db:
        await db.execute("UPDATE users SET coins = coins + ? WHERE user_id=?", (float(amount), user_id))
        await db.commit()

async def get_coins(user_id: int) -> Decimal:
    async with aiosqlite.connect(DATABASE) as db:
        cur = await db.execute("SELECT coins FROM users WHERE user_id=?", (user_id,))
        row = await cur.fetchone()
        return Decimal(str(row[0])) if row and row[0] is not None else Decimal("0")

async def set_text(key: str, content: str):
    async with aiosqlite.connect(DATABASE) as db:
        cur = await db.execute("SELECT key FROM texts WHERE key=?", (key,))
        if await cur.fetchone():
            await db.execute("UPDATE texts SET content=? WHERE key=?", (content, key))
        else:
            await db.execute("INSERT INTO texts(key,content) VALUES(?,?)", (key, content))
        await db.commit()

async def get_text(key: str) -> str:
    async with aiosqlite.connect(DATABASE) as db:
        cur = await db.execute("SELECT content FROM texts WHERE key=?", (key,))
        row = await cur.fetchone()
        if row:
            return row[0]
    defaults = {
        "main_menu": "🔸 به ربات خوش آمدید! لطفا یکی از دکمه‌ها را انتخاب کنید",
        "daily_info": "روزانه می‌توانید یک‌بار سکه دریافت کنید. دکمهٔ زیر را بزنید.",
        "order_post_template": "🆕 سفارش جدید از {owner_mention}\n\n{chat_title}\n\n{chat_link}\n\n{chat_description}"
    }
    return defaults.get(key, "")

# ---------- Keyboards ----------
def make_main_keyboard():
    keyboard = [
        [InlineKeyboardButton("دریافت سکه🪙", callback_data="menu_daily")],
        [InlineKeyboardButton("حساب کاربری 👤", callback_data="menu_account")],
        [InlineKeyboardButton("سفارش ممبر🔋", callback_data="menu_order")],
        [InlineKeyboardButton("زیر مجموعه گیری✉️", callback_data="menu_ref")],
        [InlineKeyboardButton("انتقال سکه 📤", callback_data="menu_transfer")],
    ]
    return InlineKeyboardMarkup(keyboard)

def make_back_button():
    return InlineKeyboardMarkup([[InlineKeyboardButton("بازگشت به منو اصلی 🔙", callback_data="back_main")]])

# ---------- Handlers ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    args = context.args or []
    await ensure_user(user.id, user.username)

    # referral handling
    if args:
        try:
            ref_id = int(args[0])
            if ref_id != user.id:
                async with aiosqlite.connect(DATABASE) as db:
                    cur = await db.execute("SELECT ref_by FROM users WHERE user_id=?", (user.id,))
                    row = await cur.fetchone()
                    already = row and row[0] is not None
                    if not already:
                        await db.execute("UPDATE users SET ref_by=? WHERE user_id=?", (ref_id, user.id))
                        await db.execute("UPDATE users SET coins = coins + ? WHERE user_id=?", (float(REFERRAL_BONUS), ref_id))
                        await db.execute("UPDATE users SET referrals = referrals + 1 WHERE user_id=?", (ref_id,))
                        await db.commit()
                        try:
                            await context.bot.send_message(chat_id=ref_id, text=f"🎉 شما {REFERRAL_BONUS} سکه بابت دعوت کاربر جدید دریافت کردید!")
                        except Exception:
                            pass
        except Exception as e:
            logger.info("referral parse error: %s", e)

    text = await get_text("main_menu")
    if update.message:
        await update.message.reply_text(text, reply_markup=make_main_keyboard())
    else:
        await update.effective_chat.send_message(text, reply_markup=make_main_keyboard())

async def edit_text_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if user.id != OWNER_ID:
        await update.message.reply_text("فقط مالک می‌تواند این دستور را اجرا کند.")
        return
    payload = update.message.text.split("\n", 1)
    if len(payload) < 2:
        await update.message.reply_text("فرمت صحیح: /edit_text key (در خط اول) و در خط دوم متن جدید را بنویسید.")
        return
    first = payload[0].split(" ", 1)
    if len(first) < 2:
        await update.message.reply_text("لطفا کلید متن را مشخص کنید. مثال: /edit_text main_menu")
        return
    key = first[1].strip()
    content = payload[1].strip()
    await set_text(key, content)
    await update.message.reply_text("✅ متن با موفقیت ذخیره شد.")

async def callback_query(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    uid = query.from_user.id

    if data == "back_main":
        await query.edit_message_text(await get_text("main_menu"), reply_markup=make_main_keyboard())
        return

    if data == "menu_daily":
        daily_text = await get_text("daily_info")
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("دریافت سکه روزانه", callback_data="claim_daily")],
            [InlineKeyboardButton("عضویت در کانال", callback_data="show_order_template")],
            [InlineKeyboardButton("بازگشت", callback_data="back_main")]
        ])
        await query.edit_message_text(daily_text, reply_markup=kb)
        return

    if data == "claim_daily":
        async with aiosqlite.connect(DATABASE) as db:
            cur = await db.execute("SELECT last_claim FROM daily WHERE user_id=?", (uid,))
            row = await cur.fetchone()
            today = datetime.date.today().isoformat()
            if row and row[0] == today:
                await query.edit_message_text("شما امروز قبلا سکهٔ روزانه را دریافت کرده‌اید.", reply_markup=make_back_button())
            else:
                await db.execute("REPLACE INTO daily(user_id,last_claim) VALUES(?,?)", (uid, today))
                await db.commit()
                await add_coins(uid, DAILY_COINS)
                coins = await get_coins(uid)
                await query.edit_message_text(f"✅ دریافت شد: {DAILY_COINS} سکه. موجودی کنونی شما: {coins}", reply_markup=make_back_button())
        return

    if data == "menu_account":
        async with aiosqlite.connect(DATABASE) as db:
            cur = await db.execute('SELECT username,coins,joined_at,referrals,ref_by FROM users WHERE user_id=?', (uid,))
            row = await cur.fetchone()
            if not row:
                await ensure_user(uid, query.from_user.username)
                cur = await db.execute('SELECT username,coins,joined_at,referrals,ref_by FROM users WHERE user_id=?', (uid,))
                row = await cur.fetchone()
            username, coins, joined_at, referrals, ref_by = row
            cur2 = await db.execute('SELECT COUNT(*) FROM orders WHERE owner_id=?', (uid,))
            total_orders = (await cur2.fetchone())[0]
            cur3 = await db.execute('SELECT COUNT(*) FROM orders WHERE owner_id=? AND done>=requested', (uid,))
            done_orders = (await cur3.fetchone())[0]
            mention = f"[{username or query.from_user.first_name}](tg://user?id={uid})"
            text = (f"منشن: {mention}\n"
                    f"ایدی عددی: {uid}\n"
                    f"تعداد سفارش‌ها: {total_orders}\n"
                    f"تاریخ عضویت: {joined_at}\n"
                    f"تعداد زیرمجموعه‌ها: {referrals}\n"
                    f"موجودی: {coins} سکه")
            await query.edit_message_text(text, reply_markup=make_back_button(), parse_mode=ParseMode.MARKDOWN)
        return

    if data == "menu_order":
        await query.edit_message_text('لطفا تعداد ممبر مورد نظر را (حداقل 30) به صورت عدد وارد کنید:', reply_markup=make_back_button())
        context.user_data['expect_order_count'] = True
        return

    if data == "menu_ref":
        ref_link = f"https://t.me/{(await context.bot.get_me()).username}?start={uid}"
        kb = InlineKeyboardMarkup([[InlineKeyboardButton('دریافت لینک مخصوص', callback_data='get_ref_link')],[InlineKeyboardButton('بازگشت', callback_data='back_main')]])
        await query.edit_message_text(f"لینک مخصوص شما:\n{ref_link}", reply_markup=kb)
        return

    if data == "get_ref_link":
        ref_link = f"https://t.me/{(await context.bot.get_me()).username}?start={uid}"
        await query.edit_message_text(f'لینک شما:\n{ref_link}', reply_markup=make_back_button())
        return

    if data == "menu_transfer":
        await query.edit_message_text('لطفا ایدی عددی یا یوزرنیم کاربر مورد نظر را وارد کنید (مثال: @username یا 123456789):', reply_markup=make_back_button())
        context.user_data['expect_transfer_user'] = True
        return

    if data == "show_order_template":
        await query.edit_message_text('برای دریافت پاداش لطفا ابتدا از طریق دکمه عضویت وارد کانال شوید و سپس دکمه تایید ورود را بزنید.', reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton('تایید ورود', callback_data='confirm_join')],[InlineKeyboardButton('بازگشت', callback_data='back_main')]]))
        return

    if data == "confirm_join":
        chat = MAIN_CHANNEL_ID
        try:
            member = await context.bot.get_chat_member(chat_id=chat, user_id=uid)
            status = member.status
            if status in ('member','administrator','creator'):
                await add_coins(uid, Decimal("4"))
                await query.edit_message_text('✅ تایید شد. 4 سکه به حساب شما افزوده شد.', reply_markup=make_back_button())
            else:
                await query.edit_message_text('شما عضو کانال نیستید یا دسترسی لازم را ندارید. لطفا ابتدا به کانال بپیوندید.', reply_markup=make_back_button())
        except Exception as e:
            logger.info('confirm_join error: %s', e)
            await query.edit_message_text('خطا در بررسی عضویت: اطمینان حاصل کنید که ربات در کانال حضور دارد.', reply_markup=make_back_button())
        return

    if data and data.startswith("join_reward_order_"):
        try:
            order_id = int(data.split("_")[-1])
        except:
            await query.edit_message_text("شناسه سفارش نامعتبر.", reply_markup=make_back_button())
            return

        async with aiosqlite.connect(DATABASE) as db:
            cur = await db.execute("SELECT requested,done,chat_link,owner_id,main_message_id,posted_chat_id FROM orders WHERE id=?", (order_id,))
            row = await cur.fetchone()
            if not row:
                await query.edit_message_text("سفارش پیدا نشد.", reply_markup=make_back_button())
                return
            requested, done, chat_link, owner_id, main_msg_id, posted_chat_id = row

        target = chat_link
        try:
            chat_obj = await context.bot.get_chat(target)
            member = await context.bot.get_chat_member(chat_obj.id, uid)
            if member.status in ('member', 'administrator', 'creator'):
                await add_coins(uid, Decimal("4"))
                async with aiosqlite.connect(DATABASE) as db:
                    await db.execute("UPDATE orders SET done = done + 1 WHERE id=?", (order_id,))
                    await db.commit()
                    cur2 = await db.execute("SELECT done,requested,main_message_id,posted_chat_id FROM orders WHERE id=?", (order_id,))
                    new_row = await cur2.fetchone()
                    new_done, new_requested, new_main_msg_id, new_posted_chat_id = new_row
                await query.edit_message_text("✅ ورود شما تایید شد و 4 سکه به حساب شما اضافه شد.", reply_markup=make_back_button())

                if new_done >= new_requested:
                    try:
                        if new_main_msg_id and new_posted_chat_id:
                            await context.bot.delete_message(chat_id=new_posted_chat_id, message_id=int(new_main_msg_id))
                    except Exception as e:
                        logger.info("failed to delete completed order message: %s", e)
                return
            else:
                await query.edit_message_text("شما عضو این کانال/گروه نیستید یا وضعیت شما قابل قبول نیست.", reply_markup=make_back_button())
                return
        except Exception as e:
            logger.info("join_reward check error: %s", e)
            await query.edit_message_text("خطا در بررسی عضویت. ممکن است لینک کانال صحیح نباشد یا ربات توانایی بررسی را ندارد.", reply_markup=make_back_button())
            return

    await query.edit_message_text("دکمه نامشخص", reply_markup=make_back_button())

# ---------- Message handler (text inputs) ----------
async def text_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    await ensure_user(user.id, user.username)

    if context.user_data.get('expect_order_count'):
        context.user_data.pop('expect_order_count', None)
        txt = update.message.text.strip()
        try:
            count = int(txt)
        except:
            await update.message.reply_text('عدد نامعتبر. لطفا یک عدد بین 30 و 1000000 وارد کنید.')
            return
        if count < MIN_ORDER:
            await update.message.reply_text(f'حداقل تعداد {MIN_ORDER} می‌باشد.')
            return
        price = Decimal(count) * PRICE_PER_MEMBER
        coins = await get_coins(user.id)
        if coins < price:
            await update.message.reply_text(f'موجودی کافی نیست. قیمت سفارش: {price} سکه. موجودی شما: {coins}')
            return
        async with aiosqlite.connect(DATABASE) as db:
            await db.execute('INSERT INTO orders(owner_id,chat_link,chat_title,chat_description,requested,done,price_per_member,created_at) VALUES(?,?,?,?,?,?,?,?)',
                             (user.id, 'need_link', 'عنوان نامشخص', 'توضیحات کانال', count, 0, float(PRICE_PER_MEMBER), datetime.datetime.utcnow().isoformat()))
            await db.execute('UPDATE users SET coins = coins - ? WHERE user_id=?', (float(price), user.id))
            await db.commit()
        await update.message.reply_text('سفارش شما ثبت شد. لطفا لینک یا یوزرنیم کانال/گروه خود را ارسال کنید تا در کانال اصلی منتشر شود. (مثال: @channelusername یا https://t.me/...)', reply_markup=make_back_button())
        context.user_data['expect_order_link'] = True
        return

    if context.user_data.get('expect_order_link'):
        context.user_data.pop('expect_order_link', None)
        link = update.message.text.strip()
        async with aiosqlite.connect(DATABASE) as db:
            cur = await db.execute('SELECT id, owner_id, requested FROM orders WHERE owner_id=? ORDER BY id DESC LIMIT 1', (user.id,))
            row = await cur.fetchone()
            if not row:
                await update.message.reply_text('سفارش یافت نشد')
                return
            order_id, owner_id, requested = row
            chat_title = f'سفارش {order_id}'
            chat_desc = 'بیوگرافی کانال'
            await db.execute('UPDATE orders SET chat_link=?, chat_title=?, chat_description=? WHERE id=?', (link, chat_title, chat_desc, order_id))
            await db.commit()

        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton('عضویت در کانال', url=link)],
            [InlineKeyboardButton('دریافت پاداش', callback_data=f'join_reward_order_{order_id}')]
        ])
        post_text = (await get_text('order_post_template')).format(
            owner_mention=f"[{user.username or user.first_name}](tg://user?id={user.id})",
            chat_title=chat_title,
            chat_link=link,
            chat_description=chat_desc
        )
        try:
            sent = await context.bot.send_message(chat_id=MAIN_CHANNEL_ID, text=post_text, reply_markup=kb, parse_mode=ParseMode.MARKDOWN)
            async with aiosqlite.connect(DATABASE) as db:
                await db.execute('UPDATE orders SET main_message_id=?, posted_chat_id=? WHERE id=?', (sent.message_id, str(MAIN_CHANNEL_ID), order_id))
                await db.commit()
            await update.message.reply_text('سفارش شما در کانال اصلی منتشر شد.', reply_markup=make_main_keyboard())
        except Exception as e:
            logger.info('post order error: %s', e)
            await update.message.reply_text('خطا در ارسال به کانال اصلی. لطفا مطمئن شوید ربات ادمین کانال است.', reply_markup=make_main_keyboard())
        return

    if context.user_data.get('expect_transfer_user'):
        context.user_data.pop('expect_transfer_user', None)
        target_text = update.message.text.strip()
        if target_text.startswith('@'):
            try:
                member = await context.bot.get_chat(target_text)
                target_id = member.id
            except Exception:
                await update.message.reply_text('یوزرنیم نامعتبر یا ربات نتوانست کاربر را پیدا کند.')
                return
        else:
            try:
                target_id = int(target_text)
            except:
                await update.message.reply_text('فرمت نامعتبر. لطفا @username یا id را وارد کنید.')
                return
        context.user_data['transfer_target'] = target_id
        await update.message.reply_text(f'حالا مقدار سکه را وارد کنید (حداقل {MIN_TRANSFER}):', reply_markup=make_back_button())
        context.user_data['expect_transfer_amount'] = True
        return

    if context.user_data.get('expect_transfer_amount'):
        context.user_data.pop('expect_transfer_amount', None)
        amount_text = update.message.text.strip()
        try:
            amount = Decimal(amount_text)
        except:
            await update.message.reply_text('لطفا مقدار را به انگلیسی و به صورت عدد وارد کنید.')
            return
        if amount < MIN_TRANSFER:
            await update.message.reply_text(f'حداقل مقدار انتقال {MIN_TRANSFER} است.')
            return
        target_id = context.user_data.get('transfer_target')
        if target_id is None:
            await update.message.reply_text('کاربر مقصد مشخص نیست.')
            return
        coins = await get_coins(user.id)
        if coins < amount:
            await update.message.reply_text('موجودی کافی نیست.')
            return
        async with aiosqlite.connect(DATABASE) as db:
            cur = await db.execute('SELECT user_id,username FROM users WHERE user_id=?', (target_id,))
            row = await cur.fetchone()
            if not row:
                await update.message.reply_text('کاربر مقصد عضو ربات نیست یا ربات را بلاک کرده است. انتقال انجام نشد.')
                return
            await db.execute('UPDATE users SET coins = coins - ? WHERE user_id=?', (float(amount), user.id))
            await db.execute('UPDATE users SET coins = coins + ? WHERE user_id=?', (float(amount), target_id))
            await db.commit()
            target_username = row[1]
        await update.message.reply_text(f'انتقال با موفقیت انجام شد. {amount} سکه به کاربر ارسال شد.')
        try:
            await context.bot.send_message(chat_id=target_id, text=f'کاربر {user.mention_html()} به شما {amount} سکه منتقل کرد.', parse_mode="HTML")
        except Exception:
            pass
        return

    await update.message.reply_text('لطفا از منو استفاده کنید.', reply_markup=make_main_keyboard())

# ---------- main webhook setup ----------
async def main():
    if not TOKEN:
        logger.error("TOKEN environment variable is empty. Exiting.")
        return

    await init_db()
    app = ApplicationBuilder().token(TOKEN).build()

    # handlers
    app.add_handler(CommandHandler('start', start))
    app.add_handler(CommandHandler('edit_text', edit_text_cmd))
    app.add_handler(CallbackQueryHandler(callback_query))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_message))

    port = int(os.environ.get("PORT", "8080"))
    webhook_path = "webhook"
    public_url = WEBHOOK_URL.rstrip("/")

    logger.info("Setting webhook to %s/%s", public_url, webhook_path)
    try:
        await app.bot.set_webhook(url=f"{public_url}/{webhook_path}")
    except Exception as e:
        logger.exception("Failed to set webhook: %s", e)

    # start webhook listener (this call blocks)
    await app.run_webhook(
        listen="0.0.0.0",
        port=port,
        url_path=webhook_path,
        webhook_url=f"{public_url}/{webhook_path}"
    )

if __name__ == '__main__':
    import nest_asyncio
    import asyncio

    nest_asyncio.apply()  # اجازه می‌دهد حلقهٔ async تودرتو اجرا شود

    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Bot stopped")