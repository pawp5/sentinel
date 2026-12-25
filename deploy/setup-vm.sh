#!/usr/bin/env bash
set -euo pipefail

# Bootstrap Immunefi Sentinel on a fresh Ubuntu 22.04/24.04 Always-Free VM
# (Oracle Cloud VM.Standard.E2.1.Micro / Ampere A1 OR GCP e2-micro)
#
# Usage:
#   bash deploy/setup-vm.sh --mode systemd   # Recommended on 1 GB RAM VMs (lowest overhead)
#   bash deploy/setup-vm.sh --mode docker    # Docker Compose deployment

MODE="systemd"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --mode)
      MODE="${2:-systemd}"
      shift 2
      ;;
    *)
      echo "Unknown arg: $1" >&2
      exit 1
      ;;
  esac
done

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
echo "==> Bootstrapping Immunefi Sentinel in ${REPO_DIR} (mode=${MODE})"

# 1. Add 1 GB swap if none exists (prevents OOM on 1 GB RAM free-tier VMs)
if ! swapon --show | grep -q '/swapfile'; then
  echo "==> Creating 1 GB /swapfile..."
  sudo fallocate -l 1G /swapfile
  sudo chmod 600 /swapfile
  sudo mkswap /swapfile
  sudo swapon /swapfile
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi

# 2. Prepare config files if missing
cd "${REPO_DIR}"
mkdir -p data
if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "==> Created .env from .env.example — EDIT .env to add your Discord/Telegram webhook!"
fi
if [[ ! -f config.yaml ]]; then
  cp config.example.yaml config.yaml
fi

if [[ "${MODE}" == "docker" ]]; then
  if ! command -v docker >/dev/null 2>&1; then
    echo "==> Installing Docker & Compose plugin..."
    sudo apt-get update -y
    sudo apt-get install -y docker.io docker-compose-v2
    sudo systemctl enable --now docker
  fi
  echo "==> Building Docker image & seeding baseline..."
  sudo docker compose build
  sudo docker compose run --rm sentinel seed --fast
  sudo docker compose up -d
  echo "==> Done! Check logs with: sudo docker compose logs -f"
elif [[ "${MODE}" == "systemd" ]]; then
  echo "==> Installing Python 3 venv & dependencies..."
  sudo apt-get update -y
  sudo apt-get install -y python3 python3-venv python3-pip
  if ! id -u sentinel >/dev/null 2>&1; then
    sudo useradd --system --no-create-home --shell /usr/sbin/nologin sentinel
  fi
  sudo mkdir -p /opt/immunefi-sentinel
  sudo cp -r "${REPO_DIR}/." /opt/immunefi-sentinel/
  sudo chown -R sentinel:sentinel /opt/immunefi-sentinel

  sudo -u sentinel python3 -m venv /opt/immunefi-sentinel/.venv
  sudo -u sentinel /opt/immunefi-sentinel/.venv/bin/pip install --no-cache-dir --upgrade pip setuptools
  sudo -u sentinel /opt/immunefi-sentinel/.venv/bin/pip install --no-cache-dir /opt/immunefi-sentinel
  sudo -u sentinel env DATABASE_PATH=/opt/immunefi-sentinel/data/sentinel.db \
    /opt/immunefi-sentinel/.venv/bin/sentinel seed --fast

  sudo cp "${REPO_DIR}/deploy/immunefi-sentinel.service" /etc/systemd/system/immunefi-sentinel.service
  sudo systemctl daemon-reload
  sudo systemctl enable --now immunefi-sentinel
  echo "==> Done! Check logs with: sudo journalctl -u immunefi-sentinel -f"
else
  echo "Invalid --mode '${MODE}'. Use 'systemd' or 'docker'." >&2
  exit 1
fi
