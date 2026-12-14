"""Export SES Virtual Deliverability Manager (VDM) data to this stack's S3 bucket.

VDM's CreateExportJob cannot write to your own bucket (passing S3Url fails with
"Providing a custom S3 URL is not supported"); it writes to an SES-managed bucket and
returns a pre-signed URL that expires after 5 minutes. So each export is:
create job -> wait -> download -> put into our bucket.

Runs daily (EventBridge Scheduler). Every run checks the last BACKFILL_DAYS days (UTC, never
more than RETENTION_DAYS so files the lifecycle rule deleted are not exported again) and
exports only the days whose files are missing, newest first, so the first run backfills
history and a failed day is filled in automatically the next day. One failing export does
not stop the others; the run still fails at the end so the Errors alarm fires.

Event (all optional):
  {"day": "YYYY-MM-DD"}            export one day only (a finished UTC day: today is refused)
  {"day": "...", "force": true}    re-export even if the files exist
"""
import datetime as dt
import json
import os
import time
import urllib.request

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

ses = boto3.client("sesv2")
# Existence checks and uploads: bounded timeouts and at most 2 attempts in all, so each call has a known worst case
# (2 x (3 + 10) s) that the time budget below leaves room for. No background threads: an abandoned call can never
# run later and overwrite a newer result. A pathologically slow call ends in a Lambda timeout, which the Errors
# alarm reports and the next run repeats (accepted residual risk, decisions.md R5-03 / R5-04).
s3_bounded = boto3.client("s3", config=Config(connect_timeout=3, read_timeout=10,
                                              retries={"total_max_attempts": 2, "mode": "standard"}))

BUCKET = os.environ["BUCKET"]
PREFIX = os.environ.get("PREFIX", "ses-vdm/")
BACKFILL_DAYS = int(os.environ.get("BACKFILL_DAYS", "28"))
RETENTION_DAYS = int(os.environ.get("RETENTION_DAYS", "400"))
EXPORT_MESSAGES = os.environ.get("EXPORT_MESSAGES", "false").lower() == "true"

# Order matters: it is the CSV column order the Glue table expects. Max 10 per job.
METRICS = ["SEND", "DELIVERY", "PERMANENT_BOUNCE", "TRANSIENT_BOUNCE", "COMPLAINT",
           "OPEN", "CLICK", "DELIVERY_OPEN", "DELIVERY_CLICK", "DELIVERY_COMPLAINT"]
DIMENSIONS = {"isp": "ISP", "identity": "EMAIL_IDENTITY", "configuration-set": "CONFIGURATION_SET"}
MESSAGES_MAX_AGE_DAYS = 29  # Message insights can only look back 30 days
MIN_JOB_SECONDS = 120  # do not start an export with less time left than a typical job needs
SAFETY_SECONDS = 30    # stop waiting this long before the Lambda timeout
COPY_SECONDS = 75      # do not start a copy with less time than this before the deadline
UPLOAD_SECONDS = 55    # kept free for the upload (worst case of s3_bounded: 26 s)
MIN_DOWNLOAD_SECONDS = 5
HEAD_SECONDS = 30      # an existence check's worst case with s3_bounded (26 s), plus margin


class BudgetExhausted(Exception):
    """This invocation ran out of time (not an export failure): the rest is left for the next run."""


def _exports_for(day):
    start = dt.datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc)
    end = start + dt.timedelta(days=1)
    out = {}
    for folder, dim in DIMENSIONS.items():
        out[f"{PREFIX}metrics/{folder}/dt={day}/data.csv"] = ("CSV", {"MetricsDataSource": {
            "Namespace": "VDM", "Dimensions": {dim: ["*"]},
            "Metrics": [{"Name": m, "Aggregation": "VOLUME"} for m in METRICS],
            "StartDate": start, "EndDate": end}})
    age = (dt.datetime.now(dt.timezone.utc) - start).days
    if EXPORT_MESSAGES and age <= MESSAGES_MAX_AGE_DAYS:
        # StartDate and EndDate are both inclusive here: end 1 ms before midnight so that a message
        # sent at exactly 00:00:00 does not land in two daily partitions.
        out[f"{PREFIX}messages/dt={day}/data.json"] = ("JSON", {"MessageInsightsDataSource": {
            "StartDate": start, "EndDate": end - dt.timedelta(milliseconds=1), "MaxResults": 10000}})
    return out


def _exists(key):
    try:
        s3_bounded.head_object(Bucket=BUCKET, Key=key)
        return True
    except ClientError as e:
        if e.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            return False
        raise


def _create(source, fmt, deadline=None):
    # Only one job of a type can run at a time (LimitExceededException); also 1 call/sec.
    deadline = deadline or time.time() + 300
    for attempt in range(8):
        try:
            return ses.create_export_job(ExportDataSource=source,
                                         ExportDestination={"DataFormat": fmt})["JobId"]
        except ClientError as e:
            if e.response["Error"]["Code"] not in ("LimitExceededException", "TooManyRequestsException"):
                raise
            pause = min(2 ** attempt, 30)
            if time.time() + pause >= deadline:
                raise BudgetExhausted("throttled until the deadline") from e
            time.sleep(pause)
    raise RuntimeError("could not create export job after retries")


def _wait(job_id, deadline):
    """Poll until the job completes, for as long as this invocation can afford (no fixed cap: a big day can take
    longer than a few minutes)."""
    delay = 2
    while time.time() < deadline:
        job = ses.get_export_job(JobId=job_id)
        if job["JobStatus"] == "COMPLETED":
            return job
        if job["JobStatus"] in ("FAILED", "CANCELLED"):
            raise RuntimeError(f"export job {job_id} {job['JobStatus']}: {job.get('FailureInfo')}")
        time.sleep(max(0.0, min(delay, deadline - time.time())))
        delay = min(delay * 2, 20)
    raise BudgetExhausted(f"export job {job_id} not finished before the deadline")


def _read(resp, until):
    """Read the whole body by deadline. read1 returns after one network read (whatever arrived), so a server that
    trickles a few bytes a second cannot hold us past the deadline; the socket timeout bounds a silent one."""
    chunks, read = [], getattr(resp, "read1", resp.read)
    while True:
        if time.time() > until:
            raise BudgetExhausted("download did not finish in time")
        chunk = read(65536)
        if not chunk:
            break
        chunks.append(chunk)
    data = b"".join(chunks)
    expected = (getattr(resp, "headers", None) or {}).get("Content-Length")
    if expected is not None and len(data) != int(expected):  # a short read is EOF, not an error, in http.client
        raise IOError(f"incomplete download: {len(data)} of {expected} bytes")
    return data



def _copy(job_id, key, deadline=None):
    """Download the export and put it into our bucket, within the deadline: the download stops UPLOAD_SECONDS
    before it so the upload (bounded client) still fits. Running out of time raises BudgetExhausted; a stalled
    remote (socket timeout) raises TimeoutError, which the caller records as a failure."""
    deadline = deadline or time.time() + 300
    # The pre-signed URL expires 5 minutes after GetExportJob returns it: always fetch a fresh one.
    url = ses.get_export_job(JobId=job_id)["ExportDestination"]["S3Url"]
    if not url.startswith("https://"):
        raise ValueError("unexpected export URL scheme")
    download_until = deadline - UPLOAD_SECONDS
    if download_until - time.time() < MIN_DOWNLOAD_SECONDS:
        raise BudgetExhausted("no time left to download")
    timeout = max(1, min(10, download_until - time.time()))  # per socket operation
    with urllib.request.urlopen(url, timeout=timeout) as resp:  # nosec B310 - https URL from SES
        data = _read(resp, download_until)
    if key.endswith(".json"):
        # SES returns one JSON array; Athena needs one object per line (JSON Lines).
        data = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in json.loads(data)).encode("utf-8")
        ctype = "application/x-ndjson"
    else:
        ctype = "text/csv"  # Metrics CSV: header row, no date column (the date comes from dt= in the key)
    if time.time() > download_until:
        raise BudgetExhausted("no time left to upload")
    s3_bounded.put_object(Bucket=BUCKET, Key=key, Body=data, ContentType=ctype)


def _days(event):
    today = dt.datetime.now(dt.timezone.utc).date()
    if event and "day" in event:
        # An empty or non-string day is an error, not "no day": it must not widen to the whole window (R10-03).
        if not isinstance(event["day"], str) or not event["day"]:
            raise ValueError(f"day must be a date string YYYY-MM-DD, got {event['day']!r}; omit it for the window")
        # Normalise ("2026-2-1" -> "2026-02-01"): the dt= partition must match the table's yyyy-MM-dd projection.
        day = dt.datetime.strptime(event["day"], "%Y-%m-%d").date()
        if day >= today:
            # The file would hold part of the day, and every later run would skip it as already exported (R9-02).
            raise ValueError(f"{day} has not ended in UTC yet: only finished UTC days can be exported")
        return [day.isoformat()]
    window = min(BACKFILL_DAYS, RETENTION_DAYS)  # older files were deleted on purpose (they hold recipient data)
    return [(today - dt.timedelta(days=i)).isoformat() for i in range(window, 0, -1)]


def _seconds_left(context):
    return float("inf") if context is None else context.get_remaining_time_in_millis() / 1000


def handler(event, context):
    force = (event or {}).get("force", False)
    if not isinstance(force, bool):  # "false" is a non-empty string: it must not overwrite files (R10-03)
        raise ValueError(f"force must be the JSON boolean true or false, got {force!r}")
    done, failed, skipped = [], [], 0
    # newest first: yesterday matters most to the report. Each file is checked and exported on its own, so an
    # error on one (HeadObject included) never stops the others.
    todo = [(key, fmt, source) for day in reversed(_days(event)) for key, (fmt, source) in _exports_for(day).items()]
    missing_left, unchecked, out_of_time = [], 0, False
    end = time.time() + _seconds_left(context)  # one absolute end for every step below (inf without a context)
    for i, (key, fmt, source) in enumerate(todo):
        if end - time.time() < HEAD_SECONDS:
            unchecked = len(todo) - i  # not even time to look: unknown, still reported below
            break
        try:
            if not force and _exists(key):
                skipped += 1
                continue
        except Exception as e:  # noqa: BLE001 - keep going; reported and re-raised below
            failed.append({"key": key, "error": f"{type(e).__name__}: {e}"[:300]})
            continue
        if out_of_time or end - time.time() < MIN_JOB_SECONDS:  # recomputed: the check itself took time
            out_of_time = True
            missing_left.append(key)  # confirmed missing, no time for a new job: keep checking the rest
            continue
        deadline = end - SAFETY_SECONDS
        try:
            job_id = _create(source, fmt, deadline=deadline)
            job = _wait(job_id, deadline=deadline - COPY_SECONDS)  # keep time for the copy
            _copy(job_id, key, deadline=deadline)
        except BudgetExhausted as e:
            # out of time for this invocation: the catch-up run or the next day creates the job again
            out_of_time = True
            missing_left.append(key)
            print(json.dumps({"stopped_early": True, "at": key, "why": str(e)}))
            continue
        except Exception as e:  # noqa: BLE001 - keep going; reported and re-raised below
            failed.append({"key": key, "error": f"{type(e).__name__}: {e}"[:300]})
            continue
        done.append({"key": key, "job_id": job_id, "stats": job.get("Statistics")})
        time.sleep(1)
    left_over = len(missing_left) + unchecked
    result = {"exported": len(done), "failed": failed, "skipped_existing": skipped,
              "left_for_next_run": left_over, "files": [d["key"] for d in done]}
    print(json.dumps(result))
    if failed:
        raise RuntimeError(f"{len(failed)} export(s) failed: {[f['key'] for f in failed]}")
    if left_over:
        # Fail the run so a backlog that one run cannot clear is visible (Errors alarm); the catch-up schedule
        # and the next day's run continue from the newest missing file.
        raise RuntimeError(f"{len(missing_left)} file(s) not exported in time ({unchecked} not checked); "
                           "left for the next run")
    return result
