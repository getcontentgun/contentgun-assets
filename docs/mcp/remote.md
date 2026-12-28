# Remote MCP server for claude.ai

`mcp/remote_server.py` is the MCP server that claude.ai connects to as a custom connector. It
speaks Streamable HTTP on `/mcp`, is its own OAuth authorization server, and signs people in with
a code sent to an address in the tenants file, or to any address of a domain there. It renders
through the service like any other client, with `INTERNAL_KEY` and the tenant of the signed-in
address in `X-Contentgun-Tenant`.

The local server in [README.md](README.md) shares the folder and stays as it is: it runs on a Mac
for the Claude desktop app and writes files there.

## How Claude connects

1. A user adds a custom connector in claude.ai with the address of `/mcp`, for example
   `https://mcp.contentgun.de/mcp`, and connects.
2. Claude reads the metadata, registers itself as an OAuth client and opens the sign-in page of
   this server in the browser.
3. The user types an address. If it belongs to a tenant, a mail with an eight-digit code goes out.
4. The user types the code into the same page. The page returns to Claude, which exchanges the
   result for tokens and calls the tools with them.

The page looks the same for an address that belongs to no tenant, so it does not tell who is a
customer. There is no link in the mail: a link that completes the sign-in would let someone start
a sign-in for a customer's address from their own Claude account and have it completed by an
unwary click. The code only works in the window where the sign-in began, and the mail warns never
to pass it on.

The page and the mail are in German for a browser that prefers German, otherwise in English.

## Tools

| Tool | What it does |
|---|---|
| `list_templates` | The templates of the tenant, as `GET /v1/templates` lists them |
| `guide` | What the tenant can do with ContentGun, as `GET /v1/guide` returns it: the templates with their sample texts and the example carousel of every bundle, with a few sentences on how it works. Its description tells Claude to answer a question for help or examples with a short overview in the user's language, an example request per template and the request of the example carousel, and to offer to render an example |
| `render_card` | One card, stored by the service; answers with its URL, its size, until when the URL works, a preview, and the `curl` command that downloads the card |
| `render_carousel` | Cover, content slides and closing slide, optionally also as one PDF; answers with every URL in order, one preview of all slides, and the `curl` command that downloads every file |
| `create_upload` | A URL that takes one file, and the `curl -T` command that sends it |
| `whoami` | The signed-in address, its tenant, and until when the sign-in lasts |
| `transcribe_audio` | Only with `TRANSCRIBE_BASE_URL`: a URL of `contentgun-transcribe` for one recording, the command that uploads it and the command that fetches the transcript, see [Transcription](#transcription) |
| `list_channels` | Only with `PUBLISH_BASE_URL`, like the seven below, see [Publishing](#publishing): the connected accounts on Instagram, Facebook, TikTok, YouTube and LinkedIn, and the current time in Berlin |
| `create_video_upload` | A link where the user uploads a video for a post, and the URL the video will have |
| `publish_now` | Publishes rendered images, an uploaded video or the PDF of a carousel at once, waits for the outcome and answers with the status and the link of every channel |
| `schedule_post` | Plans a post for a time, which is required |
| `list_posts` | The planned and published posts, from today on, or one post in full |
| `update_post` | Changes a planned post: its time, text, channels, images or PDF, cover, alt texts, first comment and the rest |
| `cancel_post` | Calls a planned post off |
| `get_insights` | How posts did: views, reach, likes, comments, shares and saves per channel, for one post or a period |

The tenant always comes from the token: no tool takes one. Every request to the service carries
`INTERNAL_KEY` and that tenant in `X-Contentgun-Tenant`, so a person sees and renders exactly
what the keys of the tenant would.

Results are stored by the service, with `"output": "url"`, so they need storage there; without it,
every render answers that storage is not configured. The model gets the public URL of the file,
under `PUBLIC_FILES_URL` of the service. The server reads the PNG back through `ASSETS_BASE_URL`
for the preview, so the preview does not depend on the public address. When that read fails, the
answer has the URL without a preview.

The preview is for the model, which checks the result with it; claude.ai does not show it in
Claude's answer. A result reaches the chat as a file instead: every answer ends with a `curl`
command that downloads it, and the descriptions of both tools tell Claude to run the command in
its code execution environment and share the files, which claude.ai shows in the chat with a
download. The command of a carousel saves the slides as `carousel-<id>-01.png` onward, in their
order, and the PDF as `carousel-<id>.pdf`, where `<id>` is the start of the cover's request id,
so two carousels in one chat do not overwrite each other. The download needs the same entry as
an upload, see below; without it, or without a code execution environment, the user gets the URLs.

### Images and icons

A card or a content slide takes at most one of six sources:

| Parameter | Source |
|---|---|
| `icon_name` | The name of an icon of the template's own set, as `list_templates` lists it under `icons` |
| `image_url` | A public `https` address of a PNG, JPEG or WebP, which the service fetches |
| `image_upload` | The `upload_id` of a PNG, JPEG or WebP sent with `create_upload` |
| `icon_svg` | The markup of an SVG pictogram, which Claude draws itself |
| `icon_url` | A public `https` address of an SVG |
| `icon_upload` | The `upload_id` of an SVG sent with `create_upload` |

For a template that lists icons, the descriptions tell Claude to give every content slide the icon
whose name fits its point, unless it shows a picture or the user wants a slide without one, and to
draw or link a pictogram only for a template without a set, see
[Icons of a bundle](../render.md#icons-of-a-bundle). The service itself never requires an icon.

`icon_name`, `icon_svg` and `image_url` work without anything else. A file attached to the chat goes through
`create_upload`: Claude runs the returned command in its code execution environment, which takes
an outside address only when it is allowed there. An owner of the Claude organization adds the
host of `PUBLIC_FILES_URL`, for example `files.contentgun.de`, under Settings, Capabilities,
"Allow network egress", "Additional allowed domains". Without that entry the command fails with
`CONNECT tunnel failed, response 403`, and the description of `create_upload` tells Claude to say
so. The same entry lets Claude download a result and show it in the chat as a file; when that
download fails, the descriptions of `render_card` and `render_carousel` tell Claude to say once
that the entry is missing.

`extra_fields` takes the further fields a template declares, but none of the keys the request
sets itself, such as `template`, `image`, `code` or `output`.

### Code

`render_card` takes `code`, `language`, `line_numbers` and `highlight_lines` for a template that
accepts code, which `list_templates` reports as `accepts_code`, such as `demo/code`. They go to
the service as they are, which checks and highlights the code, see
[Code](../render.md#code). The tool's description gives the model the limit of 14 lines of 48
columns and asks for the code without Markdown fences.

### Transcription

With `TRANSCRIBE_BASE_URL` set, the server registers `transcribe_audio` after the other tools and
names it in its instructions. The tool asks `contentgun-transcribe` for a signed URL with
`TRANSCRIBE_INTERNAL_KEY`, or `INTERNAL_KEY` when that is empty, and the tenant in
`X-Contentgun-Tenant`, and answers with:

| Field | Meaning |
|---|---|
| `transcription_id`, `upload_url`, `expires_at` | The job and its URL, which takes the recording within 15 minutes and returns the transcript afterwards |
| `max_bytes`, `max_seconds` | The limits of a recording |
| `result_file` | `<transcription_id>.json`, where the fetch command saves the answer |
| `upload_command` | `curl -T` with `FILE` in place of the path of the recording |
| `fetch_command` | A loop that asks for the transcript every 15 seconds for up to three minutes and prints the HTTP status and the status of the transcription; Claude runs it again while a long meeting is in progress |

The transcript never passes through the MCP server: a meeting of four hours is tens of thousands
of words, and Claude reads it from the file in its code execution environment, which needs the host
of the URL under "Additional allowed domains", as an upload does. `files.contentgun.de` is that host
in production. The id and the URL go into commands Claude runs, so the client refuses any answer
whose id or URL holds characters beyond the ones a signed URL has.

The tool is listed for every tenant. For a tenant without `transcribe = true` in the tenants file
the service answers `403`, which reaches Claude as the tool's error with the hint that the operator
switches transcription on per team. Without `TRANSCRIBE_BASE_URL` the tool does not exist; that is
also how to take it away again.

### Publishing

With `PUBLISH_BASE_URL` set, the server registers eight tools after all others and names them in its
instructions. They publish to Instagram, Facebook, TikTok, YouTube and LinkedIn through
`contentgun-publish`, which has to be version 0.4.0 or later, with `PUBLISH_INTERNAL_KEY`, or
`INTERNAL_KEY` when that is empty, and the tenant in `X-Contentgun-Tenant`. `create_video_upload`
alone asks the asset service, which takes the video:

| Tool | Request | Parameters |
|---|---|---|
| `list_channels` | `GET /v1/channels` | none |
| `create_video_upload` | `POST /v1/uploads` of the asset service | none |
| `publish_now` | `POST /v1/posts` without `publish_at`, then `GET /v1/posts/<id>` | `images`, `video` or `pdf`, the texts from `instagram_text` to `linkedin_text`, `cover`, `alt_texts`, `first_comment`, `collaborators`, `place_id`, `ai_generated`, `tiktok`, `youtube` |
| `schedule_post` | `POST /v1/posts` | the same, and `publish_at`, which is required |
| `list_posts` | `GET /v1/posts`, with `post_id` `GET /v1/posts/<id>` | `from_day`, `to_day`, `status`, `post_id` |
| `update_post` | `PATCH /v1/posts/<id>` | `post_id`, `publish_at`, `text`, `channels`, `images`, `pdf` and the eight from `cover` to `youtube` |
| `cancel_post` | `DELETE /v1/posts/<id>` | `post_id` |
| `get_insights` | `GET /v1/posts`, then `GET /v1/posts/<id>/insights` for each | `from_day`, `to_day`, `post_id` |

**Texts.** Every channel has a parameter for its text: `instagram_text`, `facebook_text`,
`tiktok_text`, `youtube_text` and `linkedin_text`. A post goes only to the channels that get one,
and only these have to be connected. The service knows one text per post, so channels with the same
text share a post, and different texts make several posts at the same time, each with an id of its
own. What can be checked is checked for all of them before the first is created. When a later one
fails all the same, the error names the posts that exist with their status, the one that failed and
those that were not tried.

**What every channel takes.** The tools know these rules of the service and refuse the rest before
anything is created:

| | Instagram | Facebook | TikTok | YouTube | LinkedIn |
|---|---|---|---|---|---|
| `images` | 1 to 20 | 1 to 20 | 1 to 20 | no | one |
| `video` | a reel | a reel | yes | yes | yes |
| `pdf` | no | no | no | no | alone |
| Length of the text | 2200 | 20,000 | 2200, with images 4000 | 5000 bytes, without `<` and `>` | 3000 |
| `first_comment` | up to 2200 | up to 8000 | no | up to 8000 | up to 1250 |
| `alt_texts` | yes | yes | no | no | yes |
| `ai_generated` | yes | yes | yes | yes | no |
| `place_id` | yes | yes | no | no | no |
| `collaborators` | yes | no | no | no | no |

TikTok and LinkedIn count most emojis as two characters. A channel that does not have a field gets
the post without it. A field that reaches no channel of the call is an error, with one exception:
Claude passes `alt_texts` with every image, so for TikTok alone they are left out.

**Images.** Only the URLs of PNGs that `render_card` and `render_carousel` returned for the same
tenant, within 24 hours after rendering, 1 to 20 of them. A created post keeps copies of its own.

**A carousel on LinkedIn.** LinkedIn has no carousel of images, but it shows a PDF as one. `pdf`
takes the URL of the PDF that `render_carousel` returns with its own `pdf`, and the first line of
the text becomes its title. A post shows one kind of media, so a carousel for Instagram and LinkedIn
is two calls with the same time, one with the images and one with the PDF. The descriptions tell
Claude to check first that both accounts are connected, and to show the user both posts before the
first call.

**Videos.** claude.ai takes no videos as attachments, so `create_video_upload` returns a link,
`upload_page`, that Claude shows the user. The page behind it takes one MP4 or MOV within an hour
and refuses what does not fit, see [A video for a post](../uploads.md#a-video-for-a-post).
`video_url` is known from the start, and Claude passes it as `video` once the user says that the
video is uploaded, within 24 hours. A video that Claude made itself in its code execution
environment goes there with the returned `command` instead.

Upright in 9:16 is best. Three channels take less than the page does, and `contentgun-publish`
refuses the rest when the post is created:

| Channel | Format | Length | Shorter side |
|---|---|---|---|
| Facebook | 9:16 to 16:9 | up to 90 seconds | at least 540 pixels |
| TikTok | | up to 10 minutes | at least 360 pixels |
| LinkedIn | 1:2.4 to 2.4:1 | | |

The descriptions tell Claude to name the limits of Facebook and TikTok together with the link, and
to offer the other channels when one refuses. The tools do not know the length and the size of a
video, so with several texts the posts for Facebook, TikTok and LinkedIn are created first, in this
order: refused, the first leaves nothing behind. The platforms get the video when the post is due
and work on it first, so a planned video is out some minutes after its time.

**What a post can have besides.** All eight are optional. Only those that are set reach the service,
`tiktok` and `youtube` always with all their settings:

| Parameter | Meaning |
|---|---|
| `cover` | For a video only: the URL of a PNG from `render_card`, best in 9:16, which stands for the video before it plays. Without one, the platform takes a frame of the video |
| `alt_texts` | For images only: one text per image, up to 1000 characters, empty for an image without one. Claude knows the cards and always writes them itself |
| `first_comment` | A comment of the account under the post. YouTube takes none on a video that is private or made for kids. Different comments per channel take one call for each |
| `collaborators` | Up to 3 user names, on Instagram only |
| `place_id` | The number of a Facebook page with an address. The user has to name it |
| `ai_generated` | Labels the post as made with AI, when the user wants that |
| `tiktok` | `privacy` (`public`, `friends`, `followers` or `private`; a video is always `public`), `comments`, `duet` and `stitch`, which are on, `own_brand` and `paid_partnership`, which mark advertising, and `cover_at`, the second of the video that becomes the cover |
| `youtube` | `title`, in place of the first line of the text, up to 100 characters, `privacy` (`public`, `unlisted` or `private`) and `made_for_kids` |

Whether a post is advertising is up to the user: the descriptions forbid Claude to set `own_brand`
or `paid_partnership` on its own. On LinkedIn a post goes to the profile of the person who connected
it, for everyone to see, not to the page of a company.

**Changes.** `update_post` takes a field away with an empty value: `[]`, `""` or `false`. Of
`tiktok` and `youtube`, it changes only what it gets: the service would replace all settings, so the
tool sends the others along. When the channels change, the same request empties what none of them
takes any more, such as the collaborators of a post that leaves Instagram, because the service
refuses it there. Images can be replaced by images and a PDF by a PDF. The video of a planned post
cannot be changed, only its cover.

**Times.** Every time that goes in or out is one of Europe/Berlin, and the answers name the weekday.
A time without an offset is the local time there, so nobody has to know whether it is summer or
winter time; with an offset it is taken as it is. `now` in the answers is the current time, which
Claude needs for "in 15 minutes".

**Nothing public by accident.** The service publishes at once when a post has no `publish_at`, or
one of now or up to a minute ago. So `schedule_post` requires the time, and both it and
`update_post` refuse one that is less than two minutes ahead. `publish_now` cannot be undone: its
description asks for the user's agreement to the final texts, to what the post shows and to the
accounts, and to the cover, the first comment, the collaborators, the place, the title on YouTube
and who can see the post. An uploaded video is no agreement. The tool carries the hint
`destructiveHint`, as `update_post` and `cancel_post` do.

**No post twice.** When no clear answer comes back, the post may exist all the same. The error then
tells Claude to repeat exactly the same call within 10 minutes: the service answers `409` with the
id of the post it has, and the tool returns that post. The service compares the text, the images,
the video or the PDF, and the channels, but neither the time nor the eight fields above. For a post
that exists for another time, lacks one of the channels or has another comment, for example, the
tool says so and creates nothing. It points to `update_post` as long as the post is planned.

**What Instagram refuses.** The service leaves the format of the images, the 30 hashtags and the 20
mentions to Instagram, which refuses a post only when it is due. The tools count both and recognize
a 9:16 by its file name before anything is created or changed.

**Outcomes.** Every channel has a status of its own. `notes` in an answer says what to do when one
is still in progress, `failed` or `unknown`: look again, create the post again for that channel
only, or let the user look at the account first.

The first comment, the cover of a video on Facebook and YouTube and the AI label of images on
Facebook follow once the post is out, so each has a status of its own as well, in `comment`, `cover`
and `ai_label` of the channel. `publish_now` waits for them, too. When one of them fails, the post
is out all the same: `notes` asks to add the missing part by hand and never to create the post
again.

TikTok can report a post as `published` before it tells the link, which takes some minutes, and it
tells only that of a public post. `notes` says so, and `get_insights` with the `post_id` brings the
link along.

**Time limits.** Creating or changing a post may take 120 seconds, because the service has every
image or the video kept first. `publish_now` then looks every three seconds for up to 60 seconds,
and for up to 150 with a video, on TikTok and on LinkedIn, which need more time. Creating and
waiting end together after 200 seconds, because claude.ai gives up on a tool after 240. A post
without an outcome by then is no error: the answer names its id.

`list_posts` shows at most 50 posts with the start of their text and of their comment, and of
`tiktok` and `youtube` what is not the default, and says how many it left out. With `post_id` it
shows one post with all of that in full, its alt texts and the URLs of its images, its video or its
PDF. Fields that a post does not have are missing in every answer.

**Numbers.** `get_insights` asks for the posts that went out in the last 30 days unless it gets
other days, at most the latest 50, and shows for every channel of a post what the platform counts:
`views`, `reach`, `likes`, `comments`, `shares` and `saves`. `totals` adds them up per channel, all
but the reach: it counts people, and someone who saw two posts would count twice. A few things to
know:

- Only posts made through ContentGun are in it, neither the followers nor the numbers of the whole
  account.
- The numbers of Instagram, Facebook and TikTok are up to 48 hours late. A number the platform does
  not name is missing in the answer, which is not the same as 0.
- On Facebook, `likes` are all reactions, and there are no `saves`.
- YouTube tells only `views`, `likes` and `comments`, and LinkedIn nothing about the posts on a
  profile, which `error` says.
- Four posts are asked at a time, all within 200 seconds. A post or a channel that fails says why in
  `error` and leaves the others.

claude.ai asks the user before every call until a tool is set to "Always allow" in the settings of
the connector. To plan a whole day in one go, set `schedule_post` to that; `publish_now` is better
left as it is.

The tools are listed for every tenant. For a tenant without `publish = true` in the tenants file the
service answers `403`, which reaches Claude with the hint that the operator switches publishing on
per team. Without `PUBLISH_BASE_URL` the tools do not exist.

### Failures

A message of the service comes through as the tool's error, with the hint the local server gives
for its status. A failure of the service itself names no internal address: it says that the
ContentGun service did not answer, cannot be reached, refused the connector, or answered
unexpectedly. In a carousel, the error names the slide; the slides rendered before it stay stored
until they expire.

## Who may sign in

An address may sign in when it belongs to a tenant:

- **With a tenants file** (`TENANTS_FILE`): the `emails` of each tenant, and every address of
  the `domains` of each tenant, from the same file the service reads, see
  [../tenants/README.md](../tenants/README.md). The server reads it again when it changes; a
  changed file that is invalid or gone leaves the addresses and domains read before in use and
  logs a warning.
- **Without one** (`MCP_EMAILS`): a comma-separated list of addresses, all of the one tenant
  `default`, which the service has when it runs with `API_KEYS`. There are no domains then.

Exactly one of the two must be set. The sign-in takes plain ASCII addresses only; an address in
the tenants file that does not fit is reported at start, masked, and cannot sign in.

A domain such as `acme.example` lets in every address that ends in `@acme.example`, but none of
`mail.acme.example`: a subdomain is an entry of its own, and a domain with non-ASCII letters is
written in its `xn--` form. An address in `emails` belongs to the tenant that lists it, even under
the domain of another tenant. That holds for the exact address only: while `max@acme.example` is
listed elsewhere, `max+cards@acme.example` still belongs to the tenant of the domain.

A domain trusts everyone who can read mail at any of its addresses, shared mailboxes, lists and
forwards included. The domain of a public mail provider would let in everyone with a mailbox
there, so such a team is listed address by address.

## Sessions and taking access away

A sign-in lasts 90 days. Within it, Claude renews its access token, which lasts 60 minutes, with
a refresh token, which lasts 30 days. Nothing is stored: every client and token is signed with
`MCP_SECRET`, so a restart or a new release keeps everybody signed in.

On every request the server checks that the address still belongs to the tenant it signed in for.

| To | Do |
|---|---|
| End one person's access | Remove the address from the tenants file. The next request is refused, and Claude asks for a new sign-in. A person who came in through a domain stays in, see below |
| End the access of a domain | Remove the domain. Everybody who signed in through it is refused at the next request; the addresses in `emails` keep their access |
| Move a person to another tenant | Move the address, or list it at the other tenant when a domain lets it in. The old tokens are refused, a new sign-in gets the new tenant |
| Sign everybody out | Set `MCP_SESSIONS_AFTER` to the current time and restart |
| Invalidate every client and token at once | Change `MCP_SECRET`. Claude then fails with `invalid_client` and needs a reconnect in its connector settings |

A person who came in through a domain cannot be taken out alone: list the people who stay, then
remove the domain, or sign everybody out with `MCP_SESSIONS_AFTER`. A deleted mailbox gets no new
code, but a sign-in made before lasts its 90 days.

A single token cannot be revoked, and `/revoke` is off: Claude never calls it.

After access ends, claude.ai shows the connector as disconnected; the way back is "Reconnect" in
Customize > Connectors, which can need a reload of that page.

## Clients

Only Claude may register: a client must register with a client secret (`client_secret_post` or
`client_secret_basic`) and with Claude's callback, `https://claude.ai/api/mcp/auth_callback` or
`https://claude.com/api/mcp/auth_callback`. `MCP_REDIRECT_URIS` adds further callbacks.
Programs that register without a secret or with a callback on `localhost`, Claude Code among
them, are refused.

Every connect registers a new client. Nothing is stored for it: the client id is signed and
names its callbacks, and the secret is derived from the id.

## Settings

The server reads its settings from the environment only, never from `.env`.

| Variable | Required | Meaning |
|---|---|---|
| `MCP_PUBLIC_URL` | yes | The public address without a path, such as `https://mcp.contentgun.de`. `http://` only on `localhost` |
| `MCP_SECRET` | yes | Key of every signature, at least 32 characters, not `INTERNAL_KEY`. `openssl rand -hex 32` makes one |
| `ASSETS_BASE_URL` | yes | Address of the service, such as `http://assets:8010` |
| `INTERNAL_KEY` | yes | The internal key of the service, at least 32 characters |
| `TENANTS_FILE` | one of the two | The tenants file of the service. A relative path counts from the working directory |
| `MCP_EMAILS` | one of the two | Addresses of the tenant `default`, comma-separated |
| `MCP_MAIL` | no | `smtp` (default) or `console`, which writes every mail to the log instead. Development only |
| `SMTP_HOST` | with smtp | The mail server |
| `SMTP_PORT` | no | Default 587 with `starttls`, 465 with `tls` |
| `SMTP_SECURITY` | no | `starttls` (default) or `tls`. The certificate is always verified, and nothing is sent unencrypted |
| `SMTP_USER`, `SMTP_PASSWORD` | no | Both or neither |
| `MAIL_FROM` | with smtp | The sender, such as `ContentGun <login@contentgun.de>` |
| `MCP_SESSIONS_AFTER` | no | A moment with a time zone, such as `2026-11-18T12:00:00Z`. Sign-ins before it are no longer valid |
| `MCP_ACCESS_MINUTES` | no | Lifetime of an access token, 1 to 1440, default 60 |
| `MCP_REDIRECT_URIS` | no | Further allowed callbacks, `https://` addresses, comma-separated |
| `MCP_IMPRINT_URL`, `MCP_PRIVACY_URL` | no | Links in the footer of the sign-in page |
| `ASSETS_TIMEOUT_S` | no | Time for one request to the service, the transcription service and the publishing service, default 30. Creating or changing a post has 120 seconds instead, and reading numbers up to 200 |
| `TRANSCRIBE_BASE_URL` | no | Address of `contentgun-transcribe`, such as `http://transcribe:8040`. Without it there is no `transcribe_audio` |
| `TRANSCRIBE_INTERNAL_KEY` | no | The `INTERNAL_KEY` of the transcription service, at least 32 characters, not `MCP_SECRET`. Empty takes `INTERNAL_KEY` |
| `PUBLISH_BASE_URL` | no | Address of `contentgun-publish`, such as `http://publish:8050`. Without it there are no tools for posts |
| `PUBLISH_INTERNAL_KEY` | no | The `INTERNAL_KEY` of the publishing service, at least 32 characters, not `MCP_SECRET`. Empty takes `INTERNAL_KEY` |
| `LOG_FORMAT` | no | `text` (default), lines on stderr, or `json`, one JSON object per line on stdout, see [../events/README.md](../events/README.md) |

A missing or invalid setting stops the start with a sentence that names it.

## Running it

Locally, with the service on port 8011 and the mails in the log:

```
MCP_PUBLIC_URL=http://localhost:8020 MCP_SECRET="$(openssl rand -hex 32)" ASSETS_BASE_URL=http://127.0.0.1:8011 INTERNAL_KEY="$(grep '^INTERNAL_KEY=' .env | cut -d= -f2- | tr -d "\"' ")" MCP_EMAILS=you@example.com MCP_MAIL=console .venv/bin/python mcp/remote_server.py
```

`--host` and `--port` set where it listens, by default `127.0.0.1:8020`. `GET /health` answers
without a token. claude.ai only reaches a public `https://` address; a tunnel such as
`cloudflared tunnel --url http://127.0.0.1:8020` gives one, and `MCP_PUBLIC_URL` must then be the
address of the tunnel.

## In a container

`docker/mcp.Dockerfile` builds the image, and the compose profile `remote` runs it next to the
service, behind a gateway that also serves the file URLs, see
[../docker.md](../docker.md#the-profile-remote).

## Trying it with claude.ai

claude.ai reaches only a public `https://` address. Locally, a tunnel to the gateway of the
profile `remote` gives one, for the MCP server and the file URLs together. The service needs its
storage, and `.env` its storage settings and `INTERNAL_KEY`.

1. Start the tunnel and note its address, `https://<name>.trycloudflare.com`:

   ```
   cloudflared tunnel --url http://127.0.0.1:8030
   ```

2. Start everything with that address. `MCP_SECRET` stays the same for the whole session, so a
   restart of `mcp` keeps everybody signed in:

   ```
   export PUBLIC_FILES_URL=https://<name>.trycloudflare.com MCP_SECRET="$(openssl rand -hex 32)" MCP_EMAILS=you@example.com S3_ENDPOINT_IN_COMPOSE=http://storage:9000
   docker compose -f compose.dev.yaml --profile storage --profile remote up --build
   ```

3. In claude.ai, add a custom connector with `https://<name>.trycloudflare.com/mcp`, connect, and
   type the address. The code is in the log:

   ```
   docker compose -f compose.dev.yaml logs -f mcp
   ```

4. For uploads from the chat, add `<name>.trycloudflare.com` under "Additional allowed domains"
   in the capabilities of Claude.

The address of a quick tunnel changes with every start of `cloudflared`: then export the new one,
start compose again, and change the URL of the connector.

## Operation

- **One process.** A sign-in in progress and the authorization code at its end live in memory.
  A restart ends the sign-ins in progress, nothing else; several processes would not share them.
- **Restarts are cheap.** Tokens survive them. A request that arrives while the server is down
  fails, and Claude can need a few minutes to recover when its access token expires in that
  moment, so keep the downtime of a deploy short and let the proxy retry.
- **The long request.** Claude keeps one request on `/mcp` open for minutes as an event stream
  (`subscriptions/listen`). A proxy in front must not buffer or cut it, and a shutdown gives it
  three seconds before it ends.
- **Host and Origin.** `/mcp` takes requests only for the host of `MCP_PUBLIC_URL`, with or
  without the default port, and only from that origin or claude.ai's; requests without `Origin`,
  which is how Claude sends them, pass. A proxy must pass the original `Host` on.
- **Keep-alive.** Idle connections stay open for 130 seconds, longer than the two minutes Caddy
  keeps an idle upstream connection.
- **No access log.** It would show query strings, and the sign-in carries its id in one.

## Logs

The server logs to stderr, or with `LOG_FORMAT=json` one JSON object per line to stdout, in the
form of the service's lines, see [../events/README.md](../events/README.md). It logs
registrations by the host of their callback, codes sent and held back, completed sign-ins and
refused renewals with their reason, each with the tenant and the address masked to its first
letter and domain (`t…@acme.example`). At start and after every change of the tenants file it
logs how many addresses and domains it read, and each domain with its tenant. A post that is
created, changed or cancelled gets a line with its tenant and its id, a link for a video one with
the tenant, and a look at the numbers one with the tenant and how many posts it was about. It never
logs a token, a code, a client secret, `MCP_SECRET`, the text, first comment or alt texts of a post,
the numbers of a post, the URL of an image or a video or a full address, and an address that belongs
to no tenant not at all.

## Limits

| What | Limit |
|---|---|
| A sign-in in progress | 15 minutes from the start in Claude |
| Codes per address | 3 in 15 minutes, 10 in 24 hours, for all its sign-ins together |
| Codes per domain | 20 sent through the domain in 24 hours that nobody used yet; a completed sign-in gives the codes of its address back. Addresses in `emails` do not count and are never held back by it |
| Codes for all addresses | 30 a minute |
| Wrong codes | 5 per sign-in; the fifth ends it |
| Addresses per sign-in | 3 |
| Sign-ins in progress | 2,000; when full, the oldest one without a code goes |
| A form | 8 KB |

A code held back by a limit gets the same page as one sent, and the log names the limit.

Without the limit per domain, anyone who knows an enabled domain could type made-up addresses of
it, each with a budget of its own, and send 30 mails a minute into it: enough to flood the
mailboxes of a customer, bounce thousands of mails through the mail server and hold back the
codes of every tenant. A used code frees its place, so a team of any size gets through; when
more than 20 people of a domain ask at the very same moment, the others get their code on a
second try. Someone who keeps the limit full can still hold back the codes of the domain's
people who are not listed; listing them takes them out of its reach.

## Modules

| Module | Role |
|---|---|
| `remote_server.py` | `build_app()`, the descriptions of the tools, `/health` and `main()` |
| `remote_tools.py` | What the tools do, without the SDK, and the wording of failures |
| `publishing.py` | The same for the tools that publish and plan posts |
| `cards.py` | What both servers share: the limits, the carousel models, the bodies of cards and carousels |
| `client.py` | The HTTP clients of the service, of `contentgun-transcribe` and of `contentgun-publish` on a shared base; the one of the service is shared with the local server |
| `preview.py` | The JPEG preview and the contact sheet, shared with the local server |
| `remote_config.py` | The settings from the environment |
| `oauth.py` | The OAuth provider: signed clients, codes and tokens |
| `login.py` | The sign-ins in progress, the codes and the limits |
| `login_pages.py` | The sign-in pages, their texts in German and English, and the mail |
| `accounts.py` | Address to tenant, by the address or its domain, from the tenants file or `MCP_EMAILS` |
| `signing.py` | HMAC keys derived per purpose from `MCP_SECRET` and `MCP_PUBLIC_URL` |
| `mailer.py` | SMTP and the console |
| `logs.py` | The log lines: text, or JSON with `LOG_FORMAT=json`, in the form of `app/logs.py`, which this folder may not import |
| `version.py` | The version, the same as the service's |

The remote modules import nothing that only the local server uses, and
`tests/test_mcp_remote_server.py` checks that. The tests run the server in process with `tests/mcp_remote.py`, which plays the steps
of claude.ai, a mailbox that collects the codes, and a clock that moves forward.
`tests/test_mcp_remote_tools.py` runs the tools against a fake of the service,
`tests/test_mcp_remote_publish.py` those for posts against a fake of `contentgun-publish`, and
`tests/test_mcp_remote_e2e.py` against the real service, with Chromium and storage in memory.
