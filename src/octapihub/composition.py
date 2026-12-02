"""Composition root: builds production services from validated configuration."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path

from octapihub.application.ble_runtime import BleRuntime
from octapihub.application.cube_service import CubeActivity, CubeService
from octapihub.application.hue_service import HueService
from octapihub.application.matrix.builder import DisplayStateBuilder
from octapihub.application.matrix.service import MatrixDisplayService
from octapihub.application.matter_bridge import MatterBridgeService
from octapihub.application.music.service import MusicService
from octapihub.application.outbox import OutboxDispatcher
from octapihub.application.plugins import (
    ActionPlugin,
    PluginRegistry,
    load_installed_plugins,
)
from octapihub.application.rules import RuleEngine
from octapihub.application.sense_hat_service import SenseHatService
from octapihub.application.smarthome import SmartHomeService
from octapihub.application.timer import TimerPlugin
from octapihub.core.config import JOYSTICK_SOURCE, AppConfig, HueConfig
from octapihub.infrastructure.ble.bleak_transport import BleakTransportFactory
from octapihub.infrastructure.ble.protocol import (
    BATTERY_LEVEL_CHARACTERISTIC_UUID,
    ORIENTATION_CHARACTERISTIC_UUID,
    decode_battery_level,
    decode_orientation,
    supports_battery_read,
    supports_orientation_notifications,
)
from octapihub.infrastructure.hue import HueBridgeClient, HueBridgeSettings, pair_bridge
from octapihub.infrastructure.matter.bridge_runner import NodeMatterBridgeRunner
from octapihub.infrastructure.music.library import LibraryResolver
from octapihub.infrastructure.music.media import MediaRegistry, MediaUrls
from octapihub.infrastructure.music.players import DefaultPlayerFactory
from octapihub.infrastructure.secrets import SecretsFile
from octapihub.infrastructure.sense_hat import create_sense_hat_port
from octapihub.infrastructure.sqlite_outbox import SQLiteOutbox
from octapihub.infrastructure.sqlite_sense_hat_history import SQLiteSenseHatHistory

LIGHT_ACTION_TTL_SECONDS = 120.0  # a switched light must not change minutes later
SMARTHOME_ACTION_TTL_SECONDS = 120.0
MUSIC_ACTION_TTL_SECONDS = 60.0  # a pressed play button must not start music minutes later


_DEFAULT_HISTORY_PATH = "data/sense-hat-history.sqlite3"


def _history_path(configured: str, data_dir: str | Path | None) -> str:
    """Keep the default history database inside ``--data-dir`` (read-only install dirs)."""
    if data_dir is not None and configured == _DEFAULT_HISTORY_PATH:
        return str(Path(data_dir) / "sense-hat-history.sqlite3")
    return configured


def build_sense_hat_service(
    config: AppConfig, data_dir: str | Path | None = None
) -> SenseHatService:
    """Create the Sense HAT service with the real adapter and SQLite history."""
    return SenseHatService(
        config.sense_hat,
        lambda settings: create_sense_hat_port(settings.hardware_version),
        lambda settings: SQLiteSenseHatHistory(
            _history_path(settings.history.database_path, data_dir)
        ),
    )


def build_hue_service(
    config: AppConfig,
    secrets_path: str | Path = "secrets.env",
    *,
    secrets_store: SecretsFile | None = None,
) -> HueService:
    """Create the Hue service with the real bridge client and ``secrets.env`` storage."""

    def make_gateway(settings: HueConfig, key: str) -> HueBridgeClient:
        return HueBridgeClient(
            HueBridgeSettings(
                host=settings.host,
                application_key=key,
                ca_file=Path(settings.ca_file) if settings.ca_file else None,
                port=settings.port,
                tls_server_name=settings.tls_server_name or None,
                pinned_cert_sha256=settings.pinned_cert_sha256 or None,
            )
        )

    async def pair(settings: HueConfig) -> str:
        return await pair_bridge(
            settings.host,
            port=settings.port,
            ca_file=Path(settings.ca_file) if settings.ca_file else None,
            tls_server_name=settings.tls_server_name or None,
            pinned_cert_sha256=settings.pinned_cert_sha256 or None,
        )

    return HueService(config.hue, secrets_store or SecretsFile(secrets_path), make_gateway, pair)


def build_music_service(
    config: AppConfig,
    port: int | Callable[[], int] = 8080,
) -> tuple[MusicService, MediaRegistry]:
    """Create the music service with real players; ``port`` is where this program serves files.

    The registry is returned as well because the web layer serves ``/media/<token>`` from it.
    """
    service: MusicService | None = None

    def library_dir() -> str:
        return service.config.library_dir if service is not None else config.music.library_dir

    def media_host() -> str:
        return service.config.media_host if service is not None else config.music.media_host

    registry = MediaRegistry(library_dir)
    urls = MediaUrls(registry, port=port, configured_host=media_host)
    service = MusicService(config.music, DefaultPlayerFactory(urls), LibraryResolver())
    return service, registry


def build_matter_bridge(
    config: AppConfig,
    secrets_path: str | Path = "secrets.env",
    data_dir: str | Path = "data",
    *,
    secrets_store: SecretsFile | None = None,
    cubes: CubeService | None = None,
    sense_hat: SenseHatService | None = None,
) -> MatterBridgeService:
    """Create the 100 % local Matter 1.2 Bridge service (Google Home / Nest Hub)."""
    store = secrets_store or SecretsFile(secrets_path)
    return MatterBridgeService(
        config,
        store.get,
        store.set,
        NodeMatterBridgeRunner(data_dir),
        cubes=cubes,
        sense_hat=sense_hat,
    )


def build_smarthome_service(
    config: AppConfig,
    secrets_path: str | Path = "secrets.env",
    *,
    secrets_store: SecretsFile | None = None,
) -> SmartHomeService:
    """Create the smart-home service (web requests, MQTT, Home Assistant)."""
    return SmartHomeService(config.smarthome, secrets_store or SecretsFile(secrets_path))


def build_cube_service(
    config: AppConfig,
    state_dir: str | Path = "data",
    plugins: Iterable[ActionPlugin] = (),
    clock: Callable[[], datetime] | None = None,
    ble_lock: asyncio.Lock | None = None,
) -> CubeService:
    """Create the cube pipeline with real Bluetooth, the SQLite outbox, and installed plugins.

    Dependencies are created inside the factories so that a missing plugin or an unusable
    database is reported by the service instead of failing hub start-up.
    """

    def make_runtime(settings: AppConfig) -> BleRuntime:
        return BleRuntime(
            settings,
            BleakTransportFactory(),
            orientation_characteristic_uuid=ORIENTATION_CHARACTERISTIC_UUID,
            decode_orientation=decode_orientation,
            supports_orientation=supports_orientation_notifications,
            battery_characteristic_uuid=BATTERY_LEVEL_CHARACTERISTIC_UUID,
            decode_battery=decode_battery_level,
            supports_battery=supports_battery_read,
            connection_lock=ble_lock,
        )

    extra_plugins = tuple(plugins)

    def make_dispatcher(settings: AppConfig) -> OutboxDispatcher:
        directory = Path(state_dir)
        directory.mkdir(parents=True, exist_ok=True)
        registry = PluginRegistry()
        load_installed_plugins(registry)
        registry.register_many(extra_plugins)
        registry.register(TimerPlugin())
        return OutboxDispatcher(
            RuleEngine(settings, clock),
            SQLiteOutbox(directory / "state.sqlite3"),
            registry,
            ttl_by_kind={
                "music": MUSIC_ACTION_TTL_SECONDS,
                "hue": LIGHT_ACTION_TTL_SECONDS,
                "smarthome": SMARTHOME_ACTION_TTL_SECONDS,
            },
        )

    return CubeService(config, make_runtime, make_dispatcher, rules_clock=clock)


def build_matrix_service(
    config: AppConfig,
    sense: SenseHatService,
    cubes: CubeService | None = None,
    hue: HueService | None = None,
    host_level: Callable[[], str] | None = None,
    music: MusicService | None = None,
    clock: Callable[[], datetime] | None = None,
) -> MatrixDisplayService:
    """Create the LED matrix display and connect cube feedback to it.

    The display shares the Sense HAT port of ``sense`` (one owner for the I2C device) and
    reads its data through a :class:`DisplayStateBuilder`. Cube activity (a face was
    reached, an action succeeded or failed) shows as a short overlay.
    """

    def joystick_faces() -> tuple[int, ...]:
        current = cubes.config if cubes is not None else config
        return tuple(m.face for m in current.mappings if m.cube == JOYSTICK_SOURCE)

    builder = DisplayStateBuilder(
        lambda: cubes.config.cubes if cubes is not None else config.cubes,
        sense,
        cubes,
        hue,
        host_level,
        joystick_faces,
        music,
        clock=clock or (lambda: datetime.now(UTC)),
    )
    service = MatrixDisplayService(
        config.sense_hat.matrix,
        lambda: sense.port,
        builder.build,
        joystick_enabled=config.sense_hat.joystick_enabled,
        joystick_trigger=(
            (lambda face: cubes.trigger(JOYSTICK_SOURCE, face) is not None)
            if cubes is not None
            else None
        ),
    )
    if cubes is not None:

        def on_activity(activity: CubeActivity) -> None:
            if activity.cube_name == JOYSTICK_SOURCE and activity.kind == "face":
                return  # the display already showed the joystick feedback itself
            if activity.kind == "face":
                service.notify_face(activity.cube_name, activity.face)
            else:
                service.notify_action(activity.cube_name, activity.kind == "action_ok")

        cubes.add_listener(on_activity)
    return service
