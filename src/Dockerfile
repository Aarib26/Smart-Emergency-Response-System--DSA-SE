# ── Cycle 5 — Dockerfile ─────────────────────────────────────────────────────
# Builds a self-contained SERS image.
# korangi.graphml is baked in so OSM download is not needed at runtime.
# sers.db lives in /data — mount a volume there to persist across restarts.

FROM python:3.12-slim

# osmnx needs libgeos for Shapely
RUN apt-get update && apt-get install -y --no-install-recommends \
        libgeos-dev \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python deps first (cached layer)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code + cached road graph
COPY . .

# Data directory for the SQLite database (mounted as a volume)
RUN mkdir -p /data

# Tell db.py to write the database into the volume
ENV DB_FILE=/data/sers.db

EXPOSE 5000

# --offline: skip OSM download, use the baked-in korangi.graphml
CMD ["python", "app.py"]
