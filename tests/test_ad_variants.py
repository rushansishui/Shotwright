import json

import pytest

from shotwright.cli import main
from shotwright.core.models import PendingTask, Project, Shot, ShotVisual, VoiceSettings
from shotwright.services import ad_variants, duplicate


def test_product_ad_batch_renders_and_reuses_unchanged_shot(client):
    api = "/api/v2/projects"
    master = client.post(f"{api}/sample").json()
    url = f"{api}/{master['id']}"
    english = {
        "title": "Cold brew on the go",
        "language": "en-US",
        "headline": "Cold brew",
        "shots": {
            shot["id"]: {"text": "Smooth cold brew for busy mornings.", "title": "Cold brew"}
            for shot in master["shots"]
        },
        "overlays": {overlay["id"]: "Shop cold brew" for overlay in master["overlays"]},
        "voice": {"provider": "silent"},
        "budget": 0,
    }
    first = master["shots"][0]["id"]
    response = client.post(
        url + "/ad-variants",
        json={"variants": [{"title": "通勤版", "shots": {first: {"text": "通勤随手带。"}}}, english]},
    )
    assert response.status_code == 201, response.text
    variants = response.json()["variants"]
    assert [variant["language"] for variant in variants] == ["zh-CN", "en-US"]
    for variant in variants:
        variant_url = f"{api}/{variant['id']}"
        project = client.get(variant_url).json()
        assert project["assets"] == master["assets"]
        assert [shot["visual"]["selected"] for shot in project["shots"]] == [
            shot["visual"]["selected"] for shot in master["shots"]
        ]
        job = _render(client, variant_url)
        out = f"{variant_url}/renders/{job['result']['render_id']}"
        assert client.get(out + "/video.mp4").headers["content-type"] == "video/mp4"
        expected = "通勤随手带" if variant["language"] == "zh-CN" else "Smooth cold brew"
        assert expected in client.get(out + "/subtitles.srt").text
        assert client.get(variant_url + "/spend").json()["total"] == 0

    zh_url = f"{api}/{variants[0]['id']}"
    assert client.patch(zh_url + f"/shots/{first}", json={"text": "现在下单。"}).status_code == 200
    rerender = _render(client, zh_url)
    stages = rerender["result"]["stages"]
    voice_stages = [stage for stage in stages if stage["kind"] == "voice"]
    assert len(voice_stages) == 5
    assert sum(stage["reused"] for stage in voice_stages) == 4
    assert client.get(url).json()["shots"] == master["shots"]


def _render(client, url):
    submit = client.post(url + "/renders", json={"quality": "draft", "sample": True})
    assert submit.status_code == 202, submit.text
    job = client.get(f"/api/v2/renders/{submit.json()['id']}").json()
    assert job["state"] == "done", job
    return job


def test_invalid_batch_creates_no_projects_and_cli_clears_pending(client, store, tmp_path, monkeypatch):
    master = store.create(
        Project(
            title="Master",
            video_type="product_ad",
            voice=VoiceSettings(provider="silent"),
            cost_credits=5,
            shots=[
                Shot(text="原文", visual=ShotVisual(pending=PendingTask(provider="seedance", task_id="task")))
            ],
        )
    )
    url = f"/api/v2/projects/{master.id}/ad-variants"
    for invalid in (
        {"title": "bad", "shots": {"missing": {"text": "copy"}}},
        {"title": "bad", "language": "en-US"},
        {"title": "bad", "language": "unknown"},
    ):
        response = client.post(url, json={"variants": [{"title": "valid"}, invalid]})
        assert response.status_code == 422
        assert len(store.list()) == 1
    manifest = tmp_path / "variants.json"
    manifest.write_text(json.dumps({"variants": [{"title": "Variant", "budget": 3}]}), encoding="utf-8")
    monkeypatch.setattr("shotwright.cli._store", lambda args: (None, store))
    assert main(["ad-variants", master.id, str(manifest)]) == 0
    variant = next(project for project in store.list() if project.id != master.id)
    assert variant.cost_credits == 0 and variant.budget == 3
    assert variant.shots[0].visual.pending is None
    assert store.load(master.id).shots[0].visual.pending.task_id == "task"


def test_copy_failure_rolls_back_published_variant_and_partial_files(store, monkeypatch):
    master = store.create(Project(video_type="product_ad", shots=[Shot(text="Copy")]))
    request = ad_variants.AdVariants(variants=[{"title": "First"}, {"title": "Second"}])
    original_entries = set(store.root.iterdir())
    copy_files = duplicate._copy_project_files

    def fail_on_second(store, project, copy):
        if copy.title == "Second":
            (store.project_dir(copy.id) / "partial").touch()
            raise OSError("copy interrupted")
        copy_files(store, project, copy)

    monkeypatch.setattr(duplicate, "_copy_project_files", fail_on_second)
    with pytest.raises(OSError, match="copy interrupted"):
        ad_variants.create_variants(store, master.id, request)
    assert set(store.root.iterdir()) == original_entries
    assert store.load(master.id) == master
