"""TOML loading, serialization, and section update helpers for configuration."""

from __future__ import annotations

import json
import os
import tempfile
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path

from octapihub.core.config.models import (
    _SENSE_HAT_SENSOR_IDS,
    JOYSTICK_SOURCE,
    MAX_CUBES,
    AppConfig,
    HueConfig,
    MatterConfig,
    MusicConfig,
    RuleConditionConfig,
    RuleMappingConfig,
    SenseHatConfig,
    SmartHomeConfig,
    logger,
)
from octapihub.core.config.parsing import (
    _parse_cube,
    _parse_face_labels,
    _parse_hue,
    _parse_mappings,
    _parse_matter,
    _parse_music,
    _parse_sense_hat,
    _parse_smarthome,
    _parse_timezone,
    parse_config,
)
from octapihub.core.errors import ConfigurationError, ValidationError


def load_config(path: str | Path) -> AppConfig:
    """Read and validate a TOML configuration file.

    Raises:
        ConfigurationError: If the file cannot be read, is invalid TOML, or uses an
            unsupported schema version.
        ValidationError: If a value violates the supported configuration schema.
    """
    try:
        with Path(path).open("rb") as config_file:
            data = tomllib.load(config_file)
    except OSError as exc:
        raise ConfigurationError(
            "Could not read the configuration file",
            details={"reason": exc.strerror or type(exc).__name__},
        ) from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigurationError(
            "Configuration file is not valid TOML",
            details={"reason": str(exc)},
        ) from exc
    return parse_config(data)


def save_config(path: str | Path, config: AppConfig) -> None:
    """Validate and atomically persist configuration as UTF-8 TOML.

    The temporary file is created beside the destination, flushed to disk, and then
    atomically replaces it. A failure before replacement leaves the current file intact.
    """
    contents = _serialize_config(config)
    target = Path(path)
    temporary_path: Path | None = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{target.name}.",
            suffix=".tmp",
            dir=target.parent,
        )
        temporary_path = Path(temporary_name)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as config_file:
            config_file.write(contents)
            config_file.flush()
            os.fsync(config_file.fileno())
        os.replace(temporary_path, target)
    except OSError as exc:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError as cleanup_error:
                logger.error(
                    "Could not remove temporary configuration file (%s)",
                    type(cleanup_error).__name__,
                )
        raise ConfigurationError(
            "Could not atomically write the configuration file",
            user_message="Die Einstellungen konnten nicht sicher gespeichert werden.",
            details={"reason": exc.strerror or type(exc).__name__},
        ) from exc


def sense_hat_table(sense_hat: SenseHatConfig) -> dict[str, object]:
    """Return the Sense HAT settings as a plain TOML-shaped table for editing."""
    data: dict[str, object] = {
        "enabled": sense_hat.enabled,
        "hardware_version": sense_hat.hardware_version.value,
        "temperature_correction_factor": sense_hat.temperature_correction_factor,
        "temperature_offset_c": sense_hat.temperature_offset_c,
        "color_gain": sense_hat.color_gain,
        "color_integration_cycles": sense_hat.color_integration_cycles,
        "sensors": {
            sensor_id: {
                "enabled": sensor.enabled,
                "interval_seconds": sensor.interval_seconds,
                "history_enabled": sensor.history_enabled,
                "presentation": sensor.presentation.value,
                "precision": sensor.precision,
            }
            for sensor_id, sensor in sense_hat.sensors.items()
        },
        "history": {
            "enabled": sense_hat.history.enabled,
            "retention_days": sense_hat.history.retention_days,
            "database_path": sense_hat.history.database_path,
        },
        "matrix": {
            "enabled": sense_hat.matrix.enabled,
            "rotation": sense_hat.matrix.rotation,
            "low_light": sense_hat.matrix.low_light,
            "ambient_brightness": sense_hat.matrix.ambient_brightness,
            "brightness": sense_hat.matrix.brightness,
            "default_view": sense_hat.matrix.default_view,
            "views": list(sense_hat.matrix.views),
            "auto_cycle_seconds": sense_hat.matrix.auto_cycle_seconds,
            "night_enabled": sense_hat.matrix.night_enabled,
            "night_start": sense_hat.matrix.night_start,
            "night_end": sense_hat.matrix.night_end,
            "night_mode": sense_hat.matrix.night_mode,
        },
        "joystick": {"enabled": sense_hat.joystick_enabled},
    }
    return data


def hue_table(hue: HueConfig) -> dict[str, object]:
    """Return the Hue settings as a plain TOML-shaped table for editing."""
    return {
        "enabled": hue.enabled,
        "host": hue.host,
        "port": hue.port,
        "ca_file": hue.ca_file,
        "tls_server_name": hue.tls_server_name,
        "pinned_cert_sha256": hue.pinned_cert_sha256,
    }


def condition_table(condition: RuleConditionConfig) -> dict[str, object]:
    """A condition as a plain TOML-shaped table (empty parts are left out)."""
    table: dict[str, object] = {}
    if condition.start:
        table["start"] = condition.start
        table["end"] = condition.end
    if condition.days:
        table["days"] = list(condition.days)
    return table


def mapping_table(mapping: RuleMappingConfig) -> dict[str, object]:
    """One cube mapping as a plain TOML-shaped table."""
    entry: dict[str, object] = {
        "cube": mapping.cube,
        "face": mapping.face,
        "actions": [
            {
                "kind": action.kind,
                "action": action.action,
                "parameters": _thaw_parameter(action.parameters),
                **({"delay_seconds": action.delay_seconds} if action.delay_seconds else {}),
            }
            for action in mapping.actions
        ],
    }
    if mapping.when is not None:
        entry["when"] = condition_table(mapping.when)
    return entry


def mappings_table(config: AppConfig) -> list[dict[str, object]]:
    """Return the cube mappings as plain TOML-shaped tables for editing."""
    return [mapping_table(mapping) for mapping in config.mappings]


def with_mappings_table(config: AppConfig, raw_mappings: Sequence[object]) -> AppConfig:
    """Return ``config`` with replaced, fully validated cube mappings.

    Raises:
        ValidationError: If any mapping violates the schema.
    """
    return replace(config, mappings=_parse_mappings(raw_mappings, config.cubes))


def smarthome_table(smarthome: SmartHomeConfig) -> dict[str, object]:
    """Return the smart-home settings as a plain TOML-shaped table for editing."""
    return {
        "connections": [
            {
                "id": c.id,
                "name": c.name,
                "kind": c.kind.value,
                "address": c.address,
                "tls": c.tls,
                "username": c.username,
            }
            for c in smarthome.connections
        ],
        "actions": [
            {
                key: value
                for key, value in {
                    "id": a.id,
                    "name": a.name,
                    "kind": a.kind.value,
                    "connection": a.connection,
                    "url": a.url,
                    "method": a.method,
                    "body": a.body,
                    "content_type": a.content_type,
                    "topic": a.topic,
                    "payload": a.payload,
                    "retain": a.retain,
                    "qos": a.qos,
                    "service": a.service,
                    "entity_id": a.entity_id,
                    "data": a.data,
                }.items()
                if value not in ("", False, 0) or key in ("id", "name", "kind")
            }
            for a in smarthome.actions
        ],
    }


def matter_table(matter: MatterConfig) -> dict[str, object]:
    """Return the local Matter bridge settings as a plain TOML-shaped table."""
    return {
        "enabled": matter.enabled,
        "port": matter.port,
        "discriminator": matter.discriminator,
        "vendor_id": matter.vendor_id,
        "product_id": matter.product_id,
        "expose_cubes": matter.expose_cubes,
        "expose_sensors": matter.expose_sensors,
        "device_name": matter.device_name,
    }


def with_matter_table(config: AppConfig, table: Mapping[str, object]) -> AppConfig:
    """Return ``config`` with replaced, fully validated Matter settings."""
    return replace(config, matter=_parse_matter(table))


def with_smarthome_table(config: AppConfig, table: Mapping[str, object]) -> AppConfig:
    """Return ``config`` with replaced, fully validated smart-home settings.

    Raises:
        ValidationError: If any value violates the schema.
    """
    return replace(config, smarthome=_parse_smarthome(table))


def cubes_table(config: AppConfig) -> list[dict[str, object]]:
    """Return the cube list as plain TOML-shaped tables for editing."""
    return [
        {"name": cube.name, "address": cube.address, "role": cube.role.value}
        for cube in config.cubes
    ]


def with_cubes_table(config: AppConfig, raw_cubes: Sequence[object]) -> AppConfig:
    """Return ``config`` with a new, validated cube list.

    Mappings and face labels of cubes that are no longer in the list are dropped, so the
    result is always consistent.

    Raises:
        ValidationError: If the list or any cube violates the schema.
    """
    if not isinstance(raw_cubes, list) or not 1 <= len(raw_cubes) <= MAX_CUBES:
        raise ValidationError(
            f"cubes must contain from 1 to {MAX_CUBES} cubes", details={"field": "cubes"}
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
    names = {cube.name.casefold() for cube in cubes} | {JOYSTICK_SOURCE.casefold()}
    return replace(
        config,
        cubes=cubes,
        mappings=tuple(m for m in config.mappings if m.cube.casefold() in names),
        face_labels=tuple(label for label in config.face_labels if label.cube.casefold() in names),
    )


def face_labels_table(config: AppConfig) -> list[dict[str, object]]:
    """Return the face names and colours as plain TOML-shaped tables for editing."""
    return [
        {
            "cube": label.cube,
            "face": label.face,
            **({"name": label.name} if label.name else {}),
            **({"color": label.color} if label.color else {}),
        }
        for label in config.face_labels
    ]


def with_face_labels_table(config: AppConfig, raw_labels: Sequence[object]) -> AppConfig:
    """Return ``config`` with replaced, fully validated face names and colours.

    Raises:
        ValidationError: If any entry violates the schema.
    """
    return replace(config, face_labels=_parse_face_labels(raw_labels, config.cubes))


def music_table(music: MusicConfig) -> dict[str, object]:
    """Return the music settings as a plain TOML-shaped table for editing."""
    return {
        "enabled": music.enabled,
        "library_dir": music.library_dir,
        "media_host": music.media_host,
        "targets": [
            {
                "id": t.id,
                "name": t.name,
                "kind": t.kind.value,
                "device": t.device,
                "bluetooth_address": t.bluetooth_address,
                "volume": t.volume,
            }
            for t in music.targets
        ],
        "playlists": [
            {
                "id": p.id,
                "name": p.name,
                "source": p.source,
                "target": p.target,
                "shuffle": p.shuffle,
                "repeat": p.repeat.value,
                **({"volume": p.volume} if p.volume is not None else {}),
            }
            for p in music.playlists
        ],
    }


def with_music_table(config: AppConfig, table: Mapping[str, object]) -> AppConfig:
    """Return ``config`` with replaced, fully validated music settings.

    Raises:
        ValidationError: If any music value violates the schema.
    """
    return replace(config, music=_parse_music(table))


def with_timezone(config: AppConfig, name: object) -> AppConfig:
    """Return ``config`` with a validated time zone (``""`` = the system's zone).

    Raises:
        ValidationError: If the name is not a known time zone.
    """
    return replace(config, timezone=_parse_timezone(name))


def with_hue_table(config: AppConfig, table: Mapping[str, object]) -> AppConfig:
    """Return ``config`` with a replaced, fully validated Hue table.

    Raises:
        ValidationError: If any Hue value violates the schema.
    """
    return replace(config, hue=_parse_hue(table))


def with_sense_hat_table(config: AppConfig, table: Mapping[str, object]) -> AppConfig:
    """Return ``config`` with a replaced, fully validated Sense HAT table.

    Raises:
        ValidationError: If any Sense HAT value violates the schema.
    """
    return replace(config, sense_hat=_parse_sense_hat(table))


def config_to_toml(config: AppConfig) -> str:
    """Return the validated configuration as TOML text (no file is written)."""
    return _serialize_config(config)


def _serialize_config(config: AppConfig) -> str:
    sense_hat_data = sense_hat_table(config.sense_hat)
    data: dict[str, object] = {
        "schema_version": config.schema_version,
        "bluetooth": {"adapter": config.bluetooth.adapter},
        "debounce_ms": config.debounce_ms,
        "cubes": [
            {"name": cube.name, "address": cube.address, "role": cube.role.value}
            for cube in config.cubes
        ],
        "mappings": mappings_table(config),
        "sense_hat": sense_hat_data,
        "hue": hue_table(config.hue),
        "music": music_table(config.music),
        "face_labels": face_labels_table(config),
        "smarthome": smarthome_table(config.smarthome),
        "matter": matter_table(config.matter),
        "timezone": config.timezone,
    }
    validated = parse_config(data)
    lines = [
        f"schema_version = {validated.schema_version}",
        f"debounce_ms = {validated.debounce_ms}",
        *([f"timezone = {_toml_string(validated.timezone)}"] if validated.timezone else []),
        "",
        "[bluetooth]",
        f"adapter = {_toml_string(validated.bluetooth.adapter)}",
    ]
    for cube in validated.cubes:
        lines.extend(
            [
                "",
                "[[cubes]]",
                f"name = {_toml_string(cube.name)}",
                f"address = {_toml_string(cube.address)}",
                f"role = {_toml_string(cube.role.value)}",
            ]
        )
    for mapping in validated.mappings:
        lines.extend(
            [
                "",
                "[[mappings]]",
                f"cube = {_toml_string(mapping.cube)}",
                f"face = {mapping.face}",
            ]
        )
        if mapping.when is not None:
            lines.append(f"when = {_toml_value(condition_table(mapping.when))}")
        for action in mapping.actions:
            lines.extend(
                [
                    "",
                    "[[mappings.actions]]",
                    f"kind = {_toml_string(action.kind)}",
                    f"action = {_toml_string(action.action)}",
                    f"parameters = {_toml_value(action.parameters)}",
                    *([f"delay_seconds = {action.delay_seconds}"] if action.delay_seconds else []),
                ]
            )
    if validated.matter != MatterConfig():
        m = validated.matter
        lines.extend(
            [
                "",
                "[matter]",
                f"enabled = {_toml_value(m.enabled)}",
                f"port = {m.port}",
                f"discriminator = {m.discriminator}",
                f"vendor_id = {m.vendor_id}",
                f"product_id = {m.product_id}",
                f"expose_cubes = {_toml_value(m.expose_cubes)}",
                f"expose_sensors = {_toml_value(m.expose_sensors)}",
                f"device_name = {_toml_string(m.device_name)}",
            ]
        )
    for connection in validated.smarthome.connections:
        lines.extend(
            [
                "",
                "[[smarthome.connections]]",
                f"id = {_toml_string(connection.id)}",
                f"name = {_toml_string(connection.name)}",
                f"kind = {_toml_string(connection.kind.value)}",
                f"address = {_toml_string(connection.address)}",
                f"tls = {_toml_value(connection.tls)}",
                f"username = {_toml_string(connection.username)}",
            ]
        )
    for action in smarthome_table(validated.smarthome)["actions"]:  # type: ignore[attr-defined]
        lines.extend(["", "[[smarthome.actions]]"])
        for key, value in action.items():
            lines.append(f"{key} = {_toml_value(value)}")
    for label in validated.face_labels:
        lines.extend(
            ["", "[[face_labels]]", f"cube = {_toml_string(label.cube)}", f"face = {label.face}"]
        )
        if label.name:
            lines.append(f"name = {_toml_string(label.name)}")
        if label.color:
            lines.append(f"color = {_toml_string(label.color)}")
    sense_hat = validated.sense_hat
    lines.extend(
        [
            "",
            "[sense_hat]",
            f"enabled = {_toml_value(sense_hat.enabled)}",
            f"hardware_version = {_toml_string(sense_hat.hardware_version.value)}",
            "temperature_correction_factor = "
            f"{_toml_value(sense_hat.temperature_correction_factor)}",
            f"temperature_offset_c = {_toml_value(sense_hat.temperature_offset_c)}",
            f"color_gain = {sense_hat.color_gain}",
            f"color_integration_cycles = {sense_hat.color_integration_cycles}",
            "",
            "[sense_hat.history]",
            f"enabled = {_toml_value(sense_hat.history.enabled)}",
            f"retention_days = {sense_hat.history.retention_days}",
            f"database_path = {_toml_string(sense_hat.history.database_path)}",
            "",
            "[sense_hat.matrix]",
            f"enabled = {_toml_value(sense_hat.matrix.enabled)}",
            f"rotation = {sense_hat.matrix.rotation}",
            f"low_light = {_toml_value(sense_hat.matrix.low_light)}",
            f"ambient_brightness = {_toml_value(sense_hat.matrix.ambient_brightness)}",
            f"brightness = {sense_hat.matrix.brightness}",
            f"default_view = {_toml_string(sense_hat.matrix.default_view)}",
            f"views = {_toml_value(list(sense_hat.matrix.views))}",
            f"auto_cycle_seconds = {sense_hat.matrix.auto_cycle_seconds}",
            f"night_enabled = {_toml_value(sense_hat.matrix.night_enabled)}",
            f"night_start = {_toml_string(sense_hat.matrix.night_start)}",
            f"night_end = {_toml_string(sense_hat.matrix.night_end)}",
            f"night_mode = {_toml_string(sense_hat.matrix.night_mode)}",
            "",
            "[sense_hat.joystick]",
            f"enabled = {_toml_value(sense_hat.joystick_enabled)}",
        ]
    )
    hue = validated.hue
    lines.extend(
        [
            "",
            "[hue]",
            f"enabled = {_toml_value(hue.enabled)}",
            f"host = {_toml_string(hue.host)}",
            f"port = {hue.port}",
            f"ca_file = {_toml_string(hue.ca_file)}",
            f"tls_server_name = {_toml_string(hue.tls_server_name)}",
            *(
                [f"pinned_cert_sha256 = {_toml_string(hue.pinned_cert_sha256)}"]
                if hue.pinned_cert_sha256
                else []
            ),
        ]
    )
    music = validated.music
    lines.extend(
        [
            "",
            "[music]",
            f"enabled = {_toml_value(music.enabled)}",
            f"library_dir = {_toml_string(music.library_dir)}",
            f"media_host = {_toml_string(music.media_host)}",
        ]
    )
    for target in music.targets:
        lines.extend(
            [
                "",
                "[[music.targets]]",
                f"id = {_toml_string(target.id)}",
                f"name = {_toml_string(target.name)}",
                f"kind = {_toml_string(target.kind.value)}",
                f"device = {_toml_string(target.device)}",
                f"bluetooth_address = {_toml_string(target.bluetooth_address)}",
                f"volume = {target.volume}",
            ]
        )
    for playlist in music.playlists:
        lines.extend(
            [
                "",
                "[[music.playlists]]",
                f"id = {_toml_string(playlist.id)}",
                f"name = {_toml_string(playlist.name)}",
                f"source = {_toml_string(playlist.source)}",
                f"target = {_toml_string(playlist.target)}",
                f"shuffle = {_toml_value(playlist.shuffle)}",
                f"repeat = {_toml_string(playlist.repeat.value)}",
            ]
        )
        if playlist.volume is not None:
            lines.append(f"volume = {playlist.volume}")
    for sensor_id in _SENSE_HAT_SENSOR_IDS:
        sensor = sense_hat.sensors[sensor_id]
        lines.extend(
            [
                "",
                f"[sense_hat.sensors.{sensor_id}]",
                f"enabled = {_toml_value(sensor.enabled)}",
                f"interval_seconds = {sensor.interval_seconds}",
                f"history_enabled = {_toml_value(sensor.history_enabled)}",
                f"presentation = {_toml_string(sensor.presentation.value)}",
                f"precision = {sensor.precision}",
            ]
        )
    contents = "\n".join(lines) + "\n"
    try:
        round_tripped = parse_config(tomllib.loads(contents))
    except tomllib.TOMLDecodeError as exc:
        raise ValidationError(
            "Configuration values cannot be represented as valid TOML",
            details={"reason": str(exc)},
        ) from exc
    if round_tripped != validated:
        raise ValidationError("Serialized configuration does not round-trip exactly")
    return contents


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _toml_value(value: object) -> str:
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, (tuple, list)):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    if isinstance(value, Mapping):
        entries = (f"{_toml_string(key)} = {_toml_value(value[key])}" for key in sorted(value))
        return "{ " + ", ".join(entries) + " }"
    raise ValidationError(
        "Configuration contains a value that cannot be represented in TOML",
        details={"value_type": type(value).__name__},
    )


def _thaw_parameter(value: object) -> object:
    if isinstance(value, Mapping):
        return {key: _thaw_parameter(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_parameter(item) for item in value]
    return value
