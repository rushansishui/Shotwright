import json

from conftest import make_clip, make_image

from shotwright.media.ffmpeg import run_ffmpeg
from shotwright.providers import registry
from shotwright.providers.base import ProviderSpec, Transcript, WordTiming
from shotwright.services.brief import Material, describe_materials


class MaterialVisionLLM:
    calls: list[tuple[str, int]] = []

    def __init__(self, _settings):
        pass

    vision_model = "material-vision-fake"

    def see(self, prompt, images):
        MaterialVisionLLM.calls.append((prompt, len(images)))
        return json.dumps({"summary": "蓝色杯身放在白色桌面上，背景干净"}, ensure_ascii=False)


registry.register(
    ProviderSpec(kind="llm", id="material-vision-fake", name="Material vision fake", offline=True),
    MaterialVisionLLM,
)


class SecondVisionLLM(MaterialVisionLLM):
    def see(self, prompt, images):
        return json.dumps(
            {
                "summary": "第二模型看到的画面",
                "subjects": ["蓝色杯子"],
                "scene": "白色桌面",
                "on_screen_text": ["CUP"],
                "limitations": ["左侧被文件遮挡"],
            },
            ensure_ascii=False,
        )


registry.register(
    ProviderSpec(kind="llm", id="material-vision-second", name="Second vision fake", offline=True),
    SecondVisionLLM,
)
registry.register(
    ProviderSpec(kind="llm", id="material-vision-cloud", name="Cloud vision fake"),
    MaterialVisionLLM,
)


class MaterialASR:
    calls: list[str | None] = []

    def __init__(self, _settings):
        pass

    def transcribe(self, audio, *, language, progress=None):
        MaterialASR.calls.append(language)
        assert audio.stat().st_size > 0
        return Transcript(
            words=[WordTiming("你好", 0.0, 0.3), WordTiming("世界", 0.3, 0.6)],
            sentences=[(0.0, 0.6)],
            language="zh",
        )


registry.register(
    ProviderSpec(kind="asr", id="material-asr-fake", name="Material ASR fake", offline=True),
    MaterialASR,
)


def _upload(name: str, path) -> tuple[str, tuple[str, bytes, str]]:
    return ("files", (name, path.read_bytes(), "image/png" if name.endswith(".png") else "video/mp4"))


def test_analyze_uploaded_images_and_videos(client, settings, tmp_path):
    settings.defaults["llm"] = "material-vision-fake"
    MaterialVisionLLM.calls.clear()
    image = make_image(tmp_path / "cup.png", size="320x240")
    video = make_clip(tmp_path / "clip.mp4", seconds=1.0, size="320x240")
    response = client.post(
        "/api/v2/materials/analyze",
        files=[_upload(image.name, image), _upload(video.name, video)],
        data={"language": "zh-CN"},
    )
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert [item["ok"] for item in items] == [True, True]
    assert items[0]["summary"] == "蓝色杯身放在白色桌面上，背景干净"
    assert items[1]["summary"] == "蓝色杯身放在白色桌面上，背景干净"
    assert [item["cached"] for item in items] == [False, False]
    assert [count for _prompt, count in MaterialVisionLLM.calls] == [1, 3]
    assert "视频" in MaterialVisionLLM.calls[1][0]
    cached = client.post(
        "/api/v2/materials/analyze",
        files=[_upload(image.name, image), _upload(video.name, video)],
        data={"language": "zh-CN"},
    ).json()["items"]
    assert [item["cached"] for item in cached] == [True, True]
    assert [count for _prompt, count in MaterialVisionLLM.calls] == [1, 3]


def test_material_analysis_uses_dedicated_local_vision_provider(client, settings, tmp_path):
    settings.defaults["llm"] = "material-vision-fake"
    settings.vision_provider = "material-vision-second"
    settings.local_only_analysis = True
    image = make_image(tmp_path / "cup.png", size="320x240")
    response = client.post(
        "/api/v2/materials/analyze",
        files=[_upload(image.name, image)],
        data={"language": "zh-CN"},
    )
    assert response.status_code == 200, response.text
    item = response.json()["items"][0]
    assert item["ok"] is True
    assert item["analysis"]["summary"] == "第二模型看到的画面"
    assert item["analysis"]["subjects"] == ["蓝色杯子"]
    assert item["analysis"]["on_screen_text"] == ["CUP"]
    assert "主体：蓝色杯子" in item["summary"]
    assert "画面文字：CUP" in item["summary"]


def test_local_only_analysis_refuses_cloud_provider(client, settings, tmp_path):
    settings.defaults["llm"] = "material-vision-cloud"
    settings.local_only_analysis = True
    image = make_image(tmp_path / "cup.png", size="320x240")
    response = client.post(
        "/api/v2/materials/analyze",
        files=[_upload(image.name, image)],
        data={"language": "zh-CN"},
    )
    assert response.status_code == 200, response.text
    item = response.json()["items"][0]
    assert item["ok"] is False
    assert "仅本地" in item["error"]


def test_material_analysis_can_transcribe_video_speech(client, settings, tmp_path):
    settings.defaults["llm"] = "material-vision-fake"
    settings.defaults["asr"] = "material-asr-fake"
    settings.material_analysis_transcribe = True
    MaterialASR.calls.clear()
    video = tmp_path / "speech.mp4"
    run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x240:rate=30",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=16000",
            "-t",
            "1",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-c:a",
            "aac",
            "-shortest",
            str(video),
        ]
    )
    response = client.post(
        "/api/v2/materials/analyze",
        files=[_upload(video.name, video)],
        data={"language": "zh-CN"},
    )
    assert response.status_code == 200, response.text
    item = response.json()["items"][0]
    assert item["ok"] is True
    assert item["analysis"]["transcript"] == "你好世界"
    assert "口播转写：你好世界" in item["summary"]
    assert MaterialASR.calls == ["zh-CN"]


def test_material_analysis_is_passed_to_brief_and_persisted_on_upload(client, store, tmp_path):
    described = describe_materials([Material(kind="image", role="product", analysis="蓝色杯身，白色背景")])
    assert "画面分析：蓝色杯身，白色背景" in described[0]
    created = client.post(
        "/api/v2/projects",
        json={
            "mode": "split",
            "script": "第一句足够长，成为一个镜头。第二句也足够长，成为另一个镜头。",
            "voice": {"provider": "silent"},
        },
    ).json()
    image = make_image(tmp_path / "persist-me.png")
    with image.open("rb") as handle:
        uploaded = client.post(
            f"/api/v2/projects/{created['id']}/assets",
            files={"file": (image.name, handle, "image/png")},
            data={"analysis": "用户上传的蓝色杯子"},
        )
    assert uploaded.status_code == 201, uploaded.text
    saved = store.load(created["id"])
    assert saved.assets[uploaded.json()["id"]].meta["analysis"] == "用户上传的蓝色杯子"


def test_prompt_review_confirm_and_invalidate(client):
    created = client.post(
        "/api/v2/projects",
        json={
            "mode": "split",
            "script": "第一句足够长，成为一个镜头。第二句也足够长，成为另一个镜头。",
            "voice": {"provider": "silent"},
        },
    ).json()
    project_id = created["id"]
    first = client.get(f"/api/v2/projects/{project_id}/prompts").json()
    assert first["review"]["confirmed"] is False
    confirmed = client.post(f"/api/v2/projects/{project_id}/prompts/confirm").json()
    assert confirmed["confirmed"] is True
    assert confirmed["reviewed_at"]
    after = client.get(f"/api/v2/projects/{project_id}/prompts").json()
    assert after["review"]["confirmed"] is True
    shot_id = created["shots"][0]["id"]
    changed = client.patch(
        f"/api/v2/projects/{project_id}/shots/{shot_id}",
        json={"visual": {"prompt": "一只蓝色杯子慢慢转动"}},
    )
    assert changed.status_code == 200, changed.text
    stale = client.get(f"/api/v2/projects/{project_id}/prompts").json()
    assert stale["review"]["confirmed"] is False
    assert stale["review"]["reviewed_at"] == confirmed["reviewed_at"]


def test_whole_video_and_scene_sampling(settings, tmp_path, monkeypatch):
    from shotwright.services.material_analysis import _scene_frames, analyze_visual

    settings.defaults["llm"] = "material-vision-fake"
    clip = tmp_path / "cut.mp4"
    run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "color=black:s=160x120:r=10:d=1",
            "-f",
            "lavfi",
            "-i",
            "color=white:s=160x120:r=10:d=1",
            "-filter_complex",
            "concat=n=2:v=1:a=0",
            str(clip),
        ]
    )
    frames = _scene_frames(clip, tmp_path, 20)
    assert len(frames) == 2
    analyze_visual(settings, clip, kind="video")

    def see_video(self, prompt, path):
        assert path == clip
        assert "整段视频" in prompt
        return json.dumps({"summary": "黑色切换到白色"})

    monkeypatch.setattr(MaterialVisionLLM, "see_video", see_video, raising=False)
    settings.whole_short_video = True
    result, cached = analyze_visual(settings, clip, kind="video")
    assert not cached
    assert result.summary == "黑色切换到白色"
    assert analyze_visual(settings, clip, kind="video")[1]
