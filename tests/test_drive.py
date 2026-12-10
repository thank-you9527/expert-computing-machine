import hashlib
import json
import sqlite3

import pytest
import requests
from fastapi.testclient import TestClient

import drive_storage
from app import create_app
from drive_storage import API, FOLDER, UPLOAD, DriveAuthError, DriveClient, DriveError, DriveMissing, DriveStorage
from library import Library, LocalStorage, Prepared
from manage import backup, check, transfer

FOLDER_ID = "folder-test"
KEY = "meme.webp"
CONTENT = b"fake WebP"
FIELDS = ("Sample", ["tag"], "note")


class FakeDrive:
    def __init__(self):
        self.files = {}
        self.requests = []
        self.sequence = 0
        self.ambiguous = False
        self.delete_fails = False
        self.downloads = 0

    def generate_id(self):
        self.sequence += 1
        return f"file-{self.sequence}"

    def info(self, file_id):
        if file_id == FOLDER_ID:
            return {"id": FOLDER_ID, "mimeType": FOLDER, "ownedByMe": True,
                    "appProperties": {"monkeyMeme": "folder"}}
        if file_id not in self.files:
            raise DriveMissing("missing")
        return dict(self.files[file_id])

    def call(self, method, url, **kwargs):
        self.requests.append((method, url))
        if url == UPLOAD:
            boundary = kwargs["headers"]["Content-Type"].split("boundary=")[1].encode()
            _, first, second, _ = kwargs["data"].split(b"--" + boundary)
            meta = json.loads(first.split(b"\r\n\r\n", 1)[1])
            content = second.split(b"\r\n\r\n", 1)[1][:-2]
            if meta["id"] not in self.files:
                self.files[meta["id"]] = {
                    **meta, "data": content, "md5Checksum": hashlib.md5(content, usedforsecurity=False).hexdigest(),
                    "size": str(len(content)), "trashed": False,
                }
            if self.ambiguous:
                self.ambiguous = False
                raise DriveError("response lost")
            return None
        if url == API:
            return {"files": [item for item in self.files.values() if not item["trashed"]]}
        file_id = url.rsplit("/", 1)[1]
        if method == "PATCH":
            if self.delete_fails:
                raise DriveAuthError("revoked")
            self.files[file_id].update(kwargs["json"])
            return self.info(file_id)
        self.downloads += 1
        return self.files[file_id]["data"]


@pytest.fixture
def stores(tmp_path):
    fake = FakeDrive()
    remote = DriveStorage(fake, FOLDER_ID, tmp_path / "drive-index.sqlite3", cache_bytes=100)
    local = LocalStorage(tmp_path / "images")
    remote.verify_folder()
    return fake, remote, local


def test_unknown_upload_retries_same_id_across_restart(tmp_path, stores):
    fake, remote, local = stores
    image = Prepared("a" * 64, 3, 2, CONTENT, b"thumb")
    library = Library(tmp_path / "collection.sqlite3", remote, thumbnails=local)
    fake.ambiguous = True
    with pytest.raises(DriveError):
        library.add(FIELDS, image)
    assert library.records() == []
    assert remote.ids() == {}
    assert check(library, local, remote) == 1
    restarted = DriveStorage(fake, FOLDER_ID, remote.index)
    library = Library(library.database, restarted, thumbnails=local)
    item = library.add(FIELDS, image)
    assert fake.sequence == 1 and len(fake.files) == 1
    assert library.image(item["id"], True) == b"thumb"
    assert library.image(item["id"], False) == CONTENT and fake.downloads == 0
    assert check(library, local, restarted) == 0
    with pytest.raises(DriveError, match="export-to-local"):
        create_app(tmp_path)


def test_delete_failure_retains_index_and_confirmed_delete_allows_readd(tmp_path, stores):
    fake, remote, local = stores
    library = Library(tmp_path / "collection.sqlite3", remote, thumbnails=local)
    image = Prepared("b" * 64, 3, 2, CONTENT, b"thumb")
    item_id = library.add(FIELDS, image)["id"]
    with TestClient(create_app(tmp_path, storage=remote), base_url="http://127.0.0.1") as client:
        fake.delete_fails = True
        assert client.delete(f"/api/memes/{item_id}", headers={"X-Monkey-Meme": "1"}).status_code == 503
        assert client.get("/api/memes").json()["stats"]["count"] == 1
        fake.delete_fails = False
        assert client.delete(f"/api/memes/{item_id}", headers={"X-Monkey-Meme": "1"}).status_code == 204
    assert not library.records() and fake.files["file-1"]["trashed"]
    assert library.add(FIELDS, image)["id"] > item_id
    assert not fake.files["file-2"]["trashed"]


def test_migrate_existing_data_and_export_without_overwrite(tmp_path, stores):
    fake, remote, local = stores
    library = Library(tmp_path / "collection.sqlite3", local)
    item = library.add(FIELDS, Prepared("c" * 64, 3, 2, CONTENT, b"thumb"))
    with pytest.raises(DriveError, match="migrate-to-drive"):
        create_app(tmp_path, storage=remote)
    transfer(library, local, remote)
    transfer(library, local, remote)
    row = library.records()[0]
    assert fake.sequence == 1 and local.read(row["file_key"]) == CONTENT
    assert check(library, local, remote) == 0
    remote_library = Library(library.database, remote, thumbnails=local)
    second = remote_library.add(("Cloud", [], ""), Prepared("d" * 64, 3, 2, CONTENT, b"thumb"))
    transfer(library, local, remote, export=True)
    assert Library(library.database, local).image(second["id"], False) == CONTENT
    assert library.search("sample", 1)["items"][0] == item
    destination = tmp_path / "backups" / "snapshot"
    data = tmp_path / "data"
    data.mkdir()
    for database in (library.database, remote.index):
        database.replace(data / database.name)
    local.directory.replace(data / "images")
    backup(data, destination)
    assert (destination / "BACKUP_COMPLETE").exists()
    with sqlite3.connect(destination / "collection.sqlite3") as db:
        assert db.execute("SELECT COUNT(*) FROM memes").fetchone()[0] == 2


def test_bounded_transport_retries_and_refresh(monkeypatch):
    class Credentials:
        valid = True
        token = "old"

        def refresh(self, request):
            self.token = "new"

    class Response:
        def __init__(self, status):
            self.status_code = status

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def iter_content(self, size):
            yield b'{"id":"test"}'

    calls = []
    results = iter([401, requests.Timeout(), 200])

    def request(method, url, **kwargs):
        calls.append(kwargs)
        result = next(results)
        if isinstance(result, Exception):
            raise result
        return Response(result)

    monkeypatch.setattr(drive_storage.requests, "request", request)
    monkeypatch.setattr(drive_storage.time, "sleep", lambda seconds: None)
    client = DriveClient(Credentials())
    assert client.call("GET", API) == {"id": "test"}
    assert [call["headers"]["Authorization"] for call in calls] == ["Bearer old", "Bearer new", "Bearer new"]
    assert all(call["timeout"] == (4, 8) and not call["allow_redirects"] for call in calls)
    results = iter([503, 503, 503])
    with pytest.raises(DriveError, match="temporarily unavailable"):
        client.call("GET", API)
    assert len(calls) == 6
