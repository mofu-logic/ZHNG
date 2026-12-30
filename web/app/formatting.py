"""表示整形（数値とテキスト）と Jinja フィルタ。

画面に表示する値の整形はここに集約する。純粋関数だけからなり、
DB や HTTP には依存しない。
"""
import re


def fnum(v):
    return None if v is None else float(v)


def fmt_price(v):
    if v is None:
        return "―"
    v = float(v)
    s = f"{v:,.2f}".rstrip("0").rstrip(".")
    return s


def fmt_yen(v):
    if v is None:
        return "―"
    v = float(v)
    if v == int(v):
        return f"{int(v):,}"
    return f"{v:,.1f}"


def fmt_yen_as_man(v):
    """円を万円の数値表示にする（小数1桁、四捨五入）。

    公的年金の年額換算の添え書き（180万円／年）用。末尾の
    「.0」は落とす。
    """
    if v is None:
        return "―"
    man = int(float(v) / 1000 + 0.5) / 10
    if man == int(man):
        return f"{int(man):,}"
    return f"{man:,.1f}"


def fmt_signed(v):
    if v is None:
        return "―"
    v = float(v)
    sign = "+" if v > 0 else ""
    return sign + fmt_yen(v)


def fmt_pct(v):
    if v is None:
        return "―"
    return f"{float(v) * 100:.2f}%"


def fmt_pct_value(v):
    """Format a value that is already in percent units (e.g. snapshot yields)."""
    if v is None:
        return "―"
    return f"{float(v):.2f}%"


def fmt_pct_signed(v):
    if v is None:
        return "―"
    v = float(v)
    return ("+" if v > 0 else "") + f"{v:.2f}%"


def round_half_up(v):
    return int(v + 0.5)


# 句点の直後に来る閉じ括弧・引用符。改行はその後ろに入れる。
_SENTENCE_CLOSERS = "」』）)】〕〉》]｝}”’\"'"
# 閉じ括弧の後に来ると文が続いている助詞・読点。この場合は改行しない
# （例：「割安です。」と評価しました。）。
_SENTENCE_CONTINUATIONS = "とはがをにでもやの、"
_SENTENCE_END_RE = re.compile(
    r"(。+[" + re.escape(_SENTENCE_CLOSERS) + r"]*)"
    r"([ \t　]*)"
    r"(\r?\n|$|[" + _SENTENCE_CONTINUATIONS + r"])?"
)


def break_sentences(text):
    """句点「。」ごとに改行を入れた表示用テキストを返す（#757）。

    AIスクリーニングの理由ポップアップ専用の表示変換で、元の
    テキスト自体は変えない。規則:
    - 句点（連続する場合はまとめて）の後ろで改行する。閉じ括弧・
      引用符が続く場合はその後ろで改行するが、助詞で文が続く
      場合（「。」と…）は改行しない。
    - もともと改行がある場合はそのまま残し、二重に増やさない。
    - 末尾の句点の後には改行を入れない。
    - 句点の後の空白は改行に置き換える（行頭に空白を残さない）。
    実行中の動的更新（ai_screening.html の breakSentences）も
    同じ規則で変換する。
    """
    if not text:
        return ""

    def _replace(m):
        # 既存の改行・末尾・助詞での継続はそのまま残す。
        if m.group(3) is not None:
            return m.group(0)
        return m.group(1) + "\n"

    return _SENTENCE_END_RE.sub(_replace, text)


def register_jinja_filters(env):
    """このモジュールの整形関数を Jinja フィルタとして登録する。

    main.py が Jinja2Templates を作った直後に呼ぶこと。
    フィルタ名と対応関数の組み合わせは従来どおり。
    """
    env.filters["pctv"] = fmt_pct_value
    env.filters["pcts"] = fmt_pct_signed
    env.filters["signed2"] = lambda v: (
        "" if v is None else ("+" if float(v) > 0 else "") + fmt_price(v)
    )
    env.filters["price"] = fmt_price
    env.filters["yen"] = fmt_yen
    env.filters["man"] = fmt_yen_as_man
    env.filters["signed"] = fmt_signed
    env.filters["pct"] = fmt_pct
    env.filters["sentence_breaks"] = break_sentences
