"""Subprocess and fake runners for the local Matter 1.2 Bridge."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import subprocess
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from octapihub.core.errors import MatterError, MatterRuntimeMissingError

logger = logging.getLogger(__name__)
_SCRIPT = Path(__file__).with_name("matter_bridge_node.mjs")


@dataclass(frozen=True, slots=True)
class MatterBridgeSpec:
    """Startup payload sent to the Matter bridge worker over stdin."""

    port: int
    discriminator: int
    passcode: int
    vendor_id: int
    product_id: int
    device_name: str
    cubes: tuple[str, ...]
    expose_sensors: bool


EventCallback = Callable[[dict[str, object]], Awaitable[None]]


class MatterBridgeRunner(Protocol):
    """Port for running the local Matter bridge process."""

    async def start(self, spec: MatterBridgeSpec, on_event: EventCallback) -> None: ...

    async def send_cube_face(self, cube: str, face: int) -> None: ...

    async def send_sensors(
        self,
        *,
        temperature: float | None = None,
        humidity: float | None = None,
        pressure: float | None = None,
    ) -> None: ...

    async def stop(self) -> None: ...


def probe_matter_runtime() -> tuple[bool, str]:
    """Check whether ``node`` and ``@matter/main`` are installed locally."""
    node = shutil.which("node")
    if not node:
        return False, "Node.js (node) wurde nicht gefunden."
    try:
        proc = subprocess.run(  # noqa: S603 - fixed command list
            [
                node,
                "-e",
                "import('@matter/main').then(() => process.exit(0)).catch(() => process.exit(2))",
            ],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False, "Node.js-Prüfung fehlgeschlagen."
    if proc.returncode != 0:
        return False, "Das Node-Paket @matter/main ist nicht installiert."
    return True, f"Node.js + @matter/main verfügbar ({node})"


class NodeMatterBridgeRunner:
    """Runs ``matter_bridge_node.mjs`` via JSON-lines stdio IPC."""

    def __init__(self, data_dir: str | Path = "data") -> None:
        self._storage_dir = Path(data_dir) / "matter"
        self._proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._on_event: EventCallback | None = None

    async def start(self, spec: MatterBridgeSpec, on_event: EventCallback) -> None:
        await self.stop()
        node = shutil.which("node")
        if not node or not _SCRIPT.exists():
            raise MatterRuntimeMissingError(
                "Node.js or @matter/main is missing",
                user_message="Für die lokale Matter-Bridge fehlt Node.js (>= 20).",
            )
        self._storage_dir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["MATTER_STORAGE_PATH"] = str(self._storage_dir)
        self._on_event = on_event
        try:
            self._proc = await asyncio.create_subprocess_exec(
                node,
                str(_SCRIPT),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
        except OSError as exc:
            raise MatterError("Could not start Node Matter bridge") from exc
        self._reader_task = asyncio.create_task(self._read_loop(), name="matter-bridge-ipc")
        await self._send(
            {
                "type": "configure",
                "port": spec.port,
                "discriminator": spec.discriminator,
                "passcode": spec.passcode,
                "vendor_id": spec.vendor_id,
                "product_id": spec.product_id,
                "device_name": spec.device_name,
                "cubes": [{"name": name} for name in spec.cubes],
                "expose_sensors": spec.expose_sensors,
            }
        )

    async def send_cube_face(self, cube: str, face: int) -> None:
        await self._send({"type": "cube_face", "cube": cube, "face": face})

    async def send_sensors(
        self,
        *,
        temperature: float | None = None,
        humidity: float | None = None,
        pressure: float | None = None,
    ) -> None:
        await self._send(
            {
                "type": "sensor_update",
                "temperature": temperature,
                "humidity": humidity,
                "pressure": pressure,
            }
        )

    async def stop(self) -> None:
        proc, self._proc = self._proc, None
        task, self._reader_task = self._reader_task, None
        if proc is not None:
            with contextlib.suppress(Exception):
                if proc.stdin is not None:
                    proc.stdin.write(b'{"type":"stop"}\n')
                    await proc.stdin.drain()
            with contextlib.suppress(TimeoutError, ProcessLookupError):
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.terminate()
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _send(self, payload: dict[str, object]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.returncode is not None:
            return
        line = (json.dumps(payload) + "\n").encode("utf-8")
        proc.stdin.write(line)
        await proc.stdin.drain()

    async def _read_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            try:
                msg = json.loads(raw.decode("utf-8", errors="replace"))
            except ValueError:
                continue
            if isinstance(msg, dict) and self._on_event is not None:
                await self._on_event(msg)


class FakeMatterBridgeRunner:
    """In-memory Matter bridge runner for deterministic offline tests."""

    def __init__(self, *, fail_start: Exception | None = None) -> None:
        self.fail_start = fail_start
        self.specs: list[MatterBridgeSpec] = []
        self.cube_events: list[tuple[str, int]] = []
        self.sensor_updates: list[dict[str, float | None]] = []
        self.stopped = False
        self._on_event: EventCallback | None = None

    async def start(self, spec: MatterBridgeSpec, on_event: EventCallback) -> None:
        if self.fail_start is not None:
            raise self.fail_start
        self.stopped = False
        self.specs.append(spec)
        self._on_event = on_event
        endpoints = len(spec.cubes) * 8 + (3 if spec.expose_sensors else 0)
        await on_event({"type": "ready", "commissioned": False, "endpoints": endpoints})

    async def send_cube_face(self, cube: str, face: int) -> None:
        self.cube_events.append((cube, face))

    async def send_sensors(
        self,
        *,
        temperature: float | None = None,
        humidity: float | None = None,
        pressure: float | None = None,
    ) -> None:
        self.sensor_updates.append(
            {"temperature": temperature, "humidity": humidity, "pressure": pressure}
        )

    async def stop(self) -> None:
        self.stopped = True

    async def simulate_trigger(self, cube: str, face: int) -> None:
        """Simulate a Google Home routine turning on a bridged cube-face endpoint."""
        if self._on_event is not None:
            await self._on_event({"type": "trigger", "cube": cube, "face": face})


def validate_node_scripts_present(paths: Sequence[Path] = (_SCRIPT,)) -> bool:
    return all(p.exists() for p in paths)
