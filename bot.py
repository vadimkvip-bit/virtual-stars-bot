
import logging
import os
import sqlite3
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

TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
DB_PATH = os.getenv("DB_PATH", "/tmp/stars_bot.sqlite3")
START_BALANCE = 100

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)
log = logging.getLogger(__name__)

MENU = ReplyKeyboardMarkup(
    [
        ["🎲 Бросить кубик", "⭐ Баланс"],
        ["📜 История", "🏆 Рейтинг"],
        ["❔ Правила"],
    ],
    resize_keyboard=True,
)


def db():
    folder = os.path.dirname(os.path.abspath(DB_PATH))
    os.makedirs(folder, exist_ok=True)

    con = sqlite3.connect(
        os.path.abspath(DB_PATH),
        timeout=15
    )
    con.row_factory = sqlite3.Row
    return con


def init_db():
        log.info("DB_PATH = %s", os.path.abspath(DB_PATH))
    log.info("Рабочая папка = %s", os.getcwd())
    with db() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS players (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                balance INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS rolls (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                dice INTEGER NOT NULL,
                earned INTEGER NOT NULL,
                balance_after INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
        """)


def register(user):
    with db() as con:
        con.execute(
            """
            INSERT OR IGNORE INTO players
            (user_id, username, balance, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                user.id,
                user.username or user.full_name,
                START_BALANCE,
                datetime.now(timezone.utc).isoformat(),
            )
        )
        con.execute(
            "UPDATE players SET username=? WHERE user_id=?",
            (user.username or user.full_name, user.id)
        )


def balance_of(user_id):
    with db() as con:
        row = con.execute(
            "SELECT balance FROM players WHERE user_id=?",
            (user_id,)
        ).fetchone()
        return row["balance"] if row else None


def save_roll(user_id, value):
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute(
            "SELECT balance FROM players WHERE user_id=?",
            (user_id,)
        ).fetchone()

        if row is None:
            raise ValueError("Игрок не зарегистрирован")

        earned = value
        new_balance = row["balance"] + earned

        con.execute(
            "UPDATE players SET balance=? WHERE user_id=?",
            (new_balance, user_id)
        )

        con.execute(
            """
            INSERT INTO rolls
            (user_id, dice, earned, balance_after, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                user_id,
                value,
                earned,
                new_balance,
                datetime.now(timezone.utc).isoformat(),
            )
        )

        con.commit()
        return new_balance


def is_admin(user_id):
    return ADMIN_ID != 0 and user_id == ADMIN_ID


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register(update.effective_user)

    await update.message.reply_text(
        f"Привет, {update.effective_user.first_name}! "
        f"Тебе начислено {START_BALANCE} виртуальных ⭐.\n"
        "Бросай кубик и получай очки за каждый результат.",
        reply_markup=MENU
    )


async def balance_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register(update.effective_user)

    await update.message.reply_text(
        f"Твой баланс: ⭐ {balance_of(update.effective_user.id)}",
        reply_markup=MENU
    )


async def roll(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register(update.effective_user)

    await update.message.reply_text("🎲 Бросаю кубик!")

    msg = await update.message.reply_dice(emoji=DiceEmoji.DICE)
    value = msg.dice.value
    new_balance = save_roll(update.effective_user.id, value)

    await update.message.reply_text(
        f"Выпало {value}! Начислено +{value} ⭐.\n"
        f"Твой баланс: ⭐ {new_balance}",
        reply_markup=MENU
    )


async def history(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register(update.effective_user)

    with db() as con:
        rows = con.execute(
            """
            SELECT dice, earned, balance_after
            FROM rolls
            WHERE user_id=?
            ORDER BY id DESC LIMIT 10
            """,
            (update.effective_user.id,)
        ).fetchall()

    if not rows:
        await update.message.reply_text(
            "Пока бросков нет.",
            reply_markup=MENU
        )
        return

    lines = ["📜 Последние броски:"]

    for r in rows:
        lines.append(
            f"🎲 {r['dice']} → +{r['earned']} ⭐ "
            f"| баланс: {r['balance_after']} ⭐"
        )

    await update.message.reply_text(
        "\n".join(lines),
        reply_markup=MENU
    )


async def leaderboard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    with db() as con:
        rows = con.execute(
            """
            SELECT username, balance
            FROM players
            ORDER BY balance DESC, user_id ASC
            LIMIT 10
            """
        ).fetchall()

    if not rows:
        await update.message.reply_text(
            "Пока игроков нет.",
            reply_markup=MENU
        )
        return

    lines = ["🏆 Топ-10 игроков:"]

    for i, r in enumerate(rows, 1):
        lines.append(f"{i}. {r['username']} — ⭐ {r['balance']}")

    await update.message.reply_text(
        "\n".join(lines),
        reply_markup=MENU
    )


async def rules(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "❔ Правила игры:\n"
        "• Каждый новый игрок получает 100 виртуальных ⭐ один раз.\n"
        "• Нажми «🎲 Бросить кубик».\n"
        "• За результат 1–6 начисляется столько же очков.\n"
        "• Ставок, проигрышей и денежных выплат нет.\n"
        "• Очки нельзя купить или обменять на деньги.",
        reply_markup=MENU
    )


async def admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Доступ запрещён.")
        return

    await update.message.reply_text(
        "👑 Админ-панель\n"
        "/stats — статистика\n"
        "/addstars @username AMOUNT — начислить очки"
    )


async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Доступ запрещён.")
        return

    with db() as con:
        players = con.execute(
            "SELECT COUNT(*) n FROM players"
        ).fetchone()["n"]

        rolls = con.execute(
            "SELECT COUNT(*) n FROM rolls"
        ).fetchone()["n"]

    await update.message.reply_text(
        f"📊 Игроков: {players}\n🎲 Бросков: {rolls}"
    )


async def addstars(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("⛔ Доступ запрещён.")
        return

    if len(context.args) != 2:
        await update.message.reply_text(
            "Формат: /addstars @username AMOUNT"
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

    if amount <= 0 or amount > 1_000_000:
        await update.message.reply_text(
            "Сумма должна быть от 1 до 1 000 000."
        )
        return

    with db() as con:
        player = con.execute(
            """
            SELECT user_id, username
            FROM players
            WHERE LOWER(username)=LOWER(?)
            """,
            (username,)
        ).fetchone()

        if player is None:
            await update.message.reply_text(
                "Игрок не найден. Сначала он должен нажать /start."
            )
            return

        con.execute(
            "UPDATE players SET balance=balance+? WHERE user_id=?",
            (amount, player["user_id"])
        )

        new_balance = con.execute(
            "SELECT balance FROM players WHERE user_id=?",
            (player["user_id"],)
        ).fetchone()["balance"]

    display_name = player["username"] or username

    await update.message.reply_text(
        f"✅ Игроку @{display_name} начислено {amount} ⭐.\n"
        f"Новый баланс: {new_balance} ⭐"
    )


async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text

    routes = {
        "🎲 Бросить кубик": roll,
        "⭐ Баланс": balance_cmd,
        "📜 История": history,
        "🏆 Рейтинг": leaderboard,
        "❔ Правила": rules,
    }

    handler = routes.get(text)

    if handler:
        await handler(update, context)
    else:
        await update.message.reply_text(
            "Выбери действие в меню или отправь /help.",
            reply_markup=MENU
        )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "/start — регистрация\n"
        "/balance — баланс\n"
        "/roll — бросить кубик\n"
        "/history — история\n"
        "/top — рейтинг\n"
        "/admin — админ-панель",
        reply_markup=MENU
    )


def main():
    if not TOKEN:
        raise SystemExit("Не задан BOT_TOKEN.")

    init_db()

    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("balance", balance_cmd))
    app.add_handler(CommandHandler("roll", roll))
    app.add_handler(CommandHandler("history", history))
    app.add_handler(CommandHandler("top", leaderboard))
    app.add_handler(CommandHandler("rules", rules))
    app.add_handler(CommandHandler("admin", admin))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(CommandHandler("addstars", addstars))
    app.add_handler(CommandHandler("help", help_cmd))

    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, text_handler)
    )

    log.info("Virtual Stars points bot is running")
    app.run_polling()


if __name__ == "__main__":
    main()
