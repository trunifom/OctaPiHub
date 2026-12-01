"""Command-line control tool (``octapihubctl``) for a running OctaPiHub instance."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence

import httpx


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"} if token else {}


def run_cli(
    argv: Sequence[str] | None = None,
    *,
    client: httpx.Client | None = None,
) -> int:
    """Execute one ``octapihubctl`` command and return an exit status."""
    parser = argparse.ArgumentParser(
        prog="octapihubctl",
        description="Steuerung einer laufenden OctaPiHub-Instanz über deren lokale HTTP-API",
    )
    parser.add_argument(
        "--url",
        default=os.environ.get("OCTAPIHUB_URL", "http://127.0.0.1:8080"),
        help="Basis-URL des Hubs (Standard: http://127.0.0.1:8080)",
    )
    parser.add_argument(
        "--token",
        default=os.environ.get("OCTAPIHUB_WEB_TOKEN", ""),
        help="Zugriffs-Token (oder Umgebungsvariable OCTAPIHUB_WEB_TOKEN)",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Selbstsigniertes HTTPS-Zertifikat ohne Prüfung akzeptieren",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="Gesamtstatus (/healthz) anzeigen")
    sub.add_parser("cubes", help="Verbundene Würfel und Pause-Status anzeigen")
    sub.add_parser("scenes", help="Geladene Hue-Szenen anzeigen")
    sub.add_parser("pause", help="Physische Würfel-Aktionen pausieren")
    sub.add_parser("resume", help="Physische Würfel-Aktionen wieder aktivieren")
    trig = sub.add_parser("trigger", help="Eine Würfelseite manuell auslösen")
    trig.add_argument("cube", help="Name des Würfels (oder 'Joystick')")
    trig.add_argument("face", type=int, help="Seitennummer (0 bis 8)")

    args = parser.parse_args(list(argv) if argv is not None else None)
    base = args.url.rstrip("/")
    headers = _headers(args.token)

    def execute(http: httpx.Client) -> int:
        if args.command == "status":
            resp = http.get(f"{base}/healthz")
            print(json.dumps(resp.json(), ensure_ascii=False, indent=2))  # noqa: T201
            return 0 if resp.is_success else 1
        if args.command in {"cubes", "scenes"}:
            resp = http.get(f"{base}/api/ctl/state", headers=headers)
            if not resp.is_success:
                print(resp.text, file=sys.stderr)  # noqa: T201
                return 1
            data = resp.json()
            key = "cubes" if args.command == "cubes" else "scenes"
            out = {"paused": data["paused"], key: data[key]} if key == "cubes" else data[key]
            print(json.dumps(out, ensure_ascii=False, indent=2))  # noqa: T201
            return 0
        if args.command in {"pause", "resume"}:
            resp = http.post(
                f"{base}/api/ctl/pause",
                headers=headers,
                json={"paused": args.command == "pause"},
            )
            print(json.dumps(resp.json(), ensure_ascii=False, indent=2))  # noqa: T201
            return 0 if resp.is_success else 1
        resp = http.post(
            f"{base}/api/ctl/trigger",
            headers=headers,
            json={"cube": args.cube, "face": args.face},
        )
        print(json.dumps(resp.json(), ensure_ascii=False, indent=2))  # noqa: T201
        return 0 if resp.is_success else 1

    try:
        if client is not None:
            return execute(client)
        with httpx.Client(timeout=10.0, verify=not args.insecure) as owned:
            return execute(owned)
    except httpx.HTTPError as exc:
        print(f"Verbindung fehlgeschlagen: {exc}", file=sys.stderr)  # noqa: T201
        return 2


def main() -> None:
    raise SystemExit(run_cli())
