import json
import re
import time
from dataclasses import dataclass
from threading import Lock

import jwt
import requests


@dataclass(frozen=True)
class AccessSettings:
    host: str
    issuer: str
    audience: str

    def __post_init__(self):
        label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
        if (not re.fullmatch(rf"{label}(?:\.{label})+", self.host)
                or not re.fullmatch(rf"https://{label}\.cloudflareaccess\.com", self.issuer)
                or not re.fullmatch(r"[0-9a-fA-F]{64}", self.audience)):
            raise ValueError("Production requires a public host, Cloudflare Access issuer and application AUD.")


def cloudflare_keys(url):
    with requests.get(url, timeout=(3, 5), allow_redirects=False, stream=True) as response:
        if response.status_code != 200:
            raise ValueError("Cloudflare JWKS is unavailable.")
        payload = bytearray()
        for chunk in response.iter_content(8192):
            payload.extend(chunk)
            if len(payload) > 131_072:
                raise ValueError("Cloudflare JWKS exceeds the size limit.")
        return json.loads(payload)


class AccessVerifier:
    def __init__(self, settings, fetch=cloudflare_keys, clock=time.monotonic):
        self.settings = settings
        self.fetch = fetch
        self.clock = clock
        self.lock = Lock()
        self.keys = {}
        self.last_fetch = float("-inf")
        self.expires = float("-inf")

    def signing_key(self, kid):
        with self.lock:
            now = self.clock()
            if (now >= self.expires or kid not in self.keys) and now - self.last_fetch >= 15:
                self.last_fetch = now
                try:
                    payload = self.fetch(self.settings.issuer + "/cdn-cgi/access/certs")
                    self.keys = {
                        key["kid"]: jwt.PyJWK.from_dict(key, algorithm="RS256").key
                        for key in payload["keys"]
                        if key.get("kty") == "RSA" and key.get("alg", "RS256") == "RS256"
                    }
                    self.expires = self.clock() + 300
                except (requests.RequestException, jwt.PyJWTError, ValueError, KeyError, TypeError):
                    pass
            return self.keys.get(kid) if now < self.expires else None

    def valid(self, token):
        if not token or len(token) > 8192:
            return False
        try:
            header = jwt.get_unverified_header(token)
            kid = header.get("kid")
            if header.get("alg") != "RS256" or not isinstance(kid, str) or not 1 <= len(kid) <= 128:
                return False
            key = self.signing_key(kid)
            if key is None:
                return False
            jwt.decode(token, key, algorithms=["RS256"], issuer=self.settings.issuer,
                       audience=self.settings.audience, options={"require": ["iss", "aud", "exp"]})
        except (jwt.PyJWTError, ValueError, TypeError, OverflowError):
            return False
        return True


class RateLimit:
    """Process-wide token bucket for a single-user, single-process deployment."""

    def __init__(self, capacity, per_minute):
        self.capacity = capacity
        self.rate = per_minute / 60
        self.tokens = capacity
        self.updated = time.monotonic()

    def allow(self):
        now = time.monotonic()
        self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
        self.updated = now
        if self.tokens < 1:
            return False
        self.tokens -= 1
        return True
