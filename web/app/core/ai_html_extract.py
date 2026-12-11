"""取得した HTML／Markdown からの本文・タイトル抽出。

Issue #420 で ai_tools から分割。本文抽出は trafilatura に任せ、
自作のパーサは持たない（抽出できない場合のタグ除去だけ
BeautifulSoup を使う）。
"""
import re

import trafilatura


def _extract_text(html, url):
    text = trafilatura.extract(html, url=url)
    if text:
        return text
    # 抽出できない場合はタグを取り除いたテキストで代替する
    try:
        from bs4 import BeautifulSoup

        return BeautifulSoup(html, "html.parser").get_text("\n").strip()
    except Exception:
        return ""


def _extract_title(html, url):
    """trafilatura のメタデータ／HTML の title からタイトルを引く。"""
    try:
        metadata = trafilatura.extract_metadata(html)
        title = str(getattr(metadata, "title", "") or "").strip()
        if metadata and title:
            return title
    except Exception:
        pass
    match = re.search(r"<title[^>]*>(.*?)</title>", html or "",
                      re.IGNORECASE | re.DOTALL)
    return match.group(1).strip() if match else ""


def _markdown_title(markdown):
    """変換した Markdown の先頭行からタイトル候補を引く。"""
    for line in markdown.splitlines():
        title = line.strip().lstrip("#").strip()
        if title and not title.startswith("|"):
            return title
    return ""

