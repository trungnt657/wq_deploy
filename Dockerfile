# --- STAGE 1: Builder ---
# Use python:3.12-slim (Debian Bookworm) for better ARM64 wheel support
FROM python:3.12-slim AS builder

# Prevent python from writing pyc files
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# Install build dependencies
# build-essential: includes gcc, g++, make
# libssl-dev/libffi-dev: for building python c-extensions
# cargo/rustc: strictly if a library requires compiling rust code (kept from your original)
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    cmake \
    libffi-dev \
    libssl-dev \
    pkg-config \
    cargo \
    rustc \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements and install Python dependencies
COPY requirements.txt /tmp/requirements.txt

# Install dependencies into the user directory (~/.local)
RUN pip install --upgrade pip setuptools wheel && \
    pip install --no-cache-dir --user -r /tmp/requirements.txt

# --- STAGE 2: Runtime ---
FROM python:3.12-slim

# Install runtime dependencies
# libgomp1: Required for XGBoost (OpenMP support)
# wget: Required for the HEALTHCHECK (not included in slim by default)
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgomp1 \
    wget \
    && rm -rf /var/lib/apt/lists/*

# Set environment variables
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    APP_HOME=/app \
    PATH=/root/.local/bin:$PATH

WORKDIR $APP_HOME

# Copy installed Python packages from builder
COPY --from=builder /root/.local /root/.local

# Copy application code and assets
COPY new_local.py .
COPY network.py .
COPY xgboost_service.py .
COPY templates templates/
COPY production_assets production_assets/

# Expose service port
EXPOSE 1903

# Health check endpoint
# Note: wget in Debian functions slightly differently than BusyBox wget, flags adapted
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \
    CMD wget --quiet --tries=1 --spider http://localhost:1903/health || exit 1

# Run with single worker
CMD ["gunicorn", "new_local:app", \
     "--workers", "1", \
     "--worker-class", "uvicorn.workers.UvicornWorker", \
     "--bind", "0.0.0.0:1903", \
     "--access-logfile", "-", \
     "--error-logfile", "-", \
     "--log-level", "info"]