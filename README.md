# Personal assistant bot

Spec: `CLAUDE.md` (local only, not in the repo).

## Dev (Mac)
```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
cp .env.example .env && chmod 600 .env   # fill it in
mkdir -p data && .venv/bin/alembic upgrade head
.venv/bin/python -m app.main
.venv/bin/ruff check . && .venv/bin/mypy && .venv/bin/pytest
```
Stop the VPS bot first: two pollers on one token conflict.

## Deploy (VPS)
```bash
ssh-copy-id root@<vps-ip>
scp deploy/harden.sh root@<vps-ip>: && ssh root@<vps-ip> bash harden.sh
rsync -av --exclude .venv --exclude .env --exclude data ./ root@<vps-ip>:/opt/assistant/
scp .env root@<vps-ip>:/opt/assistant/.env && ssh root@<vps-ip> chmod 600 /opt/assistant/.env
ssh root@<vps-ip> 'cd /opt/assistant && docker compose up -d --build && docker compose logs -f'
```
