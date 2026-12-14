"""Tests never reach for real AWS credentials (review round 3: R3-15).

src/*.py create boto3 clients at import time, and creating a client resolves credentials: without any configured,
botocore tries the EC2 instance metadata service. tests/conftest.py pins dummy credentials and turns that off
before any test module is imported."""
import os

import boto3


def test_imports_use_dummy_credentials_and_never_the_metadata_service():
    assert os.environ["AWS_EC2_METADATA_DISABLED"] == "true"
    creds = boto3.Session().get_credentials()
    assert creds is not None and creds.access_key == "testing"
    assert os.environ["AWS_CONFIG_FILE"] == os.devnull and os.environ["AWS_SHARED_CREDENTIALS_FILE"] == os.devnull


def test_collection_works_with_a_profile_selected_in_the_environment():
    # AWS_PROFILE and AWS_DEFAULT_PROFILE both select a profile; with empty config files either one would raise
    # ProfileNotFound while the Lambda modules are imported (R4-09).
    import subprocess
    import sys
    env = {**os.environ, "AWS_PROFILE": "absent-fixture", "AWS_DEFAULT_PROFILE": "absent-fixture",
           "PYTHONDONTWRITEBYTECODE": "1"}
    tests = os.path.dirname(__file__)
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--collect-only",
                        os.path.join(tests, "test_vdm_export.py"), os.path.join(tests, "test_daily_report.py")],
                       env=env, capture_output=True, text=True, cwd=os.path.dirname(tests))
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
