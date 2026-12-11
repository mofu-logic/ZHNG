"""AI相談 web_fetch の自動取得禁止サイト拒否リスト（Issue #429）。

利用規約でスクレイピング等の自動取得を禁止しているサイトへは、
web_fetch（自動化ツールによる取得）で取りに行かない。拒否対象の
ドメイン（サブドメイン含む）と、その根拠（規約の所在）のメモを
ここに一覧として置く。対象を増やすときは規約を確認し、根拠メモを
添えて1行足す（設定化はしない。規約判断を伴う変更であり、利用者が
画面から切り替える類のものではないため、コードの定数として
レビューを通す形にする）。

SSRF対策（ai_tools._validate_public_url）とは関心事が違うため
判定はこのモジュールに分け、呼び出しは取得前の検証ゲート
（初回URLとリダイレクト先の両方を通る場所）から行う。これにより
リダイレクトで対象ドメインへ遷移する場合も、遷移先へ取得を
出さずに拒否できる。
"""
# 拒否対象ドメイン -> 根拠（規約の所在）。
# 判定はドメインそのものと、そのサブドメインに限る
# （類似ドメインや親・兄弟ドメインは対象外）。
BLOCKED_FETCH_DOMAINS = {
    # IRBANK利用規約 第9条第2項（自動化手段によるデータ取得の禁止）・
    # 第13条第6号。https://corp.irbank.net/en/terms/
    # （英語版は参考訳で、日本語版が正文）
    "irbank.net": "IRBANK利用規約第9条第2項・第13条第6号",
    # 株探のヘルプに自動取得の禁止が明記されている（Issue #429で確認）。
    # 利用規約: https://info.kabutan.com/en/terms-general/
    "kabutan.jp": "株探ヘルプ・利用規約（運営はミンカブ・ジ・インフォノイド）",
    # EDINET DB利用規約に、edinetdb.jp / edinetdb.com 等の
    # ウェブサイトへのプログラム的アクセス（スクレイピング・
    # クローリング含む）の禁止が明記されている。
    # https://edinetdb.com/legal/terms
    "edinetdb.jp": "EDINET DB利用規約",
    "edinetdb.com": "EDINET DB利用規約",
    # 二次利用ガイドラインに、事前の同意なく自動化・機械化された
    # アクセス（スクレイピング含む）によるコンテンツ利用は
    # 認められない旨が明記されている。
    # https://www.buffett-code.com/secondary_use_guideline.html
    "buffett-code.com": "バフェットコード二次利用ガイドライン",
    # みんかぶ利用規約 第7条（18）（スクレイピング等により機械的に
    # 取得する行為の禁止。運営は株探と同じミンカブ・ジ・インフォノイド）。
    # Issue #429の規約確認で対象と判断した。
    "minkabu.jp": "みんかぶ利用規約第7条（18）",
    # Yahoo!ファイナンス ヘルプ「掲載情報の自動取得（スクレイピング）
    # は禁止」と、LINEヤフー共通利用規約（BOT等の技術的手段による
    # サービスの不正な操作の禁止）。Issue #429の規約確認で対象と
    # 判断した。親の yahoo.co.jp や兄弟の news.yahoo.co.jp は
    # 対象に含めない。
    "finance.yahoo.co.jp": "Yahoo!ファイナンス ヘルプ・LINEヤフー共通利用規約",
    # 日経コンテンツ利用規定 第3条禁止行為（2）（ウェブスクレイピング・
    # クローリング・ボット等自動化された手段による取得の禁止）と
    # （5）（生成AIの参照用目的での取得・保存の禁止）。
    # https://www.nikkei.com/info/copyright.html
    "nikkei.com": "日経コンテンツ利用規定第3条（2）・（5）",
}


# IDNAのラベル区切り文字。httpx・実DNSはこれらを "." と同じに
# 扱って本来のドメインへ接続するため、照合前に "." へ寄せる
# （寄せないと区切り文字の置き換えで拒否を迂回できる）。
_IDNA_LABEL_SEPARATORS = str.maketrans({
    "\u3002": ".",  # 。
    "\uff0e": ".",  # ．
    "\uff61": ".",  # ｡
})


def _blocked_domain(host):
    """ホストが拒否対象なら該当ドメインを、そうでなければ None を返す。

    大文字・末尾ドット・IDNAのラベル区切り文字（U+3002／
    U+FF0E／U+FF61）の表記揺れを吸収する。
    """
    normalized = host.lower().translate(
        _IDNA_LABEL_SEPARATORS).rstrip(".")
    for domain in BLOCKED_FETCH_DOMAINS:
        if normalized == domain or normalized.endswith("." + domain):
            return domain
    return None


def validate_fetch_not_blocked(host):
    """拒否対象ドメインへの取得を、理由付きで拒否する。

    host は呼び出し側がURLから取り出したホスト名（ポート・
    userinfo 除去済み）。対象外では何もしない。拒否は既存の
    取得失敗・SSRF拒否と同じく ValueError で伝え、呼び出し側が
    ツール結果の文字列と失敗ログ（ai_tool.web_fetch）に変換する。
    """
    domain = _blocked_domain(host)
    if domain is None:
        return
    raise ValueError(
        f"取得が拒否されました: {domain} は利用規約で自動取得"
        "（スクレイピング等）が禁止されているため取得できません。"
        "公式開示（決算短信・適時開示・有価証券報告書など）や"
        "企業の公式IR資料など、代替の情報源から取得してください")
