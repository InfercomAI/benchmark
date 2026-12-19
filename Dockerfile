# Infercom benchmark - the hosted site.
#   docker build -t infercom-benchmark .
#   docker run -p 8000:8000 -v bench-data:/data infercom-benchmark
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TIKTOKEN_CACHE_DIR=/opt/tiktoken \
    DATA_DIR=/data

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install . \
 # Both aiperf's built-in tokenizer and the caching scenario use tiktoken's o200k
 # encoding. Download it now, so a run never waits for it.
 && python -c "import tiktoken; tiktoken.get_encoding('o200k_base')" \
 && useradd --system --uid 10001 --home /app bench \
 && mkdir -p /data && chown bench /data

USER bench
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"
# No access log: it would hold visitor IP addresses, and the run pages poll often.
# The app logs run events without IP addresses.
CMD ["uvicorn", "infercom_bench.server.app:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-proxy-headers"]
