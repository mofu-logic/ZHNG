# 描画取得サイドカー（Issue #491）。
# Playwright Chromium でJS描画後の本文を取得する。ブラウザの
# 依存ライブラリが多いため、公式イメージを土台にする。
FROM mcr.microsoft.com/playwright/python:v1.66.1-resolute
WORKDIR /srv
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
# setuptools は resolute ベースに同梱が無い。将来ベースに
# 脆弱な版（修正版 78.1.1 未満）が同梱された場合のガード
# として、web／pdf-converter と同様に固定して入れる。
# filelock は jammy 同梱分（4.1.0）に HIGH 脆弱性（修正版
# 4.2.1）があった。resolute 同梱分は修正済み（4.5.0）の
# ためそのまま使い、下限だけをガードとして指定する。
# --upgrade を付けると同梱版を超えて更新してしまうため、
# filelock だけ分けて入れる（下限未満なら更新される）。
RUN pip install --no-cache-dir --upgrade "playwright==1.66.1" \
    "setuptools==84.2.*" \
    && pip install --no-cache-dir "filelock>=4.2.1"
COPY --chmod=644 server.py .
RUN useradd --create-home --uid 10001 renderer \
    && chown -R renderer /srv
USER renderer
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"
CMD ["python", "server.py"]
