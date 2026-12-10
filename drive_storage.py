"""Drive v3 storage, with durable preallocated IDs for ambiguous creates."""
import hashlib
import json
import re
import sqlite3
import time
from collections import OrderedDict
from contextlib import closing, contextmanager
from threading import Lock
from uuid import uuid4

import requests
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials

API = "https://www.googleapis.com/drive/v3/files"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
SCOPE = "https://www.googleapis.com/auth/drive.file"
FOLDER = "application/vnd.google-apps.folder"
MAX_MEDIA = 12 * 1024 * 1024
FIELDS = "id,name,parents,mimeType,trashed,appProperties,ownedByMe,shared,size,md5Checksum"


class DriveError(OSError):
    pass


class DriveAuthError(DriveError):
    pass


class DriveMissing(DriveError):
    pass


class DriveClient:
    def __init__(self, credentials):
        self.credentials = credentials
        self.lock = Lock()

    @classmethod
    def from_token(cls, path):
        try:
            credentials = Credentials.from_authorized_user_file(str(path), [SCOPE])
        except (OSError, ValueError):
            raise DriveAuthError("Drive token unavailable; run the authorization command.") from None
        return cls(credentials)

    def token(self, rejected=None):
        with self.lock:
            if self.credentials.valid and self.credentials.token != rejected:
                return self.credentials.token

            def request(*args, **kwargs):
                kwargs["timeout"] = 8
                return Request()(*args, **kwargs)

            try:
                self.credentials.refresh(request)
            except (GoogleAuthError, requests.RequestException):
                raise DriveAuthError("Drive authorization failed; check connectivity or reauthorize.") from None
            return self.credentials.token

    def call(self, method, url, *, media=False, acceptable=(200,), **kwargs):
        token = self.token()
        refreshed = False
        headers = kwargs.pop("headers", {})
        for attempt in range(3):
            try:
                with requests.request(method, url, headers={**headers, "Authorization": f"Bearer {token}"},
                                      timeout=(4, 8), stream=True, allow_redirects=False, **kwargs) as response:
                    code = response.status_code
                    if code in acceptable:
                        limit = MAX_MEDIA if media else 1024 * 1024
                        content = bytearray()
                        for chunk in response.iter_content(65536):
                            content.extend(chunk)
                            if len(content) > limit:
                                raise DriveError("Drive response exceeded the size limit.")
                        if not content:
                            return None
                        try:
                            return bytes(content) if media else json.loads(content)
                        except ValueError:
                            raise DriveError("Drive returned an invalid response.") from None
                    if code == 409 and method == "POST":
                        return None
                    if code == 404:
                        raise DriveMissing("Drive file is missing or inaccessible.")
                    if code == 401 and not refreshed:
                        token = self.token(rejected=token)
                        refreshed = True
                        continue
                    if code in {401, 403}:
                        reason = next(response.iter_content(8192), b"")
                        if code == 401 or b"rateLimitExceeded" not in reason and b"userRateLimitExceeded" not in reason:
                            raise DriveAuthError("Drive access denied; check authorization and folder access.")
                    elif code not in {408, 429, 500, 502, 503, 504}:
                        raise DriveError(f"Drive request failed ({code}).")
            except requests.RequestException:
                pass
            if attempt < 2:
                time.sleep(0.25 * (2 ** attempt))
        raise DriveError("Drive temporarily unavailable; retry after checking the result.")

    def generate_id(self):
        return self.call("GET", API + "/generateIds", params={"count": 1, "space": "drive"})["ids"][0]

    def info(self, file_id):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", file_id):
            raise DriveError("Invalid Drive file ID.")
        return self.call("GET", f"{API}/{file_id}", params={"fields": FIELDS})


class DriveStorage:
    def __init__(self, client, folder_id, index, cache_bytes=16 * 1024 * 1024):
        self.client = client
        self.folder_id = folder_id
        self.index = index
        self.cache_bytes = cache_bytes
        self.cache = OrderedDict()
        self.cache_size = 0
        self.cache_lock = Lock()
        with self.connection() as db:
            db.execute("CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS files (key TEXT PRIMARY KEY, id TEXT UNIQUE NOT NULL, retired INTEGER NOT NULL DEFAULT 0, verified INTEGER NOT NULL DEFAULT 0)")
            db.execute("INSERT OR IGNORE INTO settings VALUES ('folder', ?)", (folder_id,))
            if db.execute("SELECT value FROM settings WHERE name = 'folder'").fetchone()[0] != folder_id:
                raise DriveError("The local Drive index belongs to a different folder.")

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.index)) as db, db:
            yield db

    def ids(self):
        with self.connection() as db:
            return dict(db.execute("SELECT key, id FROM files WHERE verified=1"))

    def file_id(self, key):
        with self.connection() as db:
            row = db.execute("SELECT id FROM files WHERE key=?", (key,)).fetchone()
        if row is None:
            raise DriveMissing("File has no Drive mapping.")
        return row[0]

    def reserve(self, key):
        with self.connection() as db:
            row = db.execute("SELECT id, retired FROM files WHERE key=?", (key,)).fetchone()
        if row and not row[1]:
            return row[0]
        candidate = self.client.generate_id()
        with self.connection() as db:
            db.execute("""
                INSERT INTO files (key, id) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET id=excluded.id, retired=0, verified=0 WHERE files.retired=1
            """, (key, candidate))
        return self.file_id(key)

    def verify_folder(self):
        data = self.client.info(self.folder_id)
        if (data.get("mimeType") != FOLDER or data.get("trashed") or not data.get("ownedByMe")
                or data.get("shared") or data.get("appProperties", {}).get("monkeyMeme") != "folder"):
            raise DriveError("Use the private folder created by the authorization command.")

    def remote_info(self, key):
        info = self.client.info(self.file_id(key))
        if (self.folder_id not in info.get("parents", []) or info.get("mimeType") != "image/webp" or info.get("shared")
                or info.get("appProperties", {}).get("monkeyMemeKey") != key):
            raise DriveError("Drive file metadata does not match the collection.")
        return info

    def exists(self, key):
        try:
            return not self.remote_info(key).get("trashed")
        except DriveMissing:
            return False

    def put(self, key, content):
        file_id = self.reserve(key)
        digest = hashlib.sha256(content).hexdigest()
        meta = {"id": file_id, "name": key, "parents": [self.folder_id], "mimeType": "image/webp",
                "appProperties": {"monkeyMemeKey": key, "sha256": digest}}
        boundary = uuid4().hex
        prefix = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
                  + json.dumps(meta) + f"\r\n--{boundary}\r\nContent-Type: image/webp\r\n\r\n").encode()
        self.client.call("POST", UPLOAD, params={"uploadType": "multipart", "fields": "id"},
                         headers={"Content-Type": f"multipart/related; boundary={boundary}"},
                         data=prefix + content + f"\r\n--{boundary}--\r\n".encode(), acceptable=(200, 201))
        info = self.remote_info(key)
        if (info.get("appProperties", {}).get("sha256") != digest
                or info.get("md5Checksum") != hashlib.md5(content, usedforsecurity=False).hexdigest()):
            raise DriveError("Drive upload checksum does not match.")
        if info.get("trashed"):
            self.client.call("PATCH", f"{API}/{file_id}", json={"trashed": False}, params={"fields": "id,trashed"})
            if not self.exists(key):
                raise DriveError("Drive file could not be restored from trash.")
        with self.connection() as db:
            db.execute("UPDATE files SET verified=1 WHERE key=? AND id=?", (key, file_id))
        self.remember(key, content)

    def remember(self, key, content):
        with self.cache_lock:
            self.cache_size -= len(self.cache.pop(key, b""))
            if len(content) > self.cache_bytes:
                return
            self.cache[key] = content
            self.cache_size += len(content)
            while self.cache_size > self.cache_bytes:
                _, evicted = self.cache.popitem(last=False)
                self.cache_size -= len(evicted)

    def fetch(self, key):
        info = self.remote_info(key)
        if info.get("trashed"):
            raise DriveMissing("Drive file is in the trash.")
        data = self.client.call("GET", f"{API}/{info['id']}", params={"alt": "media"}, media=True)
        if not data or hashlib.sha256(data).hexdigest() != info.get("appProperties", {}).get("sha256"):
            raise DriveError("Drive download checksum does not match.")
        return data

    def read(self, key):
        with self.cache_lock:
            if key in self.cache:
                self.cache.move_to_end(key)
                return self.cache[key]
        content = self.fetch(key)
        self.remember(key, content)
        return content

    def remove(self, key):
        info = self.remote_info(key)
        if not info.get("trashed"):
            result = self.client.call("PATCH", f"{API}/{info['id']}", json={"trashed": True},
                                      params={"fields": "id,trashed"})
            if not result or result.get("trashed") is not True:
                raise DriveError("Drive did not confirm deletion.")
        with self.connection() as db:
            db.execute("UPDATE files SET retired=1 WHERE key=? AND id=?", (key, info["id"]))
        with self.cache_lock:
            self.cache_size -= len(self.cache.pop(key, b""))

    def active_files(self):
        token = None
        while True:
            response = self.client.call("GET", API, params={
                "q": f"'{self.folder_id}' in parents and trashed = false",
                "fields": f"nextPageToken,files({FIELDS})", "pageSize": 100,
                **({"pageToken": token} if token else {}),
            })
            yield from response.get("files", [])
            token = response.get("nextPageToken")
            if not token:
                break
