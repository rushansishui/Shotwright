import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_public_repo.py"


def test_public_index(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True)

    def check():
        return subprocess.run([sys.executable, str(SCRIPT)], cwd=tmp_path, capture_output=True)

    git("init", "-q")
    sample = tmp_path / ".env.example"
    sample.write_text("TOKEN=placeholder")
    git("add", "-f", ".env.example")
    sample.write_text("-----BEGIN " + "PRIVATE KEY-----")
    assert check().returncode == 0

    files = {
        "private/quote.txt": "internal",
        "docs/PRODUCT_PLAN.md": "internal",
        "archive/product_strategy.MD": "internal",
        "archive/Shotwright-Commercial/notes.md": "internal",
        "docs/renamed.md": "# 商业产品规划：真实商品广告的批量交付",
        "README.md": "[plan](docs/PRODUCT_PLAN.md#scope)",
        "shotwright/other.py": "import shotwright_commercial",
        ".env.local": "TOKEN=secret",
        "config.toml": "key",
        "example.txt": "-----BEGIN " + "RSA PRIVATE KEY-----",
        "shotwright/services/demo.py": "from shotwright_pro import demo",
        "shotwright/app.py": "import shotwright_pro",
        "web/package.json": '{"dependencies":{"@shotwright/pro":"*"}}',
        "pyproject.toml": 'dependencies = ["shotwright-pro>=1"]',
    }
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    git("add", "-f", *files)
    result = check()
    assert result.returncode == 1, result.stderr
    for name in files:
        assert name.encode() in result.stdout
    assert b"TOKEN=secret" not in result.stdout
    assert b".env.example" not in result.stdout
