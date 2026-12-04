import logging
import os
import sqlite3
import time

from telegram import Update
from telegram.error import BadRequest, TelegramError
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from datetime import datetime, timedelta, timezone

BOT_TOKEN = "9095075904:AAE-SnDLoSWeL5BoN8RmacLIYd430zdio5g"
CHAT_ID = int(os.environ.get("CHAT_ID", "-1002955101258"))
THREAD_ID = int(os.environ.get("THREAD_ID", "79336"))
MSK = timezone(timedelta(hours=3))
RESET_HOUR = 8
RESET_MINUTE = 0
CHECK_INTERVAL = 60


KEEP_USER_IDS = {
    int(x) for x in os.environ.get("KEEP_USER_IDS", "466635721, 65175818, 5156966761, 422266619, 1394644302").split(",") if x.strip()
}

DB_PATH = os.environ.get("DB_PATH", "messages.db")

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO
)
log = logging.getLogger("cleaner")
logging.getLogger("httpx").setLevel(logging.WARNING)


def db_init() -> None:
    with sqlite3.connect(DB_PATH) as con:
        con.execute(
            """CREATE TABLE IF NOT EXISTS messages (
                chat_id    INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                PRIMARY KEY (chat_id, message_id)
            )"""
        )
        con.execute("CREATE INDEX IF NOT EXISTS idx_created ON messages(created_at)")


def db_add(chat_id: int, message_id: int, ts: int) -> None:
    with sqlite3.connect(DB_PATH) as con:
        con.execute(
            "INSERT OR IGNORE INTO messages VALUES (?, ?, ?)",
            (chat_id, message_id, ts),
        )


def last_reset_ts() -> int:
    """Время последнего 06:00 по Москве (в секундах)."""
    now = datetime.now(MSK)
    reset = now.replace(
        hour=RESET_HOUR, minute=RESET_MINUTE, second=0, microsecond=0
    )
    if now < reset:
        reset -= timedelta(days=1)
    return int(reset.timestamp())


def db_expired(limit: int = 100):
    cutoff = last_reset_ts()
    with sqlite3.connect(DB_PATH) as con:
        return con.execute(
            "SELECT chat_id, message_id FROM messages "
            "WHERE created_at <= ? ORDER BY created_at LIMIT ?",
            (cutoff, limit),
        ).fetchall()


def db_remove(chat_id: int, message_id: int) -> None:
    with sqlite3.connect(DB_PATH) as con:
        con.execute(
            "DELETE FROM messages WHERE chat_id = ? AND message_id = ?",
            (chat_id, message_id),
        )


async def track(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Фото запоминаем на 24 часа, всё остальное удаляем сразу."""
    msg = update.message  # правки сообщений игнорируем
    if msg is None or msg.chat_id != CHAT_ID:
        return
    if msg.message_thread_id != THREAD_ID:
        return
    if msg.from_user and msg.from_user.id in KEEP_USER_IDS:
        return

    # скрин может прийти как фото или как файл-картинка
    is_image = bool(msg.photo) or (
        msg.document is not None
        and (msg.document.mime_type or "").startswith("image/")
    )

    if is_image:
        db_add(msg.chat_id, msg.message_id, int(msg.date.timestamp()))
    else:
        try:
            await msg.delete()
            log.info("Удалено сообщение без фото %s", msg.message_id)
        except TelegramError as e:
            log.warning("Не удалось удалить %s: %s", msg.message_id, e)


async def cleanup(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Раз в минуту удаляем всё, что старше TTL."""
    while True:
        rows = db_expired()
        if not rows:
            return
        for chat_id, message_id in rows:
            try:
                await context.bot.delete_message(chat_id, message_id)
                log.info("Удалено сообщение %s", message_id)
                db_remove(chat_id, message_id)
            except BadRequest as e:
                # уже удалено, слишком старое (>48ч) или нет прав — повторять бессмысленно
                log.warning("Не удалось удалить %s: %s", message_id, e)
                db_remove(chat_id, message_id)
            except TelegramError as e:
                # сетевая ошибка и т.п. — попробуем в следующий раз
                log.error("Ошибка Telegram: %s", e)
                return


async def ids(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Вспомогательная команда: показывает id чата, темы и твой id."""
    msg = update.effective_message
    await msg.reply_text(
        f"CHAT_ID: {msg.chat_id}\n"
        f"THREAD_ID: {msg.message_thread_id}\n"
        f"Твой user id: {msg.from_user.id}"
    )


def main() -> None:
    db_init()
    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("ids", ids))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, track))
    app.job_queue.run_repeating(cleanup, interval=CHECK_INTERVAL, first=10)

    log.info("Бот запущен")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
