import logging
import os
import sqlite3
from datetime import datetime, timezone

from telegram import ReplyKeyboardMarkup, Update
from telegram.constants import DiceEmoji
from telegram.ext import (
    Application, CommandHandler, MessageHandler, ContextTypes, filters
)

TOKEN = os.getenv("BOT_TOKEN", "").strip()
DB_PATH = os.getenv("DB_PATH", "stars_bot.sqlite3")
START_BALANCE = 100
MIN_BET = 5
MAX_BET = 500
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))  # Ваш Telegram user ID

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
)
log = logging.getLogger(__name__)

MENU = ReplyKeyboardMarkup(
    [["🎲 Играть", "⭐ Баланс"], ["📜 История", "❔ Правила"]],
    resize_keyboard=True,
)

def connect():
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    with connect() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS players (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                balance INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS games (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                bet INTEGER NOT NULL,
                dice INTEGER NOT NULL,
                delta INTEGER NOT NULL,
                balance_after INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
        """)

def register_player(user):
    with connect() as con:
        con.execute(
            """INSERT OR IGNORE INTO players(user_id, username, balance, created_at)
               VALUES (?, ?, ?, ?)""",
            (user.id, user.username or user.full_name, START_BALANCE,
             datetime.now(timezone.utc).isoformat()),
        )
        con.execute(
            "UPDATE players SET username=? WHERE user_id=?",
            (user.username or user.full_name, user.id),
        )

def get_balance(user_id):
    with connect() as con:
        row = con.execute(
            "SELECT balance FROM players WHERE user_id=?", (user_id,)
        ).fetchone()
        return row["balance"] if row else None

def record_game(user_id, bet, dice):
    # delta is the net change: a win returns the stake plus an equal profit (net +bet).
    delta = bet if dice in (2, 4, 6) else -bet
    with connect() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute(
            "SELECT balance FROM players WHERE user_id=?", (user_id,)
        ).fetchone()
        if row is None:
            con.rollback()
            raise ValueError("Игрок не зарегистрирован.")
        balance = row["balance"]
        if bet < MIN_BET or bet > MAX_BET or bet > balance:
            con.rollback()
            raise ValueError("Недопустимая ставка или недостаточно звёзд.")
        new_balance = balance + delta
        con.execute(
            "UPDATE players SET balance=? WHERE user_id=?",
            (new_balance, user_id),
        )
        con.execute(
            """INSERT INTO games(user_id, bet, dice, delta, balance_after, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (user_id, bet, dice, delta, new_balance,
             datetime.now(timezone.utc).isoformat()),
        )
        con.commit()
        return new_balance, delta

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    register_player(user)
    await update.message.reply_text(
        f"Привет, {user.first_name}! ⭐\n"
        f"Тебе начислено {START_BALANCE} виртуальных звёзд.\n\n"
        "Нажми «🎲 Играть» и введи ставку от 5 до 500 ⭐.\n"
        "Это игровая валюта без денежной стоимости.",
        reply_markup=MENU,
    )

async def balance(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register_player(update.effective_user)
    amount = get_balance(update.effective_user.id)
    await update.message.reply_text(f"Твой баланс: ⭐ {amount}", reply_markup=MENU)

async def rules(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🎲 Правила:\n"
        "• Выпало 1, 3 или 5 — ставка списывается.\n"
        "• Выпало 2, 4 или 6 — начисляется выплата x2 от ставки "
        "(чистый выигрыш равен размеру ставки).\n"
        f"• Ставка: от {MIN_BET} до {MAX_BET} ⭐, но не больше текущего баланса.\n"
        "• Используются только виртуальные звёзды — их нельзя купить, вывести или обменять.",
        reply_markup=MENU,
    )

async def play_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["waiting_for_bet"] = True
    await update.message.reply_text(
        f"Введи ставку числом от {MIN_BET} до {MAX_BET} ⭐.\n"
        "Ставка также не может превышать твой баланс."
    )

async def history(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_player(update.effective_user)
    with connect() as con:
        rows = con.execute(
            """SELECT bet, dice, delta, balance_after FROM games
               WHERE user_id=? ORDER BY id DESC LIMIT 10""",
            (user_id,),
        ).fetchall()
    if not rows:
        await update.message.reply_text("Пока игр нет.", reply_markup=MENU)
        return
    lines = ["📜 Последние игры:"]
    for row in rows:
        outcome = "победа" if row["delta"] > 0 else "проигрыш"
        change = f"+{row['delta']}" if row["delta"] > 0 else str(row["delta"])
        lines.append(
            f"🎲 {row['dice']} | ставка {row['bet']} ⭐ | {outcome} ({change}) | "
            f"баланс {row['balance_after']} ⭐"
        )
    await update.message.reply_text("\n".join(lines), reply_markup=MENU)

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (update.message.text or "").strip()
    if text == "⭐ Баланс":
        return await balance(update, context)
    if text == "🎲 Играть":
        return await play_prompt(update, context)
    if text == "📜 История":
        return await history(update, context)
    if text == "❔ Правила":
        return await rules(update, context)

    if not context.user_data.get("waiting_for_bet"):
        await update.message.reply_text("Выбери действие в меню или отправь /help.", reply_markup=MENU)
        return

    try:
        bet = int(text)
    except ValueError:
        await update.message.reply_text("Введи ставку целым числом, например 10.")
        return

    register_player(update.effective_user)
    current = get_balance(update.effective_user.id)
    if bet < MIN_BET or bet > MAX_BET:
        await update.message.reply_text(f"Ставка должна быть от {MIN_BET} до {MAX_BET} ⭐.")
        return
    if bet > current:
        await update.message.reply_text(f"Недостаточно звёзд. Твой баланс: {current} ⭐.")
        return

    context.user_data["waiting_for_bet"] = False
    await update.message.reply_text(f"Твоя ставка: {bet} ⭐. Бросаю кубик…")
    dice_message = await update.message.reply_dice(emoji=DiceEmoji.DICE)
    dice_value = dice_message.dice.value
    new_balance, delta = record_game(update.effective_user.id, bet, dice_value)

    if dice_value in (2, 4, 6):
        await update.message.reply_text(
            f"🎉 Выпало {dice_value}! Победа!\n"
            f"Ты получил выплату {bet * 2} ⭐ (ставка + чистый выигрыш {bet} ⭐).\n"
            f"Новый баланс: ⭐ {new_balance}",
            reply_markup=MENU,
        )
    else:
        await update.message.reply_text(
            f"😕 Выпало {dice_value}. Ставка {bet} ⭐ проиграна.\n"
            f"Новый баланс: ⭐ {new_balance}",
            reply_markup=MENU,
        )

async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if ADMIN_ID == 0 or user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Доступ запрещён.")
        return
    await update.message.reply_text(
        "👑 Админ-панель\n"
        "Команды:\n"
        "/stats — количество игроков и игр\n"
        "/addstars USER_ID AMOUNT — начислить виртуальные звёзды игроку\n"
        "Узнать свой Telegram ID можно через @userinfobot."
    )

async def admin_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if ADMIN_ID == 0 or update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Доступ запрещён.")
        return
    with connect() as con:
        players = con.execute("SELECT COUNT(*) AS n FROM players").fetchone()["n"]
        games = con.execute("SELECT COUNT(*) AS n FROM games").fetchone()["n"]
    await update.message.reply_text(f"📊 Игроков: {players}\n🎲 Игр: {games}")

async def admin_addstars(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if ADMIN_ID == 0 or update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Доступ запрещён.")
        return
    if len(context.args) != 2:
        await update.message.reply_text("Формат: /addstars USER_ID AMOUNT")
        return
    try:
        target_id = int(context.args[0])
        amount = int(context.args[1])
    except ValueError:
        await update.message.reply_text("USER_ID и AMOUNT должны быть числами.")
        return
    if amount <= 0 or amount > 1000000:
        await update.message.reply_text("Сумма должна быть от 1 до 1 000 000.")
        return
    with connect() as con:
        cur = con.execute(
            "UPDATE players SET balance = balance + ? WHERE user_id = ?",
            (amount, target_id),
        )
        if cur.rowcount == 0:
            await update.message.reply_text("Игрок не найден. Он должен сначала нажать /start.")
            return
        new_balance = con.execute(
            "SELECT balance FROM players WHERE user_id=?", (target_id,)
        ).fetchone()["balance"]
    await update.message.reply_text(
        f"✅ Начислено {amount} ⭐ игроку {target_id}. Новый баланс: {new_balance} ⭐"
    )

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "/start — регистрация\n/balance — баланс\n/play — начать игру\n/history — история\n/rules — правила",
        reply_markup=MENU,
    )

def main():
    if not TOKEN:
        raise SystemExit(
            "Не задан BOT_TOKEN. Создай бота через @BotFather и запусти "
            "с переменной окружения BOT_TOKEN."
        )
    init_db()
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("balance", balance))
    app.add_handler(CommandHandler("play", play_prompt))
    app.add_handler(CommandHandler("history", history))
    app.add_handler(CommandHandler("rules", rules))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("admin", admin_panel))
    app.add_handler(CommandHandler("stats", admin_stats))
    app.add_handler(CommandHandler("addstars", admin_addstars))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    log.info("Virtual Stars bot is running")
    app.run_polling()

if __name__ == "__main__":
    main()
