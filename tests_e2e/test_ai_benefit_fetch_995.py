"""AIでの優待情報取得の操作スモーク（Issue #995）。

データ更新画面で使用するAIを選び、「優待情報を取得する」を押して
完了まで通ることを実ブラウザで固定する。モデル接続先はテスト内の
偽のOpenAI互換サーバに向け、公式ページ確認の回答を返す
（実ネットワークには出ない）。対象はシードの3銘柄
（1111 あり・空欄あり／2222 未設定／3333 優待行なし）で、
完了後に結果表・要約・対象なし表示と、優待データへの反映を見る。
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import psycopg
from playwright.sync_api import expect

ANSWER = (
    "判定：あり\n"
    "優待内容：クオカード1,000円分（100株以上）\n"
    "権利確定月：3月\n"
    "公式優待ページURL：https://example.co.jp/ir/benefit/\n"
    "食い違い：なし\n"
    "理由：公式優待ページで確認しました\n"
)


class _FakeModelHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        body = json.dumps({
            "choices": [{
                "message": {"role": "assistant", "content": ANSWER},
                "finish_reason": "stop",
            }],
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def test_benefit_fetch_runs_to_completion(page, app_server, db_url):
    server = HTTPServer(("127.0.0.1", 0), _FakeModelHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        endpoint = f"http://127.0.0.1:{server.server_port}/v1"
        with psycopg.connect(db_url) as conn:
            conn.execute(
                "INSERT INTO ai_connections"
                "(name, endpoint, api_key, model, tools_enabled)"
                " VALUES (%s, %s, NULL, %s, true)",
                ("テスト接続", endpoint, "fake-model"))
            conn.execute(
                "INSERT INTO ai_connections"
                "(name, endpoint, api_key, model, tools_enabled)"
                " VALUES (%s, %s, NULL, %s, false)",
                ("Web参照なし接続", endpoint, "fake-model"))
            conn.commit()

        page.goto(app_server + "/data")
        expect(page.locator("h2", has_text="AIでの優待情報取得")) \
            .to_be_visible()
        expect(page.locator("#benefit-fetch-target")).to_be_hidden()
        assert "公式ページから空欄だけを埋めます。" not in page.content()
        assert "現在の対象：" not in page.content()
        # Webの情報を参照しない接続は選択不可
        disabled = page.locator(
            "#benefit-fetch-connection option", has_text="Web参照なし接続")
        assert disabled.evaluate("el => el.disabled") is True

        page.locator("#benefit-fetch-btn").click()

        # 完了まで待つ（進捗表示が消え、結果表と要約が出る）
        expect(page.locator("#benefit-fetch-results")) \
            .to_contain_text("更新成功 3銘柄", timeout=30000)
        expect(page.locator("#benefit-fetch-results")) \
            .to_contain_text("クオカード1,000円分（100株以上）")
        expect(page.locator("#benefit-fetch-results")) \
            .to_contain_text("前回の実行：")
        expect(page.locator("#benefit-fetch-target")) \
            .to_have_text("対象の銘柄はありません")
        expect(page.locator("#benefit-fetch-target")).to_be_visible()
        expect(page.locator("#benefit-fetch-btn")).to_be_disabled()

        # 優待データへ反映されている（空欄だけ埋まり、体感額は不変）
        with psycopg.connect(db_url) as conn:
            rows = {
                row[0]: row[1:]
                for row in conn.execute(
                    "SELECT code, benefit_status, benefit_desc,"
                    " benefit_record_months, benefit_official_url,"
                    " benefit_value FROM benefits ORDER BY code")
            }
        assert rows["1111"][0] == "あり"
        assert rows["1111"][1] == "クオカード1,000円分（100株以上）"
        assert rows["1111"][2] == [3]
        assert rows["1111"][3] == "https://example.co.jp/ir/benefit/"
        assert float(rows["1111"][4]) == 5000
        assert rows["2222"][0] == "あり"
        assert rows["3333"][0] == "あり"

        # 再読み込みしても前回結果が見える
        page.reload()
        expect(page.locator("#benefit-fetch-results")) \
            .to_contain_text("更新成功 3銘柄")
        expect(page.locator("#benefit-fetch-target")) \
            .to_have_text("対象の銘柄はありません")
        expect(page.locator("#benefit-fetch-target")).to_be_visible()
    finally:
        server.shutdown()
        thread.join(timeout=5)
