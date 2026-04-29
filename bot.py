import asyncio
import logging
import os
from dataclasses import dataclass
from typing import Iterable

import aiosqlite
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from dotenv import load_dotenv


load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
DB_PATH = os.getenv("DB_PATH", "music_bot.db").strip()
MAX_SEARCH_RESULTS = 10
ADMIN_IDS = {
    int(user_id.strip())
    for user_id in os.getenv("ADMIN_IDS", "").split(",")
    if user_id.strip().isdigit()
}

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is empty. Create .env from .env.example and add your bot token.")


router = Router()


@dataclass
class Category:
    id: int
    name: str


@dataclass
class Track:
    id: int
    title: str
    artist: str
    category_id: int
    category_name: str
    file_id: str


def is_admin(user_id: int | None) -> bool:
    return user_id in ADMIN_IDS


async def init_db() -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE COLLATE NOCASE
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS tracks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                artist TEXT NOT NULL,
                file_id TEXT NOT NULL UNIQUE,
                category_id INTEGER NOT NULL,
                added_by INTEGER,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (category_id) REFERENCES categories(id)
            )
            """
        )
        await db.commit()


async def get_or_create_category(name: str) -> int:
    name = (name or "Без категории").strip() or "Без категории"
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT OR IGNORE INTO categories(name) VALUES (?)", (name,))
        await db.commit()
        cursor = await db.execute("SELECT id FROM categories WHERE name = ?", (name,))
        row = await cursor.fetchone()
        if row is None:
            raise RuntimeError("Could not create or fetch category")
        return int(row[0])


async def add_track(title: str, artist: str, category_name: str, file_id: str, added_by: int) -> None:
    category_id = await get_or_create_category(category_name)
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT OR REPLACE INTO tracks(title, artist, file_id, category_id, added_by)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                title.strip() or "Без названия",
                artist.strip() or "Неизвестный исполнитель",
                file_id,
                category_id,
                added_by,
            ),
        )
        await db.commit()


async def list_categories() -> list[Category]:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            """
            SELECT c.id, c.name
            FROM categories c
            JOIN tracks t ON t.category_id = c.id
            GROUP BY c.id, c.name
            ORDER BY c.name
            """
        )
        rows = await cursor.fetchall()
    return [Category(id=int(row[0]), name=str(row[1])) for row in rows]


async def list_tracks(category_id: int | None = None) -> list[Track]:
    query = """
        SELECT t.id, t.title, t.artist, t.category_id, c.name, t.file_id
        FROM tracks t
        JOIN categories c ON c.id = t.category_id
    """
    params: tuple = ()

    if category_id is not None:
        query += " WHERE t.category_id = ?"
        params = (category_id,)

    query += " ORDER BY c.name, t.artist, t.title"

    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(query, params)
        rows = await cursor.fetchall()

    return [
        Track(
            id=int(row[0]),
            title=str(row[1]),
            artist=str(row[2]),
            category_id=int(row[3]),
            category_name=str(row[4]),
            file_id=str(row[5]),
        )
        for row in rows
    ]


async def get_track(track_id: int) -> Track | None:
    tracks = await list_tracks()
    for track in tracks:
        if track.id == track_id:
            return track
    return None


async def search_tracks(query_text: str, limit: int = MAX_SEARCH_RESULTS) -> list[Track]:
    query_text = " ".join((query_text or "").strip().split())
    if not query_text:
        return []

    words = [word.casefold() for word in query_text.split()]
    found_tracks: list[Track] = []

    for track in await list_tracks():
        searchable_text = f"{track.title} {track.artist}".casefold()
        if all(word in searchable_text for word in words):
            found_tracks.append(track)
            if len(found_tracks) >= limit:
                break

    return found_tracks




async def delete_track(track_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("DELETE FROM tracks WHERE id = ?", (track_id,))
        await db.commit()
        return cursor.rowcount > 0


def chunked(items: list, size: int) -> Iterable[list]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


def categories_keyboard(categories: list[Category]) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(text=f"🎧 {category.name}", callback_data=f"cat:{category.id}")
        for category in categories
    ]
    rows = list(chunked(buttons, 2))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def tracks_keyboard(tracks: list[Track], *, show_back_button: bool = True) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=f"▶️ {track.artist} — {track.title}", callback_data=f"track:{track.id}")]
        for track in tracks
    ]
    if show_back_button:
        rows.append([InlineKeyboardButton(text="⬅️ К категориям", callback_data="back:categories")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

async def send_catalog(message_or_callback: Message | CallbackQuery) -> None:
    categories = await list_categories()
    text = "Выберите категорию музыки:" if categories else (
        "Каталог пока пуст.\n\n"
        "Админ может добавить трек, отправив аудио с подписью:\n"
        "`Название | Исполнитель | Категория`"
    )

    if isinstance(message_or_callback, CallbackQuery):
        if categories:
            await message_or_callback.message.edit_text(text, reply_markup=categories_keyboard(categories))
        else:
            await message_or_callback.message.edit_text(text, parse_mode="Markdown")
        await message_or_callback.answer()
    else:
        if categories:
            await message_or_callback.answer(text, reply_markup=categories_keyboard(categories))
        else:
            await message_or_callback.answer(text, parse_mode="Markdown")


@router.message(CommandStart())
async def start(message: Message) -> None:
    await message.answer(
        "Привет! Я музыкальный бот.\n"
        "Выберите трек в каталоге или просто напишите название трека/исполнителя, "
        "и я найду музыку в каталоге."
    )
    await send_catalog(message)


@router.message(Command("catalog"))
async def catalog(message: Message) -> None:
    await send_catalog(message)


@router.callback_query(F.data == "back:categories")
async def back_to_categories(callback: CallbackQuery) -> None:
    await send_catalog(callback)


@router.callback_query(F.data.startswith("cat:"))
async def choose_category(callback: CallbackQuery) -> None:
    category_id = int(callback.data.split(":", 1)[1])
    tracks = await list_tracks(category_id)

    if not tracks:
        await callback.answer("В этой категории пока нет треков.", show_alert=True)
        return

    category_name = tracks[0].category_name
    await callback.message.edit_text(
        f"Категория: {category_name}\nВыберите трек:",
        reply_markup=tracks_keyboard(tracks),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("track:"))
async def play_track(callback: CallbackQuery, bot: Bot) -> None:
    track_id = int(callback.data.split(":", 1)[1])
    track = await get_track(track_id)

    if track is None:
        await callback.answer("Трек не найден.", show_alert=True)
        return

    await bot.send_audio(
        chat_id=callback.message.chat.id,
        audio=track.file_id,
        title=track.title,
        performer=track.artist,
        caption=f"🎵 {track.artist} — {track.title}",
    )
    await callback.answer("Включаю 🎶")


@router.message(Command("admin"))
async def admin_help(message: Message) -> None:
    if not is_admin(message.from_user.id):
        await message.answer("Эта команда доступна только админам.")
        return

    await message.answer(
        "Админ-панель:\n\n"
        "1. Отправьте аудио в этот чат.\n"
        "2. В подписи укажите: `Название | Исполнитель | Категория`\n\n"
        "Команды:\n"
        "/tracks_admin — список треков с ID\n"
        "/delete 12 — удалить трек с ID 12",
        parse_mode="Markdown",
    )


@router.message(Command("tracks_admin"))
async def admin_tracks(message: Message) -> None:
    if not is_admin(message.from_user.id):
        await message.answer("Эта команда доступна только админам.")
        return

    tracks = await list_tracks()
    if not tracks:
        await message.answer("Каталог пуст.")
        return

    lines = [
        f"{track.id}. {track.artist} — {track.title} [{track.category_name}]"
        for track in tracks
    ]
    text = "Треки:\n" + "\n".join(lines)

    # Telegram message limit safety
    for part in [text[i : i + 3500] for i in range(0, len(text), 3500)]:
        await message.answer(part)


@router.message(Command("delete"))
async def admin_delete(message: Message) -> None:
    if not is_admin(message.from_user.id):
        await message.answer("Эта команда доступна только админам.")
        return

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Использование: /delete 12")
        return

    track_id = int(parts[1])
    deleted = await delete_track(track_id)
    await message.answer("Трек удалён из каталога." if deleted else "Трек с таким ID не найден.")


@router.message(F.audio)
async def upload_audio(message: Message) -> None:
    if not is_admin(message.from_user.id):
        await message.answer("Загружать музыку могут только админы.")
        return

    audio = message.audio
    caption = (message.caption or "").strip()

    if caption and "|" in caption:
        parts = [part.strip() for part in caption.split("|")]
        title = parts[0] if len(parts) > 0 else audio.title
        artist = parts[1] if len(parts) > 1 else audio.performer
        category = parts[2] if len(parts) > 2 else "Без категории"
    else:
        title = audio.title or "Без названия"
        artist = audio.performer or "Неизвестный исполнитель"
        category = caption or "Без категории"

    await add_track(
        title=title,
        artist=artist,
        category_name=category,
        file_id=audio.file_id,
        added_by=message.from_user.id,
    )

    await message.answer(
        "✅ Трек добавлен:\n"
        f"🎵 {artist} — {title}\n"
        f"📁 Категория: {category}"
    )


@router.message(F.document)
async def document_instead_of_audio(message: Message) -> None:
    await message.answer(
        "Похоже, файл отправлен как документ. Чтобы Telegram показывал музыкальный плеер, "
        "отправьте файл именно как аудио/музыку."
    )



@router.message(F.text & ~F.text.startswith("/"))
async def search_by_text_message(message: Message) -> None:
    query_text = (message.text or "").strip()

    if len(query_text) < 2:
        await message.answer("Напишите хотя бы 2 символа для поиска трека или исполнителя.")
        return

    tracks = await search_tracks(query_text)

    if not tracks:
        await message.answer(
            "Ничего не нашёл. Попробуйте другое название трека или исполнителя.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="📁 Открыть каталог", callback_data="back:categories")]]
            ),
        )
        return

    suffix = "" if len(tracks) < MAX_SEARCH_RESULTS else f"\nПоказаны первые {MAX_SEARCH_RESULTS} результатов."
    await message.answer(
        f"Нашёл по запросу «{query_text}»:" + suffix,
        reply_markup=tracks_keyboard(tracks, show_back_button=True),
    )

async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    await init_db()

    bot = Bot(BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(router)

    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
