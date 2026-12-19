#!/usr/bin/env python3
"""コミット作者が許可アドレスだけであることを検査する（Issue #539）。

作者はろじさんのアドレスとし、Co-authored-by に他アカウントに
紐づくアドレスを入れない（AGENTS.md「コミット」）。他アカウントが
コントリビューターとして表示されるのを防ぐためで、文章のルール
だけでなく CI（commit-author ジョブ）で機械的に担保する。

許可アドレスは2つだけ:
- mofu-logic@users.noreply.github.com
- 77184497+mofu-logic@users.noreply.github.com
  （スカッシュマージ後の main コミット作者。同一アカウントの形式違い）

使い方: check_commit_authors.py <rev-range>
  rev-range は "base..head" のような範囲。単独のリビジョン
  （例: HEAD、<sha>）を渡した場合は、そのコミットだけを検査する
  （push の before がゼロSHAのときの「HEADのみ」用）。
例外は2つ。Dependabot の PR はワークフロー側（ジョブのスキップ）で
扱い、作者が正確に
49699333+dependabot[bot]@users.noreply.github.com のコミットは
このツールで検査対象から外す（Co-authored-by も対象外）。
Dependabot のスカッシュマージコミットは main 上でも作者が bot の
ままになり、push の検査が毎回落ちるため（実例 7b2c0c9）。
許可アドレス作者のコミットに Dependabot の Co-authored-by が
付いている場合は除外せず失敗する。

1つの Co-authored-by トレーラー値に複数の <...> がある場合は
全部を検査する。<...> の外にあるメールらしい文字列（ドット付き
ドメインを持つもの。裸のアドレス・括弧書き・未閉じ・入れ子の形を
含む）も全部を検査する。名前部の @ でドメインにドットが無いもの
（例: mofu@home、@ハンドル）はメールらしい文字列とはみなさない。
件名・作者メール・トレーラー値に制御文字が
含まれるコミットは違反として弾く。取得はコミットごとに作者・
トレーラー・件名を分けて行う。区切り文字で複数フィールドを
まとめて取ると、件名やトレーラー値の中の制御文字が区切りと
解釈されてフィールドがずれ、Co-authored-by が隠れるため。
"""
import argparse
import re
import subprocess
import sys
from dataclasses import dataclass

ALLOWED_EMAILS = frozenset(
    {
        "mofu-logic@users.noreply.github.com",
        "77184497+mofu-logic@users.noreply.github.com",
    }
)

# 作者がこのアドレスに正確に一致するコミットだけ検査対象から外す。
DEPENDABOT_EMAIL = "49699333+dependabot[bot]@users.noreply.github.com"

_FIX_GUIDANCE = (
    "直し方: 作者を mofu-logic@users.noreply.github.com"
    "（スカッシュマージ後の main では"
    " 77184497+mofu-logic@users.noreply.github.com）にし、"
    "他アカウントの Co-authored-by トレーラーを外すこと。"
)

# Co-authored-by トレーラーの値は \x1e で分ける。値の中に \x1e が
# 混ざっても、分割された各値が検査対象になるため隠せない。
_TRAILERS_FORMAT = (
    "%(trailers:key=Co-authored-by,valueonly,separator=%x1e)"
)

_EMAIL_IN_BRACKETS = re.compile(r"<([^<>]+)>")

# メールらしい文字列。ドメインにドットがあるものだけを対象とし、
# 名前部の mofu@home のようなドット無しの @ は対象にしない。
_EMAIL_LIKE = re.compile(
    r"[\w.!#$%&'*+/=?^_`{|}~\]\-]+@[\w.\-]+\.[\w\-]+"
)


class MalformedCommitError(ValueError):
    """制御文字を含むなど、検査を通せないコミット。違反として扱う。"""


@dataclass(frozen=True)
class Commit:
    hash: str
    author_email: str
    subject: str
    coauthor_emails: tuple = ()


def _is_allowed(email):
    return email.strip().lower() in ALLOWED_EMAILS


def _has_control(text, allow=()):
    return any(
        (ord(char) < 0x20 and char not in allow) or ord(char) == 0x7F
        for char in text
    )


def _sanitize(text):
    """違反メッセージに出す文字列から制御文字を除く。"""
    return "".join(
        "?"
        if (ord(char) < 0x20 and char != "\t") or ord(char) == 0x7F
        else char
        for char in text
    )


def find_violations(commits):
    """許可アドレスでない作者・Co-authored-by を違反文の一覧で返す。"""
    violations = []
    for commit in commits:
        where = f"{commit.hash[:12]} ({_sanitize(commit.subject)})"
        if _has_control(commit.subject, allow=("\t",)):
            violations.append(
                f"{where}: 件名に制御文字が含まれている。"
                "直し方: 件名から制御文字を外すこと。"
            )
        if commit.author_email == DEPENDABOT_EMAIL:
            continue
        if not _is_allowed(commit.author_email):
            violations.append(
                f"{where}: 作者メール {_sanitize(commit.author_email)} は"
                f"許可されていない。{_FIX_GUIDANCE}"
            )
        for email in commit.coauthor_emails:
            if not _is_allowed(email):
                violations.append(
                    f"{where}: Co-authored-by のメール "
                    f"{_sanitize(email)} は"
                    f"許可されていない。{_FIX_GUIDANCE}"
                )
    return violations


def parse_coauthor_emails(values):
    """Co-authored-by トレーラー値（\\x1e 区切り）からメールを取り出す。

    1つの値に複数の <...> がある場合は全部を取り出す。先頭だけを
    見ると、2つ目以降に他アカウントのアドレスを隠せるため。
    <...> の外にあるメールらしい文字列（ドット付きドメインを
    持つもの）も全部を取り出す。許可アドレスの <...> の外に
    裸のアドレス・括弧書き・未閉じ・入れ子の形で他アカウントの
    アドレスを置いても未検査にならないようにするため。名前部の
    @ でドメインにドットが無いもの（mofu@home 等）はメールらしい
    文字列とはみなさず、取り出さない。
    """
    emails = []
    seen = set()

    def add(email):
        email = email.strip()
        key = email.lower()
        if email and key not in seen:
            seen.add(key)
            emails.append(email)

    for value in values.split("\x1e"):
        value = value.strip()
        if not value:
            continue
        brackets = list(_EMAIL_IN_BRACKETS.finditer(value))
        candidates = [
            (match.start(1), match.group(1)) for match in brackets
        ]
        for match in _EMAIL_LIKE.finditer(value):
            # <...> の中身はそのまま検査するので、その内側で
            # 部分的に一致したメールらしい文字列は二重に数えない。
            if any(
                bracket.start() <= match.start()
                and match.end() <= bracket.end()
                for bracket in brackets
            ):
                continue
            candidates.append((match.start(), match.group()))
        if candidates:
            for _position, email in sorted(candidates):
                add(email)
        else:
            # <...> もメールらしい文字列も無い値はそのまま返し、
            # 許可判定で弾く。
            add(value)
    return tuple(emails)


def _rev_spec(rev_range):
    rev_range = rev_range.strip()
    if not rev_range:
        raise ValueError("rev range が空です")
    if ".." in rev_range:
        return rev_range
    # 単独リビジョンは祖先全体ではなくそのコミットだけを指す。
    return f"{rev_range}^!"


def _run_git(runner, repo, argv, rev_range):
    result = runner(argv, cwd=repo, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(
            f"git {argv[1]} に失敗しました（範囲: {rev_range}）: "
            f"{result.stderr.strip()}"
        )
    return result.stdout


def _show_field(runner, repo, hash_, fmt, rev_range):
    """1コミットの1フィールドだけを取得する。

    フィールドごとに分けることで、件名やトレーラー値の中の
    制御文字が区切りと解釈されてフィールドがずれることがない。
    """
    argv = ["git", "show", "-s", f"--format={fmt}", hash_]
    return _run_git(runner, repo, argv, rev_range).removesuffix("\n")


def _reject_control(hash_, field, value, allow=()):
    if _has_control(value, allow=allow):
        raise MalformedCommitError(
            f"{hash_[:12]}: {field}に制御文字が含まれている。"
            "直し方: 制御文字を外してコミットし直すこと。"
        )


def collect_commits(rev_range, repo=".", runner=None):
    runner = runner or subprocess.run
    listing = _run_git(
        runner,
        repo,
        ["git", "rev-list", _rev_spec(rev_range)],
        rev_range,
    )
    commits = []
    for hash_ in listing.split():
        author_email = _show_field(runner, repo, hash_, "%ae", rev_range)
        trailers = _show_field(
            runner, repo, hash_, _TRAILERS_FORMAT, rev_range
        )
        subject = _show_field(runner, repo, hash_, "%s", rev_range)
        _reject_control(hash_, "作者メール", author_email)
        _reject_control(
            hash_,
            "Co-authored-by トレーラー",
            trailers,
            allow=("\x1e", "\t"),
        )
        _reject_control(hash_, "件名", subject, allow=("\t",))
        commits.append(
            Commit(
                hash=hash_,
                author_email=author_email,
                subject=subject,
                coauthor_emails=parse_coauthor_emails(trailers),
            )
        )
    return commits


def main(argv=None, runner=None, repo="."):
    parser = argparse.ArgumentParser(
        description="コミット作者と Co-authored-by のメールを検査する"
    )
    parser.add_argument(
        "rev_range", help="検査範囲（例: base..head、単独リビジョン可）"
    )
    parser.add_argument("--repo", default=repo, help="git リポジトリの場所")
    args = parser.parse_args(argv)
    try:
        commits = collect_commits(
            args.rev_range, repo=args.repo, runner=runner
        )
    except MalformedCommitError as exc:
        print("コミット作者チェックに失敗しました:", file=sys.stderr)
        print(f"- {_sanitize(str(exc))}", file=sys.stderr)
        return 1
    except (RuntimeError, ValueError) as exc:
        print(
            "コミット作者チェックを実行できません: "
            f"{_sanitize(str(exc))}",
            file=sys.stderr,
        )
        return 2
    violations = find_violations(commits)
    if violations:
        print("コミット作者チェックに失敗しました:", file=sys.stderr)
        for violation in violations:
            print(f"- {violation}", file=sys.stderr)
        return 1
    print(f"コミット作者チェック合格: {len(commits)} 件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
