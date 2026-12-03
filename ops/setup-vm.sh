#!/usr/bin/env bash
# Préparation et durcissement de la VM freebox-mcp-stack.
# À lancer en root depuis le Mac, une fois après la création de la VM
# (idempotent : peut être relancé sans risque) :
#   ssh freebox-mcp-stack 'sudo bash -s' < ops/setup-vm.sh
# Le Mac doit être sur le réseau local : le pare-feu n'autorise SSH que depuis LAN_SUBNET.
set -euo pipefail

LAN_SUBNET="${LAN_SUBNET:-192.168.0.0/24}"
VM_HOSTNAME="${VM_HOSTNAME:-freebox-mcp-stack}"
export DEBIAN_FRONTEND=noninteractive

echo "==> Paquets (rsync pour sync.sh, cron pour ops/crontab, outils de sécurité)"
apt-get update
apt-get -y full-upgrade
apt-get install -y rsync cron ufw unattended-upgrades curl ca-certificates
systemctl enable --now cron

echo "==> Fuseau horaire et nom de la machine"
timedatectl set-timezone Europe/Paris
hostnamectl set-hostname "$VM_HOSTNAME"

echo "==> Mises à jour de sécurité automatiques"
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF

echo "==> SSH : connexion par clé uniquement, pas de root"
cat > /etc/ssh/sshd_config.d/99-hardening.conf <<'EOF'
PasswordAuthentication no
PermitRootLogin no
KbdInteractiveAuthentication no
EOF
sshd -t
systemctl restart ssh

echo "==> Pare-feu : SSH depuis le réseau local uniquement, web ouvert"
ufw default deny incoming
ufw default allow outgoing
ufw allow from "$LAN_SUBNET" to any port 22 proto tcp
ufw allow 80/tcp
ufw allow 443/tcp
ufw allow 443/udp
ufw --force enable

echo "==> Swap de 2 Go (indispensable avec 1 Go de RAM)"
if ! swapon --show | grep -q '^/swapfile'; then
  if [ ! -f /swapfile ]; then
    fallocate -l 2G /swapfile
    chmod 600 /swapfile
    mkswap /swapfile
  fi
  swapon /swapfile
fi
grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
echo 'vm.swappiness=10' > /etc/sysctl.d/99-swappiness.conf
sysctl --system >/dev/null

echo "==> Redémarrage périodique : tous les 10 jours, à 2 h du matin"
# Un timer systemd lance chaque nuit à 2 h un script qui ne redémarre la VM
# que si elle tourne depuis au moins 10 jours : l'intervalle repart donc aussi
# de zéro après un redémarrage manuel. Applique les mises à jour du noyau.
cat > /usr/local/sbin/periodic-reboot <<'EOF'
#!/bin/sh
# Redémarre la VM si elle tourne depuis au moins 10 jours (tolérance d'1 h).
UPTIME=$(cut -d. -f1 /proc/uptime)
if [ "$UPTIME" -ge $((10 * 86400 - 3600)) ]; then
  logger -t periodic-reboot "Uptime ${UPTIME}s : redémarrage périodique"
  /sbin/shutdown -r now "Redémarrage périodique (10 jours)"
fi
EOF
chmod 755 /usr/local/sbin/periodic-reboot
cat > /etc/systemd/system/periodic-reboot.service <<'EOF'
[Unit]
Description=Redémarrage périodique de la VM (tous les 10 jours)

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/periodic-reboot
EOF
cat > /etc/systemd/system/periodic-reboot.timer <<'EOF'
[Unit]
Description=Vérification quotidienne à 2 h du redémarrage périodique

[Timer]
OnCalendar=*-*-* 02:00:00
Persistent=false

[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
systemctl enable --now periodic-reboot.timer
# Docker (s'il est installé) doit redémarrer avec la VM ; les conteneurs
# repartent seuls grâce à "restart: unless-stopped"
if systemctl list-unit-files docker.service >/dev/null 2>&1; then
  systemctl enable docker >/dev/null 2>&1 || true
fi

echo "==> Terminé"
ufw status verbose
swapon --show
free -h
systemctl list-timers periodic-reboot.timer --no-pager
