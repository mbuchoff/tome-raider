#!/usr/bin/env bash
# Deploys the Tome Raider proof of concept to Azure App Service on the Free (F1) tier, in the personal subscription only.
#
# Reads private files from SHELFSCAN_PRIVATE_DIR, defaulting to the checkout's parent.
# azure.md supplies the service principal, anthropic.md the Claude API key, and admin-claude-key.md an optional Admin API key,
# used only for spending. azure-storage.md supplies the paired store, shelfscan.md the app name and sign-in settings,
# and web-pubsub.md the live connection. App settings are passed through a private file.
#
# usage: AZURE_CONFIG_DIR=<an isolated az profile folder> ./deploy.sh [--missing-tables | --settings-only | --resume-rollout OWNER | --rollback INVENTORY]
#   --missing-tables  list the missing conversation tables without creating them
#   --rollback        package the pinned legacy build using the current private rollback inventory
#   --settings-only   update the app settings (for example after rotating an Anthropic key) without redeploying code
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
PRIVATE_DIR=${SHELFSCAN_PRIVATE_DIR:-$(cd "$HERE/.." && pwd)}
RG=norris-bookshelf
PLAN=norris-shelfscan-centralus
: "${AZURE_CONFIG_DIR:?set AZURE_CONFIG_DIR to an isolated az profile folder, so a work login is never used}"
export AZURE_CONFIG_DIR

cd "$HERE"
PYTHON=${SHELFSCAN_PYTHON:-python3}
mode="${1:-}"
resume=()
case "$mode" in
  "") [ "$#" -eq 0 ] || exit 2 ;;
  --missing-tables|--settings-only) [ "$#" -eq 1 ] || exit 2 ;;
  --rollback) [ "$#" -eq 2 ] && [ -f "$2" ] || exit 2 ;;
  --resume-rollout)
    [ "$#" -eq 2 ] && [[ "$2" =~ ^[a-f0-9]{32}$ ]] || exit 2
    resume=(--resume-rollout "$2")
    mode=
    ;;
  *) echo "Usage: $0 [--missing-tables | --settings-only | --resume-rollout OWNER | --rollback INVENTORY]" >&2; exit 2 ;;
esac
: "${AZURE_STORAGE_CONNECTION_STRING:?use the same paired connection used during cutover}"
if [ "$mode" = "--missing-tables" ]; then
  exec "$PYTHON" -m tools.deploy_preflight missing
fi
if [ "$mode" != "--rollback" ]; then
  if [ ! -s "$PRIVATE_DIR/web-pubsub.md" ]; then
    echo "The private web-pubsub.md file is required." >&2
    exit 1
  fi
fi
if [ -n "$(git status --porcelain)" ]; then
  echo "Commit your changes before deploying." >&2
  exit 1
fi
if [ -z "$mode" ]; then
  git fetch origin main
  MAIN=$(git rev-parse FETCH_HEAD)
  "$PYTHON" -m tests.versions_check --main "$MAIN"
  "$PYTHON" -m tools.public_check --base "$MAIN"
fi
set -a; . "$PRIVATE_DIR/azure.md"; set +a
case "$AZURE_TENANT_ID" in 5d70cd3b*) echo "refusing: that is the ParcelShield tenant" >&2; exit 1;; esac
az login --service-principal -u "$AZURE_CLIENT_ID" -p "$AZURE_CLIENT_SECRET" --tenant "$AZURE_TENANT_ID" -o none
az account set -s "$AZURE_SUBSCRIPTION_ID"

# Resource provisioning is a separate operation.
set -a; . "$PRIVATE_DIR/shelfscan.md"; set +a
APP="$SHELFSCAN_APP"
az appservice plan show -g "$RG" -n "$PLAN" -o none
az webapp show -g "$RG" -n "$APP" -o none

# settings, from a temporary file that only this user can read
mkdir -p var
umask 077
TMP=$(mktemp -d "$HERE/var/deploy.XXXXXX"); trap 'rm -rf "$TMP"' EXIT
"$PYTHON" - "$PRIVATE_DIR/anthropic.md" "$TMP/settings.json" "$PRIVATE_DIR/admin-claude-key.md" "$PRIVATE_DIR/azure-storage.md" "$PRIVATE_DIR/web-pubsub.md" "$mode" <<'EOF'
import json, os, re, sys
key = re.search(r'sk-ant-[A-Za-z0-9_-]+', open(sys.argv[1]).read()).group(0)
admin = re.search(r'sk-ant-admin[A-Za-z0-9_-]+', open(sys.argv[3]).read()) if os.path.exists(sys.argv[3]) else None
if os.path.exists(sys.argv[3]) and not admin: sys.exit('admin-claude-key.md has no Admin API key (sk-ant-admin...) in it')
s = {'ANTHROPIC_API_KEY': key, 'SHELFSCAN_PASSCODE': os.environ['SHELFSCAN_PASSCODE'], 'SHELFSCAN_SECRET': os.environ['SHELFSCAN_SECRET'],
     'SHELFSCAN_HOME': '/home/shelfscan', 'SHELFSCAN_PHOTO_CAP': '2.00', 'SHELFSCAN_DAILY_CAP': '10.00', 'SCM_DO_BUILD_DURING_DEPLOYMENT': 'true'}
if admin: s['ANTHROPIC_ADMIN_KEY'] = admin.group(0)
storage = re.search(r'AZURE_STORAGE_CONNECTION_STRING=(\S+)', open(sys.argv[4]).read())
if not storage: sys.exit('azure-storage.md has no AZURE_STORAGE_CONNECTION_STRING= line')
s.update(AZURE_STORAGE_CONNECTION_STRING=storage.group(1), SHELFSCAN_CONTAINER=os.environ.get('SHELFSCAN_CONTAINER') or 'shelfscan')
if sys.argv[6] != '--rollback':
    from shelfscan.live import connection_from_file

    try:
        connection = connection_from_file(sys.argv[5])
    except ValueError as exc:
        sys.exit(str(exc))
    s['SHELFSCAN_WEB_PUBSUB'] = 'off' if os.environ.get('SHELFSCAN_LIVE') == 'off' else connection
json.dump([{'name': k, 'value': v, 'slotSetting': False} for k, v in s.items()], open(sys.argv[2], 'w'))
EOF
if [ "$mode" = "--rollback" ]; then
  "$PYTHON" -m tools.release_check "$TMP/settings.json" --rollback "$2"
elif [ -z "$mode" ] && [ "${#resume[@]}" -gt 0 ]; then
  "$PYTHON" -m tools.release_check "$TMP/settings.json" "${resume[@]}"
else
  "$PYTHON" -m tools.release_check "$TMP/settings.json"
fi

STARTUP=app:app
if [ -z "$mode" ]; then
  export SHELFSCAN_HOME="$TMP"
  "$PYTHON" -m tools.migrate_sales_data --azure --verify
  owner=$("$PYTHON" -c 'import secrets; print(secrets.token_hex(16))')
  echo "Rollout owner: $owner"
  "$PYTHON" -m tools.deploy_preflight begin-rollout "$owner" ${resume[@]+"${resume[@]}"}
  "$PYTHON" -m tools.deploy_preflight missing
  "$PYTHON" -m tools.replay --prepare "$TMP/replay.json" --by deploy.sh --azure
fi

if [ "$mode" != "--settings-only" ]; then
  REVISION=$(git rev-parse HEAD)
  if [ "$mode" = "--rollback" ]; then
    REVISION=$("$PYTHON" -c 'from shelfscan.version import ROLLBACK_REVISION; print(ROLLBACK_REVISION)')
    STARTUP=legacy_release:app
  fi
  git archive --format=zip -o "$TMP/app.zip" "$REVISION" app.py requirements.txt shelfscan templates pages data tools
  "$PYTHON" - "$TMP/app.zip" "$REVISION" "$mode" <<'EOF'
import json, sys, zipfile
with zipfile.ZipFile(sys.argv[1], 'a', zipfile.ZIP_DEFLATED) as archive:
    archive.writestr('version.json', json.dumps({'sha': sys.argv[2]}))
    if sys.argv[3] == '--rollback':
        archive.writestr('legacy_release.py', """from app import app
from flask import request
from shelfscan import version

@app.after_request
def revision_header(response):
    if request.path == '/healthz':
        response.headers['X-Shelfscan-Commit'] = version.baseline()['sha']
    return response
""")
EOF
  if [ -z "$mode" ]; then
    "$PYTHON" -m tools.deploy_preflight require-rollout "$owner"
    "$PYTHON" -m tools.deploy_preflight create
    "$PYTHON" -m tools.replay --publish "$TMP/replay.json" --by deploy.sh --azure
  fi
fi

if [ -z "$mode" ]; then "$PYTHON" -m tools.deploy_preflight require-rollout "$owner"; fi
az webapp config appsettings set -g "$RG" -n "$APP" --settings "@$TMP/settings.json" -o none
if [ "$mode" = "--settings-only" ]; then
  az webapp restart -g "$RG" -n "$APP" -o none
else
  az webapp config set -g "$RG" -n "$APP" -o none \
    --startup-file "gunicorn --bind=0.0.0.0 --workers 1 --threads 8 --timeout 120 $STARTUP"
  az webapp deploy -g "$RG" -n "$APP" --src-path "$TMP/app.zip" --type zip --timeout 900000 -o none
fi

URL="https://$APP.azurewebsites.net"
health="$URL/healthz"
if [ "$mode" != "--settings-only" ]; then health="$health?version=$REVISION"; fi
if [ "$mode" = "--settings-only" ] && [ "${SHELFSCAN_LIVE:-}" = off ]; then health="$health?live=off"; fi
for i in $(seq 1 "${SHELFSCAN_READY_ATTEMPTS:-40}"); do
  : > "$TMP/health.headers"
  code=$(curl -s -D "$TMP/health.headers" -o /dev/null -w '%{http_code}' --max-time 60 "$health" || true)
  served=$(awk 'tolower($1) == "x-shelfscan-commit:" {sub(/[[:space:]]+$/, "", $2); print $2}' "$TMP/health.headers")
  if [ "$code" = 200 ] && { [ "$mode" = "--settings-only" ] || [ "$served" = "$REVISION" ]; }; then
    if [ -z "$mode" ]; then
      "$PYTHON" -m tools.deploy_preflight finish-rollout "$owner"
      if [ -n "${SHELFSCAN_CANDIDATE:-}" ]; then
        "$PYTHON" -m tools.promote_candidate --candidate "$SHELFSCAN_CANDIDATE"
      fi
    fi
    if [ "$mode" = "--settings-only" ] && [ "${SHELFSCAN_LIVE:-}" = off ]; then
      "$PYTHON" -m tools.stop_live "$PRIVATE_DIR/web-pubsub.md"
    fi
    echo "up: $URL"
    exit 0
  fi
  if [ "$i" -lt "${SHELFSCAN_READY_ATTEMPTS:-40}" ]; then sleep 15; fi
done
echo "not answering from the expected build at $URL/healthz; check the log stream in the Azure portal" >&2
exit 1
