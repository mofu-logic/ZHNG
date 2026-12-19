FROM python:3.15-slim
WORKDIR /srv
# poppler-utils: 株式相場表PDFのテキスト化（pdftotext -layout、#502）
RUN apt-get update && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends poppler-utils \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
# setuptools はベースイメージ同梱分（70.3.0）に HIGH 脆弱性
# （修正版 78.1.1）があるため、pip と同様に更新する。
RUN pip install --no-cache-dir --upgrade "pip==26.3.*" "setuptools==84.2.*" \
    && pip install --no-cache-dir -r requirements.txt
COPY alembic.ini .
COPY migrations ./migrations
COPY app ./app
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
