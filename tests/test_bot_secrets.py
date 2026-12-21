"""The tool that puts the secrets into Azure, with made-up programs. Nothing leaves the computer."""

import re
import runpy
import sys
from pathlib import Path
from typing import Any

import pytest

TOOL = runpy.run_path(str(Path(__file__).parents[1] / "tools" / "bot_secrets.py"))
KEY = b"-----BEGIN RSA PRIVATE KEY-----\nmade-up\n-----END RSA PRIVATE KEY-----\n"


class Programs:
    def __init__(self, vaults: bytes = b"madeup\r\n") -> None:
        self.vaults = vaults
        self.saved: dict[str, bytes] = {}
        self.files: list[Path] = []
        self.clipboard: bytes | None = None
        self.commands: list[list[str]] = []

    def __call__(self, command: list[str], text: bytes | None) -> bytes:
        self.commands.append(command)
        if command == ["clip"]:
            self.clipboard = text
            return b""
        if command[:3] == ["az", "keyvault", "list"]:
            return self.vaults
        assert command[:4] == ["az", "keyvault", "secret", "set"]
        assert command[-2:] == ["--output", "none"]  # otherwise the answer contains the secret
        options = dict(zip(command[4::2], command[5::2], strict=True))
        assert options["--vault-name"] == "madeup"
        self.files.append(Path(options["--file"]))
        self.saved[options["--name"]] = self.files[-1].read_bytes()
        return b""


def test_the_key_goes_into_the_vault_unchanged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    file = tmp_path / "bot.pem"
    file.write_bytes(KEY)
    programs = Programs()
    TOOL["main"](["key", str(file)], programs)
    assert programs.saved == {"app-key": KEY}
    printed = capsys.readouterr()
    assert "made-up" not in printed.out + printed.err + str(programs.commands)


@pytest.mark.parametrize("content", [b"private nonsense", b"-----BEGIN CERTIFICATE-----", None])
def test_another_file_is_not_sent(tmp_path: Path, content: bytes | None) -> None:
    file = tmp_path / "file"
    if content is not None:
        file.write_bytes(content)
    programs = Programs()
    with pytest.raises(SystemExit) as stopped:
        TOOL["main"](["key", str(file)], programs)
    assert programs.commands == []
    assert "nonsense" not in str(stopped.value)


def test_azure_and_the_clipboard_get_the_same_new_secret(
    capsys: pytest.CaptureFixture[str],
) -> None:
    first, second = Programs(), Programs()
    TOOL["main"](["webhook"], first)
    TOOL["main"](["webhook"], second)
    secret = first.saved["webhook-secret"]
    assert re.fullmatch(rb"[0-9a-f]{64}", secret)
    assert first.clipboard == secret
    assert second.clipboard != secret
    assert not first.files[0].exists()
    printed = capsys.readouterr()
    assert secret.decode() not in printed.out + printed.err + str(first.commands)


@pytest.mark.parametrize("vaults", [b"", b"one\ntwo\n"])
def test_without_exactly_one_vault_nothing_is_sent(vaults: bytes) -> None:
    programs = Programs(vaults)
    with pytest.raises(SystemExit, match="Expected one vault"):
        TOOL["main"](["webhook"], programs)
    assert programs.saved == {}
    assert programs.clipboard is None


def test_a_refusal_does_not_show_what_the_program_said(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run: Any = TOOL["run_program"]
    program = "import sys; print('private'); print('private', file=sys.stderr); sys.exit(3)"
    with pytest.raises(SystemExit) as stopped:
        run([sys.executable, "-c", program], None)
    assert "exit code 3" in str(stopped.value)
    assert "private" not in str(stopped.value)


GEMINI_KEY = "AIza" + "m4de-up_" * 4 + "abc"


def test_the_gemini_key_is_asked_hidden_and_never_shown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    programs, local = Programs(), tmp_path / "folder" / "gemini-key"
    questions: list[str] = []

    def ask(question: str) -> str:
        questions.append(question)
        return f"  {GEMINI_KEY}\n"

    print(TOOL["put_gemini_key"](programs, ask, local))

    assert programs.saved == {"gemini-key": GEMINI_KEY.encode()}
    assert local.read_text(encoding="ascii") == GEMINI_KEY
    assert not programs.files[0].exists()
    assert "hidden" in questions[0]
    printed = capsys.readouterr()
    assert GEMINI_KEY not in printed.out + printed.err + str(programs.commands)
    assert "Only the worker" in printed.out


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ("", "Nothing arrived"),
        ("   ", "Nothing arrived"),
        ("\x16", "Paste with a right click"),
        ("AIza" + "x" * 30 + "\x16", "Paste with a right click"),
        ("AIza" + "x" * 30 + " more", "spaces inside"),
        ("AIza" + "x" * 30 + "é", "accents"),
        ("AIza short", "spaces inside"),
        ("AIzashort", "9 characters long"),
    ],
)
def test_something_else_than_a_gemini_key_is_not_saved(
    tmp_path: Path, answer: str, reason: str
) -> None:
    programs, local = Programs(), tmp_path / "gemini-key"
    with pytest.raises(SystemExit, match="Nothing was saved") as stopped:
        TOOL["put_gemini_key"](programs, lambda _: answer, local)
    assert programs.commands == [] and not local.exists()
    assert reason in str(stopped.value)
    assert "x" * 30 not in str(stopped.value)  # no part of the key is shown


def test_a_key_with_other_signs_is_taken(tmp_path: Path) -> None:
    programs, key = Programs(), "AQ.Ab8RN6" + "k" * 40
    TOOL["put_gemini_key"](programs, lambda _: key, tmp_path / "gemini-key")
    assert programs.saved == {"gemini-key": key.encode()}
