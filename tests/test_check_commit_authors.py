"""コミット作者チェック（tools/check_commit_authors.py）のテスト。

許可アドレスは mofu-logic@users.noreply.github.com と、スカッシュ
マージ後の main コミット作者である
77184497+mofu-logic@users.noreply.github.com の2つだけ。それ以外の
作者メール・Co-authored-by トレーラーのメールは失敗する。
"""
import importlib.util
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ALLOWED = "mofu-logic@users.noreply.github.com"
ALLOWED_SQUASH = "77184497+mofu-logic@users.noreply.github.com"
OTHER = "someone-else@example.com"
DEPENDABOT = "49699333+dependabot[bot]@users.noreply.github.com"

_TOOL_PATH = (
    Path(__file__).resolve().parent.parent
    / "tools"
    / "check_commit_authors.py"
)


def _load_tool():
    assert _TOOL_PATH.is_file(), f"検査ツールが存在しない: {_TOOL_PATH}"
    spec = importlib.util.spec_from_file_location(
        "check_commit_authors", _TOOL_PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tool = _load_tool()


def _commit(author_email, coauthor_emails=(), subject="ci: テスト"):
    return tool.Commit(
        hash="0123456789abcdef0123456789abcdef01234567",
        author_email=author_email,
        subject=subject,
        coauthor_emails=tuple(coauthor_emails),
    )


def test_allowed_author_passes():
    assert tool.find_violations([_commit(ALLOWED)]) == []


def test_squash_merge_author_form_passes():
    assert tool.find_violations([_commit(ALLOWED_SQUASH)]) == []


def test_other_author_fails_with_fix_guidance():
    violations = tool.find_violations([_commit(OTHER)])
    assert len(violations) == 1
    assert OTHER in violations[0]
    # エラー文には直し方（許可アドレスへの変更と
    # 他アカウントの Co-authored-by の除去）を含める。
    assert ALLOWED in violations[0]
    assert "Co-authored-by" in violations[0]


def test_other_coauthor_fails():
    violations = tool.find_violations(
        [_commit(ALLOWED, coauthor_emails=[OTHER])]
    )
    assert len(violations) == 1
    assert OTHER in violations[0]
    assert "Co-authored-by" in violations[0]


def test_dependabot_author_commit_is_excluded():
    # Dependabot のスカッシュマージコミットは main 上でも作者が
    # bot のままになるため、そのコミット自体を検査対象から外す。
    # Co-authored-by も対象外。
    commits = [
        _commit(DEPENDABOT, coauthor_emails=[DEPENDABOT]),
        _commit(DEPENDABOT, coauthor_emails=[OTHER]),
    ]
    assert tool.find_violations(commits) == []


def test_allowed_author_with_dependabot_coauthor_fails():
    # 除外は作者が Dependabot のコミットだけ。許可アドレス作者の
    # コミットに Dependabot の Co-authored-by が付いていたら失敗する。
    violations = tool.find_violations(
        [_commit(ALLOWED, coauthor_emails=[DEPENDABOT])]
    )
    assert len(violations) == 1
    assert DEPENDABOT in violations[0]
    assert "Co-authored-by" in violations[0]


def test_dependabot_like_author_is_not_excluded():
    # 除外は正確に一致するアドレスだけ。似たアドレスは失敗する。
    violations = tool.find_violations(
        [_commit("49699333+dependabot@users.noreply.github.com")]
    )
    assert len(violations) == 1


def test_self_coauthor_passes():
    commits = [
        _commit(ALLOWED, coauthor_emails=[ALLOWED]),
        _commit(ALLOWED_SQUASH, coauthor_emails=[ALLOWED_SQUASH]),
        _commit(ALLOWED, coauthor_emails=[ALLOWED_SQUASH]),
    ]
    assert tool.find_violations(commits) == []


def test_parse_coauthor_emails_extracts_addresses():
    values = f"Someone <{OTHER}>\x1emofu-logic <{ALLOWED}>"
    assert tool.parse_coauthor_emails(values) == (OTHER, ALLOWED)
    assert tool.parse_coauthor_emails("") == ()


def test_parse_coauthor_emails_extracts_all_in_one_value():
    # 1つのトレーラー値に複数の <...> がある場合、2つ目以降も
    # 検査対象にする（先頭だけ見ると他アカウントを隠せる）。
    value = f"mofu-logic <{ALLOWED}> <{OTHER}>"
    assert tool.parse_coauthor_emails(value) == (ALLOWED, OTHER)
    value = f"Someone <{OTHER}> <{ALLOWED}>"
    assert tool.parse_coauthor_emails(value) == (OTHER, ALLOWED)


def test_parse_coauthor_emails_extracts_email_like_outside_brackets():
    # <...> の外にある他アドレスも検査対象にする。許可アドレスの
    # <...> だけを見ると、裸のアドレス・括弧書き・未閉じ・入れ子の
    # 形で他アカウントのアドレスを未検査のまま通せてしまう。
    cases = [
        f"mofu-logic <{ALLOWED}> {OTHER}",
        f"{OTHER} mofu-logic <{ALLOWED}>",
        f"mofu-logic <{ALLOWED}> ({OTHER})",
        f"mofu-logic <{ALLOWED}> <{OTHER}",
        f"x <{OTHER} <{ALLOWED}>>",
    ]
    for value in cases:
        assert OTHER in tool.parse_coauthor_emails(value), value


def test_parse_coauthor_emails_at_sign_in_name_line():
    # 線引き: ドット付きドメインを持つメールらしい文字列は
    # <...> の内外を問わず検査する。一方、ドメインにドットが
    # 無い @（名前部の mofu@home や @ハンドル）はメールらしい
    # 文字列とはみなさず、名前として通す。
    assert tool.parse_coauthor_emails(
        f"mofu@home <{ALLOWED}>"
    ) == (ALLOWED,)
    assert tool.parse_coauthor_emails(
        f"@mofu-logic <{ALLOWED}>"
    ) == (ALLOWED,)
    # ドット付きになった時点でメールらしい文字列として検査され、
    # 許可アドレスでなければ弾かれる。
    assert "mofu@home.example" in tool.parse_coauthor_emails(
        f"mofu@home.example <{ALLOWED}>"
    )


def test_subject_with_control_char_fails_and_output_is_sanitized():
    # 件名の制御文字は、区切りとして解釈されて
    # Co-authored-by を隠す経路になるため弾く。違反メッセージに
    # 制御文字そのものを出さない（端末へのエスケープ注入防止）。
    commit = _commit(ALLOWED, subject="ci: x\x1f\x1b[31mred")
    violations = tool.find_violations([commit])
    assert len(violations) == 1
    assert "制御文字" in violations[0]
    assert "\x1f" not in violations[0]
    assert "\x1b" not in violations[0]


def test_author_email_with_control_char_output_is_sanitized():
    violations = tool.find_violations(
        [_commit("bad\x1b[31m@example.com", subject="ci: x\x1d")]
    )
    text = "\n".join(violations)
    assert "\x1b" not in text
    assert "\x1d" not in text


def _fake_runner(commits):
    """git の代わり。commits は (hash, 作者, 件名, トレーラー値列)。

    トレーラー値は Co-authored-by の値そのもの（"Name <email>" 形式）。
    """
    calls = []
    by_hash = {commit[0]: commit for commit in commits}

    def runner(argv, **kwargs):
        calls.append(argv)
        if argv[1] == "rev-list":
            stdout = "".join(f"{commit[0]}\n" for commit in commits)
        else:
            _hash, author, subject, trailers = by_hash[argv[-1]]
            fmt = argv[-2]
            if fmt == "--format=%ae":
                stdout = f"{author}\n"
            elif "trailers" in fmt:
                stdout = "\x1e".join(trailers) + "\n"
            else:
                stdout = f"{subject}\n"
        return subprocess.CompletedProcess(
            argv, 0, stdout=stdout, stderr=""
        )

    return runner, calls


def test_collect_commits_parses_git_output():
    runner, calls = _fake_runner(
        [
            ("a" * 40, ALLOWED, "ci: 一件目", [f"Name <{OTHER}>"]),
            ("b" * 40, ALLOWED_SQUASH, "ci: 二件目", []),
        ]
    )
    commits = tool.collect_commits("base..head", runner=runner)
    assert [c.hash for c in commits] == ["a" * 40, "b" * 40]
    assert commits[0].coauthor_emails == (OTHER,)
    assert commits[1].author_email == ALLOWED_SQUASH
    # 範囲はそのまま git rev-list に渡る。
    assert calls[0][-1] == "base..head"


def test_collect_commits_single_rev_means_that_commit_only():
    runner, calls = _fake_runner(
        [("c" * 40, ALLOWED, "ci: 先端のみ", [])]
    )
    tool.collect_commits("HEAD", runner=runner)
    # 単独リビジョンは祖先全体ではなくそのコミットだけを指す。
    assert calls[0][-1] == "HEAD^!"


def test_main_returns_nonzero_and_prints_guidance(capsys):
    runner, _calls = _fake_runner(
        [("d" * 40, OTHER, "ci: 他人の作者", [])]
    )
    assert tool.main(["base..head"], runner=runner) == 1
    out = capsys.readouterr()
    text = out.out + out.err
    assert OTHER in text
    assert ALLOWED in text
    assert "Co-authored-by" in text


def test_main_returns_zero_for_allowed(capsys):
    runner, _calls = _fake_runner(
        [("e" * 40, ALLOWED, "ci: 許可アドレス", [])]
    )
    assert tool.main(["base..head"], runner=runner) == 0


def test_main_fails_for_multiple_emails_in_one_trailer(capsys):
    runner, _calls = _fake_runner(
        [
            (
                "f" * 40,
                ALLOWED,
                "ci: 複数メール",
                [f"mofu-logic <{ALLOWED}> <{OTHER}>"],
            )
        ]
    )
    assert tool.main(["base..head"], runner=runner) == 1
    out = capsys.readouterr()
    assert OTHER in out.out + out.err


def test_main_fails_for_email_like_outside_brackets(capsys):
    # 再レビュー要対応の再現形。作者は許可アドレスでも、
    # Co-authored-by 値の <...> の外にある他アドレスで失敗する。
    trailers = [
        f"mofu-logic <{ALLOWED}> {OTHER}",
        f"{OTHER} mofu-logic <{ALLOWED}>",
        f"mofu-logic <{ALLOWED}> ({OTHER})",
        f"mofu-logic <{ALLOWED}> <{OTHER}",
        f"x <{OTHER} <{ALLOWED}>>",
    ]
    for trailer in trailers:
        runner, _calls = _fake_runner(
            [("1" * 40, ALLOWED, "ci: 括弧外メール", [trailer])]
        )
        assert tool.main(["base..head"], runner=runner) == 1, trailer
        out = capsys.readouterr()
        assert OTHER in out.out + out.err, trailer


def test_main_passes_for_at_sign_in_name_without_dotted_domain(capsys):
    # 名前部の @ は、ドメインにドットが無ければメールらしい
    # 文字列ではないため通す（線引きの正常系）。
    runner, _calls = _fake_runner(
        [
            (
                "2" * 40,
                ALLOWED,
                "ci: 名前部にアットマーク",
                [f"mofu@home <{ALLOWED}>"],
            )
        ]
    )
    assert tool.main(["base..head"], runner=runner) == 0


def test_main_fails_cleanly_for_control_chars(capsys):
    # 件名・トレーラー値の制御文字（\x1f・\x1d）でフィールドが
    # ずれて Co-authored-by が隠れたり、生の例外文で落ちたり
    # しないこと。いずれも違反として exit 1、出力に制御文字なし。
    cases = [
        # 件名の \x1f の後ろに許可アドレスを置き、他アカウントの
        # Co-authored-by を隠す形。
        (
            f"ci: x\x1f<{ALLOWED}>",
            [f"Someone <{OTHER}>"],
        ),
        # トレーラー値の \x1f の後ろに2つ目のメールを置く形。
        (
            "ci: トレーラー内制御文字",
            [f"mofu-logic <{ALLOWED}>\x1f <{OTHER}>"],
        ),
        # 件名の \x1d（レコード区切りとして解釈される形）。
        (f"ci: x\x1d<{ALLOWED}>", []),
    ]
    for subject, trailers in cases:
        runner, _calls = _fake_runner(
            [("0" * 40, ALLOWED, subject, trailers)]
        )
        assert tool.main(["base..head"], runner=runner) == 1
        out = capsys.readouterr()
        text = out.out + out.err
        assert "\x1f" not in text
        assert "\x1d" not in text
        assert "not enough values" not in text


# --- 合成 git リポジトリでの通し確認（git がある環境のみ） ---

requires_git = pytest.mark.skipif(
    shutil.which("git") is None, reason="git が無い環境では合成リポジトリを作れない"
)


def _git(
    repo, *args, author_email=ALLOWED, author_name="mofu-logic", stdin=None
):
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": author_name,
        "GIT_AUTHOR_EMAIL": author_email,
        "GIT_COMMITTER_NAME": "mofu-logic",
        "GIT_COMMITTER_EMAIL": ALLOWED,
    }
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
        input=stdin,
    ).stdout.strip()


def _make_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    return repo


def _add_commit(repo, subject, author_email=ALLOWED, body=None):
    args = ["commit", "-q", "--allow-empty", "-m", subject]
    if body:
        args += ["-m", body]
    _git(repo, *args, author_email=author_email)
    return _git(repo, "rev-parse", "HEAD")


@requires_git
def test_synthetic_repo_range_excludes_base(tmp_path):
    repo = _make_repo(tmp_path)
    base = _add_commit(repo, "ci: 基点", author_email=OTHER)
    _add_commit(repo, "ci: 許可アドレスのコミット")
    # base..HEAD は基点（他アドレス）を含まないので通る。
    assert tool.main([f"{base}..HEAD"], repo=str(repo)) == 0
    # 基点を含めれば失敗する。
    assert tool.main(["HEAD"], repo=str(repo)) == 0
    assert tool.main([base], repo=str(repo)) == 1


@requires_git
def test_synthetic_repo_other_coauthor_fails(tmp_path, capsys):
    repo = _make_repo(tmp_path)
    _add_commit(repo, "ci: 基点")
    _add_commit(
        repo,
        "ci: 他アカウントの共著",
        body=f"Co-authored-by: Someone <{OTHER}>",
    )
    assert tool.main(["HEAD"], repo=str(repo)) == 1
    out = capsys.readouterr()
    assert OTHER in out.out + out.err


@requires_git
def test_synthetic_repo_self_coauthor_passes(tmp_path):
    repo = _make_repo(tmp_path)
    _add_commit(
        repo,
        "ci: 自分自身の共著",
        body=f"Co-authored-by: mofu-logic <{ALLOWED}>",
    )
    assert tool.main(["HEAD"], repo=str(repo)) == 0


def _add_commit_tree(repo, message):
    # git commit は制御文字を落とすことがあるため、メッセージを
    # そのまま保持する commit-tree で合成コミットを作る。
    tree = _git(repo, "mktree", stdin="")
    commit = _git(repo, "commit-tree", tree, stdin=message)
    # commit-tree は HEAD を動かさないため、明示的に指す。
    _git(repo, "update-ref", "HEAD", commit)
    return commit


@requires_git
def test_synthetic_repo_multiple_emails_in_one_trailer_fails(
    tmp_path, capsys
):
    repo = _make_repo(tmp_path)
    _add_commit_tree(
        repo,
        "ci: 複数メール\n\n"
        f"Co-authored-by: mofu-logic <{ALLOWED}> <{OTHER}>\n",
    )
    assert tool.main(["HEAD"], repo=str(repo)) == 1
    out = capsys.readouterr()
    assert OTHER in out.out + out.err


@requires_git
def test_synthetic_repo_subject_control_char_does_not_hide_coauthor(
    tmp_path, capsys
):
    repo = _make_repo(tmp_path)
    _add_commit_tree(
        repo,
        f"ci: x\x1f<{ALLOWED}>\n\n"
        f"Co-authored-by: Someone <{OTHER}>\n",
    )
    assert tool.main(["HEAD"], repo=str(repo)) == 1
    out = capsys.readouterr()
    assert "\x1f" not in out.out + out.err


@requires_git
def test_synthetic_repo_trailer_control_char_does_not_hide_email(
    tmp_path, capsys
):
    repo = _make_repo(tmp_path)
    _add_commit_tree(
        repo,
        "ci: トレーラー内制御文字\n\n"
        f"Co-authored-by: mofu-logic <{ALLOWED}>\x1f <{OTHER}>\n",
    )
    assert tool.main(["HEAD"], repo=str(repo)) == 1
    out = capsys.readouterr()
    assert "\x1f" not in out.out + out.err


@requires_git
def test_synthetic_repo_subject_record_separator_fails_cleanly(
    tmp_path, capsys
):
    repo = _make_repo(tmp_path)
    _add_commit_tree(repo, f"ci: x\x1d<{ALLOWED}>\n")
    # 生の例外文による exit 2 ではなく、違反として exit 1。
    assert tool.main(["HEAD"], repo=str(repo)) == 1
    out = capsys.readouterr()
    text = out.out + out.err
    assert "\x1d" not in text
    assert "not enough values" not in text


@requires_git
def test_synthetic_repo_dependabot_author_passes(tmp_path):
    repo = _make_repo(tmp_path)
    _add_commit(
        repo,
        "ci: Dependabot のコミット",
        author_email=DEPENDABOT,
        body=f"Co-authored-by: dependabot[bot] <{DEPENDABOT}>",
    )
    assert tool.main(["HEAD"], repo=str(repo)) == 0


@requires_git
def test_synthetic_repo_email_outside_brackets_fails(tmp_path, capsys):
    repo = _make_repo(tmp_path)
    _add_commit_tree(
        repo,
        "ci: 括弧外メール\n\n"
        f"Co-authored-by: mofu-logic <{ALLOWED}> {OTHER}\n",
    )
    assert tool.main(["HEAD"], repo=str(repo)) == 1
    out = capsys.readouterr()
    assert OTHER in out.out + out.err


@requires_git
def test_synthetic_repo_at_sign_in_name_passes(tmp_path):
    repo = _make_repo(tmp_path)
    _add_commit_tree(
        repo,
        "ci: 名前部にアットマーク\n\n"
        f"Co-authored-by: mofu@home <{ALLOWED}>\n",
    )
    assert tool.main(["HEAD"], repo=str(repo)) == 0
