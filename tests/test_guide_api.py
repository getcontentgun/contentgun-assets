from tests.conftest import (
    ACME,
    ACME_CARD,
    AUTH,
    BUNDLE,
    CLOSING,
    CONTENT,
    COVER,
    INTERNAL_KEY,
    SOLO,
    SOLO_CARD,
    bearer,
    registry_of,
    tenant_auth,
)


async def test_the_guide_needs_a_key(client):
    response = await client.get("/v1/guide")
    assert response.status_code == 401
    assert response.json() == {"ok": False, "error": "Unauthorized."}


async def test_the_guide_lists_every_template_with_its_samples(client, app):
    response = await client.get("/v1/guide", headers=AUTH)
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["templates"] == [
        {
            "id": spec.id,
            "bundle": spec.bundle,
            "description": spec.description,
            "accepts_image": spec.accepts_image,
            "samples": spec.samples,
        }
        for spec in registry_of(app).specs
    ]
    assert all(template["samples"] for template in body["templates"])


async def test_the_guide_carries_the_example_carousel_of_the_bundle(client, app):
    body = (await client.get("/v1/guide", headers=AUTH)).json()
    bundle = registry_of(app).bundle(BUNDLE)
    example = bundle.example_carousel
    assert body["bundles"] == [
        {
            "name": BUNDLE,
            "description": bundle.description,
            "carousel": {
                "prompt": example.prompt,
                "slides": [
                    {"template": slide.template, "fields": slide.fields, "icon_name": None}
                    for slide in example.slides
                ],
            },
        }
    ]
    slides = body["bundles"][0]["carousel"]["slides"]
    assert [slide["template"] for slide in slides] == [COVER, CONTENT, CONTENT, CONTENT, CLOSING]


async def test_a_tenant_gets_the_guide_of_its_own_bundles_only(tenant_client, tenant_app):
    acme = (await tenant_client.get("/v1/guide", headers=tenant_auth(ACME))).json()
    builtin = tenant_app.state.tenants.builtin_ids
    assert [template["id"] for template in acme["templates"]] == sorted([*builtin, ACME_CARD])
    carousels = {bundle["name"]: bundle["carousel"] for bundle in acme["bundles"]}
    assert list(carousels) == sorted(["acme-brand", BUNDLE])
    assert carousels["acme-brand"] is None
    assert carousels[BUNDLE]["slides"][0]["template"] == COVER

    solo = (await tenant_client.get("/v1/guide", headers=tenant_auth(SOLO))).json()
    assert [template["id"] for template in solo["templates"]] == [SOLO_CARD]
    assert [(bundle["name"], bundle["carousel"]) for bundle in solo["bundles"]] == [
        ("solo-cards", None)
    ]


async def test_the_internal_key_gets_the_guide_of_the_tenant_it_names(tenant_client):
    headers = bearer(INTERNAL_KEY) | {"X-Contentgun-Tenant": SOLO}
    body = (await tenant_client.get("/v1/guide", headers=headers)).json()
    assert [template["id"] for template in body["templates"]] == [SOLO_CARD]
