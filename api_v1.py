"""Local JSON integration API (`/api/v1`) for companion apps such as Infinitary.

Read today's status and log an entry. Everything is loopback-only; set
`REPSY_API_TOKEN` to additionally require `Authorization: Bearer <token>`.
Validation lives in `store.py`; this module only translates HTTP to store calls.
"""

from __future__ import annotations

import hmac
import ipaddress
import os
from datetime import date
from pathlib import Path

import tomllib
from flask import Blueprint, Response, jsonify, request

import store

PYPROJECT = Path(__file__).parent / "pyproject.toml"
ALLOWED_HOSTS = {"127.0.0.1", "localhost"}
TOKEN_ENV = "REPSY_API_TOKEN"

bp = Blueprint("api_v1", __name__, url_prefix="/api/v1")


def _error(message: str, status: int, headers: dict | None = None) -> Response:
    resp = jsonify({"error": message})
    resp.status_code = status
    resp.headers.update(headers or {})
    return resp


def app_version() -> str:
    """Version from pyproject.toml (`[project].version`), or "unknown" if it declares none."""
    try:
        data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return "unknown"
    version = (data.get("project") or {}).get("version")
    return str(version) if version else "unknown"


def _is_loopback(addr: str | None) -> bool:
    if not addr:
        return False
    try:
        ip = ipaddress.ip_address(addr.split("%", 1)[0])
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return (mapped or ip).is_loopback


def _host_allowed() -> bool:
    """DNS-rebinding guard: Host must be 127.0.0.1 or localhost on the port actually served."""
    raw = (request.headers.get("Host") or "").strip().lower()
    name, sep, port = raw.rpartition(":")
    if not sep or not port.isdigit():  # no explicit port in the header
        name, port = raw, ""
    if name not in ALLOWED_HOSTS:
        return False
    server_port = str(request.environ.get("SERVER_PORT", ""))
    if port:
        return port == server_port
    return server_port in {"", "80"}  # a bare host implies the default HTTP port


def _token_ok(token: str) -> bool:
    scheme, _, supplied = (request.headers.get("Authorization") or "").partition(" ")
    if scheme.lower() != "bearer" or not supplied.strip():
        return False
    return hmac.compare_digest(supplied.strip().encode("utf-8"), token.encode("utf-8"))


@bp.before_request
def _guard():
    if not _is_loopback(request.remote_addr):
        return _error("Only loopback clients are allowed", 403)
    if not _host_allowed():
        return _error(
            "Host header must be 127.0.0.1 or localhost on the served port", 403
        )
    token = os.environ.get(TOKEN_ENV, "")
    if token and not _token_ok(token):
        return _error(
            "Missing or invalid bearer token", 401, {"WWW-Authenticate": "Bearer"}
        )
    return None


@bp.route("/<path:_rest>", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
def _unknown(_rest):
    # Routed through this blueprint so unknown /api/v1/* paths are guarded and answer in JSON.
    return _error("Not found", 404)


# ---------------------------------------------------------------------------
# Read side
# ---------------------------------------------------------------------------


def _summary(log: dict, today: date) -> dict:
    acts = store.activities_on(log, today)
    by_type: dict[str, dict] = {}
    for a in acts:
        slot = by_type.setdefault(
            a.get("activity", "unknown"), {"entries": 0, "minutes": 0, "puffs": 0}
        )
        slot["entries"] += 1
        slot["minutes"] += int(a.get("minutes") or 0)
        slot["puffs"] += int(a.get("puffs") or 0)
    protein = store.protein_total_on(log, today)
    stack = store.morning_stack_on(log, today) or {}
    meditation, pages = bool(stack.get("meditation")), bool(stack.get("morning_pages"))
    return {
        "date": today.isoformat(),
        "sets": len(store.sets_on(log, today)),
        "activities": {
            "entries": len(acts),
            "minutes": sum(s["minutes"] for s in by_type.values()),
            "puffs": sum(s["puffs"] for s in by_type.values()),
            "by_type": by_type,
        },
        "protein": {"grams": protein["grams"], "entries": protein["entries"]},
        "morning_stack": {
            "done": meditation and pages,
            "meditation": meditation,
            "morning_pages": pages,
        },
    }


def _entries(log: dict, today: date) -> list:
    items = [{"type": "set", **s} for s in store.sets_on(log, today)]
    items += [{"type": "activity", **a} for a in store.activities_on(log, today)]
    items += [{"type": "protein", **p} for p in store.protein_on(log, today)]
    stack = store.morning_stack_on(log, today)
    if stack:
        items.append({"type": "morning_stack", **stack})
    return sorted(items, key=lambda e: str(e.get("ts", "")))


@bp.get("/status")
def status():
    today = date.today()
    return jsonify(
        {
            "app": "repsy",
            "version": app_version(),
            "data_dir": str(store.DATA_DIR),
            "today": _summary(store.load_log(), today),
        }
    )


@bp.get("/today")
def today_view():
    today = date.today()
    log = store.load_log()
    return jsonify({**_summary(log, today), "entries": _entries(log, today)})


# ---------------------------------------------------------------------------
# Write side
# ---------------------------------------------------------------------------


def _new_activity(log: dict, key: str, at) -> dict:
    """Find the entry add_activity just wrote (puffs merge into that day's existing entry)."""
    key = store.normalize_activity_key(key)
    day = store.parse_at(at).date().isoformat()
    for entry in reversed(log.get("activities", [])):
        if entry.get("activity") == key and (
            entry.get("minutes") is not None or str(entry.get("ts", ""))[:10] == day
        ):
            return entry
    raise ValueError("Unknown activity")


def _text(body: dict, field: str, limit: int) -> str | None:
    value = body.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"`{field}` must be a string")
    return value.strip()[:limit]


@bp.post("/log")
def log_entry():
    body = request.get_json(
        silent=True
    )  # requires Content-Type: application/json (blocks cross-site form posts)
    if not isinstance(body, dict):
        return _error("Send a JSON object with Content-Type: application/json", 400)
    kind = body.get("type")
    try:
        if kind == "activity":
            if (
                not isinstance(body.get("activity"), str)
                or not body["activity"].strip()
            ):
                raise ValueError("`activity` is required (e.g. sauna)")
            log = store.add_activity(
                body["activity"],
                minutes=body.get("minutes"),
                puffs=body.get("puffs"),
                at=body.get("at"),
            )
            entry = _new_activity(log, body["activity"], body.get("at"))
        elif kind == "protein":
            entry = store.add_protein(
                grams=body.get("grams"),
                note=body.get("note"),
                at=body.get("at"),
                source=body.get("source"),
            )
        elif kind == "set":
            exercise = _text(body, "exercise", 80)
            if not exercise:
                raise ValueError("`exercise` is required (e.g. pushups)")
            label, emoji = _text(body, "label", 80), _text(body, "emoji", 16)
            log = store.add_set(exercise, label or exercise, emoji or "")
            entry = log["sets"][-1]
        else:
            raise ValueError("`type` must be one of: activity, protein, set")
    except ValueError as exc:
        return _error(str(exc), 400)
    resp = jsonify({"type": kind, "entry": entry})
    resp.status_code = 201
    return resp
