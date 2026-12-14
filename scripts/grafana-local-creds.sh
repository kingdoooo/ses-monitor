#!/usr/bin/env bash
# Write temporary credentials of the Grafana read-only role for the local Grafana container.
# The current AWS CLI identity assumes SES_MONITOR_GRAFANA_ROLE_ARN (base stack output GrafanaRoleArn; the base
# stack's GrafanaTrustedRoleArn must be that identity's role), so the container never holds the operator's own,
# usually much broader, session. The credentials expire after one hour; rerun the script to refresh them.
set -euo pipefail
: "${SES_MONITOR_GRAFANA_ROLE_ARN:?set SES_MONITOR_GRAFANA_ROLE_ARN (base stack output GrafanaRoleArn)}"
dir="$(cd "$(dirname "$0")/../grafana" && pwd)"
out="$dir/.aws-readonly-session.env"   # new name: an old .aws-session.env may hold your own session
umask 077
tmp="$(mktemp "$dir/.aws-readonly-session.env.XXXXXX")"   # git-ignored like the file itself
trap 'rm -f "$tmp"' EXIT

args=(sts assume-role --role-arn "$SES_MONITOR_GRAFANA_ROLE_ARN" --role-session-name ses-monitor-grafana-local
      --duration-seconds 3600 --query Credentials --output json)
[ -n "${SES_MONITOR_GRAFANA_EXTERNAL_ID:-}" ] && args+=(--external-id "$SES_MONITOR_GRAFANA_EXTERNAL_ID")
aws "${args[@]}" | python3 -c '
import json, sys
c = json.load(sys.stdin)
vals = {"AWS_ACCESS_KEY_ID": c.get("AccessKeyId"), "AWS_SECRET_ACCESS_KEY": c.get("SecretAccessKey"),
        "AWS_SESSION_TOKEN": c.get("SessionToken")}
if not all(vals.values()):
    sys.exit("refusing: assume-role returned no complete temporary credentials")
print("".join(f"{k}={v}\n" for k, v in vals.items()), end="")
' > "$tmp"
chmod 600 "$tmp"
mv -f "$tmp" "$out"   # atomic: the old session stays in place until the new one is complete
trap - EXIT
echo "wrote $out (read-only role session, mode 600, git-ignored)"
echo "Grafana reads it only when the container is created; apply it with:"
echo "  cd grafana && docker compose -f docker-compose.yml -f docker-compose.session.yml up -d --force-recreate"
[ -e "$dir/.aws-session.env" ] && echo "note: delete $dir/.aws-session.env (written by an older version; it may hold your own session)" >&2
exit 0
