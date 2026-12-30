"""License and third-party notices stay in place (Issue #873).

The repository is licensed under AGPL-3.0-or-later. The vendored
third-party files under web/app/static keep their own licenses
(Chart.js and KaTeX: MIT, KaTeX fonts: SIL OFL 1.1), so their
copyright and license texts must travel with the repository.
These tests pin that agreement mechanically: if a vendored file is
updated or a notice is dropped, the mismatch fails here instead of
drifting silently.
"""
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _read(name):
    path = REPO_ROOT / name
    assert path.is_file(), f"{name} が無い"
    return path.read_text(encoding="utf-8")


def test_license_is_agpl_v3_text():
    text = _read("LICENSE")
    assert "GNU AFFERO GENERAL PUBLIC LICENSE" in text
    assert "Version 3, 19 November 2007" in text
    # Section 13 is what distinguishes AGPL from GPL: network use.
    assert "Remote Network Interaction" in text


def test_readme_states_agpl_or_later_and_contribution_terms():
    readme = _read("README.md")
    assert "AGPL-3.0-or-later" in readme
    assert "THIRD-PARTY-NOTICES.md" in readme
    # Contributions are offered under the same license.
    assert "投稿" in readme and "AGPL-3.0-or-later" in readme


def test_third_party_notices_cover_vendored_files():
    notices = _read("THIRD-PARTY-NOTICES.md")
    # Chart.js 4.4.7 (MIT), vendored as a single UMD bundle.
    assert "Chart.js" in notices and "4.4.7" in notices
    assert "Copyright (c) 2014-2024 Chart.js Contributors" in notices
    # The UMD bundle also embeds @kurkle/color 0.3.2 (MIT).
    assert "@kurkle/color" in notices and "0.3.2" in notices
    assert "Jukka Kurkela" in notices
    # KaTeX 0.19.1 (MIT) and its fonts (SIL OFL 1.1).
    assert "KaTeX" in notices and "0.19.1" in notices
    assert "Copyright (c) 2013-2020 Khan Academy" in notices
    assert "SIL OPEN FONT LICENSE" in notices
    assert "Reserved Font Names KaTeX_AMS" in notices
    # The full MIT permission text is present, not just a name.
    assert "Permission is hereby granted, free of charge" in notices
    # Every vendored path named in the notices exists.
    for rel in (
        "web/app/static/chart.umd.min.js",
        "web/app/static/katex/katex.min.js",
        "web/app/static/katex/katex.min.css",
        "web/app/static/katex/auto-render.min.js",
        "web/app/static/katex/fonts",
    ):
        assert rel in notices, rel
        assert (REPO_ROOT / rel).exists(), rel
