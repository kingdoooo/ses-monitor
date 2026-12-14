#!/usr/bin/env bash
# Local Grafana with IAM Roles Anywhere (no long-lived keys, no hourly credential refresh).
# Everything is written to grafana/.rolesanywhere/ (git-ignored, mode 700/600).
#
#   scripts/grafana-rolesanywhere.sh pki
#       Test-only PKI: a self-signed CA, one Grafana client certificate (CN below) and one
#       certificate with another CN for the negative test. The CA private key is deleted
#       afterwards, so no further certificates can be issued from this CA.
#       Real deployments use the customer's own CA (or AWS Private CA) instead.
#   scripts/grafana-rolesanywhere.sh helper
#       Download aws_signing_helper (Linux aarch64, for the Grafana container) and check its SHA256.
#       Only arm64 Docker hosts: on another architecture, download that build from the IAM Roles Anywhere
#       user guide yourself, check its published SHA256 and put it in grafana/.rolesanywhere/bin/.
#   scripts/grafana-rolesanywhere.sh config <trust-anchor-arn> <profile-arn> <role-arn> <region>
#       Write the AWS config file the container uses (credential_process = aws_signing_helper).
set -euo pipefail

CN="${SES_MONITOR_GRAFANA_CN:-ses-monitor-grafana-local}"
DIR="$(cd "$(dirname "$0")/../grafana" && pwd)/.rolesanywhere"
IN_CONTAINER=/etc/ses-monitor-rolesanywhere
HELPER_VERSION=1.8.6
HELPER_URL="https://rolesanywhere.amazonaws.com/releases/$HELPER_VERSION/Aarch64/Linux/Amzn2023/aws_signing_helper"
HELPER_SHA256=b8a1800a9f483674a376170e1eabc0796a4ad3b7ac048670de9346975e9925dc  # from the IAM Roles Anywhere user guide

umask 077
mkdir -p "$DIR"

issue() {  # issue <name> <common-name>
  openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$DIR/$1.key" 2>/dev/null
  openssl req -new -key "$DIR/$1.key" -subj "/CN=$2" -out "$DIR/$1.csr"
  printf 'basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=clientAuth\n' > "$DIR/$1.ext"
  openssl x509 -req -in "$DIR/$1.csr" -CA "$DIR/ca.pem" -CAkey "$DIR/ca.key" -sha256 -days 90 \
    -set_serial "0x$(openssl rand -hex 16)" -extfile "$DIR/$1.ext" -out "$DIR/$1.pem" 2>/dev/null
  rm -f "$DIR/$1.csr" "$DIR/$1.ext"
}

case "${1:-}" in
  pki)
    [ -e "$DIR/ca.pem" ] && { echo "refusing: $DIR/ca.pem exists (delete the directory to start over)" >&2; exit 1; }
    openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$DIR/ca.key" 2>/dev/null
    openssl req -x509 -new -key "$DIR/ca.key" -sha256 -days 365 -subj "/CN=ses-monitor local test CA" \
      -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign" -out "$DIR/ca.pem"
    issue grafana "$CN"
    issue other "not-$CN"
    rm -f "$DIR/ca.key"
    chmod 644 "$DIR/ca.pem" "$DIR/grafana.pem" "$DIR/other.pem"
    echo "wrote $DIR/{ca,grafana,other}.pem and keys; CA private key deleted"
    ;;
  helper)
    arch="$(docker version --format '{{.Server.Arch}}' 2>/dev/null || uname -m)"
    case "$arch" in
      arm64|aarch64) ;;
      *) echo "refusing: Docker runs $arch containers, but this script only knows the checksum of the arm64" \
              "(aarch64) helper; download the $arch build from the IAM Roles Anywhere user guide and verify it" >&2
         exit 1 ;;
    esac
    mkdir -p "$DIR/bin"
    tmp="$(mktemp "$DIR/bin/.aws_signing_helper.XXXXXX")"
    trap 'rm -f "$tmp"' EXIT
    curl -fsSL -o "$tmp" "$HELPER_URL"
    echo "$HELPER_SHA256  $tmp" | shasum -a 256 -c - >/dev/null
    chmod 755 "$DIR/bin" "$tmp"
    mv -f "$tmp" "$DIR/bin/aws_signing_helper"   # replace only after the checksum matched
    trap - EXIT
    echo "installed $DIR/bin/aws_signing_helper ($HELPER_VERSION, SHA256 verified)"
    ;;
  config)
    [ $# -eq 5 ] || { echo "usage: $0 config <trust-anchor-arn> <profile-arn> <role-arn> <region>" >&2; exit 2; }
    cat > "$DIR/aws-config" <<EOF
[default]
region = $5
credential_process = $IN_CONTAINER/bin/aws_signing_helper credential-process --certificate $IN_CONTAINER/grafana.pem --private-key $IN_CONTAINER/grafana.key --trust-anchor-arn $2 --profile-arn $3 --role-arn $4
EOF
    echo "wrote $DIR/aws-config"
    ;;
  *)
    sed -n '2,15p' "$0"; exit 2 ;;
esac
