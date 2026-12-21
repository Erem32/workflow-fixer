"""A made-up GitHub that knows one private project. It checks what the bot sends as strictly as the
real one, and remembers the checks."""

import json
import re
from collections.abc import Callable
from typing import Any

import httpx2
import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

APP_ID = "12345"
PASS = "ghs_12345_made.up-pass"
BOT = "made-up-fixer[bot]"


def _no_interruption(method: str, path: str) -> httpx2.Response | None:
    return None


class PrivateGitHub(httpx2.AsyncBaseTransport):
    def __init__(self, key: RSAPrivateKey) -> None:
        self.public_key = key.public_key()
        self.files: dict[str, str] = {}
        self.installed = True
        self.newest = "a" * 40
        self.checks: list[dict[str, Any]] = []
        self.rights: dict[str, Any] = {}
        self.requests: list[tuple[str, str]] = []
        # Gets method and path before anything else, and may answer instead.
        self.interrupt: Callable[[str, str], httpx2.Response | None] = _no_interruption

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        assert request.url.host == "api.github.com"
        method, path = request.method, request.url.path
        self.requests.append((method, path))
        if (answer := self.interrupt(method, path)) is not None:
            return answer
        access = request.headers.get("authorization", "").removeprefix("Bearer ")
        if path == "/repos/octo/app/installation" or path.startswith("/app/"):
            return self._sign_in(method, path, access, request.content)
        if access != PASS:
            return httpx2.Response(401 if access else 404)
        if path == "/repos/octo/app/commits":
            assert request.url.query == b"per_page=1"  # no branch: GitHub takes the main one
            return httpx2.Response(200, json=[{"sha": self.newest}])
        if path == "/repos/octo/app/contents/.github/workflows":
            return self._folder()
        if match := re.fullmatch(r"/repos/octo/app/git/blobs/0{38}(\d\d)", path):
            assert request.headers["accept"] == "application/vnd.github.raw+json"
            return httpx2.Response(200, text=list(self.files.values())[int(match[1])])
        if re.fullmatch(r"/repos/octo/app/commits/[0-9a-f]{40}(/check-runs)?", path):
            return httpx2.Response(200, json={"check_runs": [shown_check(c) for c in self.checks]})
        if "/check-runs" in path and method in {"POST", "PATCH"}:
            return self._check(method, path, json.loads(request.content))
        return httpx2.Response(404)

    def _sign_in(self, method: str, path: str, access: str, content: bytes) -> httpx2.Response:
        try:
            note = jwt.decode(access, self.public_key, algorithms=["RS256"], issuer=APP_ID)
        except jwt.InvalidTokenError:
            return httpx2.Response(401)
        assert 0 < note["exp"] - note["iat"] <= 600
        if path == "/repos/octo/app/installation":
            return self._installation() if self.installed else httpx2.Response(404)
        assert (method, path) == ("POST", "/app/installations/77/access_tokens")
        self.rights = json.loads(content)
        return httpx2.Response(201, json={"token": PASS, "expires_at": "2026-12-19T13:00:00Z"})

    def _installation(self) -> httpx2.Response:
        return httpx2.Response(200, json={"id": 77, "app_slug": BOT.removesuffix("[bot]")})

    def _folder(self) -> httpx2.Response:
        entries = [
            {
                "name": path.rsplit("/", 1)[-1],
                "path": path,
                "sha": f"{number:040}",
                "size": len(text.encode()),
                "download_url": f"https://raw.githubusercontent.com/octo/app/x/{path}?token=secret",
            }
            for number, (path, text) in enumerate(self.files.items())
        ]
        return httpx2.Response(200, json=entries)

    def _check(self, method: str, path: str, sent: dict[str, Any]) -> httpx2.Response:
        output = sent["output"]
        assert output["title"] and output["summary"]
        assert len(output["annotations"]) <= 50
        for note in output["annotations"]:
            assert 1 <= note["start_line"] <= note["end_line"]
        assert (sent["status"] == "completed") == ("conclusion" in sent)
        if method == "POST":
            assert path == "/repos/octo/app/check-runs"
            check: dict[str, Any] = {"id": 100 + len(self.checks), "app": APP_ID, "notes": []}
            self.checks.append(check)
        else:
            [check] = [c for c in self.checks if path == f"/repos/octo/app/check-runs/{c['id']}"]
        check |= {key: value for key, value in sent.items() if key != "output"}
        check |= {"title": output["title"], "summary": output["summary"]}
        check["notes"] += output["annotations"]
        return httpx2.Response(201 if method == "POST" else 200, json={"id": check["id"]})


def shown_check(check: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": check["id"],
        "name": check["name"],
        "status": check["status"],
        "app": {"id": int(check["app"])},
        "output": {"annotations_count": len(check["notes"])},
    }
