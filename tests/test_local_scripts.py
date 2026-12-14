"""Local Grafana helper scripts and compose files (review round 1: R1-16, R1-17, R1-18, R1-19, R1-29).
The scripts run on copies in a temporary tree with fake aws / curl / shasum / docker commands."""
import os
import pathlib
import shutil
import stat
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
BASH = shutil.which("bash")


def _tree(tmp_path, script):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "grafana").mkdir()
    (tmp_path / "bin").mkdir()
    shutil.copy(ROOT / "scripts" / script, tmp_path / "scripts" / script)
    return tmp_path


def _fake(tmp_path, name, body):
    p = tmp_path / "bin" / name
    p.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    p.chmod(0o755)


def _run(tmp_path, script, *args, **env):
    e = {"PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin", "HOME": str(tmp_path), **env}
    return subprocess.run([BASH, str(tmp_path / "scripts" / script), *args], env=e, capture_output=True, text=True)


ASSUME_OK = """echo "$@" >> "$(dirname "$0")/../aws-args"
cat <<'J'
{"AccessKeyId": "ASIAROLE", "SecretAccessKey": "rolesecret", "SessionToken": "roletoken", "Expiration": "x"}
J
"""


@pytest.fixture
def creds(tmp_path):
    return _tree(tmp_path, "grafana-local-creds.sh")


def test_container_gets_only_the_read_role_session(creds):
    _fake(creds, "aws", ASSUME_OK)
    r = _run(creds, "grafana-local-creds.sh", SES_MONITOR_GRAFANA_ROLE_ARN="arn:aws:iam::111122223333:role/read",
             SES_MONITOR_GRAFANA_EXTERNAL_ID="ext-1")
    assert r.returncode == 0, r.stderr
    args = (creds / "aws-args").read_text()
    assert "sts assume-role" in args and "--role-arn arn:aws:iam::111122223333:role/read" in args
    assert "--external-id ext-1" in args
    env = (creds / "grafana" / ".aws-readonly-session.env").read_text()
    assert "AWS_ACCESS_KEY_ID=ASIAROLE" in env and "AWS_SESSION_TOKEN=roletoken" in env
    assert stat.S_IMODE((creds / "grafana" / ".aws-readonly-session.env").stat().st_mode) == 0o600


def test_an_existing_world_readable_file_ends_up_private(creds):
    _fake(creds, "aws", ASSUME_OK)
    old = creds / "grafana" / ".aws-readonly-session.env"
    old.write_text("AWS_SESSION_TOKEN=old\n")
    old.chmod(0o644)
    assert _run(creds, "grafana-local-creds.sh", SES_MONITOR_GRAFANA_ROLE_ARN="arn:aws:iam::1:role/r").returncode == 0
    assert stat.S_IMODE(old.stat().st_mode) == 0o600 and "roletoken" in old.read_text()


@pytest.mark.parametrize("aws_body", ["exit 1\n", 'echo \'{"AccessKeyId": "A", "SecretAccessKey": "S", "SessionToken": ""}\'\n'])
def test_a_failed_refresh_keeps_the_previous_session(creds, aws_body):
    _fake(creds, "aws", aws_body)
    old = creds / "grafana" / ".aws-readonly-session.env"
    old.write_text("AWS_SESSION_TOKEN=old\n")
    old.chmod(0o600)
    r = _run(creds, "grafana-local-creds.sh", SES_MONITOR_GRAFANA_ROLE_ARN="arn:aws:iam::1:role/r")
    assert r.returncode != 0
    assert old.read_text() == "AWS_SESSION_TOKEN=old\n"
    assert [p.name for p in (creds / "grafana").iterdir()] == [".aws-readonly-session.env"]  # no temp file left


def test_role_arn_is_required(creds):
    _fake(creds, "aws", ASSUME_OK)
    assert _run(creds, "grafana-local-creds.sh").returncode != 0


@pytest.fixture
def helper(tmp_path):
    t = _tree(tmp_path, "grafana-rolesanywhere.sh")
    _fake(t, "docker", 'echo "${FAKE_ARCH:-arm64}"\n')
    _fake(t, "curl", 'out=""; while [ $# -gt 0 ]; do [ "$1" = -o ] && { out="$2"; shift; }; shift; done\n'
                     'printf "new-helper" > "$out"; [ -n "${FAKE_CURL_FAIL:-}" ] && exit 22; exit 0\n')
    _fake(t, "shasum", 'cat > /dev/null; exit "${FAKE_SHA_RC:-0}"\n')
    d = t / "grafana" / ".rolesanywhere" / "bin"
    d.mkdir(parents=True)
    (d / "aws_signing_helper").write_text("old-helper")
    (d / "aws_signing_helper").chmod(0o755)
    return t


def _helper_state(t):
    p = t / "grafana" / ".rolesanywhere" / "bin" / "aws_signing_helper"
    return p.read_text(), stat.S_IMODE(p.stat().st_mode)


@pytest.mark.parametrize("env", [{"FAKE_SHA_RC": "1"}, {"FAKE_CURL_FAIL": "1"}])
def test_a_failed_helper_update_keeps_the_working_helper(helper, env):
    r = _run(helper, "grafana-rolesanywhere.sh", "helper", **env)
    assert r.returncode != 0
    assert _helper_state(helper) == ("old-helper", 0o755)
    assert sorted(p.name for p in (helper / "grafana" / ".rolesanywhere" / "bin").iterdir()) == ["aws_signing_helper"]


def test_a_verified_helper_replaces_the_old_one(helper):
    r = _run(helper, "grafana-rolesanywhere.sh", "helper")
    assert r.returncode == 0, r.stderr
    assert _helper_state(helper) == ("new-helper", 0o755)


@pytest.mark.parametrize("arch", ["amd64", "x86_64", "riscv64"])
def test_helper_refuses_a_container_architecture_it_has_no_checksum_for(helper, arch):
    r = _run(helper, "grafana-rolesanywhere.sh", "helper", FAKE_ARCH=arch)
    assert r.returncode != 0 and "arm64" in r.stderr
    assert _helper_state(helper) == ("old-helper", 0o755)


def test_refresh_says_how_to_restart_grafana(creds):
    # R2-15: compose reads the env file only when the container is created
    _fake(creds, "aws", ASSUME_OK)
    r = _run(creds, "grafana-local-creds.sh", SES_MONITOR_GRAFANA_ROLE_ARN="arn:aws:iam::1:role/r")
    assert "-f docker-compose.session.yml up -d --force-recreate" in r.stdout


def test_provisioning_passes_external_id_and_only_assumes_when_told_to():
    ds = (ROOT / "grafana" / "provisioning" / "datasources" / "athena.yaml").read_text()
    assert "externalId: ${SES_MONITOR_GRAFANA_EXTERNAL_ID}" in ds
    assert "assumeRoleArn: ${SES_MONITOR_ASSUME_ROLE_ARN}" in ds
    base = (ROOT / "grafana" / "docker-compose.yml").read_text()
    ra = (ROOT / "grafana" / "docker-compose.rolesanywhere.yml").read_text()
    assert "SES_MONITOR_GRAFANA_EXTERNAL_ID: ${SES_MONITOR_GRAFANA_EXTERNAL_ID:-}" in base
    # session mode: .aws-readonly-session.env already holds the read role, so the data source must not assume it again
    assert 'SES_MONITOR_ASSUME_ROLE_ARN: ""' in base
    assert "SES_MONITOR_ASSUME_ROLE_ARN: ${SES_MONITOR_GRAFANA_ROLE_ARN:?" in ra


# ---------- review round 2 (R2-01, R2-10) ----------
def test_base_compose_holds_no_credentials_and_no_metadata_fallback():
    base = (ROOT / "grafana" / "docker-compose.yml").read_text()
    assert "env_file" not in base and ".aws-session.env" not in base  # the old file may hold the operator's session
    assert 'AWS_EC2_METADATA_DISABLED: "true"' in base


def test_session_mode_requires_the_read_only_session_file():
    session = (ROOT / "grafana" / "docker-compose.session.yml").read_text()
    assert "path: .aws-readonly-session.env" in session and "required: true" in session


@pytest.mark.parametrize("name", ["grafana/.aws-readonly-session.env", "grafana/.aws-readonly-session.env.AbC123",
                                  "grafana/.aws-session.env", "grafana/.aws-session.env.BADTMP"])  # R3-13: old temp names
def test_credential_files_and_their_temp_files_are_git_ignored(name):
    r = subprocess.run(["git", "check-ignore", "--no-index", "-q", name], cwd=ROOT)
    assert r.returncode == 0, name
