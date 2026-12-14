#!/usr/bin/env bash
# Security and compliance check of the built templates (dist/) with cfn-guard and the
# AWS Guard Rules Registry, pinned to one commit so every run uses the same rules.
# Needs cfn-guard (brew install cloudformation-guard), curl and tar; run `python3 scripts/build.py` first.
# Rules that do not apply carry Metadata.guard.SuppressedRules in the templates; reasons are in docs/test-status.md.
set -euo pipefail

REGISTRY_SHA=7f7340c26ae5d5e8874651dbffeb12e0e9f505b6  # aws-cloudformation/aws-guard-rules-registry main, 2024-03-23
cd "$(dirname "$0")/.."

RULES="${TMPDIR:-/tmp}/ses-monitor-guard-rules-$REGISTRY_SHA"
if [ ! -d "$RULES" ]; then
  tmp=$(mktemp -d)
  curl -fsSL "https://github.com/aws-cloudformation/aws-guard-rules-registry/archive/$REGISTRY_SHA.tar.gz" | tar xz -C "$tmp"
  mv "$tmp/aws-guard-rules-registry-$REGISTRY_SHA/rules/aws" "$RULES"
  rm -rf "$tmp"
fi

status=0
for t in dist/ses-monitor-base.yaml dist/ses-monitor-quick.yaml grafana/rolesanywhere.yaml; do
  if cfn-guard validate --rules "$RULES" --data "$t" --show-summary fail; then
    echo "PASS  $t"
  else
    status=1
    echo "FAIL  $t"
  fi
done
exit $status
