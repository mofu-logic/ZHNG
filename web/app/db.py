"""PostgreSQL への接続と起動時の後処理。

スキーマの適用は行わない。スキーマは Alembic のマイグレーション
（web/migrations/）で管理し、デプロイ時に明示的に
`alembic upgrade head` を実行する。
"""

import psycopg
from psycopg.rows import dict_row

from app.config import DATABASE_URL

# 設定の後方互換の掃除専用の旧名。旧名を名指しすること自体がこの
# 掃除の仕事なので、ここでは素直なリテラルで持つ。通常の経路
# （設定の読み書き・表示・保存）では旧名を使わず、旧名が現れるのは
# この定数定義だけであることをテストで固定している。
# - 評価額ベース利回りの目標値の旧キー（新キーは settings 側の
#   target_yield_portfolio）。旧キーがある DB では値を新キーへ
#   引き継いで旧キーの行を消す。
# - 一度きりの移行（created_on バックフィル／方針コピー）の完了
#   フラグ。移行コードは削除済みで、残っているフラグ行だけを消す。
_LEGACY_YIELD_KEY = "target_yield_value"
_LEGACY_FLAG_KEYS = (
    "master_created_on_backfilled",
    "policy_master_migrated",
)

# 起動時に「回答作成中」のまま残った AI 相談を失敗として確定させる
# ときの、利用者向けの理由。文脈・回答などの内容は含めない固定文。
_CONSULTATION_INTERRUPTED_ERROR = "サーバーの再起動により中断されました"

# 起動時に実行中のまま残った保有株のニュースの取得を失敗として確定させるときの
# 利用者向けの理由（Issue #359）。対処（再実行）まで書く。
_IR_CHECK_INTERRUPTED_ERROR = (
    "保有株のニュースを取得できませんでした（サーバーの再起動により中断され"
    "ました）。もう一度実行してください。")

# 起動時に実行中のまま残った AIスクリーニング（直近1回）を失敗として
# 確定させるときの、利用者向けの理由（Issue #769）。完了済みの
# 点数・理由は残し、対処（再実行）まで書く。
_SCREENING_INTERRUPTED_ERROR = (
    "AIスクリーニングを実行できませんでした（サーバーの再起動により中断され"
    "ました）。もう一度実行してください。")

# 起動時に実行中のまま残ったAIでの優待情報取得を失敗として確定させる
# ときの、利用者向けの理由（Issue #995）。対処（再実行）まで書く。
_BENEFIT_FETCH_INTERRUPTED_ERROR = (
    "優待情報を取得できませんでした（サーバーの再起動により中断され"
    "ました）。もう一度実行してください。")


def db():
    return psycopg.connect(
        DATABASE_URL, row_factory=dict_row, options="-c timezone=Asia/Tokyo"
    )


def initialize_database(conn):
    """起動時の DB 初期化を行う。

    スキーマ適用は行わない（Alembic が担当する）。設定の後方互換の
    掃除（キー改名と移行フラグ行の削除）、中断したままの取得 run の
    クローズ、「回答作成中」のまま残った AI 相談の失敗としての確定を
    行う。呼び出し側がコミットする部分（app_config /
    prune_app_logs）は lifespan に残す。

    戻り値は (起動時にクローズした stale な fetch run の件数,
    失敗として確定した AI 相談の件数) のタプル。
    """
    # 設定の後方互換の掃除（冪等）。旧キーがある DB では値を新キーへ
    # 引き継いで旧キーの行を消す。両キーがある場合は新キーの値を正
    # とする。あわせて、役目を終えた移行フラグの行を削除する（移行
    # コード自体も削除済みで、二度と走らない。移行済みのデータには
    # 触れない）。
    legacy = conn.execute(
        "SELECT value FROM settings WHERE key = %s", (_LEGACY_YIELD_KEY,)
    ).fetchone()
    if legacy is not None:
        conn.execute(
            "INSERT INTO settings(key, value) VALUES ('target_yield_portfolio', %s)"
            " ON CONFLICT(key) DO NOTHING",
            (legacy["value"],),
        )
        conn.execute(
            "DELETE FROM settings WHERE key = %s", (_LEGACY_YIELD_KEY,)
        )
    conn.execute(
        "DELETE FROM settings WHERE key = ANY(%s)", (list(_LEGACY_FLAG_KEYS),)
    )
    conn.commit()
    # No fetch can be running right after process start, so any run
    # still marked unfinished is stale (interrupted by a restart, or
    # its completion update was lost). Close it so the history never
    # shows a run as 'running' forever.
    fetch_cur = conn.execute(
        "UPDATE fetch_runs SET finished_at=now(),"
        " note = CASE WHEN note LIKE '%interrupted%' THEN note"
        " ELSE note || ' / interrupted (closed at startup)' END"
        " WHERE finished_at IS NULL"
    )
    conn.commit()
    # No consultation can be running right after process start either,
    # so any consultation still marked running is stale (interrupted
    # by a restart). Close it as failed without inventing an answer or
    # an elapsed time: both stay NULL, and only the fixed reason above
    # is recorded.
    consult_cur = conn.execute(
        "UPDATE ai_consultations SET status = 'failed', error = %s,"
        " answer = NULL, elapsed_seconds = NULL"
        " WHERE status = 'running'",
        (_CONSULTATION_INTERRUPTED_ERROR,),
    )
    conn.commit()
    # 保有株のニュースの取得も同様に、実行中のまま残っていたら失敗として
    # 確定させる（Issue #359）。結果の途中保存は残す。
    conn.execute(
        "UPDATE ai_ir_check_runs SET status = 'failed', error = %s,"
        " finished_at = now() WHERE status = 'running'",
        (_IR_CHECK_INTERRUPTED_ERROR,),
    )
    conn.commit()
    # AIスクリーニングの直近1回も同様に、実行中のまま残っていたら
    # 失敗として確定させる（Issue #769）。完了済みの点数・理由は残す。
    conn.execute(
        "UPDATE ai_screening_latest_run SET status = 'failed',"
        " error = %s WHERE status = 'running'",
        (_SCREENING_INTERRUPTED_ERROR,),
    )
    conn.commit()
    # AIでの優待情報取得も同様に、実行中のまま残っていたら失敗として
    # 確定させる（Issue #995）。結果の途中保存と埋めた空欄は残す。
    conn.execute(
        "UPDATE ai_benefit_fetch_runs SET status = 'failed', error = %s,"
        " finished_at = now() WHERE status = 'running'",
        (_BENEFIT_FETCH_INTERRUPTED_ERROR,),
    )
    conn.commit()
    return fetch_cur.rowcount, consult_cur.rowcount
