from shotwright.providers.base import MusicCandidate, ProviderError


def _project(client):
    return client.post(
        "/api/v2/projects",
        json={
            "mode": "split",
            "script": "第一句足够长，成为一个镜头。第二句也足够长，成为另一个镜头。",
            "voice": {"provider": "silent"},
        },
    ).json()


def test_post_production_suggestions_only_recommend(client, store, monkeypatch):
    from shotwright.api.routes import postproduction

    created = _project(client)
    before = store.load(created["id"])
    monkeypatch.setattr(postproduction.registry, "create", lambda *args, **kwargs: object())
    monkeypatch.setattr(
        postproduction.titles,
        "suggest_titles",
        lambda _llm, _project: (["标题一", "标题二"], "片头副标题", {1: "镜头一"}),
    )
    candidate = MusicCandidate(
        provider="fake-music",
        remote_id="track-1",
        url="https://example.test/track.mp3",
        title="Calm Track",
        duration=30.0,
        author="Tester",
        preview_url="https://example.test/preview.mp3",
    )
    monkeypatch.setattr(
        postproduction.music,
        "search_bgm_candidates",
        lambda _settings, _project, query=None: ([candidate], "calm music"),
    )
    response = client.post(f"/api/v2/projects/{created['id']}/post-production/suggest")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["errors"] == {}
    assert body["titles"] == {"headlines": ["标题一", "标题二"], "intro_subtitle": "片头副标题"}
    assert body["bgm"]["query"] == "calm music"
    assert body["bgm"]["candidates"][0]["remote_id"] == "track-1"

    saved = store.load(created["id"])
    assert saved == before
    assert saved.titles.headline.enabled is False
    assert saved.titles.headline.text == ""
    assert saved.titles.intro.subtitle == ""
    assert all(not shot.title for shot in saved.shots)
    assert saved.bgm.asset_id is None


def test_post_production_isolates_title_failure(client, monkeypatch):
    from shotwright.api.routes import postproduction

    created = _project(client)
    monkeypatch.setattr(postproduction.registry, "create", lambda *args, **kwargs: object())

    def fail_titles(*args, **kwargs):
        raise ProviderError("no text model")

    candidate = MusicCandidate(
        provider="fake-music",
        remote_id="track-1",
        url="https://example.test/track.mp3",
        title="Calm Track",
        duration=30.0,
    )
    monkeypatch.setattr(postproduction.titles, "suggest_titles", fail_titles)
    monkeypatch.setattr(
        postproduction.music,
        "search_bgm_candidates",
        lambda _settings, _project, query=None: ([candidate], "calm music"),
    )
    response = client.post(f"/api/v2/projects/{created['id']}/post-production/suggest")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["titles"] is None
    assert body["errors"]["titles"] == "no text model"
    assert body["bgm"]["candidates"][0]["remote_id"] == "track-1"
