# 描画取得サイドカー（Issue #491）。
# Playwright Chromium でJS描画後の本文を取得する。ブラウザの
# 依存ライブラリが多いため、公式イメージを土台にする。
# イメージは dev／prod の2ターゲットを持つ（ADR 027）。dev は
# pip 等の調査道具を含み、prod は実行に不要な道具を除く。差分は
# 道具の有無だけとし、他は共通ステージでそろえる。
FROM mcr.microsoft.com/playwright/python:v1.66.1-resolute AS base
WORKDIR /srv
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
# setuptools は resolute ベースに同梱が無い。将来ベースに
# 脆弱な版（修正版 78.1.1 未満）が同梱された場合のガード
# として、web／pdf-converter と同様に固定して入れる。
# prod では pip・setuptools とも除去するが、dev に残る分と
# 依存導入時の土台として、共通ステージで入れておく。
# filelock は jammy 同梱分（4.1.0）に HIGH 脆弱性（修正版
# 4.2.1）があった。resolute 同梱分は修正済み（4.5.0）の
# ためそのまま使い、下限だけをガードとして指定する。
# --upgrade を付けると同梱版を超えて更新してしまうため、
# filelock だけ分けて入れる（下限未満なら更新される）。
# filelock と playwright は実行に必要なため prod でも残す。
RUN pip install --no-cache-dir --upgrade "playwright==1.66.1" \
    "setuptools==84.2.*" \
    && pip install --no-cache-dir "filelock>=4.2.1"
COPY --chmod=644 server.py .
RUN useradd --create-home --uid 10001 renderer \
    && chown -R renderer /srv
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"
CMD ["python", "server.py"]

# prod: 実行に不要な pip・setuptools・wheel・ensurepip を除く。
# 除去は USER 切替前（root の間）に行う。調査が要る場合は
# dev を使う。ensurepip はこのベースには同梱が無いが、
# 将来同梱された場合に残らないよう除去対象に含める
# （stdlib は /usr/lib/python* 配下）。
FROM base AS prod
RUN pip uninstall -y pip setuptools wheel \
    && rm -rf /usr/lib/python*/ensurepip \
        /usr/local/lib/python*/ensurepip /root/.cache/pip
USER renderer

# dev: 現行どおり pip 等の調査道具を含む。既定ターゲット
# （ターゲット指定なしのビルドと compose の既定）はこちら。
FROM base AS dev
USER renderer
