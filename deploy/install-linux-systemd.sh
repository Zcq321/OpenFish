#!/usr/bin/env bash
set -euo pipefail
if [[ ${EUID:-$(id -u)} -ne 0 ]]; then echo "Run this installer with sudo."; exit 1; fi
SOURCE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
APP_DIR=/opt/openfish/app; STATE_DIR=/opt/openfish/state; WORK_DIR=/opt/openfish/workspace; ENV_DIR=/etc/openfish
command -v python3 >/dev/null && command -v bwrap >/dev/null && command -v patch >/dev/null || { echo "Install Python 3.12+, bubblewrap and patch first."; exit 1; }
python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3,12) else 1)' || { echo "Python 3.12 or newer is required."; exit 1; }
getent passwd openfish >/dev/null || useradd --system --home-dir /opt/openfish --create-home --shell /usr/sbin/nologin openfish
install -d -o openfish -g openfish -m 0750 "$APP_DIR" "$STATE_DIR" "$WORK_DIR"
install -d -o root -g openfish -m 0750 "$ENV_DIR"
cp -a "$SOURCE_DIR/openfish" "$SOURCE_DIR/requirements.lock" "$APP_DIR/"
chown -R root:openfish "$APP_DIR"; find "$APP_DIR" -type d -exec chmod 0750 {} +; find "$APP_DIR" -type f -exec chmod 0640 {} +
python3 -m venv /opt/openfish/venv
/opt/openfish/venv/bin/pip install --disable-pip-version-check -r "$APP_DIR/requirements.lock"
if [[ ! -e "$ENV_DIR/openfish.env" ]]; then
cat >"$ENV_DIR/openfish.env" <<'EOF'
OPENFISH_MODE=linux-agent
OPENFISH_HOST=127.0.0.1
OPENFISH_PORT=8787
OPENFISH_STATE=/opt/openfish/state
OPENFISH_WORKSPACE=/opt/openfish/workspace
OPENFISH_SHELL_SANDBOX=required
OPENFISH_READ_HOSTS=*
# Optional OneBot 11 private push:
# OPENFISH_ONEBOT_API=http://127.0.0.1:5700
# OPENFISH_ONEBOT_TOKEN=store-a-private-token-here
EOF
chown root:openfish "$ENV_DIR/openfish.env"; chmod 0640 "$ENV_DIR/openfish.env"
fi
cat >/etc/systemd/system/openfish.service <<'EOF'
[Unit]
Description=OpenFish Linux Personal Agent
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=openfish
Group=openfish
WorkingDirectory=/opt/openfish/app
EnvironmentFile=/etc/openfish/openfish.env
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStart=/opt/openfish/venv/bin/python -m openfish
Restart=on-failure
RestartSec=3
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
RestrictSUIDSGID=yes
LockPersonality=yes
RestrictRealtime=yes
ProtectProc=invisible
ProcSubset=pid
ReadWritePaths=/opt/openfish/state /opt/openfish/workspace
MemoryMax=900M
CPUQuota=200%
TasksMax=128
LimitNOFILE=1024
[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now openfish.service
systemctl --no-pager --full status openfish.service
printf '\nAdmin key: %s/admin.key\nWorkspace: %s\n' "$STATE_DIR" "$WORK_DIR"