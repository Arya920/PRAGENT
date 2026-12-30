# PRAgent container image: backend + frontend in one small process (Flask app served by waitress).
# Contains no tokens, API keys or encryption keys. User data lives in two volumes:
#   /data  the SQLite database (profiles, saved repositories, reviews)
#   /keys  the per-installation encryption key, created on first start (kept apart from the data)
# Build and run with docker compose (see docker-compose.yml and INSTALL.md).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY pragent ./pragent
COPY static ./static

RUN useradd --system --uid 10001 --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin pragent \
 && mkdir -p /data /keys \
 && chown pragent:pragent /data /keys \
 && chmod 700 /keys

# Fixed inside the container; choose the port on your computer in docker-compose.yml / config.env instead.
ENV PRAGENT_HOST=0.0.0.0 \
    PRAGENT_PORT=5000 \
    PRAGENT_DB=/data/pragent.db \
    PRAGENT_KEY_DIR=/keys

USER pragent
EXPOSE 5000
VOLUME ["/data", "/keys"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/api/v1/health', timeout=4)"]

STOPSIGNAL SIGTERM
CMD ["python", "-m", "pragent"]
