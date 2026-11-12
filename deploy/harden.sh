#!/usr/bin/env bash
# One-time setup for a fresh Ubuntu 24.04 VPS. Run as root, AFTER key login works:
#   ssh-copy-id root@<vps-ip>
#   scp deploy/harden.sh root@<vps-ip>: && ssh root@<vps-ip> bash harden.sh
set -euo pipefail

[ -s /root/.ssh/authorized_keys ] || {
  echo "No key in /root/.ssh/authorized_keys. Aborting so you don't get locked out." >&2
  exit 1
}

export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a
APT=(apt-get -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold)
apt-get update
"${APT[@]}" upgrade
"${APT[@]}" install ufw fail2ban python3-systemd unattended-upgrades docker.io docker-compose-v2

# SSH: keys only. 00- sorts before cloud-init's 50- file, and sshd keeps the first value it reads.
cat > /etc/ssh/sshd_config.d/00-hardening.conf <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
EOF
sshd -t
systemctl try-reload-or-restart ssh

# Firewall: SSH only. Open 80/443 in Phase 5/6 when Caddy arrives.
ufw default deny incoming
ufw default allow outgoing
ufw allow OpenSSH
ufw --force enable

# fail2ban on SSH, reading journald (24.04 images may lack /var/log/auth.log)
cat > /etc/fail2ban/jail.local <<'EOF'
[sshd]
enabled = true
backend = systemd
EOF
systemctl enable fail2ban
systemctl restart fail2ban

# Automatic security updates
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF

systemctl enable --now docker
echo "Done. Test a NEW ssh session before closing this one."
