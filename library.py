import hashlib
import io
import json
import logging
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_BYTES = 12 * 1024 * 1024
MAX_PIXELS = 24_000_000
TARGET_BYTES = 200_000
PAGE_SIZE = 24


class DuplicateImage(Exception):
    pass


class ImageNotFound(Exception):
    pass


class Storage(Protocol):
    def put(self, key: str, content: bytes) -> None: ...
    def read(self, key: str) -> bytes: ...
    def remove(self, key: str) -> None: ...
    def exists(self, key: str) -> bool: ...


class LocalStorage:
    def __init__(self, directory: Path):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)

    def put(self, key, content):
        path = self.directory / key
        temporary = path.with_suffix(".tmp")
        try:
            temporary.write_bytes(content)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def read(self, key):
        return (self.directory / key).read_bytes()

    def remove(self, key):
        (self.directory / key).unlink(missing_ok=True)

    def exists(self, key):
        return (self.directory / key).is_file()


@dataclass
class Prepared:
    digest: str
    width: int
    height: int
    image: bytes
    thumbnail: bytes


def webp(image, quality):
    buffer = io.BytesIO()
    image.save(buffer, "WEBP", quality=quality, method=6)
    return buffer.getvalue()


def prepare(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError("原始檔案不可超過 12 MiB。")
    try:
        with Image.open(io.BytesIO(raw)) as source:
            if getattr(source, "is_animated", False):
                raise ValueError("目前不支援動畫圖片。")
            if source.format not in {"JPEG", "PNG", "GIF", "WEBP", "BMP"}:
                raise ValueError("請使用 JPEG、PNG、靜態 GIF、WebP 或 BMP。")
            if source.width * source.height > MAX_PIXELS:
                raise ValueError("圖片不可超過 2400 萬像素。")
            oriented = ImageOps.exif_transpose(source)
            has_alpha = "A" in oriented.getbands() or "transparency" in oriented.info
            image = oriented.convert("RGBA" if has_alpha else "RGB")
    except (UnidentifiedImageError, OSError, SyntaxError, OverflowError, Image.DecompressionBombError):
        raise ValueError("無法解碼圖片，或圖片尺寸超過限制。") from None
    image.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
    for quality in (90, 84, 78):
        content = webp(image, quality)
        if len(content) <= TARGET_BYTES:
            break
    thumbnail = image.copy()
    thumbnail.thumbnail((360, 360), Image.Resampling.LANCZOS)
    return Prepared(hashlib.sha256(raw).hexdigest(), image.width, image.height, content, webp(thumbnail, 78))


class SystemClock:
    def now(self):
        return datetime.now(timezone.utc)


class Library:
    def __init__(self, database: Path, storage: Storage, clock=None, thumbnails=None):
        self.database = database
        self.storage = storage
        self.thumbnails = thumbnails if thumbnails is not None else storage
        self.remote = thumbnails is not None
        self.clock = clock if clock is not None else SystemClock()
        database.parent.mkdir(parents=True, exist_ok=True)
        with self.transaction(write=True) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS memes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL, tags TEXT NOT NULL, notes TEXT NOT NULL,
                    file_key TEXT NOT NULL UNIQUE, thumb_key TEXT NOT NULL UNIQUE,
                    width INTEGER NOT NULL, height INTEGER NOT NULL, size INTEGER NOT NULL,
                    digest TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL
                )
            """)

    @contextmanager
    def transaction(self, write=False):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            db.create_function("casefold", 1, str.casefold, deterministic=True)
            yield db

    @staticmethod
    def serialize(row):
        result = {key: row[key] for key in ("id", "title", "notes", "width", "height", "size", "created_at")}
        result["tags"] = json.loads(row["tags"])
        result["over_target"] = row["size"] > TARGET_BYTES
        return result

    @staticmethod
    def cleanup(storage, key):
        try:
            storage.remove(key)
        except OSError:
            logging.getLogger(__name__).warning("Unable to remove an unreferenced image file")

    def records(self):
        with self.transaction() as db:
            return db.execute("SELECT id, file_key, thumb_key, size FROM memes ORDER BY id").fetchall()

    def add(self, fields, image: Prepared):
        base = f"drive-{image.digest}" if self.remote else uuid4().hex
        file_key, thumb_key = f"{base}.webp", f"{base}-thumb.webp"
        title, tags, notes = fields
        started = False
        try:
            with self.transaction(write=True) as db:
                if db.execute("SELECT id FROM memes WHERE digest=?", (image.digest,)).fetchone():
                    raise DuplicateImage
                started = True
                self.thumbnails.put(thumb_key, image.thumbnail)
                self.storage.put(file_key, image.image)
                cursor = db.execute("""
                    INSERT INTO memes (title,tags,notes,file_key,thumb_key,width,height,size,digest,created_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?)
                """, (title, json.dumps(tags, ensure_ascii=False), notes, file_key, thumb_key, image.width,
                      image.height, len(image.image), image.digest, self.clock.now().isoformat()))
                return self.serialize(self.find(db, cursor.lastrowid))
        except Exception:
            if started and not self.remote:
                self.cleanup(self.thumbnails, thumb_key)
                self.cleanup(self.storage, file_key)
            # Retain Drive reservation and thumbnail on ambiguous failure. A retry uses the same key.
            raise

    @staticmethod
    def find(db, item_id):
        row = db.execute("SELECT * FROM memes WHERE id=?", (item_id,)).fetchone()
        if row is None:
            raise ImageNotFound
        return row

    def search(self, query, page):
        # Replace this method to integrate another search backend.
        terms = query.casefold().split()
        with self.transaction() as db:
            stats = dict(db.execute("SELECT COUNT(*) AS count, COALESCE(SUM(size), 0) AS bytes FROM memes").fetchone())
            if terms:
                match = """
                    CASE WHEN instr(casefold(title), :{term}) THEN 1
                    WHEN EXISTS (SELECT 1 FROM json_each(tags)
                                 WHERE instr(casefold(value), :{term})) THEN 2
                    WHEN instr(casefold(notes), :{term}) THEN 3 ELSE 4 END
                """
                ranks = [match.format(term=f"term{i}") for i in range(len(terms))]
                weakest = ranks[0] if len(ranks) == 1 else "max(" + ",".join(ranks) + ")"
                sql = f"""
                    WITH ranked AS (SELECT *, {weakest} AS rank FROM memes)
                    SELECT * FROM ranked WHERE rank < 4
                    ORDER BY CASE WHEN casefold(title) = :exact THEN 0 ELSE rank END, id DESC
                """
            else:
                sql = "SELECT * FROM memes ORDER BY id DESC"
            parameters = {
                **{f"term{i}": term for i, term in enumerate(terms)},
                "exact": query.strip().casefold(),
                "limit": PAGE_SIZE + 1,
                "offset": (page - 1) * PAGE_SIZE,
            }
            rows = db.execute(sql + " LIMIT :limit OFFSET :offset", parameters).fetchall()
        return {"items": [self.serialize(row) for row in rows[:PAGE_SIZE]],
                "has_more": len(rows) > PAGE_SIZE, "stats": stats}

    def edit(self, item_id, fields):
        title, tags, notes = fields
        with self.transaction(write=True) as db:
            db.execute("UPDATE memes SET title=?, tags=?, notes=? WHERE id=?",
                       (title, json.dumps(tags, ensure_ascii=False), notes, item_id))
            return self.serialize(self.find(db, item_id))

    def delete(self, item_id):
        with self.transaction(write=True) as db:
            row = self.find(db, item_id)
            if self.remote:
                self.storage.remove(row["file_key"])
            db.execute("DELETE FROM memes WHERE id=?", (item_id,))
        if self.remote:
            with self.transaction(write=True) as db:
                if not db.execute("SELECT 1 FROM memes WHERE thumb_key=?", (row["thumb_key"],)).fetchone():
                    self.cleanup(self.thumbnails, row["thumb_key"])
        else:
            self.cleanup(self.thumbnails, row["thumb_key"])
            self.cleanup(self.storage, row["file_key"])

    def image(self, item_id, thumb):
        with self.transaction() as db:
            row = self.find(db, item_id)
        storage = self.thumbnails if thumb else self.storage
        try:
            return storage.read(row["thumb_key" if thumb else "file_key"])
        except FileNotFoundError:
            raise ImageNotFound from None
