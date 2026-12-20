from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest
from typer.testing import CliRunner

from backend.cli import app, render_env, render_openapi
from backend.core.settings import Settings

runner = CliRunner()

TEMPLATE = """# comment
POSTGRES_USER=youagent
POSTGRES_PASSWORD=change-me
REDIS_PASSWORD=change-me
GARAGE_RPC_SECRET=change-me
GARAGE_ADMIN_TOKEN=change-me
GARAGE_METRICS_TOKEN=change-me
YOUAGENT_S3_ACCESS_KEY_ID=change-me
YOUAGENT_S3_SECRET_ACCESS_KEY=change-me
UNKNOWN_SECRET=change-me
"""


def _parse(text: str) -> dict[str, str]:
    pairs = (line.split("=", 1) for line in text.splitlines() if "=" in line)
    return dict(pairs)


def test_render_env_generates_every_known_secret() -> None:
    values = _parse(render_env(TEMPLATE))
    assert values["POSTGRES_USER"] == "youagent"
    assert values["UNKNOWN_SECRET"] == "change-me"  # never guessed
    for key in ("POSTGRES_PASSWORD", "REDIS_PASSWORD", "GARAGE_ADMIN_TOKEN"):
        assert values[key] != "change-me"
        assert len(values[key]) >= 32
    assert len(values["GARAGE_RPC_SECRET"]) == 64
    int(values["GARAGE_RPC_SECRET"], 16)
    assert values["YOUAGENT_S3_ACCESS_KEY_ID"].startswith("GK")
    assert len(values["YOUAGENT_S3_ACCESS_KEY_ID"]) == 34
    assert render_env(TEMPLATE) != render_env(TEMPLATE)


def test_init_env_writes_private_file_and_never_overwrites(tmp_path: Path) -> None:
    template, output = tmp_path / "example", tmp_path / ".env"
    template.write_text(TEMPLATE)
    args = ["init-env", "--template", str(template), "--output", str(output)]

    first = runner.invoke(app, args)
    assert first.exit_code == 0, first.output
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    content = output.read_text()
    assert "POSTGRES_PASSWORD=change-me" not in content
    assert _parse(content)["POSTGRES_PASSWORD"] not in first.output  # secrets never echoed

    second = runner.invoke(app, args)
    assert second.exit_code == 1
    assert "refusing to overwrite" in second.output
    assert output.read_text() == content


def test_check_config_reports_problems_without_values(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)  # no .env here
    for key in (
        "POSTGRES_PASSWORD",
        "REDIS_PASSWORD",
        "YOUAGENT_S3_ACCESS_KEY_ID",
        "YOUAGENT_S3_SECRET_ACCESS_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("POSTGRES_PASSWORD", "change-me")
    result = runner.invoke(app, ["check-config"])
    assert result.exit_code == 1
    assert "Configuration is invalid" in result.output
    assert "REDIS_PASSWORD" in result.output


def test_check_config_ok(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("POSTGRES_PASSWORD", "a-real-password")
    monkeypatch.setenv("REDIS_PASSWORD", "another-real-one")
    monkeypatch.setenv("YOUAGENT_S3_ACCESS_KEY_ID", "GKabc")
    monkeypatch.setenv("YOUAGENT_S3_SECRET_ACCESS_KEY", "s3-secret-value")
    result = runner.invoke(app, ["check-config"])
    assert result.exit_code == 0, result.output
    assert "Configuration OK (environment=test, live_mode=False)" in result.output
    assert "a-real-password" not in result.output


def _settings_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("POSTGRES_PASSWORD", "a-real-password")
    monkeypatch.setenv("REDIS_PASSWORD", "another-real-one")
    monkeypatch.setenv("YOUAGENT_S3_ACCESS_KEY_ID", "GKabc")
    monkeypatch.setenv("YOUAGENT_S3_SECRET_ACCESS_KEY", "s3-secret-value")


def test_openapi_export_is_stable_and_complete(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _settings_env(monkeypatch, tmp_path)
    first = render_openapi(Settings())
    assert first == render_openapi(Settings())  # byte-identical: safe for a drift check
    assert first.endswith("}\n")
    document = json.loads(first)
    paths = document["paths"]
    for path in ("/api/v1/auth/login", "/api/v1/assistant/parse", "/api/v1/runs/{run_id}/cancel"):
        assert path in paths
    assert "a-real-password" not in first
    assert "s3-secret-value" not in first


def test_openapi_command_writes_the_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _settings_env(monkeypatch, tmp_path)
    monkeypatch.setattr("backend.cli.get_settings", Settings)
    target = tmp_path / "out" / "openapi.json"
    result = runner.invoke(app, ["openapi", "--output", str(target)])
    assert result.exit_code == 0, result.output
    assert target.read_text(encoding="utf-8").startswith("{")
    printed = runner.invoke(app, ["openapi"])
    assert printed.exit_code == 0
    assert printed.stdout == target.read_text(encoding="utf-8")
