from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from octapihub.application.sense_hat_service import SenseHatService
from octapihub.application.settings import SettingsManager
from octapihub.cli import run_cli
from octapihub.core.config import parse_config, save_config
from octapihub.infrastructure.fake_sense_hat import FakeSenseHat
from octapihub.infrastructure.sense_hat import SenseHatAdapter
from octapihub.infrastructure.sqlite_sense_hat_history import SQLiteSenseHatHistory
from octapihub.web.app import WebBackend, create_app


def _make_app(tmp_path: Path):  # type: ignore[no-untyped-def]
    cfg = parse_config(
        {
            "schema_version": 7,
            "bluetooth": {"adapter": "hci0"},
            "cubes": [{"name": "Licht", "address": "AA:BB:CC:DD:EE:01", "role": "light"}],
            "mappings": [],
            "sense_hat": {"history": {"database_path": str(tmp_path / "h.sqlite3")}},
        }
    )
    path = tmp_path / "octapihub.toml"
    save_config(path, cfg)
    sense = SenseHatService(
        cfg.sense_hat,
        lambda _c: SenseHatAdapter(FakeSenseHat()),
        lambda c: SQLiteSenseHatHistory(c.history.database_path),
    )
    return create_app(WebBackend(SettingsManager(path, cfg, sense), sense, token="secret-token"))


def test_octapihubctl_status_and_auth_checks(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    app = _make_app(tmp_path)
    with TestClient(app) as client:
        assert run_cli(["--url", "http://testserver", "status"], client=client) == 0
        out = json.loads(capsys.readouterr().out)
        assert "parts" in out

        assert (
            run_cli(
                ["--url", "http://testserver", "--token", "wrong", "cubes"],
                client=client,
            )
            == 1
        )
        capsys.readouterr()

        assert (
            run_cli(
                ["--url", "http://testserver", "--token", "secret-token", "cubes"],
                client=client,
            )
            == 0
        )
        cubes_out = json.loads(capsys.readouterr().out)
        assert cubes_out == {"paused": False, "cubes": []}

        assert (
            run_cli(
                ["--url", "http://testserver", "--token", "secret-token", "scenes"],
                client=client,
            )
            == 0
        )
        assert json.loads(capsys.readouterr().out) == []
