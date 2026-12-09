#!/usr/bin/env sh
# Build and run Athena Asks in a Podman pod (Linux/macOS).
#   ./deploy/podman/run-pod.sh build            # build, then run app only (Ollama on the host)
#   ./deploy/podman/run-pod.sh build ollama     # build, then run app + Ollama in the pod
#   ./deploy/podman/run-pod.sh rm               # remove the pod
# Each file in ./secrets becomes a Podman secret mounted at /run/secrets/<name>.
set -eu
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
IMAGE=${IMAGE:-localhost/news-mentor:dev}
POD=${POD:-news-mentor}
PORT=${PORT:-8000}
EXTRAS=${EXTRAS:-anthropic}
OLLAMA_MODEL=${OLLAMA_MODEL:-gemma2:2b}

if podman pod exists "$POD"; then podman pod rm --force "$POD" >/dev/null; fi
[ "${1:-}" = "rm" ] && { echo "pod $POD removed"; exit 0; }

if [ "${1:-}" = "build" ]; then
  podman build --format docker --build-arg "EXTRAS=$EXTRAS" -t "$IMAGE" "$ROOT"
  shift
fi

podman pod create --name "$POD" --publish "$PORT:8000" >/dev/null

SECRET_ARGS=""
if [ -d "$ROOT/secrets" ]; then
  for f in "$ROOT"/secrets/*; do
    [ -f "$f" ] || continue
    name=$(basename "$f" .txt)
    case "$name" in README*|.*) continue ;; esac
    podman secret create --replace "$name" "$f" >/dev/null
    SECRET_ARGS="$SECRET_ARGS --secret $name"
    echo "  secret: $name"
  done
fi

OLLAMA_URL="http://host.containers.internal:11434/v1"
if [ "${1:-}" = "ollama" ]; then
  podman run --detach --pod "$POD" --name "$POD-ollama" --volume news-mentor-ollama:/root/.ollama \
    docker.io/ollama/ollama:latest >/dev/null
  OLLAMA_URL="http://localhost:11434/v1"
  sleep 3
  podman exec "$POD-ollama" ollama pull "$OLLAMA_MODEL"
fi

# shellcheck disable=SC2086
podman run --detach --pod "$POD" --name "$POD-app" \
  --env APP_ENV=container --env "NM__LLM__PROVIDERS__OLLAMA__BASE_URL=$OLLAMA_URL" \
  --read-only --tmpfs /tmp --security-opt no-new-privileges --cap-drop ALL \
  $SECRET_ARGS "$IMAGE" >/dev/null

echo "Athena Asks is starting at http://localhost:$PORT  (logs: podman logs -f $POD-app)"
