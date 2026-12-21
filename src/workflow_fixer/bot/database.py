"""Sets up the bot's database: first the tables, then who may do what with them.

    python -m workflow_fixer.bot.database

Each program gets a user of its own with only the rights it needs, so a stolen password opens as
little as possible. Only this command may change tables. Repeating it changes nothing.
"""

import logging
import os
from collections.abc import Mapping

import psycopg
from distributed_cloud_scheduler.config import Settings
from distributed_cloud_scheduler.migrate import migrate
from psycopg import sql
from pydantic import SecretStr, ValidationError
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from workflow_fixer.bot.ai_limits import TABLES as AI_TABLES
from workflow_fixer.bot.jobs import kind_of, settings_problems
from workflow_fixer.bot.messages import DATABASE_VARIABLE

# Saving a job also writes a line into dispatch_outbox and reads it back. It belongs to another way
# of using the scheduler, and nobody here needs it.
_SAVE_JOBS = ("SELECT, INSERT ON jobs", "SELECT, INSERT ON dispatch_outbox")

# User -> all that this user may do.
RIGHTS = {
    "website": _SAVE_JOBS,
    "lookout": _SAVE_JOBS,
    # INSERT, because after a scan the worker saves a job for each file that it may repair.
    "worker": (
        "SELECT, INSERT, UPDATE ON jobs",
        "SELECT, INSERT, UPDATE ON job_attempts",
        "SELECT, INSERT ON dispatch_outbox",
        # The AI's limits: read the switch, count calls, keep answers. Never change the switch.
        "SELECT ON ai_switch",
        "SELECT, INSERT, UPDATE ON ai_calls",
        "SELECT, INSERT ON ai_answers",
    ),
    # KEDA decides when the worker starts. It only counts, so it sees no project and no report.
    "keda": ("SELECT (status, ready_at, next_attempt_at, lease_expires_at) ON jobs",),
}

# The programs get a whole address with the password in it, KEDA only wants the password.
ADDRESS_VARIABLES = {
    "website": "WEBSITE_DATABASE_URL",
    "lookout": "LOOKOUT_DATABASE_URL",
    "worker": "WORKER_DATABASE_URL",
}
KEDA_PASSWORD_VARIABLE = "KEDA_DATABASE_PASSWORD"

SHORTEST_PASSWORD = 32

_log = logging.getLogger(__name__)


class InvalidSetup(Exception):
    """A setting can't be used. The message names it, but never shows its value."""


def passwords(variables: Mapping[str, str]) -> dict[str, str]:
    """User -> password, from the settings of the programs that use them."""
    found = {}
    for user, name in ADDRESS_VARIABLES.items():
        try:
            address = make_url(variables.get(name, ""))
        except (ArgumentError, ValueError):
            raise InvalidSetup(f"{name} is missing or not an address") from None
        if address.username != user:
            raise InvalidSetup(f"{name} must belong to the user {user}")
        found[user] = address.password or ""
    found["keda"] = variables.get(KEDA_PASSWORD_VARIABLE, "")
    for user, password in found.items():
        # Every service in Azure can reach the database, so the passwords are its real protection.
        if len(password) < SHORTEST_PASSWORD:
            raise InvalidSetup(f"the password of {user} is missing or too short")
    if len(set(found.values())) != len(found):
        raise InvalidSetup("every user needs a password of its own")
    return found


def set_up(settings: Settings, users: Mapping[str, str]) -> str:
    """Bring the tables to the newest version, then the users to exactly RIGHTS."""
    version = migrate(settings)  # the scheduler's tables
    address = make_url(settings.database_url.get_secret_value()).set(drivername="postgresql")
    # One transaction: either all users are right afterwards, or nothing has changed.
    with psycopg.connect(address.render_as_string(hide_password=False)) as connection:
        connection.execute(AI_TABLES)  # our own
        _let_nobody_in(connection)
        for user, password in users.items():
            _set_up_user(connection, user, password)
    return version


def _let_nobody_in(connection: psycopg.Connection) -> None:
    """Without this, PostgreSQL lets every user connect and make temporary tables."""
    database = sql.Identifier(connection.info.dbname)
    connection.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(database))


def _set_up_user(connection: psycopg.Connection, user: str, password: str) -> None:
    name = sql.Identifier(user)
    exists = connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [user]).fetchone()
    if not exists:
        connection.execute(sql.SQL("CREATE ROLE {} LOGIN").format(name))
    # Scrambled here, so the password itself can't show up in the database's log.
    scrambled = connection.pgconn.encrypt_password(
        password.encode(), user.encode(), b"scram-sha-256"
    )
    connection.execute(
        sql.SQL("ALTER ROLE {} PASSWORD {}").format(name, sql.Literal(scrambled.decode()))
    )
    # First take everything away, so a right that RIGHTS no longer names is really gone.
    connection.execute(sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {}").format(name))
    database = sql.Identifier(connection.info.dbname)
    connection.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(database, name))
    for right in RIGHTS[user]:
        connection.execute(sql.SQL("GRANT {} TO {}").format(sql.SQL(right), name))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        users = passwords(os.environ)
        address = SecretStr(os.environ.get(DATABASE_VARIABLE, ""))
        version = set_up(Settings(database_url=address, _env_file=None), users)
    except InvalidSetup as error:
        _log.error("The database can't be set up: %s", error)
    except ValidationError as error:
        _log.error("The database can't be set up: %s", settings_problems(error))
    except Exception as error:
        _log.error("The database can't be set up: %s", kind_of(error))
    else:
        _log.info("The tables are at version %s. Users: %s.", version, ", ".join(users))
        return
    raise SystemExit(1)


if __name__ == "__main__":
    main()
