#!/usr/bin/env bash
# Builds the detection model Frigate uses (YOLOv9-s, 320 px) — Frigate doesn't ship one for Nvidia cards.
# Run once on the AI PC; takes 5-15 minutes (it downloads PyTorch inside a throwaway container).
# The recipe is Frigate's own (docs.frigate.video → Object detectors → ONNX → YOLOv9).
set -euo pipefail
OUT="${1:-/opt/ghost/frigate/config/model_cache}"
mkdir -p "$OUT"
if [ -f "$OUT/yolov9-s-320.onnx" ]; then echo "$OUT/yolov9-s-320.onnx is already there."; exit 0; fi
WORK="$(mktemp -d)"
cd "$WORK"
# Works with Docker's older builder too (no buildx needed): build an image, then copy the model out of it.
cat > Dockerfile <<'DOCKERFILE'
FROM python:3.11 AS build
ENV UV_HTTP_TIMEOUT=300 PIP_DEFAULT_TIMEOUT=300
RUN apt-get update && apt-get install --no-install-recommends -y cmake libgl1 git && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.10.4 /uv /bin/
RUN git clone --depth 1 https://github.com/WongKinYiu/yolov9.git /yolov9
WORKDIR /yolov9
RUN uv pip install --system -r requirements.txt
RUN uv pip install --system onnx==1.18.0 onnxruntime onnx-simplifier==0.4.* onnxscript
ARG MODEL_SIZE
ARG IMG_SIZE
ADD https://github.com/WongKinYiu/yolov9/releases/download/v0.1/yolov9-${MODEL_SIZE}-converted.pt yolov9-${MODEL_SIZE}.pt
RUN sed -i "s/ckpt = torch.load(attempt_download(w), map_location='cpu')/ckpt = torch.load(attempt_download(w), map_location='cpu', weights_only=False)/g" models/experimental.py
RUN python3 export.py --weights ./yolov9-${MODEL_SIZE}.pt --imgsz ${IMG_SIZE} --simplify --include onnx
FROM scratch
ARG MODEL_SIZE
ARG IMG_SIZE
COPY --from=build /yolov9/yolov9-${MODEL_SIZE}.onnx /yolov9-${MODEL_SIZE}-${IMG_SIZE}.onnx
DOCKERFILE
docker build -t ghost-yolov9-export --build-arg MODEL_SIZE=s --build-arg IMG_SIZE=320 .
id=$(docker create ghost-yolov9-export none)
docker cp "$id:/yolov9-s-320.onnx" "$OUT/yolov9-s-320.onnx"
docker rm "$id" >/dev/null
docker rmi ghost-yolov9-export >/dev/null || true
cd / && rm -rf "$WORK"
echo "Done: $OUT/yolov9-s-320.onnx"
