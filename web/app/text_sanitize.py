"""外部由来テキストの保存前サニタイズ（Issue #415）。

Web取得結果やモデルの回答など、外部から来たテキストには NUL を
含む制御文字が混ざることがある。PostgreSQL の text / jsonb は
NUL を保持できないため、保存・ログ書き出しの境界で制御文字を
除去する。本文に必要なタブ・改行・復帰は保持する。
"""
import re

# C0制御文字（タブ・改行・復帰を除く）と DEL・C1制御文字
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


def strip_control_chars(text):
    """制御文字を除去したテキストを返す。None はそのまま返す。"""
    if text is None:
        return None
    return _CONTROL_CHARS.sub("", text)
