"""AI設定のドメインロジック（Issue #75 第1段）。

接続設定の定数と実効値、スキルのフロントマター解析、API応答への
変換（APIキーを含めない）を置く。HTTP・DB の扱いは
routes/ai_settings.py 側にある。
"""

# AIモデル接続のタイムアウト（秒）の既定値と入力範囲。入力検証・
# 設定画面の入力欄（min／max／初期値とヒント文）・実行時の
# フォールバックはこの定数を引く（固定文言で複写しない）。
# DB列の既定値はマイグレーション側で持つ。
DEFAULT_TIMEOUT_SECONDS = 600
TIMEOUT_SECONDS_MIN = 10
TIMEOUT_SECONDS_MAX = 3600

# サンプリングパラメータ（生成パラメータ、Issue #416）の項目名。
# 接続ごとに任意設定し、未設定（NULL）の項目は相談リクエストに
# 含めない。入力範囲の検証は routes/ai_settings.py の入力モデル、
# DB列はマイグレーション側で持つ。
SAMPLING_PARAM_NAMES = (
    "temperature", "top_p", "top_k", "repeat_penalty")

# top_k（候補の数）の上限。入力検証・設定画面の入力欄（max と
# ヒント文）はこの定数を正とし、固定文言で複写しない。一般的な
# 既定値（llama.cpp 系・Ollama の 40 程度）や API 側の上限
# （500 程度）を十分に上回り、それ以上は候補を絞る意味がほぼ
# 無い（無効化は 0・空欄で表せる）ため 1000 とする。DB の
# integer 範囲にも収まり、範囲超の値が保存時の未処理例外に
# ならず入力検証で拒否される。
TOP_K_MAX = 1000

# 通常フェーズのツール往復上限（Issue #424）。接続ごとに任意設定し、
# 空欄（NULL）は既定値を使う。既定値・入力範囲の正はここに置き、
# 入力検証・設定画面の入力欄（min／max とヒント文）・実行時の
# フォールバックはこの定数を引く（固定文言で複写しない）。
# 最終フェーズ（calculate のみ）の上限は別物で、ここでは扱わない。
DEFAULT_MAX_TOOL_ROUNDS = 10
MAX_TOOL_ROUNDS_MIN = 1
MAX_TOOL_ROUNDS_MAX = 50


def effective_max_tool_rounds(value, default=DEFAULT_MAX_TOOL_ROUNDS):
    """実際に使う往復上限。未設定なら既定値を返す。"""
    return value if value is not None else default


def sampling_params(row):
    """接続行／相談行から生成パラメータ4項目を dict で引く。

    未設定の項目は None。列が無い行（移行前の控え等）でも
    None として扱えるよう .get で引く。
    """
    return {name: row.get(name) for name in SAMPLING_PARAM_NAMES}


def _split_skill_frontmatter(markdown):
    """先頭のフロントマターを (項目dict, 本文) に分ける。

    フロントマターが無い、閉じていない、または name が無い／空の
    場合は ValueError。本文は閉じの区切りの次の行からそのまま
    （改行形式も含め）返す。
    """
    if not markdown or not markdown.strip():
        raise ValueError(
            "フロントマター（frontmatter）に name（名前）がありません:"
            "先頭に --- で囲んだフロントマターを付け、name を指定してください"
        )
    lines = markdown.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        raise ValueError(
            "フロントマター（frontmatter）がありません:"
            "先頭に --- で囲んだフロントマターを付け、name を指定してください"
        )
    fields = {}
    body = None
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            body = "".join(lines[index + 1:])
            break
        if ":" in line:
            key, value = line.split(":", 1)
            fields[key.strip()] = value.strip().strip('"').strip("'")
    if body is None:
        raise ValueError(
            "フロントマター（frontmatter）が閉じていません:"
            "--- で囲み、name を指定してください"
        )
    if not (fields.get("name") or "").strip():
        raise ValueError(
            "フロントマター（frontmatter）に name（名前）がありません:"
            "name を指定してください"
        )
    return fields, body


def parse_skill_frontmatter(markdown):
    """Markdown 先頭のフロントマターから (name, description) を引く。

    フロントマターが無い、または name が無い／空の場合は ValueError。
    """
    fields, _body = _split_skill_frontmatter(markdown)
    name = (fields.get("name") or "").strip()
    return name, (fields.get("description") or "").strip()


def strip_skill_frontmatter(markdown):
    """モデルへ渡す文面用に、先頭のフロントマターを取り除く。

    フロントマターは人間がスキルを選ぶための情報（name／
    description）であり、保存形式と画面表示はそのままに、モデルへ
    渡す組み立てでだけ除去する（Issue #830）。認識できる
    フロントマター（name があるもの）だけを取り除き、無い文面・
    閉じていない文面・name の無い区切りブロックは、本文を
    失わないようそのまま返す。除去後に残る本文先頭の空行は落とす。
    """
    if not markdown:
        return markdown
    try:
        _fields, body = _split_skill_frontmatter(markdown)
    except ValueError:
        return markdown
    lines = body.splitlines(keepends=True)
    while lines and not lines[0].strip():
        lines.pop(0)
    return "".join(lines)


def connection_out(row):
    """接続行を応答用 dict にする。APIキーの値は決して含めない。"""
    timeout = row.get("timeout_seconds")
    return {
        "id": row["id"],
        "name": row["name"],
        "endpoint": row["endpoint"],
        "model": row["model"],
        "api_key_set": row["api_key"] is not None and row["api_key"] != "",
        "timeout_seconds": (
            timeout if timeout is not None else DEFAULT_TIMEOUT_SECONDS
        ),
        "tools_enabled": bool(row.get("tools_enabled")),
        # 空欄（未設定）は null で返す。実効値（既定文・既定上限）は
        # 相談の実行時に決める（Issue #424）。旧既定文で保存された
        # 既存接続も未設定として返す（Issue #425）。
        "max_tool_rounds": row.get("max_tool_rounds"),
        **sampling_params(row),
    }


def skill_out(row, include_body=False):
    name, description = parse_skill_frontmatter(row["markdown"])
    out = {"id": row["id"], "name": name, "description": description}
    if include_body:
        out["markdown"] = row["markdown"]
    return out


def request_template_out(row):
    return {"id": row["id"], "name": row["name"], "body": row["body"]}
