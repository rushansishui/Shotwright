import json
from io import BytesIO
from zipfile import ZipFile

from PIL import Image

from shotwright.providers import registry
from shotwright.providers.base import ProviderSpec


class _FakeCopyLLM:
    def __init__(self, settings):
        pass

    def complete(self, messages, *, json_mode=False):
        assert json_mode is True
        if "电商广告制作助理" in messages[0]["content"]:
            return json.dumps(
                {
                    "product_name": "65W 氮化镓充电器",
                    "sku": "GAN-65W",
                    "selling_point": "小巧体积，三口同时快充",
                    "cta": "立即了解",
                    "price": "¥169",
                    "brand_name": "",
                },
                ensure_ascii=False,
            )
        return json.dumps(
            {
                "locales": {
                    "zh-CN": {
                        "product_name": "氮化镓充电器",
                        "selling_points": ["小巧体积，三口快充", "体积小巧，三口同时快充"],
                        "cta": "立即了解",
                    },
                    "en-US": {
                        "product_name": "GaN Charger",
                        "selling_points": [
                            "Compact design with three-port fast charging",
                            "Small enough for three devices to charge fast",
                        ],
                        "cta": "Learn more",
                    },
                }
            },
            ensure_ascii=False,
        )


registry.register(
    ProviderSpec(kind="llm", id="studio-copy-fake", name="Studio copy fake", offline=True),
    _FakeCopyLLM,
)


class _FakeVisionLLM:
    vision_model = "studio-vision-fake"

    def __init__(self, settings):
        pass

    def see(self, prompt, images):
        assert "按顺序编号 1 到 3" in prompt
        assert len(images) == 3
        return json.dumps(
            {
                "items": [
                    {"index": 1, "role": "primary", "confidence": 0.96, "reason": "商品完整清晰"},
                    {"index": 2, "role": "detail", "confidence": 0.9, "reason": "商品局部细节"},
                    {"index": 3, "role": "background", "confidence": 0.85, "reason": "干净场景背景"},
                ]
            },
            ensure_ascii=False,
        )


registry.register(
    ProviderSpec(kind="llm", id="studio-vision-fake", name="Studio vision fake", offline=True),
    _FakeVisionLLM,
)


def _png(color, *, transparent=False, size=(240, 240)):
    image = BytesIO()
    mode = "RGBA" if transparent else "RGB"
    fill = (0, 0, 0, 0) if transparent else color
    picture = Image.new(mode, size, fill)
    if transparent:
        picture.paste((*color, 255), (60, 60, 180, 180))
    picture.save(image, "PNG")
    return image.getvalue()


def _post_package(client, **overrides):
    fields = {
        "name": "65W GaN Charger",
        "sku": "GAN-65W",
        "selling_point": "Small body, three-device fast charging",
        "cta": "Learn more",
        "price": "$49",
        "brand_name": "Studio Test",
        "rights": "Owned studio photography; commercial use approved",
        "auto_render": "true",
    }
    fields.update({key: value for key, value in overrides.items() if key in fields})
    files = overrides.get("files") or [
        ("primary", ("product.png", _png((210, 30, 30), transparent=True), "image/png")),
        ("background", ("scene.png", _png((30, 180, 60)), "image/png")),
    ]
    return client.post("/api/v2/studio/product-packages", data=fields, files=files)


def _render_id(pack, project_id):
    return next(job["result"]["render_id"] for job in pack["jobs"] if job["project_id"] == project_id)


def _approve(client, project, render_id, reviewer="Variant QA"):
    response = client.put(
        f"/api/v2/projects/{project.id}/renders/{render_id}/product-review",
        json={
            "reviewer": reviewer,
            "shots": {
                shot_id: {"verdict": "pass", "note": "Product appearance, copy and CTA verified"}
                for shot_id in project.product_ad.sources
            },
        },
    )
    assert response.status_code == 200, response.text
    review = response.json()
    assert review["approved"] is True
    return review


def test_studio_creates_protected_product_master_and_renders(client, store):
    response = _post_package(client)
    assert response.status_code == 201, response.text
    body = response.json()
    project_id = body["project"]["id"]
    saved = store.load(project_id)

    assert body["render_error"] == ""
    assert body["job"]["state"] == "done", body["job"]
    assert saved.product_ad is not None
    assert len(saved.product_ad.sources) == 2
    assert saved.product_ad.sku == "GAN-65W"
    assert len(saved.shots) == 3
    for shot_id, source in saved.product_ad.sources.items():
        shot = saved.shot(shot_id)
        assert shot.visual.locked is True
        assert shot.visual.fit == "contain"
        assert shot.visual.selected == source.asset_id
        assert saved.assets[source.asset_id].sha256 == source.sha256
    assert any(overlay.text == "$49" for overlay in saved.overlays)
    assert any(overlay.text == "Learn more" for overlay in saved.overlays)
    listed = client.get("/api/v2/studio/product-packages")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["items"]] == [project_id]

    render_id = body["job"]["result"]["render_id"]
    output = store.render_dir(project_id, render_id) / "video.mp4"
    assert output.is_file()
    assert output.stat().st_size > 0
    assert (store.render_dir(project_id, render_id) / "cost.json").is_file()

    # A product-ad package cannot leave the Studio without a current approval.
    blocked = client.get(f"/api/v2/projects/{project_id}/publish.zip")
    assert blocked.status_code == 409
    review = _approve(client, saved, render_id, reviewer="QA")
    assert review["current"] is True
    exported = client.get(f"/api/v2/projects/{project_id}/publish.zip")
    assert exported.status_code == 200, exported.text
    with ZipFile(BytesIO(exported.content)) as archive:
        names = archive.namelist()
        assert "video.mp4" in names
        assert "cost.json" in names
        assert "delivery.json" in names
        delivery = json.loads(archive.read("delivery.json"))
        assert delivery["schema"] == "shotwright-studio-delivery/1"
        assert delivery["project_id"] == project_id
        assert delivery["render_id"] == render_id
        assert delivery["sku"] == "GAN-65W"
        assert delivery["review"]["approved"] is True


def test_studio_failure_leaves_no_half_project(client, store):
    before = {project.id for project in store.list()}
    response = _post_package(client, sku="not a valid sku")
    assert response.status_code == 422
    assert {project.id for project in store.list()} == before


def test_studio_generates_eight_variant_ad_pack(client, settings, store):
    settings.defaults["llm"] = "studio-copy-fake"
    created = _post_package(
        client,
        name="氮化镓充电器",
        selling_point="小巧体积，三口快充",
        cta="立即了解",
        price="¥169",
        rights="自有实拍，已确认商用授权",
    )
    assert created.status_code == 201, created.text
    master = created.json()["project"]
    master_before = store.load(master["id"])

    response = client.post(
        f"/api/v2/studio/product-packages/{master['id']}/variants",
        json={"second_language": "en-US", "auto_render": True},
    )
    assert response.status_code == 201, response.text
    pack = response.json()
    assert len(pack["variants"]) == 8
    assert len(pack["jobs"]) == 8
    assert pack["render_errors"] == {}
    assert {item["language"] for item in pack["variants"]} == {"zh-CN", "en-US"}
    assert {item["aspect"] for item in pack["variants"]} == {"9:16", "16:9"}
    assert all(job["state"] == "done" for job in pack["jobs"])

    # The approved master itself is immutable while variants are derived.
    master_after = store.load(master["id"])
    assert master_after.revision == master_before.revision
    assert len(master_after.shots) == 3

    by_language: dict[str, set[str]] = {"zh-CN": set(), "en-US": set()}
    for item in pack["variants"]:
        variant = store.load(item["id"])
        assert variant.product_ad is not None
        assert len(variant.product_ad.sources) == 2
        assert variant.product_ad.sku == "GAN-65W"
        by_language[item["language"]].add(variant.shots[1].text)
        if item["language"] == "en-US":
            assert variant.shots[0].text == "GaN Charger"
            assert variant.shots[2].text == "Learn more"
            assert all(overlay.text != "立即了解" for overlay in variant.overlays)
        render_id = _render_id(pack, item["id"])
        assert (store.render_dir(item["id"], render_id) / "video.mp4").is_file()
    # Two different copy angles exist in both languages.
    assert len(by_language["zh-CN"]) == 2
    assert len(by_language["en-US"]) == 2

    # Every generated variant is independent: it has the same review/export
    # gate and can be approved and delivered on its own.
    first = pack["variants"][0]
    first_project = store.load(first["id"])
    first_render_id = _render_id(pack, first["id"])
    assert client.get(f"/api/v2/projects/{first['id']}/publish.zip").status_code == 409
    _approve(client, first_project, first_render_id)
    exported = client.get(f"/api/v2/projects/{first['id']}/publish.zip")
    assert exported.status_code == 200, exported.text
    with ZipFile(BytesIO(exported.content)) as archive:
        assert {"video.mp4", "cost.json", "delivery.json"} <= set(archive.namelist())
    assert client.get(f"/api/v2/studio/product-packages/{master['id']}/export.zip").status_code == 409
    for item in pack["variants"][1:]:
        variant = store.load(item["id"])
        _approve(client, variant, _render_id(pack, item["id"]))
    bundle = client.get(f"/api/v2/studio/product-packages/{master['id']}/export.zip")
    assert bundle.status_code == 200, bundle.text
    with ZipFile(BytesIO(bundle.content)) as archive:
        names = set(archive.namelist())
        assert "delivery-pack.json" in names
        assert len([name for name in names if name.endswith("/video.mp4")]) == 8
        assert len([name for name in names if name.endswith("/delivery.json")]) == 8
        assert len([name for name in names if name.endswith("/cost.json")]) == 8
        pack_manifest = json.loads(archive.read("delivery-pack.json"))
        assert pack_manifest["batch_id"] == pack["batch_id"]
        assert len(pack_manifest["variants"]) == 8
        assert all(item["reviewer"] == "Variant QA" for item in pack_manifest["variants"])

    # The master and generated batch can be reopened after a refresh/restart;
    # generated variants are not listed as masters.
    listed = client.get("/api/v2/studio/product-packages").json()["items"]
    assert [item["id"] for item in listed] == [master["id"]]
    resumed = client.get(f"/api/v2/studio/product-packages/{master['id']}")
    assert resumed.status_code == 200
    resumed_body = resumed.json()
    assert resumed_body["job"]["state"] == "done"
    assert resumed_body["pack"]["batch_id"] == pack["batch_id"]
    assert len(resumed_body["pack"]["variants"]) == 8
    assert len(resumed_body["pack"]["jobs"]) == 8
    assert resumed_body["pack"]["second_language"] == "en-US"
    assert resumed_body["pack"]["render_errors"] == {}


def test_studio_persists_render_start_errors(client, settings, monkeypatch):
    settings.defaults["llm"] = "studio-copy-fake"

    def fail_submit(*args, **kwargs):
        raise RuntimeError("queue unavailable")

    monkeypatch.setattr(client.app.state.jobs, "submit", fail_submit)
    created = _post_package(client, auto_render="true")
    assert created.status_code == 201, created.text
    master = created.json()["project"]
    assert created.json()["job"] is None
    assert created.json()["render_error"] == "queue unavailable"

    resumed = client.get(f"/api/v2/studio/product-packages/{master['id']}").json()
    assert resumed["render_error"] == "queue unavailable"

    variants = client.post(
        f"/api/v2/studio/product-packages/{master['id']}/variants",
        json={"second_language": "en-US", "auto_render": True},
    )
    assert variants.status_code == 201, variants.text
    pack = variants.json()
    assert pack["jobs"] == []
    assert len(pack["render_errors"]) == 8
    assert set(pack["render_errors"].values()) == {"queue unavailable"}

    reopened = client.get(f"/api/v2/studio/product-packages/{master['id']}").json()
    assert reopened["pack"]["render_errors"] == pack["render_errors"]
    assert reopened["pack"]["second_language"] == "en-US"


def test_studio_brief_extracts_only_stated_fields(client, settings):
    settings.defaults["llm"] = "studio-copy-fake"
    response = client.post(
        "/api/v2/studio/brief/parse",
        json={
            "brief": "给 65W 氮化镓充电器做广告，SKU GAN-65W，卖点小巧体积三口同时快充，169 元，引导立即了解。"
        },
    )
    assert response.status_code == 200, response.text
    draft = response.json()
    assert draft == {
        "product_name": "65W 氮化镓充电器",
        "sku": "GAN-65W",
        "selling_point": "小巧体积，三口同时快充",
        "cta": "立即了解",
        "price": "¥169",
        "brand_name": "",
    }


def test_studio_classifies_uploaded_assets(client, settings):
    settings.defaults["llm"] = "studio-vision-fake"
    response = client.post(
        "/api/v2/studio/assets/classify",
        files=[
            ("files", ("product.png", _png((200, 20, 20), transparent=True), "image/png")),
            ("files", ("detail.png", _png((20, 20, 200)), "image/png")),
            ("files", ("scene.png", _png((20, 200, 20)), "image/png")),
        ],
    )
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert [(item["index"], item["role"]) for item in items] == [
        (1, "primary"),
        (2, "detail"),
        (3, "background"),
    ]
    assert all(0 <= item["confidence"] <= 1 for item in items)
