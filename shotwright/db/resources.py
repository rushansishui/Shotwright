"""Project-derived media locations and non-additive historic cost totals."""

import json
from decimal import Decimal

from shotwright.core.store import read_json, sha256_file


def micros(value):
    return int((Decimal(str(value)) * 1_000_000).to_integral_value())


def collect(store, project):
    files = []
    for key, asset in project.assets.items():
        path = store.asset_path(project, key)
        try:
            stat = path.stat() if path.is_file() else None
        except OSError:
            stat = None
        digest = asset.sha256.lower()
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            digest = sha256_file(path) if stat else f"missing:{project.id}:{key}"
        files.append((key, asset, path.relative_to(store.root).as_posix(), digest, stat))
    results = []
    totals = {"CNY": micros(project.cost_credits)}
    renders = store.project_dir(project.id) / "renders"
    if renders.is_dir() and renders.resolve() == renders:
        for folder in renders.iterdir():
            if not folder.is_dir() or folder.resolve() != folder:
                continue
            data = read_json(folder / "render.json") or {}
            if data.get("render_id"):
                results.append(
                    (
                        project.id,
                        folder.name,
                        data.get("revision"),
                        data.get("duration"),
                        folder.stat().st_mtime,
                        (folder / "video.mp4").is_file(),
                    )
                )
            receipt = read_json(folder / "cost.json") or {}
            if receipt.get("project_id", project.id) != project.id:
                continue
            currency = receipt.get("currency", "CNY")
            amount = receipt.get("total")
            if isinstance(currency, str) and isinstance(amount, (int, float)) and 0 <= amount < 1e12:
                totals[currency] = max(totals.get(currency, 0), micros(amount))
    body = "\n".join(
        [
            project.title,
            project.subject,
            project.idea,
            *project.script,
            *(x for shot in project.shots for x in (shot.text, shot.visual.prompt, shot.visual.image_prompt)),
        ]
    )
    return files, results, totals, body.casefold()


def sync(db, pid, details, created):
    files, results, totals, body = details
    db.execute("DELETE FROM project_search WHERE project_id=?", (pid,))
    db.execute("INSERT INTO project_search VALUES (?,?)", (pid, body))
    db.execute("DELETE FROM project_assets WHERE project_id=?", (pid,))
    for key, asset, path, digest, stat in files:
        db.execute(
            """INSERT INTO asset_contents VALUES(?,?,?,?,?,?)
            ON CONFLICT(sha256) DO UPDATE SET bytes=coalesce(excluded.bytes,asset_contents.bytes)""",
            (digest, asset.kind, asset.width, asset.height, asset.duration, stat.st_size if stat else None),
        )
        db.execute(
            """INSERT INTO asset_files VALUES(?,?,?,?) ON CONFLICT(path) DO UPDATE SET
            sha256=excluded.sha256,present=excluded.present,mtime_ns=excluded.mtime_ns""",
            (path, digest, bool(stat), stat.st_mtime_ns if stat else None),
        )
        db.execute(
            "INSERT INTO project_assets VALUES(?,?,?,?,?)",
            (pid, key, path, asset.source, json.dumps(asset.meta, ensure_ascii=False)),
        )
    db.execute("UPDATE renders SET available=0 WHERE project_id=?", (pid,))
    db.executemany("INSERT OR REPLACE INTO renders VALUES(?,?,?,?,?,?)", results)
    for currency, total in totals.items():
        # Receipts are cumulative snapshots. Only preserve the balance predating itemized entries.
        tracked = db.execute(
            """SELECT coalesce(sum(estimate),0) FROM cost_records
            WHERE project_id=? AND currency=? AND category!='legacy'""",
            (pid, currency),
        ).fetchone()[0]
        amount = max(0, total - tracked)
        if (
            amount
            or db.execute(
                "SELECT 1 FROM cost_records WHERE event_key=?", (f"legacy:{pid}:{currency}",)
            ).fetchone()
        ):
            db.execute(
                """INSERT INTO cost_records(event_key,project_id,category,currency,estimate,created)
                VALUES(?,?,'legacy',?,?,?) ON CONFLICT(event_key) DO UPDATE SET estimate=excluded.estimate""",
                (f"legacy:{pid}:{currency}", pid, currency, amount, created),
            )


def cleanup(db):
    db.execute("DELETE FROM project_search WHERE project_id NOT IN (SELECT project_id FROM project_index)")
    db.execute(
        "DELETE FROM asset_files WHERE NOT EXISTS(SELECT 1 FROM project_assets a WHERE a.path=asset_files.path)"
    )
    db.execute(
        "DELETE FROM asset_contents WHERE NOT EXISTS(SELECT 1 FROM asset_files f WHERE f.sha256=asset_contents.sha256)"
    )


def record_charge(db, key, pid, provider, model, kind, amount, created, currency="CNY"):
    db.execute(
        """INSERT OR IGNORE INTO cost_records
        (event_key,project_id,provider,model,category,currency,estimate,created)
        VALUES(?,?,?,?,?,?,?,?)""",
        (key, pid, provider, model, kind, currency, micros(amount), created),
    )


def reconcile(db, key, confirmed, refund):
    if refund < 0 or confirmed < refund:
        raise ValueError("退款金额超出确认费用")
    return db.execute(
        "UPDATE cost_records SET confirmed=?,refund=? WHERE event_key=?", (confirmed, refund, key)
    ).rowcount


def rows(db, sql, params=()):
    cursor = db.execute(sql, params)
    keys = [d[0] for d in cursor.description]
    return [dict(zip(keys, row, strict=True)) for row in cursor]


def media(db, q, kind, status, limit, offset):
    db.create_function("fold", 1, str.casefold)
    return rows(
        db,
        """WITH refs AS (
        SELECT a.project_id,a.asset_id,a.path,a.source,a.metadata,i.title,f.present,c.*,
        (SELECT count(*) FROM asset_files other WHERE other.sha256=c.sha256 AND other.present=1) AS copies
        FROM project_assets a JOIN asset_files f ON f.path=a.path
        JOIN asset_contents c ON c.sha256=f.sha256 JOIN project_index i ON i.project_id=a.project_id)
        SELECT * FROM refs WHERE instr(fold(title||' '||path||' '||source||' '||asset_id||' '||metadata),?)>0
        AND (?='' OR kind=?) AND (?='' OR (?='missing' AND present=0) OR (?='duplicates' AND copies>1))
        ORDER BY title,path,asset_id LIMIT ? OFFSET ?""",
        (q.casefold(), kind, kind, status, status, status, limit, offset),
    )


def financials(db, pid):
    where = " WHERE (?='' OR project_id=?)"
    args = (pid, pid)
    base = """SELECT currency,sum(coalesce(confirmed,estimate)-refund) AS net_micros,
        sum(CASE WHEN confirmed IS NULL THEN estimate ELSE 0 END) AS estimated_micros,
        sum(refund) AS refunds_micros"""

    def group(fields):
        return rows(
            db,
            base
            + ","
            + fields
            + " FROM cost_records"
            + where
            + " GROUP BY currency,"
            + fields
            + " ORDER BY net_micros DESC",
            args,
        )

    return {
        "totals": rows(db, base + " FROM cost_records" + where + " GROUP BY currency", args),
        "models": group("provider,model,category"),
        "projects": group("project_id"),
        "monthly": rows(
            db,
            """SELECT strftime('%Y-%m',created,'unixepoch','localtime') AS day,currency,
            sum(coalesce(confirmed,estimate)-refund) AS net_micros FROM cost_records"""
            + where
            + " AND category!='legacy' GROUP BY day,currency ORDER BY day DESC",
            args,
        ),
        "daily": rows(
            db,
            """SELECT date(created,'unixepoch','localtime') AS day,currency,
            sum(coalesce(confirmed,estimate)-refund) AS net_micros FROM cost_records"""
            + where
            + " AND category!='legacy' GROUP BY day,currency ORDER BY day DESC",
            args,
        ),
        "calls": rows(
            db,
            """SELECT provider,model,kind,state,count(*) AS calls,
            round(avg((finished-started)*1000)) AS latency_ms,sum(images) AS images,sum(seconds) AS seconds,
            sum(input_tokens) AS input_tokens,sum(output_tokens) AS output_tokens FROM model_calls"""
            + where
            + " GROUP BY provider,model,kind,state",
            args,
        ),
        "entries": rows(db, "SELECT * FROM cost_records" + where + " ORDER BY created DESC LIMIT 200", args),
    }
