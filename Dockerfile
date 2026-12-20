FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends bubblewrap patch \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.lock .
RUN apt-get update && apt-get install -y --no-install-recommends build-essential \
    && pip install --no-cache-dir -r requirements.lock \
    && apt-get purge -y --auto-remove build-essential \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -u 10001 -m fish \
    && mkdir -p /app/state /workspace \
    && chown fish:fish /app/state /workspace
COPY openfish ./openfish
USER fish
ENV OPENFISH_HOST=0.0.0.0 OPENFISH_STATE=/app/state OPENFISH_WORKSPACE=/workspace
CMD ["python","-m","openfish"]