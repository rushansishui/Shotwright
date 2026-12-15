"""Render two edited ads from the built-in, fictional product master."""

import argparse
import json
import time
from pathlib import Path

import httpx

ENGLISH = [
    ("Smooth cold brew for busy mornings.", "Morning cold brew"),
    ("Slow steeped, with a smooth finish.", "Slow steeped"),
    ("Pour over ice or add a splash of milk.", "Make it yours"),
    ("Take a bottle along for the commute.", "Grab and go"),
    ("Try Isle Cold Brew today.", "Shop now"),
]


def request(client, method, path, **kwargs):
    response = client.request(method, path, **kwargs)
    response.raise_for_status()
    return response


def run(client, output, voice):
    master = request(client, "POST", "projects/sample").json()
    voice = {"provider": voice}
    manifest = {
        "variants": [
            {
                "title": "晨屿冷萃｜通勤版",
                "shots": {master["shots"][0]["id"]: {"text": "通勤路上，来一瓶顺滑冷萃。"}},
                "voice": voice,
                "budget": 0,
            },
            {
                "title": "Isle Cold Brew | On the Go",
                "language": "en-US",
                "headline": "Isle Cold Brew",
                "shots": {
                    shot["id"]: {"text": text, "title": title}
                    for shot, (text, title) in zip(master["shots"], ENGLISH, strict=True)
                },
                "overlays": {
                    master["overlays"][0]["id"]: "2nd bottle 50% off",
                    master["overlays"][1]["id"]: "Shop now",
                },
                "voice": voice,
                "budget": 0,
            },
        ],
    }
    (output / "variants.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    variants = request(client, "POST", f"projects/{master['id']}/ad-variants", json=manifest).json()[
        "variants"
    ]
    print(f"Master: {master['id']}")
    for variant in variants:
        project = f"projects/{variant['id']}"
        job = request(
            client,
            "POST",
            f"{project}/renders",
            headers={"Idempotency-Key": "opc-demo-draft-v1"},
            json={"sample": True, "quality": "draft", "confirm_charge": False},
        ).json()
        for _ in range(120):
            job = request(client, "GET", f"renders/{job['id']}").json()
            if job["state"] not in {"queued", "running"}:
                break
            time.sleep(2)
        if job["state"] != "done":
            raise RuntimeError(
                f"Render {job['id']} ({job['state']}): {job.get('error') or job.get('message')}"
            )
        render = f"{project}/renders/{job['result']['render_id']}"
        target = output / variant["language"]
        target.mkdir()
        for name in ("video.mp4", "subtitles.srt"):
            (target / name).write_bytes(request(client, "GET", f"{render}/{name}").content)
        (target / "spend.json").write_bytes(request(client, "GET", f"{project}/spend").content)
        print(f"{variant['language']}: {variant['id']} -> {target}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--output", required=True, type=Path, help="New output directory")
    parser.add_argument("--voice", choices=["silent", "edge"], default="silent")
    args = parser.parse_args()
    args.output.mkdir(parents=True)
    with httpx.Client(base_url=f"{args.base_url.rstrip('/')}/api/v2/", timeout=120) as client:
        run(client, args.output, args.voice)


if __name__ == "__main__":
    main()
