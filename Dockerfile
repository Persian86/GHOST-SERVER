FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 GHOST_DATA=/data GHOST_PORT=8780 TZ=Australia/Melbourne
WORKDIR /app
# ffmpeg turns RTSP security cameras into a browser-friendly live stream
# gosu: start as root just to fix the data folder's owner, then run Ghost as the "ghost" user
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg gosu && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 1000 --create-home --shell /usr/sbin/nologin ghost
COPY requirements.txt .
RUN pip install --no-cache-dir --timeout 120 --retries 10 -r requirements.txt   # slow PyPI days
# Visual ID face models (OpenCV YuNet + SFace), checked against their published SHA-256
COPY tools_build/fetch_models.py /tmp/fetch_models.py
RUN python /tmp/fetch_models.py /app/models && rm /tmp/fetch_models.py
ENV GHOST_MODELS=/app/models
COPY ghost_server ./ghost_server
COPY third_party ./third_party
COPY sdk ./sdk
VOLUME ["/data"]
EXPOSE 8780 8781
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8780/api/v1/health', timeout=4)" || exit 1
COPY tools_build/entrypoint.sh /usr/local/bin/ghost-entrypoint
ENTRYPOINT ["ghost-entrypoint"]
CMD ["python", "-m", "ghost_server.app"]

