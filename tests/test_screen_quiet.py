"""Offline audio checks also apply when re-opening older replay archives."""

from akmw.backends.arkrogue.quiet import quiet_mode


def test_only_archives_may_omit_the_endpoint_count():
    active = "quiet_active_verified pid=72"
    assert quiet_mode(active, 72) is None
    assert quiet_mode(active, 72, legacy=True) == "active"
    assert quiet_mode(active, 73, legacy=True) is None
    assert quiet_mode("quiet_session_verified outputs=1\n" + active, 72) == "active"
    assert quiet_mode("quiet_session_verified outputs=0\n" + active, 72, legacy=True) is None
    assert quiet_mode(active + "\nquiet_session_verification_failed", 72, legacy=True) is None


def test_missing_outputs_require_continuous_evidence_for_the_same_process():
    prefix = "quiet_session_verified outputs=0\nquiet_no_outputs_verified pid=72\n"
    one = prefix + "quiet_no_outputs_check pid=72 tick=1200\n"
    complete = one + "quiet_no_outputs_check pid=72 tick=1700\n"
    assert quiet_mode(complete, 72) == "no_outputs"
    assert quiet_mode(one, 72) is None
    assert quiet_mode(complete.replace("tick=1700", "tick=1200"), 72) is None
    assert quiet_mode(complete.replace("tick=1700", "tick=4201"), 72) is None
    assert quiet_mode(complete.replace("pid=72 tick=1700", "pid=73 tick=1700"), 72) is None
    assert quiet_mode(complete + "quiet_active_verified pid=72", 72) is None
