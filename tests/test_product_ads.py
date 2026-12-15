import json
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO

import pytest
from PIL import Image

from shotwright.cli import main
from shotwright.core.models import Project, Shot
from shotwright.core.store import ProjectStore
from shotwright.media.ffmpeg import extract_frame, probe
from shotwright.services import ad_variants
from tests.test_ad_variants import _render


def _upload(client, url, color, *, transparent=False):
    image = BytesIO()
    picture = Image.new("RGBA" if transparent else "RGB", (96, 64), (0, 0, 0, 0) if transparent else color)
    if transparent:
        picture.paste(color, (30, 18, 66, 46))
    picture.save(image, "PNG")
    response = client.post(url + "/assets", files={"file": ("product.png", image.getvalue(), "image/png")})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_product_master_preserves_sku_and_brand_through_render(
    client, settings, store, tmp_path, monkeypatch
):
    base = "/api/v2"
    project = store.create(Project())
    url = f"{base}/projects/{project.id}"
    first = _upload(client, url, "red", transparent=True)
    second = _upload(client, url, "blue")
    request = {
        "sku": "MUG-01",
        "name": "旅行杯",
        "rights": "fixture license",
        "assets": {"primary": first, "detail": second},
    }
    import_url = url + "/library/skus"
    original = client.post(import_url, json=request)
    assert original.status_code == 201, original.text
    sku = original.json()
    assert client.post(import_url, json=request).json() == sku
    updated = client.post(import_url, json={**request, "assets": {"primary": second}}).json()
    assert updated["revision"] != sku["revision"]
    assert len(client.get(f"{base}/library/skus/MUG-01").json()["revisions"]) == 2
    missing = client.post(import_url, json={**request, "assets": {"detail": second}})
    assert missing.status_code == 422

    brand = client.post(f"{base}/library/brands", json={"name": "Test brand"}).json()
    master = store.create(Project())
    master_url = f"{base}/projects/{master.id}"
    background = _upload(client, master_url, "lime")
    built = client.post(
        master_url + "/product-master",
        json={
            "sku": sku["sku"],
            "revision": sku["revision"],
            "brand_id": brand["id"],
            "selling_point": "轻巧好带",
            "cta": "马上了解",
            "price": "¥29",
            "background": background,
        },
    )
    assert built.status_code == 200, built.text
    body = built.json()
    protected = body["shots"][0]
    assert protected["visual"]["fit"] == "contain"
    rejected = client.patch(master_url + f"/shots/{protected['id']}", json={"visual": {"fit": "cover"}})
    assert rejected.status_code == 422, rejected.text
    assert body["product_ad"]["sources"][protected["id"]]["sha256"] == sku["assets"]["primary"]["sha256"]
    assert client.post(f"{base}/library/brands", json={**brand, "name": "Changed"}).status_code == 201
    assert client.get(master_url).json()["product_ad"]["brand"]["name"] == "Test brand"
    assert (
        client.post(
            master_url + f"/shots/{protected['id']}/candidates",
            json={"edit_selected": True, "confirm_charge": True},
        ).status_code
        == 409
    )
    variant = client.post(
        master_url + "/ad-variants",
        headers={"Idempotency-Key": "first"},
        json={"variants": [{"title": "横屏", "aspect": "16:9", "voice": {"provider": "silent"}}]},
    )
    assert variant.status_code == 201, variant.text
    variant_id = variant.json()["variants"][0]["id"]
    variant_url = f"{base}/projects/{variant_id}"
    assert client.get(variant_url).json()["canvas"]["aspect"] == "16:9"
    job = _render(client, variant_url)
    output = store.render_dir(variant_id, job["result"]["render_id"]) / "video.mp4"
    info = probe(output)
    assert info.width > info.height
    frame = extract_frame(output, tmp_path / "composite.png", at=0.2)
    with Image.open(frame) as picture:
        picture = picture.convert("RGB")
        red, green, _ = picture.getpixel((picture.width // 2, picture.height * 2 // 5))
        assert red > 160 and green < 80
        red, green, _ = picture.getpixel((picture.width // 8, picture.height // 8))
        assert green > 160 and red < 80

    reviews = variant_url + f"/renders/{job['result']['render_id']}/product-review"
    shot_reviews = {
        shot_id: {"verdict": "pass", "note": "Verified source"} for shot_id in body["product_ad"]["sources"]
    }
    assert client.put(reviews, json={"reviewer": "QA", "shots": shot_reviews}).json()["approved"]
    assert client.get(reviews).json()["current"]
    first_shot = next(iter(shot_reviews))
    shot_reviews[first_shot] = {"verdict": "reject", "note": "Incorrect product color"}
    assert not client.put(reviews, json={"reviewer": "QA", "shots": shot_reviews}).json()["approved"]

    assert client.put(variant_url + "/product-background", json={"asset_id": None}).status_code == 200
    assert not client.get(reviews).json()["current"]
    assert client.put(reviews, json={"reviewer": "QA", "shots": shot_reviews}).status_code == 409
    fallback = _render(client, variant_url)
    fallback_output = store.render_dir(variant_id, fallback["result"]["render_id"]) / "video.mp4"
    frame = extract_frame(fallback_output, tmp_path / "fallback.png", at=0.2)
    with Image.open(frame) as picture:
        _, green, _ = picture.convert("RGB").getpixel((picture.width // 8, picture.height // 8))
        assert green < 90

    manifest = tmp_path / "variants.json"
    manifest.write_text(
        json.dumps({"variants": [{"title": "CLI", "voice": {"provider": "silent"}}]}), encoding="utf-8"
    )
    monkeypatch.setattr("shotwright.cli._store", lambda args: (settings, store))
    assert main(["ad-variants", master.id, str(manifest), "--idempotency-key", "cli"]) == 0
    cli_project = next(project for project in store.list() if project.title == "CLI")
    assert main(["render", cli_project.id, "--offline"]) == 0
    assert list(store.project_dir(cli_project.id).glob("renders/*/video.mp4"))

    asset_id = protected["visual"]["selected"]
    store.asset_path(cli_project, asset_id).unlink()
    failure = client.post(f"{base}/projects/{cli_project.id}/renders", json={"sample": True})
    assert failure.status_code == 202
    failed = client.get(f"{base}/renders/{failure.json()['id']}").json()
    assert failed["state"] == "failed"


def test_batch_replays_concurrently_and_resumes_after_interruption(store, monkeypatch):
    master = store.create(Project(video_type="product_ad", shots=[Shot(text="Original")]))
    request = ad_variants.AdVariants(variants=[{"title": "First"}, {"title": "Second"}])
    original = ad_variants.duplicate_project

    def fail_after_copy(*args, **kwargs):
        project = original(*args, **kwargs)
        if project.title == "Second":
            raise OSError("interrupted after publish")
        return project

    with monkeypatch.context() as patch:
        patch.setattr(ad_variants, "duplicate_project", fail_after_copy)
        with pytest.raises(OSError, match="interrupted after publish"):
            ad_variants.submit(store, master.id, request, "same")

    before = {project.id for project in store.list() if project.id != master.id}
    with ThreadPoolExecutor(max_workers=2) as pool:
        receipts = list(
            pool.map(
                lambda _: ad_variants.submit(ProjectStore(store.root), master.id, request, "same"),
                range(2),
            )
        )
    assert receipts[0] == receipts[1]
    assert {item["id"] for item in receipts[0]["variants"]} == before
    assert len(store.list()) == 3
    with pytest.raises(ad_variants.BatchConflict):
        ad_variants.submit(store, master.id, ad_variants.AdVariants(variants=[{"title": "Other"}]), "same")
