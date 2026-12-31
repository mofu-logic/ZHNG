---
name: run-tests
description: CI と同じ条件で pytest スイート（分岐カバレッジ付き）を使い捨ての PostgreSQL に対して実行する。web/app を変更して push する前、およびテストを追加するときに使う。
---

# テストを実行する

スイートは `tests/` 配下にあり、純粋関数（整形・パース等、
DB 不要）、実 PostgreSQL に対する画面・計算・API の往復、
外部取得のフェイククライアントによる通し実行、プロパティ
ベースドテスト（Hypothesis、`@pytest.mark.property` 付きで
`-m property` で選択できる）などからなる。ファイルは機能ごとに
増えるためここでは列挙せず、`tests/` の一覧を正とする。

DB 依存テストは `TEST_DATABASE_URL` を読む。テスト用 DB に接続
できない場合は**失敗ではなくスキップ**になるため、スキップありの
全合格は完全な検証ではない。必ずスキップ件数を確認すること。

## compose スタックに対して実行する（開発ホスト）

実行中の `db` コンテナにテスト用データベースを1回だけ作る：

```sh
docker compose exec db createdb -U stock stock_test
```

その後、web イメージから作った使い捨てコンテナで、compose の
ネットワークに接続し、リポジトリをマウントして実行する：

```sh
PW=$(grep -E "^DB_PASSWORD=" .env | cut -d= -f2-)
docker run --rm --network stock-app_default -v "$PWD":/repo -w /repo \
  -e TEST_DATABASE_URL="postgresql://stock:${PW}@db:5432/stock_test" \
  stock-app-web:latest sh -c \
  "pip install -q -r web/requirements-dev.txt; \
   python -m pytest tests --cov=app --cov-report=term-missing -q"
```

## プロパティテストのプロファイル（2層運用）

Hypothesis のプロファイルは `tests/conftest.py` で登録され、
環境変数 `HYPOTHESIS_PROFILE` で切り替える（未指定は `light`）。

- `light`（通常実行・CI のデフォルト）：max_examples=25、
  derandomize=True で失敗がそのまま再現できる。通常実行の速さを
  保つための層。
- `heavy`：max_examples=300。リリース・デプロイ前の大きな
  イベント前に、性質テストだけを深く回すための層。

heavy で性質テストだけを実行するには、上記の使い捨てコンテナの
実行に `-e HYPOTHESIS_PROFILE=heavy` を追加し、pytest の対象を
絞る：

```sh
python -m pytest tests -m property -q
```

## カバレッジ

- 分岐カバレッジ（C1）は `.coveragerc` で有効化。CI は 95% 未満を
  失敗とする。100% を追わないこと：スケジューラのループ本体
  （01:00 まで sleep する）は意図的に対象外。
- 機能を足したら、対応する層にテストを足すこと。取得まわりの変更
  では、より深い内部をモックするのではなく、`tests/test_fetch.py`
  のフェイククライアントを拡張する。
- テストが本番バグを見つけるのは成功であって迷惑ではない：
  バグを直し、テストを回帰防止として残し、コミット本文に
  何が起きたかを書くこと。
