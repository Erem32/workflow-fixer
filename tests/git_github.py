"""A made-up GitHub with a real history: files, commits, branches and pull requests.

It refuses what the real one refuses: a pass without the needed right, a second branch with the
same name, a change that would lose commits, a second open pull request from the same branch. And it
fails the test if the bot does something that it must never do.
"""

import base64
import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx2
from private_github import BOT, PrivateGitHub, shown_check

PROJECT = "/repos/octo/app"
FOLDER = ".github/workflows"
OWNER = "octo"
OTHER = "somebody"


class Stopped(BaseException):
    """The worker is gone. Like a real end, no `except Exception` can catch it."""


@dataclass
class Commit:
    tree: str
    parents: list[str]
    message: str
    author: str
    signed: bool


@dataclass
class Pull:
    number: int
    branch: str
    title: str
    body: str
    user: str
    head: str
    state: str = "open"
    merged: bool = False


@dataclass
class _History:
    blobs: dict[str, bytes] = field(default_factory=dict)
    trees: dict[str, dict[str, tuple[str, str]]] = field(default_factory=dict)  # name: mode, number
    commits: dict[str, Commit] = field(default_factory=dict)


def _number(kind: str, content: bytes) -> str:
    return hashlib.sha1(b"%s %d\0" % (kind.encode(), len(content)) + content).hexdigest()


class GitGitHub(PrivateGitHub):
    def __init__(self, key: Any, files: dict[str, str]) -> None:
        super().__init__(key)
        self.history = _History()
        self.app_rights = {
            "contents": "write",
            "checks": "write",
            "pull_requests": "write",
            "workflows": "write",
        }
        self.passes: dict[str, dict[str, str]] = {}
        self.branches: dict[str, str] = {}
        self.pulls: list[Pull] = []
        self.tags = {"actions/checkout@v4": "4" * 40, "octo/tool@v1": "7" * 40}
        self.filters_pulls = True
        self.writes: list[str] = []
        # Stop at the write with this number, before GitHub does it or just after it.
        self.stop_at: int | None = None
        self.stop_after = False
        # Called with each write before it is done, for somebody who changes something meanwhile.
        self.meanwhile: dict[str, Any] = {}
        self.push(files, "start")

    # What people do

    def push(self, files: Mapping[str, str | None], message: str, branch: str = "main") -> str:
        """Change files on a branch by hand. None deletes one."""
        before = self.branches.get(branch)
        now = self.files_of(before) if before else {}
        for path, text in files.items():
            if text is None:
                del now[path]
            else:
                now[path] = ("100644", self._blob(text.encode()))
        parents = [before] if before else []
        commit = self._commit(Commit(self._tree(now), parents, message, OTHER, False))
        self._set(branch, commit)
        return commit

    def merge(self, pull: Pull, *, squash: bool = False, delete_branch: bool = False) -> None:
        main, head = self.branches["main"], self.branches[pull.branch]
        base = self._shared(main, head)
        old, theirs, ours = self.files_of(base), self.files_of(head), self.files_of(main)
        changed = {p: theirs.get(p) for p in old | theirs if old.get(p) != theirs.get(p)}
        assert all(ours.get(p) == old.get(p) for p in changed), "this would be a conflict"
        files = {p: e for p, e in (ours | changed).items() if e}
        parents = [main] if squash else [main, head]
        done = Commit(self._tree(files), parents, "Merge", OWNER, True)
        self._set("main", self._commit(done))
        pull.state, pull.merged = "closed", True
        if delete_branch:
            del self.branches[pull.branch]

    def text(self, branch: str, path: str) -> str:
        return self.history.blobs[self.files_of(self.branches[branch])[path][1]].decode()

    def changed_by(self, pull: Pull) -> dict[str, tuple[str | None, str | None]]:
        """What the pull request shows as its difference: path -> (before, after)."""
        head = self.branches[pull.branch]
        base = self._shared(self.branches["main"], head)
        old, new = self.files_of(base), self.files_of(head)

        def content(entry: tuple[str, str] | None) -> str | None:
            return self.history.blobs[entry[1]].decode() if entry else None

        return {
            path: (content(old.get(path)), content(new.get(path)))
            for path in sorted(old | new)
            if old.get(path) != new.get(path)
        }

    # Git

    def files_of(self, commit: str) -> dict[str, tuple[str, str]]:
        def walk(tree: str, above: str) -> dict[str, tuple[str, str]]:
            found: dict[str, tuple[str, str]] = {}
            for name, (mode, number) in self.history.trees[tree].items():
                if mode == "040000":
                    found |= walk(number, f"{above}{name}/")
                else:
                    found[above + name] = (mode, number)
            return found

        return walk(self.history.commits[commit].tree, "")

    def _blob(self, content: bytes) -> str:
        number = _number("blob", content)
        self.history.blobs[number] = content
        return number

    def _tree(self, files: dict[str, tuple[str, str]]) -> str:
        here: dict[str, tuple[str, str]] = {}
        folders: dict[str, dict[str, tuple[str, str]]] = {}
        for path, entry in files.items():
            first, slash, rest = path.partition("/")
            if slash:
                folders.setdefault(first, {})[rest] = entry
            else:
                here[first] = entry
        here |= {name: ("040000", self._tree(inside)) for name, inside in folders.items()}
        number = _number("tree", json.dumps(here, sort_keys=True).encode())
        self.history.trees[number] = here
        return number

    def _commit(self, commit: Commit) -> str:
        # Each commit gets its own number, also one with the same content a second later.
        count = len(self.history.commits)
        number = _number("commit", f"{count} {commit}".encode())
        self.history.commits[number] = commit
        return number

    def _above(self, commit: str) -> set[str]:
        found, left = set(), [commit]
        while left:
            if (one := left.pop()) not in found:
                found.add(one)
                left += self.history.commits[one].parents
        return found

    def _shared(self, one: str, other: str) -> str:
        """The newest commit that both contain."""
        both = self._above(one) & self._above(other)
        return max(both, key=lambda commit: len(self._above(commit)))

    def _set(self, branch: str, commit: str) -> None:
        self.branches[branch] = commit
        for pull in self.pulls:
            if pull.branch == branch and pull.state == "open":
                pull.head = commit

    # What GitHub answers

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        method, path = request.method, request.url.path
        assert request.url.host == "api.github.com"
        if method == "GET" or path.startswith("/app/") or "check-runs" in path:
            self.requests.append((method, path))
            if (answer := self.interrupt(method, path)) is not None:
                return answer
            return self._read(request, method, path)
        kind = f"{method} {re.sub(r'(?<=pulls/)[0-9]+|(?<=refs/)heads/.*', 'x', path)}"
        if action := self.meanwhile.pop(kind.removeprefix(f"{method} {PROJECT}"), None):
            action()
        number = len(self.writes)
        self.writes.append(kind)
        if number == self.stop_at and not self.stop_after:
            raise Stopped
        if (answer := self.interrupt(method, path)) is None:
            answer = self._change(request, method, path.removeprefix(PROJECT))
        if number == self.stop_at:
            raise Stopped
        return answer

    def _rights(self, request: httpx2.Request) -> dict[str, str] | None:
        return self.passes.get(request.headers.get("authorization", "").removeprefix("Bearer "))

    def _read(self, request: httpx2.Request, method: str, path: str) -> httpx2.Response:
        access = request.headers.get("authorization", "").removeprefix("Bearer ")
        if path == f"{PROJECT}/installation" or path.startswith("/app/"):
            answer = self._sign_in(method, path, access, request.content)
            if answer.status_code != 201:
                return answer
            assert self.rights["repositories"] == ["app"]
            wanted = self.rights["permissions"]
            if any(self.app_rights.get(r) not in {level, "write"} for r, level in wanted.items()):
                return httpx2.Response(422)
            new = f"ghs_pass{len(self.passes)}"
            self.passes[new] = wanted
            return httpx2.Response(201, json={"token": new})
        rights = self._rights(request)
        if rights is None:
            return httpx2.Response(401 if access else 404)
        if other := re.fullmatch(r"/repos/([^/]+/[^/]+)/git/ref/tags/(.+)", path):
            commit = self.tags.get(f"{other[1]}@{other[2]}")
            target = {"object": {"type": "commit", "sha": commit}}
            return httpx2.Response(200, json=target) if commit else httpx2.Response(404)
        if not path.startswith(PROJECT):
            return httpx2.Response(404)
        if "check-runs" in path:
            assert "checks" in rights
            if method == "GET":
                commit = path.split("/")[-2]
                here = [shown_check(c) for c in self.checks if c["head_sha"] == commit]
                return httpx2.Response(200, json={"check_runs": here})
            return self._check(method, path, json.loads(request.content))
        return self._show(path.removeprefix(PROJECT), dict(request.url.params), rights, request)

    def _show(
        self, path: str, asked: dict[str, str], rights: dict[str, str], request: httpx2.Request
    ) -> httpx2.Response:
        git = self.history
        if path == "/pulls":
            assert "pull_requests" in rights
            assert asked["state"] == "all"
            branch = asked["head"].removeprefix(f"{OWNER}:")
            found = [
                self._pull(pull)
                for pull in reversed(self.pulls)
                if pull.branch == branch or not self.filters_pulls
            ]
            return httpx2.Response(200, json=found)
        assert "contents" in rights
        if path == "":
            return httpx2.Response(200, json={"default_branch": "main"})
        if path == "/commits":
            return httpx2.Response(200, json=[self._shown(self.branches["main"])])
        if path == "/contents/.github/workflows":
            return self._listing(asked["ref"])
        kind, _, number = path.removeprefix("/git").rpartition("/")
        if path.startswith("/git/ref/heads/"):
            commit = self.branches.get(path.removeprefix("/git/ref/heads/"))
            if commit is None:
                return httpx2.Response(404)
            return httpx2.Response(200, json={"object": {"type": "commit", "sha": commit}})
        if kind == "/commits" and number in git.commits:
            return httpx2.Response(200, json=self._shown(number))
        if kind == "/trees" and number in git.trees:
            entries = [
                {
                    "path": name,
                    "mode": mode,
                    "type": {"040000": "tree", "160000": "commit"}.get(mode, "blob"),
                    "sha": sha,
                }
                for name, (mode, sha) in git.trees[number].items()
            ]
            return httpx2.Response(200, json={"tree": entries, "truncated": False})
        if kind == "/blobs" and number in git.blobs:
            assert request.headers["accept"] == "application/vnd.github.raw+json"
            return httpx2.Response(200, content=git.blobs[number])
        return httpx2.Response(404)

    def _listing(self, commit: str) -> httpx2.Response:
        entries = [
            {
                "name": path.rsplit("/", 1)[-1],
                "path": path,
                "sha": sha,
                "size": len(self.history.blobs[sha]),
                "download_url": "https://raw.githubusercontent.com/x",
            }
            for path, (_, sha) in self.files_of(commit).items()
            if path.startswith(FOLDER + "/")
        ]
        return httpx2.Response(200, json=entries)

    def _shown(self, number: str) -> dict[str, Any]:
        commit = self.history.commits[number]
        return {
            "sha": number,
            "commit": {
                "tree": {"sha": commit.tree},
                "verification": {"verified": commit.signed},
            },
            "author": {"login": commit.author},
            "committer": {"login": "web-flow" if commit.signed else commit.author},
        }

    def _pull(self, pull: Pull) -> dict[str, Any]:
        return {
            "number": pull.number,
            "state": pull.state,
            "merged_at": "2026-12-20T12:00:00Z" if pull.merged else None,
            "user": {"login": pull.user},
            "head": {"ref": pull.branch, "sha": pull.head},
            "title": pull.title,
            "body": pull.body,
        }

    def _change(self, request: httpx2.Request, method: str, path: str) -> httpx2.Response:
        rights = self._rights(request) or {}
        needed = "pull_requests" if path.startswith("/pulls") else "contents"
        if rights.get(needed) != "write":
            return httpx2.Response(403)
        sent = json.loads(request.content)
        match method, path:
            case "POST", "/git/blobs":
                assert sent["encoding"] == "base64"
                return _made({"sha": self._blob(base64.b64decode(sent["content"]))})
            case "POST", "/git/trees":
                return _made({"sha": self._new_tree(sent)})
            case "POST", "/git/commits":
                assert set(sent) == {"message", "tree", "parents"}  # no name of somebody else
                assert sent["tree"] in self.history.trees
                assert all(parent in self.history.commits for parent in sent["parents"])
                new = Commit(sent["tree"], sent["parents"], sent["message"], BOT, True)
                return _made({"sha": self._commit(new)})
            case "POST", "/git/refs":
                branch = sent["ref"].removeprefix("refs/heads/")
                return self._move(branch, sent["sha"], rights, new=True)
            case "PATCH", _ if path.startswith("/git/refs/heads/"):
                assert sent.get("force") is False
                branch = path.removeprefix("/git/refs/heads/")
                return self._move(branch, sent["sha"], rights, new=False)
            case "POST", "/pulls":
                return self._open(sent)
            case "PATCH", _ if found := re.fullmatch(r"/pulls/(\d+)", path):
                assert set(sent) == {"title", "body"}  # never closes or opens one
                pull = self.pulls[int(found[1]) - 1]
                pull.title, pull.body = sent["title"], sent["body"]
                return httpx2.Response(200, json=self._pull(pull))
        raise AssertionError(f"the bot must never do this: {method} {path}")

    def _new_tree(self, sent: dict[str, Any]) -> str:
        [entry] = sent["tree"]  # one file and no more
        assert re.fullmatch(re.escape(FOLDER) + r"/[^/]+\.ya?ml", entry["path"])
        assert entry["sha"] in self.history.blobs
        files: dict[str, tuple[str, str]] = {}

        def walk(tree: str, above: str) -> None:
            for name, (mode, number) in self.history.trees[tree].items():
                if mode == "040000":
                    walk(number, f"{above}{name}/")
                else:
                    files[above + name] = (mode, number)

        walk(sent["base_tree"], "")
        return self._tree(files | {entry["path"]: (entry["mode"], entry["sha"])})

    def _move(
        self, branch: str, commit: str, rights: dict[str, str], *, new: bool
    ) -> httpx2.Response:
        assert branch.startswith("workflow-fixer/"), f"the bot must never write to {branch}"
        assert "[skip ci]" in self.history.commits[commit].message
        if rights.get("workflows") != "write":
            return httpx2.Response(403)
        if new == (branch in self.branches):
            return httpx2.Response(422, json={"message": "Reference already exists"})
        if not new and self.branches[branch] not in self._above(commit):
            return httpx2.Response(422, json={"message": "Update is not a fast forward"})
        self._set(branch, commit)
        return httpx2.Response(201 if new else 200, json={"ref": f"refs/heads/{branch}"})

    def _open(self, sent: dict[str, Any]) -> httpx2.Response:
        assert set(sent) == {"title", "body", "head", "base"}
        branch = sent["head"]
        assert sent["base"] == "main"
        if branch not in self.branches:
            return httpx2.Response(422)
        head = self.branches[branch]
        if head in self._above(self.branches["main"]):
            return httpx2.Response(422, json={"message": "No commits between main and x"})
        if any(pull.branch == branch and pull.state == "open" for pull in self.pulls):
            return httpx2.Response(422, json={"message": "A pull request already exists"})
        new = Pull(len(self.pulls) + 1, branch, sent["title"], sent["body"], BOT, head)
        self.pulls.append(new)
        return _made(self._pull(new))


def _made(answer: dict[str, Any]) -> httpx2.Response:
    return httpx2.Response(201, json=answer)
