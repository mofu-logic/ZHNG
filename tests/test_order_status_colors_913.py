"""Issue #913 注文と株式イベント画面の約定状態の色分け。

モック案A（バッジ形）: 注文中＝黄系（status-pending）、
一部約定＝青系（status-partial）、約定済＝緑系（status-executed）、
取消済み＝灰色（status-cancelled）。型は #912 で定義済み。
買い注文・売り注文の両表に適用し、文字を併記する。
"""

# (code, 注文株数, 約定株数, 保存状態, 取消済み)
_ROWS = [
    ("5001", 100, 0, "注文中", False),    # 注文中
    ("5002", 100, 40, "一部約定", False),  # 一部約定
    ("5003", 100, 100, "約定済", False),   # 約定済
    ("5004", 100, 0, "注文中", True),      # 注文中＋取消済み
]

EXPECTED = [
    '<span class="tag status-pending">注文中</span>',
    '<span class="tag status-partial">一部約定</span>',
    '<span class="tag status-executed">約定済</span>',
    '<span class="tag status-cancelled">取消済み</span>',
]


def _seed(db):
    for code, shares, executed, status, cancelled in _ROWS:
        db.execute(
            "INSERT INTO buy_lots(code, name, shares, executed_shares,"
            " status, cancelled_at)"
            " VALUES (%s, %s, %s, %s, %s,"
            " CASE WHEN %s THEN '2026-01-01'::timestamptz END)",
            (code, "テスト" + code, shares, executed, status, cancelled),
        )
        db.execute(
            "INSERT INTO sales(code, name, sell_shares,"
            " executed_shares, status, cancelled_at)"
            " VALUES (%s, %s, %s, %s, %s,"
            " CASE WHEN %s THEN '2026-01-01'::timestamptz END)",
            (code, "テスト" + code, shares, executed, status, cancelled),
        )
    db.commit()


def test_order_status_tags_are_color_coded(client, db):
    _seed(db)
    page = client.get("/orders-and-stock-events").text
    for tag in EXPECTED:
        # 買い注文・売り注文の両表に出る（注文中は取消済み行の分も）
        assert page.count(tag) >= 2, tag
    # 旧来の無色タグでの約定状態表示は残らない
    for label in ("注文中", "一部約定", "約定済", "取消済み"):
        assert f'<span class="tag">{label}</span>' not in page
