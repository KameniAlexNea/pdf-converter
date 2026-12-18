#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

IMAGE_NAME="pdf-converter"
CONTAINER_NAME="pdf-converter"
HOST_PORT="40690"
CONTAINER_PORT="7860"

docker build -t "${IMAGE_NAME}" -f "${PROJECT_ROOT}/Dockerfile" "${PROJECT_ROOT}"

if docker ps -a --format '{{.Names}}' | grep -qx "${CONTAINER_NAME}"; then
  docker rm -f "${CONTAINER_NAME}"
fi

docker run -d \
  --name "${CONTAINER_NAME}" \
  --restart unless-stopped \
  --cap-drop=ALL \
  --security-opt no-new-privileges:true \
  --pids-limit=256 \
  --tmpfs /tmp:rw,noexec,nosuid,size=1g \
  -e GRADIO_ANALYTICS_ENABLED=False \
  -p "${HOST_PORT}:${CONTAINER_PORT}" \
  "${IMAGE_NAME}"

echo "Container '${CONTAINER_NAME}' is running on http://localhost:${HOST_PORT}"