"""Configuration parsing and validation."""

from __future__ import annotations

import ipaddress
import json
import math
import re
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from urllib.parse import urlsplit

from octapihub.core.config.models import (
    _ACTION_IDENTIFIER_PATTERN,
    _ADAPTER_PATTERN,
    _ADDRESS_PATTERN,
    _HOST_LABEL_PATTERN,
    _MAC_PATTERN,
    _SENSE_HAT_SENSOR_IDS,
    _SLUG_PATTERN,
    _TIME_PATTERN,
    CUBE_FACES,
    DEFAULT_DEBOUNCE_MS,
    DEFAULT_MATTER_DISCRIMINATOR,
    DEFAULT_MATTER_PORT,
    DEFAULT_MATTER_PRODUCT_ID,
    DEFAULT_MATTER_VENDOR_ID,
    HOLDER_FACE,
    JOYSTICK_FACES,
    JOYSTICK_SOURCE,
    LEGACY_SCHEMA_VERSION,
    MATRIX_NIGHT_MODES,
    MATRIX_VIEW_IDS,
    MAX_CUBES,
    MAX_DEBOUNCE_MS,
    MAX_DELAY_SECONDS,
    MAX_FACE_LABEL_LENGTH,
    MAX_HISTORY_RETENTION_DAYS,
    MAX_MUSIC_TARGETS,
    MAX_PLAYLISTS,
    MAX_SENSOR_INTERVAL_SECONDS,
    MAX_SMART_ACTIONS,
    MAX_SMART_CONNECTIONS,
    MAX_SMART_TEXT,
    MAX_SOURCE_LENGTH,
    SUPPORTED_SCHEMA_VERSION,
    AppConfig,
    BluetoothConfig,
    CubeConfig,
    CubeRole,
    FaceLabelConfig,
    HueConfig,
    MatterConfig,
    MusicConfig,
    MusicTargetConfig,
    MusicTargetKind,
    PlaylistConfig,
    RepeatMode,
    RuleActionConfig,
    RuleConditionConfig,
    RuleMappingConfig,
    SenseHatConfig,
    SenseHatHistoryConfig,
    SenseHatMatrixConfig,
    SenseHatVersion,
    SensorConfig,
    SensorPresentation,
    SmartActionConfig,
    SmartActionKind,
    SmartConnectionConfig,
    SmartConnectionKind,
    SmartHomeConfig,
)
from octapihub.core.errors import ConfigurationError, ValidationError
from octapihub.core.timezone import is_valid_name as is_valid_zone_name


def _parse_timezone(value: object) -> str:
    if not isinstance(value, str) or "\n" in value or "\x00" in value:
        raise ValidationError("timezone must be a text", details={"field": "timezone"})
    name = value.strip()
    if name and not is_valid_zone_name(name):
        raise ValidationError(
            "timezone must be a known zone such as Europe/Zurich", details={"field": "timezone"}
        )
    return name


def _freeze_parameter(value: object, field: str) -> object:
    if isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    if isinstance(value, list):
        return tuple(_freeze_parameter(item, field) for item in value)
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise ValidationError(
                "Action parameter keys must be strings",
                details={"field": field},
            )
        return MappingProxyType(
            {key: _freeze_parameter(item, field) for key, item in value.items()}
        )
    raise ValidationError(
        "Action parameters must contain TOML-compatible values",
        details={"field": field, "value_type": type(value).__name__},
    )


def parse_config(data: object) -> AppConfig:
    """Validate a parsed TOML document and return immutable configuration values."""
    root = _require_table(data, "root")

    schema_version = root.get("schema_version")
    if isinstance(schema_version, bool) or not isinstance(schema_version, int):
        raise ValidationError(
            "schema_version must be an integer", details={"field": "schema_version"}
        )
    if schema_version not in {LEGACY_SCHEMA_VERSION, 2, 3, 4, 5, 6, SUPPORTED_SCHEMA_VERSION}:
        raise ConfigurationError(
            "Unsupported configuration schema version",
            details={
                "schema_version": schema_version,
                "supported_schema_version": SUPPORTED_SCHEMA_VERSION,
            },
        )
    allowed_root_keys = {"schema_version", "bluetooth", "debounce_ms", "cubes"}
    if schema_version >= 2:
        allowed_root_keys.add("mappings")
    if schema_version >= 3:
        allowed_root_keys.add("sense_hat")
    if schema_version >= 4:
        allowed_root_keys.add("hue")
    if schema_version >= 6:
        allowed_root_keys.add("music")
    if schema_version >= 7:
        allowed_root_keys.update({"face_labels", "smarthome", "matter", "timezone"})
    _check_keys(root, allowed_root_keys, "root")

    bluetooth_table = _require_table(root.get("bluetooth"), "bluetooth")
    _check_keys(bluetooth_table, {"adapter"}, "bluetooth")
    adapter = _require_string(bluetooth_table.get("adapter"), "bluetooth.adapter")
    if not _ADAPTER_PATTERN.fullmatch(adapter):
        raise ValidationError(
            "bluetooth.adapter must be a BlueZ adapter name such as hci0",
            details={"field": "bluetooth.adapter"},
        )

    debounce_ms = root.get("debounce_ms", DEFAULT_DEBOUNCE_MS)
    if (
        isinstance(debounce_ms, bool)
        or not isinstance(debounce_ms, int)
        or not 0 <= debounce_ms <= MAX_DEBOUNCE_MS
    ):
        raise ValidationError(
            f"debounce_ms must be an integer from 0 to {MAX_DEBOUNCE_MS}",
            details={"field": "debounce_ms"},
        )

    raw_cubes = root.get("cubes")
    if not isinstance(raw_cubes, list) or not 1 <= len(raw_cubes) <= MAX_CUBES:
        raise ValidationError(
            f"cubes must contain from 1 to {MAX_CUBES} cubes",
            details={"field": "cubes"},
        )
    cubes = tuple(_parse_cube(item, index) for index, item in enumerate(raw_cubes))
    if len({cube.name.casefold() for cube in cubes}) != len(cubes):
        raise ValidationError("Cube names must be unique", details={"field": "cubes"})
    if any(cube.name.casefold() == JOYSTICK_SOURCE.casefold() for cube in cubes):
        raise ValidationError(
            f"The cube name {JOYSTICK_SOURCE!r} is reserved for the joystick",
            details={"field": "cubes"},
        )
    if len({cube.address for cube in cubes}) != len(cubes):
        raise ValidationError("Cube addresses must be unique", details={"field": "cubes"})

    mappings: tuple[RuleMappingConfig, ...] = ()
    if schema_version >= 2:
        raw_mappings = root.get("mappings", [])
        if not isinstance(raw_mappings, list):
            raise ValidationError("mappings must be an array", details={"field": "mappings"})
        mappings = _parse_mappings(raw_mappings, cubes)

    sense_hat = (
        _parse_sense_hat(root.get("sense_hat", {})) if schema_version >= 3 else SenseHatConfig()
    )

    hue = _parse_hue(root.get("hue", {})) if schema_version >= 4 else HueConfig()
    music = _parse_music(root.get("music", {})) if schema_version >= 6 else MusicConfig()

    timezone = ""
    if schema_version >= 7:
        timezone = _parse_timezone(root.get("timezone", ""))
    face_labels: tuple[FaceLabelConfig, ...] = ()
    if schema_version >= 7:
        raw_labels = root.get("face_labels", [])
        if not isinstance(raw_labels, list):
            raise ValidationError("face_labels must be an array", details={"field": "face_labels"})
        face_labels = _parse_face_labels(raw_labels, cubes)

    smarthome = (
        _parse_smarthome(root.get("smarthome", {})) if schema_version >= 7 else SmartHomeConfig()
    )
    matter = _parse_matter(root.get("matter", {})) if schema_version >= 7 else MatterConfig()

    return AppConfig(
        schema_version=SUPPORTED_SCHEMA_VERSION,
        bluetooth=BluetoothConfig(adapter=adapter),
        debounce_ms=debounce_ms,
        cubes=cubes,
        mappings=mappings,
        sense_hat=sense_hat,
        hue=hue,
        music=music,
        face_labels=face_labels,
        smarthome=smarthome,
        matter=matter,
        timezone=timezone,
    )


def _single_line(value: object, field: str, *, maximum: int, required: bool = False) -> str:
    if (
        not isinstance(value, str)
        or len(value) > maximum
        or any(ord(character) < 32 for character in value)
    ):
        raise ValidationError(
            f"{field} must be a single line of at most {maximum} characters",
            details={"field": field},
        )
    text = value.strip()
    if required and not text:
        raise ValidationError(f"{field} must not be empty", details={"field": field})
    return text


def _volume(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
        raise ValidationError(f"{field} must be an integer from 0 to 100", details={"field": field})
    return value


def _parse_music(value: object) -> MusicConfig:
    table = _require_table(value, "music")
    _check_keys(table, {"enabled", "library_dir", "media_host", "targets", "playlists"}, "music")
    media_host = _single_line(table.get("media_host", ""), "music.media_host", maximum=253)
    if media_host and not _valid_host(media_host):
        raise ValidationError(
            "music.media_host must be a hostname or IP address",
            details={"field": "music.media_host"},
        )
    raw_targets = table.get("targets", [])
    if not isinstance(raw_targets, (list, tuple)) or len(raw_targets) > MAX_MUSIC_TARGETS:
        raise ValidationError(
            f"music.targets must be a list of at most {MAX_MUSIC_TARGETS} entries",
            details={"field": "music.targets"},
        )
    targets = tuple(_parse_target(item, index) for index, item in enumerate(raw_targets))
    if len({t.id for t in targets}) != len(targets):
        raise ValidationError("Music target ids must be unique", details={"field": "music.targets"})
    raw_playlists = table.get("playlists", [])
    if not isinstance(raw_playlists, (list, tuple)) or len(raw_playlists) > MAX_PLAYLISTS:
        raise ValidationError(
            f"music.playlists must be a list of at most {MAX_PLAYLISTS} entries",
            details={"field": "music.playlists"},
        )
    playlists = tuple(
        _parse_playlist(item, index, {t.id for t in targets})
        for index, item in enumerate(raw_playlists)
    )
    if len({p.id for p in playlists}) != len(playlists):
        raise ValidationError("Playlist ids must be unique", details={"field": "music.playlists"})
    return MusicConfig(
        enabled=_require_bool(table.get("enabled", False), "music.enabled"),
        library_dir=_single_line(table.get("library_dir", ""), "music.library_dir", maximum=500),
        media_host=media_host,
        targets=targets,
        playlists=playlists,
    )


def _parse_target(value: object, index: int) -> MusicTargetConfig:
    field = f"music.targets[{index}]"
    table = _require_table(value, field)
    _check_keys(table, {"id", "name", "kind", "device", "bluetooth_address", "volume"}, field)
    target_id = _single_line(table.get("id"), f"{field}.id", maximum=32, required=True)
    if not _SLUG_PATTERN.fullmatch(target_id):
        raise ValidationError(
            f"{field}.id must be lower-case letters, digits, '-' or '_' (start with a letter)",
            details={"field": f"{field}.id"},
        )
    try:
        kind = MusicTargetKind(_require_string(table.get("kind"), f"{field}.kind"))
    except ValueError as exc:
        raise ValidationError(
            "music target kind must be 'cast', 'local' or 'bluetooth'",
            details={"field": f"{field}.kind"},
        ) from exc
    device = _single_line(table.get("device", ""), f"{field}.device", maximum=200)
    if kind is MusicTargetKind.CAST and not device:
        raise ValidationError(
            "A Cast target needs the device's name", details={"field": f"{field}.device"}
        )
    address = _single_line(
        table.get("bluetooth_address", ""), f"{field}.bluetooth_address", maximum=17
    )
    if address and not _MAC_PATTERN.fullmatch(address):
        raise ValidationError(
            "bluetooth_address must look like AA:BB:CC:DD:EE:FF",
            details={"field": f"{field}.bluetooth_address"},
        )
    return MusicTargetConfig(
        id=target_id,
        name=_single_line(table.get("name"), f"{field}.name", maximum=60, required=True),
        kind=kind,
        device=device,
        bluetooth_address=address.upper(),
        volume=_volume(table.get("volume", 40), f"{field}.volume"),
    )


def _parse_playlist(value: object, index: int, target_ids: set[str]) -> PlaylistConfig:
    field = f"music.playlists[{index}]"
    table = _require_table(value, field)
    _check_keys(table, {"id", "name", "source", "target", "shuffle", "repeat", "volume"}, field)
    playlist_id = _single_line(table.get("id"), f"{field}.id", maximum=32, required=True)
    if not _SLUG_PATTERN.fullmatch(playlist_id):
        raise ValidationError(
            f"{field}.id must be lower-case letters, digits, '-' or '_' (start with a letter)",
            details={"field": f"{field}.id"},
        )
    target = _single_line(table.get("target", ""), f"{field}.target", maximum=32)
    if target and target not in target_ids:
        raise ValidationError(
            "A playlist refers to a music target that does not exist",
            details={"field": f"{field}.target"},
        )
    try:
        repeat = RepeatMode(_require_string(table.get("repeat", "off"), f"{field}.repeat"))
    except ValueError as exc:
        raise ValidationError(
            "repeat must be 'off', 'all' or 'one'", details={"field": f"{field}.repeat"}
        ) from exc
    raw_volume = table.get("volume")
    return PlaylistConfig(
        id=playlist_id,
        name=_single_line(table.get("name"), f"{field}.name", maximum=60, required=True),
        source=_single_line(
            table.get("source"), f"{field}.source", maximum=MAX_SOURCE_LENGTH, required=True
        ),
        target=target,
        shuffle=_require_bool(table.get("shuffle", False), f"{field}.shuffle"),
        repeat=repeat,
        volume=None if raw_volume is None else _volume(raw_volume, f"{field}.volume"),
    )


def _valid_host(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    labels = host.rstrip(".").split(".")
    return len(host) <= 253 and all(_HOST_LABEL_PATTERN.fullmatch(label) for label in labels)


def _optional_string(value: object, field: str) -> str:
    if not isinstance(value, str) or "\x00" in value or "\n" in value or "\r" in value:
        raise ValidationError("Expected a single-line string", details={"field": field})
    return value.strip()


def _parse_hue(value: object) -> HueConfig:
    table = _require_table(value, "hue")
    _check_keys(
        table,
        {"enabled", "host", "port", "ca_file", "tls_server_name", "pinned_cert_sha256"},
        "hue",
    )
    defaults = HueConfig()
    enabled = _require_bool(table.get("enabled", defaults.enabled), "hue.enabled")
    host = _optional_string(table.get("host", defaults.host), "hue.host")
    if host and not _valid_host(host):
        raise ValidationError(
            "hue.host must be a hostname or IP address", details={"field": "hue.host"}
        )
    if enabled and not host:
        raise ValidationError(
            "hue.host is required when Hue is enabled", details={"field": "hue.host"}
        )
    port = table.get("port", defaults.port)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValidationError(
            "hue.port must be an integer from 1 to 65535", details={"field": "hue.port"}
        )
    server_name = _optional_string(
        table.get("tls_server_name", defaults.tls_server_name), "hue.tls_server_name"
    )
    if server_name and not _valid_host(server_name):
        raise ValidationError(
            "hue.tls_server_name must be a hostname", details={"field": "hue.tls_server_name"}
        )
    pinned_raw = _optional_string(
        table.get("pinned_cert_sha256", defaults.pinned_cert_sha256), "hue.pinned_cert_sha256"
    )
    pinned = pinned_raw.replace(":", "").strip().lower()
    if pinned and (len(pinned) != 64 or any(c not in "0123456789abcdef" for c in pinned)):
        raise ValidationError(
            "hue.pinned_cert_sha256 must be a 64-character hex SHA-256 fingerprint",
            details={"field": "hue.pinned_cert_sha256"},
        )
    return HueConfig(
        enabled=enabled,
        host=host,
        port=port,
        ca_file=_optional_string(table.get("ca_file", defaults.ca_file), "hue.ca_file"),
        tls_server_name=server_name,
        pinned_cert_sha256=pinned,
    )


def _parse_sense_hat(value: object) -> SenseHatConfig:
    table = _require_table(value, "sense_hat")
    _check_keys(
        table,
        {
            "enabled",
            "hardware_version",
            "sensors",
            "history",
            "matrix",
            "joystick",
            "temperature_correction_factor",
            "temperature_offset_c",
            "color_gain",
            "color_integration_cycles",
        },
        "sense_hat",
    )
    defaults = SenseHatConfig()
    hardware_version_value = _require_string(
        table.get("hardware_version", defaults.hardware_version.value),
        "sense_hat.hardware_version",
    )
    try:
        hardware_version = SenseHatVersion(hardware_version_value)
    except ValueError as exc:
        raise ValidationError(
            "sense_hat.hardware_version must be 'auto', 'v1', or 'v2'",
            details={"field": "sense_hat.hardware_version"},
        ) from exc

    raw_sensors = _require_table(table.get("sensors", {}), "sense_hat.sensors")
    _check_keys(raw_sensors, set(_SENSE_HAT_SENSOR_IDS), "sense_hat.sensors")
    sensors = {
        sensor_id: (
            _parse_sensor(
                raw_sensors[sensor_id],
                f"sense_hat.sensors.{sensor_id}",
                defaults.sensors[sensor_id],
            )
            if sensor_id in raw_sensors
            else defaults.sensors[sensor_id]
        )
        for sensor_id in _SENSE_HAT_SENSOR_IDS
    }

    raw_history = _require_table(table.get("history", {}), "sense_hat.history")
    _check_keys(raw_history, {"enabled", "retention_days", "database_path"}, "sense_hat.history")
    history = defaults.history
    retention_days = raw_history.get("retention_days", history.retention_days)
    if (
        isinstance(retention_days, bool)
        or not isinstance(retention_days, int)
        or not 1 <= retention_days <= MAX_HISTORY_RETENTION_DAYS
    ):
        raise ValidationError(
            f"sense_hat.history.retention_days must be from 1 to {MAX_HISTORY_RETENTION_DAYS}",
            details={"field": "sense_hat.history.retention_days"},
        )
    history = SenseHatHistoryConfig(
        enabled=_require_bool(
            raw_history.get("enabled", history.enabled),
            "sense_hat.history.enabled",
        ),
        retention_days=retention_days,
        database_path=_require_string(
            raw_history.get("database_path", history.database_path),
            "sense_hat.history.database_path",
        ),
    )

    raw_matrix = _require_table(table.get("matrix", {}), "sense_hat.matrix")
    _check_keys(
        raw_matrix,
        {
            "enabled",
            "rotation",
            "low_light",
            "ambient_brightness",
            "brightness",
            "default_view",
            "views",
            "auto_cycle_seconds",
            "night_enabled",
            "night_start",
            "night_end",
            "night_mode",
        },
        "sense_hat.matrix",
    )
    matrix = defaults.matrix
    rotation = raw_matrix.get("rotation", matrix.rotation)
    if (
        isinstance(rotation, bool)
        or not isinstance(rotation, int)
        or rotation not in {0, 90, 180, 270}
    ):
        raise ValidationError(
            "sense_hat.matrix.rotation must be 0, 90, 180, or 270",
            details={"field": "sense_hat.matrix.rotation"},
        )
    matrix = _parse_matrix_extras(raw_matrix, matrix, rotation)

    raw_joystick = _require_table(table.get("joystick", {}), "sense_hat.joystick")
    _check_keys(raw_joystick, {"enabled"}, "sense_hat.joystick")
    correction_factor = _require_finite_number(
        table.get("temperature_correction_factor", defaults.temperature_correction_factor),
        "sense_hat.temperature_correction_factor",
    )
    if correction_factor <= 0:
        raise ValidationError(
            "sense_hat.temperature_correction_factor must be greater than zero",
            details={"field": "sense_hat.temperature_correction_factor"},
        )
    color_gain = table.get("color_gain", defaults.color_gain)
    if (
        isinstance(color_gain, bool)
        or not isinstance(color_gain, int)
        or color_gain not in {1, 4, 16, 60}
    ):
        raise ValidationError(
            "sense_hat.color_gain must be 1, 4, 16, or 60",
            details={"field": "sense_hat.color_gain"},
        )
    integration_cycles = table.get("color_integration_cycles", defaults.color_integration_cycles)
    if (
        isinstance(integration_cycles, bool)
        or not isinstance(integration_cycles, int)
        or not 1 <= integration_cycles <= 256
    ):
        raise ValidationError(
            "sense_hat.color_integration_cycles must be from 1 to 256",
            details={"field": "sense_hat.color_integration_cycles"},
        )
    return SenseHatConfig(
        enabled=_require_bool(table.get("enabled", defaults.enabled), "sense_hat.enabled"),
        hardware_version=hardware_version,
        sensors=MappingProxyType(sensors),
        history=history,
        matrix=matrix,
        joystick_enabled=_require_bool(
            raw_joystick.get("enabled", defaults.joystick_enabled),
            "sense_hat.joystick.enabled",
        ),
        temperature_correction_factor=correction_factor,
        temperature_offset_c=_require_finite_number(
            table.get("temperature_offset_c", defaults.temperature_offset_c),
            "sense_hat.temperature_offset_c",
        ),
        color_gain=color_gain,
        color_integration_cycles=integration_cycles,
    )


def _parse_matrix_extras(
    raw: Mapping[str, object], defaults: SenseHatMatrixConfig, rotation: int
) -> SenseHatMatrixConfig:
    brightness = raw.get("brightness", defaults.brightness)
    if (
        isinstance(brightness, bool)
        or not isinstance(brightness, int)
        or not 5 <= brightness <= 100
    ):
        raise ValidationError(
            "sense_hat.matrix.brightness must be from 5 to 100",
            details={"field": "sense_hat.matrix.brightness"},
        )
    cycle = raw.get("auto_cycle_seconds", defaults.auto_cycle_seconds)
    if isinstance(cycle, bool) or not isinstance(cycle, int) or not 0 <= cycle <= 600:
        raise ValidationError(
            "sense_hat.matrix.auto_cycle_seconds must be from 0 to 600",
            details={"field": "sense_hat.matrix.auto_cycle_seconds"},
        )
    raw_views = raw.get("views", list(defaults.views))
    if (
        not isinstance(raw_views, (list, tuple))
        or not raw_views
        or any(not isinstance(view, str) or view not in MATRIX_VIEW_IDS for view in raw_views)
        or len(set(raw_views)) != len(raw_views)
    ):
        raise ValidationError(
            "sense_hat.matrix.views must be a non-empty list of unique, known view names",
            details={"field": "sense_hat.matrix.views"},
        )
    views = tuple(str(view) for view in raw_views)
    default_view = raw.get("default_view", defaults.default_view)
    if not isinstance(default_view, str) or default_view not in views:
        raise ValidationError(
            "sense_hat.matrix.default_view must be one of the enabled views",
            details={"field": "sense_hat.matrix.default_view"},
        )
    times: list[str] = []
    for key, default in (("night_start", defaults.night_start), ("night_end", defaults.night_end)):
        value = raw.get(key, default)
        if not isinstance(value, str) or not _TIME_PATTERN.fullmatch(value):
            raise ValidationError(
                f"sense_hat.matrix.{key} must be a time such as 22:00",
                details={"field": f"sense_hat.matrix.{key}"},
            )
        times.append(value)
    night_mode = raw.get("night_mode", defaults.night_mode)
    if not isinstance(night_mode, str) or night_mode not in MATRIX_NIGHT_MODES:
        raise ValidationError(
            "sense_hat.matrix.night_mode must be 'off' or 'dim'",
            details={"field": "sense_hat.matrix.night_mode"},
        )
    return SenseHatMatrixConfig(
        enabled=_require_bool(raw.get("enabled", defaults.enabled), "sense_hat.matrix.enabled"),
        rotation=rotation,
        low_light=_require_bool(
            raw.get("low_light", defaults.low_light), "sense_hat.matrix.low_light"
        ),
        ambient_brightness=_require_bool(
            raw.get("ambient_brightness", defaults.ambient_brightness),
            "sense_hat.matrix.ambient_brightness",
        ),
        brightness=brightness,
        default_view=default_view,
        views=views,
        auto_cycle_seconds=cycle,
        night_enabled=_require_bool(
            raw.get("night_enabled", defaults.night_enabled), "sense_hat.matrix.night_enabled"
        ),
        night_start=times[0],
        night_end=times[1],
        night_mode=night_mode,
    )


def _parse_sensor(value: object, field: str, defaults: SensorConfig) -> SensorConfig:
    table = _require_table(value, field)
    _check_keys(
        table,
        {"enabled", "interval_seconds", "history_enabled", "presentation", "precision"},
        field,
    )
    interval_seconds = table.get("interval_seconds", defaults.interval_seconds)
    if (
        isinstance(interval_seconds, bool)
        or not isinstance(interval_seconds, int)
        or not 1 <= interval_seconds <= MAX_SENSOR_INTERVAL_SECONDS
    ):
        raise ValidationError(
            f"{field}.interval_seconds must be from 1 to {MAX_SENSOR_INTERVAL_SECONDS}",
            details={"field": f"{field}.interval_seconds"},
        )
    precision = table.get("precision", defaults.precision)
    if isinstance(precision, bool) or not isinstance(precision, int) or not 0 <= precision <= 6:
        raise ValidationError(
            f"{field}.precision must be an integer from 0 to 6",
            details={"field": f"{field}.precision"},
        )
    presentation_value = _require_string(
        table.get("presentation", defaults.presentation.value),
        f"{field}.presentation",
    )
    try:
        presentation = SensorPresentation(presentation_value)
    except ValueError as exc:
        raise ValidationError(
            f"{field}.presentation must be hidden, value, chart, or value_and_chart",
            details={"field": f"{field}.presentation"},
        ) from exc
    return SensorConfig(
        enabled=_require_bool(table.get("enabled", defaults.enabled), f"{field}.enabled"),
        interval_seconds=interval_seconds,
        history_enabled=_require_bool(
            table.get("history_enabled", defaults.history_enabled),
            f"{field}.history_enabled",
        ),
        presentation=presentation,
        precision=precision,
    )


_SERVICE_PATTERN = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")


def _parse_smarthome(value: object) -> SmartHomeConfig:
    table = _require_table(value, "smarthome")
    _check_keys(table, {"connections", "actions"}, "smarthome")
    raw_connections = table.get("connections", [])
    raw_actions = table.get("actions", [])
    if (
        not isinstance(raw_connections, (list, tuple))
        or len(raw_connections) > MAX_SMART_CONNECTIONS
    ):
        raise ValidationError(
            f"smarthome.connections must be a list of at most {MAX_SMART_CONNECTIONS} entries",
            details={"field": "smarthome.connections"},
        )
    if not isinstance(raw_actions, (list, tuple)) or len(raw_actions) > MAX_SMART_ACTIONS:
        raise ValidationError(
            f"smarthome.actions must be a list of at most {MAX_SMART_ACTIONS} entries",
            details={"field": "smarthome.actions"},
        )
    connections = tuple(_parse_smart_connection(c, i) for i, c in enumerate(raw_connections))
    if len({c.id for c in connections}) != len(connections):
        raise ValidationError(
            "Smart-home connection ids must be unique", details={"field": "smarthome.connections"}
        )
    kinds = {c.id: c.kind for c in connections}
    actions = tuple(_parse_smart_action(a, i, kinds) for i, a in enumerate(raw_actions))
    if len({a.id for a in actions}) != len(actions):
        raise ValidationError(
            "Smart-home action ids must be unique", details={"field": "smarthome.actions"}
        )
    return SmartHomeConfig(connections, actions)


def _slug(value: object, field: str) -> str:
    text = _single_line(value, field, maximum=32, required=True)
    if not _SLUG_PATTERN.fullmatch(text):
        raise ValidationError(
            f"{field} must be lower-case letters, digits, '-' or '_' (start with a letter)",
            details={"field": field},
        )
    return text


def _parse_smart_connection(value: object, index: int) -> SmartConnectionConfig:
    field = f"smarthome.connections[{index}]"
    table = _require_table(value, field)
    _check_keys(table, {"id", "name", "kind", "address", "tls", "username"}, field)
    try:
        kind = SmartConnectionKind(_require_string(table.get("kind"), f"{field}.kind"))
    except ValueError as exc:
        raise ValidationError(
            "connection kind must be 'mqtt' or 'homeassistant'", details={"field": f"{field}.kind"}
        ) from exc
    address = _single_line(table.get("address"), f"{field}.address", maximum=300, required=True)
    if kind is SmartConnectionKind.MQTT:
        host, _, port_text = address.rpartition(":")
        if (
            not host
            or not port_text.isdigit()
            or not 1 <= int(port_text) <= 65535
            or not _valid_host(host)
        ):
            raise ValidationError(
                "An MQTT address must look like host:1883", details={"field": f"{field}.address"}
            )
    else:
        parts = urlsplit(address)
        try:
            parts.port  # noqa: B018
        except ValueError as exc:
            raise ValidationError(
                "Invalid Home Assistant address", details={"field": f"{field}.address"}
            ) from exc
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username:
            raise ValidationError(
                "A Home Assistant address must look like http://host:8123",
                details={"field": f"{field}.address"},
            )
        address = address.rstrip("/")
    return SmartConnectionConfig(
        id=_slug(table.get("id"), f"{field}.id"),
        name=_single_line(table.get("name"), f"{field}.name", maximum=60, required=True),
        kind=kind,
        address=address,
        tls=_require_bool(table.get("tls", False), f"{field}.tls"),
        username=_single_line(table.get("username", ""), f"{field}.username", maximum=100),
    )


def _parse_smart_action(
    value: object, index: int, connection_kinds: Mapping[str, SmartConnectionKind]
) -> SmartActionConfig:
    field = f"smarthome.actions[{index}]"
    table = _require_table(value, field)
    _check_keys(
        table,
        {
            "id", "name", "kind", "connection", "url", "method", "body", "content_type",
            "topic", "payload", "retain", "qos", "service", "entity_id", "data",
        },
        field,
    )  # fmt: skip
    try:
        kind = SmartActionKind(_require_string(table.get("kind"), f"{field}.kind"))
    except ValueError as exc:
        raise ValidationError(
            "action kind must be 'http', 'mqtt' or 'homeassistant'",
            details={"field": f"{field}.kind"},
        ) from exc

    def text(key: str, maximum: int = MAX_SMART_TEXT) -> str:
        return _single_line(table.get(key, ""), f"{field}.{key}", maximum=maximum)

    raw_qos = table.get("qos", 0)
    qos = raw_qos if isinstance(raw_qos, int) and not isinstance(raw_qos, bool) else -1
    action = SmartActionConfig(
        id=_slug(table.get("id"), f"{field}.id"),
        name=_single_line(table.get("name"), f"{field}.name", maximum=60, required=True),
        kind=kind,
        connection=text("connection", 32),
        url=text("url", 2000),
        method=text("method", 10) or "POST",
        body=text("body"),
        content_type=text("content_type", 60) or "application/json",
        topic=text("topic", 200),
        payload=text("payload"),
        retain=_require_bool(table.get("retain", False), f"{field}.retain"),
        qos=qos,
        service=text("service", 100),
        entity_id=text("entity_id", 100),
        data=text("data"),
    )
    if action.kind is SmartActionKind.HTTP:
        parts = urlsplit(action.url)
        try:
            parts.port  # noqa: B018
        except ValueError as exc:
            raise ValidationError("Invalid web address", details={"field": f"{field}.url"}) from exc
        if (
            parts.scheme not in {"http", "https"}
            or not parts.hostname
            or parts.username
            or " " in action.url
        ):
            raise ValidationError(
                "A web address must start with http:// or https://",
                details={"field": f"{field}.url"},
            )
        if action.method not in _METHODS:
            raise ValidationError(
                "method must be GET, POST, PUT, PATCH or DELETE",
                details={"field": f"{field}.method"},
            )
        if action.content_type not in ("application/json", "text/plain"):
            raise ValidationError(
                "content_type must be application/json or text/plain",
                details={"field": f"{field}.content_type"},
            )
        return action
    wanted = (
        SmartConnectionKind.MQTT
        if action.kind is SmartActionKind.MQTT
        else SmartConnectionKind.HOMEASSISTANT
    )
    if connection_kinds.get(action.connection) is not wanted:
        raise ValidationError(
            "The action refers to a missing or wrong kind of connection",
            details={"field": f"{field}.connection"},
        )
    if action.kind is SmartActionKind.MQTT:
        if (
            not action.topic
            or any(c in action.topic for c in "+#\x00")
            or action.topic.startswith("$")
        ):
            raise ValidationError(
                "An MQTT topic must be set and may not contain +, # or start with $",
                details={"field": f"{field}.topic"},
            )
        if action.qos not in (0, 1):
            raise ValidationError("qos must be 0 or 1", details={"field": f"{field}.qos"})
        return action
    if not _SERVICE_PATTERN.fullmatch(action.service):
        raise ValidationError(
            "service must look like light.turn_on", details={"field": f"{field}.service"}
        )
    if action.entity_id and not _SERVICE_PATTERN.fullmatch(action.entity_id):
        raise ValidationError(
            "entity_id must look like light.desk", details={"field": f"{field}.entity_id"}
        )
    if action.data:
        try:
            parsed = json.loads(action.data)
        except ValueError as exc:
            raise ValidationError(
                "data must be a JSON object", details={"field": f"{field}.data"}
            ) from exc
        if not isinstance(parsed, dict):
            raise ValidationError("data must be a JSON object", details={"field": f"{field}.data"})
    return action


_COLOR_PATTERN = re.compile(r"^#[0-9a-fA-F]{6}$")


def _parse_face_labels(
    raw_labels: Sequence[object], cubes: Sequence[CubeConfig]
) -> tuple[FaceLabelConfig, ...]:
    cube_names = {cube.name.casefold(): cube.name for cube in cubes}
    cube_names[JOYSTICK_SOURCE.casefold()] = JOYSTICK_SOURCE
    if len(raw_labels) > (MAX_CUBES + 1) * (CUBE_FACES + 1):
        raise ValidationError("Too many face labels", details={"field": "face_labels"})
    parsed: list[FaceLabelConfig] = []
    for index, item in enumerate(raw_labels):
        field = f"face_labels[{index}]"
        table = _require_table(item, field)
        _check_keys(table, {"cube", "face", "name", "color"}, field)
        cube = cube_names.get(_require_string(table.get("cube"), f"{field}.cube").casefold())
        if cube is None:
            raise ValidationError(
                "A face label refers to an unknown cube", details={"field": f"{field}.cube"}
            )
        is_joystick = cube == JOYSTICK_SOURCE
        lowest = 1 if is_joystick else HOLDER_FACE
        highest = JOYSTICK_FACES if is_joystick else CUBE_FACES
        face = table.get("face")
        if isinstance(face, bool) or not isinstance(face, int) or not lowest <= face <= highest:
            raise ValidationError(
                f"Face label face must be an integer from {lowest} to {highest}",
                details={"field": f"{field}.face"},
            )
        name = _single_line(table.get("name", ""), f"{field}.name", maximum=MAX_FACE_LABEL_LENGTH)
        color = _single_line(table.get("color", ""), f"{field}.color", maximum=7)
        if color and not _COLOR_PATTERN.fullmatch(color):
            raise ValidationError(
                "A face colour must look like #1a2b3c", details={"field": f"{field}.color"}
            )
        if not name.strip() and not color:
            raise ValidationError("A face label needs a name or a colour", details={"field": field})
        parsed.append(FaceLabelConfig(cube, face, name.strip(), color.lower()))
    if len({(label.cube, label.face) for label in parsed}) != len(parsed):
        raise ValidationError("Each face may have only one label", details={"field": "face_labels"})
    return tuple(parsed)


def _parse_mappings(
    raw_mappings: Sequence[object], cubes: Sequence[CubeConfig]
) -> tuple[RuleMappingConfig, ...]:
    cube_names = {cube.name.casefold(): cube.name for cube in cubes}
    cube_names[JOYSTICK_SOURCE.casefold()] = JOYSTICK_SOURCE
    parsed = tuple(
        _parse_mapping(item, index, cube_names) for index, item in enumerate(raw_mappings)
    )
    if len({(item.cube.casefold(), item.face) for item in parsed}) != len(parsed):
        raise ValidationError(
            "Cube and face mappings must be unique",
            details={"field": "mappings"},
        )
    return parsed


def _parse_mapping(
    value: object,
    index: int,
    cube_names: Mapping[str, str],
) -> RuleMappingConfig:
    field = f"mappings[{index}]"
    mapping = _require_table(value, field)
    _check_keys(mapping, {"cube", "face", "actions", "when"}, field)
    cube_name = _require_string(mapping.get("cube"), f"{field}.cube")
    canonical_cube_name = cube_names.get(cube_name.casefold())
    if canonical_cube_name is None:
        raise ValidationError(
            "Mapping references an unknown cube",
            details={"field": f"{field}.cube"},
        )
    face = mapping.get("face")
    is_joystick = canonical_cube_name == JOYSTICK_SOURCE
    lowest = 1 if is_joystick else HOLDER_FACE
    highest = JOYSTICK_FACES if is_joystick else CUBE_FACES
    if isinstance(face, bool) or not isinstance(face, int) or not lowest <= face <= highest:
        raise ValidationError(
            f"Mapping face must be an integer from {lowest} to {highest}",
            details={"field": f"{field}.face"},
        )
    raw_actions = mapping.get("actions")
    if not isinstance(raw_actions, list) or not raw_actions:
        raise ValidationError(
            "Mapping must contain at least one action",
            details={"field": f"{field}.actions"},
        )
    actions = tuple(
        _parse_rule_action(item, f"{field}.actions[{action_index}]")
        for action_index, item in enumerate(raw_actions)
    )
    raw_when = mapping.get("when")
    when = _parse_condition(raw_when, f"{field}.when") if raw_when is not None else None
    return RuleMappingConfig(canonical_cube_name, face, actions, when)


def _parse_rule_action(value: object, field: str) -> RuleActionConfig:
    action = _require_table(value, field)
    _check_keys(action, {"kind", "action", "parameters", "delay_seconds"}, field)
    kind = _require_string(action.get("kind"), f"{field}.kind")
    name = _require_string(action.get("action"), f"{field}.action")
    if not _ACTION_IDENTIFIER_PATTERN.fullmatch(kind):
        raise ValidationError(
            "Action kind must be a lowercase plugin identifier",
            details={"field": f"{field}.kind"},
        )
    if not _ACTION_IDENTIFIER_PATTERN.fullmatch(name):
        raise ValidationError(
            "Action name must be a lowercase identifier",
            details={"field": f"{field}.action"},
        )
    raw_parameters = _require_table(action.get("parameters", {}), f"{field}.parameters")
    parameters = MappingProxyType(
        {
            key: _freeze_parameter(item, f"{field}.parameters.{key}")
            for key, item in raw_parameters.items()
        }
    )
    delay = action.get("delay_seconds", 0)
    if (
        isinstance(delay, bool)
        or not isinstance(delay, (int, float))
        or not math.isfinite(delay)
        or not 0 <= delay <= MAX_DELAY_SECONDS
    ):
        raise ValidationError(
            f"delay_seconds must be a number from 0 to {MAX_DELAY_SECONDS:g}",
            details={"field": f"{field}.delay_seconds"},
        )
    return RuleActionConfig(kind, name, parameters, float(delay))


def _parse_condition(value: object, field: str) -> RuleConditionConfig | None:
    table = _require_table(value, field)
    _check_keys(table, {"start", "end", "days"}, field)
    start = table.get("start", "")
    end = table.get("end", "")
    for key, text in (("start", start), ("end", end)):
        if not isinstance(text, str) or (text and not _TIME_PATTERN.fullmatch(text)):
            raise ValidationError(
                "A time must look like 18:30", details={"field": f"{field}.{key}"}
            )
    if bool(start) != bool(end):
        raise ValidationError(
            "A time window needs both start and end", details={"field": f"{field}.start"}
        )
    if start and start == end:
        raise ValidationError("start and end must differ", details={"field": f"{field}.end"})
    raw_days = table.get("days", [])
    if (
        not isinstance(raw_days, (list, tuple))
        or any(isinstance(d, bool) or not isinstance(d, int) or not 0 <= d <= 6 for d in raw_days)
        or len(set(raw_days)) != len(raw_days)
    ):
        raise ValidationError(
            "days must be unique numbers from 0 (Monday) to 6 (Sunday)",
            details={"field": f"{field}.days"},
        )
    if not start and not raw_days:
        return None  # an empty condition means "always"
    return RuleConditionConfig(str(start), str(end), tuple(sorted(raw_days)))


def _parse_cube(value: object, index: int) -> CubeConfig:
    field = f"cubes[{index}]"
    cube = _require_table(value, field)
    _check_keys(cube, {"name", "address", "role"}, field)

    name = _require_string(cube.get("name"), f"{field}.name")
    address = _require_string(cube.get("address"), f"{field}.address")
    if not _ADDRESS_PATTERN.fullmatch(address):
        raise ValidationError(
            "Cube address must be a Bluetooth MAC address with six hexadecimal octets",
            details={"field": f"{field}.address"},
        )
    address = address.upper()

    role_value = _require_string(cube.get("role"), f"{field}.role")
    try:
        role = CubeRole(role_value)
    except ValueError as exc:
        raise ValidationError(
            "Cube role must be 'light' or 'music'",
            details={"field": f"{field}.role"},
        ) from exc
    return CubeConfig(name=name, address=address, role=role)


def _require_table(value: object, field: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        raise ValidationError("Expected a TOML table", details={"field": field})
    return value


def _require_string(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError("Expected a non-empty string", details={"field": field})
    return value.strip()


def _require_bool(value: object, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValidationError("Expected a boolean", details={"field": field})
    return value


def _require_finite_number(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError("Expected a finite number", details={"field": field})
    number = float(value)
    if not math.isfinite(number):
        raise ValidationError("Expected a finite number", details={"field": field})
    return number


def _require_int_range(value: object, field: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValidationError(
            f"{field} must be an integer from {minimum} to {maximum}",
            details={"field": field},
        )
    return value


def _check_keys(table: Mapping[str, object], allowed: set[str], field: str) -> None:
    unknown = set(table) - allowed
    if unknown:
        raise ValidationError(
            "Configuration contains unsupported fields",
            details={"field": field, "unknown_fields": sorted(unknown)},
        )


def _parse_matter(value: object) -> MatterConfig:
    table = _require_table(value, "matter")
    _check_keys(
        table,
        {
            "enabled",
            "port",
            "discriminator",
            "vendor_id",
            "product_id",
            "expose_cubes",
            "expose_sensors",
            "device_name",
        },
        "matter",
    )
    enabled = _require_bool(table.get("enabled", False), "matter.enabled")
    port = _require_int_range(table.get("port", DEFAULT_MATTER_PORT), "matter.port", 1, 65535)
    discriminator = _require_int_range(
        table.get("discriminator", DEFAULT_MATTER_DISCRIMINATOR), "matter.discriminator", 0, 4095
    )
    vendor_id = _require_int_range(
        table.get("vendor_id", DEFAULT_MATTER_VENDOR_ID), "matter.vendor_id", 1, 65535
    )
    product_id = _require_int_range(
        table.get("product_id", DEFAULT_MATTER_PRODUCT_ID), "matter.product_id", 1, 65535
    )
    expose_cubes = _require_bool(table.get("expose_cubes", True), "matter.expose_cubes")
    expose_sensors = _require_bool(table.get("expose_sensors", True), "matter.expose_sensors")
    device_name = (
        _single_line(table.get("device_name", "OctaPiHub"), "matter.device_name", maximum=32)
        or "OctaPiHub"
    )
    return MatterConfig(
        enabled=enabled,
        port=port,
        discriminator=discriminator,
        vendor_id=vendor_id,
        product_id=product_id,
        expose_cubes=expose_cubes,
        expose_sensors=expose_sensors,
        device_name=device_name,
    )
