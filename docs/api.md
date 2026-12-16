# Repsy local integration API (v1)

A small JSON API so companion apps such as Infinitary can read today's Repsy
data and log an entry. It is served by the same local server as the dashboard
(default `http://127.0.0.1:8842`) under `/api/v1`.

## Security

- **Loopback only.** Requests whose client address is not loopback get `403`.
- **Host header guard (DNS rebinding).** The `Host` header must be
  `127.0.0.1:<port>` or `localhost:<port>`, where `<port>` is the port Repsy is
  serving on. Anything else gets `403`.
- **Optional bearer token.** If the `REPSY_API_TOKEN` environment variable is set
  when Repsy starts, every `/api/v1/*` request must send
  `Authorization: Bearer <token>`; otherwise `401`. The token adds to the
  loopback and Host checks; it never replaces them.
- `POST /api/v1/log` requires `Content-Type: application/json`.

Errors are JSON: `{"error": "message"}`.

```bash
export REPSY=http://127.0.0.1:8842
# Only when REPSY_API_TOKEN is set for Repsy:
AUTH=(-H "Authorization: Bearer $REPSY_API_TOKEN")
```

## GET /api/v1/status

App version (from `pyproject.toml`, `"unknown"` if it declares none), the data
directory, and today's counts.

```bash
curl -s "${AUTH[@]}" $REPSY/api/v1/status
```

```json
{
  "app": "repsy",
  "version": "unknown",
  "data_dir": "/Users/you/.repsy",
  "today": {
    "date": "2026-12-15",
    "sets": 3,
    "activities": {
      "entries": 1,
      "minutes": 20,
      "puffs": 0,
      "by_type": {"sauna": {"entries": 1, "minutes": 20, "puffs": 0}}
    },
    "protein": {"grams": 64, "entries": 2},
    "morning_stack": {"done": false, "meditation": true, "morning_pages": false}
  }
}
```

`morning_stack.done` is true only when both meditation and morning pages are done.

## GET /api/v1/today

The same summary fields as `status.today`, plus `entries`: today's entries,
oldest first. Each has a `type` of `set`, `activity`, `protein`, or
`morning_stack`, followed by the stored fields.

```bash
curl -s "${AUTH[@]}" $REPSY/api/v1/today
```

## POST /api/v1/log

Body is a JSON object with `type` set to `activity`, `protein`, or `set`.
Validation is Repsy's own, so the rules match the dashboard. Success returns
`201` with `{"type": ..., "entry": {...}}`; invalid input returns `400`.

**activity**: `activity` (for example `sauna`), plus `minutes` or `puffs` depending
on the activity (defaults apply if omitted), optional `at`.

```bash
curl -s "${AUTH[@]}" -X POST $REPSY/api/v1/log \
  -H 'Content-Type: application/json' \
  -d '{"type": "activity", "activity": "sauna", "minutes": 25}'
```

**protein**: `grams` (1 to 500), or a `note`/`source` if grams are unknown;
optional `at`.

```bash
curl -s "${AUTH[@]}" -X POST $REPSY/api/v1/log \
  -H 'Content-Type: application/json' \
  -d '{"type": "protein", "grams": 32, "source": "shake"}'
```

**set**: `exercise` (required), optional `label` and `emoji`.

```bash
curl -s "${AUTH[@]}" -X POST $REPSY/api/v1/log \
  -H 'Content-Type: application/json' \
  -d '{"type": "set", "exercise": "pushups", "label": "Pushups", "emoji": "💪"}'
```

Bad input:

```bash
curl -s -X POST $REPSY/api/v1/log -H 'Content-Type: application/json' \
  -d '{"type": "activity", "activity": "sauna", "minutes": 0}'
# {"error": "Minutes must be between 1 and 300"}   (HTTP 400)
```

`at` is an optional ISO timestamp for backdating (local time if no offset).
Sets are always stamped with the current time.
