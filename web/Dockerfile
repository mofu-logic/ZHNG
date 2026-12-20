# イメージは dev／prod の2ターゲットを持つ（ADR 027）。
# dev は pip 等の調査道具を含み、prod は実行に不要な道具を除く。
# 差分は道具の有無だけとし、アプリと依存は共通ステージでそろえる。
FROM python:3.15-slim AS base
WORKDIR /srv
# poppler-utils: 株式相場表PDFのテキスト化（pdftotext -layout、#502）
RUN apt-get update && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends poppler-utils \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
# setuptools はベースイメージ同梱分（70.3.0）に HIGH 脆弱性
# （修正版 78.1.1）があるため、pip と同様に更新する。
# prod では pip・setuptools とも除去するが、dev に残る分と
# 依存導入時の土台として、共通ステージで更新しておく。
RUN pip install --no-cache-dir --upgrade "pip==26.3.*" "setuptools==84.2.*" \
    && pip install --no-cache-dir -r requirements.txt
COPY alembic.ini .
COPY migrations ./migrations
COPY app ./app
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

# prod: 実行に不要な pip・setuptools・wheel・ensurepip を除く。
# 実行コードは pip を使わない。調査が要る場合は dev を使う。
FROM base AS prod
RUN pip uninstall -y pip setuptools wheel \
    && rm -rf /usr/local/lib/python*/ensurepip /root/.cache/pip

# dev: 現行どおり pip 等の調査道具を含む。既定ターゲット
# （ターゲット指定なしのビルドと compose の既定）はこちら。
FROM base AS dev
