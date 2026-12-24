# POST /v1/files/keep

Keeps a stored result beyond `STORAGE_TTL_HOURS`, for a post that goes out later. The service
copies the file inside the bucket and answers with the URL of the copy, which
[`GET /p/…`](files.md) serves until the given time. `contentgun-publish` calls it for every image
of a post. Needs [storage](storage/README.md).

## Request

**Method:** `POST`
**Auth:** `Authorization: Bearer <KEEP_KEY>` with the header `X-Contentgun-Tenant: <tenant>`. The
[keep key](authentication.md#the-keep-key) opens this route only, and no other key opens it.
**Content-Type:** `application/json`

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `url` | string | yes | The URL of a result of this tenant, as [`"output": "url"`](render.md#output-as-a-url) returned it |
| `until` | integer | yes | How long to keep the file, in Unix seconds. In the future, and at most 199 days ahead |

Any other key in the body is a `400`.

## Responses

| Status | Body | Description |
|--------|------|-------------|
| `200` | see below | The file is kept |
| `400` | `{"ok": false, "error": "The URL is no output of tenant 'acme'."}` | A URL of another tenant or another host, an upload, or anything else that is no result |
| `400` | `{"ok": false, "error": "until must be at most 199 days ahead."}` | Or `until` is in the past, or no integer |
| `400` | `{"ok": false, "error": "The keep key needs the header X-Contentgun-Tenant."}` | Or the header names no known tenant |
| `401` | `{"ok": false, "error": "Unauthorized."}` | Any other key, and every key while `KEEP_KEY` is empty |
| `404` | `{"ok": false, "error": "The output does not exist or has expired. ..."}` | Neither the result nor a copy of it is available |
| `501` | `{"ok": false, "error": "Storage is not configured on this server, so kept files cannot be used."}` | No storage |
| `503` | `{"ok": false, "error": "The file storage is not available, retry later."}` | The bucket did not answer |

```json
{
  "ok": true,
  "url": "https://files.contentgun.de/p/acme/k3E…/demo-card_4x5_1a2b3c4d.png",
  "expires_at": 1812960000
}
```

`expires_at` is in Unix seconds, like `until`.

## Example

```
curl -sS -X POST -H "Authorization: Bearer $KEEP_KEY" -H "X-Contentgun-Tenant: acme" -H "Content-Type: application/json" -d '{"url": "https://files.contentgun.de/o/acme/k3E…/demo-card_4x5_1a2b3c4d.png", "until": 1812960000}' http://127.0.0.1:8010/v1/files/keep
```

## Notes

- **Asking again prolongs.** The same `url` with a later `until` moves the expiry of the copy, even when the result itself is long gone. The URL of the copy stays the same.
- **An earlier `until` never shortens.** Two posts may use one image, so `expires_at` in the answer can be later than the `until` of the request.
- **The URL of the copy follows from the URL of the result:** `/p/` instead of `/o/`, the rest is the same. Whoever has the first can derive the second.
- The copies lie below `posts/` in the bucket, where a [lifecycle rule](storage/README.md#how-long-files-live) deletes them 200 days after they were last written. That is why `until` may be 199 days ahead at most.
- The log line names the tenant and the time, never a URL.
