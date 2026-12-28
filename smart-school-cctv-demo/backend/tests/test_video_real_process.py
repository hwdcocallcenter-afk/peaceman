"""A REAL worker process (python -m app.video_worker) is killed part-way through a recording and a second real process finishes it.

Still a generated few-minute video, not a 168-hour one, but this is the actual process boundary: no in-process hooks, the kill is
Process.kill() (TerminateProcess on Windows), nothing in the worker gets a chance to clean up.
"""
import time

import pytest
from sqlalchemy import update

from app import db as dbm
from app import videojobs
from app.config import settings
from app.db import VideoJob
from test_video_long_recordings import fingerprint, job_row, make_job, run_direct, fast_checkpoints  # noqa: F401
from test_video_investigation import confirm_two, photos  # noqa: F401


def wait_for(cond, timeout, what):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return
        time.sleep(0.25)
    pytest.fail(f"timed out waiting for {what}")


def test_a_killed_worker_process_is_resumed_by_a_new_one_with_identical_findings(client, lena, photos, tmp_path, monkeypatch):
    straight = make_job(client, lena, photos, tmp_path, interval=2.0)
    assert run_direct(straight) == "done"
    want = fingerprint(straight)
    assert len(want[0]) >= 3

    monkeypatch.setattr(settings, "video_duty", 0.1)  # the real worker paces itself: slow enough to be killed half-way
    monkeypatch.setattr(settings, "video_checkpoint_s", 0.0)
    jid = make_job(client, lena, photos, tmp_path, interval=2.0)
    with dbm.session_factory(system=True) as s:
        s.execute(update(VideoJob).where(VideoJob.id == jid).values(status="running"))
        s.commit()
    first = videojobs.launch_process(jid, 1)
    try:
        wait_for(lambda: job_row(jid).resume_frame > 0, 120, "the first worker to save a position")
        assert first.poll() is None, "the worker finished before it could be killed; make the video longer"
        first.proc.kill()  # no chance to clean up
        first.proc.wait(timeout=10)
    finally:
        if first.poll() is None:
            first.proc.kill()
    mid = job_row(jid)
    assert mid.status == "running" and 0 < mid.resume_frame, "killed with a saved position and no result yet"

    assert videojobs.manager.recover() == 1  # what the server does after it (or the worker) died
    assert job_row(jid).status == "queued" and job_row(jid).resumed == 1
    monkeypatch.setattr(settings, "video_duty", 1.0)
    with dbm.session_factory(system=True) as s:
        s.execute(update(VideoJob).where(VideoJob.id == jid).values(status="running"))
        s.commit()
    second = videojobs.launch_process(jid, 1)
    wait_for(lambda: second.poll() is not None, 180, "the second worker to finish")
    assert second.poll() == 0
    done = job_row(jid)
    assert done.status == "done" and done.progress == 1.0 and done.resume_frame == 0
    assert fingerprint(jid) == want  # exactly what an uninterrupted run finds
