"""The database's users with made-up passwords, as bot/database.py sets them up."""

from workflow_fixer.bot.database import RIGHTS

USERS = {user: f"made-up-password-of-{user}".ljust(40, "x") for user in RIGHTS}
