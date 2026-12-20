# PDF変換サイドカー（Issue #412）。
# MarkItDown は Python <3.15 が必要なため、web（3.15）とは別に
# 3.14 系で動かす。依存は MarkItDown [pdf] のみとし、サーバは
# 標準ライブラリだけで実装する。
# イメージは dev／prod の2ターゲットを持つ（ADR 027）。dev は
# pip 等の調査道具を含み、prod は実行に不要な道具を除く。差分は
# 道具の有無だけとし、他は共通ステージでそろえる。
FROM python:3.14-slim AS base
WORKDIR /srv
# ORT_DISABLE_TELEMETRY: MarkItDown の依存 magika が使う
# onnxruntime のテレメトリ（公式ビルドでは既定で有効）を、
# プロセス起動前に無効化する。server.py でも同じ設定を行う。
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ORT_DISABLE_TELEMETRY=1
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*
COPY --chmod=644 requirements.txt .
# setuptools はベースイメージ同梱分（70.3.0）に HIGH 脆弱性
# （修正版 78.1.1）があるため、pip と同様に更新する。
# prod では pip・setuptools とも除去するが、dev に残る分と
# 依存導入時の土台として、共通ステージで更新しておく。
RUN pip install --no-cache-dir --upgrade "pip==26.3.*" "setuptools==84.2.*" \
    && pip install --no-cache-dir -r requirements.txt
COPY --chmod=644 server.py .
RUN useradd --create-home --uid 10001 converter
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"
CMD ["python", "server.py"]

# prod: 実行に不要な pip・setuptools・wheel・ensurepip を除く。
# 除去は USER 切替前（root の間）に行う。調査が要る場合は
# dev を使う。
FROM base AS prod
RUN pip uninstall -y pip setuptools wheel \
    && rm -rf /usr/local/lib/python*/ensurepip /root/.cache/pip
USER converter

# dev: 現行どおり pip 等の調査道具を含む。既定ターゲット
# （ターゲット指定なしのビルドと compose の既定）はこちら。
FROM base AS dev
USER converter
