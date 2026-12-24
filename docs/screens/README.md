# 画面仕様

画面ごとの仕様（目的・表示項目・型のパラメータ決定・画面固有の文言と
入力項目の決定）を置く場所。デザインの型（部品・トークン・用語などの
一般的な決まり）は DESIGN.md（デザイン仕様）が正であり、本書は
画面ごとの決定だけを持つ。

## 参照の順序と優先関係

- 参照の順序は「画面仕様（目的）→デザイン仕様（型）」とする。
  画面に触る仕様を考えるときは、まずその画面の画面仕様で目的を確認し、
  次に DESIGN.md の型に照らす。
- 画面仕様と DESIGN.md の定義が食い違う場合は、画面の目的に照らして
  どちらが正しいかを決め、定義のほうを直す（画面の目的が前提であり、
  型は目的に合わせて直す対象である）。

## 形式

各画面のファイルは次の構成とする。

- **目的**：その画面が何をする画面か（何をしないかを含む）。
- **表示項目と列**：その画面で見せる値・列・入力欄と初期値。表の列は、
  列ごとに「意味と用途」を書く表で示す。
- **型のパラメータ決定**：DESIGN.md の型（表の仕様のパラメータ表など）に
  ついて、その画面で決めた値（件数表示の有無、見出しの割り当てなど）。
- **画面固有の文言・入力項目の決定**：その画面だけの文言（空状態の文言
  など）と、入力項目ごとのプレースホルダ等の決定。

題には画面のパスを添える（例：「画面仕様：優待メモ（/benefit-memos）」）。
本文は現在の姿を現在形で書く。Issue 番号や DESIGN.md の節への参照は、
参照先を開かなくても文が成り立つ形で内容を文に書き、参照は添える程度に
留める。

## 画面一覧

| 画面 | パス | ファイル |
| --- | --- | --- |
| サマリー | /summary | [summary.md](summary.md) |
| 保有銘柄一覧 | / | [holdings.md](holdings.md) |
| 銘柄詳細 | /stocks/{銘柄コード} | [stock-detail.md](stock-detail.md) |
| 注文と株式イベント | /orders-and-stock-events | [transactions.md](transactions.md) |
| 配当・優待マスタ | /master | [master.md](master.md) |
| 優待メモ | /benefit-memos | [benefit-memos.md](benefit-memos.md) |
| 購入候補 | /candidates | [candidates.md](candidates.md) |
| AIスクリーニング | /ai-screening | [ai-screening.md](ai-screening.md) |
| 資産 | /assets | [assets.md](assets.md) |
| 費用 | /expenses | [expenses.md](expenses.md) |
| 設定 | /settings | [settings.md](settings.md) |
| データ更新 | /data | [data-update.md](data-update.md) |
| ログ | /logs | [logs.md](logs.md) |
| AI相談ページ | /consultations/{相談ID} | [ai-consultation.md](ai-consultation.md) |
| 部品見本 | /component-catalog | [component-catalog.md](component-catalog.md) |
