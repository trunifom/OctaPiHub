"""Cube configuration, scanning, templates, trigger, pause, and mapping routes."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, Response

from octapihub.application.backup import Bundle
from octapihub.application.ble_scan import FoundDevice
from octapihub.application.cube_templates import TEMPLATES, template_by_id, template_profile
from octapihub.core.config import JOYSTICK_FACE_LABELS, JOYSTICK_SOURCE, MAX_CUBES
from octapihub.core.errors import OctaPiHubError, ValidationError
from octapihub.web import forms
from octapihub.web.presenter import build_cube_tiles

if TYPE_CHECKING:
    from octapihub.web.app import WebBackend

Page = Callable[..., Response]
ReadForm = Callable[[Request], Awaitable[tuple[dict[str, str], str]]]
AccessProblem = Callable[[str | None, str], tuple[int, str, str, str] | None]

SCAN_SECONDS = 6.0
logger = logging.getLogger(__name__)


def forms_label(source: str, face: int) -> str:
    if source == JOYSTICK_SOURCE:
        return (
            JOYSTICK_FACE_LABELS[face]
            if 0 <= face < len(JOYSTICK_FACE_LABELS)
            else f"Richtung {face}"
        )
    return "Halterung" if face == 0 else f"Seite {face}"


def register_cube_routes(
    app: FastAPI,
    backend: WebBackend,
    page: Page,
    read_form: ReadForm,
    access_problem: AccessProblem,
) -> None:
    """Register ``/cubes`` and ``/cubes/*`` routes."""

    def mapping_context(
        values: dict[str, str],
        errors: dict[str, str],
        banner: dict[str, str] | None,
        found_cubes: list[FoundDevice] | None = None,
    ) -> dict[str, Any]:
        scenes = {scene.id: scene.name for scene in backend.hue.scenes} if backend.hue else {}
        playlists = {p.id: p.name for p in backend.settings.config.music.playlists}
        return {
            "found_cubes": found_cubes or [],
            "scan_available": backend.scanner is not None,
            "known_addresses": {c.address for c in backend.settings.config.cubes},
            "cube_limit": MAX_CUBES,
            "cube_count": len(backend.settings.config.cubes),
            "map_form": values,
            "map_errors": errors,
            "banner": banner,
            "writable": bool(backend.token),
            "tiles": build_cube_tiles(
                backend.settings.config,
                scenes,
                values,
                playlists,
                {g.id: g.name for g in getattr(backend.hue, "groups", ())} if backend.hue else {},
            ),
            "face_colors": {k: v[1] for k, v in forms.FACE_COLORS.items()},
            "scene_options": [{"id": sid, "name": name} for sid, name in scenes.items()],
            "music_groups": forms.music_choice_options(playlists) if backend.music else [],
            "light_groups": forms.hue_choice_options() if backend.hue else [],
            "home_groups": forms.home_choice_options(
                {a.id: a.name for a in backend.settings.config.smarthome.actions}
            ),
            "lamp_groups": {g.id: g.name for g in getattr(backend.hue, "groups", ())}
            if backend.hue
            else {},
            "music_enabled": backend.settings.config.music.enabled,
            "music_targets": {t.id: t.name for t in backend.settings.config.music.targets},
            "cubes_paused": bool(backend.cubes is not None and backend.cubes.paused),
            "weekdays": forms.WEEKDAYS,
            "templates": TEMPLATES,
            "option_shuffle": {"": "Wie die Playlist", "yes": "Zufällig", "no": "In Reihenfolge"},
            "option_repeat": {
                "": "Wie die Playlist",
                "off": "Nicht wiederholen",
                "all": "Alles wiederholen",
                "one": "Titel wiederholen",
            },
            "scenes_known": bool(scenes),
            **joystick_readiness(),
        }

    def joystick_readiness() -> dict[str, Any]:
        """Whether programmed joystick actions can actually be triggered, and if not, why."""
        matrix = backend.matrix
        if matrix is None:
            return {
                "joystick_ready": False,
                "joystick_hint": "Die LED-Anzeige ist in diesem Modus nicht aktiv.",
            }
        sense = backend.settings.config.sense_hat
        if not sense.joystick_enabled:
            return {
                "joystick_ready": False,
                "joystick_hint": "Der Joystick ist unter Einstellungen ausgeschaltet.",
            }
        if not sense.matrix.enabled:
            return {
                "joystick_ready": False,
                "joystick_hint": "Die LED-Anzeige ist unter Einstellungen ausgeschaltet.",
            }
        if "control" not in sense.matrix.views:
            return {
                "joystick_ready": False,
                "joystick_hint": "Aktivieren Sie die Ansicht „Steuerung“ unter Einstellungen.",
            }
        return {"joystick_ready": True, "joystick_hint": ""}

    @app.get("/cubes", response_class=HTMLResponse)
    def cubes_page(request: Request) -> Response:
        values = forms.mapping_config_to_form(backend.settings.config)
        return page(request, "cubes.html", "cubes", **mapping_context(values, {}, None))

    @app.post("/cubes/trigger", response_class=HTMLResponse)
    async def trigger_action(request: Request) -> Response:
        submitted, supplied = await read_form(request)
        errors: dict[str, str] = {}

        def respond(
            status: int, level: str, title: str, detail: str = "", code: str = ""
        ) -> Response:
            banner = {"level": level, "title": title, "detail": detail, "code": code}
            values = forms.mapping_config_to_form(backend.settings.config)
            return page(
                request, "cubes.html", "cubes", status, **mapping_context(values, errors, banner)
            )

        problem = access_problem(backend.token, supplied)
        if problem is not None:
            status, title, detail, code = problem
            return respond(status, "error", title, detail, code)
        sources = forms.mapping_sources(backend.settings.config)
        index_text, _, face_text = submitted.get("trigger", "").partition(".")
        if not (index_text.isdigit() and face_text.isdigit()):
            return respond(422, "error", "Ungültige Auswahl", "", "CH-WEB-011")
        index, face = int(index_text), int(face_text)
        if index >= len(sources) or face not in sources[index][1]:
            return respond(422, "error", "Ungültige Auswahl", "", "CH-WEB-011")
        name = sources[index][0]
        if backend.cubes is None:
            return respond(
                409,
                "warn",
                "Die Aktionssteuerung ist in diesem Modus nicht aktiv",
                "Starten Sie die Oberfläche mit einer Konfigurationsdatei.",
                "CH-WEB-012",
            )
        if backend.cubes.trigger(name, face, ignore_conditions=True) is None:
            return respond(
                409,
                "warn",
                "Es wurde nichts ausgelöst",
                "Für diese Seite ist keine Aktion gespeichert, oder die Aktionssteuerung "
                "läuft nicht.",
                "CH-WEB-013",
            )
        return respond(
            200,
            "ok",
            "Aktion ausgelöst",
            f"„{name}“, {forms_label(name, face)}: die Aktion wird gleich ausgeführt.",
        )

    @app.post("/cubes/pause", response_class=HTMLResponse)
    async def pause_cubes(request: Request) -> Response:
        submitted, supplied = await read_form(request)

        def respond(
            status: int, level: str, title: str, detail: str = "", code: str = ""
        ) -> Response:
            banner = {"level": level, "title": title, "detail": detail, "code": code}
            values = forms.mapping_config_to_form(backend.settings.config)
            return page(
                request, "cubes.html", "cubes", status, **mapping_context(values, {}, banner)
            )

        problem = access_problem(backend.token, supplied)
        if problem is not None:
            status, title, detail, code = problem
            return respond(status, "error", title, detail, code)
        if backend.cubes is None:
            return respond(
                409,
                "warn",
                "Die Aktionssteuerung ist in diesem Modus nicht aktiv",
                "Starten Sie die Oberfläche mit einer Konfigurationsdatei.",
                "CH-WEB-012",
            )
        paused = submitted.get("paused") == "1"
        backend.cubes.set_paused(paused)
        return respond(
            200,
            "ok",
            "Würfel pausiert" if paused else "Würfel wieder aktiv",
            "Physische Würfelbewegungen lösen vorübergehend keine Aktionen aus."
            if paused
            else "Würfelbewegungen lösen wieder Aktionen aus.",
        )

    @app.post("/cubes/manage", response_class=HTMLResponse)
    async def manage_cubes(request: Request) -> Response:
        """Find, add and remove cubes."""
        submitted, supplied = await read_form(request)
        action = submitted.get("action", "")
        found: list[FoundDevice] = []

        def respond(
            status: int, level: str, title: str, detail: str = "", code: str = ""
        ) -> Response:
            banner = {"level": level, "title": title, "detail": detail, "code": code}
            values = forms.mapping_config_to_form(backend.settings.config)
            return page(
                request, "cubes.html", "cubes", status, **mapping_context(values, {}, banner, found)
            )

        problem = access_problem(backend.token, supplied)
        if problem is not None:
            status, title, detail, code = problem
            return respond(status, "error", title, detail, code)
        config = backend.settings.config
        raw = [{"name": c.name, "address": c.address, "role": c.role.value} for c in config.cubes]
        try:
            if action == "scan":
                if backend.scanner is None:
                    return respond(
                        503,
                        "warn",
                        "Die Suche ist in diesem Modus nicht verfügbar",
                        "",
                        "CH-WEB-015",
                    )
                found.extend(await backend.scanner.scan(config.bluetooth.adapter, SCAN_SECONDS))
                if not found:
                    return respond(
                        200,
                        "warn",
                        "Keine Bluetooth-Geräte gefunden",
                        "Würfel einmal kippen, damit er sich meldet, und es noch einmal versuchen.",
                    )
                return respond(
                    200,
                    "ok",
                    f"{len(found)} Gerät(e) gefunden",
                    "Wählen Sie unten Ihren Würfel aus.",
                )
            if action.startswith("add:") or action == "add-manual":
                if action == "add-manual":
                    address, name, role = (
                        submitted.get("manual_address", ""),
                        submitted.get("manual_name", ""),
                        submitted.get("manual_role", "general"),
                    )
                else:
                    address = action.removeprefix("add:")
                    name = submitted.get(f"newname.{address}", "")
                    role = submitted.get(f"newrole.{address}", "general")
                name = name.strip()
                if not name:
                    return respond(
                        422, "warn", "Bitte geben Sie dem Würfel einen Namen", "", "CH-WEB-016"
                    )
                if len(raw) >= MAX_CUBES:
                    return respond(
                        409,
                        "warn",
                        f"Es sind höchstens {MAX_CUBES} Würfel möglich",
                        "Entfernen Sie zuerst einen Würfel.",
                        "CH-WEB-017",
                    )
                raw.append({"name": name, "address": address.strip(), "role": role})
                await backend.settings.apply_cubes(raw)
                return respond(
                    200,
                    "ok",
                    f"Würfel „{name}“ hinzugefügt",
                    "Er verbindet sich jetzt. Legen Sie ihn einmal auf eine Seite, "
                    "damit er sich meldet.",
                )
            if action.startswith("remove:"):
                name = action.removeprefix("remove:")
                if not submitted.get("confirm_remove"):
                    return respond(
                        422,
                        "warn",
                        "Bitte bestätigen Sie das Entfernen",
                        "Setzen Sie das Häkchen bei „Ja, entfernen“.",
                    )
                kept = [c for c in raw if c["name"] != name]
                if len(kept) == len(raw):
                    return respond(422, "error", "Diesen Würfel gibt es nicht", "", "CH-WEB-011")
                if not kept:
                    return respond(
                        409,
                        "warn",
                        "Mindestens ein Würfel muss eingerichtet bleiben",
                        "",
                        "CH-WEB-018",
                    )
                await backend.settings.apply_cubes(kept)
                return respond(
                    200,
                    "ok",
                    f"Würfel „{name}“ entfernt",
                    "Seine Zuordnungen und Namen wurden ebenfalls entfernt.",
                )
            return respond(422, "error", "Unbekannte Aktion", "", "CH-WEB-006")
        except ValidationError as exc:
            return respond(422, "error", "Das geht so nicht", exc.user_message, exc.error_code)
        except OctaPiHubError as exc:
            logger.error("Cube management failed: %s", exc)
            return respond(502, "error", "Das hat nicht geklappt", exc.user_message, exc.error_code)

    @app.post("/cubes/template", response_class=HTMLResponse)
    async def apply_template(request: Request) -> Response:
        """Replace the faces of one cube with a ready-made template."""
        submitted, supplied = await read_form(request)

        def respond(
            status: int, level: str, title: str, detail: str = "", code: str = ""
        ) -> Response:
            banner = {"level": level, "title": title, "detail": detail, "code": code}
            values = forms.mapping_config_to_form(backend.settings.config)
            return page(
                request, "cubes.html", "cubes", status, **mapping_context(values, {}, banner)
            )

        problem = access_problem(backend.token, supplied)
        if problem is not None:
            status, title, detail, code = problem
            return respond(status, "error", title, detail, code)
        template = template_by_id(submitted.get("template", ""))
        cube = next(
            (c.name for c in backend.settings.config.cubes if c.name == submitted.get("cube")),
            None,
        )
        if template is None or cube is None:
            return respond(422, "error", "Ungültige Auswahl", "", "CH-WEB-011")
        if not submitted.get("confirm_template"):
            return respond(
                422,
                "warn",
                "Bitte bestätigen Sie das Ersetzen",
                f"Die Zuordnung, Namen und Farben von „{cube}“ werden ersetzt. "
                "Setzen Sie das Häkchen bei „Ja, ersetzen“.",
            )
        bundle = Bundle("", {"cube": template_profile(template)})
        try:
            await backend.settings.apply_bundle(bundle, ["cube"], cube)
        except ValidationError as exc:
            return respond(422, "error", "Das geht so nicht", exc.user_message, exc.error_code)
        except OctaPiHubError as exc:
            logger.error("Applying a cube template failed: %s", exc)
            return respond(502, "error", "Das hat nicht geklappt", exc.user_message, exc.error_code)
        return respond(
            200,
            "ok",
            f"„{template.name}“ auf „{cube}“ angewendet",
            "Die bisherigen Einstellungen wurden vorher gesichert (Seite Sicherung).",
        )

    @app.post("/cubes/mapping", response_class=HTMLResponse)
    async def save_mapping(request: Request) -> Response:
        submitted, supplied = await read_form(request)
        errors: dict[str, str] = {}

        def respond(
            status: int, level: str, title: str, detail: str = "", code: str = ""
        ) -> Response:
            banner = {"level": level, "title": title, "detail": detail, "code": code}
            return page(
                request, "cubes.html", "cubes", status, **mapping_context(submitted, errors, banner)
            )

        problem = access_problem(backend.token, supplied)
        if problem is not None:
            status, title, detail, code = problem
            return respond(status, "error", title, detail, code)
        known = {scene.id for scene in backend.hue.scenes} if backend.hue else set()
        music_config = backend.settings.config.music
        playlist_ids = {p.id for p in music_config.playlists}
        target_ids = {t.id for t in music_config.targets}
        result = forms.parse_mapping_form(
            submitted,
            backend.settings.config,
            known,
            playlist_ids,
            target_ids,
            {g.id for g in getattr(backend.hue, "groups", ())} if backend.hue else (),
            {a.id for a in backend.settings.config.smarthome.actions},
        )
        if result.mappings is None:
            errors.update(result.errors)
            return respond(
                422,
                "error",
                "Bitte korrigieren Sie die markierten Würfelseiten",
                "Es wurde nichts gespeichert.",
            )
        try:
            await backend.settings.apply_mappings(result.mappings, result.labels)
        except ValidationError as exc:
            return respond(
                422, "error", "Die Zuordnung ist ungültig", exc.user_message, exc.error_code
            )
        except OctaPiHubError as exc:
            logger.error("Could not apply mappings: %s", exc)
            return respond(
                500, "error", "Speichern fehlgeschlagen", exc.user_message, exc.error_code
            )
        submitted.update(forms.mapping_config_to_form(backend.settings.config))
        return respond(
            200,
            "ok",
            "Zuordnung gespeichert",
            "Sie gilt sofort, die Würfel müssen nicht neu verbunden werden.",
        )
