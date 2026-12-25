#!/usr/bin/env bash
set -euo pipefail

CLUSTER_NAME="${CLUSTER_NAME:-ai-helm-automator}"
NAMESPACE="${NAMESPACE:-ai-helm-automator}"
RELEASE_NAME="${RELEASE_NAME:-ai-helm-automator}"
IMAGE_TAG="${IMAGE_TAG:-0.1.0}"
USE_FAKE_AI="${USE_FAKE_AI:-false}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
CHART_DIR="${REPO_ROOT}/charts/ai-helm-automator"

for cmd in docker kind kubectl helm; do
  if ! command -v "${cmd}" >/dev/null 2>&1; then
    echo "Error: required tool '${cmd}' is not installed." >&2
    exit 1
  fi
done

echo "==> 1/5 Ensuring kind cluster '${CLUSTER_NAME}' exists"
if ! kind get clusters | grep -qx "${CLUSTER_NAME}"; then
  kind create cluster --name "${CLUSTER_NAME}"
else
  echo "Cluster '${CLUSTER_NAME}' already exists."
fi

kubectl config use-context "kind-${CLUSTER_NAME}" >/dev/null

echo "==> 2/5 Building local Docker images (tag: ${IMAGE_TAG})"
docker build -t "ai-helm-automator-backend:${IMAGE_TAG}" -f "${REPO_ROOT}/Dockerfile.backend" "${REPO_ROOT}"
docker build -t "ai-helm-automator-frontend:${IMAGE_TAG}" -f "${REPO_ROOT}/Dockerfile.frontend" "${REPO_ROOT}"

echo "==> 3/5 Loading images into kind cluster '${CLUSTER_NAME}'"
kind load docker-image "ai-helm-automator-backend:${IMAGE_TAG}" --name "${CLUSTER_NAME}"
kind load docker-image "ai-helm-automator-frontend:${IMAGE_TAG}" --name "${CLUSTER_NAME}"

echo "==> 4/5 Installing/upgrading Helm release '${RELEASE_NAME}' in namespace '${NAMESPACE}'"
helm upgrade --install "${RELEASE_NAME}" "${CHART_DIR}" \
  --namespace "${NAMESPACE}" \
  --create-namespace \
  --set "backend.image.tag=${IMAGE_TAG}" \
  --set "frontend.image.tag=${IMAGE_TAG}" \
  --set "config.useFakeAi=${USE_FAKE_AI}"

echo "==> 5/5 Waiting for backend and frontend deployments to become ready"
kubectl -n "${NAMESPACE}" rollout status "deployment/${RELEASE_NAME}-backend" --timeout=180s
kubectl -n "${NAMESPACE}" rollout status "deployment/${RELEASE_NAME}-frontend" --timeout=180s

kubectl -n "${NAMESPACE}" get pods,svc,pvc

cat <<EOF

Cluster is ready! Access the app via kubectl port-forward only (no public Ingress):

  # Streamlit UI -> http://localhost:8501
  kubectl -n ${NAMESPACE} port-forward svc/${RELEASE_NAME}-frontend 8501:8501

  # FastAPI Backend -> http://localhost:8000/healthz
  kubectl -n ${NAMESPACE} port-forward svc/${RELEASE_NAME}-backend 8000:8000
EOF
