import tomllib
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import ValidationError

from app.schemas import MAX_DOCUMENT_SLIDES, MAX_FIELD_LENGTH, RenderRequest

if TYPE_CHECKING:
    from app.templating import TemplateSpec

GUIDE_KEYS = frozenset({"carousel"})
CAROUSEL_KEYS = frozenset({"prompt", "slides"})
TEMPLATE_KEY = "template"
ICON_NAME_KEY = "icon_name"
COVER = "carousel-cover"
CONTENT = "carousel-content"
CLOSING = "carousel-closing"
MIN_SLIDES = 3


@dataclass(frozen=True)
class ExampleSlide:
    template: str
    fields: dict[str, str]
    icon_name: str | None = None


@dataclass(frozen=True)
class ExampleCarousel:
    prompt: str
    slides: tuple[ExampleSlide, ...]


def _expected(number: int, count: int) -> str:
    if number == 1:
        return COVER
    return CLOSING if number == count else CONTENT


def _refusal(
    spec: "TemplateSpec", values: dict[str, object], icon_name: object, icons: Collection[str]
) -> str:
    """Why a render request with these fields and this icon would be refused, or an empty string.
    The rules of resolve_fields() and resolve_icon_name(), which this module cannot import:
    app.rendering imports app.templating, which imports this module."""
    unknown = sorted(set(values) - set(spec.fields))
    if unknown:
        return (
            f"Field {unknown[0]!r} is not accepted by template {spec.id!r}. "
            f"Accepted: {', '.join(spec.fields)}"
        )
    try:
        RenderRequest.model_validate(values)
    except ValidationError as exc:
        first = exc.errors()[0]
        location = ".".join(str(part) for part in first.get("loc", ()))
        return f"{location}: {first.get('msg', 'Invalid value')}"
    for name, value in values.items():
        if not isinstance(value, str):
            return f"Field {name!r} must be a string"
        limit = spec.limits.get(name, MAX_FIELD_LENGTH)
        if len(value) > limit:
            return f"Field {name!r} must be at most {limit} characters"
    for name in spec.required:
        value = values.get(name)
        if value is None:
            value = spec.defaults.get(name, "")
        if not value.strip():
            return f"Field {name!r} is required by template {spec.id!r}"
    if icon_name is not None:
        if not spec.accepts_icon:
            return f"Template {spec.id!r} does not accept an icon"
        if not isinstance(icon_name, str) or icon_name not in icons:
            known = f"Known: {', '.join(sorted(icons))}" if icons else "The bundle has no icons"
            return f"Unknown icon {icon_name!r} for template {spec.id!r}. {known}"
    return ""


def load_example_carousel(
    path: Path,
    bundle: str,
    specs: Mapping[str, "TemplateSpec"],
    icons: Collection[str],
) -> ExampleCarousel | None:
    """The example carousel of a bundle's guide.toml, every slide checked like a render request,
    or None for a bundle without the file."""
    if not path.is_file():
        return None

    def invalid(problem: str) -> RuntimeError:
        return RuntimeError(f"{path}: The guide of bundle {bundle!r} {problem}.")

    try:
        with path.open("rb") as handle:
            raw = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise invalid(f"is not valid TOML: {exc}") from None
    unknown = sorted(set(raw) - GUIDE_KEYS)
    if unknown:
        raise invalid(f"has the unknown key {unknown[0]!r}")
    carousel = raw.get("carousel")
    if not isinstance(carousel, dict):
        raise invalid("has no [carousel] table")
    unknown = sorted(set(carousel) - CAROUSEL_KEYS)
    if unknown:
        raise invalid(f"has the unknown key {unknown[0]!r} in [carousel]")
    prompt = carousel.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise invalid("has a [carousel] without a prompt")

    entries = carousel.get("slides", [])
    if not isinstance(entries, list):
        raise invalid("has slides that are not a list of tables: write each as [[carousel.slides]]")
    if not MIN_SLIDES <= len(entries) <= MAX_DOCUMENT_SLIDES:
        raise invalid(
            f"has {len(entries)} slides, where a carousel has a {COVER}, at least one {CONTENT} "
            f"and a {CLOSING}, {MAX_DOCUMENT_SLIDES} slides at most"
        )
    slides = []
    for number, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            raise invalid(f"has a slide {number} that is not a table")
        values = dict(entry)
        name = values.pop(TEMPLATE_KEY, None)
        icon_name = values.pop(ICON_NAME_KEY, None)
        expected = _expected(number, len(entries))
        if name != expected:
            given = "no template" if name is None else repr(name)
            raise invalid(f"has {given} as slide {number}, where a carousel has {expected!r}")
        spec = specs.get(name)
        if spec is None:
            raise invalid(f"has slide {number} on {name!r}, a template the bundle does not have")
        problem = _refusal(spec, values, icon_name, icons)
        if problem:
            raise invalid(f"has a slide {number} that a render request could not send: {problem}")
        slides.append(ExampleSlide(template=spec.id, fields=values, icon_name=icon_name))
    return ExampleCarousel(prompt=prompt.strip(), slides=tuple(slides))
