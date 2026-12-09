# Works for plain Docker (amd64 + arm64) and as a Home Assistant add-on.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FOLIO_PHOTOS=/photos \
    FOLIO_DATA=/data

# fonts: watermark text. cifs-utils: optional SMB share mounting.
RUN apt-get update \
 && apt-get install -y --no-install-recommends fonts-dejavu-core cifs-utils \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app

EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz')"
CMD ["python", "-m", "app.start"]
