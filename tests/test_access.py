import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app import create_app, local_app
from security import AccessSettings, AccessVerifier

HOST = "meme.example.test"
ISSUER = "https://example.cloudflareaccess.com"
AUDIENCE = "a" * 64
SECURE = {"Origin": "https://" + HOST, "X-Monkey-Meme": "1"}
ASSERTION = "CF-Access-Jwt-Assertion"


@pytest.fixture
def access(tmp_path):
    signer = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(signer.public_key(), as_dict=True)
    verifier = AccessVerifier(AccessSettings(HOST, ISSUER, AUDIENCE), fetch=lambda _: {"keys": [{**jwk, "kid": "one"}]})

    def signed(**claims):
        payload = {"aud": [AUDIENCE], "iss": ISSUER, "exp": int(time.time()) + 120, **claims}
        return jwt.encode(payload, signer, algorithm="RS256", headers={"kid": "one"})

    with TestClient(create_app(tmp_path, access=verifier), base_url="http://" + HOST) as client:
        yield client, signed


def test_all_paths_need_access_and_no_shared_caching(access):
    client, sign = access
    for method, path in [
        ("GET", "/"), ("GET", "/static/main.js"), ("GET", "/api/memes"),
        ("GET", "/api/memes/1/image"), ("GET", "/api/memes/1/image?thumb=true"),
        ("GET", "/api/memes/1/image?download=true"), ("POST", "/api/memes"),
        ("PATCH", "/api/memes/1"), ("DELETE", "/api/memes/1"),
    ]:
        blocked = client.request(method, path, headers={"Cf-Access-Authenticated-User-Email": "a@b.test"})
        assert blocked.status_code == 403
        assert "private" in blocked.headers["cache-control"]
        assert blocked.headers["cloudflare-cdn-cache-control"] == "no-store"
    headers = {ASSERTION: sign()}
    ok = client.get("/api/memes", headers=headers)
    assert ok.status_code == 200 and "no-store" in ok.headers["cache-control"]
    assert client.get("/", headers={**headers, "Host": "127.0.0.1"}).status_code == 400


def test_jwt_signature_issuer_audience_and_expiry(access):
    client, sign = access
    wrong_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = jwt.encode({"aud": AUDIENCE, "iss": ISSUER, "exp": int(time.time()) + 120},
                        wrong_key, algorithm="RS256", headers={"kid": "one"})
    for token in ("invalid", forged, sign(aud="wrong"), sign(iss="https://wrong.test"), sign(exp=1), sign(exp=None)):
        assert client.get("/", headers={ASSERTION: token}).status_code == 403


def test_production_csrf_and_body_limits(access):
    client, signed = access
    headers = {ASSERTION: signed(), **SECURE}
    path = "/api/memes/1"
    assert client.delete(path, headers={ASSERTION: signed(), "X-Monkey-Meme": "1"}).status_code == 403
    assert client.delete(path, headers={**headers, "Origin": "http://" + HOST}).status_code == 403
    assert client.delete(path, headers={**headers, "Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.delete(path, headers=headers).status_code == 404
    assert client.patch(path, headers=headers, content=b"x" * 65_537).status_code == 413
    assert client.patch(path, headers={**headers, "Transfer-Encoding": "chunked"}, content=b"x").status_code == 411
    assert client.post("/api/memes", headers=headers, content=b"x" * (13 * 1024 * 1024)).status_code == 413


def test_production_rejects_missing_settings(monkeypatch):
    import app

    monkeypatch.setattr(app, "configure", lambda: None)
    monkeypatch.setenv("APP_MODE", "production")
    monkeypatch.delenv("PUBLIC_HOST", raising=False)
    with pytest.raises(ValueError, match="PUBLIC_HOST"):
        local_app()
