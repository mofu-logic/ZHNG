"""prefers-reduced-motion 対応（メンテナンス第3回、#441）。

空間的な動き（サイドバー幅・ダイアログ変形・スイッチつまみ）の
transition は reduce で止め、色・不透明度の遷移は止めない。
"""


def _transitions(browser, app_server, reduced_motion):
    context = browser.new_context(
        viewport={"width": 1280, "height": 800},
        locale="ja-JP",
        reduced_motion=reduced_motion,
    )
    page = context.new_page()
    try:
        page.goto(app_server + "/")
        return page.evaluate(
            """() => {
              const probe = (cls, pseudo) => {
                const el = document.createElement(cls === 'dlg' ? 'dialog' : 'div');
                el.className = cls;
                document.body.appendChild(el);
                const cs = getComputedStyle(el, pseudo || null);
                const out = {
                  property: cs.transitionProperty,
                  duration: cs.transitionDuration,
                };
                el.remove();
                return out;
              };
              const sidebar = getComputedStyle(
                document.querySelector('#sidebar'));
              return {
                sidebar: {
                  property: sidebar.transitionProperty,
                  duration: sidebar.transitionDuration,
                },
                dlg: probe('dlg'),
                switchKnob: probe('switch', '::after'),
                toast: probe('toast'),
              };
            }"""
        )
    finally:
        context.close()


def test_reduced_motion_stops_spatial_transitions(
        browser, seeded, app_server):
    reduced = _transitions(browser, app_server, "reduce")
    for name in ("sidebar", "switchKnob"):
        assert reduced[name]["duration"] in ("0s", ""), (name, reduced)
    # ネイティブ dialog は変形（空間的な動き）だけ止め、
    # 不透明度の遷移は残す。
    assert "transform" not in reduced["dlg"]["property"], reduced
    assert "opacity" in reduced["dlg"]["property"], reduced
    # 不透明度の遷移は「動き」ではないため止めない。
    assert reduced["toast"]["property"] == "opacity"
    assert reduced["toast"]["duration"] != "0s"

    normal = _transitions(browser, app_server, "no-preference")
    assert normal["sidebar"]["duration"] != "0s"
    assert normal["dlg"]["duration"] != "0s"
    assert "transform" in normal["dlg"]["property"], normal
