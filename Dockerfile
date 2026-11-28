# Use a Python base image
FROM python:3.12-slim-bookworm

# Set the working directory in the container
WORKDIR /app

ARG DEBIAN_MIRROR=http://mirrors.tuna.tsinghua.edu.cn/debian
ARG DEBIAN_SECURITY_MIRROR=http://mirrors.tuna.tsinghua.edu.cn/debian-security
RUN sed -i \
    -e "s|http://deb.debian.org/debian|${DEBIAN_MIRROR}|g" \
    -e "s|http://deb.debian.org/debian-security|${DEBIAN_SECURITY_MIRROR}|g" \
    /etc/apt/sources.list.d/debian.sources

# Install FFmpeg + JS runtime needed by yt-dlp (deno).
# Keep heavy OS dependencies split so Docker Hub does not need one huge layer upload.
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
    ca-certificates \
    libcairo2 \
    curl \
    unzip \
    p7zip-full \
    && rm -rf /var/lib/apt/lists/* /usr/share/doc/* /usr/share/man/*

RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/* /usr/share/doc/* /usr/share/man/*

# Install deno runtime (preferred JS runtime for yt-dlp EJS challenge path)
RUN curl -fsSL https://deno.land/install.sh | sh
ENV PATH="/root/.deno/bin:${PATH}"

# Copy requirements file and install Python dependencies
COPY requirements.txt .

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ENV PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MALLOC_ARENA_MAX=2

# Install Python dependencies in smaller layers. Docker Hub has been flaky when
# uploading one large dependency layer.
# Skip imageio-ffmpeg in Docker because system ffmpeg + ffprobe are already installed above.
RUN set -eux; \
    grep -Ev '^(imageio-ffmpeg|p115client|python-asynctools|p115cipher|p115oss|p115pickcode)' requirements.txt > /tmp/requirements-core.txt; \
    pip install --no-cache-dir --default-timeout=1000 -r /tmp/requirements-core.txt; \
    rm /tmp/requirements-core.txt
RUN set -eux; \
    grep -E '^(p115client|python-asynctools|p115cipher|p115oss|p115pickcode)' requirements.txt > /tmp/requirements-115.txt; \
    pip install --no-cache-dir --default-timeout=1000 -r /tmp/requirements-115.txt; \
    rm /tmp/requirements-115.txt
RUN pip install --no-cache-dir --default-timeout=1000 gunicorn

# Copy the application code
COPY file_monitor.py .
COPY telegram_monitor.py .
COPY scripts/update_drama_calendar_env.py scripts/update_drama_calendar_env.py
COPY scripts/wait_for_cloudfs.py scripts/wait_for_cloudfs.py
COPY app/ app/
# Copy sanitized default configuration file (no secrets)
COPY config/config.example.json config/config.json

# Expose the port on which the Flask app runs
EXPOSE 5001

# The guard is a no-op unless CLOUDFS_REQUIRED_MOUNT is configured. On hosts
# that use CloudDrive2, it prevents Gunicorn and background jobs from starting
# while the bind-mounted path is only a bare local directory.
ENTRYPOINT ["python", "/app/scripts/wait_for_cloudfs.py"]

# Command to run the Flask application via production WSGI server
CMD ["gunicorn", "-c", "app/gunicorn_conf.py", "app.app:app"]
