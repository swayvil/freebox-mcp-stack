#!/bin/sh
# Envoie ~/workspace/freebox-mcp-stack vers /opt/freebox-mcp-stack sur la VM (raccourci SSH "freebox-mcp-stack", §2.2).
# Sans --delete : un fichier supprimé en local n'est PAS supprimé sur la VM.
set -e
cd "$(dirname "$0")"
rsync -av --exclude-from=.rsync-exclude ./ "freebox-mcp-stack:/opt/freebox-mcp-stack/"

# Installe les tâches planifiées de la VM depuis ops/crontab (remplace la crontab de freebox)
ssh freebox-mcp-stack 'crontab /opt/freebox-mcp-stack/ops/crontab && echo "Crontab installée :" && crontab -l | grep -v "^#" | grep -v "^$"'
