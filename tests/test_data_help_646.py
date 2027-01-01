"""Issue #646 データ更新画面の「？」ヘルプ記載を現状に合わせる。

現行ヘルプ（web/app/templates/data.html）の洗い出し:
- 出典の説明（銘柄名EDINET最新提出者名、配当予想J-Quants・
  無料枠12週間遅延、PBRなどの指標はEDINET財務系列から計算、
  株価は相場表の取り込みが正）は現状と合っている。維持する。
- 一方で、画面が「データ取得結果」の表（毎日の取得・反映／
  株式相場表／常時処理）であること、列（状態／最新データ／
  最終成功／件数・内容／次回予定）の読み方、状態（正常／失敗／
  取得中・処理待ち／記録なし／確認できません）の意味が無い。
- 次回予定の実態（毎日の取得・反映は毎日01:00 JST固定、
  名証・福証・札証は次の取引日9:00以降に自動取得、東証は
  手動ダウンロード待ち、EDINET財務系列の抽出は常時処理、
  祝日カレンダーは年1回、国債金利情報は次の営業日9:30頃）が無い。
- 更新ボタンが無く、この画面から更新を実行できないことが無い。
- 国債金利情報がファイル保存キャッシュの表示で、表示のために
  取得へ行かず、キャッシュが無ければ記録なし（AI相談時に取得
  して保存）であることが無い。
- 失敗が、失敗記録がある場合だけでなく、予定を過ぎても新しい
  成功が無い場合（鮮度切れ）も含むことが無い。
- 画面仕様 docs/screens/data-update.md にも「？」ヘルプで
  説明する範囲の記載が無い（ヘルプ付き見出しの型だけ）。

期待するヘルプ記載（文言の骨格。改行位置や言い回しの微調整は
実装裁量だが、下の各テストが固定する要素はすべて含めること）:
「各種データの取得・反映・取り込み結果を確認する画面です。
この画面から更新は実行できません（更新ボタンはありません）。
表は『毎日の取得・反映』『株式相場表』『常時処理』に分かれ、
項目ごとに状態・最新データ・最終成功・件数・内容・次回予定を
示します。状態は、正常／失敗（赤字。未取得の内容と最終成功を
表示）／取得中・処理待ち／記録なし／確認できません です。
予定を過ぎても新しい成功が無い場合も失敗として表示します。
毎日の取得・反映は毎日01:00（JST固定）、名証・福証・札証の
相場表は次の取引日9:00以降に自動取得し、東証は手動
ダウンロード待ちです。EDINET財務系列の抽出は常時処理、
祝日カレンダーは年1回更新します。国債金利情報はファイル保存
キャッシュを表示し、この画面の表示では取得しません。
キャッシュが無ければ記録なしで、AI相談時に取得して保存
されます。次回予定は次の営業日9:30頃です。銘柄名はEDINETの
最新提出者名、配当予想はJ-Quants（無料枠は12週間遅延のため
最新データもその分古くなります）、PBRなどの指標はEDINETの
財務系列から計算しています。株価は各取引所の相場表の
取り込みが正です。」

画面の見え方（表の列・並び・区分）は変えない。ヘルプ文言と
画面仕様の追随に限る。既存の test_help_tooltip_macro.py が
固定している現行ヘルプ文言の完全一致は、本変更に合わせて
実装担当が新しい文言へ追随させること。

Red の確認（想定）: 現行ヘルプは出典の1文だけなので、
出典以外の要素を固定するテストが文言の不在で失敗する。
表・更新ボタン無しのガードは合格し、出典テストは12週間遅延と
最新データの関係の不足で失敗する想定。
セットアップ由来のエラーでは失敗しないこと。
"""
import re
from pathlib import Path

from bs4 import BeautifulSoup

from conftest import seed_settings

REPO_ROOT = Path(__file__).resolve().parent.parent


def _help_tip(client, db):
    seed_settings(db)
    r = client.get("/data")
    assert r.status_code == 200, f"/data が {r.status_code} です"
    soup = BeautifulSoup(r.text, "html.parser")
    tips = [
        span.get("data-tip", "")
        for span in soup.find_all("span", class_="help")
    ]
    assert len(tips) == 1, f"「？」ヘルプは1つのはずが {len(tips)} 個です"
    return tips[0], soup


def _assert_all(tip, phrases):
    missing = [p for p in phrases if p not in tip]
    assert not missing, (
        f"ヘルプ記載に不足しています: {missing}\n現在のヘルプ: {tip}")


def test_help_explains_purpose_and_no_update_operation(client, db):
    """画面の目的（優待情報取得と結果確認）を伝える（#995）。"""
    tip, _soup = _help_tip(client, db)
    assert "AIでの優待情報取得" in tip, tip
    assert re.search(r"取得.*(反映|取り込み).*結果.*確認", tip), tip
    assert "空欄だけを埋めます" in tip, tip
    assert "入力済みの内容は上書きせず" in tip, tip
    assert "要確認" in tip, tip
    assert "次回実行で再び対象" in tip, tip


def test_help_explains_table_groups_and_columns(client, db):
    """表の区分と列の読み方を伝える。"""
    tip, _soup = _help_tip(client, db)
    _assert_all(tip, [
        "毎日の取得・反映", "株式相場表", "常時処理",
        "状態", "最新データ", "最終成功", "件数・内容", "次回予定",
    ])


def test_help_explains_status_meanings(client, db):
    """状態の種類と、失敗の見え方・鮮度切れも失敗になることを伝える。"""
    tip, _soup = _help_tip(client, db)
    _assert_all(tip, [
        "正常", "失敗", "赤字", "未取得", "取得中", "処理待ち",
        "記録なし", "確認できません",
    ])
    assert re.search(
        r"(予定を過ぎても|次回予定を過ぎても).*新しい成功が無い.*失敗",
        tip), tip


def test_help_explains_next_plan_schedule(client, db):
    """次回予定の実態（時刻・自動／手動・常時・年次）を伝える。"""
    tip, _soup = _help_tip(client, db)
    _assert_all(tip, [
        "毎日01:00", "JST固定",
        "次の取引日9:00以降", "自動取得",
        "東証", "手動ダウンロード待ち",
        "財務系列の抽出", "常時処理",
        "祝日カレンダー",
    ])
    assert re.search(r"祝日カレンダー[^。]*(年1回|365日)", tip), tip


def test_help_explains_jgb_file_cache(client, db):
    """国債金利情報はファイルキャッシュ表示で、表示では取得しない。"""
    tip, _soup = _help_tip(client, db)
    _assert_all(tip, [
        "国債金利情報", "ファイル保存キャッシュ",
        "次の営業日9:30頃", "AI相談時に取得して保存",
    ])
    assert re.search(
        r"(表示では取得しません|表示のために取得|取得には行きません)",
        tip), tip
    assert re.search(r"キャッシュが無ければ記録なし", tip), tip


def test_help_explains_missing_data(client, db):
    """出典依存の説明は抜き、データがない場合を説明する（#949）。"""
    tip, _soup = _help_tip(client, db)
    _assert_all(tip, [
        "空欄か、直近に取り込めた値のまま",
        "開示日で鮮度を確認できます",
        "株価は各取引所の相場表の取り込みが正",
    ])
    assert "12週間" not in tip, tip
    assert "出典" not in tip, tip


def test_table_shape_and_no_update_button_unchanged(client, db):
    """データ取得結果の表の列・区分は変えない（ガード、#995）。"""
    _tip, soup = _help_tip(client, db)
    tables = soup.find_all("table")
    # 結果表は実行後にだけ出るため、未実行では取得結果の表1つ
    assert len(tables) == 1, f"表は1つのはずが {len(tables)} 個です"
    headers = [th.get_text(" ", strip=True)
               for th in tables[0].find_all("th")]
    for column in ("項目", "状態", "最新データ", "最終成功",
                   "件数・内容", "次回予定"):
        assert column in headers, f"列「{column}」がありません: {headers}"
    text = soup.get_text(" ", strip=True)
    for group in ("毎日の取得・反映", "株式相場表", "常時処理"):
        assert group in text, f"区分「{group}」がありません"
    labels = [b.get_text(" ", strip=True)
              for b in soup.find_all("button")]
    assert "優待情報を取得する" in labels, labels
    assert not any("更新" in label for label in labels), labels


def test_screen_spec_describes_help_scope():
    """画面仕様に「？」ヘルプで説明する範囲を残す。"""
    text = (REPO_ROOT / "docs/screens/data-update.md").read_text(
        encoding="utf-8")
    _assert_all(text, [
        "「？」ヘルプ", "表の読み方", "状態の意味", "次回予定",
        "出典",
    ])
    assert "AIでの優待情報取得" in text, text


def test_help_batch_time_follows_nightly_constant(client, db, monkeypatch):
    """ヘルプの開始時刻は唯一の正 NIGHTLY_BATCH_START_TIME を引く。

    定数を差し替えたときにヘルプ文言も追随することで、テンプレート
    リテラルとの二重の出所になっていないことを固定する（PR #648
    レビュー要対応）。描画文言自体は現行どおり「毎日01:00」。
    """
    from app.routes.pages import data as data_page_module

    monkeypatch.setattr(
        data_page_module, "NIGHTLY_BATCH_START_TIME", "02:34",
        raising=False)
    tip, _soup = _help_tip(client, db)
    assert "毎日02:34（JST固定）" in tip, tip
    assert "毎日01:00" not in tip, tip
