"""Issue #230 項目3: 描画の回帰 -- ツールバー配置の汎用ルール。

#229（PR #232）で追加された画面別テスト
tests_e2e/test_sort_toolbar_229.py は、購入候補・保有株一覧・
取引履歴の購入表・配当優待マスタ・優待メモを個別に決め打ちして
いた。本ファイルはそれを汎用ルールに置き換えるためのもので、
実行時に画面と表を列挙して一律にチェックする:

- 対象画面は下記 SCREENS の10画面（run-e2e-tests スキルの
  機能マップの到達方法に基づく）。各画面で th.sortable を持つ
  table を実行時に列挙し、表ごとにチェックする。画面や表を
  決め打ちしないので、新しいソート可能な表が増えれば自動で
  対象になる。
- 各表について、そのツールバー領域（.tbltoolbar。表の
  .tblwrap の直前の兄弟要素）の中に表示されている要素
  （ツールバーの子要素のうち可視のもの。操作ボタンだけで
  なく、件数表示 .fcount のような状態表示も含む）同士が、
  boundingBox で互いに交差しないこと。
- 各要素がツールバー領域からはみ出さないこと（要素の箱が
  ツールバーの箱に収まること。許容誤差は既存テストに合わせて
  2px）。
- ツールバー自体が存在しない表は失敗とする（黙って素通り
  させない）。その場合、失敗メッセージには「ソートをクリア」
  ボタンとその直前要素との交差の有無も併記する（#229 修正前の
  購入候補で実際に起きた重なりを、汎用チェックが検出できる
  ことの証明に使う）。

非表示パネルの扱い（黙って素通りさせないための明記）:
- 売買履歴の売却表 #sales は初期状態では非表示パネル
  （#panel-sell）の中にあるため、「売却履歴」タブ
  （[data-tab="sell"]）をクリックして表示状態にしてから測る。
  購入表 #buys は初期表示の購入パネルで測る。
- 売買履歴の株式イベント表 #stock-events は上位タブ
  （[data-tab="stock-events"]）をクリックしてパネルを
  表示してから列挙する。ただし conftest の最小シードには
  株式イベントが無く、テンプレートはイベントが無いとき表
  自体を描画しない（「株式イベントはまだありません。」の
  note になる）ため、シード条件ではこの表は列挙対象に
  現れない。これは理由をここに明記したうえでの対象外であり、
  パネル表示後に note が見えること自体は履歴テストで確認する。
  イベントが存在するデータでは表が描画され、同じ汎用
  チェックが自動で効く。
- サマリー・設定・データ更新・ログ・保有イベントの各画面は、
  現行実装では th.sortable を持つ表が無い（設定の #brokers や
  サマリー等の表は sortable でない）。これらの画面も列挙の
  対象として毎回訪れ、sortable 表が現れれば自動でチェック
  する。現行で sortable 表が無いことは、期待する表の集合を
  固定する網羅テスト（test_..._covers_expected_tables）で
  間接的に固定する（対象表が消えたらそちらが失敗する）。
"""

import pytest

TOLERANCE_PX = 2

# (画面 id, パス) -- run-e2e-tests スキルの機能マップの到達方法。
SCREENS = [
    ("summary", "/summary"),
    ("holdings", "/"),
    ("history", "/orders-and-stock-events"),
    ("master", "/master"),
    ("benefit_memos", "/benefit-memos"),
    ("candidates", "/candidates"),
    ("settings", "/settings"),
    ("data", "/data"),
    ("logs", "/logs"),
    ("holding_events", "/holding-events"),
]

# 現行実装で sortable 表を持つことが分かっている画面と表 id。
# 網羅テストで「列挙漏れ・対象表の消失」を検出するために使う。
EXPECTED_SORTABLE_TABLES = {
    "holdings": {"holdings"},
    "history": {"buys", "sales"},
    "master": {"master"},
    "benefit_memos": {"benefit-memos"},
    "candidates": {"candidates"},
}

_MEASURE_JS = """() => {
  const rect = el => {
    const b = el.getBoundingClientRect();
    return {x: b.x, y: b.y, width: b.width, height: b.height};
  };
  const visible = el => {
    const b = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return b.width > 0 && b.height > 0
      && s.display !== 'none' && s.visibility !== 'hidden';
  };
  return [...document.querySelectorAll('table')]
    .filter(t => t.querySelector('th.sortable'))
    .map(table => {
      const anchor = table.closest('.tblwrap') || table;
      const prev = anchor.previousElementSibling;
      const toolbar =
        (prev && prev.classList.contains('tbltoolbar')) ? prev : null;
      let elements = [];
      if (toolbar) {
        elements = [...toolbar.children]
          .filter(visible)
          .map(el => ({
            label: el.tagName +
              (typeof el.className === 'string' && el.className
                ? '.' + el.className.trim().replace(/\\s+/g, '.') : '') +
              ' ' +
              (el.textContent || el.value || '').trim().slice(0, 40),
            box: rect(el),
          }));
      }
      // ツールバーが無い場合の診断情報: クリアボタンと、その
      // 直前の要素（とその子孫）との交差を失敗メッセージに
      // 含めるため、箱を返しておく。
      let clearBtn = null;
      let preceding = [];
      if (!toolbar && prev) {
        let btn = null;
        if (prev.tagName === 'BUTTON') {
          btn = prev;
        } else {
          btn = [...prev.querySelectorAll('button')].find(
            b => b.textContent.trim() === 'ソートをクリア') || null;
          if (!btn && prev.tagName === 'BUTTON') btn = prev;
        }
        // 変更前の形ではボタン自身が anchor の直前にある。
        if (!btn && prev.tagName === 'BUTTON') btn = prev;
        if (btn && visible(btn)) {
          clearBtn = {label: 'ソートをクリア', box: rect(btn)};
        }
        const precEl = btn ? btn.previousElementSibling : prev;
        if (precEl && visible(precEl)) {
          preceding.push({
            label: precEl.tagName + '.' + precEl.className,
            box: rect(precEl),
          });
          preceding.push(
            ...[...precEl.querySelectorAll('*')].filter(visible)
              .map(el => ({
                label: el.tagName + '.' + el.className + ' ' +
                  (el.textContent || '').trim().slice(0, 30),
                box: rect(el),
              })));
        }
      }
      return {
        tableId: table.id || '(no id)',
        visible: visible(table),
        toolbarBox: toolbar ? rect(toolbar) : null,
        elements: elements,
        clearBtn: clearBtn,
        preceding: preceding,
      };
    });
}"""


def _box(raw):
    if not raw or raw["width"] == 0 or raw["height"] == 0:
        return None
    b = dict(raw)
    b["right"] = b["x"] + b["width"]
    b["bottom"] = b["y"] + b["height"]
    return b


def _intersects(a, b):
    return (
        a["x"] < b["right"] and b["x"] < a["right"]
        and a["y"] < b["bottom"] and b["y"] < a["bottom"]
    )


def _measure(page):
    """現在の表示状態で sortable 表を列挙し、測定結果を返す。

    戻り値は {"tables": 可視の表の測定結果, "hidden_ids": 非表示の
    sortable 表の id 一覧}。非表示の表は測定対象から外すが、呼び出し
    側が「測れていない表がある」ことを把握できるよう id を返す
    （履歴のようにパネル切替で順に測る場合は呼び出し側で扱い、
    それ以外の画面では非表示表の存在自体を問題として扱う）。
    """
    raw_tables = page.evaluate(_MEASURE_JS)
    tables = []
    hidden_ids = []
    for t in raw_tables:
        if not t["visible"]:
            hidden_ids.append(t["tableId"])
            continue
        tables.append({
            "table_id": t["tableId"],
            "visible": t["visible"],
            "toolbar": _box(t["toolbarBox"]),
            "elements": [
                {"label": e["label"], "box": _box(e["box"])}
                for e in t["elements"]
            ],
            "clear_btn": (
                {"label": t["clearBtn"]["label"],
                 "box": _box(t["clearBtn"]["box"])}
                if t["clearBtn"] else None
            ),
            "preceding": [
                {"label": p["label"], "box": _box(p["box"])}
                for p in t["preceding"]
            ],
        })
    return {"tables": tables, "hidden_ids": hidden_ids}


def _check_table(screen_id, table):
    """1つの表について汎用ルールを検証し、問題の文字列一覧を返す。"""
    problems = []
    tid = table["table_id"]
    prefix = f"[{screen_id} #{tid}]"
    if not table["visible"]:
        problems.append(
            f"{prefix} 表が非表示のまま測定された"
            "（パネルを表示状態にしてから測ること）"
        )
        return problems
    if table["toolbar"] is None:
        detail = f"{prefix} ツールバー (.tbltoolbar) が無い"
        btn = table["clear_btn"]
        if btn and btn["box"]:
            for p in table["preceding"]:
                if p["box"] and _intersects(btn["box"], p["box"]):
                    detail += (
                        f"; 重なり検出: クリアボタン {btn['box']} が"
                        f" 直前要素 {p['label']} {p['box']} と交差している"
                    )
        problems.append(detail)
        return problems
    elements = [e for e in table["elements"] if e["box"]]
    if not elements:
        problems.append(
            f"{prefix} ツールバーの中に表示要素が1つも無い"
        )
        return problems
    bar = table["toolbar"]
    for e in elements:
        b = e["box"]
        if (
            b["x"] < bar["x"] - TOLERANCE_PX
            or b["y"] < bar["y"] - TOLERANCE_PX
            or b["right"] > bar["right"] + TOLERANCE_PX
            or b["bottom"] > bar["bottom"] + TOLERANCE_PX
        ):
            problems.append(
                f"{prefix} ツールバー内要素 {e['label']} {b} が"
                f" ツールバー {bar} からはみ出している"
                f"（許容誤差 {TOLERANCE_PX}px）"
            )
    for i, a in enumerate(elements):
        for b in elements[i + 1:]:
            if _intersects(a["box"], b["box"]):
                problems.append(
                    f"{prefix} ツールバー内要素同士が交差している:"
                    f" {a['label']} {a['box']} と"
                    f" {b['label']} {b['box']}"
                )
    return problems


def _check_tables(screen_id, tables, expected_ids=None):
    problems = []
    for table in tables:
        problems.extend(_check_table(screen_id, table))
    if expected_ids is not None:
        found = {t["table_id"] for t in tables}
        missing = expected_ids - found
        if missing:
            problems.append(
                f"[{screen_id}] 期待する sortable 表が列挙されなかった:"
                f" {sorted(missing)}（列挙された表: {sorted(found)}）"
            )
    return problems


def _visit(page, app_server, path):
    page.goto(app_server + path)
    # base.html の末尾スクリプトがツールバーを構築するまで待つ
    # （DOM 構築は同期だが、描画確定を待ってから測る）。
    page.wait_for_load_state("load")


# ---------------------------------------------------------- 各画面

_NON_HISTORY_SCREENS = [
    (sid, path) for sid, path in SCREENS if sid != "history"
]


@pytest.mark.parametrize(
    "screen_id,path",
    _NON_HISTORY_SCREENS,
    ids=[sid for sid, _ in _NON_HISTORY_SCREENS],
)
def test_toolbar_layout_generic(page, app_server, screen_id, path):
    """各画面の全 sortable 表でツールバー内の重なり・はみ出しが無い。"""
    _visit(page, app_server, path)
    measured = _measure(page)
    problems = _check_tables(
        screen_id, measured["tables"],
        EXPECTED_SORTABLE_TABLES.get(screen_id),
    )
    if measured["hidden_ids"]:
        problems.append(
            f"[{screen_id}] 非表示のまま測れなかった sortable 表がある:"
            f" {measured['hidden_ids']}"
        )
    assert not problems, "\n".join(problems)


def test_toolbar_layout_generic_history(page, app_server):
    """売買履歴: 購入・売却（タブ表示後）・株式イベントの各パネルを測る。

    売却表は非表示パネル内にあるためタブを切り替えて表示状態に
    してから測る。株式イベント表はシードにイベントが無いとき
    表自体が描画されない（モジュール docstring に明記した
    対象外理由）ため、その場合は note の表示を確認する。
    """
    _visit(page, app_server, "/orders-and-stock-events")
    problems = []

    # 購入パネル（初期表示）。非表示の売却表は次の状態で測る。
    tables = _measure(page)["tables"]
    problems.extend(_check_tables("history/buy", tables, {"buys"}))

    # 売却パネル（タブで表示状態にしてから測る）
    page.click('[data-tab="sell"]')
    page.wait_for_selector("#panel-sell:not([style*='none'])")
    tables = _measure(page)["tables"]
    problems.extend(_check_tables("history/sell", tables, {"sales"}))

    # 株式イベントパネル（上位タブで表示状態にしてから列挙する）
    page.click('[data-tab="stock-events"]')
    page.wait_for_selector(
        "#panel-stock-events:not([style*='none'])"
    )
    tables = _measure(page)["tables"]
    if tables:
        problems.extend(_check_tables("history/stock-events", tables))
    else:
        # シードに株式イベントが無いため表が描画されないケース。
        # 黙って素通りせず、対象外の理由（データ無し note）を
        # 画面上で確認する。
        note_visible = page.locator(
            "#panel-stock-events"
        ).get_by_text("株式イベントはまだありません。").is_visible()
        if not note_visible:
            problems.append(
                "[history/stock-events] 表も"
                "「株式イベントはまだありません。」の note も"
                "見当たらない（対象外の理由を確認できない）"
            )
    assert not problems, "\n".join(problems)


def test_toolbar_generic_enumeration_covers_expected_tables(
    page, app_server
):
    """網羅: 全画面を訪れて列挙した表が期待集合をすべて含む。

    汎用チェックが「対象表を1つも見つけられず素通りして合格」
    になることを防ぐための固定。新しい画面・表の追加ではなく、
    既存の対象表の消失・列挙漏れを検出する。
    """
    found_by_screen = {}
    for screen_id, path in SCREENS:
        if screen_id == "history":
            continue  # 下でパネルごとに列挙する
        _visit(page, app_server, path)
        found_by_screen[screen_id] = {
            t["table_id"] for t in _measure(page)["tables"]
        }
    _visit(page, app_server, "/orders-and-stock-events")
    history_ids = {t["table_id"] for t in _measure(page)["tables"]}
    page.click('[data-tab="sell"]')
    page.wait_for_selector("#panel-sell:not([style*='none'])")
    history_ids |= {t["table_id"] for t in _measure(page)["tables"]}
    found_by_screen["history"] = history_ids

    problems = []
    for screen_id, expected in EXPECTED_SORTABLE_TABLES.items():
        found = found_by_screen.get(screen_id, set())
        if not expected <= found:
            problems.append(
                f"[{screen_id}] 期待する表 {sorted(expected)} のうち"
                f" {sorted(expected - found)} が列挙されなかった"
                f"（列挙された表: {sorted(found)}）"
            )
    assert not problems, "\n".join(problems)


def test_toolbar_layout_detects_displaced_fcount_overlap(
    page, app_server
):
    """回帰 (R-1): .fcount をボタンへ重ねると汎用チェックが検出する。

    #229 の当の重なりは、件数表示 (.fcount、span) と
    ソートをクリアボタンの重なりだった。ツールバーが存在する
    状態でも、状態表示を含むツールバー内の表示要素同士の
    交差を検出できることを固定する。
    """
    _visit(page, app_server, "/candidates")
    before = _measure(page)
    assert not _check_tables(
        "candidates", before["tables"], {"candidates"}
    )
    moved = page.evaluate(
        """() => {
          const table = document.querySelector('#candidates');
          const anchor = table.closest('.tblwrap') || table;
          const toolbar = anchor.previousElementSibling;
          if (!toolbar || !toolbar.classList.contains('tbltoolbar')) {
            return false;
          }
          const fcount = toolbar.querySelector('.fcount');
          const btn = toolbar.querySelector('button');
          if (!fcount || !btn) return false;
          const b = btn.getBoundingClientRect();
          const f = fcount.getBoundingClientRect();
          fcount.style.transform =
            'translate(' + (b.x - f.x) + 'px,' + (b.y - f.y) + 'px)';
          return true;
        }"""
    )
    assert moved, ".fcount とボタンのあるツールバーを前提とする"
    problems = _check_tables(
        "candidates", _measure(page)["tables"], {"candidates"}
    )
    assert problems, (
        ".fcount をボタンに重ねても汎用チェックが検出しなかった"
    )
    assert any("交差" in problem for problem in problems), problems
