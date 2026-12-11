"""
Telegram-бот для выдачи ключей подписки на Rostiks Demo.

Оплату бот не принимает сам — ты получаешь её вне бота (переводом,
лично, не важно). Когда видишь, что оплата пришла, пишешь боту:

    /genkey 30 @username

— и бот сам генерирует уникальный ключ, кладёт его в ту же базу Firestore,
которой пользуется Android-приложение, и сразу пишет покупателю в Telegram
сам ключ и короткую инструкцию, что с ним делать.

ВАЖНО (ограничение самого Telegram, не наше): бот не может написать первым
человеку, который ни разу не писал боту. Поэтому покупатель должен один раз
отправить боту /start — после этого бот запоминает его username и chat_id
и дальше может слать ему ключи по команде.

Если /genkey вызвать без username — ключ просто придёт тебе в чат, как
раньше, и ты перешлёшь его сам.

Команды (доступны только тем Telegram ID, что перечислены в ADMIN_IDS):
  /genkey <дни> [@username]  — создать ключ; с username — сразу отправить покупателю
  /revoke <ключ>             — удалить ещё не использованный ключ (если выдал по ошибке)
  /info <ключ>                — посмотреть статус ключа
  /stats                       — сколько ключей всего/использовано/свободно

Запуск:
  pip install -r requirements.txt
  export BOT_TOKEN=...              # токен от @BotFather
  export ADMIN_IDS=123456789,987654 # твой Telegram user id (через запятую, можно несколько)
  export FIREBASE_SERVICE_ACCOUNT=./serviceAccountKey.json
  python bot.py
"""

import logging
import os
import random
import string
from datetime import datetime

import firebase_admin
from firebase_admin import credentials, firestore
from telegram import Update
from telegram.constants import ParseMode
from telegram.error import Forbidden, BadRequest
from telegram.ext import Application, CommandHandler, ContextTypes

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("rostiks-key-bot")

BOT_TOKEN = os.environ["BOT_TOKEN"]
ADMIN_IDS = {int(x) for x in os.environ.get("ADMIN_IDS", "").split(",") if x.strip()}
SERVICE_ACCOUNT_PATH = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "serviceAccountKey.json")

cred = credentials.Certificate(SERVICE_ACCOUNT_PATH)
firebase_admin.initialize_app(cred)
db = firestore.client()

KEY_ALPHABET = string.ascii_uppercase + string.digits
KEY_LENGTH = 12

BUYER_INSTRUCTIONS = (
    "Твой ключ подписки на Rostic maza:\n\n"
    "`{key}`\n\n"
    "Срок: {days} дн.\n\n"
    "Как активировать:\n"
    "1. Открой приложение Rostik maza.\n"
    "2. На экране входа введи любой свободный ник и придумай пароль.\n"
    "3. В поле «Ключ подписки» вставь ключ выше.\n"
    "4. Нажми «Зарегистрироваться по ключу».\n\n"
    "Ключ одноразовый — используешь его только один раз, при первой регистрации."
)


def generate_key() -> str:
    return "-".join(
        "".join(random.choices(KEY_ALPHABET, k=4)) for _ in range(KEY_LENGTH // 4)
    )


def is_admin(update: Update) -> bool:
    return update.effective_user is not None and update.effective_user.id in ADMIN_IDS


async def deny(update: Update):
    await update.message.reply_text("Эта команда только для админа.")


def save_bot_user(update: Update):
    """Запоминаем username -> chat_id каждого, кто написал боту /start,
    чтобы потом можно было прислать ему ключ по команде."""
    user = update.effective_user
    if user is None or not user.username:
        return
    db.collection("bot_users").document(user.username.lower()).set({
        "chatId": update.effective_chat.id,
        "username": user.username,
        "lastSeen": datetime.utcnow().isoformat(),
    })


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    save_bot_user(update)
    if is_admin(update):
        await update.message.reply_text(
            "Привет, админ.\n"
            "/genkey <дни> [@username] — выдать ключ (с username — отправится покупателю сразу)\n"
            "/revoke <ключ> — отозвать неиспользованный ключ\n"
            "/info <ключ> — статус ключа\n"
            "/stats — статистика"
        )
    else:
        await update.message.reply_text(
            "Привет! Теперь можно выдать тебе ключ доступа к Rostik maza — "
            "просто дождись, пока администратор пришлёт его сюда."
        )


async def genkey(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await deny(update)
        return
    if not context.args:
        await update.message.reply_text(
            "Использование: /genkey <дни> [@username]\n"
            "Например: /genkey 30  или  /genkey 30 @nikita"
        )
        return

    try:
        days = int(context.args[0])
        if days <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("Число дней должно быть положительным целым числом.")
        return

    target_username = None
    if len(context.args) > 1:
        target_username = context.args[1].lstrip("@").lower()

    chat_id = None
    if target_username:
        bot_user = db.collection("bot_users").document(target_username).get()
        if not bot_user.exists:
            await update.message.reply_text(
                f"@{target_username} ещё не писал(а) этому боту /start, "
                f"я не могу написать первым. Попроси его(её) сначала открыть "
                f"бота и отправить /start, потом повтори команду."
            )
            return
        chat_id = bot_user.to_dict().get("chatId")

    key = None
    for _ in range(5):
        candidate = generate_key()
        doc_ref = db.collection("keys").document(candidate)
        if not doc_ref.get().exists:
            doc_ref.set({
                "days": days,
                "used": False,
                "createdAt": datetime.utcnow().isoformat(),
                "createdByTelegramId": update.effective_user.id,
                "targetUsername": target_username,
            })
            key = candidate
            break
    if key is None:
        await update.message.reply_text("Не получилось сгенерировать уникальный ключ, попробуй ещё раз.")
        return

    log.info("issued key %s for %s days by admin %s (target=%s)",
              key, days, update.effective_user.id, target_username)

    if chat_id is None:
        # Без username — как раньше, ключ приходит только админу.
        await update.message.reply_text(
            f"Готово. Ключ на {days} дн.:\n`{key}`\n\nПерешли его покупателю.",
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    try:
        await context.bot.send_message(
            chat_id=chat_id,
            text=BUYER_INSTRUCTIONS.format(key=key, days=days),
            parse_mode=ParseMode.MARKDOWN,
        )
    except (Forbidden, BadRequest) as e:
        # Человек мог заблокировать бота после /start — ключ всё равно создан,
        # просто сообщаем админу, что доставить не получилось.
        await update.message.reply_text(
            f"Ключ создан (`{key}`), но отправить @{target_username} не удалось: {e}. "
            f"Перешли ключ вручную.",
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    await update.message.reply_text(f"Ключ на {days} дн. отправлен @{target_username}.")


async def revoke(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await deny(update)
        return
    if not context.args:
        await update.message.reply_text("Использование: /revoke <ключ>")
        return
    key = context.args[0].strip().upper()
    doc_ref = db.collection("keys").document(key)
    snap = doc_ref.get()
    if not snap.exists:
        await update.message.reply_text("Такого ключа нет.")
        return
    if snap.to_dict().get("used"):
        await update.message.reply_text("Ключ уже использован, отозвать нельзя (он привязан к аккаунту).")
        return
    doc_ref.delete()
    await update.message.reply_text(f"Ключ {key} отозван.")


async def info(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await deny(update)
        return
    if not context.args:
        await update.message.reply_text("Использование: /info <ключ>")
        return
    key = context.args[0].strip().upper()
    snap = db.collection("keys").document(key).get()
    if not snap.exists:
        await update.message.reply_text("Такого ключа нет.")
        return
    d = snap.to_dict()
    used = d.get("used")
    lines = [f"Ключ: {key}", f"Дней: {d.get('days')}", f"Использован: {'да' if used else 'нет'}"]
    if d.get("targetUsername"):
        lines.append(f"Выдан для: @{d.get('targetUsername')}")
    if used:
        lines.append(f"Ник: {d.get('usedNick', '—')}")
        lines.append(f"uid: {d.get('usedBy', '—')}")
    await update.message.reply_text("\n".join(lines))


async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        await deny(update)
        return
    docs = list(db.collection("keys").stream())
    total = len(docs)
    used = sum(1 for d in docs if d.to_dict().get("used"))
    await update.message.reply_text(
        f"Всего ключей: {total}\nИспользовано: {used}\nСвободно: {total - used}"
    )


def main():
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("genkey", genkey))
    app.add_handler(CommandHandler("revoke", revoke))
    app.add_handler(CommandHandler("info", info))
    app.add_handler(CommandHandler("stats", stats))
    log.info("bot started")
    app.run_polling()


if __name__ == "__main__":
    main()