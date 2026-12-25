"""Check the Git index, including forced additions, without printing file contents."""

import os
import subprocess
from pathlib import PurePosixPath

INTERNAL_DOCS = {
    "product_plan.md",
    "product_strategy.md",
    "commercialization.md",
    "competitive_analysis.md",
    "gap_analysis.md",
    "code_baseline.md",
}


def git(*args: str, allow_empty: bool = False) -> list[str]:
    result = subprocess.run(["git", *args], stdout=subprocess.PIPE)
    if result.returncode == 1 and allow_empty:
        return []
    result.check_returncode()
    return [os.fsdecode(item) for item in result.stdout.split(b"\0") if item]


def restricted(path: str) -> bool:
    p = PurePosixPath(path.lower())
    name = p.name
    return (
        p.parts[0] in {"private", "customer-data", "shotwright_pro", "storage"}
        or "shotwright-commercial" in p.parts
        or name in INTERNAL_DOCS
        or name in {"config.toml", ".env"}
        or name.startswith("config.toml.")
        or (name.startswith(".env.") and name not in {".env.example", ".env.sample"})
        or p.suffix in {".pem", ".key", ".pfx", ".p12"}
    )


def main() -> int:
    issues = {path: "private path" for path in git("ls-files", "-z") if restricted(path)}
    patterns = [
        (
            r"商业产品规划：真实商品广告|深圳客户区域分层|开源后，客户为什么持续付费|"
            r"商业验证与开源边界|Shotwright OPC 产品战略|^# (商业化与试点|商业化差距矩阵)|"
            r"\([^)]*(PRODUCT_PLAN|PRODUCT_STRATEGY|COMMERCIALIZATION|COMPETITIVE_ANALYSIS|"
            r"GAP_ANALYSIS|CODE_BASELINE)\.md([#)]|$)",
            "internal document or link",
            ["*.md", "*.mdx", "*.txt", "*.rst"],
        ),
        (r"-----BEGIN ([A-Z0-9 ]+ )?PRIVATE KEY-----", "private key", ["."]),
        (
            r"(^|[^[:alnum:]_])(@shotwright/|shotwright[-_.])(pro|commercial)([^[:alnum:]_]|$)",
            "private dependency",
            ["pyproject.toml", "web/package*.json", "shotwright/*.py", "web/src"],
        ),
    ]
    for pattern, reason, paths in patterns:
        for path in git("grep", "--cached", "-IlziE", "-e", pattern, "--", *paths, allow_empty=True):
            issues[path] = reason
    for path, reason in sorted(issues.items()):
        print(f"{reason}: {path!r}")
    return int(bool(issues))


if __name__ == "__main__":
    raise SystemExit(main())
