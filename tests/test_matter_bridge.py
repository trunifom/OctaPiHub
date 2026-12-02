from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from octapihub.application.matter_bridge import MatterBridgeService
from octapihub.application.sense_hat_service import SenseHatService
from octapihub.application.settings import SettingsManager
from octapihub.core.config import parse_config, save_config
from octapihub.infrastructure.fake_sense_hat import FakeSenseHat
from octapihub.infrastructure.matter.bridge_runner import FakeMatterBridgeRunner
from octapihub.infrastructure.matter.onboarding import (
    MATTER_PASSCODE_KEY,
    format_manual_pairing_code,
    format_qr_payload,
    is_valid_passcode,
    render_qr_svg,
)
from octapihub.infrastructure.sense_hat import SenseHatAdapter
from octapihub.infrastructure.sqlite_sense_hat_history import SQLiteSenseHatHistory
from octapihub.web.app import WebBackend, create_app


def test_matter_12_onboarding_vectors_and_svg_qr() -> None:
    assert format_manual_pairing_code(3840, 20202021) == "3497-011-2332"
    assert (
        format_qr_payload(0xFFF1, 0x8000, 3840, 20202021, discovery_mask=2)
        == "MT:Y.K9042C00KA0648G00"
    )
    payload = format_qr_payload(0xFFF1, 0x8001, 3840, 20202021)
    assert payload.startswith("MT:")
    svg = render_qr_svg(payload)
    assert svg.startswith("<svg ") and "</svg>" in svg
    assert payload in svg
    assert not is_valid_passcode(12345678)
    assert is_valid_passcode(20202021)


def test_matter_bridge_service_lifecycle_and_web_ui(tmp_path: Path) -> None:
    cfg = parse_config(
        {
            "schema_version": 7,
            "bluetooth": {"adapter": "hci0"},
            "cubes": [{"name": "Licht", "address": "AA:BB:CC:DD:EE:01", "role": "light"}],
            "mappings": [],
            "sense_hat": {"history": {"database_path": str(tmp_path / "h.sqlite3")}},
            "matter": {"enabled": True, "device_name": "Wohnzimmer Hub"},
        }
    )
    path = tmp_path / "octapihub.toml"
    save_config(path, cfg)
    secrets_store: dict[str, str] = {}
    runner = FakeMatterBridgeRunner()
    matter = MatterBridgeService(
        cfg,
        secrets_store.get,
        lambda k, v: secrets_store.__setitem__(k, v),
        runner,
    )

    async def scenario() -> None:
        await matter.start()
        assert matter.status.running is True
        assert matter.status.endpoints_count == 11  # 8 cube faces + 3 sensors
        assert MATTER_PASSCODE_KEY in secrets_store
        assert matter.status.manual_code
        assert "<svg " in matter.status.qr_svg
        old_code = matter.status.manual_code
        await matter.reset_passcode()
        assert matter.status.manual_code != old_code
        await matter.stop()
        assert runner.stopped is True

    asyncio.run(scenario())

    sense = SenseHatService(
        cfg.sense_hat,
        lambda _c: SenseHatAdapter(FakeSenseHat()),
        lambda c: SQLiteSenseHatHistory(c.history.database_path),
    )
    app = create_app(
        WebBackend(
            SettingsManager(path, cfg, sense, matter=matter),
            sense,
            token="matter-token",
            matter=matter,
        )
    )
    with TestClient(app) as client:
        page = client.get("/smarthome")
        assert page.status_code == 200
        assert (
            "100\xa0% lokal über Matter" in page.text or "100&nbsp;% lokal über Matter" in page.text
        )
        kiosk = client.get("/kiosk")
        assert kiosk.status_code == 200
        assert "OctaPiHub Kiosk" in kiosk.text


def test_matter_node_script_exists_and_missing_node_raises_ch_mat_002(
    tmp_path: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    import shutil
    import subprocess

    from octapihub.core.errors import MatterRuntimeMissingError
    from octapihub.infrastructure.matter.bridge_runner import (
        _SCRIPT,
        MatterBridgeSpec,
        NodeMatterBridgeRunner,
    )

    assert _SCRIPT.exists()
    node = shutil.which("node")
    if node:
        res = subprocess.run([node, "--check", str(_SCRIPT)], capture_output=True, text=True)
        assert res.returncode == 0, res.stderr

    monkeypatch.setattr(shutil, "which", lambda _cmd: None)
    runner = NodeMatterBridgeRunner(tmp_path)
    spec = MatterBridgeSpec(5540, 3840, 20202021, 0xFFF1, 0x8001, "Hub", ("Licht",), True)

    async def noop(_msg: dict[str, object]) -> None:
        return None

    import pytest

    with pytest.raises(MatterRuntimeMissingError) as exc:
        asyncio.run(runner.start(spec, noop))
    assert exc.value.error_code == "CH-MAT-002"
