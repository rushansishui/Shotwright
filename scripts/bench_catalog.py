"""Run with python -m scripts.bench_catalog in an isolated temporary directory."""

import json
import math
import platform
import sqlite3
import statistics
import tempfile
import time
from pathlib import Path

from shotwright.core.models import Project
from shotwright.core.store import ProjectStore
from shotwright.db.catalog import Catalog


def bench(size):
    with tempfile.TemporaryDirectory() as temp:
        store = ProjectStore(Path(temp) / "projects")
        total = 0
        for i in range(size):
            p = Project(id=f"item{i:06}", title=f"Project {i}", updated_at=100000 + i)
            folder = store.root / p.id
            folder.mkdir()
            data = p.model_dump_json().encode()
            (folder / "project.json").write_bytes(data)
            total += len(data)
            for j in range(i % 3):
                out = folder / "renders" / f"run{j}"
                out.mkdir(parents=True)
                meta = json.dumps(dict(render_id=out.name, duration=2, revision=p.revision)).encode()
                (out / "render.json").write_bytes(meta)
                (out / "video.mp4").write_bytes(b"fixture")
                total += len(meta) + 7
        catalog = Catalog(store, "on")
        start = time.perf_counter()
        catalog._sync()
        build = time.perf_counter() - start

        def page():
            return catalog.page("create", "", None, 20)

        first = page()
        restarted = Catalog(store, "on")
        start = time.perf_counter()
        restarted.start()
        try:
            assert restarted.page("create", "", None, 20) == first
            restart_ms = (time.perf_counter() - start) * 1000
        finally:
            restarted.close()
        assert first[0] == size and len(first[1]) == 21
        for _ in range(4):
            page()
        times = []
        for _ in range(50):
            start = time.perf_counter()
            assert page() == first
            times.append((time.perf_counter() - start) * 1000)
        start = time.perf_counter()
        assert catalog._files("create", "", None, 20) == first
        print(
            json.dumps(
                dict(
                    projects=size,
                    bytes=total,
                    build_s=round(build, 2),
                    restart_first_ms=round(restart_ms, 2),
                    files_once_ms=round((time.perf_counter() - start) * 1000, 2),
                    p50_ms=round(statistics.median(times), 2),
                    p95_ms=round(sorted(times)[math.ceil(0.95 * len(times)) - 1], 2),
                )
            ),
            flush=True,
        )


if __name__ == "__main__":
    print(platform.platform(), platform.processor(), sqlite3.sqlite_version, flush=True)
    for count in (100, 1000, 10000):
        bench(count)
