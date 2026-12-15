# RepoLens as ONE container: the website and the API on one port.
#
#   docker build -t repolens .
#   docker run -p 7860:7860 -e GROQ_API_KEY=... repolens        -> http://localhost:7860
#
# Settings come from environment variables (the same names as backend/.env, which is NOT copied
# into the image: secrets never go inside it). Data lives in /data: mount a volume there to keep
# accounts and imported repositories across restarts.

# ---------- 1. build the website (React -> static files) ----------
FROM node:20-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---------- 2. the app (Python API that also serves the website) ----------
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# git: importing repositories from GitHub uses `git clone`.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git \
 && rm -rf /var/lib/apt/lists/*

# Run as a normal user, not root: a security basic for containers.
RUN useradd --create-home --uid 1000 app
WORKDIR /app

# Dependencies first: this layer is reused until requirements.txt changes (faster rebuilds).
COPY backend/requirements.txt backend/requirements.txt
RUN pip install -r backend/requirements.txt

COPY backend/ backend/
COPY --from=web /web/dist frontend/dist

ENV DATA_DIR=/data \
    FRONTEND_DIST=/app/frontend/dist \
    CODE_EXECUTION_ENABLED=false \
    LOCAL_DATABASES_ENABLED=false \
    PORT=7860
RUN mkdir -p /data && chown -R app:app /data /app
USER app
WORKDIR /app/backend

# Download the embedding model (~90 MB) now, so the first import doesn't wait for it.
RUN python -c "from app.config import settings; from fastembed import TextEmbedding; \
TextEmbedding(model_name=settings.embed_model or 'sentence-transformers/all-MiniLM-L6-v2', \
cache_dir=str(settings.data_dir / 'models'))"

EXPOSE 7860
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"7860\")}/api/health', timeout=4)"
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-7860} --proxy-headers --forwarded-allow-ips='*'"]
