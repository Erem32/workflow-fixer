"""Puts the bot's secrets into Azure's vault. Start it yourself, so that nobody else sees them.

    python tools/bot_secrets.py key <file>    the GitHub App's private key
    python tools/bot_secrets.py webhook       makes a new webhook secret and copies it, so that you
                                              can paste it at GitHub
    python tools/bot_secrets.py gemini        asks for the Gemini key without showing it, and puts
                                              it into the vault and into a file on this computer,
                                              for tests with the real Gemini

It never prints a secret, and never puts one into a command, where other programs could read it.
"""

import getpass
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from secrets import token_hex

GROUP = "workflow-fixer"
# The same place the real tests read it from.
LOCAL_GEMINI_KEY = Path.home() / ".workflow-fixer" / "gemini-key"
# Visible characters without spaces. Google doesn't promise more about its keys.
_GEMINI_KEY = re.compile(r"[!-~]{20,300}")

Run = Callable[[list[str], bytes | None], bytes]
Ask = Callable[[str], str]


def put_key(file: Path, run: Run) -> str:
    try:
        start = file.read_bytes()[:100]
    except OSError:
        raise SystemExit("This file can't be read.") from None
    if not (start.startswith(b"-----BEGIN ") and b"PRIVATE KEY-----" in start):
        raise SystemExit("This file isn't a private key from GitHub. Nothing was sent.")
    _save("app-key", file, run)
    return "The key is in Azure's vault. Only the worker and the lookout can read it."


def put_webhook_secret(run: Run) -> str:
    secret = token_hex(32)
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder, "secret")
        file.write_text(secret, encoding="ascii")  # without a line break, or it wouldn't fit
        _save("webhook-secret", file, run)
    run(["clip"], secret.encode("ascii"))
    return (
        "The webhook secret is in Azure's vault and in your clipboard.\n"
        "Paste it at GitHub now. Then copy any other text, so that it is gone from the clipboard."
    )


def put_gemini_key(run: Run, ask: Ask, local: Path = LOCAL_GEMINI_KEY) -> str:
    key = ask("Paste the Gemini key (it stays hidden, paste with a right click) and press Enter: ")
    key = key.strip()
    if not _GEMINI_KEY.fullmatch(key):
        raise SystemExit(f"{_what_is_wrong(key)} Nothing was saved.")
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder, "secret")
        file.write_text(key, encoding="ascii")
        _save("gemini-key", file, run)
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_text(key, encoding="ascii")
    return (
        "The Gemini key is in Azure's vault. Only the worker can read it.\n"
        f"It is also in {local}, for tests with the real Gemini on this computer."
    )


def _what_is_wrong(key: str) -> str:
    """Says what kind of problem it is, without showing any part of the key."""
    if not key:
        return "Nothing arrived."
    if any(ord(character) < 32 or ord(character) == 127 for character in key):
        return (
            "A control character arrived instead of the key: Ctrl+V doesn't paste in hidden "
            "input here. Paste with a right click instead."
        )
    if any(character.isspace() for character in key):
        return "The text has spaces inside, so it is more than the key."
    if not key.isascii():
        return "The text has characters that a key doesn't have, such as letters with accents."
    return f"The text is {len(key)} characters long. A key has between 20 and 300."


def _save(name: str, file: Path, run: Run) -> None:
    vaults = run(
        ["az", "keyvault", "list", "--resource-group", GROUP, "--query", "[].name", "-o", "tsv"],
        None,
    )
    names = vaults.decode().split()
    if len(names) != 1:
        raise SystemExit(f"Expected one vault in the group {GROUP}, found {len(names)}.")
    command = ["az", "keyvault", "secret", "set", "--vault-name", names[0], "--name", name]
    # `--output none`: otherwise `az` answers with the secret.
    run([*command, "--file", str(file), "--encoding", "utf-8", "--output", "none"], None)


def run_program(command: list[str], text: bytes | None) -> bytes:
    program = shutil.which(command[0])
    if program is None:
        raise SystemExit(f"The program {command[0]} isn't installed.")
    done = subprocess.run([program, *command[1:]], input=text, capture_output=True)
    if done.returncode:
        # Not its message: nobody promises that it is free of the secret.
        raise SystemExit(f"{command[0]} refused (exit code {done.returncode}). Nothing was shown.")
    return done.stdout


def main(arguments: list[str], run: Run = run_program, ask: Ask = getpass.getpass) -> None:
    match arguments:
        case ["key", file]:
            print(put_key(Path(file), run))
        case ["webhook"]:
            print(put_webhook_secret(run))
        case ["gemini"]:
            print(put_gemini_key(run, ask))
        case _:
            raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
