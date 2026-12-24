# Logs and events

The service and the remote MCP server write one log line per record, as plain text or as JSON.
Production keeps the JSON lines, so a line must never hold anything that should not be kept.

## Format

`LOG_FORMAT` chooses the form, in the service and in the remote MCP server alike:

| Value | Lines | Stream |
|---|---|---|
| `text` (default) | `2026-12-03 10:22:01,123 INFO [<request id>] app.main: Service ready. …` | stderr |
| `json` | one JSON object per line | stdout |

A missing or blank value means `text`, upper case is accepted, and any other value stops the start.
`bin/development` stays with `text`. The JSON lines go to stdout because Docker's `journald`
driver files every line on stderr as an error.

Every JSON line has these fields:

| Field | Meaning |
|---|---|
| `time` | When, in UTC, as ISO 8601 with milliseconds: `2026-12-03T10:22:01.123Z` |
| `level` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL` |
| `logger` | Where the line comes from, such as `app.browser`, `remote_server` or `uvicorn.error` |
| `msg` | The message |
| `request_id` | Service only: the `X-Request-Id` of the request the line belongs to, `null` outside of one |
| `exception` | With an error only: the traceback |

```json
{"time": "2026-12-03T10:22:01.123Z", "level": "INFO", "logger": "uvicorn.error", "msg": "Application startup complete.", "request_id": null}
```

uvicorn's own lines, its start and stop for instance, and Python's warnings go through the same
formatter.

## No access log

uvicorn's access log names the path of every request, and the paths of `PUT /u/<token>`,
`GET /o/…` and `GET /p/…` are the URLs the service hands out. Neither service writes one:

- The image of the service starts uvicorn with `--no-access-log`, and with `json` the service
  switches it off itself as well, whatever the command line says.
- The remote MCP server starts uvicorn without an access log, which would show the id of a
  sign-in in `/login?txn=`.
- Only `bin/development`, in text mode, keeps the access log of the service, for local work.

Beyond that, neither service logs a key or its hash, a token, a sign-in code, a client secret, a
storage credential, a URL the service hands out, a URL a caller sent or the addresses it resolved
to, the text of a card or a post, or a full email address.

## Lines that are no JSON

A few lines are written before or outside the logging setup and stay plain text with `json` too:

- A start that fails, on a broken bundle or tenants file, a missing Chromium or an invalid setting
  of the remote MCP server, ends with a traceback or a sentence on stderr.
- `MCP_MAIL=console` prints every mail to stderr. It is for development only.
- With `--reload`, uvicorn's reloader process writes a few lines of its own; it never imports the
  app. `bin/development` uses it, the images do not.

`bin/smoke` starts both images with `LOG_FORMAT=json` and fails on a line that is no JSON log
line or comes from an access log.
