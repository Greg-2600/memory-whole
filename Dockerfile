# Minimal Dockerfile to serve the generated `output/` directory on port 4747
FROM python:3.13-slim

# Embeddings are optional. The default image is torch free and uses TF-IDF
# clustering; pass --build-arg WITH_EMBEDDINGS=1 to install CPU-only PyTorch
# and sentence-transformers and warm the embedding model cache.
ARG WITH_EMBEDDINGS=0

# Set working dir
WORKDIR /app

# Copy only what's needed
COPY requirements.txt ./
COPY requirements-embeddings.txt ./
# Install cron and small utilities needed to run service and cron.
# Add retry/timeout settings to reduce transient network failures.
RUN apt-get -o Acquire::Retries=5 -o Acquire::http::Timeout=30 update \
 && apt-get -o Acquire::Retries=5 -o Acquire::http::Timeout=30 install -y --no-install-recommends cron ca-certificates curl \
 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir -r requirements.txt \
 && if [ "$WITH_EMBEDDINGS" = "1" ]; then \
      pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch \
      && pip install --no-cache-dir -r requirements-embeddings.txt; \
    fi

# Pre-download the embedding model so pipeline runs hit the warm local
# cache instead of the Hugging Face Hub (avoids unauthenticated rate
# limits and the per-run re-download delay).
RUN if [ "$WITH_EMBEDDINGS" = "1" ]; then \
      python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('sentence-transformers/all-MiniLM-L6-v2')"; \
    fi
# The Hub revision check on every run emits an "unauthenticated requests"
# warning even with a warm cache; errors still surface at this level.
ENV HF_HUB_VERBOSITY=error
ENV MW_USE_EMBEDDINGS=${WITH_EMBEDDINGS}

# Copy project files
COPY . /app

# copy cron job into the image (will persist when container runs)
COPY scripts/container_cron /etc/cron.d/memory_whole
RUN chmod 0644 /etc/cron.d/memory_whole \
 && mkdir -p /app/logs /app/output

# Ensure entrypoint is executable and expose port
RUN chmod +x ./scripts/docker_entrypoint.sh
ENV PORT=4747
EXPOSE 4747

# Entrypoint: backpopulate (if needed), generate digest/calendar, then serve
ENTRYPOINT ["./scripts/docker_entrypoint.sh"]

# Healthcheck: verify the static server responds on /calendar.html
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
	CMD curl -f http://localhost:4747/index.html || exit 1
