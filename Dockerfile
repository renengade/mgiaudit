# 可选：ARG PYTHON_IMAGE=docker.m.daocloud.io/library/python:3.12-slim（国内加速）
ARG PYTHON_IMAGE=python:3.12-slim
FROM ${PYTHON_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DATAMASK_DATA_DIR=/data \
    DATAMASK_WEB_ADDRESS=0.0.0.0 \
    DATAMASK_OCR_PYTHON=/usr/local/bin/python \
    HOME=/data \
    STREAMLIT_SERVER_FILE_WATCHER_TYPE=none

# 可用 --build-arg PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/ 切换镜像源。
ARG PIP_INDEX_URL=https://pypi.org/simple

# libgomp1: onnxruntime；libglib2.0-0: Pillow/OpenCV 运行时依赖。
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 依赖层：仅依赖 pyproject 导出的锁文件，业务源码改动不会触发重新安装全部依赖。
COPY docker/requirements-ocr.txt /tmp/requirements-ocr.txt
RUN pip install --no-cache-dir --index-url "$PIP_INDEX_URL" -r /tmp/requirements-ocr.txt hatchling

# 业务代码层：只安装本项目本身（--no-deps，秒级）。
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir --no-deps --no-build-isolation . \
    && groupadd --gid 10001 datamask \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin datamask \
    && mkdir -p /data \
    && chown 10001:10001 /data

COPY .streamlit ./.streamlit
COPY config.yaml rules.py ./
COPY docker/entrypoint.py /app/docker/entrypoint.py

VOLUME ["/data"]
EXPOSE 8501

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=5 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8501/_stcore/health', timeout=3).read()"

ENTRYPOINT ["python", "/app/docker/entrypoint.py"]
CMD ["datamask", "web", "--foreground", "--no-browser"]
