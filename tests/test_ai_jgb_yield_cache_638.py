"""Issue #638: 国債金利情報（10年利回り）のファイル保存キャッシュ。

仕様（Issue #638）:

1. 取得した利回り（基準日・利回り・取得元URL・全期間CSVへの
   フォールバック有無）と取得日時をJSONファイルに保存する。
2. 次の営業日9時30分（JST）まではファイルの値を参照し、取得に
   行かない。取得が営業日9時30分より前なら、その日の9時30分が
   期限（公表で値が変わるため）。期限ちょうどは期限切れとする。
3. 再起動後の相談でもファイルを参照する（メモリ保持にしない）。
   置き場は既存の永続化の作法（ホスト側フォルダのバインド
   マウント）に合わせ、コンテナ再作成で消えないこと。
4. 期限を過ぎたら取り直してファイルを更新する。
5. 取得失敗時はファイルの値があればそれを使い（期限切れでも。
   基準日は従来どおり明示される）、無ければ現行どおり例外で
   不足明示する。
6. キャッシュファイルが壊れている・読めない場合は無いものとして
   取得し直す。キャッシュの読み書き失敗で相談を失敗にしない。
7. 営業日の判定は平日（月〜金、年末年始の固定休業12/31〜1/3を
   除く）。平日の祝日は期限が実際の公表より早く切れるだけで、
   取り直しても同じ値が返る。

本ファイルが固定する命名・配置の契約（実装担当への引き渡し）:
    - 実体は既存モジュール ``web/app/core/ai_jgb_yield.py``。
      ``fetch_latest_jgb_10y_yield(now=None)`` とし、``now`` は
      テスト用の時刻注入（tz付きdatetime）。省略時は現在時刻
      （JST）。返却dictの形は従来どおり（reference_date・
      yield_percent・source_url・fallback）。
    - キャッシュファイルのパスは環境変数 ``JGB_YIELD_CACHE_PATH``
      で差し替えられ、既定は ``/srv/cache/jgb-10y-yield.json``。
      docker-compose.yml でホスト側 ``./cache`` を ``/srv/cache``
      へバインドマウントし、``cache/`` は .gitignore する。
    - HTTP取得の差し替え境界は従来どおり
      ``app.core.ai_jgb_yield.httpx``。

実ネットワーク・実時刻には依存しない。
"""

import json
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.timezones import JST

CURRENT_URL = (
    "https://www.mof.go.jp/jgbs/reference/interest_rate/jgbcm.csv")
ALL_URL = (
    "https://www.mof.go.jp/jgbs/reference/interest_rate/"
    "data/jgbcm_all.csv")
REPO_ROOT = Path(__file__).resolve().parent.parent

HEADER = [
    "基準日", "1年", "2年", "3年", "4年", "5年", "6年", "7年",
    "8年", "9年", "10年", "15年", "20年", "25年", "30年", "40年",
]


def _csv_bytes(wareki_date, yield_10y):
    cells = []
    for name in HEADER:
        if name == "基準日":
            cells.append(wareki_date)
        elif name == "10年":
            cells.append(str(yield_10y))
        else:
            cells.append("1.000")
    lines = ["国債金利情報," * 1 + "," * (len(HEADER) - 2) + ",(単位 : %)",
             ",".join(HEADER), ",".join(cells)]
    return ("\r\n".join(lines) + "\r\n").encode("shift_jis")


CURRENT_CSV = _csv_bytes("R8.12.21", "2.681")   # 基準日 2026-12-21
EMPTY_CSV = ("\r\n".join(
    ["題名" + "," * (len(HEADER) - 1), ",".join(HEADER)]) + "\r\n"
).encode("shift_jis")
ALL_CSV = _csv_bytes("R8.11.30", "2.710")


def _at(year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=JST)


class _FakeResponse:
    def __init__(self, status_code=200, content=b""):
        self.status_code = status_code
        self.content = content


class _FakeHttp:
    def __init__(self):
        self.responses = {CURRENT_URL: _FakeResponse(content=CURRENT_CSV),
                          ALL_URL: _FakeResponse(content=ALL_CSV)}
        self.requested_urls = []

    def namespace(self):
        fake = self

        class _FakeClient:
            def __init__(self, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def get(self, url, headers=None, **kwargs):
                fake.requested_urls.append(str(url))
                outcome = fake.responses[str(url)]
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome

        return SimpleNamespace(
            Client=_FakeClient,
            HTTPError=httpx.HTTPError,
            RequestError=httpx.RequestError,
            TimeoutException=httpx.TimeoutException,
            ConnectError=httpx.ConnectError,
        )


@pytest.fixture()
def cache_env(tmp_path, monkeypatch):
    import app.core.ai_jgb_yield as jgb

    http = _FakeHttp()
    monkeypatch.setattr(jgb, "httpx", http.namespace())
    cache_path = tmp_path / "cache" / "jgb-10y-yield.json"
    monkeypatch.setenv("JGB_YIELD_CACHE_PATH", str(cache_path))
    return SimpleNamespace(jgb=jgb, http=http, cache_path=cache_path)


def _write_cache(cache_path, fetched_at, yield_percent=1.111,
                 reference_date="2026-12-18", source_url=CURRENT_URL,
                 fallback=False):
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps({
        "reference_date": reference_date,
        "yield_percent": yield_percent,
        "source_url": source_url,
        "fallback": fallback,
        "fetched_at": fetched_at.isoformat(),
    }), encoding="utf-8")


# 2026-12-21 は月曜、22 は火曜、18 は金曜。
MON_0800 = _at(2026, 12, 21, 8)
MON_1000 = _at(2026, 12, 21, 10)
TUE_0929 = _at(2026, 12, 22, 9, 29)
TUE_0930 = _at(2026, 12, 22, 9, 30)


def test_first_fetch_writes_cache_file(cache_env):
    result = cache_env.jgb.fetch_latest_jgb_10y_yield(now=MON_1000)
    assert result["reference_date"] == date(2026, 12, 21)
    assert result["yield_percent"] == pytest.approx(2.681)
    assert cache_env.http.requested_urls == [CURRENT_URL]
    saved = json.loads(cache_env.cache_path.read_text(encoding="utf-8"))
    assert saved["reference_date"] == "2026-12-21"
    assert saved["yield_percent"] == pytest.approx(2.681)
    assert saved["source_url"] == CURRENT_URL
    assert saved["fallback"] is False
    assert datetime.fromisoformat(saved["fetched_at"]) == MON_1000


def test_fresh_cache_is_used_without_fetch(cache_env):
    # 再起動後の相談でもファイルを参照する: ファイルだけがある
    # 状態（メモリに何も無い）から、取得に行かず値を返す。
    _write_cache(cache_env.cache_path, MON_1000)
    result = cache_env.jgb.fetch_latest_jgb_10y_yield(now=TUE_0929)
    assert result["yield_percent"] == pytest.approx(1.111)
    assert result["reference_date"] == date(2026, 12, 18)
    assert result["source_url"] == CURRENT_URL
    assert result["fallback"] is False
    assert cache_env.http.requested_urls == []


def test_expired_cache_is_refetched_and_updated(cache_env):
    _write_cache(cache_env.cache_path, MON_1000)
    result = cache_env.jgb.fetch_latest_jgb_10y_yield(now=TUE_0930)
    assert result["yield_percent"] == pytest.approx(2.681)
    assert cache_env.http.requested_urls == [CURRENT_URL]
    saved = json.loads(cache_env.cache_path.read_text(encoding="utf-8"))
    assert saved["yield_percent"] == pytest.approx(2.681)
    assert datetime.fromisoformat(saved["fetched_at"]) == TUE_0930


@pytest.mark.parametrize("fetched_at,now,fresh", [
    # 営業日9時30分前の取得は、その日の9時30分が期限
    (MON_0800, _at(2026, 12, 21, 9, 29), True),
    (MON_0800, _at(2026, 12, 21, 9, 30), False),
    # 金曜10時の取得は月曜9時30分まで有効（週末は公表なし）
    (_at(2026, 12, 18, 10), _at(2026, 12, 21, 9, 29), True),
    (_at(2026, 12, 18, 10), _at(2026, 12, 21, 9, 30), False),
    # 土曜の取得も月曜9時30分まで有効
    (_at(2026, 12, 19, 12), _at(2026, 12, 21, 9, 29), True),
    # 年末年始の固定休業（12/31〜1/3）をまたぐ:
    # 2026-12-30（水）10時の取得は 2027-01-04（月）9時30分まで
    (_at(2026, 12, 30, 10), _at(2027, 1, 4, 9, 29), True),
    (_at(2026, 12, 30, 10), _at(2027, 1, 4, 9, 30), False),
])
def test_cache_expiry_is_next_business_day_0930(
        cache_env, fetched_at, now, fresh):
    _write_cache(cache_env.cache_path, fetched_at)
    result = cache_env.jgb.fetch_latest_jgb_10y_yield(now=now)
    if fresh:
        assert result["yield_percent"] == pytest.approx(1.111)
        assert cache_env.http.requested_urls == []
    else:
        assert result["yield_percent"] == pytest.approx(2.681)
        assert cache_env.http.requested_urls == [CURRENT_URL]


def test_fetch_failure_uses_stale_cache(cache_env):
    _write_cache(cache_env.cache_path, MON_1000)
    cache_env.http.responses[CURRENT_URL] = _FakeResponse(status_code=503)
    result = cache_env.jgb.fetch_latest_jgb_10y_yield(now=TUE_0930)
    assert result["yield_percent"] == pytest.approx(1.111)
    assert result["reference_date"] == date(2026, 12, 18)


def test_fetch_failure_without_cache_raises(cache_env):
    cache_env.http.responses[CURRENT_URL] = _FakeResponse(status_code=503)
    with pytest.raises(RuntimeError):
        cache_env.jgb.fetch_latest_jgb_10y_yield(now=MON_1000)


def test_corrupt_cache_is_ignored_and_overwritten(cache_env):
    cache_env.cache_path.parent.mkdir(parents=True)
    cache_env.cache_path.write_text("{壊れたJSON", encoding="utf-8")
    result = cache_env.jgb.fetch_latest_jgb_10y_yield(now=MON_1000)
    assert result["yield_percent"] == pytest.approx(2.681)
    saved = json.loads(cache_env.cache_path.read_text(encoding="utf-8"))
    assert saved["yield_percent"] == pytest.approx(2.681)


def test_corrupt_cache_and_fetch_failure_raises(cache_env):
    cache_env.cache_path.parent.mkdir(parents=True)
    cache_env.cache_path.write_text('{"yield_percent": "数値でない"}',
                                    encoding="utf-8")
    cache_env.http.responses[CURRENT_URL] = _FakeResponse(status_code=503)
    with pytest.raises(RuntimeError):
        cache_env.jgb.fetch_latest_jgb_10y_yield(now=MON_1000)


def test_cache_write_failure_does_not_fail_fetch(cache_env, monkeypatch):
    # 書き込み先の親がファイルで作れない場合でも、取得した値は返す。
    blocker = cache_env.cache_path.parent.parent / "blocker"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv(
        "JGB_YIELD_CACHE_PATH", str(blocker / "jgb-10y-yield.json"))
    result = cache_env.jgb.fetch_latest_jgb_10y_yield(now=MON_1000)
    assert result["yield_percent"] == pytest.approx(2.681)


def test_fallback_result_is_cached(cache_env):
    cache_env.http.responses[CURRENT_URL] = _FakeResponse(
        content=EMPTY_CSV)
    result = cache_env.jgb.fetch_latest_jgb_10y_yield(now=MON_1000)
    assert result["fallback"] is True
    assert result["source_url"] == ALL_URL
    saved = json.loads(cache_env.cache_path.read_text(encoding="utf-8"))
    assert saved["fallback"] is True
    assert saved["source_url"] == ALL_URL
    # 期限内は全期間CSVへも取りに行かない
    again = cache_env.jgb.fetch_latest_jgb_10y_yield(now=TUE_0929)
    assert again["yield_percent"] == pytest.approx(2.710)
    assert cache_env.http.requested_urls == [CURRENT_URL, ALL_URL]


def test_cache_dir_is_bind_mounted_and_gitignored():
    # コンテナ再作成で消えない置き場であることの契約:
    # compose のバインドマウントと .gitignore の両方がある。
    compose = (REPO_ROOT / "docker-compose.yml").read_text(
        encoding="utf-8")
    assert "./cache:/srv/cache" in compose
    gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "\ncache/\n" in f"\n{gitignore}\n"


def test_cache_with_future_fetched_at_is_refetched(cache_env):
    # 取得日時が未来（時計ずれ等）のキャッシュは期限内とみなさない。
    _write_cache(cache_env.cache_path, TUE_0930)
    result = cache_env.jgb.fetch_latest_jgb_10y_yield(now=MON_1000)
    assert result["yield_percent"] == pytest.approx(2.681)
    assert cache_env.http.requested_urls == [CURRENT_URL]
