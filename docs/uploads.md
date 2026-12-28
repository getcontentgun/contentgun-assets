# Uploads

An upload URL takes one file with a plain `PUT` and without a key. There are two kinds:

- **An image or an icon for a card.** The caller puts the file there and names the upload in the
  render request instead of sending base64 in the body. That keeps large images out of JSON and
  lets a client that cannot build base64 send a file.
- **A video for a post.** Its URL is a page as well, where a person picks the video in the browser,
  on a phone for example. The service renders no video: it checks the file and stores it as a
  result, which a post can use like a rendered card.

Uploads need [storage](storage/README.md); without it every route on this page answers `501`.

## An image or an icon for a card

1. `POST /v1/uploads` with a key returns an `upload_id` and an `upload_url`.
2. `PUT <upload_url>` with the raw bytes of the file, no key and no further header.
3. `"image_upload": "<upload_id>"` or `"icon_upload": "<upload_id>"` in [`POST /v1/render`](render.md#uploads) or on a slide of [`POST /v1/document`](document.md).

```
curl -sS -X POST -H "Authorization: Bearer $API_KEY" http://127.0.0.1:8010/v1/uploads
curl -sS -T photo.jpg "<upload_url>"
```

## A video for a post

1. `POST /v1/uploads` with a key and `{"kind": "video"}` returns an `upload_url` and the `url` the video will have.
2. A person opens `upload_url` in a browser and uploads the video, or a client sends it with `PUT <upload_url>`.
3. `url` goes into a post of `contentgun-publish`, which [keeps](keep.md) the video until the post is out.

```
curl -sS -X POST -H "Authorization: Bearer $API_KEY" -H "Content-Type: application/json" -d '{"kind": "video"}' http://127.0.0.1:8010/v1/uploads
curl -sS -T video.mp4 "<upload_url>"
```

The limits are those of a reel on Instagram:

| What | Allowed |
|------|---------|
| File | MP4 or MOV, but no fragmented MP4, at most 300 MB |
| Length | 3 seconds to 15 minutes |
| Width | At most 1920 pixels, as the video is shown: one filmed upright counts upright |
| Picture | H.264 or H.265 (HEVC) |
| Sound | AAC, or none |

Other channels take less, Facebook for example only from 9:16 to 16:9 and at most 90 seconds, and
TikTok at most 10 minutes. `contentgun-publish` checks that when a post is created, because a video
may be meant for Instagram alone.

Picture and sound stay as they are, and a MOV is stored under a name with `.mp4` as well. The
service changes one thing: Instagram wants the header of the file in front of its data, and phones
and many editors write it last, so the service moves it to the front.

## POST /v1/uploads

**Auth:** `Authorization: Bearer <key>`
**Body:** none for an image or an icon, `{"kind": "video"}` for a video

| Status | Body | Description |
|--------|------|-------------|
| `200` | see below | A new upload URL |
| `400` | `{"ok": false, "error": "..."}` | Another `kind`, or any other key in the body |
| `401` | `{"ok": false, "error": "Unauthorized."}` | Missing or wrong key |
| `501` | `{"ok": false, "error": "Storage is not configured on this server, so uploads cannot be used."}` | No storage |

For an image or an icon:

```json
{
  "ok": true,
  "upload_id": "up_Q2x8m0Wq1cR7nJb3TzVkLa5e",
  "upload_url": "https://files.contentgun.de/u/acme.up_Q2x8m0Wq1cR7nJb3TzVkLa5e.1795000000.Xr…",
  "expires_at": "2026-11-16T10:15:00Z",
  "max_bytes": 8388608
}
```

For a video:

```json
{
  "ok": true,
  "upload_url": "https://files.contentgun.de/u/acme.vd_h7R….1795000000.Xr…",
  "url": "https://files.contentgun.de/o/acme/h7R…/video_1a2b3c4d.mp4",
  "expires_at": "2026-11-16T11:00:00Z",
  "max_bytes": 300000000
}
```

The upload URL takes one file, an image or an icon within 15 minutes and a video within an hour. It
belongs to the tenant of the key: only that tenant can use what comes in through it. The `url` of a
video is a `404` until the video is there.

## PUT /u/<token>

No key: the signed URL is the permission. The body is the file, as it is; `Content-Type` is
ignored, so `curl -T photo.jpg "<upload_url>"` is enough.

A URL for a video takes a video only. For any other URL the service decides what the file is:

| File | Kind | Limit |
|------|------|-------|
| PNG, JPEG or WebP, by its first bytes | `image` | `MAX_IMAGE_BYTES`, 8 MB by default |
| SVG that meets the [icon rules](render.md#image-or-icon-on-a-content-slide) | `icon` | 256 KB, and never more than `MAX_IMAGE_BYTES` |

Anything else is refused, and the URL can take another file then. What was uploaded stays available
for `STORAGE_TTL_HOURS`, 24 hours by default.

| Status | Body | Description |
|--------|------|-------------|
| `201` | see below | The file is stored |
| `400` | `{"ok": false, "error": "..."}` | Empty, no PNG, JPEG, WebP or SVG, an SVG that breaks an icon rule, a video outside the limits above, or an upload that broke off |
| `403` | `{"ok": false, "error": "The upload URL is not valid."}` | The URL was changed, or names no tenant of the service |
| `403` | `{"ok": false, "error": "The upload URL has expired. ..."}` | More than 15 minutes old, or an hour for a video |
| `409` | `{"ok": false, "error": "The upload URL has been used already. ..."}` | The URL took a file before |
| `413` | `{"ok": false, "error": "An upload must be at most 8 MB."}` | Over the limit, refused as soon as the size is known. A video gets a sentence of its own |
| `501` | `{"ok": false, "error": "..."}` | No storage |
| `503` | `{"ok": false, "error": "The file storage is not available, retry later."}` | The bucket did not answer |
| `503` | `{"ok": false, "error": "Service unavailable."}` | A video, and less than 2 GB are free on the disk |

An image or an icon:

```json
{
  "ok": true,
  "upload_id": "up_Q2x8m0Wq1cR7nJb3TzVkLa5e",
  "kind": "image",
  "content_type": "image/jpeg",
  "bytes": 482113,
  "expires_at": "2026-11-17T10:01:12Z"
}
```

A video, with its length and its size as it is shown:

```json
{
  "ok": true,
  "kind": "video",
  "url": "https://files.contentgun.de/o/acme/h7R…/video_1a2b3c4d.mp4",
  "content_type": "video/mp4",
  "bytes": 48211300,
  "video": {"seconds": 42.5, "width": 1080, "height": 1920},
  "expires_at": "2026-11-17T10:20:12Z"
}
```

Why a video is refused is a sentence for the person who uploads it, in German when
`Accept-Language` prefers German and otherwise in English:

```json
{ "ok": false, "error": "The video is too long: 16:40 min. At most 15 minutes are allowed." }
```

## GET /u/<token>

The page of an upload URL for a video, in German or English like the refusals. It needs JavaScript,
shows how far the upload is and keeps the screen of a phone on. A file that is too large is refused
before it is sent.

| Status | Page |
|--------|------|
| `200` | The form, or, once the video is there, its length and size with a link to it, until it expires |
| `403` | The link has expired, or is not valid |
| `503` | The bucket did not answer |

The URL of an image or an icon has no page and answers `405`.

## Notes

- **An upload belongs to its tenant.** An upload id of another tenant is an unknown upload, exactly like one that never existed.
- **An upload is used as what it is.** An image goes into `image_upload`, an icon into `icon_upload`; the other way round is a `400` that says which one to use. A video has no upload id: its `url` is all a post needs.
- **The token carries the tenant, the upload id and the expiry,** signed with a key derived from `S3_SECRET_KEY`. New S3 credentials therefore invalidate the upload URLs handed out before, which live an hour at most.
- **Whoever has the upload URL of a video can derive its `url`:** both hold the same random part. The page shows it anyway.
- **A video passes through a temporary file,** and one whose header has to move through a second one. Both are gone when the request ends.
- The log lines name the tenant, the kind and the size, never the URL. For an image or an icon they also name the upload id, for a video its length instead.
