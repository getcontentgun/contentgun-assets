import secrets
from pathlib import Path

from fastapi.responses import HTMLResponse
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from app.video import MAX_BYTES, Video, VideoError

LANGUAGES = ("de", "en")

TEXTS = {
    "de": {
        "form": (
            "Video hochladen",
            "Wählen Sie das Video für Ihren Post aus und laden Sie es hoch. Danach geht es in "
            "Claude weiter.",
        ),
        "done": (
            "Das Video ist da",
            "Gehen Sie zurück zu Claude und schreiben Sie, dass das Video hochgeladen ist.",
        ),
        "expired": (
            "Der Link ist abgelaufen",
            "Bitten Sie Claude um einen neuen Link für Ihr Video.",
        ),
        "invalid": (
            "Der Link stimmt nicht",
            "Öffnen Sie den Link aus Claude noch einmal, oder bitten Sie Claude um einen neuen.",
        ),
        "unavailable": (
            "Das klappt gerade nicht",
            "Laden Sie diese Seite in ein paar Minuten noch einmal.",
        ),
        "label": "Video",
        "limits": (
            "MP4 oder MOV, 3 Sekunden bis 15 Minuten, höchstens 300 MB und 1920 Pixel breit. Am "
            "besten hochkant in 9:16."
        ),
        "send": "Hochladen",
        "no_script": "Zum Hochladen muss JavaScript eingeschaltet sein.",
        "sending": "Das Video wird hochgeladen. Lassen Sie diese Seite offen.",
        "checking": "Das Video wird geprüft und gespeichert.",
        "broken": "Die Verbindung ist abgebrochen. Versuchen Sie es noch einmal.",
        "failed": "Das hat nicht geklappt. Versuchen Sie es in ein paar Minuten noch einmal.",
        "facts": "{length}, {width} × {height} Pixel.",
        "watch": "Video ansehen",
        "available": (
            "Das Video liegt {hours} Stunden bereit. So lange hat Claude Zeit, den Post anzulegen, "
            "auch einen für später."
        ),
        "refused": {
            "too_large": (
                "Das Video ist zu groß. Erlaubt sind höchstens 300 MB. Exportieren Sie es kleiner, "
                "zum Beispiel in 1080p."
            ),
            "empty": "Die Datei ist leer.",
            "unreadable": "Die Datei ist kein MP4 oder MOV, oder sie ist beschädigt.",
            "fragmented": (
                "Die Datei ist ein fragmentiertes MP4, das sich nicht prüfen lässt. Exportieren "
                "Sie das Video noch einmal als normales MP4."
            ),
            "no_picture": "Die Datei enthält kein Bild, nur Ton.",
            "picture_codec": (
                "Das Bild ist weder H.264 noch H.265 (HEVC). Exportieren Sie das Video in einem "
                "dieser Formate."
            ),
            "sound_codec": "Der Ton ist kein AAC. Exportieren Sie das Video mit AAC-Ton.",
            "too_short": "Das Video ist zu kurz: {length}. Es müssen mindestens 3 Sekunden sein.",
            "too_long": "Das Video ist zu lang: {length}. Erlaubt sind höchstens 15 Minuten.",
            "too_wide": (
                "Das Video ist {width} Pixel breit. Erlaubt sind höchstens 1920. Exportieren Sie "
                "es in 1080p."
            ),
        },
    },
    "en": {
        "form": (
            "Upload your video",
            "Choose the video for your post and upload it. Then carry on in Claude.",
        ),
        "done": (
            "The video has arrived",
            "Go back to Claude and write that the video is uploaded.",
        ),
        "expired": (
            "The link has expired",
            "Ask Claude for a new link for your video.",
        ),
        "invalid": (
            "The link is not right",
            "Open the link from Claude again, or ask Claude for a new one.",
        ),
        "unavailable": (
            "This does not work right now",
            "Load this page again in a few minutes.",
        ),
        "label": "Video",
        "limits": (
            "MP4 or MOV, 3 seconds to 15 minutes, at most 300 MB and 1920 pixels wide. Best held "
            "upright, in 9:16."
        ),
        "send": "Upload",
        "no_script": "Uploading needs JavaScript to be switched on.",
        "sending": "The video is being uploaded. Keep this page open.",
        "checking": "The video is being checked and stored.",
        "broken": "The connection broke off. Try again.",
        "failed": "That did not work. Try again in a few minutes.",
        "facts": "{length}, {width} × {height} pixels.",
        "watch": "Watch the video",
        "available": (
            "The video is available for {hours} hours. Claude has that long to create the post, "
            "also one for later."
        ),
        "refused": {
            "too_large": (
                "The video is too large. At most 300 MB are allowed. Export it smaller, in 1080p "
                "for example."
            ),
            "empty": "The file is empty.",
            "unreadable": "The file is no MP4 or MOV, or it is damaged.",
            "fragmented": (
                "The file is a fragmented MP4, which cannot be checked. Export the video again as "
                "a normal MP4."
            ),
            "no_picture": "The file holds no picture, only sound.",
            "picture_codec": (
                "The picture is neither H.264 nor H.265 (HEVC). Export the video in one of these "
                "formats."
            ),
            "sound_codec": "The sound is no AAC. Export the video with AAC sound.",
            "too_short": "The video is too short: {length}. It takes at least 3 seconds.",
            "too_long": "The video is too long: {length}. At most 15 minutes are allowed.",
            "too_wide": (
                "The video is {width} pixels wide. At most 1920 are allowed. Export it in 1080p."
            ),
        },
    },
}

_environment = Environment(
    loader=FileSystemLoader(Path(__file__).parent), autoescape=True, undefined=StrictUndefined
)
_template = _environment.get_template("upload_page.html.j2")


def language_of(accepted: str) -> str:
    """The first of de and en with the highest weight in an Accept-Language header, else en."""
    best, best_weight = "en", 0.0
    for part in accepted.split(","):
        tag, *parameters = part.strip().split(";")
        primary = tag.strip().lower().split("-")[0]
        weight = 1.0
        for parameter in parameters:
            name, _, value = parameter.strip().partition("=")
            if name.strip() == "q":
                try:
                    weight = float(value)
                except ValueError:
                    weight = 0.0
        if primary in LANGUAGES and weight > best_weight:
            best, best_weight = primary, weight
    return best


def _length(language: str, seconds: float) -> str:
    if seconds >= 60:
        minutes, rest = divmod(int(seconds), 60)
        return f"{minutes}:{rest:02d} min"
    number = f"{seconds:g}"
    return f"{number.replace('.', ',') if language == 'de' else number} s"


def refusal(language: str, error: VideoError) -> str:
    """Why a video is refused, as sentences for the person who uploads it."""
    values: dict[str, object] = dict(error.values)
    if "seconds" in error.values:
        values["length"] = _length(language, error.values["seconds"])
    return TEXTS[language]["refused"][error.reason].format(**values)


def form_page(language: str, seconds_left: int) -> HTMLResponse:
    """The page that takes a video, for as long as its URL does."""
    return page(language, "form", 200, seconds_left=seconds_left, max_bytes=MAX_BYTES)


def done_page(language: str, url: str, video: Video, hours: int) -> HTMLResponse:
    """The page once the video is there."""
    length = _length(language, video.seconds)
    return page(language, "done", 200, url=url, video=video, length=length, hours=hours)


def page(language: str, state: str, status: int, **values: object) -> HTMLResponse:
    nonce = secrets.token_urlsafe(16)
    html = _template.render(
        language=language,
        state=state,
        texts=TEXTS[language],
        nonce=nonce,
        **values,
    )
    headers = {
        "Content-Security-Policy": (
            f"default-src 'none'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; "
            "connect-src 'self'; form-action 'none'; frame-ancestors 'none'; base-uri 'none'"
        ),
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "X-Robots-Tag": "noindex",
    }
    return HTMLResponse(html, status_code=status, headers=headers)
