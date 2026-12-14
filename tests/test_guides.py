import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.errors import ApiError
from app.rendering import check_render
from app.schemas import RenderRequest
from app.templating import TemplateRegistry, load_bundles
from tests.conftest import (
    BUILTIN_DIR,
    BUNDLE,
    CLOSING,
    CONTENT,
    COVER,
    SQUARE_SVG,
    write_bundle,
)

CAROUSEL_TEMPLATES = {
    "carousel-cover": (
        'formats = ["4:5"]\nfields = ["headline", "topic"]\nrequired = ["headline"]\n'
        '[limits]\ntopic = 20\n[samples]\nheadline = "Titel"\n'
    ),
    "carousel-content": (
        'formats = ["4:5"]\nfields = ["headline", "body"]\nrequired = ["headline"]\nicon = true\n'
        '[samples]\nheadline = "Punkt"\n'
    ),
    "carousel-closing": (
        'formats = ["4:5"]\nfields = ["headline", "cta"]\nrequired = ["headline"]\n'
        '[samples]\nheadline = "Schluss"\n'
    ),
}
SLIDES = [
    {"template": "carousel-cover", "topic": "Thema", "headline": "Drei Dinge"},
    {"template": "carousel-content", "headline": "Eins", "body": "Ein Punkt.", "icon_name": "star"},
    {"template": "carousel-content", "headline": "Zwei"},
    {"template": "carousel-closing", "headline": "Fertig", "cta": "Und du?"},
]


def carousel_bundle(root: Path, templates: dict[str, str] = CAROUSEL_TEMPLATES) -> Path:
    """A bundle with the three carousel templates, whose content slide takes the icon star."""
    bundle = write_bundle(root, templates=templates)
    icons = bundle / "assets" / "icons"
    icons.mkdir(parents=True)
    (icons / "star.svg").write_text(SQUARE_SVG, encoding="utf-8")
    return bundle


def guide_toml(slides: list[dict] = SLIDES, prompt: str | None = "Erstelle ein Karussell.") -> str:
    """A guide.toml; JSON strings, numbers and lists are valid TOML values."""
    lines = ["[carousel]"]
    if prompt is not None:
        lines.append(f"prompt = {json.dumps(prompt)}")
    for slide in slides:
        lines += ["", "[[carousel.slides]]"]
        lines += [f"{key} = {json.dumps(value)}" for key, value in slide.items()]
    return "\n".join(lines) + "\n"


def write_guide(bundle: Path, text: str) -> Path:
    path = bundle / "guide.toml"
    path.write_text(text, encoding="utf-8")
    return bundle.resolve() / "guide.toml"


def refusal(root: Path) -> str:
    with pytest.raises(RuntimeError) as excinfo:
        load_bundles(root)
    return str(excinfo.value)


def changed(index: int, changes: dict) -> list[dict]:
    """SLIDES with one slide changed; None removes a key."""
    slide = {key: value for key, value in (SLIDES[index] | changes).items() if value is not None}
    return [*SLIDES[:index], slide, *SLIDES[index + 1 :]]


def test_the_example_carousel_is_loaded_with_template_ids(tmp_path):
    bundle = carousel_bundle(tmp_path)
    write_guide(bundle, guide_toml(prompt="\nErstelle ein Karussell.\n"))
    carousel = load_bundles(tmp_path)["mini"].example_carousel
    assert carousel.prompt == "Erstelle ein Karussell."
    assert [slide.template for slide in carousel.slides] == [
        "mini/carousel-cover",
        "mini/carousel-content",
        "mini/carousel-content",
        "mini/carousel-closing",
    ]
    assert carousel.slides[0].fields == {"topic": "Thema", "headline": "Drei Dinge"}
    assert carousel.slides[1].fields == {"headline": "Eins", "body": "Ein Punkt."}
    assert [slide.icon_name for slide in carousel.slides] == [None, "star", None, None]


def test_a_bundle_without_a_guide_has_no_example_carousel(tmp_path):
    carousel_bundle(tmp_path)
    assert load_bundles(tmp_path)["mini"].example_carousel is None


def test_every_example_slide_of_the_bundle_of_the_suite_passes_as_a_render_request():
    registry = TemplateRegistry.load(BUILTIN_DIR)
    carousel = registry.bundle(BUNDLE).example_carousel
    assert [slide.template for slide in carousel.slides] == [
        COVER,
        CONTENT,
        CONTENT,
        CONTENT,
        CLOSING,
    ]
    for slide in carousel.slides:
        icon = {} if slide.icon_name is None else {"icon_name": slide.icon_name}
        body = {"template": slide.template, **slide.fields, **icon}
        check_render(registry, RenderRequest.model_validate(body))


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        pytest.param("[carousel\n", "is not valid TOML: ", id="toml"),
        pytest.param(
            guide_toml() + '\n[cards]\nprompt = "x"\n', "has the unknown key 'cards'.", id="key"
        ),
        pytest.param("# Not yet.\n", "has no [carousel] table.", id="no-carousel"),
        pytest.param('carousel = "x"\n', "has no [carousel] table.", id="carousel-no-table"),
        pytest.param(
            guide_toml().replace("[carousel]\n", '[carousel]\ntitle = "x"\n', 1),
            "has the unknown key 'title' in [carousel].",
            id="carousel-key",
        ),
        pytest.param(guide_toml(prompt=None), "has a [carousel] without a prompt.", id="no-prompt"),
        pytest.param(
            guide_toml(prompt=" \n"), "has a [carousel] without a prompt.", id="blank-prompt"
        ),
        pytest.param(
            '[carousel]\nprompt = "x"\n\n[carousel.slides]\ntemplate = "carousel-cover"\n',
            "has slides that are not a list of tables: write each as [[carousel.slides]].",
            id="slides-table",
        ),
        pytest.param(
            guide_toml([SLIDES[0], SLIDES[-1]]),
            "has 2 slides, where a carousel has a carousel-cover, at least one carousel-content "
            "and a carousel-closing, 20 slides at most.",
            id="too-few",
        ),
        pytest.param(
            guide_toml([SLIDES[0], *[SLIDES[2]] * 19, SLIDES[-1]]),
            "has 21 slides, ",
            id="too-many",
        ),
        pytest.param(
            '[carousel]\nprompt = "x"\nslides = ["a", "b", "c"]\n',
            "has a slide 1 that is not a table.",
            id="slide-no-table",
        ),
        pytest.param(
            guide_toml([SLIDES[1], SLIDES[0], *SLIDES[2:]]),
            "has 'carousel-content' as slide 1, where a carousel has 'carousel-cover'.",
            id="content-first",
        ),
        pytest.param(
            guide_toml([SLIDES[0], SLIDES[3], SLIDES[3]]),
            "has 'carousel-closing' as slide 2, where a carousel has 'carousel-content'.",
            id="closing-between",
        ),
        pytest.param(
            guide_toml([SLIDES[0], {"headline": "Eins"}, SLIDES[3]]),
            "has no template as slide 2, where a carousel has 'carousel-content'.",
            id="no-template",
        ),
        pytest.param(
            guide_toml(changed(0, {"template": "mini/carousel-cover"})),
            "has 'mini/carousel-cover' as slide 1, where a carousel has 'carousel-cover'.",
            id="template-id",
        ),
    ],
)
def test_a_broken_guide_stops_the_start(tmp_path, text, problem):
    guide = write_guide(carousel_bundle(tmp_path), text)
    assert refusal(tmp_path).startswith(f"{guide}: The guide of bundle 'mini' {problem}")


def test_a_slide_on_a_template_the_bundle_lacks_stops_the_start(tmp_path):
    templates = {
        name: toml for name, toml in CAROUSEL_TEMPLATES.items() if name != "carousel-closing"
    }
    guide = write_guide(carousel_bundle(tmp_path, templates), guide_toml())
    assert refusal(tmp_path) == (
        f"{guide}: The guide of bundle 'mini' has slide 4 on 'carousel-closing', a template the "
        "bundle does not have."
    )


def test_a_guide_linked_in_from_outside_the_bundle_stops_the_start(tmp_path):
    root = tmp_path / "bundles"
    bundle = carousel_bundle(root)
    outside = tmp_path / "guide.toml"
    outside.write_text(guide_toml(), encoding="utf-8")
    (bundle / "guide.toml").symlink_to(outside)
    assert refusal(root) == (
        f"{bundle.resolve() / 'guide.toml'}: The guide of bundle 'mini' lies outside the bundle."
    )


# Every way a slide's fields or icon can be refused, as (slide index, changes, reason).
FIELD_CASES = [
    pytest.param(
        1,
        {"note": "x"},
        "Field 'note' is not accepted by template 'mini/carousel-content'. "
        "Accepted: headline, body",
        id="undeclared",
    ),
    pytest.param(2, {"body": 5}, "Field 'body' must be a string", id="not-a-string"),
    pytest.param(
        2, {"headline": 5}, "headline: Input should be a valid string", id="typed-not-a-string"
    ),
    pytest.param(
        2,
        {"headline": " "},
        "Field 'headline' is required by template 'mini/carousel-content'",
        id="blank-required",
    ),
    pytest.param(
        3,
        {"headline": None},
        "Field 'headline' is required by template 'mini/carousel-closing'",
        id="missing-required",
    ),
    pytest.param(
        0,
        {"headline": "W" * 141},
        "headline: String should have at most 140 characters",
        id="typed-limit",
    ),
    pytest.param(
        0, {"topic": "W" * 21}, "Field 'topic' must be at most 20 characters", id="template-limit"
    ),
    pytest.param(
        1, {"body": "W" * 201}, "Field 'body' must be at most 200 characters", id="service-limit"
    ),
    pytest.param(
        0,
        {"icon_name": "star"},
        "Template 'mini/carousel-cover' does not accept an icon",
        id="icon-on-cover",
    ),
    pytest.param(
        1,
        {"icon_name": "moon"},
        "Unknown icon 'moon' for template 'mini/carousel-content'",
        id="unknown-icon",
    ),
]


@pytest.mark.parametrize(("index", "changes", "reason"), FIELD_CASES)
def test_a_slide_that_a_render_request_could_not_send_stops_the_start(
    tmp_path, index, changes, reason
):
    guide = write_guide(carousel_bundle(tmp_path), guide_toml(changed(index, changes)))
    assert refusal(tmp_path).startswith(
        f"{guide}: The guide of bundle 'mini' has a slide {index + 1} that a render request "
        f"could not send: {reason}"
    )


@pytest.mark.parametrize(("index", "changes", "reason"), FIELD_CASES)
def test_the_same_slide_is_refused_as_a_render_request(tmp_path, index, changes, reason):
    carousel_bundle(tmp_path)
    registry = TemplateRegistry.load(tmp_path)
    slide = changed(index, changes)[index]
    body = slide | {"template": f"mini/{slide['template']}"}
    try:
        check_render(registry, RenderRequest.model_validate(body))
    except ApiError as exc:
        message = exc.message
    except ValidationError as exc:
        first = exc.errors()[0]
        message = f"{first['loc'][0]}: {first['msg']}"
    else:
        pytest.fail("The render request went through.")
    assert message.startswith(reason)
