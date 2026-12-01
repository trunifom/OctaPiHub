"""Validated, atomic, and live-applied settings changes."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from octapihub.application.backup import SECTION_ORDER, Bundle, prepare_section
from octapihub.application.cube_service import CubeService
from octapihub.application.hue_service import HueService
from octapihub.application.matrix.service import MatrixDisplayService
from octapihub.application.matter_bridge import MatterBridgeService
from octapihub.application.music.service import MusicService
from octapihub.application.sense_hat_service import SenseHatService
from octapihub.application.smarthome import SmartHomeService, secret_key
from octapihub.core.config import (
    AppConfig,
    load_config,
    save_config,
    with_cubes_table,
    with_face_labels_table,
    with_hue_table,
    with_mappings_table,
    with_matter_table,
    with_music_table,
    with_sense_hat_table,
    with_smarthome_table,
    with_timezone,
)
from octapihub.core.errors import ConfigurationError, ValidationError
from octapihub.core.timezone import TimeSettings

logger = logging.getLogger(__name__)

KEEP_BACKUPS = 5
_STAMP = re.compile(r"^\d{8}-\d{6}$")


@dataclass(frozen=True, slots=True)
class BackupInfo:
    """One earlier version of the configuration file (a ``.bak-<time>`` copy)."""

    name: str  # the stamp, e.g. 20261126-153012
    created: datetime  # UTC
    size: int


class SecretWriter(Protocol):
    """Where connection passwords and tokens are kept."""

    def set(self, key: str, value: str) -> None: ...

    def delete(self, key: str) -> bool: ...


class SettingsManager:
    """Own the current configuration and apply Sense HAT changes safely.

    A change is validated first, then written atomically, and only then applied to the
    running service. Invalid input never touches the file or the running service.
    Changes are serialized so two simultaneous saves cannot interleave.
    """

    def __init__(
        self,
        path: str | Path,
        config: AppConfig,
        service: SenseHatService,
        hue: HueService | None = None,
        cubes: CubeService | None = None,
        matrix: MatrixDisplayService | None = None,
        music: MusicService | None = None,
        smarthome: SmartHomeService | None = None,
        secrets: SecretWriter | None = None,
        time_settings: TimeSettings | None = None,
        matter: MatterBridgeService | None = None,
    ) -> None:
        self._path = Path(path)
        self._config = config
        self._service = service
        self._hue = hue
        self._cubes = cubes
        self._matrix = matrix
        self._music = music
        self._smarthome = smarthome
        self._secrets = secrets
        self._time = time_settings
        self._matter = matter
        self._lock = asyncio.Lock()

    @property
    def config(self) -> AppConfig:
        """The configuration currently saved and applied."""
        return self._config

    async def apply_sense_hat(self, table: Mapping[str, object]) -> AppConfig:
        """Validate, save, and restart the Sense HAT service with ``table``.

        Raises:
            ValidationError: If the table is invalid (nothing is saved).
            ConfigurationError: If the file cannot be written (service is unchanged).
        """
        async with self._lock:
            candidate = with_sense_hat_table(self._config, table)
            await asyncio.to_thread(self._backup_file)
            await asyncio.to_thread(save_config, self._path, candidate)
            self._config = candidate
            await self._live_sense_hat(candidate)
            logger.info("Sense HAT settings saved and applied")
            return candidate

    async def apply_hue(self, table: Mapping[str, object]) -> AppConfig:
        """Validate, save, and apply new Hue connection settings.

        Raises:
            ValidationError: If the table is invalid (nothing is saved).
            ConfigurationError: If the file cannot be written (service is unchanged).
        """
        async with self._lock:
            candidate = with_hue_table(self._config, table)
            await asyncio.to_thread(self._backup_file)
            await asyncio.to_thread(save_config, self._path, candidate)
            self._config = candidate
            await self._live_hue(candidate)
            logger.info("Hue settings saved and applied")
            return candidate

    async def apply_mappings(
        self, raw_mappings: Sequence[object], raw_labels: Sequence[object] | None = None
    ) -> AppConfig:
        """Validate, save, and switch the running rules to new cube mappings (and labels).

        Face names and colours (``raw_labels``) are saved together with the mappings. The file
        is written first; if the running rules then reject the change (for example a plugin is
        missing) the previous file content is restored, so file and running state never
        disagree.

        Raises:
            ValidationError: If a mapping or label is invalid (nothing is saved).
            ConfigurationError: If the file cannot be written (nothing changes).
            PluginError: A needed plugin is missing (file and rules stay unchanged).
        """
        async with self._lock:
            candidate = with_mappings_table(self._config, raw_mappings)
            if raw_labels is not None:
                candidate = with_face_labels_table(candidate, raw_labels)
            previous = self._config
            if self._cubes is not None:
                # Validate against the running pipeline before touching the file.
                await self._cubes.update_config(candidate)
            try:
                await asyncio.to_thread(self._backup_file)
                await asyncio.to_thread(save_config, self._path, candidate)
            except Exception:
                if self._cubes is not None:
                    await self._cubes.update_config(previous)
                raise
            self._config = candidate
            logger.info("Cube mappings saved and applied")
            return candidate

    async def apply_cubes(self, raw_cubes: Sequence[object]) -> AppConfig:
        """Validate, save, and restart the cube connections with a new cube list.

        Mappings and face names of removed cubes are dropped. The cubes reconnect.

        Raises:
            ValidationError: If the list is invalid (nothing is saved).
            ConfigurationError: If the file cannot be written (nothing changes).
        """
        async with self._lock:
            candidate = with_cubes_table(self._config, raw_cubes)
            await asyncio.to_thread(self._backup_file)
            await asyncio.to_thread(save_config, self._path, candidate)
            self._config = candidate
            if self._cubes is not None:
                await self._cubes.reconfigure(candidate)
            if self._matter is not None:
                await self._matter.reconfigure(candidate)
            logger.info("Cube list saved: %d cube(s)", len(candidate.cubes))
            return candidate

    async def apply_music(self, table: Mapping[str, object]) -> AppConfig:
        """Validate, save, and apply new music settings (targets, playlists, folder).

        Raises:
            ValidationError: If the table is invalid (nothing is saved).
            ConfigurationError: If the file cannot be written (service is unchanged).
        """
        async with self._lock:
            candidate = with_music_table(self._config, table)
            await asyncio.to_thread(self._backup_file)
            await asyncio.to_thread(save_config, self._path, candidate)
            self._config = candidate
            await self._live_music(candidate)
            logger.info("Music settings saved and applied")
            return candidate

    # ----- live application (shared by single saves and imports) -----

    async def _live_sense_hat(self, candidate: AppConfig) -> None:
        if self._matrix is not None:
            await self._matrix.stop()  # it uses the port that is about to be replaced
        await self._service.restart(candidate.sense_hat)
        if self._matrix is not None:
            await self._matrix.restart(
                candidate.sense_hat.matrix,
                joystick_enabled=candidate.sense_hat.joystick_enabled,
            )

    async def _live_hue(self, candidate: AppConfig) -> None:
        if self._hue is not None:
            await self._hue.reconfigure(candidate.hue)

    async def _live_smarthome(self, candidate: AppConfig) -> None:
        if self._smarthome is not None:
            self._smarthome.reconfigure(candidate.smarthome)

    async def _live_time(self, candidate: AppConfig) -> None:
        if self._time is not None:
            self._time.apply(candidate.timezone)

    async def _live_music(self, candidate: AppConfig) -> None:
        if self._music is not None:
            await self._music.reconfigure(candidate.music)

    # ----- earlier versions -----

    def list_backups(self) -> list[BackupInfo]:
        """The saved earlier versions of the configuration file, newest first."""
        found: list[BackupInfo] = []
        prefix = f"{self._path.name}.bak-"
        try:
            candidates = list(self._path.parent.glob(f"{self._path.name}.bak-*"))
        except OSError:
            return []
        for candidate in candidates:
            stamp = candidate.name.removeprefix(prefix)
            if not _STAMP.fullmatch(stamp):
                continue
            try:
                created = datetime.strptime(stamp, "%Y%m%d-%H%M%S").replace(tzinfo=UTC)
                size = candidate.stat().st_size
            except (ValueError, OSError):
                continue
            found.append(BackupInfo(stamp, created, size))
        return sorted(found, key=lambda info: info.name, reverse=True)

    async def restore_backup(self, name: str) -> list[str]:
        """Go back to an earlier version; the current one is saved first.

        The old file is read and validated completely before anything changes, and the
        running services are switched over like after an import.

        Raises:
            ValidationError: Unknown version, or its content is no longer valid (nothing changes).
            ConfigurationError: The version cannot be read or the file cannot be written.
        """
        if not _STAMP.fullmatch(name):
            raise ValidationError(
                "Invalid backup name", user_message="Diese frühere Version gibt es nicht."
            )
        source = self._path.with_name(f"{self._path.name}.bak-{name}")
        if not source.is_file():
            raise ValidationError(
                "Unknown backup", user_message="Diese frühere Version gibt es nicht (mehr)."
            )
        async with self._lock:
            candidate = await asyncio.to_thread(load_config, source)
            previous = self._config
            await asyncio.to_thread(self._backup_file)
            if self._cubes is not None:
                await self._cubes.reconfigure(candidate)
            try:
                await asyncio.to_thread(save_config, self._path, candidate)
            except Exception:
                if self._cubes is not None:
                    await self._cubes.reconfigure(previous)
                raise
            self._config = candidate
            failed: list[str] = []
            for key, live in (
                ("sense_hat", self._live_sense_hat),
                ("hue", self._live_hue),
                ("smarthome", self._live_smarthome),
                ("time", self._live_time),
                ("music", self._live_music),
            ):
                try:
                    await live(candidate)
                except Exception:
                    logger.exception("Restored %s settings could not be applied live", key)
                    failed.append(key)
            if self._smarthome is not None:
                self._smarthome.reconfigure(candidate.smarthome)
            if self._time is not None:
                self._time.apply(candidate.timezone)
            notes = [
                "Zugangsdaten (Token, Hue-Schlüssel, Smart-Home-Passwörter) werden nicht "
                "zurückgesetzt; sie bleiben, wie sie sind."
            ]
            if failed:
                notes.append(
                    "Gespeichert, aber nicht alles ließ sich sofort anwenden. "
                    "Bitte starten Sie den Dienst neu."
                )
            logger.info("Configuration restored from backup %s", name)
            return notes

    # ----- import -----

    def _backup_file(self) -> Path | None:
        """Copy the current file to ``<name>.bak-<time>`` and keep the newest few copies.

        Nothing is copied if the file is unusable (a good older copy must not be pushed out by
        a broken one after a fallback start), if it equals the newest copy already, or if a
        copy of this second exists.
        """
        if not self._path.exists():
            return None
        try:
            load_config(self._path)
        except (ConfigurationError, ValidationError):
            return None
        stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        target = self._path.with_name(f"{self._path.name}.bak-{stamp}")
        try:
            existing = sorted(self.list_backups(), key=lambda info: info.name, reverse=True)
            newest = (
                self._path.with_name(f"{self._path.name}.bak-{existing[0].name}")
                if existing
                else None
            )
            if target.exists() or (
                newest is not None and newest.read_bytes() == self._path.read_bytes()
            ):
                return newest if newest is not None else target
            shutil.copy2(self._path, target)
            backups = sorted(self._path.parent.glob(f"{self._path.name}.bak-*"))
            for old in backups[:-KEEP_BACKUPS]:
                old.unlink(missing_ok=True)
        except OSError as exc:
            raise ConfigurationError(
                "Could not back up the configuration file",
                user_message="Die bisherigen Einstellungen konnten nicht gesichert werden. "
                "Es wurde nichts geändert.",
                details={"reason": exc.strerror or type(exc).__name__},
            ) from exc
        return target

    async def apply_bundle(
        self, bundle: Bundle, sections: Sequence[str], target_cube: str = ""
    ) -> list[str]:
        """Import the chosen ``sections`` of an export; all or nothing.

        Every section is validated against the current configuration first. The current file
        is copied to a backup, the new file is written atomically, and the running services
        are switched over. Returns notes for the user.

        Raises:
            ValidationError: A section is missing or does not fit (nothing changes).
            ConfigurationError: The backup or the file could not be written (nothing changes).
        """
        async with self._lock:
            wanted = [key for key in SECTION_ORDER if key in sections]
            missing = [key for key in wanted if key not in bundle.sections]
            if not wanted or missing or set(sections) - set(SECTION_ORDER):
                raise ValidationError(
                    "Import selection does not match the file",
                    user_message="Die Auswahl passt nicht zur Export-Datei.",
                )
            candidate = self._config
            notes: list[str] = []
            for key in wanted:
                candidate, extra = prepare_section(
                    candidate, key, bundle.sections[key], target_cube
                )
                notes.extend(extra)
            previous = self._config
            await asyncio.to_thread(self._backup_file)
            if ({"mappings", "cube", "labels"} & set(wanted)) and self._cubes is not None:
                await self._cubes.update_config(candidate)
            try:
                await asyncio.to_thread(save_config, self._path, candidate)
            except Exception:
                if ({"mappings", "cube", "labels"} & set(wanted)) and self._cubes is not None:
                    await self._cubes.update_config(previous)
                raise
            self._config = candidate
            failed: list[str] = []
            for key, live in (
                ("sense_hat", self._live_sense_hat),
                ("hue", self._live_hue),
                ("music", self._live_music),
                ("playlists", self._live_music),
            ):
                if key in wanted:
                    try:
                        await live(candidate)
                    except Exception:
                        logger.exception("Imported %s settings could not be applied live", key)
                        failed.append(key)
            if failed:
                notes.append(
                    "Gespeichert, aber nicht alles ließ sich sofort anwenden. "
                    "Bitte starten Sie den Dienst neu."
                )
            logger.info("Imported settings: %s", ", ".join(wanted))
            return notes

    async def apply_smarthome(
        self, table: Mapping[str, object], secrets: Mapping[str, str] | None = None
    ) -> AppConfig:
        """Validate, save, and apply smart-home settings (new secrets go to the secrets file).

        Secrets of removed connections are deleted. Nothing changes if validation fails.

        Raises:
            ValidationError: If the table is invalid (nothing is saved).
            ConfigurationError: If the file cannot be written.
            SecretsError: If a secret cannot be stored (the settings are not saved then).
        """
        async with self._lock:
            candidate = with_smarthome_table(self._config, table)
            await asyncio.to_thread(self._backup_file)
            written: list[str] = []
            if self._secrets is not None:
                for connection_id, value in (secrets or {}).items():
                    await asyncio.to_thread(self._secrets.set, secret_key(connection_id), value)
                    written.append(connection_id)
            try:
                await asyncio.to_thread(save_config, self._path, candidate)
            except Exception:
                # Do not leave secrets behind for connections that were never saved.
                known = {c.id for c in self._config.smarthome.connections}
                if self._secrets is not None:
                    for connection_id in written:
                        if connection_id not in known:
                            await asyncio.to_thread(self._secrets.delete, secret_key(connection_id))
                raise
            removed = {c.id for c in self._config.smarthome.connections} - {
                c.id for c in candidate.smarthome.connections
            }
            self._config = candidate
            if self._secrets is not None:
                for connection_id in removed:
                    await asyncio.to_thread(self._secrets.delete, secret_key(connection_id))
            if self._smarthome is not None:
                self._smarthome.reconfigure(candidate.smarthome)
            logger.info("Smart-home settings saved and applied")
            return candidate

    async def apply_matter(self, table: Mapping[str, object]) -> AppConfig:
        """Validate, save, and apply local Matter Bridge settings."""
        async with self._lock:
            candidate = with_matter_table(self._config, table)
            await asyncio.to_thread(self._backup_file)
            await asyncio.to_thread(save_config, self._path, candidate)
            self._config = candidate
            if self._matter is not None:
                await self._matter.reconfigure(candidate)
            logger.info("Matter bridge settings saved and applied")
            return candidate

    async def apply_timezone(self, name: str) -> AppConfig:
        """Validate, save, and apply the time zone (``""`` = follow the system).

        Raises:
            ValidationError: If the name is not a known time zone (nothing is saved).
            ConfigurationError: If the file cannot be written (the zone stays as it was).
        """
        async with self._lock:
            candidate = with_timezone(self._config, name)
            await asyncio.to_thread(self._backup_file)
            await asyncio.to_thread(save_config, self._path, candidate)
            self._config = candidate
            if self._time is not None:
                self._time.apply(candidate.timezone)
            logger.info("Time zone set to %s", candidate.timezone or "automatic")
            return candidate
