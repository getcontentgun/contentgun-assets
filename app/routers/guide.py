from fastapi import APIRouter

from app.auth import CurrentTenant
from app.guides import ExampleCarousel
from app.schemas import (
    ExampleCarouselInfo,
    ExampleSlideInfo,
    GuideBundleInfo,
    GuideResponse,
    GuideTemplateInfo,
)

router = APIRouter(prefix="/v1", tags=["guide"])


def _carousel(example: ExampleCarousel | None) -> ExampleCarouselInfo | None:
    if example is None:
        return None
    slides = [
        ExampleSlideInfo(
            template=slide.template, fields=dict(slide.fields), icon_name=slide.icon_name
        )
        for slide in example.slides
    ]
    return ExampleCarouselInfo(prompt=example.prompt, slides=slides)


@router.get("/guide", response_model=GuideResponse)
async def guide(tenant: CurrentTenant) -> GuideResponse:
    registry = tenant.registry
    bundles = [
        GuideBundleInfo(
            name=bundle.name,
            description=bundle.description,
            carousel=_carousel(bundle.example_carousel),
        )
        for bundle in registry.bundles
    ]
    templates = [
        GuideTemplateInfo(
            id=spec.id,
            bundle=spec.bundle,
            description=spec.description,
            accepts_image=spec.accepts_image,
            samples=dict(spec.samples),
        )
        for spec in registry.specs
    ]
    return GuideResponse(bundles=bundles, templates=templates)
