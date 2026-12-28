"""Issue #762: 内部チューニング設定のローカルマウント。

仕様:
1. 実効値はリポジトリ直下の tuning.local.toml（gitignore 対象）とし、
   web と analysis-index の両方へ読み取り専用で同じファイルを
   マウントする。ローカルでだけ変えた値が git pull・build・
   コンテナ再作成をまたいで残り、誤ってコミットされない。
2. ローカルファイルが無い場合は bind mount 先にディレクトリを
   作らず、起動前にエラーで止める（create_host_path: false）。
   黙って既定値で動かすフォールバックはしない。
3. 追跡側の web/app/tuning.toml は既定値の雛形として残り、
   初回セットアップで tuning.local.toml へコピーする手順を
   README と runbook に書く。
"""

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _compose_section(name):
    text = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    lines = text.splitlines()
    section, inside = [], False
    for line in lines:
        if line == f"  {name}:":
            inside = True
            continue
        if inside:
            if line and not line.startswith("    "):
                break
            section.append(line)
    return "\n".join(section)


def test_tuning_local_file_is_mounted_readonly_to_both_services():
    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    # マウント定義は1か所（アンカー）で、両サービスが同じ定義を使う。
    assert "source: ./tuning.local.toml" in compose
    assert "target: /srv/app/tuning.toml" in compose
    assert "read_only: true" in compose
    # ファイルが無いときにディレクトリを作らずエラーで止める。
    assert "create_host_path: false" in compose
    for service in ("web", "analysis-index"):
        section = _compose_section(service)
        assert "*tuning-volume" in section, service
    for service in ("db", "pdf-converter", "page-renderer"):
        assert "*tuning-volume" not in _compose_section(service), service


def test_tuning_local_file_is_gitignored():
    gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "\n/tuning.local.toml\n" in f"\n{gitignore}\n"


def test_setup_docs_describe_copying_the_default():
    for doc in ("README.md", "docs/runbook.md"):
        text = (REPO_ROOT / doc).read_text(encoding="utf-8")
        assert "cp -n web/app/tuning.toml tuning.local.toml" in text, doc
