"""LED matrix display routes (/display, /display/control, /events/display)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from octapihub.application.matrix.views import VIEWS
from octapihub.application.sense_hat import JoystickAction, JoystickDirection
from octapihub.web import forms
from octapihub.web.presenter import ViewCard, describe_display_state, frame_to_fills

if TYPE_CHECKING:
    from octapihub.web.app import WebBackend

Page = Callable[..., Response]
ReadForm = Callable[[Request], Awaitable[tuple[dict[str, str], str]]]
AccessProblem = Callable[[str | None, str], tuple[int, str, str, str] | None]
SseResponse = Callable[[AsyncIterator[str]], Response]


def register_display_routes(
    app: FastAPI,
    backend: WebBackend,
    page: Page,
    read_form: ReadForm,
    access_problem: AccessProblem,
    sse_response: SseResponse,
    display_stream_fn: Callable[[WebBackend, Callable[[], Awaitable[bool]]], AsyncIterator[str]],
) -> None:
    """Register ``/display``, ``/display/control``, and ``/events/display``."""

    def display_context() -> dict[str, Any]:
        matrix = backend.matrix
        if matrix is None:
            return {"matrix_active": False, "live": False}
        status = matrix.status
        enabled = set(matrix.controller.views)
        cards = [
            ViewCard(
                view.id,
                view.label,
                view.description,
                view.controls,
                view.id in enabled,
                view.id == status.view_id,
                frame_to_fills(matrix.thumbnail(view.id)),
            )
            for view in VIEWS.values()
        ]
        level, text = describe_display_state(status.state)
        sense = backend.sense_hat
        return {
            "live": False,
            "matrix_active": True,
            "matrix_status": status,
            "matrix_level": level,
            "matrix_text": text,
            "matrix_fills": frame_to_fills(status.frame),
            "view_cards": cards,
            "brightness_labels": forms.BRIGHTNESS_LABELS,
            "current_view_label": VIEWS[status.view_id].label,
            "hardware_error": sense.hardware_error,
            "hardware_error_code": sense.hardware_error_code,
            "writable": bool(backend.token),
            "joystick_on": backend.settings.config.sense_hat.joystick_enabled,
        }

    @app.get("/display", response_class=HTMLResponse)
    async def display_page(request: Request) -> Response:
        return page(request, "display.html", "display", **display_context())

    @app.post("/display/control")
    async def display_control(request: Request) -> JSONResponse:
        fields, supplied = await read_form(request)
        problem = access_problem(backend.token, supplied)
        if problem is not None:
            status_code, title, detail, code = problem
            return JSONResponse(
                {"ok": False, "title": title, "detail": detail, "code": code},
                status_code=status_code,
            )
        matrix = backend.matrix
        if matrix is None or matrix.status.state in {"disabled", "stopped"}:
            return JSONResponse(
                {
                    "ok": False,
                    "title": "Die LED-Anzeige ist nicht aktiv",
                    "detail": "Schalten Sie sie unter Einstellungen ein.",
                    "code": "CH-WEB-009",
                },
                status_code=409,
            )

        def bad(detail: str) -> JSONResponse:
            return JSONResponse(
                {"ok": False, "title": "Ungültige Eingabe", "detail": detail, "code": "CH-WEB-010"},
                status_code=422,
            )

        action = fields.get("action", "")
        value = fields.get("value", "")
        if action == "view":
            if not matrix.show_view(value):
                return bad("Diese Ansicht ist nicht aktiviert.")
        elif action == "brightness":
            if not value.isdigit() or int(value) not in forms.BRIGHTNESS_LABELS:
                return bad("Die Helligkeit muss eine der angebotenen Stufen sein.")
            matrix.set_brightness(int(value))
        elif action == "power":
            if value not in {"on", "off"}:
                return bad("Bitte Ein oder Aus wählen.")
            matrix.set_display(value == "on")
        elif action == "joystick":
            direction, _, kind = value.partition(":")
            try:
                joystick = JoystickDirection(direction)
            except ValueError:
                return bad("Unbekannte Joystick-Richtung.")
            if joystick in {JoystickDirection.ANY} or kind not in {"press", "long"}:
                return bad("Unbekannte Joystick-Eingabe.")
            state = matrix.current_state()
            matrix.inject(joystick, JoystickAction.PRESSED, state)
            if kind == "long":
                matrix.inject(joystick, JoystickAction.HELD, state)
            matrix.inject(joystick, JoystickAction.RELEASED, state)
        else:
            return bad("Unbekannte Aktion.")
        status = matrix.status
        return JSONResponse(
            {
                "ok": True,
                "view": status.view_id,
                "label": VIEWS[status.view_id].label,
                "display_on": status.display_on,
                "brightness": status.brightness,
            }
        )

    @app.get("/events/display")
    async def display_events(request: Request) -> Response:
        return sse_response(display_stream_fn(backend, request.is_disconnected))
