"""業種別集計のサービス層（業種名の正規化・内訳・色）。

core/benefits.py から切り出した（Issue #441）。関数は接続済みの
conn を受け取り、呼び出し側がコミットする。
"""

import colorsys

from app.config import (
    INDUSTRY_ALIASES,
    INDUSTRY_PALETTE,
    REIT_INDUSTRY,
    TSE_INDUSTRIES,
    UNCLASSIFIED_INDUSTRY,
)


def normalize_industry(raw):
    """The industry name a fetched value groups under.

    A code whose industry has not been fetched yet (None) groups
    under 「未分類」. Known fetched variants are unified to the
    official TSE name through INDUSTRY_ALIASES, so codes carrying
    different spellings of the same industry merge; any other value
    is used as-is.
    """
    if raw is None:
        return UNCLASSIFIED_INDUSTRY
    return INDUSTRY_ALIASES.get(raw, raw)


def industry_breakdown(conn):
    """Holdings grouped by industry, for the summary stacked bar chart.

    One row per industry as a dict with keys "industry", "value",
    "count" and "stocks": value is the sum over holding rows of
    latest price x shares, count is the number of holding rows
    (code x account type), and stocks is one dict per holding row
    with keys "code", "name", "value" and "account_type" (that
    row's latest price x shares; 0 when no price has been
    fetched). Rows of the same code sit next to each other: codes
    are ordered by their total value (the sum of the code's rows)
    descending, and rows inside one code are ordered by their own
    value descending, so the chart can stack one segment per
    holding row. The latest price is the newest price_points row,
    the same source the dashboard treats as the current price.
    Industry names are normalized first (see normalize_industry),
    so variant spellings merge into the official name; a code with
    no fetched price contributes 0 to the value and still counts
    as one holding row. Rows are ordered by value descending so
    the largest industry comes first.
    """
    rows = conn.execute(
        """
        WITH latest AS (
          SELECT DISTINCT ON (code) code, price
          FROM price_points ORDER BY code, captured_at DESC
        )
        SELECT s.code AS code,
               s.name AS name,
               s.industry AS industry,
               h.account_type AS account_type,
               h.shares AS shares,
               l.price AS price
        FROM holdings h
        JOIN stocks s ON s.code = h.code
        LEFT JOIN latest l ON l.code = h.code
        """
    ).fetchall()
    groups = {}
    for r in rows:
        name = normalize_industry(r["industry"])
        price = float(r["price"]) if r["price"] is not None else 0.0
        value = price * r["shares"]
        group = groups.setdefault(
            name, dict(industry=name, value=0.0, count=0, stocks=[])
        )
        group["value"] += value
        group["count"] += 1
        group["stocks"].append(
            dict(code=r["code"], name=r["name"], value=value,
                 account_type=r["account_type"])
        )
    result = list(groups.values())
    for group in result:
        code_totals = {}
        for s in group["stocks"]:
            code_totals[s["code"]] = code_totals.get(s["code"], 0.0) + s["value"]

        def row_order(stock):
            # Codes first, by their total value descending (code
            # ascending breaks ties); then the rows of one code by
            # their own value descending (account type ascending
            # breaks ties), so rows of one code stay together.
            return (-code_totals[stock["code"]], stock["code"],
                    -stock["value"], stock["account_type"])

        group["stocks"].sort(key=row_order)
    result.sort(key=lambda d: (-d["value"], d["industry"]))
    return result


def industry_shades(base_color, count):
    """A deterministic shade sequence derived from one base color.

    Returns ``count`` hex colors for the segments of one industry's
    bar: the first color is ``base_color`` itself (the darkest, for
    the largest segment) and each following color is strictly
    lighter than the previous one (HLS lightness increases
    monotonically toward a fixed ceiling, so the sequence does not
    depend on ``count`` for its first color). ``count`` of 0
    returns an empty list.
    """
    if count <= 0:
        return []
    shades = [base_color]
    r, g, b = (int(base_color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    hue, lightness, saturation = colorsys.rgb_to_hls(r, g, b)
    ceiling = 0.88 if lightness < 0.88 else 0.97
    for i in range(1, count):
        step_lightness = lightness + (ceiling - lightness) * i / count
        sr, sg, sb = colorsys.hls_to_rgb(hue, step_lightness, saturation)
        shades.append(
            "#%02x%02x%02x" % (
                round(sr * 255), round(sg * 255), round(sb * 255)
            )
        )
    return shades


def industry_colors(industries):
    """Fixed colors for industry names, parallel to the input.

    The color is decided by the industry's position in the canonical
    order -- the TSE 33 in official order, then 「REIT」 in its fixed
    slot, then any other values outside the list sorted by name, and
    「未分類」 last -- cycling the DESIGN.md palette by position.
    Positions do not depend on which industries are held, so an
    industry keeps its color no matter how the portfolio changes.
    """
    unlisted = sorted(
        name
        for name in set(industries)
        if name not in TSE_INDUSTRIES
        and name not in (REIT_INDUSTRY, UNCLASSIFIED_INDUSTRY)
    )

    def position(name):
        if name in TSE_INDUSTRIES:
            return TSE_INDUSTRIES.index(name)
        if name == REIT_INDUSTRY:
            return len(TSE_INDUSTRIES)
        if name == UNCLASSIFIED_INDUSTRY:
            return len(TSE_INDUSTRIES) + 1 + len(unlisted)
        return len(TSE_INDUSTRIES) + 1 + unlisted.index(name)

    return [
        INDUSTRY_PALETTE[position(name) % len(INDUSTRY_PALETTE)]
        for name in industries
    ]
