"""Philips Hue bridge configuration, pairing, discovery, and control routes."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, Response

from octapihub.core.errors import (
    ConfigurationError,
    HueLinkButtonError,
    HueNotConfiguredError,
    OctaPiHubError,
    ValidationError,
)
from octapihub.infrastructure.hue import fetch_bridge_cert_sha256
from octapihub.web import forms

if TYPE_CHECKING:
    from octapihub.web.app import WebBackend

Page = Callable[..., Response]
ReadForm = Callable[[Request], Awaitable[tuple[dict[str, str], str]]]
AccessProblem = Callable[[str | None, str], tuple[int, str, str, str] | None]

logger = logging.getLogger(__name__)


def register_light_routes(
    app: FastAPI,
    backend: WebBackend,
    page: Page,
    read_form: ReadForm,
    access_problem: AccessProblem,
) -> None:
    """Register ``/light`` GET and POST routes."""

    def light_context(
        values: dict[str, str], errors: dict[str, str], banner: dict[str, str] | None
    ) -> dict[str, Any]:
        return {
            "form": values,
            "errors": errors,
            "banner": banner,
            "writable": bool(backend.token),
        }

    @app.get("/light", response_class=HTMLResponse)
    def light_page(request: Request) -> Response:
        values = forms.hue_config_to_form(backend.settings.config.hue)
        return page(request, "light.html", "light", **light_context(values, {}, None))

    @app.post("/light", response_class=HTMLResponse)
    async def light_action(request: Request) -> Response:
        submitted, supplied = await read_form(request)
        action = submitted.get("action", "")
        errors: dict[str, str] = {}

        def respond(
            status: int, level: str, title: str, detail: str = "", code: str = ""
        ) -> Response:
            banner = {"level": level, "title": title, "detail": detail, "code": code}
            return page(
                request, "light.html", "light", status, **light_context(submitted, errors, banner)
            )

        problem = access_problem(backend.token, supplied)
        if problem is not None:
            status, title, detail, code = problem
            return respond(status, "error", title, detail, code)
        hue = backend.hue
        if hue is None:
            return respond(
                503,
                "error",
                "Hue ist in diesem Modus nicht verfügbar",
                "Starten Sie die Oberfläche mit einer Konfigurationsdatei.",
                "CH-WEB-005",
            )
        try:
            if action == "discover":
                bridges = await backend.discover_hue()
                if not bridges:
                    return respond(
                        200,
                        "warn",
                        "Keine Hue Bridge im lokalen Netz gefunden",
                        "Prüfen Sie, ob Bridge und Raspberry Pi im selben Netz sind, "
                        "oder tragen Sie die IP-Adresse von Hand ein.",
                    )
                first = bridges[0]
                submitted["hue.host"] = first.host
                submitted["hue.tls_server_name"] = first.bridge_id
                listed = ", ".join(f"{b.name} ({b.host}, ID {b.bridge_id})" for b in bridges)
                return respond(
                    200,
                    "ok",
                    f"{len(bridges)} Bridge(s) gefunden – Felder ausgefüllt",
                    f"Gefunden: {listed}. Bitte noch auf „Einstellungen speichern“ klicken.",
                )
            if action == "pin-cert":
                host = submitted.get("hue.host", "").strip()
                port_text = submitted.get("hue.port", "443").strip()
                if not host:
                    return respond(422, "error", "Bitte zuerst die Adresse der Bridge eintragen")
                port = int(port_text) if port_text.isdigit() else 443
                fp = await fetch_bridge_cert_sha256(host, port=port)
                submitted["hue.pinned_cert_sha256"] = fp
                return respond(
                    200,
                    "ok",
                    "Zertifikat-Fingerabdruck übernommen",
                    f"SHA-256: {fp}. Bitte noch auf „Einstellungen speichern“ klicken.",
                )
            if action in {"save", "pair"}:
                result = forms.parse_hue_form(submitted, backend.settings.config)
                if result.table is None:
                    errors.update(result.errors)
                    return respond(
                        422,
                        "error",
                        "Bitte korrigieren Sie die markierten Felder",
                        errors.get(forms.FORM_ERROR_KEY, "Es wurde nichts gespeichert."),
                    )
                if result.table != _current_hue_table():
                    await backend.settings.apply_hue(result.table)
                if action == "save":
                    submitted.update(forms.hue_config_to_form(backend.settings.config.hue))
                    return respond(200, "ok", "Gespeichert und angewendet")
                await hue.pair()
                submitted.update(forms.hue_config_to_form(backend.settings.config.hue))
                try:
                    await hue.refresh_scenes()
                except OctaPiHubError:
                    logger.warning("Scenes could not be read right after pairing")
                return respond(
                    200,
                    "ok",
                    "Mit der Bridge verbunden",
                    "Die Würfel können jetzt Hue-Szenen schalten.",
                )
            if action == "refresh":
                scenes = await hue.refresh_scenes()
                return respond(200, "ok", f"{len(scenes)} Szenen geladen")
            if action == "unpair":
                if not submitted.get("confirm_unpair"):
                    return respond(
                        422,
                        "warn",
                        "Bitte bestätigen Sie das Trennen",
                        "Setzen Sie das Häkchen bei „Ja, Verbindung trennen“.",
                    )
                await hue.unpair()
                return respond(200, "ok", "Verbindung getrennt")
            if action.startswith("light:"):
                _, _, rest = action.partition(":")
                name, _, group_id = rest.partition(":")
                known = {g.id for g in getattr(hue, "groups", ())}
                light = forms.hue_choice_action(f"{forms.HUE_PREFIX}{name}", group_id)
                if light is None or group_id not in known:
                    return respond(
                        422,
                        "error",
                        "Diese Auswahl ist ungültig",
                        "Laden Sie die Szenen und Räume neu und versuchen Sie es erneut.",
                        "CH-WEB-011",
                    )
                params = light["parameters"]
                assert isinstance(params, dict)
                await hue.execute(str(light["action"]), params)
                return respond(200, "ok", "Erledigt")
            if action.startswith("test:"):
                scene_id = action.removeprefix("test:")
                if scene_id not in {scene.id for scene in hue.scenes}:
                    return respond(
                        422,
                        "error",
                        "Diese Szene ist nicht bekannt",
                        "Laden Sie die Szenen neu und versuchen Sie es erneut.",
                    )
                await hue.execute("scene.activate", {"scene_id": scene_id})
                return respond(200, "ok", "Szene wurde aktiviert")
            return respond(422, "error", "Unbekannte Aktion", "", "CH-WEB-006")
        except HueLinkButtonError as exc:
            return respond(
                409,
                "warn",
                "Die Taste an der Bridge wurde nicht gedrückt",
                exc.user_message,
                exc.error_code,
            )
        except HueNotConfiguredError as exc:
            return respond(
                409, "warn", "Hue ist noch nicht eingerichtet", exc.user_message, exc.error_code
            )
        except ValidationError as exc:
            return respond(
                422, "error", "Die Eingabe ist ungültig", exc.user_message, exc.error_code
            )
        except (ConfigurationError, OctaPiHubError) as exc:
            logger.error("Hue action %s failed: %s", action.split(":")[0], exc)
            status = 502 if exc.error_code.startswith("CH-HUE") else 500
            return respond(
                status, "error", "Das hat nicht geklappt", exc.user_message, exc.error_code
            )

    def _current_hue_table() -> dict[str, object]:
        from octapihub.core.config import hue_table

        return hue_table(backend.settings.config.hue)
