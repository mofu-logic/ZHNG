"""Playwright によるブラウザテスト（描画の回帰＋E2Eスモーク）の基盤。

通常の pytest スイート（tests/）とは分離しており、既定の収集
（pytest.ini の testpaths = tests）には混ざらない。実行方法は
.agents/skills/run-e2e-tests/SKILL.md を参照。

構成:
- テスト用 DB（stock_test_e2e）にスキーマを適用し、テストごとに
  全表を空にして最小シードを入れ直す（テスト間の独立性）。
- アプリは TestClient ではなく、uvicorn の実サーバとして
  セッション専用に起動し、/healthz で起動完了を待つ。
- テスト中に外部アクセスは発生させない。対象フローは銘柄マスタ
  登録済みのコードだけで完結させ、夜間バッチのスケジューラは
  環境変数 SCHEDULER_DISABLED=1 で止める（開始時刻は01:00 JST
  固定、Issue #637）。
- 失敗時は tests_e2e/artifacts/ にスクリーンショットを残す
  （.gitignore 済み）。
"""

import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import psycopg
import pytest
from psycopg.rows import dict_row
from playwright.sync_api import sync_playwright

REPO_ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS_DIR = Path(__file__).resolve().parent / "artifacts"
TEST_DB_NAME = "stock_test_e2e"


TABLES = [
    "csv_import_presets",
    "investment_trust_daily_records",
    "investment_trusts",
    "saved_asset_state_items",
    "saved_asset_states",
    "asset_items",
    "asset_trend_combinations",
    "saved_expense_state_items",
    "saved_expense_states",
    "expense_items",
    "saved_income_state_items",
    "saved_income_states",
    "income_items",
    "ai_connections",
    "ai_benefit_fetch_items",
    "ai_benefit_fetch_runs",
    "app_logs",
    "benefits",
    "stock_judgments",
    "candidates",
    "dividend_changes",
    "daily_snapshots",
    "fetch_runs",
    "sales",
    "buy_lots",
    "ai_screening_latest_items",
    "ai_screening_latest_run",
    "ai_screening_request_templates",
    "holdings",
    "holding_events",
    "stocks",
    "brokers",
    "settings",
]


# ------------------------------------------------------------ DB 接続先

def _read_db_password():
    """compose の db パスワードを .env から読む（値はログに出さない）。

    worktree には .env が無いので、本体ツリー（git-common-dir の
    親）の .env を見る。
    """
    candidates = [REPO_ROOT / ".env"]
    try:
        common = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "--git-common-dir"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        candidates.append(Path(common).resolve().parent / ".env")
    except Exception:
        pass
    for env_path in candidates:
        if env_path.is_file():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                if line.startswith("DB_PASSWORD="):
                    return line.split("=", 1)[1].strip()
    raise RuntimeError(
        ".env に DB_PASSWORD が見つかりません。"
        " E2E_DATABASE_URL を直接指定してください"
    )


def _db_container_ip():
    """compose の db コンテナの IP を引く（ホストから直接届く）。"""
    cid = subprocess.run(
        [
            "docker", "ps", "-q",
            "--filter", "label=com.docker.compose.project=stock-app",
            "--filter", "label=com.docker.compose.service=db",
        ],
        capture_output=True, text=True,
    ).stdout.split()
    if not cid:
        raise RuntimeError(
            "compose の db コンテナが見つかりません（本体スタックが"
            "起動しているか確認してください）。"
            " E2E_DATABASE_URL を直接指定しても構いません"
        )
    ip = subprocess.run(
        [
            "docker", "inspect", "-f",
            "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
            cid[0],
        ],
        capture_output=True, text=True,
    ).stdout.strip()
    if not ip:
        raise RuntimeError("db コンテナの IP を取得できませんでした")
    return ip


def _resolve_database_url():
    url = os.environ.get("E2E_DATABASE_URL")
    if url:
        return url
    return "postgresql://stock:{}@{}:5432/{}".format(
        _read_db_password(), _db_container_ip(), TEST_DB_NAME
    )


# config.py は import 時に DATABASE_URL を読むため、テスト用 DB を
# 指しておく（アプリ本体をこのプロセスで起動するわけではない）。
os.environ["DATABASE_URL"] = _resolve_database_url()

WEB_DIR = REPO_ROOT / "web"
ALEMBIC_INI = WEB_DIR / "alembic.ini"


def run_alembic_upgrade(db_url):
    """指定した DB へ alembic upgrade head を適用する（Issue #239）。

    単体テスト側（tests/conftest.py の run_alembic_upgrade）と同じ方式。
    Alembic 設定は web/alembic.ini、env.py は DB URL を
    app.config.DATABASE_URL（環境変数 DATABASE_URL）から取る前提で、
    対象 DB の URL を環境変数で渡してサブプロセスで実行する。
    """
    env = dict(os.environ, DATABASE_URL=db_url)
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(ALEMBIC_INI),
         "upgrade", "head"],
        cwd=WEB_DIR, env=env, capture_output=True, text=True,
        timeout=180,
    )
    assert result.returncode == 0, (
        "alembic upgrade head が失敗しました:\n"
        f"{result.stdout}\n{result.stderr}"
    )
    return result


# ------------------------------------------------------------ サーバ

def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def db_url():
    return os.environ["DATABASE_URL"]


def _ensure_analysis_schema(db_url):
    """解析用DBの蓄積テーブル（空）をテスト用DB内に用意する。

    銘柄コードの解決（買い・売り注文の追加など）は解析用DBを
    読むため、未設定だと追加系フローが502で失敗する。実データは
    使わず、空のスキーマだけを同じテスト用DBに作って指す
    （単体テスト側が解析用テーブルを本体テストDBに作る方式と
    同じ）。蓄積が空でも既存銘柄マスタの名前で解決できる。
    """
    if str(WEB_DIR) not in sys.path:
        sys.path.insert(0, str(WEB_DIR))
    from app.edinet_documents import ensure_schema
    from app.jquants_master import ensure_master_schema

    with psycopg.connect(db_url, row_factory=dict_row) as conn:
        ensure_schema(conn)
        ensure_master_schema(conn)
        conn.commit()


@pytest.fixture(scope="session")
def app_server(db_url):
    """アプリを uvicorn の実サーバとして起動する（セッション共有）。"""
    run_alembic_upgrade(db_url)
    _ensure_analysis_schema(db_url)

    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    ARTIFACTS_DIR.mkdir(exist_ok=True)
    log_path = ARTIFACTS_DIR / "server.log"
    env = dict(
        os.environ,
        DATABASE_URL=db_url,
        PYTHONPATH=str(REPO_ROOT / "web"),
        ANALYSIS_DATABASE_URL=db_url,
        SCHEDULER_DISABLED="1",
    )
    with open(log_path, "ab") as log:
        proc = subprocess.Popen(
            [
                sys.executable, "-m", "uvicorn", "app.main:app",
                "--host", "127.0.0.1", "--port", str(port),
            ],
            cwd=str(REPO_ROOT), env=env, stdout=log, stderr=log,
        )
        try:
            deadline = time.time() + 60
            while time.time() < deadline:
                if proc.poll() is not None:
                    tail = log_path.read_bytes()[-2000:].decode(
                        "utf-8", "replace"
                    )
                    raise RuntimeError(
                        f"アプリサーバが起動前に終了しました:\n{tail}"
                    )
                try:
                    with urllib.request.urlopen(
                        base_url + "/healthz", timeout=2
                    ) as res:
                        if res.status == 200:
                            break
                except Exception:
                    time.sleep(0.25)
            else:
                raise RuntimeError("アプリサーバの起動がタイムアウトしました")
            yield base_url
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


# ------------------------------------------------------------ シード

# 既存スイート（tests/conftest.py の seed_settings）と同じ値。
_SEED_SETTINGS = {
    "tax_rate": "0.20315",
    "target_dividend_total": "1200000",
    "target_monthly_income": "79685",
    "target_yield_buy": "0.03",
    "target_yield_now": "0.035",
    "target_yield_portfolio": "0.04",
}


def _seed(conn):
    conn.execute(
        "TRUNCATE " + ", ".join(TABLES) + " RESTART IDENTITY CASCADE"
    )
    # 銘柄マスタ: 4444 は保有なし（追加系テストの対象）。
    conn.execute(
        "INSERT INTO stocks(code, name, market) VALUES"
        " ('1111', 'テスト電気', '東証'),"
        " ('2222', 'サンプル食品', '東証'),"
        " ('3333', 'モデル銀行', '東証'),"
        " ('4444', 'ノート工業', '東証')"
    )
    # 証券会社: 買い・売りフォームで broker が必須（#256）のため、
    # シードに1件入れておく（テスト側はこれを選択する）。
    conn.execute("INSERT INTO brokers(name) VALUES ('テスト証券')")
    conn.execute(
        "INSERT INTO holdings(code, account_type, avg_price, shares)"
        " VALUES"
        " ('1111', '特定', 800, 100),"
        " ('2222', '特定', 1500, 200),"
        " ('3333', 'NISA', 2000, 50)"
    )
    conn.execute(
        "INSERT INTO buy_lots(code, name, avg_price, shares,"
        " status, account_type,"
        " order_start_date, executed_date, executed_shares) VALUES"
        " ('1111', 'テスト電気', 800, 100,"
        "  '約定済', '特定', DATE '2026-01-13', DATE '2026-01-15', 100),"
        " ('2222', 'サンプル食品', 1500, 200,"
        "  '約定済', '特定', DATE '2026-02-18', DATE '2026-02-20', 200),"
        " ('3333', 'モデル銀行', 2000, 50,"
        "  '約定済', 'NISA', DATE '2026-03-08', DATE '2026-03-10', 50)"
    )
    conn.execute(
        "INSERT INTO daily_snapshots(code, snap_date, close_price,"
        " dividend_forecast) VALUES"
        " ('1111', CURRENT_DATE, 1000, 40),"
        " ('2222', CURRENT_DATE, 1600, 30),"
        " ('3333', CURRENT_DATE, 2100, NULL)"
    )
    conn.execute(
        "INSERT INTO benefits(code, benefit_status, benefit_value) VALUES"
        " ('1111', 'あり', 5000),"
        " ('2222', '未設定', 0)"
    )
    for key, value in _SEED_SETTINGS.items():
        conn.execute(
            "INSERT INTO settings(key, value) VALUES (%s, %s)",
            (key, value),
        )
    conn.commit()


@pytest.fixture()
def seeded(db_url, app_server):
    """テストごとに全表を空にして最小シードを入れ直す。"""
    with psycopg.connect(db_url) as conn:
        _seed(conn)


# ------------------------------------------------------------ ブラウザ

@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        yield browser
        browser.close()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    rep = yield
    setattr(item, "rep_" + rep.when, rep)
    return rep


@pytest.fixture()
def page(browser, seeded, request):
    context = browser.new_context(
        viewport={"width": 1280, "height": 800}, locale="ja-JP"
    )
    page = context.new_page()
    page.set_default_timeout(15000)
    yield page
    rep = getattr(request.node, "rep_call", None)
    if rep is not None and rep.failed:
        ARTIFACTS_DIR.mkdir(exist_ok=True)
        name = request.node.nodeid.replace("/", "_").replace("::", "__")
        try:
            page.screenshot(
                path=str(ARTIFACTS_DIR / f"{name}.png"), full_page=True
            )
        except Exception:
            pass
    context.close()

