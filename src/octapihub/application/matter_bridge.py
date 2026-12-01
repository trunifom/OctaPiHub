"""Application service for the 100 % local Matter 1.2 Bridge (Google Home / Nest Hub)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass

from octapihub.application.cube_service import CubeActivity, CubeService
from octapihub.application.sense_hat_service import SenseHatService
from octapihub.core.config import AppConfig, MatterConfig
from octapihub.core.errors import MatterCommissioningError, OctaPiHubError
from octapihub.infrastructure.matter.bridge_runner import MatterBridgeRunner, MatterBridgeSpec
from octapihub.infrastructure.matter.onboarding import (
    MATTER_PASSCODE_KEY,
    format_manual_pairing_code,
    format_qr_payload,
    generate_passcode,
    parse_passcode,
    render_qr_svg,
)

logger = logging.getLogger(__name__)


class SecretStore(Callable[[str], str | None]):  # type: ignore[misc]
    pass


@dataclass(frozen=True, slots=True)
class MatterStatus:
    """Snapshot of the local Matter Bridge state for the Web UI."""

    enabled: bool
    running: bool
    state: str
    commissioned: bool
    endpoints_count: int
    manual_code: str
    qr_payload: str
    qr_svg: str
    last_error: str | None = None
    last_error_code: str | None = None


class MatterBridgeService:
    """Coordinates the local Matter Bridge with cubes and Sense HAT sensors."""

    def __init__(
        self,
        config: AppConfig,
        secrets_get: Callable[[str], str | None],
        secrets_set: Callable[[str, str], None],
        runner: MatterBridgeRunner,
        *,
        cubes: CubeService | None = None,
        sense_hat: SenseHatService | None = None,
    ) -> None:
        self._config = config
        self._secrets_get = secrets_get
        self._secrets_set = secrets_set
        self._runner = runner
        self._cubes = cubes
        self._sense_hat = sense_hat
        self._lock = asyncio.Lock()
        self._running = False
        self._state = "disabled" if not config.matter.enabled else "stopped"
        self._commissioned = False
        self._endpoints = 0
        self._manual_code = ""
        self._qr_payload = ""
        self._qr_svg = ""
        self._last_error: str | None = None
        self._last_error_code: str | None = None
        self._sensor_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        if cubes is not None:
            cubes.add_listener(self._on_cube_activity)

    @property
    def config(self) -> MatterConfig:
        return self._config.matter

    @property
    def status(self) -> MatterStatus:
        return MatterStatus(
            enabled=self._config.matter.enabled,
            running=self._running,
            state=self._state,
            commissioned=self._commissioned,
            endpoints_count=self._endpoints,
            manual_code=self._manual_code,
            qr_payload=self._qr_payload,
            qr_svg=self._qr_svg,
            last_error=self._last_error,
            last_error_code=self._last_error_code,
        )

    async def start(self) -> None:
        """Start the local Matter bridge if enabled; errors are recorded, never raised."""
        async with self._lock:
            await self._start_locked()

    async def stop(self) -> None:
        async with self._lock:
            await self._stop_locked()

    async def reconfigure(self, config: AppConfig) -> None:
        async with self._lock:
            self._config = config
            await self._stop_locked()
            await self._start_locked()

    async def reset_passcode(self) -> None:
        """Generate a new 8-digit Matter setup passcode and restart the bridge."""
        async with self._lock:
            pin = generate_passcode()
            await asyncio.to_thread(self._secrets_set, MATTER_PASSCODE_KEY, str(pin))
            await self._stop_locked()
            await self._start_locked()

    async def _start_locked(self) -> None:
        cfg = self._config.matter
        if not cfg.enabled:
            self._state = "disabled"
            self._running = False
            self._manual_code = ""
            self._qr_payload = ""
            self._qr_svg = ""
            self._last_error = None
            self._last_error_code = None
            return
        try:
            pin = await asyncio.to_thread(self._ensure_passcode)
            self._manual_code = format_manual_pairing_code(cfg.discriminator, pin)
            self._qr_payload = format_qr_payload(
                cfg.vendor_id, cfg.product_id, cfg.discriminator, pin
            )
            self._qr_svg = render_qr_svg(self._qr_payload)
            cubes = tuple(c.name for c in self._config.cubes) if cfg.expose_cubes else ()
            spec = MatterBridgeSpec(
                port=cfg.port,
                discriminator=cfg.discriminator,
                passcode=pin,
                vendor_id=cfg.vendor_id,
                product_id=cfg.product_id,
                device_name=cfg.device_name,
                cubes=cubes,
                expose_sensors=cfg.expose_sensors,
            )
            await self._runner.start(spec, self._on_event)
            self._running = True
            self._state = "running"
            self._last_error = None
            self._last_error_code = None
            self._stop_event = asyncio.Event()
            if cfg.expose_sensors and self._sense_hat is not None:
                self._sensor_task = asyncio.create_task(
                    self._push_sensors_loop(), name="matter-sensor-sync"
                )
        except OctaPiHubError as exc:
            self._running = False
            self._state = "error"
            self._last_error = exc.user_message
            self._last_error_code = exc.error_code
            logger.warning("Local Matter bridge failed: %s", exc.error_code)
        except Exception:
            self._running = False
            self._state = "error"
            self._last_error = "Lokale Matter-Bridge konnte nicht gestartet werden."
            self._last_error_code = "CH-MAT-001"
            logger.exception("Unexpected local Matter bridge error")

    async def _stop_locked(self) -> None:
        self._stop_event.set()
        if self._sensor_task is not None:
            self._sensor_task.cancel()
            await asyncio.gather(self._sensor_task, return_exceptions=True)
            self._sensor_task = None
        await self._runner.stop()
        self._running = False
        if not self._config.matter.enabled:
            self._state = "disabled"
        elif self._state != "error":
            self._state = "stopped"

    def _ensure_passcode(self) -> int:
        raw = self._secrets_get(MATTER_PASSCODE_KEY)
        if raw:
            try:
                return parse_passcode(raw)
            except MatterCommissioningError:
                pass
        pin = generate_passcode()
        self._secrets_set(MATTER_PASSCODE_KEY, str(pin))
        return pin

    def _on_cube_activity(self, activity: CubeActivity) -> None:
        if not self._running or not self._config.matter.expose_cubes:
            return
        if activity.kind != "face" or activity.face is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(self._runner.send_cube_face(activity.cube_name, activity.face))

    async def _push_sensors_loop(self) -> None:
        while not self._stop_event.is_set():
            if self._sense_hat is not None and self._running:
                samples = {s.group: s.last_sample for s in self._sense_hat.statuses}
                temp_s = samples.get("temperature")
                hum_s = samples.get("humidity")
                press_s = samples.get("pressure")

                def _num(sample: object) -> float | None:
                    val = getattr(getattr(sample, "reading", None), "value", None)
                    return float(val) if isinstance(val, (int, float)) else None

                temp_val = (
                    temp_s.corrected_temperature_c
                    if temp_s and temp_s.corrected_temperature_c is not None
                    else _num(temp_s)
                )
                await self._runner.send_sensors(
                    temperature=temp_val,
                    humidity=_num(hum_s),
                    pressure=_num(press_s),
                )
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=15.0)
            except TimeoutError:
                continue

    async def _on_event(self, msg: dict[str, object]) -> None:
        kind = msg.get("type")
        if kind == "ready":
            self._commissioned = bool(msg.get("commissioned", False))
            ep = msg.get("endpoints", 0)
            self._endpoints = int(ep) if isinstance(ep, int) else 0
            self._state = "running"
        elif kind == "commissioned":
            self._commissioned = True
        elif kind == "trigger":
            cube = msg.get("cube")
            face = msg.get("face")
            if (
                isinstance(cube, str)
                and isinstance(face, int)
                and not isinstance(face, bool)
                and self._cubes is not None
            ):
                self._cubes.trigger(cube, face, ignore_conditions=True)
        elif kind == "error":
            self._state = "error"
            self._last_error_code = str(msg.get("code") or "CH-MAT-001")
            self._last_error = str(msg.get("message") or "Matter-Bridge-Fehler")
