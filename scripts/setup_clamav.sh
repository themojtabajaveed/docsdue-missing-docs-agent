#!/bin/sh
# Install ClamAV (free, open source) and download its signature database. Needs root and network access to the Ubuntu mirrors and to
# database.clamav.net (the only host freshclam contacts). Re-run to refresh signatures; the scanner refuses signatures older than 3 days.
# Behind a TLS-re-terminating proxy, set MDA_CA_BUNDLE to its CA bundle: freshclam drops to the 'clamav' user, so the bundle is copied to a
# world-readable path first (it is a public certificate list, not a secret).
set -eu
if ! command -v clamd >/dev/null 2>&1 && [ ! -x /usr/sbin/clamd ]; then
  apt-get update -q
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q clamav clamav-daemon
fi
systemctl stop clamav-freshclam 2>/dev/null || true
if [ -n "${MDA_CA_BUNDLE:-}" ]; then
  install -m 644 "$MDA_CA_BUNDLE" /etc/ssl/certs/mda-freshclam-ca.pem
  export CURL_CA_BUNDLE=/etc/ssl/certs/mda-freshclam-ca.pem
fi
freshclam --stdout
clamscan --version
