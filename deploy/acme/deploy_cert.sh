#!/bin/bash
# acme.sh reload hook for ap2cloud: normalise the Let's Encrypt chain, validate it,
# atomically install it as fullchain2.pem and restart the fake cloud.
# Any failure here makes acme.sh report an error; the previously installed chain stays in place.
#
# Usage: set CERTS to the directory acme.sh writes fullchain.pem + key.pem into (see issue-cert.md).
set -u
CERTS=${CERTS:-/opt/acepro2-cloud/server/certs}
SRC=$CERTS/fullchain.pem    # written by acme.sh --install-cert
DST=$CERTS/fullchain2.pem    # read by fake_cloud.py
KEY=$CERTS/key.pem
LOG=$CERTS/deploy.log

log(){ echo "$(date '+%F %T') $*" >> "$LOG"; }
fail(){ log "DEPLOY FAILED: $*"; exit 1; }

[ -s "$SRC" ] || fail "missing $SRC"
[ -s "$KEY" ] || fail "missing $KEY"

# 1. normalise: exactly one newline between PEM blocks. acme.sh's fullchain.cer concatenates
#    certificates without a separating newline, which makes some TLS stacks see only the leaf.
TMP=$(mktemp)
python3 - "$SRC" > "$TMP" <<'PY' || fail "normalise"
import re, sys
data = open(sys.argv[1], 'rb').read().decode('ascii', 'replace')
blocks = re.findall(r'-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----', data, re.S)
sys.stdout.write(''.join(b + '\n' for b in blocks))
PY

# 2. validate: chain has >= 2 certificates, leaf has >= 30 days left and matches key.pem.
N=$(grep -c 'BEGIN CERTIFICATE' "$TMP")
[ "$N" -ge 2 ] || fail "chain has only $N cert(s)"
openssl x509 -in "$TMP" -noout -checkend 2592000 >/dev/null 2>&1 || fail "leaf expires within 30 days"
PUB1=$(openssl x509 -in "$TMP" -noout -pubkey 2>/dev/null | openssl sha256)
PUB2=$(openssl pkey -in "$KEY" -pubout 2>/dev/null | openssl sha256)
[ -n "$PUB1" ] && [ "$PUB1" = "$PUB2" ] || fail "leaf public key does not match key.pem"

# 3. install atomically, restart, and verify that the service now serves this leaf.
cp "$TMP" "$DST.tmp" && chmod 600 "$DST.tmp" && mv -f "$DST.tmp" "$DST"
rm -f "$TMP"
chmod 600 "$KEY" "$SRC"
PORT=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("https_port", 8443))' "${CONFIG:-/opt/acepro2-cloud/server/config.json}")
sudo -n /bin/systemctl restart ap2cloud.service || fail "service restart"
sleep 2
SERVED=$(echo | openssl s_client -connect 127.0.0.1:$PORT -servername service-cloud-test.insta360.com 2>/dev/null | openssl x509 -noout -fingerprint -sha256 2>/dev/null)
LOCAL=$(openssl x509 -in "$DST" -noout -fingerprint -sha256)
[ -n "$SERVED" ] && [ "$SERVED" = "$LOCAL" ] || fail "served leaf differs from installed chain"
log "DEPLOY OK: $N certs in chain, expiry $(openssl x509 -in "$DST" -noout -enddate | cut -d= -f2)"
exit 0

