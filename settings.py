import os
import re
from pathlib import Path

from dotenv import load_dotenv

from drive_storage import DriveClient, DriveStorage
from security import AccessSettings

ROOT = Path(__file__).resolve().parent


def configure():
    load_dotenv(ROOT / ".env")


def data_dir():
    return ROOT / (os.getenv("DATA_DIR") or os.getenv("MONKEY_MEME_DATA") or "data")


def required(name):
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"Missing required setting {name}.")
    return value


def oauth_path(name):
    return ROOT / required(name)


def drive(directory):
    folder = required("GOOGLE_DRIVE_FOLDER_ID")
    if not re.fullmatch(r"[A-Za-z0-9_-]{5,200}", folder):
        raise ValueError("Invalid GOOGLE_DRIVE_FOLDER_ID.")
    client = DriveClient.from_token(oauth_path("GOOGLE_OAUTH_TOKEN_PATH"))
    directory.mkdir(parents=True, exist_ok=True)
    return DriveStorage(client, folder, directory / "drive-index.sqlite3")


def access_settings():
    mode = os.getenv("APP_MODE", "development")
    if mode == "development":
        return None
    if mode != "production":
        raise ValueError("APP_MODE must be development or production.")
    return AccessSettings(required("PUBLIC_HOST"), required("CF_ACCESS_ISSUER"), required("CF_ACCESS_AUDIENCE"))
