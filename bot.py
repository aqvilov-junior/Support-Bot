import asyncio
from contextlib import contextmanager
from html import escape
import logging
import os
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

from aiogram import Bot, Dispatcher, F, Router
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

router = Router()
USER_ROLES: Dict[int, str] = {}
WAITING_FOR_SUPPORT: Dict[int, str] = {}
SUPPORT_TICKETS: Dict[str, int] = {}
ACTIVE_TICKETS: Dict[int, str] = {}
SUPPORT_CHAT_ID: Optional[int] = None
DATABASE_PATH = Path(__file__).with_name("support.sqlite3")


@contextmanager
def support_db_connection() -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(DATABASE_PATH)
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def initialize_support_store() -> Optional[int]:
    with support_db_connection() as connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.execute(
            "CREATE TABLE IF NOT EXISTS tickets ("
            "ticket_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, role TEXT NOT NULL, "
            "status TEXT NOT NULL, created_at TEXT NOT NULL)"
        )
        setting = connection.execute(
            "SELECT value FROM settings WHERE key = 'support_chat_id'"
        ).fetchone()
        open_tickets = connection.execute(
            "SELECT ticket_id, user_id FROM tickets WHERE status = 'open' ORDER BY created_at"
        ).fetchall()

    SUPPORT_TICKETS.clear()
    ACTIVE_TICKETS.clear()
    for ticket_id, user_id in open_tickets:
        SUPPORT_TICKETS[ticket_id] = user_id
        ACTIVE_TICKETS[user_id] = ticket_id
    return int(setting[0]) if setting else None


def save_support_chat_id(chat_id: int) -> None:
    with support_db_connection() as connection:
        connection.execute(
            "INSERT INTO settings (key, value) VALUES ('support_chat_id', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(chat_id),),
        )


def support_ticket_exists(ticket_id: str) -> bool:
    with support_db_connection() as connection:
        row = connection.execute(
            "SELECT 1 FROM tickets WHERE ticket_id = ?", (ticket_id,)
        ).fetchone()
    return row is not None


def save_ticket(ticket_id: str, user_id: int, role: str) -> None:
    with support_db_connection() as connection:
        connection.execute(
            "INSERT INTO tickets (ticket_id, user_id, role, status, created_at) "
            "VALUES (?, ?, ?, 'open', ?)",
            (ticket_id, user_id, role, datetime.now(timezone.utc).isoformat()),
        )


def delete_ticket(ticket_id: str) -> None:
    with support_db_connection() as connection:
        connection.execute("DELETE FROM tickets WHERE ticket_id = ?", (ticket_id,))


def get_ticket_user(ticket_id: str) -> Optional[int]:
    with support_db_connection() as connection:
        row = connection.execute(
            "SELECT user_id FROM tickets WHERE ticket_id = ? AND status = 'open'",
            (ticket_id,),
        ).fetchone()
    return int(row[0]) if row else None


def close_ticket(ticket_id: str) -> None:
    with support_db_connection() as connection:
        connection.execute(
            "UPDATE tickets SET status = 'closed' WHERE ticket_id = ?", (ticket_id,)
        )

ROLES = {
    "operator": "Оператор склада",
    "warehouse": "Кладовщик",
    "developer": "Разработчик / администратор 1С",
}

FAQ: Dict[str, List[dict]] = {
    "operator": [
        {
            "id": "find_stock",
            "title": "Найти товар и остатки",
            "answer": (
                "В десктопном приложении найдите товар по наименованию и откройте его "
                "остатки по адресам. Карта должна показывать актуальное содержимое ячеек."
            ),
            "keywords": ("найти товар", "остатки", "поиск товара", "карта склада", "где товар"),
        },
        {
            "id": "create_task",
            "title": "Создать задание",
            "answer": (
                "Создайте задание в десктопном приложении и укажите операцию, товар, "
                "количество и адреса. Оно должно появиться у кладовщика. В демонстрации "
                "проверьте последовательность: размещение 10 единиц в А-1-1, перемещение "
                "4 единиц в А-1-2, затем отбор 3 единиц."
            ),
            "keywords": ("создать задание", "новое задание", "задание оператор", "заказ"),
        },
        {
            "id": "task_missing",
            "title": "Задание не видно",
            "answer": (
                "Проверьте, что задание сохранено и мобильное приложение подключено к тому "
                "же общему набору данных, что и десктопное. Условия кейса требуют общий "
                "сервис или другой механизм доступа к единому состоянию склада."
            ),
            "keywords": ("не видно задание", "задание не появилось", "нет задания", "не пришло"),
        },
        {
            "id": "stock_mismatch",
            "title": "Не совпадают остатки",
            "answer": (
                "Сверьте журнал выполненных операций и фактические адреса. После каждой "
                "подтверждённой операции остатки на карте и в списке должны обновляться "
                "одинаково. Для контрольного сценария пары А-1-1 / А-1-2: 10 / 0, "
                "6 / 4 и 6 / 1."
            ),
            "keywords": ("не совпадают", "расхождение", "неверный остаток", "остаток не обновился"),
        },
    ],
    "warehouse": [
        {
            "id": "placement",
            "title": "Размещение товара",
            "answer": (
                "Откройте задание на размещение, проверьте товар и адрес ячейки, затем "
                "подтвердите фактически размещённое количество. В контрольном примере "
                "разместите 10 единиц в А-1-1."
            ),
            "keywords": ("разместить", "размещение", "приемка", "прием товара"),
        },
        {
            "id": "transfer",
            "title": "Перемещение между ячейками",
            "answer": (
                "Проверьте исходную и целевую ячейки, товар и фактическое количество. "
                "Подтвердите перемещение только после выполнения: остаток источника "
                "уменьшается, остаток назначения увеличивается. В примере переместите "
                "4 единицы из А-1-1 в А-1-2."
            ),
            "keywords": ("переместить", "перемещение", "перенос", "другая ячейка"),
        },
        {
            "id": "picking",
            "title": "Отбор и сканирование",
            "answer": (
                "Откройте задание на отбор и сканируйте штрихкод или QR-код товара. "
                "Сверьте найденную позицию с заданием и подтвердите адрес и фактическое "
                "количество. Если код не подходит, приложение должно показать ошибку; "
                "не подтверждайте отбор неверного товара."
            ),
            "keywords": ("отбор", "сканировать", "сканирование", "штрихкод", "qr", "код товара"),
        },
        {
            "id": "overpick",
            "title": "Не хватает остатка",
            "answer": (
                "Отбор сверх доступного остатка должен быть отклонён. Проверьте ячейку, "
                "фактическое количество и журнал операций; не подтверждайте количество, "
                "которого нет в ячейке."
            ),
            "keywords": ("сверх остатка", "не хватает", "нет товара", "недостаточно", "перебор"),
        },
        {
            "id": "repeat",
            "title": "Задание подтвердилось дважды",
            "answer": (
                "Повторное подтверждение завершённого задания не должно менять остатки. "
                "Не создавайте заменяющую операцию, пока не сверите журнал и фактический "
                "остаток ячейки."
            ),
            "keywords": ("повторно", "дважды", "повторное подтверждение", "задание завершено"),
        },
        {
            "id": "voice",
            "title": "Голосовой запрос остатков",
            "answer": (
                "Скажите: «Остатки в ячейке А-1-1». Мобильное приложение должно распознать "
                "и показать адрес, вывести товары и актуальные количества и озвучить ответ. "
                "Если адрес не распознан или отсутствует, приложение должно сообщить об этом."
            ),
            "keywords": ("голос", "голосовой запрос", "остатки в ячейке", "сказать", "не распознал"),
        },
    ],
    "developer": [
        {
            "id": "shared_data",
            "title": "Общие данные приложений",
            "answer": (
                "Десктопное и мобильное приложения должны работать с общим состоянием "
                "склада — через общий сервис или иной механизм. После операции остатки, "
                "карта и журнал должны отражать одни и те же данные. Корпоративная "
                "интеграция для демонстрации не требуется."
            ),
            "keywords": ("общие данные", "обмен данными", "синхронизация", "десктоп", "мобильное"),
        },
        {
            "id": "validation",
            "title": "Проверки операций",
            "answer": (
                "Обязательные проверки: неподходящий или неизвестный код товара вызывает "
                "ошибку; отбор сверх остатка отклоняется; повторное подтверждение не "
                "меняет остатки. В журнале нужны тип операции, адреса, количество и время."
            ),
            "keywords": ("валидация", "проверка", "ошибка", "журнал", "повтор", "сверх"),
        },
        {
            "id": "offline",
            "title": "Работа без корпоративной сети",
            "answer": (
                "По условиям кейса демонстрация должна работать без корпоративной "
                "инфраструктуры: загрузка тестового склада, операции, сканирование, карта, "
                "голосовой запрос и журнал. Внешние средства распознавания допустимы, "
                "но их требования к интернету и ключам нужно описать."
            ),
            "keywords": ("без интернета", "офлайн", "корпоративная сеть", "без инфраструктуры"),
        },
        {
            "id": "requirements",
            "title": "Что обязательно для MVP",
            "answer": (
                "MVP включает десктопное приложение оператора, мобильное приложение "
                "кладовщика, размещение/перемещение/отбор, сканирование штрихкода или QR, "
                "интерактивную карту, голосовой запрос с озвучиванием и журнал операций. "
                "Конкретный стек, схема БД и способ обмена условиями не предписаны."
            ),
            "keywords": ("требования", "обязательно", "mvp", "стек", "архитектура"),
        },
    ],
}


def find_faq(role: str, text: str) -> Optional[dict]:
    normalized = text.casefold().replace("ё", "е")
    for item in FAQ.get(role, []):
        if any(keyword.casefold().replace("ё", "е") in normalized for keyword in item["keywords"]):
            return item
    return None


def role_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=name, callback_data=f"role:{key}")]
            for key, name in ROLES.items()
        ]
    )


def topics_keyboard(role: str) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(text=item["title"], callback_data=f"faq:{role}:{item['id']}")
        for item in FAQ[role]
    ]
    rows = [buttons[index:index + 2] for index in range(0, len(buttons), 2)]
    rows.extend(
        [
            [InlineKeyboardButton(text="📩 Написать оператору", callback_data="support")],
            [
                InlineKeyboardButton(text="📚 Сменить раздел", callback_data="roles"),
                InlineKeyboardButton(text="🏠 В начало", callback_data="home"),
            ],
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def roles_prompt() -> Tuple[str, InlineKeyboardMarkup]:
    return "Выберите свою роль — покажу подходящие инструкции и частые проблемы:", role_keyboard()


def message_content(message: Message) -> Optional[str]:
    content = message.text or message.caption or ""
    if message.photo:
        content = f"{content}\nФотография прикреплена.".strip()
    elif any(
        (
            message.document,
            message.video,
            message.animation,
            message.audio,
            message.voice,
            message.video_note,
            message.sticker,
        )
    ):
        content = f"{content}\nВложение прикреплено.".strip()
    return content or None


def ticket_confirmation(ticket_id: str, content: str) -> str:
    return (
        f"Ваше сообщение получило номер {ticket_id}:\n\n"
        f"<pre>{escape(content)}</pre>\n\n"
        "Я передал его коллегам, ждите ответа. Вы можете его дополнить, "
        "написав ещё одно сообщение.\n"
        "Чтобы выбрать другую категорию вопроса, отправьте /start"
    )


async def relay_to_support(
    message: Message,
    bot: Bot,
    ticket_id: str,
    role: str,
    is_follow_up: bool,
) -> None:
    if SUPPORT_CHAT_ID is None:
        raise RuntimeError("SUPPORT_CHAT_ID is not configured")

    label = "Дополнение к обращению" if is_follow_up else "Новое обращение"
    content = message_content(message) or "Вложение"
    reply_instruction = (
        f"\nОтвет: /reply {ticket_id} <текст ответа>" if not is_follow_up else ""
    )
    await bot.send_message(
        SUPPORT_CHAT_ID,
        f"{label} {ticket_id}\n"
        f"Роль: {ROLES.get(role, role)}\n\n"
        f"{content}{reply_instruction}",
    )
    if any(
        (
            message.photo,
            message.document,
            message.video,
            message.animation,
            message.audio,
            message.voice,
            message.video_note,
            message.sticker,
        )
    ):
        await bot.copy_message(
            chat_id=SUPPORT_CHAT_ID,
            from_chat_id=message.chat.id,
            message_id=message.message_id,
        )


async def create_ticket(message: Message, bot: Bot, role: str, content: str) -> None:
    if SUPPORT_CHAT_ID is None:
        await message.answer(
            "Группа поддержки ещё не подключена. Добавьте бота в группу и выполните там /bind_support."
        )
        return
    if message.from_user is None:
        return

    ticket_id = str(secrets.randbelow(90000) + 10000)
    while ticket_id in SUPPORT_TICKETS or support_ticket_exists(ticket_id):
        ticket_id = str(secrets.randbelow(90000) + 10000)
    user_id = message.from_user.id
    save_ticket(ticket_id, user_id, role)
    SUPPORT_TICKETS[ticket_id] = user_id
    ACTIVE_TICKETS[user_id] = ticket_id
    WAITING_FOR_SUPPORT.pop(user_id, None)
    try:
        await relay_to_support(message, bot, ticket_id, role, is_follow_up=False)
    except TelegramAPIError:
        logging.exception("Не удалось передать обращение %s в чат поддержки", ticket_id)
        delete_ticket(ticket_id)
        SUPPORT_TICKETS.pop(ticket_id, None)
        ACTIVE_TICKETS.pop(user_id, None)
        await message.answer("Не удалось отправить обращение. Попробуйте ещё раз позже.")
        return
    await message.answer(ticket_confirmation(ticket_id, content), parse_mode=ParseMode.HTML)


@router.message(CommandStart())
async def start(message: Message) -> None:
    if message.from_user:
        WAITING_FOR_SUPPORT.pop(message.from_user.id, None)
    text, keyboard = roles_prompt()
    await message.answer(f"Здравствуйте! Я бот поддержки WMS.\n\n{text}", reply_markup=keyboard)


@router.message(Command("help"))
async def help_command(message: Message) -> None:
    text, keyboard = roles_prompt()
    await message.answer(text, reply_markup=keyboard)


@router.message(Command("cancel"))
async def cancel(message: Message) -> None:
    if message.from_user:
        WAITING_FOR_SUPPORT.pop(message.from_user.id, None)
    await message.answer("Действие отменено. Вы можете выбрать тему или задать вопрос.")


@router.callback_query(F.data == "roles")
async def choose_role(callback: CallbackQuery) -> None:
    text, keyboard = roles_prompt()
    await callback.answer()
    if callback.message:
        await callback.message.answer(text, reply_markup=keyboard)


@router.callback_query(F.data == "home")
async def home(callback: CallbackQuery) -> None:
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            "Выберите частую тему или напишите вопрос своими словами.",
            reply_markup=topics_keyboard(USER_ROLES[callback.from_user.id])
            if callback.from_user.id in USER_ROLES
            else role_keyboard(),
        )


@router.callback_query(F.data.startswith("role:"))
async def select_role(callback: CallbackQuery) -> None:
    role = callback.data.split(":", 1)[1] if callback.data else ""
    if role not in ROLES:
        await callback.answer("Не удалось определить роль.", show_alert=True)
        return
    USER_ROLES[callback.from_user.id] = role
    WAITING_FOR_SUPPORT.pop(callback.from_user.id, None)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            f"Раздел: {ROLES[role]}. Выберите частую тему или задайте вопрос своими словами:",
            reply_markup=topics_keyboard(role),
        )


@router.callback_query(F.data.startswith("faq:"))
async def show_faq(callback: CallbackQuery) -> None:
    parts = callback.data.split(":", 2) if callback.data else []
    if len(parts) != 3 or USER_ROLES.get(callback.from_user.id) != parts[1]:
        await callback.answer("Сначала выберите свою роль.", show_alert=True)
        return
    item = next((entry for entry in FAQ[parts[1]] if entry["id"] == parts[2]), None)
    if item is None:
        await callback.answer("Тема не найдена.", show_alert=True)
        return
    await callback.answer()
    if callback.message:
        await callback.message.answer(item["answer"], reply_markup=topics_keyboard(parts[1]))


@router.callback_query(F.data == "support")
async def ask_support(callback: CallbackQuery) -> None:
    await callback.answer()
    if callback.message is None:
        return
    WAITING_FOR_SUPPORT[callback.from_user.id] = USER_ROLES.get(callback.from_user.id, "не выбрана")
    await callback.message.answer(
        "Введите свой вопрос. На него ответит не бот, а живой человек, поэтому "
        "постарайтесь сформулировать вопрос наиболее полно, это поможет нам ответить быстрее. "
        "Для отмены отправьте /cancel."
    )


@router.message(Command("bind_support"))
async def bind_support(message: Message, bot: Bot) -> None:
    global SUPPORT_CHAT_ID
    if message.chat.type not in {"group", "supergroup"}:
        await message.answer("Выполните /bind_support в группе, где сотрудники будут отвечать.")
        return
    if message.from_user is None:
        return

    try:
        member = await bot.get_chat_member(message.chat.id, message.from_user.id)
    except TelegramAPIError:
        logging.exception("Не удалось проверить администратора чата поддержки")
        await message.answer(
            "Не удалось проверить права. Добавьте бота администратором группы и повторите команду."
        )
        return
    if member.status not in {"creator", "administrator"}:
        await message.answer("Подключить группу может только её администратор.")
        return
    if SUPPORT_CHAT_ID is not None and SUPPORT_CHAT_ID != message.chat.id:
        await message.answer("Чат поддержки уже настроен в другой группе.")
        return

    SUPPORT_CHAT_ID = message.chat.id
    save_support_chat_id(SUPPORT_CHAT_ID)
    await message.answer(
        "Группа подключена. Новые обращения будут появляться здесь. "
        "Ответьте командой /reply <номер> <текст ответа>."
    )


@router.message(Command("reply"))
async def reply_to_ticket(message: Message, bot: Bot) -> None:
    if SUPPORT_CHAT_ID is None or message.chat.id != SUPPORT_CHAT_ID:
        await message.answer("Эта команда доступна только в чате поддержки.")
        return
    _, _, args = (message.text or "").partition(" ")
    ticket_id, separator, answer = args.strip().partition(" ")
    user_id = get_ticket_user(ticket_id)
    if not separator or not answer.strip() or user_id is None:
        await message.answer("Формат: /reply <номер_обращения> <ответ>")
        return
    await bot.send_message(user_id, f"Ответ оператора по обращению {ticket_id}:\n\n{answer.strip()}")
    await message.answer(f"Ответ по обращению {ticket_id} отправлен.")
    close_ticket(ticket_id)
    SUPPORT_TICKETS.pop(ticket_id, None)
    if ACTIVE_TICKETS.get(user_id) == ticket_id:
        ACTIVE_TICKETS.pop(user_id, None)


@router.message()
async def handle_text(message: Message, bot: Bot) -> None:
    if message.from_user is None:
        return
    user_id = message.from_user.id
    content = message_content(message)
    if content is None:
        return
    role = USER_ROLES.get(user_id)

    active_ticket = ACTIVE_TICKETS.get(user_id)
    if active_ticket:
        ticket_role = role or WAITING_FOR_SUPPORT.get(user_id, "не выбрана")
        try:
            await relay_to_support(message, bot, active_ticket, ticket_role, is_follow_up=True)
        except TelegramAPIError:
            logging.exception("Не удалось передать дополнение к обращению %s", active_ticket)
            await message.answer("Не удалось отправить дополнение. Попробуйте ещё раз позже.")
            return
        await message.answer(
            f"Дополнение к обращению {active_ticket} добавлено. "
            "Можете отправить ещё одно сообщение или /start, чтобы выбрать другую категорию."
        )
        return

    if user_id in WAITING_FOR_SUPPORT:
        await create_ticket(
            message,
            bot,
            WAITING_FOR_SUPPORT[user_id],
            content,
        )
        return
    if role is None:
        text, keyboard = roles_prompt()
        await message.answer(f"Сначала выберите роль.\n\n{text}", reply_markup=keyboard)
        return
    item = find_faq(role, message.text or "") if not message.photo else None
    if item:
        await message.answer(item["answer"], reply_markup=topics_keyboard(role))
        return
    await create_ticket(message, bot, role, content)


async def main() -> None:
    global SUPPORT_CHAT_ID
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise RuntimeError("Не задан BOT_TOKEN. Скопируйте .env.example в .env и укажите новый токен.")
    stored_support_chat_id = initialize_support_store()
    support_chat_id = os.getenv("SUPPORT_CHAT_ID", "").strip()
    if support_chat_id:
        try:
            SUPPORT_CHAT_ID = int(support_chat_id)
        except ValueError as exc:
            raise RuntimeError("SUPPORT_CHAT_ID должен быть числовым ID Telegram-чата.") from exc
    else:
        SUPPORT_CHAT_ID = stored_support_chat_id

    bot = Bot(token=token)
    dispatcher = Dispatcher()
    dispatcher.include_router(router)
    await dispatcher.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
