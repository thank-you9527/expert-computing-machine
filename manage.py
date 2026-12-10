"""Offline collection maintenance. Stop MONKEY MEME before running these commands."""
import argparse
import io
import json
import logging
import os
import re
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from google_auth_oauthlib.flow import InstalledAppFlow
from PIL import Image

from drive_storage import API, FOLDER, SCOPE, DriveClient, DriveError, DriveMissing
from library import Library, LocalStorage, webp
from settings import configure, data_dir, drive, oauth_path


def authorize():
    credentials_file = oauth_path("GOOGLE_OAUTH_CREDENTIALS_PATH")
    token_file = oauth_path("GOOGLE_OAUTH_TOKEN_PATH")
    if credentials_file.resolve() == token_file.resolve():
        raise ValueError("OAuth credentials and token must use different paths.")
    configured = os.getenv("GOOGLE_DRIVE_FOLDER_ID", "").strip()
    previous = json.loads(token_file.read_text(encoding="utf-8")).get("monkey_meme_folder_id") if token_file.exists() else None
    if configured and previous and configured != previous:
        raise ValueError("Configured folder differs from the previous authorization.")
    if configured and not re.fullmatch(r"[A-Za-z0-9_-]{5,200}", configured):
        raise ValueError("Invalid GOOGLE_DRIVE_FOLDER_ID.")
    flow = InstalledAppFlow.from_client_secrets_file(
        str(credentials_file), scopes=[SCOPE], autogenerate_code_verifier=True
    )
    logging.getLogger("oauthlib").setLevel(logging.WARNING)
    credentials = flow.run_local_server(host="127.0.0.1", port=0, prompt="consent",
                                        timeout_seconds=180, authorization_prompt_message=None)
    if not credentials.refresh_token or credentials.granted_scopes and SCOPE not in credentials.granted_scopes:
        raise ValueError("Google did not grant offline drive.file authorization.")
    client = DriveClient(credentials)
    folder_id = configured or previous or client.generate_id()
    token_file.parent.mkdir(parents=True, exist_ok=True)
    payload = json.loads(credentials.to_json())
    payload["monkey_meme_folder_id"] = folder_id
    temporary = token_file.with_name(f".{token_file.name}.{uuid4().hex}.tmp")
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream)
        if not configured and not previous:
            temporary.replace(token_file)
        try:
            info = client.info(folder_id)
        except DriveMissing:
            if configured:
                raise
            client.call("POST", API, json={"id": folder_id, "name": "MONKEY_MEME", "mimeType": FOLDER,
                                          "appProperties": {"monkeyMeme": "folder"}}, acceptable=(200, 201))
            info = client.info(folder_id)
        if (not info.get("ownedByMe") or info.get("trashed") or info.get("shared") or info.get("mimeType") != FOLDER
                or info.get("appProperties", {}).get("monkeyMeme") != "folder"):
            raise ValueError("The folder is not an active MONKEY_MEME folder owned by this Google user.")
        if temporary.exists():
            temporary.replace(token_file)
    finally:
        temporary.unlink(missing_ok=True)
    print("Set GOOGLE_DRIVE_FOLDER_ID in your private .env:", folder_id)


def verify_size(row, contents):
    if len(contents) != row["size"]:
        raise ValueError(f"Stored size mismatch for collection item {row['id']}.")


def transfer(library, local, remote, *, export=False):
    with library.transaction(write=True) as db:
        for row in db.execute("SELECT id, file_key, thumb_key, size FROM memes ORDER BY id"):
            key = row["file_key"]
            if export:
                contents = remote.fetch(key)
                verify_size(row, contents)
                if local.exists(key) and local.read(key) != contents:
                    raise ValueError(f"Local and Drive data disagree for item {row['id']}.")
                if not local.exists(key):
                    local.put(key, contents)
                if not local.exists(row["thumb_key"]):
                    with Image.open(io.BytesIO(contents)) as preview:
                        preview.thumbnail((360, 360), Image.Resampling.LANCZOS)
                        local.put(row["thumb_key"], webp(preview, 78))
            else:
                if not local.exists(key):
                    verify_size(row, remote.fetch(key))
                    continue
                contents = local.read(key)
                verify_size(row, contents)
                remote.put(key, contents)
                if remote.fetch(key) != contents:
                    raise DriveError(f"Transferred image differs for item {row['id']}.")
    print("Transfer verified. Existing local images were preserved.")


def check(library, local, remote=None):
    records = library.records()
    mapping = remote.ids() if remote else {}
    active = {item["id"]: item for item in remote.active_files()} if remote else {}
    expected_ids = set()
    problems = 0
    for row in records:
        key = row["file_key"]
        file_id = mapping.get(key)
        if remote and file_id:
            expected_ids.add(file_id)
        item = active.get(file_id, {})
        original_ok = (
            item.get("appProperties", {}).get("monkeyMemeKey") == key
            and item.get("mimeType") == "image/webp" and not item.get("shared")
            and item.get("size") == str(row["size"])
        ) if remote else local.exists(key)
        if not original_ok:
            problems += 1
            print(f"Missing or mismatched original for collection item {row['id']}.")
        if not local.exists(row["thumb_key"]):
            problems += 1
            print(f"Missing thumbnail for collection item {row['id']}.")
    unindexed = active.keys() - expected_ids
    if unindexed:
        problems += len(unindexed)
        print(f"{len(unindexed)} active Drive file(s) have no collection entry.")
    print(f"Checked {len(records)} collection item(s); {problems} issue(s).")
    return problems


def backup(directory, destination):
    source = directory.resolve()
    destination = destination.resolve()
    if source == destination or source in destination.parents:
        raise ValueError("Choose a new backup directory outside DATA_DIR.")
    if not (source / "collection.sqlite3").is_file():
        raise ValueError("No collection database exists.")
    destination.mkdir(parents=True, exist_ok=False)
    for name in ("collection.sqlite3", "drive-index.sqlite3"):
        path = source / name
        if path.is_file():
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db, closing(
                sqlite3.connect(destination / name)
            ) as copy:
                db.backup(copy)
                if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("SQLite backup failed its integrity check.")
    if (source / "images").is_dir():
        shutil.copytree(source / "images", destination / "images")
    (destination / "BACKUP_COMPLETE").touch()
    print("Local backup complete. Drive originals require a separate export if needed.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("authorize-drive")
    sub.add_parser("migrate-to-drive")
    sub.add_parser("export-to-local")
    audit = sub.add_parser("check")
    audit.add_argument("--drive", action="store_true")
    snapshot = sub.add_parser("backup")
    snapshot.add_argument("destination", type=Path)
    args = parser.parse_args()
    configure()
    directory = data_dir()
    try:
        if args.command == "authorize-drive":
            authorize()
        elif args.command == "backup":
            backup(directory, args.destination)
        else:
            database = directory / "collection.sqlite3"
            if not database.is_file():
                parser.exit(1, "No collection database exists at DATA_DIR. Check the path or initialize the app first.\n")
            local = LocalStorage(directory / "images")
            library = Library(database, local)
            if args.command == "check" and not args.drive:
                return int(bool(check(library, local)))
            remote = drive(directory)
            remote.verify_folder()
            if args.command == "check":
                return int(bool(check(library, local, remote)))
            transfer(library, local, remote, export=args.command == "export-to-local")
    except DriveError as error:
        parser.exit(1, f"{error}\n")
    except (ValueError, OSError, sqlite3.Error, RuntimeError):
        parser.exit(1, "Maintenance failed. Check paths, credentials, available space and collection state.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
