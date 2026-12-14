import importlib
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.update(BUCKET="b", AWS_DEFAULT_REGION="us-west-2", BACKFILL_DAYS="3")
vdm_export = importlib.import_module("vdm_export")


def test_metrics_order_matches_table_columns():
    # The Glue table vdm_metrics is positional; keep this in sync with the template.
    import re
    tpl = open(os.path.join(os.path.dirname(__file__), "..", "templates", "ses-monitor-base.yaml")).read()
    block = tpl[tpl.index("Name: vdm_metrics"):tpl.index("VdmMessagesTable:")]
    cols = re.findall(r"Name: (\w+_volume), Type: double", block)
    assert cols == [m.lower() + "_volume" for m in vdm_export.METRICS]


def test_metrics_per_job_limit():
    assert len(vdm_export.METRICS) <= 10


def test_days_backfill_is_the_utc_days_before_today(monkeypatch):
    # Pin the clock to 00:30 UTC: on a machine west of UTC the local date is still the previous day (R2-20).
    import datetime as dt

    class _Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            utc = dt.datetime(2027, 1, 1, 0, 30, tzinfo=dt.timezone.utc)
            # without a tz the process's local time: Los Angeles is still on 2026-12-31 (R3-14)
            return utc.astimezone(tz) if tz else dt.datetime(2026, 12, 31, 16, 30)
    monkeypatch.setattr(vdm_export.dt, "datetime", _Clock)
    assert vdm_export._days({}) == ["2026-12-29", "2026-12-30", "2026-12-31"]


def test_messages_skipped_by_default():
    keys = vdm_export._exports_for("2026-12-01")
    assert all(k.endswith(".csv") for k in keys)
    assert len(keys) == 3


# ---------- review round 1 (R1-06, R1-13, R1-14, R1-20, R1-25) ----------
import datetime as _dt

import pytest


class _Ctx:
    def __init__(self, ms):
        self.ms = ms

    def get_remaining_time_in_millis(self):
        return self.ms


def _fake_jobs(monkeypatch, fail_keys=()):
    """Every file missing; jobs for fail_keys fail, the rest succeed. Returns the attempted keys in order."""
    attempted, copied = [], []
    monkeypatch.setattr(vdm_export, "_exists", lambda key: False)
    monkeypatch.setattr(vdm_export.time, "sleep", lambda s: None)

    def create(source, fmt, deadline=None):
        key = source["_key"]
        attempted.append(key)
        if key in fail_keys:
            raise RuntimeError("export job FAILED")
        return "job-" + key
    monkeypatch.setattr(vdm_export, "_create", create)
    monkeypatch.setattr(vdm_export, "_wait", lambda job_id, deadline=None: {"JobStatus": "COMPLETED"})
    monkeypatch.setattr(vdm_export, "_copy", lambda job_id, key, deadline=None: copied.append(key))
    real = vdm_export._exports_for

    def tagged(day):
        return {k: (fmt, {**src, "_key": k}) for k, (fmt, src) in real(day).items()}
    monkeypatch.setattr(vdm_export, "_exports_for", tagged)
    return attempted, copied


def test_a_failing_old_day_does_not_block_newer_days(monkeypatch):
    days = vdm_export._days({})
    oldest = f"ses-vdm/metrics/isp/dt={days[0]}/data.csv"
    attempted, copied = _fake_jobs(monkeypatch, fail_keys={oldest})
    with pytest.raises(RuntimeError):  # still fails the run, so the Errors alarm fires
        vdm_export.handler({}, None)
    newest = f"ses-vdm/metrics/isp/dt={days[-1]}/data.csv"
    assert attempted[0].split("/")[3] == f"dt={days[-1]}"  # newest day first
    assert newest in copied and oldest not in copied
    assert len(copied) == 3 * len(days) - 1


def test_message_insight_windows_do_not_overlap(monkeypatch):
    monkeypatch.setattr(vdm_export, "EXPORT_MESSAGES", True)
    today = _dt.datetime.now(_dt.timezone.utc).date()
    d1, d2 = (today - _dt.timedelta(days=3)).isoformat(), (today - _dt.timedelta(days=2)).isoformat()
    m1 = vdm_export._exports_for(d1)[f"ses-vdm/messages/dt={d1}/data.json"][1]["MessageInsightsDataSource"]
    m2 = vdm_export._exports_for(d2)[f"ses-vdm/messages/dt={d2}/data.json"][1]["MessageInsightsDataSource"]
    # SESv2 treats both StartDate and EndDate as inclusive
    assert m1["EndDate"] < m2["StartDate"]
    assert m2["StartDate"] - m1["EndDate"] <= _dt.timedelta(milliseconds=1)


def test_backfill_window_never_reaches_past_retention(monkeypatch):
    monkeypatch.setattr(vdm_export, "BACKFILL_DAYS", 28)
    monkeypatch.setattr(vdm_export, "RETENTION_DAYS", 7)
    days = vdm_export._days({})
    today = _dt.datetime.now(_dt.timezone.utc).date()
    assert len(days) == 7
    assert min(days) == (today - _dt.timedelta(days=7)).isoformat()


def test_manual_day_is_normalised_to_the_partition_format():
    assert vdm_export._days({"day": "2026-2-1"}) == ["2026-02-01"]
    assert vdm_export._days({"day": "2024-02-29"}) == ["2024-02-29"]
    with pytest.raises(ValueError):
        vdm_export._days({"day": "2026-02-30"})


def test_no_job_starts_without_time_to_finish_it(monkeypatch):
    attempted, copied = _fake_jobs(monkeypatch)
    with pytest.raises(RuntimeError, match="not exported"):  # the backlog is reported (R3-01)
        vdm_export.handler({}, _Ctx(91_000))
    assert attempted == [] and copied == []


def test_wait_gives_up_before_the_lambda_deadline(monkeypatch):
    clock = {"t": 1000.0}
    monkeypatch.setattr(vdm_export.time, "time", lambda: clock["t"])
    monkeypatch.setattr(vdm_export.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s))
    monkeypatch.setattr(vdm_export.ses, "get_export_job", lambda JobId: {"JobStatus": "PROCESSING"})
    with pytest.raises(vdm_export.BudgetExhausted):  # our deadline, not a remote timeout (R3-02)
        vdm_export._wait("j", 1000.0 + 100)
    assert clock["t"] <= 1000.0 + 100


# ---------- review round 2 (R2-04, R2-06, R2-07) ----------
from botocore.exceptions import ClientError as _ClientError


def test_a_failing_existence_check_does_not_block_newer_days(monkeypatch):
    attempted, copied = _fake_jobs(monkeypatch)
    days = vdm_export._days({})
    broken = f"ses-vdm/metrics/isp/dt={days[0]}/data.csv"

    def exists(key):
        if key == broken:
            raise _ClientError({"Error": {"Code": "AccessDenied", "Message": "x"}}, "HeadObject")
        return False
    monkeypatch.setattr(vdm_export, "_exists", exists)
    with pytest.raises(RuntimeError):
        vdm_export.handler({}, None)
    assert f"ses-vdm/metrics/isp/dt={days[-1]}/data.csv" in copied
    assert broken not in attempted and len(copied) == 3 * len(days) - 1


class _ClockCtx:
    """Fake clock and Lambda context: the invocation ends `budget` seconds after it starts."""
    def __init__(self, monkeypatch, budget):
        self.t, self.end = 1000.0, 1000.0 + budget
        monkeypatch.setattr(vdm_export.time, "time", lambda: self.t)
        monkeypatch.setattr(vdm_export.time, "sleep", lambda s: setattr(self, "t", self.t + s))

    def get_remaining_time_in_millis(self):
        return max(0, int((self.end - self.t) * 1000))


def _one_day(monkeypatch, job_seconds, copy_seconds, ctx):
    monkeypatch.setattr(vdm_export, "_days", lambda event: ["2026-12-01"])
    monkeypatch.setattr(vdm_export, "_exists", lambda key: False)
    monkeypatch.setattr(vdm_export, "_exports_for", lambda day: {"k": ("CSV", {})})
    monkeypatch.setattr(vdm_export.ses, "create_export_job", lambda **kw: {"JobId": "j"})
    done_at = {"t": None}

    def get(JobId):
        if done_at["t"] is None:
            done_at["t"] = ctx.t + job_seconds
        return {"JobStatus": "COMPLETED" if ctx.t >= done_at["t"] else "PROCESSING"}
    monkeypatch.setattr(vdm_export.ses, "get_export_job", get)
    copied = []

    def copy(job_id, key, deadline=None):
        ctx.t += copy_seconds
        assert ctx.t <= ctx.end, "Lambda would have been killed during the copy"
        copied.append(key)
    monkeypatch.setattr(vdm_export, "_copy", copy)
    return copied


def test_no_copy_starts_without_time_to_finish_it(monkeypatch):
    ctx = _ClockCtx(monkeypatch, 122)
    copied = _one_day(monkeypatch, job_seconds=90, copy_seconds=40, ctx=ctx)
    with pytest.raises(RuntimeError, match="1 file"):
        vdm_export.handler({}, ctx)
    assert copied == [] and ctx.t <= ctx.end


def test_a_slow_job_can_use_the_whole_invocation(monkeypatch):
    ctx = _ClockCtx(monkeypatch, 900)
    copied = _one_day(monkeypatch, job_seconds=245, copy_seconds=10, ctx=ctx)
    result = vdm_export.handler({}, ctx)
    assert copied == ["k"] and result["exported"] == 1


# ---------- review round 3 (R3-01, R3-02, R3-07) ----------
import io as _io


def test_a_remote_read_timeout_is_a_failure_not_the_end_of_the_run(monkeypatch):
    ctx = _ClockCtx(monkeypatch, 900)
    monkeypatch.setattr(vdm_export, "_days", lambda event: ["2026-12-01"])
    monkeypatch.setattr(vdm_export, "_exists", lambda key: False)
    monkeypatch.setattr(vdm_export, "_exports_for", lambda day: {"a": ("CSV", {"k": "a"}), "b": ("CSV", {"k": "b"})})
    monkeypatch.setattr(vdm_export.ses, "create_export_job", lambda **kw: {"JobId": kw["ExportDataSource"]["k"]})
    monkeypatch.setattr(vdm_export.ses, "get_export_job",
                        lambda JobId: {"JobStatus": "COMPLETED", "ExportDestination": {"S3Url": f"https://x/{JobId}"}})
    written = []

    class _Resp(_io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(url, timeout):
        if url.endswith("/a"):
            ctx.t += 60
            raise TimeoutError("The read operation timed out")  # the remote stalled
        return _Resp(b"h\n1\n")
    monkeypatch.setattr(vdm_export.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(vdm_export.s3_bounded, "put_object", lambda **kw: written.append(kw["Key"]))
    with pytest.raises(RuntimeError):  # the failure still fails the run (Errors alarm)
        vdm_export.handler({}, ctx)
    assert written == ["b"]  # 840 s were left: the healthy file was still exported


def test_the_real_copy_stops_before_a_slow_upload_overruns_the_lambda(monkeypatch):
    ctx = _ClockCtx(monkeypatch, 122)
    monkeypatch.setattr(vdm_export.ses, "get_export_job", lambda JobId: {"ExportDestination": {"S3Url": "https://x/j"}})

    class _SlowResp(_io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read1(self, n=-1):
            ctx.t += 54  # a slow download
            return super().read1(n)
    monkeypatch.setattr(vdm_export.urllib.request, "urlopen", lambda url, timeout: _SlowResp(b"h\n1\n"))

    def put_object(**kw):
        ctx.t += 75
        assert ctx.t <= ctx.end, "Lambda killed during the upload"
    monkeypatch.setattr(vdm_export.s3_bounded, "put_object", put_object)
    deadline = ctx.t + 122 - vdm_export.SAFETY_SECONDS
    with pytest.raises(vdm_export.BudgetExhausted):
        vdm_export._copy("j", "k.csv", deadline=deadline)
    assert ctx.t <= ctx.end


def test_uploads_use_a_client_with_bounded_timeouts_and_retries():
    cfg = vdm_export.s3_bounded.meta.config
    # total_max_attempts counts the first call too (max_attempts would mean retries, i.e. one more call)
    assert cfg.read_timeout <= 20 and cfg.connect_timeout <= 5 and cfg.retries["total_max_attempts"] <= 2
    assert vdm_export.UPLOAD_SECONDS >= 2 * (cfg.read_timeout + cfg.connect_timeout)


def _slow_jobs(monkeypatch, ctx, seconds, stored):
    """Every export job takes `seconds`; copies land in `stored`."""
    monkeypatch.setattr(vdm_export, "_days", lambda event: ["2026-12-01"])
    monkeypatch.setattr(vdm_export, "_exports_for", lambda day: {k: ("CSV", {"k": k}) for k in ("isp", "identity", "cs")})
    monkeypatch.setattr(vdm_export, "_exists", lambda key: key in stored)
    started = {}

    def create(**kw):
        started[kw["ExportDataSource"]["k"]] = ctx.t
        return {"JobId": kw["ExportDataSource"]["k"]}
    monkeypatch.setattr(vdm_export.ses, "create_export_job", create)
    monkeypatch.setattr(vdm_export.ses, "get_export_job", lambda JobId: {
        "JobStatus": "COMPLETED" if ctx.t >= started[JobId] + seconds else "PROCESSING"})
    monkeypatch.setattr(vdm_export, "_copy", lambda job_id, key, deadline=None: stored.append(key))


def test_a_run_that_leaves_files_behind_fails_and_the_catch_up_run_finishes(monkeypatch):
    # 280 s jobs: one 900 s run fits two of the three files of a day (R3-01)
    stored = []
    ctx = _ClockCtx(monkeypatch, 900)
    _slow_jobs(monkeypatch, ctx, 280, stored)
    with pytest.raises(RuntimeError, match="not exported"):  # the backlog is visible
        vdm_export.handler({}, ctx)
    assert stored == ["isp", "identity"]
    ctx2 = _ClockCtx(monkeypatch, 900)  # the catch-up run later that day
    _slow_jobs(monkeypatch, ctx2, 280, stored)
    result = vdm_export.handler({}, ctx2)
    assert stored == ["isp", "identity", "cs"] and result["left_for_next_run"] == 0


def test_there_is_a_catch_up_export_run_each_day():
    import re as _re
    tpl = open(os.path.join(os.path.dirname(__file__), "..", "templates", "ses-monitor-base.yaml")).read()
    def cron(name):
        block = tpl.split(f"\n  {name}:\n", 1)[1].split("\n\n", 1)[0]
        assert "Arn: !GetAtt ExportFunction.Arn" in block and "ScheduleExpressionTimezone: UTC" in block
        m = _re.search(r"ScheduleExpression: cron\((\d+) (\d+) \* \* \? \*\)", block)
        return int(m.group(2)) * 60 + int(m.group(1))
    main, catch_up = cron("ExportSchedule"), cron("ExportCatchUpSchedule")
    # after the main run can have ended (Lambda max 15 min) and well before the next main run (R4-10)
    assert catch_up - main >= 60 and (main + 24 * 60) - catch_up >= 60


# ---------- review round 4 (R4-01, R4-03, R4-05) ----------
import time as _real_time


class _Body(_io.BytesIO):
    def __init__(self, data, length=None):
        super().__init__(data)
        self.headers = {} if length is None else {"Content-Length": str(length)}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _copy_env(monkeypatch, body, put=None):
    monkeypatch.setattr(vdm_export.ses, "get_export_job", lambda JobId: {"ExportDestination": {"S3Url": "https://x/j"}})
    monkeypatch.setattr(vdm_export.urllib.request, "urlopen", lambda url, timeout: body)
    written = []
    monkeypatch.setattr(vdm_export.s3_bounded, "put_object", put or (lambda **kw: written.append(kw["Body"])))
    return written


def test_a_truncated_download_is_not_stored(monkeypatch):
    written = _copy_env(monkeypatch, _Body(b"dim_value,send\nx,1\n", length=200))  # 19 of 200 bytes
    with pytest.raises(IOError, match="incomplete"):
        vdm_export._copy("j", "k.csv", deadline=_real_time.time() + 600)
    assert written == []
    written = _copy_env(monkeypatch, _Body(b"dim_value,send\nx,1\n", length=19))
    vdm_export._copy("j", "k.csv", deadline=_real_time.time() + 600)
    assert written == [b"dim_value,send\nx,1\n"]


def test_a_trickling_download_stops_at_the_deadline(monkeypatch):
    ctx = _ClockCtx(monkeypatch, 122)

    class _Drip(_Body):
        def read1(self, n=-1):
            ctx.t += 1
            return b"x" * 512  # never ends, a little progress every second
    _copy_env(monkeypatch, _Drip(b""))
    deadline = ctx.t + 122 - vdm_export.SAFETY_SECONDS
    with pytest.raises(vdm_export.BudgetExhausted):
        vdm_export._copy("j", "k.csv", deadline=deadline)
    assert ctx.t <= deadline - vdm_export.UPLOAD_SECONDS + 1


def test_the_upload_runs_in_the_caller_and_exactly_once(monkeypatch):
    # R5-01 (user decision 2026-12-13): no background upload thread, so an abandoned upload can never run later
    # and overwrite a newer result. A pathologically slow upload ends in a Lambda timeout and the Errors alarm.
    import threading
    calls = []
    _copy_env(monkeypatch, _Body(b"h\n1\n", length=4),
              put=lambda **kw: calls.append(threading.current_thread() is threading.main_thread()))
    vdm_export._copy("j", "k.csv", deadline=_real_time.time() + 600)
    assert calls == [True] and not hasattr(vdm_export, "_uploads")


def _tail(monkeypatch, ctx, stored):
    """Two new files that take 200 s each (+40 s copy), then four that may or may not exist. With 590 s the two
    jobs end at 480 s: 110 s left, too little for a new job but plenty to check the rest."""
    keys = ["new1", "new2", "old1", "old2", "old3", "old4"]
    monkeypatch.setattr(vdm_export, "_days", lambda event: ["2026-12-01"])
    monkeypatch.setattr(vdm_export, "_exports_for", lambda day: {k: ("CSV", {"k": k}) for k in keys})
    started = {}

    def create(**kw):
        started[kw["ExportDataSource"]["k"]] = ctx.t
        return {"JobId": kw["ExportDataSource"]["k"]}
    monkeypatch.setattr(vdm_export.ses, "create_export_job", create)
    monkeypatch.setattr(vdm_export.ses, "get_export_job", lambda JobId: {
        "JobStatus": "COMPLETED" if ctx.t >= started[JobId] + 200 else "PROCESSING"})

    def copy(job_id, key, deadline=None):
        ctx.t += 40
        stored.append(key)
    monkeypatch.setattr(vdm_export, "_copy", copy)


def test_files_that_already_exist_are_not_reported_as_a_backlog(monkeypatch):
    ctx = _ClockCtx(monkeypatch, 590)
    stored = ["old1", "old2", "old3", "old4"]
    _tail(monkeypatch, ctx, stored)
    monkeypatch.setattr(vdm_export, "_exists", lambda key: key in stored)
    result = vdm_export.handler({}, ctx)  # the old files are checked even though no new job fits
    assert result["left_for_next_run"] == 0 and result["skipped_existing"] == 4


def test_a_real_missing_tail_is_still_reported(monkeypatch):
    ctx = _ClockCtx(monkeypatch, 590)
    stored = ["old1", "old2", "old3"]
    _tail(monkeypatch, ctx, stored)
    monkeypatch.setattr(vdm_export, "_exists", lambda key: key in stored)
    with pytest.raises(RuntimeError, match="1 file"):
        vdm_export.handler({}, ctx)


# ---------- review round 5 (R5-02, R5-06) ----------
def test_time_spent_checking_a_file_is_not_added_back(monkeypatch):
    # 135 s left, HEAD takes 50 s and finds nothing: 85 s is too little for a new job (R5-02)
    ctx = _ClockCtx(monkeypatch, 135)
    monkeypatch.setattr(vdm_export, "_days", lambda event: ["2026-12-01"])
    monkeypatch.setattr(vdm_export, "_exports_for", lambda day: {"k": ("CSV", {})})

    def slow_head(key):
        ctx.t += 50
        return False
    monkeypatch.setattr(vdm_export, "_exists", slow_head)
    started = []
    monkeypatch.setattr(vdm_export.ses, "create_export_job", lambda **kw: started.append(ctx.t) or {"JobId": "j"})
    with pytest.raises(RuntimeError, match="1 file"):
        vdm_export.handler({}, ctx)
    assert started == [] and ctx.t <= ctx.end


def test_no_existence_check_starts_without_time_to_finish_it(monkeypatch):
    ctx = _ClockCtx(monkeypatch, 15)
    monkeypatch.setattr(vdm_export, "_days", lambda event: ["2026-12-01"])
    monkeypatch.setattr(vdm_export, "_exports_for", lambda day: {"k": ("CSV", {})})
    checked = []
    monkeypatch.setattr(vdm_export, "_exists", lambda key: checked.append(key) or True)
    with pytest.raises(RuntimeError, match="1 not checked"):
        vdm_export.handler({}, ctx)
    assert checked == []


def test_existence_checks_use_a_client_with_bounded_timeouts():
    cfg = vdm_export.s3_bounded.meta.config
    assert vdm_export.HEAD_SECONDS >= cfg.retries["total_max_attempts"] * (cfg.connect_timeout + cfg.read_timeout)


def test_a_local_run_without_a_lambda_context_works(monkeypatch):
    monkeypatch.setattr(vdm_export, "_days", lambda event: ["2026-12-01"])
    monkeypatch.setattr(vdm_export, "_exports_for", lambda day: {"one.csv": ("CSV", {})})
    monkeypatch.setattr(vdm_export, "_exists", lambda key: False)
    monkeypatch.setattr(vdm_export.ses, "create_export_job", lambda **kw: {"JobId": "j"})
    monkeypatch.setattr(vdm_export.ses, "get_export_job",
                        lambda JobId: {"JobStatus": "COMPLETED", "ExportDestination": {"S3Url": "https://x/j"}})
    monkeypatch.setattr(vdm_export.urllib.request, "urlopen", lambda url, timeout: _Body(b"h\n1\n", length=4))
    written = []
    monkeypatch.setattr(vdm_export.s3_bounded, "put_object",
                        lambda **kw: _real_time.sleep(0.03) or written.append(kw["Key"]))
    result = vdm_export.handler({}, None)  # R5-06: an unlimited budget must not reach a timeout parameter
    assert result["exported"] == 1 and written == ["one.csv"]


# ---------- review round 9 (R9-02) ----------
@pytest.mark.parametrize("offset", [0, 1])  # today (still running in UTC) and tomorrow
def test_a_day_that_has_not_ended_in_utc_is_never_exported(offset):
    # A file for an unfinished day would hold part of the day and later runs would skip it as already exported.
    today = _dt.datetime.now(_dt.timezone.utc).date()
    with pytest.raises(ValueError, match="not ended"):
        vdm_export._days({"day": (today + _dt.timedelta(days=offset)).isoformat()})


def test_yesterday_can_be_exported_by_hand():
    yesterday = (_dt.datetime.now(_dt.timezone.utc).date() - _dt.timedelta(days=1)).isoformat()
    assert vdm_export._days({"day": yesterday, "force": True}) == [yesterday]


# ---------- review round 10 (R10-03) ----------
@pytest.mark.parametrize("event", [{"day": "", "force": True}, {"day": None}, {"day": 20261201},
                                   {"day": "2026-12-01", "force": "false"}, {"day": "2026-12-01", "force": 1}])
def test_a_malformed_manual_event_exports_nothing(monkeypatch, event):
    # "" must not widen to the whole backfill window, and the string "false" must not mean force (R10-03)
    attempted, copied = _fake_jobs(monkeypatch)
    monkeypatch.setattr(vdm_export, "_exists", lambda key: True)
    with pytest.raises(ValueError):
        vdm_export.handler(event, _Ctx(900_000))
    assert attempted == [] and copied == []


@pytest.mark.parametrize("force,expected", [(False, 0), (True, 3)])
def test_a_boolean_force_decides_whether_existing_files_are_exported_again(monkeypatch, force, expected):
    attempted, _ = _fake_jobs(monkeypatch)
    monkeypatch.setattr(vdm_export, "_exists", lambda key: True)
    monkeypatch.setattr(vdm_export, "EXPORT_MESSAGES", False, raising=False)
    yesterday = (_dt.datetime.now(_dt.timezone.utc).date() - _dt.timedelta(days=1)).isoformat()
    vdm_export.handler({"day": yesterday, "force": force}, _Ctx(900_000))
    assert len([k for k in attempted if "/metrics/" in k]) == expected
