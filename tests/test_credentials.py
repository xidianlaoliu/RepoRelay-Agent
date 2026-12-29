import os
from pathlib import Path

import pytest

from reporelay import credentials as vault
from reporelay.cli import main
from reporelay.provider import OpenAIModel


@pytest.fixture(autouse=True)
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in (
        "OPENAI_MODEL",
        "OPENAI_API_KEY",
        "OPENAI_LOG",
        "OPENAI_CUSTOM_HEADERS",
        "OPENAI_BASE_URL",
    ):
        monkeypatch.delenv(name, raising=False)


def fixture_key(letter="a"):
    return "sk-" + letter * 21


def test_save_rotate_status_and_env_precedence(capsys, monkeypatch):
    assert main(["auth"]) == 0
    assert '"configured":false' in capsys.readouterr().out
    vault.save(fixture_key())
    assert vault.location().parent.stat().st_mode & 0o777 == 0o700
    assert vault.location().stat().st_mode & 0o777 == 0o600
    source, key = vault.load()
    assert source == "private_file" and key.get_secret_value() == fixture_key()
    assert not os.getenv("OPENAI_API_KEY")
    assert fixture_key() not in repr(key)
    vault.save(fixture_key("b"))
    assert vault.load()[1].get_secret_value() == fixture_key("b")
    monkeypatch.setenv("OPENAI_API_KEY", fixture_key("c"))
    assert vault.load()[0] == "environment"
    assert main(["auth", "status"]) == 0
    out = capsys.readouterr()
    assert "sk-" not in out.out + out.err
    assert '"source":"environment"' in out.out


@pytest.mark.parametrize("name", ["OPENAI_LOG", "OPENAI_BASE_URL", "OPENAI_CUSTOM_HEADERS"])
def test_custom_endpoint_or_debug_logging_refused(name, monkeypatch):
    vault.save(fixture_key())
    monkeypatch.setenv(name, "https://offline.invalid")
    with pytest.raises(ValueError):
        OpenAIModel()


def test_refuse_unsafe_file(tmp_path):
    vault.save(fixture_key())
    p = vault.location()
    p.chmod(0o644)
    with pytest.raises(ValueError):
        vault.load()
    p.unlink()
    other = tmp_path / "other"
    other.write_text("private")
    p.symlink_to(other)
    with pytest.raises((OSError, ValueError)):
        vault.load()
    with pytest.raises(ValueError):
        vault.save(fixture_key())
    assert other.read_text() == "private"


def test_does_not_discover_project_config(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path(".env").write_text("OPENAI_API_KEY=" + fixture_key())
    assert vault.load() == ("missing", None)
    with pytest.raises(ValueError):
        OpenAIModel()


def test_credential_file_is_never_executed(tmp_path):
    vault.save(fixture_key())
    proof = tmp_path / "do-not-create"
    vault.location().write_text("OPENAI_API_KEY=$(touch " + str(proof) + ")\n")
    with pytest.raises(ValueError):
        vault.load()
    assert not proof.exists()
