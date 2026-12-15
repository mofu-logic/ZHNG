"""AI相談の生成トレース（一時デバッグ、Issue #472）。

計画フェーズが長時間返らない問題の調査用に、生成の断片
（content / reasoning_content）を届いた順にファイルへ逐次
追記する。画面・DB・構造化ログには保存しない。調査が
終わったら、この仕組みごと外すこと。外し方:

- このファイルと tests/test_ai_trace_debug_472.py を削除する
- ai_chat_client.post_chat の trace_label 引数とトレース
  書き込みを戻す
- ai_consultation / ai_consultation_runner の trace_label の
  受け渡し（call_with_trace_label 経由の呼び出し）を戻す
- docker-compose.yml の debug-traces volume と .gitignore の
  debug-traces/ を削除する
- 蓄積したトレースファイル（debug-traces/ 配下）を削除する

置き場は環境変数 AI_CONSULTATION_TRACE_DIR（未設定時は
カレントディレクトリの debug-traces）。トレースの失敗で
相談を落とさないため、ファイル操作の例外はここで握る。
"""
import inspect
import os
import re
from contextlib import suppress
from datetime import datetime
from pathlib import Path

_TRACE_DIR_ENV = "AI_CONSULTATION_TRACE_DIR"
_DEFAULT_TRACE_DIR = "debug-traces"


class TraceWriter:
    """1回の生成分のトレースファイルへの逐次追記。

    label が無い場合とファイルを開けなかった場合は何もしない
    （書き込みメソッドは安全に呼べる）。断片ごとに flush する
    ので、生成が途中で止まってもそこまでがファイルに残る。
    """

    def __init__(self, label):
        self._file = None
        if not label:
            return
        started = datetime.now().astimezone()
        safe_label = re.sub(r"[^A-Za-z0-9._-]+", "-", str(label))
        try:
            directory = Path(
                os.environ.get(_TRACE_DIR_ENV) or _DEFAULT_TRACE_DIR)
            # 思考・本文には保有状況等の文脈が反響しうるため、
            # ディレクトリとファイルとも所有者のみにする。
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            with suppress(OSError):
                directory.chmod(0o700)
            path = directory / (
                f"{safe_label}-{started:%Y%m%d-%H%M%S-%f}.log")
            fd = os.open(
                path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                with suppress(OSError):
                    os.fchmod(fd, 0o600)
                # 孤立サロゲートを含む断片でも書ける形
                # （\ud83d のような表記）にして残し、生成を落とさない。
                self._file = os.fdopen(
                    fd, "a", encoding="utf-8",
                    errors="backslashreplace")
            except BaseException:
                os.close(fd)
                raise
        except (OSError, UnicodeError):
            self._file = None
            return
        self._write(
            f"# trace_label: {label}\n"
            f"# started_at: {started.isoformat()}\n")

    def _write(self, text):
        if self._file is None:
            return
        try:
            self._file.write(text)
            self._file.flush()
        except (OSError, UnicodeError):
            self.close()

    def write_fragment(self, field, fragment):
        """断片を、フィールド名の見出し付きで追記する。"""
        if isinstance(fragment, str) and fragment:
            self._write(f"\n--- {field} ---\n{fragment}\n")

    def write_body(self, body):
        """非ストリーミングJSON応答の本文と思考を追記する。"""
        try:
            message = body["choices"][0]["message"] or {}
        except (KeyError, IndexError, TypeError):
            return
        if not isinstance(message, dict):
            return
        for field in ("reasoning_content", "content"):
            self.write_fragment(field, message.get(field))

    def close(self):
        if self._file is not None:
            with suppress(OSError, UnicodeError):
                self._file.close()
            self._file = None


def open_trace(label):
    """label に対応する TraceWriter を返す（無ければ無効なもの）。"""
    return TraceWriter(label)


def call_with_trace_label(func, *args, trace_label, **kwargs):
    """trace_label を受け付ける呼び先にだけ渡して呼ぶ。

    既存テストのフェイクには trace_label 引数を受け取らない
    ものが多いため、署名を見て渡し分ける。明示引数も
    **kwargs も無い呼び先には渡さず、従来どおり呼ぶ。
    """
    if _accepts_trace_label(func):
        kwargs["trace_label"] = trace_label
    return func(*args, **kwargs)


def _accepts_trace_label(func):
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False
    return "trace_label" in params or any(
        param.kind is inspect.Parameter.VAR_KEYWORD
        for param in params.values())
