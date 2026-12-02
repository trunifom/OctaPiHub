"""Versioned TOML configuration loading, validation, and atomic persistence."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType

logger = logging.getLogger(__name__)

SUPPORTED_SCHEMA_VERSION = 7
MAX_CUBES = 3
# The Sense HAT joystick is a built-in action source next to the cubes. Its five inputs are
# the "faces" 1..5; mappings address it by this reserved name.
JOYSTICK_SOURCE = "Joystick"
JOYSTICK_FACE_LABELS: tuple[str, ...] = ("Hoch", "Rechts", "Runter", "Links", "Mitte")
JOYSTICK_FACES = len(JOYSTICK_FACE_LABELS)
CUBE_FACES = 8
HOLDER_FACE = 0  # "no face up": the cube rests in its holder (mappable, like the faces)
MAX_MUSIC_TARGETS = 8
MAX_FACE_LABEL_LENGTH = 40
MAX_SMART_CONNECTIONS = 8
MAX_SMART_ACTIONS = 64
MAX_SMART_TEXT = 500
MAX_DELAY_SECONDS = 30.0
MAX_PLAYLISTS = 64
MAX_SOURCE_LENGTH = 2000
_SLUG_PATTERN = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_MAC_PATTERN = re.compile(r"^(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")
LEGACY_SCHEMA_VERSION = 1
DEFAULT_DEBOUNCE_MS = 300
MAX_DEBOUNCE_MS = 999
DEFAULT_SENSOR_INTERVAL_SECONDS = 30
DEFAULT_HISTORY_RETENTION_DAYS = 30
MAX_SENSOR_INTERVAL_SECONDS = 3600
MAX_HISTORY_RETENTION_DAYS = 3650
_ADAPTER_PATTERN = re.compile(r"^hci[0-9]+$")
_HOST_LABEL_PATTERN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
DEFAULT_HUE_PORT = 443
_ADDRESS_PATTERN = re.compile(r"^(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")
_ACTION_IDENTIFIER_PATTERN = re.compile(r"^[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*$")
_SENSE_HAT_SENSOR_IDS = (
    "temperature",
    "humidity",
    "pressure",
    "orientation",
    "compass",
    "gyroscope",
    "accelerometer",
    "color",
)


class CubeRole(StrEnum):
    """Supported functional roles of the two configured cubes."""

    LIGHT = "light"
    MUSIC = "music"
    GENERAL = "general"


class SenseHatVersion(StrEnum):
    """Hardware-version selection for automatic detection or a manual override."""

    AUTO = "auto"
    V1 = "v1"
    V2 = "v2"


class SensorPresentation(StrEnum):
    """How a sensor should be presented in a future dashboard."""

    HIDDEN = "hidden"
    VALUE = "value"
    CHART = "chart"
    VALUE_AND_CHART = "value_and_chart"


@dataclass(frozen=True, slots=True)
class SensorConfig:
    """Settings for one independently configurable Sense HAT sensor group."""

    enabled: bool
    interval_seconds: int
    history_enabled: bool
    presentation: SensorPresentation
    precision: int


@dataclass(frozen=True, slots=True)
class SenseHatHistoryConfig:
    """Persistent sensor-history settings."""

    enabled: bool
    retention_days: int
    database_path: str


# Every view the LED matrix can show; the order here is the default order.
MATRIX_VIEW_IDS: tuple[str, ...] = (
    "overview",
    "cubes",
    "control",
    "music",
    "battery",
    "temperature",
    "humidity",
    "pressure",
    "graph",
    "clock",
    "clock_binary",
    "ticker",
    "compass",
    "level",
    "ambient",
    "lamp",
    "rainbow",
    "breathing",
    "palette",
    "brightness",
    "off",
)
DEFAULT_MATRIX_VIEWS: tuple[str, ...] = (
    "overview",
    "cubes",
    "battery",
    "temperature",
    "humidity",
    "pressure",
    "clock",
    "brightness",
)
MATRIX_NIGHT_MODES = ("off", "dim")
_TIME_PATTERN = re.compile(r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")


@dataclass(frozen=True, slots=True)
class SenseHatMatrixConfig:
    """LED matrix operating settings.

    ``views`` lists the enabled views in joystick order; ``brightness`` is a percentage
    applied in software on top of ``low_light``. During the optional night window the
    display is switched off or dimmed.
    """

    enabled: bool
    rotation: int
    low_light: bool
    ambient_brightness: bool
    brightness: int = 60
    default_view: str = "overview"
    views: tuple[str, ...] = DEFAULT_MATRIX_VIEWS
    auto_cycle_seconds: int = 0
    night_enabled: bool = False
    night_start: str = "22:00"
    night_end: str = "07:00"
    night_mode: str = "off"


def _default_sensors() -> Mapping[str, SensorConfig]:
    return MappingProxyType(
        {
            "temperature": SensorConfig(
                True,
                DEFAULT_SENSOR_INTERVAL_SECONDS,
                True,
                SensorPresentation.VALUE_AND_CHART,
                1,
            ),
            "humidity": SensorConfig(
                True,
                DEFAULT_SENSOR_INTERVAL_SECONDS,
                True,
                SensorPresentation.VALUE_AND_CHART,
                1,
            ),
            "pressure": SensorConfig(
                True,
                DEFAULT_SENSOR_INTERVAL_SECONDS,
                True,
                SensorPresentation.VALUE_AND_CHART,
                1,
            ),
            "orientation": SensorConfig(
                False,
                DEFAULT_SENSOR_INTERVAL_SECONDS,
                True,
                SensorPresentation.HIDDEN,
                2,
            ),
            "compass": SensorConfig(
                False,
                DEFAULT_SENSOR_INTERVAL_SECONDS,
                True,
                SensorPresentation.HIDDEN,
                2,
            ),
            "gyroscope": SensorConfig(
                False,
                DEFAULT_SENSOR_INTERVAL_SECONDS,
                True,
                SensorPresentation.HIDDEN,
                2,
            ),
            "accelerometer": SensorConfig(
                False,
                DEFAULT_SENSOR_INTERVAL_SECONDS,
                True,
                SensorPresentation.HIDDEN,
                2,
            ),
            "color": SensorConfig(
                False,
                DEFAULT_SENSOR_INTERVAL_SECONDS,
                True,
                SensorPresentation.HIDDEN,
                0,
            ),
        }
    )


@dataclass(frozen=True, slots=True)
class SenseHatConfig:
    """Validated configuration for Sense HAT sensors and interfaces."""

    enabled: bool = True
    hardware_version: SenseHatVersion = SenseHatVersion.AUTO
    sensors: Mapping[str, SensorConfig] = field(default_factory=_default_sensors)
    history: SenseHatHistoryConfig = SenseHatHistoryConfig(
        True,
        DEFAULT_HISTORY_RETENTION_DAYS,
        "data/sense-hat-history.sqlite3",
    )
    matrix: SenseHatMatrixConfig = SenseHatMatrixConfig(True, 0, False, False)
    joystick_enabled: bool = True
    temperature_correction_factor: float = 1.0
    temperature_offset_c: float = 0.0
    color_gain: int = 1
    color_integration_cycles: int = 1


@dataclass(frozen=True, slots=True)
class HueConfig:
    """Philips Hue bridge connection settings (the application key lives in secrets.env).

    ``ca_file`` and ``tls_server_name`` are optional: the bridge certificate is always
    verified, and bridges often present a certificate for their bridge ID rather than
    their IP address, which ``tls_server_name`` accounts for.
    """

    enabled: bool = False
    host: str = ""
    port: int = DEFAULT_HUE_PORT
    ca_file: str = ""
    tls_server_name: str = ""
    pinned_cert_sha256: str = ""


class MusicTargetKind(StrEnum):
    """Where music can be played."""

    CAST = "cast"  # Google Nest speakers and Nest Hub displays (Google Cast)
    LOCAL = "local"  # the audio output of this Raspberry Pi
    BLUETOOTH = "bluetooth"  # a Bluetooth speaker connected to this Raspberry Pi


class RepeatMode(StrEnum):
    """What happens at the end of a track or playlist."""

    OFF = "off"
    ALL = "all"
    ONE = "one"


@dataclass(frozen=True, slots=True)
class MusicTargetConfig:
    """One place where music can play.

    ``device`` is the Cast device's friendly name (kind ``cast``) or the audio device name
    (kinds ``local`` and ``bluetooth``; empty means the system default). For Bluetooth,
    ``bluetooth_address`` is connected before playing.
    """

    id: str
    name: str
    kind: MusicTargetKind
    device: str = ""
    bluetooth_address: str = ""
    volume: int = 40


@dataclass(frozen=True, slots=True)
class PlaylistConfig:
    """A named music source (link, stream, or local path) with playback preferences."""

    id: str
    name: str
    source: str
    target: str = ""
    shuffle: bool = False
    repeat: RepeatMode = RepeatMode.OFF
    volume: int | None = None


@dataclass(frozen=True, slots=True)
class MusicConfig:
    """Music playback settings (everything is off until enabled)."""

    enabled: bool = False
    library_dir: str = ""
    media_host: str = ""
    targets: tuple[MusicTargetConfig, ...] = ()
    playlists: tuple[PlaylistConfig, ...] = ()


@dataclass(frozen=True, slots=True)
class CubeConfig:
    """Validated configuration for one cube."""

    name: str
    address: str
    role: CubeRole


@dataclass(frozen=True, slots=True)
class RuleActionConfig:
    """One named plugin action with immutable TOML-compatible parameters."""

    kind: str
    action: str
    parameters: Mapping[str, object]
    delay_seconds: float = 0.0  # wait this long before the step (0 to 30 s)


@dataclass(frozen=True, slots=True)
class RuleConditionConfig:
    """When a mapping may run: a daily time window and/or weekdays (0 = Monday)."""

    start: str = ""  # "HH:MM"; a window may cross midnight
    end: str = ""
    days: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class RuleMappingConfig:
    """Actions associated with one configured cube and stable face."""

    cube: str
    face: int
    actions: tuple[RuleActionConfig, ...]
    when: RuleConditionConfig | None = None  # None: always


@dataclass(frozen=True, slots=True)
class BluetoothConfig:
    """Bluetooth adapter selection."""

    adapter: str


class SmartConnectionKind(StrEnum):
    """What a shared smart-home connection speaks."""

    MQTT = "mqtt"  # address "host:port"
    HOMEASSISTANT = "homeassistant"  # address "http(s)://host:port"; also the way to Matter


class SmartActionKind(StrEnum):
    """What a smart-home action does."""

    HTTP = "http"
    MQTT = "mqtt"
    HOMEASSISTANT = "homeassistant"


@dataclass(frozen=True, slots=True)
class SmartConnectionConfig:
    """A broker or Home Assistant address; its password or token lives in ``secrets.env``."""

    id: str
    name: str
    kind: SmartConnectionKind
    address: str
    tls: bool = False
    username: str = ""


@dataclass(frozen=True, slots=True)
class SmartActionConfig:
    """One thing a cube face can do in another smart-home system."""

    id: str
    name: str
    kind: SmartActionKind
    connection: str = ""
    url: str = ""
    method: str = "POST"
    body: str = ""
    content_type: str = "application/json"
    topic: str = ""
    payload: str = ""
    retain: bool = False
    qos: int = 0
    service: str = ""
    entity_id: str = ""
    data: str = ""


@dataclass(frozen=True, slots=True)
class SmartHomeConfig:
    """Connections and actions for other smart-home systems (all off until defined)."""

    connections: tuple[SmartConnectionConfig, ...] = ()
    actions: tuple[SmartActionConfig, ...] = ()


DEFAULT_MATTER_PORT = 5540
DEFAULT_MATTER_DISCRIMINATOR = 3840
DEFAULT_MATTER_VENDOR_ID = 0xFFF1
DEFAULT_MATTER_PRODUCT_ID = 0x8001


@dataclass(frozen=True, slots=True)
class MatterConfig:
    """100 % local Matter Bridge settings (passcode lives in secrets.env)."""

    enabled: bool = False
    port: int = DEFAULT_MATTER_PORT
    discriminator: int = DEFAULT_MATTER_DISCRIMINATOR
    vendor_id: int = DEFAULT_MATTER_VENDOR_ID
    product_id: int = DEFAULT_MATTER_PRODUCT_ID
    expose_cubes: bool = True
    expose_sensors: bool = True
    device_name: str = "OctaPiHub"


@dataclass(frozen=True, slots=True)
class FaceLabelConfig:
    """A name and/or colour a person gave to one cube face or joystick direction."""

    cube: str
    face: int
    name: str = ""
    color: str = ""  # "#rrggbb" or empty


@dataclass(frozen=True, slots=True)
class AppConfig:
    """Validated, current-version configuration supported by OctaPiHub."""

    schema_version: int
    bluetooth: BluetoothConfig
    debounce_ms: int
    cubes: tuple[CubeConfig, ...]
    mappings: tuple[RuleMappingConfig, ...] = ()
    sense_hat: SenseHatConfig = field(default_factory=SenseHatConfig)
    hue: HueConfig = field(default_factory=HueConfig)
    music: MusicConfig = field(default_factory=MusicConfig)
    face_labels: tuple[FaceLabelConfig, ...] = ()
    smarthome: SmartHomeConfig = field(default_factory=SmartHomeConfig)
    matter: MatterConfig = field(default_factory=MatterConfig)
    timezone: str = ""  # "" = use the system's time zone
