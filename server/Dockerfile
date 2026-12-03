FROM python:3.13-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
RUN useradd --system --uid 10001 --home /app wmcp
WORKDIR /app
COPY pyproject.toml ./
COPY whatsapp_mcp ./whatsapp_mcp
RUN pip install --no-cache-dir . && rm -rf /root/.cache
USER wmcp
ENV WMCP_HOST=0.0.0.0 WMCP_PORT=8787 WMCP_DB_PATH=/data/whatsapp-mcp.sqlite3
EXPOSE 8787
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8787/healthz',timeout=4).status==200 else 1)"
CMD ["whatsapp-mcp"]
