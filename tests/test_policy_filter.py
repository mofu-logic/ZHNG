"""Dashboard policy filter: checkboxes with any/all matching.

Issue #109. Agreed spec (this file is the executable form of it;
the implementation does not exist yet):

1. The holdings list's policy filter stops being a single-choice
   <select id="f-policy"> of whole saved strings. It becomes the
   shared policy-checkbox component (DESIGN.md 「方針チェック
   ボックス」): the checkboxes are built by base.html's shared
   buildPolicyChecks into a container with id="f-policy-checks",
   and dashboard.html keeps no POLICY_PARTS definition of its own
   (definition / generation live only in base.html).
2. Layout is two rows inside the filter area: the first row is the
   「一致」 radio group (name="f-policy-match", values "any" /
   "all", labelled いずれか / すべて, いずれか selected by
   default); the second row is the policy checkboxes container.
3. Matching is per part, not by equality of the saved string: a
   row's policy (data-policy) is split on '・' and compared with
   the checked parts.
   - いずれか (any): show the row when it contains at least one
     checked part.
   - すべて (all): show the row only when it contains every
     checked part.
   - A row with an empty policy is hidden under both modes as
     soon as one box is checked (it contains no part).
   - With no box checked there is no policy filtering at all.
   Truth table (row policy / checked / mode -> shown):
     配当・優待 / {配当} / any -> shown
     配当・優待 / {配当} / all -> shown
     配当・優待 / {配当, 値上がり} / any -> shown
     配当・優待 / {配当, 値上がり} / all -> hidden
     値上がり / {配当} / any -> hidden
     (empty) / {配当} / any -> hidden
     (empty) / {配当} / all -> hidden
     anything / {} / any|all -> shown (no filtering)
4. The other filters (search / account / pnl / yield) and the
   shown-count display (f-count, 「N 件表示」) keep working
   together with the policy filter, and changing a policy
   checkbox or the match radios re-runs the filter.

Script-order guard (#120 regression): base.html defines
buildPolicyChecks in its trailing script, which runs AFTER the
content block. dashboard.html must therefore not call it at the
top level of its own scripts; the call is deferred inside a
DOMContentLoaded handler (by then the shared script has run).

What static tests cannot pin: the JS matching itself cannot be
executed without a browser, so -- following
test_policy_parts_common.py / test_history_columns.py -- the
filter logic is pinned by its fragments (split on '・', some /
every over the parts, no whole-string equality) plus the
rendered structure. Actually ticking boxes and watching rows
hide is for the screenshot / e2e check in the PR pipeline.

Red / Green against the pre-change code:

- Red: the policy <select> is gone; buildPolicyChecks is used
  (deferred) with no POLICY_PARTS duplicate; the match radios
  and the checks container render, radios first; applyFilter
  splits data-policy on '・' and matches with some/every under
  a checked-count guard instead of `!==` on the whole string.
- Green (regression pins, already true today and kept so): the
  rows carry data-policy verbatim; the other filter controls,
  the f-count text and stripe() wiring stay as they are.
"""
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DASHBOARD_TEMPLATE = (
    REPO_ROOT / "web" / "app" / "templates" / "dashboard.html"
)

POLICY_PARTS = ["値上がり", "配当", "優待"]

ROUTE_PY = (
    REPO_ROOT / "web" / "app" / "routes" / "pages" / "dashboard.py"
)


def _route_src():
    return ROUTE_PY.read_text(encoding="utf-8")

DEF_RE = re.compile(r"POLICY_PARTS\s*=\s*\[")


def _src():
    return DASHBOARD_TEMPLATE.read_text(encoding="utf-8")


def _scripts(source):
    return re.findall(r"<script>(.*?)</script>", source, re.S | re.IGNORECASE)


def _filter_script(source):
    """The dashboard script block that defines applyFilter."""
    for script in _scripts(source):
        if "function applyFilter" in script:
            return script
    raise AssertionError("dashboard script with applyFilter not found")


def _apply_filter_body(source):
    script = _filter_script(source)
    start = script.index("function applyFilter")
    return script[start:]


# ------------------------------------------- shared component, no copies


def test_dashboard_has_no_policy_select():
    src = _src()
    assert not re.search(r'<select[^>]*id="f-policy"', src), (
        "the policy filter must no longer be a single-choice "
        "<select id=\"f-policy\">; it becomes checkboxes"
    )


def test_dashboard_uses_shared_build_policy_checks():
    src = _src()
    assert "buildPolicyChecks(" in src, (
        "dashboard.html must build the policy filter checkboxes "
        "with the shared buildPolicyChecks from base.html"
    )
    assert "f-policy-checks" in src, (
        "the checkboxes must be built into the container with "
        "id=\"f-policy-checks\""
    )


def test_dashboard_does_not_duplicate_policy_parts():
    src = _src()
    assert not DEF_RE.search(src), (
        "dashboard.html must not define POLICY_PARTS itself; the "
        "definition lives only in base.html (DESIGN.md: 方針"
        "チェックボックス)"
    )
    for part in POLICY_PARTS:
        # The parts may be named in prose/labels elsewhere, but the
        # canonical list literal must not be spelled out again.
        assert f"'{part}'" not in src or "POLICY_PARTS" in src
    assert "['値上がり', '配当', '優待']" not in src


def test_dashboard_does_not_call_build_policy_checks_at_top_level():
    # #120 regression: base.html's shared script runs after the
    # content block, so a top-level call here raises
    # "buildPolicyChecks is not defined" and kills the script.
    depths = []
    for script in _scripts(_src()):
        depth = 0
        i = 0
        needle = "buildPolicyChecks("
        while i < len(script):
            if script.startswith(needle, i):
                depths.append(depth)
                i += len(needle)
                continue
            ch = script[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            i += 1
    assert depths, "dashboard.html must call buildPolicyChecks"
    assert all(d >= 1 for d in depths), (
        "buildPolicyChecks must not be called at top level of a "
        f"dashboard.html script (depths={depths}); defer it "
        "inside a DOMContentLoaded handler"
    )


def test_build_policy_checks_call_is_deferred_to_domcontentloaded():
    for script in _scripts(_src()):
        if "buildPolicyChecks(" not in script:
            continue
        assert "DOMContentLoaded" in script, (
            "the script that builds the policy filter checkboxes "
            "must defer the call to a DOMContentLoaded handler: "
            "base.html defines buildPolicyChecks only in its "
            "trailing script, after the content block"
        )
        assert script.index("DOMContentLoaded") < script.index(
            "buildPolicyChecks("
        )
        return
    raise AssertionError("no dashboard script calls buildPolicyChecks")


# ------------------------------------------------------- filter logic


def test_filter_splits_row_policy_into_parts():
    # #262 単位Dで方針の照合はサーバ側（DB）へ移った: 行の方針を
    # '・' で部分に分けて照合する処理はルート側の SQL にある。
    route = _route_src()
    assert "string_to_array" in route and "'・'" in route, (
        "the server-side filter must split the row's saved policy "
        "on '・' and match per part, not compare the whole string"
    )



def test_filter_matches_any_and_all_over_parts():
    body = _apply_filter_body(_src())
    # 選択した部分は policy パラメータとして繰り返し送り、
    # 照合方式は policy_match で送る。
    assert "params.append('policy'" in body, (
        "checked policy parts must be sent as repeated policy "
        "parameters to the server-side filter"
    )
    assert "policy_match" in body and "f-policy-match" in body, (
        "the filter must send the 一致 radio group "
        "(name=\"f-policy-match\") value as policy_match"
    )
    route = _route_src()
    # any は配列の重なり (&&)、all は包含 (@>) で部分照合する。
    assert "&&" in route and "@>" in route, (
        "server-side matching: any = overlap, all = containment "
        "over the split policy parts"
    )



def test_filter_does_not_compare_whole_policy_string():
    body = _apply_filter_body(_src())
    assert "dataset.policy !==" not in body
    assert "dataset.policy ===" not in body
    assert "fp.value" not in body, (
        "the old select-based comparison (fp.value against the "
        "whole saved string) must be gone"
    )


def test_filter_with_no_box_checked_disables_policy_filtering():
    body = _apply_filter_body(_src())
    assert "policyChecks.filter(c => c.checked)" in body, (
        "only checked boxes are sent as policy parameters: with "
        "none checked no policy parameter is sent at all"
    )
    route = _route_src()
    assert re.search(r"if policies:", route), (
        "the server must apply the policy condition only when at "
        "least one part was sent (no check = no policy filtering, "
        "an empty-policy row also stays visible then)"
    )



def test_filter_reruns_when_policy_controls_change():
    src = _src()
    assert re.search(
        r"(f-policy-checks|f-policy-match|policyChecks)[\s\S]{0,300}"
        r"addEventListener\('(input|change)', applyFilter\)",
        src,
    ) or re.search(
        r"\[.*(f-policy|policyChecks)[\s\S]{0,200}\]\s*\.forEach\("
        r"\s*el => el\.addEventListener\('(input|change)', "
        r"applyFilter\)\)",
        src,
    ), (
        "changing a policy checkbox or the 一致 radios must "
        "re-run applyFilter (listener wiring for the new controls)"
    )


# ------------------------------------------------- rendered structure


def _seed_policy_holding(db, code, name, policy):
    from conftest import seed_stock_holding

    seed_stock_holding(db, code=code, name=name)
    if policy is not None:
        db.execute(
            "INSERT INTO stock_judgments(code, policy) VALUES (%s, %s)"
            " ON CONFLICT(code) DO UPDATE SET policy = EXCLUDED.policy",
            (code, policy),
        )
        db.commit()


def test_dashboard_renders_no_policy_select(client, db):
    from conftest import seed_settings

    seed_settings(db)
    page = client.get("/").text
    assert not re.search(r'<select[^>]*id="f-policy"', page)
    assert 'id="f-policy-checks"' in page, (
        "the rendered page must carry the container the shared "
        "buildPolicyChecks fills with the policy checkboxes"
    )


def test_dashboard_renders_match_radios_any_default(client, db):
    from conftest import seed_settings

    seed_settings(db)
    page = client.get("/").text
    radios = re.findall(
        r'<input[^>]*type="radio"[^>]*>', page
    )
    match_radios = [r for r in radios if 'name="f-policy-match"' in r]
    assert len(match_radios) == 2, (
        "the 選び方 group must be two radios named f-policy-match; "
        f"got {match_radios!r}"
    )
    values = sorted(
        re.search(r'value="([^"]*)"', r).group(1) for r in match_radios
    )
    assert values == ["all", "any"]
    checked = [r for r in match_radios if "checked" in r]
    assert len(checked) == 1
    assert 'value="any"' in checked[0], (
        "いずれか (any) is the default match mode"
    )
    # Labels: 選び方 heading plus いずれか / すべて next to the radios.
    filters = page[page.index('class="filters"'):page.index('id="holdings"')]
    assert "選び方" in filters
    assert "いずれか" in filters
    assert "すべて" in filters


def test_dashboard_match_row_comes_before_checks_row(client, db):
    from conftest import seed_settings

    seed_settings(db)
    page = client.get("/").text
    filters = page[page.index('class="filters"'):page.index('id="holdings"')]
    assert filters.index("選び方") < filters.index('id="f-policy-checks"'), (
        "two-row layout: first row is the 選び方 radios, second row "
        "is the policy checkboxes"
    )
    assert filters.index('name="f-policy-match"') < filters.index(
        'id="f-policy-checks"'
    )


def test_dashboard_rows_carry_policy_verbatim(client, db):
    # Regression pin: the saved policy string is rendered verbatim
    # in the row's policy cell, empty when unset. (Before #262 the
    # string travelled in data-policy for the client-side match;
    # the match itself is now server-side and pinned by
    # test_dashboard_server_filter_sort_262.py.)
    from conftest import seed_settings

    seed_settings(db)
    _seed_policy_holding(db, "1111", "銘柄甲", "配当・優待")
    _seed_policy_holding(db, "2222", "銘柄乙", "値上がり")
    _seed_policy_holding(db, "3333", "銘柄丙", None)
    page = client.get("/").text
    cells = re.findall(r'<td class="nowrap">([^<]*)</td>', page)
    assert "配当・優待" in cells and "値上がり" in cells, cells



def test_other_filters_and_count_still_wired(client, db):
    # Regression pin: search / account / pnl / yield filters and
    # the f-count display keep working alongside the policy filter.
    # Since #262 they are sent to /holdings/rows and the count
    # follows the returned rows with the standard wording.
    from conftest import seed_settings

    seed_settings(db)
    page = client.get("/").text
    for element_id in (
        "f-q", "f-account", "f-pnl", "f-yield", "f-yield-max",
        "f-yield-type", "f-count",
    ):
        assert f'id="{element_id}"' in page, element_id
    body = _apply_filter_body(page)
    for fragment in ("params.set('q'", "params.set('account'",
                     "params.set('pnl'", "params.set('yield_type'",
                     "'/holdings/rows"):
        assert fragment in body, fragment
    assert "'データ数：' + count + '件'" in body, (
        "the count must follow the returned row count with the "
        "standard wording 「データ数：〇〇件」"
    )
    assert "stripe()" in page
