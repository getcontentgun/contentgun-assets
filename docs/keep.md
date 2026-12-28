# POST /v1/files/keep

Keeps a stored result beyond `STORAGE_TTL_HOURS`, for a post that goes out later. The service
copies the file inside the bucket and answers with the URL of the copy, which
[`GET /p/…`](files.md) serves until the given time. `contentgun-publish` calls it for every image
of a post, and for its video or its PDF. With `jpeg`, a PNG is kept as a JPEG as well, for a
platform that takes no PNG, such as TikTok. Needs [storage](storage/README.md).

## Request

**Method:** `POST`
**Auth:** `Authorization: Bearer <KEEP_KEY>` with the header `X-Contentgun-Tenant: <tenant>`. The
[keep key](authentication.md#the-keep-key) opens this route only, and no other key opens it.
**Content-Type:** `application/json`

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `url` | string | yes | The URL of a result of this tenant, as [`"output": "url"`](render.md#output-as-a-url) returned it, or of a [video](uploads.md#a-video-for-a-post) that was uploaded |
| `until` | integer | yes | How long to keep the file, in Unix seconds. In the future, and at most 199 days ahead |
| `jpeg` | boolean | no | `true` keeps a PNG as a JPEG as well, see [As a JPEG](#as-a-jpeg). Default `false` |

Any other key in the body is a `400`.

## Responses

| Status | Body | Description |
|--------|------|-------------|
| `200` | see below | The file is kept |
| `400` | `{"ok": false, "error": "The URL is no output of tenant 'acme'."}` | A URL of another tenant or another host, an upload URL, or anything else that is no result |
| `400` | `{"ok": false, "error": "until must be at most 199 days ahead."}` | Or `until` is in the past, or no integer |
| `400` | `{"ok": false, "error": "Only a PNG can be kept as a JPEG as well."}` | `jpeg` for a PDF or a video |
| `400` | `{"ok": false, "error": "The keep key needs the header X-Contentgun-Tenant."}` | Or the header names no known tenant |
| `401` | `{"ok": false, "error": "Unauthorized."}` | Any other key, and every key while `KEEP_KEY` is empty |
| `404` | `{"ok": false, "error": "The output does not exist or has expired. ..."}` | Neither the result nor a copy of it is available |
| `404` | `{"ok": false, "error": "The video has not been uploaded yet or has expired. ..."}` | The same for a video, whose URL is known before the upload |
| `501` | `{"ok": false, "error": "Storage is not configured on this server, so kept files cannot be used."}` | No storage |
| `503` | `{"ok": false, "error": "The file storage is not available, retry later."}` | The bucket did not answer |

```json
{
  "ok": true,
  "url": "https://files.contentgun.de/p/acme/k3E…/demo-card_4x5_1a2b3c4d.png",
  "expires_at": 1812960000
}
```

`expires_at` is in Unix seconds, like `until`. For a video the answer also holds its length and its
size as it is shown, so that a post can be refused at once where a channel would not take it:

```json
{
  "ok": true,
  "url": "https://files.contentgun.de/p/acme/h7R…/video_1a2b3c4d.mp4",
  "expires_at": 1812960000,
  "video": {"seconds": 42.5, "width": 1080, "height": 1920}
}
```

### As a JPEG

With `jpeg`, the answer also names a second copy, made from the first one:

```json
{
  "ok": true,
  "url": "https://files.contentgun.de/p/acme/k3E…/demo-card_4x5_1a2b3c4d.png",
  "jpeg_url": "https://files.contentgun.de/p/acme/k3E…/demo-card_4x5_1a2b3c4d.jpg",
  "expires_at": 1812960000
}
```

It has the same pixels, at quality 95 and with its colors in full resolution (4:4:4), and white
where the PNG is transparent. `expires_at` holds for both. That works for a PNG that is kept
already, too, and after the result itself is gone.

## Example

```
curl -sS -X POST -H "Authorization: Bearer $KEEP_KEY" -H "X-Contentgun-Tenant: acme" -H "Content-Type: application/json" -d '{"url": "https://files.contentgun.de/o/acme/k3E…/demo-card_4x5_1a2b3c4d.png", "until": 1812960000}' http://127.0.0.1:8010/v1/files/keep
```

## Notes

- **Asking again prolongs.** The same `url` with a later `until` moves the expiry of the copy, even when the result itself is long gone. The URL of the copy stays the same.
- **Only `jpeg` prolongs the JPEG.** A call without it moves the expiry of the PNG alone, so send it again with every call for a post that needs the JPEG.
- **An earlier `until` never shortens.** Two posts may use one image, so `expires_at` in the answer can be later than the `until` of the request.
- **The URL of the copy follows from the URL of the result:** `/p/` instead of `/o/`, the rest is the same. Whoever has the first can derive the second.
- The copies lie below `posts/` in the bucket, where a [lifecycle rule](storage/README.md#how-long-files-live) deletes them 200 days after they were last written. That is why `until` may be 199 days ahead at most.
- **A video takes longer.** While the uploaded video is available, the bucket copies up to 300 MB by itself. After that, a call that prolongs the copy reads the file and writes it again, so a caller should wait more than the few seconds an image takes.
- The log line names the tenant and the time, never a URL.
