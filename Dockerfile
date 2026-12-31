# 多阶段构建：Node 构建前端 → Python 运行三进程（同一镜像不同 command）
# 默认使用 Docker Hub 官方镜像；受限网络可通过 --build-arg REGISTRY=<mirror>/library 覆盖。
ARG REGISTRY=docker.io/library
FROM ${REGISTRY}/node:20-slim AS frontend
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

ARG REGISTRY=docker.io/library
FROM ${REGISTRY}/python:3.13-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/backend NVR_ENV=dev
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY backend/requirements.txt ./backend/requirements.txt
RUN python -m pip install --no-cache-dir -r backend/requirements.txt
COPY backend/ ./backend/
COPY sql/ ./sql/
COPY scripts/mock_onvif_rtsp.py scripts/compose_init.py ./scripts/
COPY --from=frontend /app/frontend/dist ./frontend/dist
EXPOSE 8000 8001 8002
CMD ["python", "-m", "uvicorn", "nvr_api.main:app", "--host", "0.0.0.0", "--port", "8000"]
