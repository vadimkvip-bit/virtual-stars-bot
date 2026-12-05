
import asyncio
import logging
import os
import sqlite3
import time

from contextlib import contextmanager
from datetime import datetime, timezone

from telegram import ReplyKeyboardMarkup, Update
from telegram.constants import DiceEmoji
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)


# =========================
# НАСТРОЙКИ
# =========================

TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
DB_PATH = os.getenv("DB_PATH", "/tmp/stars_bot.sqlite3")

START_BALANCE = 100
DEFAULT_BET = 10
MAX_BET = 1_000_000
ROLL_DELAY = 2

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)

log = logging.getLogger(__name__)

# Отдельная блокировка и время броска для каждого игрока
player_locks = {}
last_roll_at = {}


# =========================
# КЛАВИАТУРА
# =========================

MENU = ReplyKeyboardMarkup(
    [
        ["🎲 Бросить кубик", "⭐ Баланс"],
        ["🎯 Моя ставка", "📜 История"],
        ["🏆 Рейтинг", "❔ Правила"],
        ["❓ Помощь"],
    ],
    resize_keyboard=True,
)


# =========================
# БАЗА ДАННЫХ
# =========================

@contextmanager
def db():
    folder = os.path.dirname(os.path.abspath(DB_PATH))
    os.makedirs(folder, exist_ok=True)

    con = sqlite3.connect(
        os.path.abspath(DB_PATH),
        timeout=30
    )
    con.row_factory = sqlite3.Row

    try:
        con.execute("PRAGMA busy_timeout = 30000")
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def init_db():
    with db() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS players (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                balance INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                bet INTEGER NOT NULL DEFAULT 10
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS rolls (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                dice INTEGER NOT NULL,
                earned INTEGER NOT NULL,
                balance_after INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                bet INTEGER NOT NULL DEFAULT 0,
                net_change INTEGER NOT NULL DEFAULT 0,
                result TEXT NOT NULL DEFAULT 'legacy'
            )
        """)

        # Миграция старой таблицы игроков
        player_columns = {
            row["name"]
            for row in con.execute(
                "PRAGMA table_info(players)"
            ).fetchall()
        }

        if "bet" not in player_columns:
            con.execute("""
                ALTER TABLE players
                ADD COLUMN bet INTEGER NOT NULL DEFAULT 10
            """)

        # Миграция старой таблицы бросков
        roll_columns = {
            row["name"]
            for row in con.execute(
                "PRAGMA table_info(rolls)"
            ).fetchall()
        }

        if "bet" not in roll_columns:
            con.execute("""
                ALTER TABLE rolls
                ADD COLUMN bet INTEGER NOT NULL DEFAULT 0
            """)

        if "net_change" not in roll_columns:
            con.execute("""
                ALTER TABLE rolls
                ADD COLUMN net_change INTEGER NOT NULL DEFAULT 0
            """)

        if "result" not in roll_columns:
            con.execute("""
                ALTER TABLE rolls
                ADD COLUMN result TEXT NOT NULL DEFAULT 'legacy'
            """)


def register(user):
    now = datetime.now(timezone.utc).isoformat()
    username = user.username or user.full_name

    with db() as con:
        con.execute("""
            INSERT OR IGNORE INTO players
            (user_id, username, balance, created_at, bet)
            VALUES (?, ?, ?, ?, ?)
        """, (
            user.id,
            username,
            START_BALANCE,
            now,
            DEFAULT_BET,
        ))

        con.execute("""
            UPDATE players
            SET username = ?
            WHERE user_id = ?
        """, (username, user.id))


def get_player(user_id):
    with db() as con:
        return con.execute(
            "SELECT * FROM players WHERE user_id = ?",
            (user_id,)
        ).fetchone()


def balance_of(user_id):
    player = get_player(user_id)
    return player["balance"] if player else None


def save_roll(user_id, dice_value, bet):
    now = datetime.now(timezone.utc).isoformat()

    if dice_value in (2, 4, 6):
        result = "win"
        net_change = bet
    else:
        result = "loss"
        net_change = -bet

    with db() as con:
        con.execute("BEGIN IMMEDIATE")

        player = con.execute("""
            SELECT balance
            FROM players
            WHERE user_id = ?
        """, (user_id,)).fetchone()

        if player is None:
            raise ValueError("Игрок не найден.")

        if player["balance"] < bet:
            raise ValueError("Недостаточно звёзд.")

        new_balance = player["balance"] + net_change

        con.execute("""
            UPDATE players
            SET balance = ?
            WHERE user_id = ?
        """, (new_balance, user_id))

        con.execute("""
            INSERT INTO rolls
            (user_id, dice, earned, balance_after,
             created_at, bet, net_change, result)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            user_id,
            dice_value,
            net_change,
            new_balance,
            now,
            bet,
            net_change,
            result,
        ))

    return result, new_balance


def is_admin(user_id):
    return ADMIN_ID != 0 and user_id == ADMIN_ID


def get_player_lock(user_id):
    if user_id not in player_locks:
        player_locks[user_id] = asyncio.Lock()

    return player_locks[user_id]


# =========================
# СТАРТ И ПОМОЩЬ
# =========================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    register(user)

    player = get_player(user.id)

    await update.message.reply_text(
        f"Привет, {user.first_name}!\n\n"
        f"⭐ Твой баланс: {player['balance']}\n"
        f"🎯 Твоя ставка: {player['bet']}\n\n"
        "Добро пожаловать в Virtual Stars!",
        reply_markup=MENU
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "📖 Команды игрока:\n\n"
        "/start — регистрация\n"
        "/balance — баланс\n"
        "/roll — бросить кубик\n"
        "/bet 10 — изменить ставку\n"
        "/mybet — посмотреть ставку\n"
        "/history — история игр\n"
        "/top — рейтинг\n"
        "/rules — правила\n"
        "/help — помощь"
    )

    if is_admin(update.effective_user.id):
        text += (
            "\n\n👑 Команды администратора:\n\n"
            "/admin — админ-панель\n"
            "/stats — статистика\n"
            "/addstars @username AMOUNT — начислить звёзды"
        )

    await update.message.reply_text(text, reply_markup=MENU)


# =========================
# БАЛАНС И СТАВКА
# =========================

async def balance_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register(update.effective_user)
    player = get_player(update.effective_user.id)

    await update.message.reply_text(
        f"⭐ Твой баланс: {player['balance']} звёзд.\n"
        f"🎯 Твоя ставка: {player['bet']} звёзд.",
        reply_markup=MENU
    )


async def mybet_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register(update.effective_user)
    player = get_player(update.effective_user.id)

    await update.message.reply_text(
        f"🎯 Твоя текущая ставка: {player['bet']} звёзд.",
        reply_markup=MENU
    )


async def bet_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    register(user)

    if not context.args:
        await update.message.reply_text(
            "Укажи размер ставки.\nПример: /bet 10"
        )
        return

    try:
        new_bet = int(context.args[0])
    except ValueError:
        await update.message.reply_text(
            "❌ Ставка должна быть целым числом."
        )
        return

    if new_bet < 1 or new_bet > MAX_BET:
        await update.message.reply_text(
            f"Ставка должна быть от 1 до {MAX_BET}."
        )
        return

    player = get_player(user.id)

    if new_bet > player["balance"]:
        await update.message.reply_text(
            "❌ Ставка не может быть больше твоего баланса."
        )
        return

    with db() as con:
        con.execute("""
            UPDATE players
            SET bet = ?
            WHERE user_id = ?
        """, (new_bet, user.id))

    await update.message.reply_text(
        f"✅ Ставка изменена на {new_bet} звёзд."
    )


# =========================
# ИГРА
# =========================

async def roll(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    register(user)

    lock = get_player_lock(user.id)

    async with lock:
        now = time.monotonic()
        previous_roll = last_roll_at.get(user.id)

        if previous_roll is not None:
            remaining = ROLL_DELAY - (now - previous_roll)

            if remaining > 0:
                await update.message.reply_text(
                    f"⏳ Подожди ещё {remaining:.1f} сек. "
                    "перед следующей ставкой."
                )
                return

        player = get_player(user.id)
        bet = player["bet"]

        if player["balance"] < bet:
            await update.message.reply_text(
                "❌ Недостаточно звёзд для этой ставки.\n"
                "Уменьши ставку командой /bet или обратись к администратору."
            )
            return

        await update.message.reply_text("🎲 Бросаю кубик!")

        dice_message = await update.message.reply_dice(
            emoji=DiceEmoji.DICE
        )

        dice_value = dice_message.dice.value

        try:
            result, new_balance = save_roll(
                user.id,
                dice_value,
                bet
            )
        except ValueError:
            await update.message.reply_text(
                "❌ Не удалось провести игру. Проверь баланс."
            )
            return

        last_roll_at[user.id] = time.monotonic()

        if result == "win":
            await update.message.reply_text(
                f"🎉 ПОБЕДА!\n\n"
                f"🎲 Выпало: {dice_value}\n"
                f"🎯 Ставка: {bet} ⭐\n"
                f"💰 Чистый выигрыш: +{bet} ⭐\n"
                f"🏆 Выплата с учётом ставки: {bet * 2} ⭐\n\n"
                f"⭐ Новый баланс: {new_balance}",
                reply_markup=MENU
            )
        else:
            await update.message.reply_text(
                f"😔 ПОРАЖЕНИЕ!\n\n"
                f"🎲 Выпало: {dice_value}\n"
                f"🎯 Ставка: {bet} ⭐\n"
                f"📉 Потеря: -{bet} ⭐\n\n"
                f"⭐ Новый баланс: {new_balance}",
                reply_markup=MENU
            )


# =========================
# ИСТОРИЯ
# =========================

async def history(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register(update.effective_user)

    with db() as con:
        rows = con.execute("""
            SELECT dice, earned, balance_after,
                   bet, net_change, result
            FROM rolls
            WHERE user_id = ?
            ORDER BY id DESC
            LIMIT 10
        """, (user_id,)).fetchall()

    if not rows:
        await update.message.reply_text(
            "📜 Пока игр нет.",
            reply_markup=MENU
        )
        return

    lines = ["📜 Последние 10 игр:\n"]

    for row in rows:
        if row["result"] == "win":
            status = "Победа"
            change = f"+{row['net_change']}"
            bet_text = f"Ставка: {row['bet']} ⭐"
        elif row["result"] == "loss":
            status = "Поражение"
            change = str(row["net_change"])
            bet_text = f"Ставка: {row['bet']} ⭐"
        else:
            status = "Старая игра"
            change = f"+{row['earned']}"
            bet_text = "Старая система"

        lines.append(
            f"🎲 Выпало: {row['dice']} — {status}\n"
            f"{bet_text}\n"
            f"Изменение: {change} ⭐\n"
            f"Баланс: {row['balance_after']} ⭐\n"
        )

    await update.message.reply_text(
        "\n".join(lines),
        reply_markup=MENU
    )


# =========================
# РЕЙТИНГ И ПРАВИЛА
# =========================

async def leaderboard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    with db() as con:
        rows = con.execute("""
            SELECT username, user_id, balance
            FROM players
            ORDER BY balance DESC, user_id ASC
            LIMIT 10
        """).fetchall()

    if not rows:
        await update.message.reply_text(
            "Пока игроков нет.",
            reply_markup=MENU
        )
        return

    lines = ["🏆 Топ-10 игроков:\n"]

    for i, row in enumerate(rows, 1):
        name = row["username"] or f"Игрок {row['user_id']}"
        lines.append(f"{i}. {name} — ⭐ {row['balance']}")

    await update.message.reply_text(
        "\n".join(lines),
        reply_markup=MENU
    )


async def rules(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "❔ Правила Virtual Stars:\n\n"
        "• Каждый новый игрок получает 100 виртуальных ⭐.\n"
        "• Стандартная ставка — 10 ⭐.\n"
        "• Изменить ставку можно командой /bet.\n\n"
        "🎲 Результаты кубика:\n"
        "• 1, 3, 5 — проигрыш ставки.\n"
        "• 2, 4, 6 — выигрыш x2 с учётом ставки.\n\n"
        "• Нельзя поставить больше своего баланса.\n"
        "• Между бросками одного игрока — 2 секунды.\n\n"
        "Звёзды — виртуальные игровые баллы, "
        "они не имеют денежной стоимости.",
        reply_markup=MENU
    )


# =========================
# АДМИНИСТРАТОР
# =========================

async def admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Доступ запрещён.")
        return

    await update.message.reply_text(
        "👑 Админ-панель\n\n"
        "/stats — статистика\n"
        "/addstars @username AMOUNT — начислить звёзды"
    )


async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Доступ запрещён.")
        return

    with db() as con:
        players = con.execute(
            "SELECT COUNT(*) AS n FROM players"
        ).fetchone()["n"]

        rolls = con.execute(
            "SELECT COUNT(*) AS n FROM rolls"
        ).fetchone()["n"]

        wins = con.execute("""
            SELECT COUNT(*) AS n
            FROM rolls
            WHERE result = 'win'
        """).fetchone()["n"]

        losses = con.execute("""
            SELECT COUNT(*) AS n
            FROM rolls
            WHERE result = 'loss'
        """).fetchone()["n"]

        total_balance = con.execute(
            "SELECT COALESCE(SUM(balance), 0) AS n FROM players"
        ).fetchone()["n"]

    await update.message.reply_text(
        "📊 Статистика Virtual Stars:\n\n"
        f"👥 Игроков: {players}\n"
        f"🎲 Всего игр: {rolls}\n"
        f"🏆 Побед: {wins}\n"
        f"😔 Поражений: {losses}\n"
        f"⭐ Всего звёзд на балансах: {total_balance}"
    )


async def addstars(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Доступ запрещён.")
        return

    if len(context.args) != 2:
        await update.message.reply_text(
            "Формат:\n/addstars @username AMOUNT"
        )
        return

    username = context.args[0].lstrip("@").strip()

    try:
        amount = int(context.args[1])
    except ValueError:
        await update.message.reply_text(
            "Сумма должна быть целым числом."
        )
        return

    if not username:
        await update.message.reply_text("Укажи username игрока.")
        return

    if amount < 1 or amount > MAX_BET:
        await update.message.reply_text(
            f"Сумма должна быть от 1 до {MAX_BET}."
        )
        return

    with db() as con:
        player = con.execute("""
            SELECT user_id, username
            FROM players
            WHERE LOWER(username) = LOWER(?)
        """, (username,)).fetchone()

        if player is None:
            await update.message.reply_text(
                "❌ Игрок не найден. Сначала он должен нажать /start."
            )
            return

        con.execute("""
            UPDATE players
            SET balance = balance + ?
            WHERE user_id = ?
        """, (amount, player["user_id"]))

        new_balance = con.execute("""
            SELECT balance
            FROM players
            WHERE user_id = ?
        """, (player["user_id"],)).fetchone()["balance"]

    await update.message.reply_text(
        f"✅ Игроку {player['username']} начислено {amount} ⭐.\n"
        f"Новый баланс: {new_balance} ⭐"
    )


# =========================
# КНОПКИ МЕНЮ
# =========================

async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text

    routes = {
        "🎲 Бросить кубик": roll,
        "⭐ Баланс": balance_cmd,
        "🎯 Моя ставка": mybet_cmd,
        "📜 История": history,
        "🏆 Рейтинг": leaderboard,
        "❔ Правила": rules,
        "❓ Помощь": help_cmd,
    }

    handler = routes.get(text)

    if handler:
        await handler(update, context)
    else:
        await update.message.reply_text(
            "Выбери действие в меню или отправь /help.",
            reply_markup=MENU
        )


# =========================
# ЗАПУСК
# =========================

def main():
    if not TOKEN:
        raise SystemExit("Не задан BOT_TOKEN.")

    if ADMIN_ID == 0:
        raise SystemExit("Не задан ADMIN_ID.")

    init_db()

    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("balance", balance_cmd))
    app.add_handler(CommandHandler("roll", roll))
    app.add_handler(CommandHandler("bet", bet_cmd))
    app.add_handler(CommandHandler("mybet", mybet_cmd))
    app.add_handler(CommandHandler("history", history))
    app.add_handler(CommandHandler("top", leaderboard))
    app.add_handler(CommandHandler("rules", rules))

    app.add_handler(CommandHandler("admin", admin))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(CommandHandler("addstars", addstars))

    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            text_handler
        )
    )

    log.info("Virtual Stars запущен.")
    app.run_polling()


if __name__ == "__main__":
    main()

