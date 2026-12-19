# 描画取得サイドカー（Issue #491）。
# Playwright Chromium でJS描画後の本文を取得する。ブラウザの
# 依存ライブラリが多いため、公式イメージを土台にする。
FROM mcr.microsoft.com/playwright/python:v1.66.1-resolute
WORKDIR /srv
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
# setuptools はベースイメージ同梱分に HIGH 脆弱性（修正版
# 78.1.1）があるため、web／pdf-converter と同様に更新する。
# filelock も同梱分（4.1.0）に HIGH 脆弱性（修正版 4.2.1）が
# ある。jammy 同梱 Python 3.10 では上げられなかったが、
# resolute（Ubuntu 26.04 LTS）への移行で更新できるように
# なったため、あわせて更新する。
RUN pip install --no-cache-dir --upgrade "playwright==1.66.1" \
    "setuptools==84.2.*" \
    "filelock==4.2.*"
COPY --chmod=644 server.py .
RUN useradd --create-home --uid 10001 renderer \
    && chown -R renderer /srv
USER renderer
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"
CMD ["python", "server.py"]
