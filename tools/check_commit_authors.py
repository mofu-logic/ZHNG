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

# git log の1コミット分の区切り: フィールドは \x1f、レコードは \x1d、
# Co-authored-by トレーラーの値は \x1e で分ける。
_LOG_FORMAT = (
    "%H%x1f%ae%x1f%s%x1f"
    "%(trailers:key=Co-authored-by,valueonly,separator=%x1e)%x1d"
)

_EMAIL_IN_BRACKETS = re.compile(r"<([^<>]+)>")


@dataclass(frozen=True)
class Commit:
    hash: str
    author_email: str
    subject: str
    coauthor_emails: tuple = ()


def _is_allowed(email):
    return email.strip().lower() in ALLOWED_EMAILS


def find_violations(commits):
    """許可アドレスでない作者・Co-authored-by を違反文の一覧で返す。"""
    violations = []
    for commit in commits:
        if commit.author_email == DEPENDABOT_EMAIL:
            continue
        where = f"{commit.hash[:12]} ({commit.subject})"
        if not _is_allowed(commit.author_email):
            violations.append(
                f"{where}: 作者メール {commit.author_email} は"
                f"許可されていない。{_FIX_GUIDANCE}"
            )
        for email in commit.coauthor_emails:
            if not _is_allowed(email):
                violations.append(
                    f"{where}: Co-authored-by のメール {email} は"
                    f"許可されていない。{_FIX_GUIDANCE}"
                )
    return violations


def parse_coauthor_emails(values):
    """Co-authored-by トレーラー値（\\x1e 区切り）からメールを取り出す。"""
    emails = []
    for value in values.split("\x1e"):
        value = value.strip()
        if not value:
            continue
        match = _EMAIL_IN_BRACKETS.search(value)
        # <...> が無い値はそのまま返し、許可判定で弾く。
        emails.append(match.group(1).strip() if match else value)
    return tuple(emails)


def parse_log_output(text):
    commits = []
    for record in text.split("\x1d"):
        record = record.strip("\n")
        if not record:
            continue
        hash_, author_email, subject, trailers = record.split("\x1f", 3)
        commits.append(
            Commit(
                hash=hash_,
                author_email=author_email,
                subject=subject,
                coauthor_emails=parse_coauthor_emails(trailers),
            )
        )
    return commits


def _rev_spec(rev_range):
    rev_range = rev_range.strip()
    if not rev_range:
        raise ValueError("rev range が空です")
    if ".." in rev_range:
        return rev_range
    # 単独リビジョンは祖先全体ではなくそのコミットだけを指す。
    return f"{rev_range}^!"


def collect_commits(rev_range, repo=".", runner=None):
    runner = runner or subprocess.run
    argv = [
        "git",
        "log",
        f"--format={_LOG_FORMAT}",
        _rev_spec(rev_range),
    ]
    result = runner(argv, cwd=repo, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(
            f"git log に失敗しました（範囲: {rev_range}）: "
            f"{result.stderr.strip()}"
        )
    return parse_log_output(result.stdout)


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
    except (RuntimeError, ValueError) as exc:
        print(f"コミット作者チェックを実行できません: {exc}", file=sys.stderr)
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
