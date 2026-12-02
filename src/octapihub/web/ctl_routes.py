"""Control API (/api/ctl/*), /kiosk live dashboard, and /healthz routes."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

if TYPE_CHECKING:
    from octapihub.web.app import WebBackend

Page = Callable[..., Response]
AccessProblem = Callable[[str | None, str], tuple[int, str, str, str] | None]


def register_ctl_routes(
    app: FastAPI,
    backend: WebBackend,
    page: Page,
    access_problem: AccessProblem,
) -> None:
    """Register ``/api/ctl/*``, ``/kiosk``, and ``/healthz`` routes."""

    def _ctl_auth_error(request: Request) -> JSONResponse | None:
        header = request.headers.get("authorization", "")
        supplied = header.removeprefix("Bearer ").strip() or request.headers.get(
            "x-octapihub-token", ""
        )
        problem = access_problem(backend.token, supplied)
        if problem is None:
            return None
        status, title, detail, code = problem
        return JSONResponse({"error": title, "detail": detail, "code": code}, status_code=status)

    @app.get("/api/ctl/state")
    def ctl_state(request: Request) -> JSONResponse:
        err = _ctl_auth_error(request)
        if err is not None:
            return err
        cubes_list = [
            {
                "name": s.name,
                "role": s.role,
                "connected": s.connected,
                "state": s.state.value,
                "last_value": s.last_value,
                "battery_percent": s.battery_percent,
            }
            for s in (backend.cubes.statuses if backend.cubes is not None else ())
        ]
        scenes_list = [
            {"id": sc.id, "name": sc.name, "group_id": sc.group_id}
            for sc in (backend.hue.scenes if backend.hue is not None else ())
        ]
        return JSONResponse(
            {
                "paused": bool(backend.cubes is not None and backend.cubes.paused),
                "cubes": cubes_list,
                "scenes": scenes_list,
            }
        )

    @app.post("/api/ctl/trigger")
    async def ctl_trigger(request: Request) -> JSONResponse:
        err = _ctl_auth_error(request)
        if err is not None:
            return err
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"error": "Ungültiges JSON"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "JSON-Objekt erwartet"}, status_code=400)
        cube = body.get("cube")
        face = body.get("face")
        if not isinstance(cube, str) or isinstance(face, bool) or not isinstance(face, int):
            return JSONResponse({"error": "cube (Text) und face (Zahl) nötig"}, status_code=422)
        if backend.cubes is None:
            return JSONResponse({"error": "Würfelsteuerung nicht aktiv"}, status_code=409)
        batch_id = backend.cubes.trigger(cube, face, ignore_conditions=True)
        if batch_id is None:
            return JSONResponse({"error": "Keine Aktion ausgelöst"}, status_code=409)
        return JSONResponse({"ok": True, "batch_id": batch_id})

    @app.post("/api/ctl/pause")
    async def ctl_pause(request: Request) -> JSONResponse:
        err = _ctl_auth_error(request)
        if err is not None:
            return err
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"error": "Ungültiges JSON"}, status_code=400)
        if not isinstance(body, dict) or not isinstance(body.get("paused"), bool):
            return JSONResponse({"error": "paused (true/false) nötig"}, status_code=422)
        if backend.cubes is None:
            return JSONResponse({"error": "Würfelsteuerung nicht aktiv"}, status_code=409)
        backend.cubes.set_paused(body["paused"])
        return JSONResponse({"ok": True, "paused": backend.cubes.paused})

    @app.get("/kiosk", response_class=HTMLResponse)
    def kiosk_page(request: Request) -> Response:
        """Standalone live dashboard for Google Nest Hub or wall tablets."""
        return page(request, "kiosk.html", "kiosk")

    @app.get("/healthz")
    def healthz() -> dict[str, object]:
        """Machine-readable health: overall status plus the state of every part."""
        parts: dict[str, dict[str, object]] = {}
        sense = backend.sense_hat
        parts["sense_hat"] = {
            "ok": sense.hardware_error_code is None and sense.history_error is None,
            "running": sense.running,
            "error_code": sense.hardware_error_code,
        }
        if backend.cubes is not None:
            parts["cubes"] = {
                "ok": backend.cubes.error is None and backend.cubes.running,
                "running": backend.cubes.running,
                "error_code": backend.cubes.error_code,
                "connected": sum(1 for s in backend.cubes.statuses if s.connected),
                "configured": len(backend.settings.config.cubes),
            }
        if backend.hue is not None:
            status = backend.hue.status
            parts["hue"] = {
                "ok": status.last_error is None,
                "state": backend.hue.state.value,
                "error_code": status.last_error_code,
            }
        if backend.music is not None:
            failing = [t for t in backend.music.status.targets if t.error]
            parts["music"] = {
                "ok": not failing,
                "enabled": backend.music.status.enabled,
                "error_codes": sorted({t.error_code for t in failing if t.error_code}),
            }
        if backend.smarthome is not None:
            failed = [r for r in backend.smarthome.results.values() if not r.ok]
            parts["smarthome"] = {"ok": not failed, "error_codes": sorted({r.code for r in failed})}
        if backend.matter is not None:
            mstat = backend.matter.status
            parts["matter"] = {
                "ok": mstat.last_error_code is None,
                "enabled": mstat.enabled,
                "running": mstat.running,
                "error_code": mstat.last_error_code,
            }
        degraded = [name for name, info in parts.items() if not info["ok"]]
        return {
            "status": "degraded" if degraded or backend.startup_warnings else "ok",
            "degraded": degraded,
            "warnings": len(backend.startup_warnings),
            "parts": parts,
            # kept for older monitoring scripts
            "sense_hat_running": sense.running,
            "sense_hat_error": sense.hardware_error_code,
            "hue_state": backend.hue.state.value if backend.hue is not None else None,
            "cubes_running": backend.cubes.running if backend.cubes is not None else None,
        }
