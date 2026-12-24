"""Design token single source of truth (Issue #704, parent #692).

DESIGN.md is the specification and its front matter is the canonical
home of token values (structured, machine-readable). The body explains
which token serves which role; app.css (:root) and the chart palette
in config.py are the implementation and must follow the front matter.

These tests pin that agreement mechanically so the copies cannot
drift apart silently: every colour / radius / shadow / motion token
in the front matter appears in app.css :root with the same value
(and vice versa), the typography steps match the font sizes used in
app.css, and the chart palette matches config.INDUSTRY_PALETTE.
"""
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DESIGN = (REPO_ROOT / "DESIGN.md").read_text(encoding="utf-8")
CSS = (REPO_ROOT / "web" / "app" / "static" / "app.css").read_text(
    encoding="utf-8")

sys.path.insert(0, str(REPO_ROOT / "web"))
from app.config import INDUSTRY_PALETTE  # noqa: E402


def _front_matter():
    """Parse the small YAML subset used by DESIGN.md front matter.

    Top-level keys hold either a scalar, a mapping of scalar values
    (two-space indent), or a list of scalars (``- item``).
    """
    assert DESIGN.startswith("---\n")
    block = DESIGN.split("\n---\n", 1)[0][len("---\n"):]
    data = {}
    current = None
    for line in block.splitlines():
        if not line.strip():
            continue
        if not line.startswith(" "):
            key, _, value = line.partition(":")
            current = key.strip()
            data[current] = value.strip().strip("\"'") if value.strip() \
                else {}
        elif line.strip().startswith("- "):
            if isinstance(data[current], dict) and not data[current]:
                data[current] = []
            data[current].append(line.strip()[2:].strip().strip("\"'"))
        else:
            key, _, value = line.strip().partition(":")
            value = value.strip()
            if value.startswith("["):
                data[current][key.strip()] = [
                    item.strip().strip("\"'")
                    for item in value.strip("[]").split(",")]
            else:
                data[current][key.strip()] = value.strip("\"'")
    return data


FM = _front_matter()


def _norm(value):
    return re.sub(r"\s+", "", value).lower().replace("0.", ".")


def _root_vars():
    m = re.search(r":root\s*\{([^}]*)\}", CSS)
    assert m, "app.css must define tokens in a :root block"
    return {
        name: value.strip()
        for name, value in re.findall(r"(--[\w-]+)\s*:\s*([^;]+);",
                                      m.group(1))
    }


def test_front_matter_has_all_token_categories():
    for category in ("colors", "chart-palette", "typography", "rounded",
                     "spacing", "shadows", "motion"):
        assert category in FM, f"front matter must define {category}"
    # Steps that used to exist only in the body tables / app.css.
    assert FM["typography"]["kpi-label"] == "20px"
    assert FM["typography"]["dialog-title"] == "17px"
    assert FM["spacing"]["header-height"] == "50px"
    assert FM["colors"]["toast-bg"] == "#595959"
    assert FM["colors"]["toast-border"] == "#4d4d4d"
    assert len(FM["chart-palette"]) == 10


def test_colors_match_app_css_root():
    root = _root_vars()
    css_colors = {
        name[len("--color-"):]: value
        for name, value in root.items() if name.startswith("--color-")
    }
    assert set(css_colors) == set(FM["colors"]), (
        "app.css :root colours and front-matter colors must be the "
        f"same set: css-only={set(css_colors) - set(FM['colors'])}, "
        f"fm-only={set(FM['colors']) - set(css_colors)}")
    for name, value in FM["colors"].items():
        assert _norm(css_colors[name]) == _norm(value), name


def test_rounded_shadows_motion_match_app_css_root():
    root = _root_vars()
    expected = {}
    for name, value in FM["rounded"].items():
        expected[f"--radius-{name}"] = value
    for name, value in FM["shadows"].items():
        expected[f"--shadow-{name}"] = value
    for name, value in FM["motion"].items():
        expected[f"--motion-{name}"] = value
    expected["--header-h"] = FM["spacing"]["header-height"]
    for var, value in expected.items():
        assert var in root, f"{var} must be defined in app.css :root"
        assert _norm(root[var]) == _norm(value), var
    # No token variable in :root without a front-matter source.
    known_prefixes = ("--color-", "--radius-", "--shadow-", "--motion-")
    for var in root:
        assert var == "--header-h" or var.startswith(known_prefixes), var


def test_typography_steps_match_app_css():
    sizes = {
        value for key, value in FM["typography"].items()
        if value.endswith("px")
    }
    assert sizes == {"23px", "20px", "18px", "17px", "16px", "14.5px",
                     "14px", "13px"}
    used = set(re.findall(r"font-size:\s*([0-9.]+px)", CSS))
    assert used == sizes
    weights = {FM["typography"]["weight-normal"],
               FM["typography"]["weight-emphasis"]}
    assert set(re.findall(r"font-weight:\s*([0-9]+)", CSS)) <= weights
    assert FM["typography"]["font-family"] in CSS


def test_line_height_token_matches_dialog_body():
    # Issue #718: the line height is 1.6. The dialog body used to
    # carry its own 1.65 in both the DESIGN.md body and app.css,
    # which no token check covered.
    assert FM["typography"]["line-height"] == "1.6"
    m = re.search(r"\.dlg-msg\s*\{([^}]*)\}", CSS)
    assert m, "app.css must define .dlg-msg"
    lh = re.search(r"line-height:\s*([0-9.]+)", m.group(1))
    assert lh and lh.group(1) == FM["typography"]["line-height"]
    body = DESIGN.split("\n---\n", 1)[1]
    assert "1.65" not in body
    assert "1.65" not in CSS


def test_chart_palette_matches_config():
    assert tuple(FM["chart-palette"]) == INDUSTRY_PALETTE


def test_body_tables_carry_roles_not_values():
    body = DESIGN.split("\n---\n", 1)[1]
    # Colour values live only in the front matter.
    assert not re.search(r"#[0-9a-fA-F]{6}\b", body), (
        "hex colour values must not be repeated in the DESIGN.md body")
    section3 = body.split("## 3. タイポグラフィ", 1)[1].split("\n## ", 1)[0]
    for token in ("kpi-value", "kpi-label", "heading", "dialog-title",
                  "base", "table", "note", "small"):
        assert token in section3, f"section 3 must tie {token} to a role"
    assert not re.search(r"\|\s*[0-9.]+px\s*\|", section3), (
        "section 3 table must list tokens and roles, not sizes")
