"""Isolate the tests from the machine's AWS setup (review round 3: R3-15).

The Lambda modules create boto3 clients when imported, which resolves credentials; with none configured botocore
would try the EC2 instance metadata service. Pin dummy credentials and empty config files first."""
import os

os.environ.update({
    "AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
    "AWS_EC2_METADATA_DISABLED": "true", "AWS_CONFIG_FILE": os.devnull, "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
    "AWS_DEFAULT_REGION": os.environ.get("AWS_DEFAULT_REGION", "us-west-2"),
})
for selector in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):  # either one selects a profile (R4-09)
    os.environ.pop(selector, None)
