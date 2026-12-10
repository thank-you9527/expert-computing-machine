import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import create_app
from library import MAX_BYTES, LocalStorage, prepare

BASE = "http://127.0.0.1:8765"
WRITE = {"X-Monkey-Meme": "1", "Origin": BASE}


def png(color="red", size=(1600, 800)):
    buffer = io.BytesIO()
    Image.new("RGBA", size, color).save(buffer, "PNG")
    return buffer.getvalue()


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path), base_url=BASE) as session:
        yield session


def upload(client, title="第一張", color="red", tags=None, notes="", raw=None):
    import json

    return client.post(
        "/api/memes", headers=WRITE,
        files={"image": ("fixture.png", png(color) if raw is None else raw, "image/png")},
        data={"metadata": json.dumps({"title": title, "tags": tags or [], "notes": notes})},
    )


def test_lifecycle_download_reopen_and_delete(tmp_path):
    with TestClient(create_app(tmp_path), base_url=BASE) as first:
        response = upload(first, raw=png((20, 30, 40, 50)))
        assert response.status_code == 201
        item = response.json()
        path = f"/api/memes/{item['id']}"
        assert (item["width"], item["height"]) == (1280, 640)
        assert item["size"] <= 200_000
        assert item["created_at"].endswith("+00:00")
        assert upload(first, title="Different", raw=png((20, 30, 40, 50))).status_code == 409
        download = first.get(path + "/image", params={"download": "true"})
        assert download.headers["content-disposition"].startswith("attachment;")
        assert download.headers["content-type"] == "image/webp"
        with Image.open(io.BytesIO(download.content)) as stored:
            assert stored.size == (1280, 640)
            assert stored.mode == "RGBA" and stored.getpixel((0, 0))[3] == 50
            assert "exif" not in stored.info
        thumb = first.get(path + "/image?thumb=true")
        with Image.open(io.BytesIO(thumb.content)) as preview:
            assert preview.size == (360, 180)
        edited = first.patch(path, json={"title": "更新", "tags": ["好笑"], "notes": "備註"}, headers=WRITE)
        assert edited.status_code == 200

    with TestClient(create_app(tmp_path), base_url=BASE) as second:
        results = second.get("/api/memes", params={"q": "更新 好笑"}).json()
        assert results["items"][0]["notes"] == "備註"
        assert results["stats"] == {"count": 1, "bytes": item["size"]}
        assert second.get(path + "/image").content == download.content
        assert second.delete(path, headers=WRITE).status_code == 204
        assert second.get(path + "/image").status_code == 404
        assert second.get("/api/memes").json()["stats"] == {"count": 0, "bytes": 0}
    assert list((tmp_path / "images").iterdir()) == []


def test_search_ranking_unicode_and_literal_matching(client):
    for title, color, tags, notes in [
        ("CAT", "red", [], "cute"),
        ("More Cats", "green", [], "cute"),
        ("Tag", "blue", ["Cat"], "cute"),
        ("Note", "orange", [], "cat cute"),
        ("Unrelated", "yellow", ["%_"], ""),
    ]:
        assert upload(client, title, color, tags, notes).status_code == 201

    def titles(query):
        return [item["title"] for item in client.get("/api/memes", params={"q": query}).json()["items"]]

    assert titles("cat") == ["CAT", "More Cats", "Tag", "Note"]
    assert set(titles("CAT CuTe")) == {"CAT", "More Cats", "Tag", "Note"}
    assert titles("cat missing") == []
    assert titles("%_") == ["Unrelated"]


def test_pagination(client):
    for number in range(25):
        assert upload(client, str(number), raw=png((number, 0, 0), (8, 8))).status_code == 201
    first = client.get("/api/memes").json()
    second = client.get("/api/memes?page=2").json()
    assert [item["title"] for item in first["items"]] == [str(number) for number in range(24, 0, -1)]
    assert first["has_more"] and not second["has_more"]
    assert [item["title"] for item in second["items"]] == ["0"]


def test_invalid_upload_and_local_request_checks(client):
    assert upload(client, raw=b"not a PNG").status_code == 422
    assert upload(client, title="   ").status_code == 422
    buffer = io.BytesIO()
    still = Image.new("RGB", (5, 5), "red")
    still.save(buffer, "GIF", save_all=True, append_images=[Image.new("RGB", (5, 5), "blue")])
    assert "動畫" in upload(client, raw=buffer.getvalue()).json()["detail"]
    assert upload(client, raw=png(size=(5000, 5000))).status_code == 422
    assert upload(client, raw=b"x" * (MAX_BYTES + 1)).status_code == 422
    assert client.post("/api/memes", headers=WRITE, content=b"x" * (MAX_BYTES + 65_537)).status_code == 413
    assert client.get("/api/memes", headers={"Host": "example.test"}).status_code == 400
    assert client.delete("/api/memes/1").status_code == 403
    assert client.delete("/api/memes/1", headers={**WRITE, "Origin": "https://example.test"}).status_code == 403


def test_partial_storage_write_is_rolled_back(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    put = LocalStorage.put

    def fail_thumbnail(storage, key, content):
        if key.endswith("-thumb.webp"):
            raise OSError("fixture")
        put(storage, key, content)

    with TestClient(app, base_url=BASE, raise_server_exceptions=False) as client:
        with monkeypatch.context() as patch:
            patch.setattr(LocalStorage, "put", fail_thumbnail)
            assert upload(client).status_code == 500
        assert list((tmp_path / "images").iterdir()) == []
        assert client.get("/api/memes").json()["items"] == []
        assert upload(client).status_code == 201


def test_small_image_and_quality_floor():
    prepared = prepare(png(size=(20, 15)))
    assert (prepared.width, prepared.height) == (20, 15)
    noisy = Image.effect_noise((1280, 1280), 100)
    buffer = io.BytesIO()
    noisy.save(buffer, "PNG")
    assert len(prepare(buffer.getvalue()).image) > 200_000
