#!/usr/bin/env bash
# Run BEFORE every update/redeploy. Exits non-zero (and tells you why) if customer data is not safe.
#   SMS_DATA_DIR=/data bash scripts/predeploy_check.sh
set -euo pipefail
cd "$(dirname "$0")/.."
echo "1/3 Data location"; python manage.py status
echo "2/3 Full backup (written + verified)"; OUT=$(python manage.py full-backup | head -1); echo "$OUT"
FILE=${OUT#*: }
echo "3/3 Re-verify the backup from disk"; python manage.py verify-backup "$FILE"
echo "OK. Download that file to your own computer, then deploy."
