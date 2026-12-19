#!/bin/bash
# Gives SupportProxy the TLS certificate Caddy keeps for this host, so a browser can open the wss:// video
# streams on its video ports (the viewer's Live button). SupportProxy reads fullchain.pem and privkey.pem from
# its working directory only when it starts, so it is restarted when the certificate has changed.
# Run as root, by supportproxy-cert-sync.timer. The result goes to a small JSON file that AP_FileServer shows
# to administrators when it is a failure or the certificate is close to expiring.
#   usage: supportproxy-cert-sync.sh HOSTNAME
set -u
HOST=${1:?usage: supportproxy-cert-sync.sh HOSTNAME}
CADDY=${CADDY_CERTS:-/var/lib/caddy/.local/share/caddy/certificates/acme-v02.api.letsencrypt.org-directory}/$HOST/$HOST
PROXY_DIR=${PROXY_DIR:-/home/support/proxy}
PROXY_USER=${PROXY_USER:-support}
STATUS=${STATUS_FILE:-/var/lib/ap-fileserver/proxy-cert.json}
STATUS_OWNER=${STATUS_OWNER:-apfs}
VIDEO_PORT=${VIDEO_PORT:-40101}  # any port that has a video slot: used to check the proxy serves the new certificate

expires=""
report() {  # report true|false MESSAGE
    # the data folder belongs to the app's user, so write to a new file with a random name (mktemp never follows a
    # link) and rename it into place, which replaces a link at $STATUS instead of following it
    local tmp; tmp=$(mktemp "$STATUS.XXXXXX") || return 1
    printf '{"ok": %s, "checked": "%s", "message": "%s", "expires": "%s"}\n' "$1" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$2" "$expires" >"$tmp"
    chown "$STATUS_OWNER" "$tmp" 2>/dev/null; chmod 644 "$tmp"; mv -T "$tmp" "$STATUS"
}
fail() { report false "$1"; echo "supportproxy-cert-sync: $1" >&2; exit 1; }

[ -r "$CADDY.crt" ] && [ -r "$CADDY.key" ] || fail "Caddy has no certificate for $HOST yet ($CADDY.crt)"
expires=$(openssl x509 -in "$CADDY.crt" -noout -enddate | cut -d= -f2) || fail "cannot read Caddy's certificate"
expires=$(date -u -d "$expires" +%Y-%m-%d)
openssl x509 -in "$CADDY.crt" -noout -checkend 0 >/dev/null || fail "Caddy's certificate for $HOST has expired ($expires)"
[ "$(openssl x509 -in "$CADDY.crt" -noout -pubkey | sha256sum)" = "$(openssl pkey -in "$CADDY.key" -pubout | sha256sum)" ] \
    || fail "Caddy's certificate and key do not match"

if cmp -s "$CADDY.crt" "$PROXY_DIR/fullchain.pem" && cmp -s "$CADDY.key" "$PROXY_DIR/privkey.pem"; then
    changed=""
else
    install -o "$PROXY_USER" -g "$PROXY_USER" -m 600 "$CADDY.crt" "$PROXY_DIR/fullchain.pem" || fail "cannot write $PROXY_DIR/fullchain.pem"
    install -o "$PROXY_USER" -g "$PROXY_USER" -m 600 "$CADDY.key" "$PROXY_DIR/privkey.pem" || fail "cannot write $PROXY_DIR/privkey.pem"
    systemctl restart supportproxy || fail "the new certificate is in place but SupportProxy would not restart"
    changed=1
fi

# what the proxy is serving now (a restart may need a moment to start listening)
served=""
for _ in 1 2 3 4 5 6; do
    served=$(echo | timeout 10 openssl s_client -connect "127.0.0.1:$VIDEO_PORT" -servername "$HOST" 2>/dev/null | openssl x509 -noout -enddate 2>/dev/null | cut -d= -f2)
    [ -n "$served" ] && break
    sleep 5
done
[ -n "$served" ] || fail "SupportProxy is not serving TLS on video port $VIDEO_PORT"
[ "$(date -u -d "$served" +%Y-%m-%d)" = "$expires" ] || fail "SupportProxy still serves a certificate that expires $(date -u -d "$served" +%Y-%m-%d), not $expires: restart it"
if [ -n "$changed" ]; then report true "updated and restarted SupportProxy"; else report true "already up to date"; fi
