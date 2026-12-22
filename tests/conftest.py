"""A real PostgreSQL for the tests that save jobs, a made-up GitHub, and no real Gemini.

README.md says how to start the database.
"""

import os
from collections.abc import Callable, Iterator
from typing import Any

import httpx2
import pytest
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey, generate_private_key
from database_users import USERS
from distributed_cloud_scheduler.config import Settings
from distributed_cloud_scheduler.migrate import migrate
from git_github import GitGitHub
from google import genai
from private_github import APP_ID, PrivateGitHub
from pydantic import SecretStr
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from workflow_fixer.bot import worker
from workflow_fixer.bot.ai_limits import Pace
from workflow_fixer.bot.database import RIGHTS, set_up
from workflow_fixer.bot.github_app import GitHubApp
from workflow_fixer.github_files import connection


@pytest.fixture(autouse=True)
def no_real_gemini(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hide every real key, and make Google's client fail, so no test can ask the real Gemini."""
    for name in ("GEMINI_API_KEY", "GEMINI_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)

    def refuse(**options: Any) -> None:
        raise AssertionError("a test tried to reach the real Gemini")

    monkeypatch.setattr(genai, "Client", refuse)
    # The made-up Gemini has no limit per minute, so nobody has to wait for it.
    monkeypatch.setattr(worker, "_PACE", Pace(seconds=0))


@pytest.fixture(scope="session")
def _migrated_database() -> str:
    address = os.environ.get("TEST_DATABASE_URL", "")
    if not address:
        if os.environ.get("CI"):
            pytest.fail("CI must run the database tests, but TEST_DATABASE_URL is missing")
        pytest.skip("needs a PostgreSQL in TEST_DATABASE_URL, see docs/setup.md")
    # The tests empty the tables, so they refuse a database that could be a real one.
    if not (make_url(address).database or "").endswith("_test"):
        pytest.fail("the name of the database in TEST_DATABASE_URL must end in _test")
    migrate(Settings(database_url=SecretStr(address), _env_file=None))
    return address


@pytest.fixture
def database_url(_migrated_database: str) -> str:
    """The address of a database without any jobs."""
    _run(_migrated_database, "TRUNCATE jobs CASCADE")
    return _migrated_database


@pytest.fixture
def sql(database_url: str) -> Callable[[str], list[dict[str, object]]]:
    """Runs one command in that database and returns its rows."""
    return lambda command: _run(database_url, command)


@pytest.fixture
def address_of(
    database_url: str, sql: Callable[[str], list[dict[str, object]]]
) -> Iterator[Callable[[str], str]]:
    """The database with its users. Gives the address for each of them."""
    set_up(Settings(database_url=SecretStr(database_url), _env_file=None), USERS)

    def address(user: str) -> str:
        url = make_url(database_url).set(username=user, password=USERS[user])
        return url.render_as_string(hide_password=False)

    yield address
    database = make_url(database_url).database
    for user in RIGHTS:
        sql(f"DROP OWNED BY {user}")
        sql(f"DROP ROLE {user}")
    sql(f'GRANT CONNECT, TEMPORARY ON DATABASE "{database}" TO PUBLIC')


def _run(address: str, command: str) -> list[dict[str, object]]:
    engine = create_engine(address)
    try:
        with engine.begin() as connection:
            result = connection.execute(text(command))
            return [dict(row) for row in result.mappings()] if result.returns_rows else []
    finally:
        engine.dispose()


@pytest.fixture(scope="session")
def key() -> RSAPrivateKey:
    """Made new for every run, so no private key lies in this project."""
    return generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def app(key: RSAPrivateKey) -> GitHubApp:
    return GitHubApp(APP_ID, key)


@pytest.fixture
def github(key: RSAPrivateKey, monkeypatch: pytest.MonkeyPatch) -> PrivateGitHub:
    """Every connection ends here instead of on the internet."""
    fake = PrivateGitHub(key)
    _instead_of_the_internet(fake, monkeypatch)
    return fake


@pytest.fixture
def git(key: RSAPrivateKey, monkeypatch: pytest.MonkeyPatch) -> GitGitHub:
    """The same, with a real history. Each test puts its own files into it."""
    fake = GitGitHub(key, {"README.md": "x"})
    _instead_of_the_internet(fake, monkeypatch)
    return fake


def _instead_of_the_internet(fake: PrivateGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    real = httpx2.AsyncClient

    def client(**settings: Any) -> httpx2.AsyncClient:
        settings["transport"] = fake
        return real(**settings)

    monkeypatch.setattr(httpx2, "AsyncClient", client)
    monkeypatch.setenv(connection.TOKEN_VARIABLE, "the_websites_own_token")
