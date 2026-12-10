"""AI設定のドメインロジック（Issue #75 第1段）。

スキルのフロントマター解析と、API応答への変換（APIキーを含めない）
だけを置く。HTTP・DB の扱いは routes/ai_settings.py 側にある。
"""

# AIモデル接続のタイムアウト（秒）の既定値。入力の範囲（10〜3600）と
# DB列の既定値はそれぞれ検証・マイグレーション側で持ち、Python側の
# 既定値はこの定数を正とする。
DEFAULT_TIMEOUT_SECONDS = 600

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


def sampling_params(row):
    """接続行／相談行から生成パラメータ4項目を dict で引く。

    未設定の項目は None。列が無い行（移行前の控え等）でも
    None として扱えるよう .get で引く。
    """
    return {name: row.get(name) for name in SAMPLING_PARAM_NAMES}


def parse_skill_frontmatter(markdown):
    """Markdown 先頭のフロントマターから (name, description) を引く。

    フロントマターが無い、または name が無い／空の場合は ValueError。
    """
    if not markdown or not markdown.strip():
        raise ValueError(
            "フロントマター（frontmatter）に name（名前）がありません:"
            "先頭に --- で囲んだフロントマターを付け、name を指定してください"
        )
    lines = markdown.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError(
            "フロントマター（frontmatter）がありません:"
            "先頭に --- で囲んだフロントマターを付け、name を指定してください"
        )
    fields = {}
    closed = False
    for line in lines[1:]:
        if line.strip() == "---":
            closed = True
            break
        if ":" in line:
            key, value = line.split(":", 1)
            fields[key.strip()] = value.strip().strip('"').strip("'")
    if not closed:
        raise ValueError(
            "フロントマター（frontmatter）が閉じていません:"
            "--- で囲み、name を指定してください"
        )
    name = (fields.get("name") or "").strip()
    if not name:
        raise ValueError(
            "フロントマター（frontmatter）に name（名前）がありません:"
            "name を指定してください"
        )
    return name, (fields.get("description") or "").strip()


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
