# GET /o/… and GET /p/…

Both serve a file from the bucket, in the same way:

- **`/o/…`** serves a result that [`POST /v1/render`](render.md#output-as-a-url) or
  [`POST /v1/document`](document.md) stored with `"output": "url"`, or a
  [video that was uploaded for a post](uploads.md#a-video-for-a-post).
- **`/p/…`** serves the copy of a result that [`POST /v1/files/keep`](keep.md) keeps for a post,
  and of a PNG also the [JPEG](keep.md#as-a-jpeg) made from it.

The URL comes from the answer of these endpoints and is used as it is:

```
https://files.contentgun.de/o/<tenant>/<random>/<file name>
https://files.contentgun.de/p/<tenant>/<random>/<file name>
```

No key: the 192 random bits of the URL are the permission, so a URL can go to whoever needs the
file, a publishing API that fetches images and videos from a public address for example. Needs
[storage](storage/README.md).

## Request

**Method:** `GET`, or `HEAD` for the headers alone.

`Range: bytes=…` asks for a part of the file, as a browser does when it plays a video. The service
answers one range; several at once, or a header it cannot read, get the whole file.

## Responses

| Status | Body | Description |
|--------|------|-------------|
| `200` | The bytes of the PNG, JPEG, PDF or MP4 | Streamed from the bucket, never a redirect |
| `206` | The bytes of the range | For a request with `Range` |
| `404` | `{"ok": false, "error": "Not found."}` | Unknown, expired, a path in another form, or no storage on the server |
| `416` | `{"ok": false, "error": "The range lies outside the file."}` | The range starts behind the end |
| `503` | `{"ok": false, "error": "The file storage is not available, retry later."}` | The bucket did not answer |

A `200` and a `206` carry:

| Header | Value |
|--------|-------|
| `Content-Type` | `image/png`, `image/jpeg`, `application/pdf` or `video/mp4`, from the file name, never from the bucket |
| `Content-Length` | The size of the file, or of the range |
| `Content-Range` | With `206` only: `bytes <first>-<last>/<size of the file>` |
| `Accept-Ranges` | `bytes` |
| `Content-Disposition` | `inline; filename="<file name>"` |
| `Cache-Control` | `public, max-age=<seconds until it expires>, immutable` |
| `X-Content-Type-Options` | `nosniff` |

## Example

```
curl -sS -o card.png "https://files.contentgun.de/o/acme/k3E…/demo-card_4x5_1a2b3c4d.png"
```

## Notes

- A result is available for `STORAGE_TTL_HOURS`, 24 hours by default, and a kept copy until the time it is kept for. After that the URL is a `404`, even before the lifecycle rule of the bucket deletes the file.
- Only results, uploaded videos among them, and their copies are served: a URL can never reach the upload of an image or an icon, or a bundle in the bucket.
