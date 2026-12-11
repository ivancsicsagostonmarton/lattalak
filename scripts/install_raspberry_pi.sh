#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV_DIR="${PROJECT_DIR}/.venv"
PASSWORD_FILE="/etc/mosquitto/passwd-adaptive-lighting"
CONFIG_FILE="/etc/mosquitto/conf.d/adaptive-lighting.conf"

MQTT_USERNAME="${MQTT_USERNAME:?Add meg az MQTT_USERNAME környezeti változót}"
MQTT_PASSWORD="${MQTT_PASSWORD:?Add meg az MQTT_PASSWORD környezeti változót}"

printf 'Mosquitto és Python környezet telepítése...\n'
sudo apt-get update
sudo apt-get install -y mosquitto mosquitto-clients python3-venv

# Felhasználó létrehozása. A -c mindig újraírja a fájlt, régi user nem marad.
sudo mosquitto_passwd -b -c "${PASSWORD_FILE}" "${MQTT_USERNAME}" "${MQTT_PASSWORD}"
sudo chown root:mosquitto "${PASSWORD_FILE}"
sudo chmod 0640 "${PASSWORD_FILE}"

sudo install -m 0644 "${PROJECT_DIR}/mosquitto/mosquitto.conf" "${CONFIG_FILE}"
sudo systemctl enable mosquitto
sudo systemctl restart mosquitto

# NTP szerver a node-oknak, hogy internet nélkül is legyen közös idő. Ha a Pi-nek
# sincs netje, a saját órájáról ad időt (local stratum).
sudo apt-get install -y chrony
CHRONY_SNIPPET="/etc/chrony/conf.d/adaptive-lighting.conf"
sudo mkdir -p /etc/chrony/conf.d
printf 'allow 192.168.0.0/16\nallow 10.0.0.0/8\nallow 172.16.0.0/12\nlocal stratum 10\n' \
    | sudo tee "${CHRONY_SNIPPET}" >/dev/null
sudo systemctl enable chrony
sudo systemctl restart chrony

python3 -m venv "${VENV_DIR}"
"${VENV_DIR}/bin/python" -m pip install --upgrade pip
"${VENV_DIR}/bin/python" -m pip install -e "${PROJECT_DIR}"

cat <<EOF

A telepítés elkészült.

A vezérlő indításához add meg a broker hitelesítő adatait:
  export MQTT_HOST=127.0.0.1
  export MQTT_USERNAME=${MQTT_USERNAME}
  export MQTT_PASSWORD=<a megadott jelszó>

Konfiguráció ellenőrzése:
  ${VENV_DIR}/bin/adaptive-lighting --config ${PROJECT_DIR}/config/system.toml check-config
EOF
