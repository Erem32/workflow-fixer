"""Starts nothing: it only reads who gets which secret in compose.yaml."""

from pathlib import Path

import yaml

ROOT = Path(__file__).parents[1]
SERVICES = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))["services"]


def test_only_the_worker_gets_the_private_key() -> None:
    assert {name for name, service in SERVICES.items() if "secrets" in service} == {"worker"}
    assert {name for name, service in SERVICES.items() if "APP_" in str(service)} == {"worker"}


def test_the_example_settings_contain_no_key() -> None:
    lines = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    assert "WORKFLOW_FIXER_APP_ID=" in lines
    assert "WORKFLOW_FIXER_APP_KEY_FILE=" in lines
