"""AI相談の web_fetch 取得結果の外部保存（Issue #395）。

取得本文を ai_tool_results テーブルに相談へ紐づけて保存し、
モデルへは本文の代わりに参照カードだけを返す。保存した本文は
read_result ツール経由で、相談スコープ内でのみ分割して読み出せる。
本文の内容はここではログに出さない。
"""
from app.db import db
from app.text_sanitize import strip_control_chars

PREVIEW_CHARS = 500
CHUNK_CHARS = 4000
# この字数以下の残りは、極端に短い最終チャンクを避けるため
# 前のチャンクにまとめて返す。
MERGE_REMAINDER_CHARS = 500
_MAX_TITLE_CHARS = 200


def save_result(consultation_id, url, title, content):
    """取得結果を保存し、新しい結果IDを返す。

    外部由来のタイトル・本文は保存前に制御文字を除去する
    （NUL を含むと保存自体が失敗するため。Issue #415）。
    """
    with db() as conn:
        row = conn.execute(
            "INSERT INTO ai_tool_results"
            " (consultation_id, url, title, content)"
            " VALUES (%s, %s, %s, %s) RETURNING id",
            (consultation_id, url, strip_control_chars(title),
             strip_control_chars(content)),
        ).fetchone()
        conn.commit()
    return int(row["id"])


def get_result(consultation_id, result_id):
    """相談スコープ内で結果を引く。他相談・不存在なら None。"""
    with db() as conn:
        return conn.execute(
            "SELECT * FROM ai_tool_results"
            " WHERE id = %s AND consultation_id = %s",
            (result_id, consultation_id),
        ).fetchone()


def find_result_by_url(consultation_id, url):
    """同一相談内で同じURLの保存済み結果を引く。無ければ None。

    URL照合は完全一致のみとし、末尾スラッシュ等の揺れは同一視
    しない。揺れの先が別リソースである可能性を排除できず、誤って
    別の結果を返すより再取得する方が安全なため（Issue #410）。
    複数行ある場合は最初に保存した結果を返す。
    """
    with db() as conn:
        return conn.execute(
            "SELECT * FROM ai_tool_results"
            " WHERE consultation_id = %s AND url = %s"
            " ORDER BY id LIMIT 1",
            (consultation_id, url),
        ).fetchone()


def format_card(result_id, url, title, content):
    """モデルへ返す参照カード（プレビュー込みで 1,500 字以内）。"""
    preview = content[:PREVIEW_CHARS]
    lines = [
        "web_fetch の取得結果を保存しました（参照カード）。",
        f"result_id: {result_id}",
        f"URL: {url}",
    ]
    if title:
        lines.append(f"タイトル: {str(title)[:_MAX_TITLE_CHARS]}")
    lines.append(f"本文の文字数: {len(content)}字")
    lines.append(f"冒頭プレビュー（最初の{len(preview)}字）:")
    lines.append(preview)
    lines.append(
        "本文を読むには read_result ツールを使ってください"
        f"（result_id: {result_id}、offset: 0 から）。")
    return "\n".join(lines)


def format_chunk(row, offset):
    """保存本文の1チャンク分を、続きの有無が分かる形で返す。"""
    content = row["content"] or ""
    total = len(content)
    offset = max(0, min(int(offset), total))
    end = offset + CHUNK_CHARS
    if end < total and total - end <= MERGE_REMAINDER_CHARS:
        end = total
    chunk = content[offset:end]
    header = f"result_id: {row['id']} / offset: {offset} / 全{total}字"
    if end < total:
        footer = (
            f"（続きがあります。next_offset: {end}。"
            f"read_result で result_id: {row['id']}、"
            f"offset: {end} を指定して読み取ってください）")
    else:
        footer = "（続きはありません。これで終了です (end)）"
    return f"{header}\n{chunk}\n{footer}"
