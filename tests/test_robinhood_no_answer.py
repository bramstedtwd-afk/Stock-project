"""Neither a silent Robinhood nor an unanswered approval request may hang a scheduled job."""

from __future__ import annotations

import pytest

requests = pytest.importorskip("requests")
rh = pytest.importorskip("robin_stocks.robinhood")

from stocksage import robinhood, security  # noqa: E402


@pytest.fixture
def broker(monkeypatch, tmp_path):
    """The real robin_stocks login code with a saved session and a scripted network."""
    import pickle

    import robin_stocks.robinhood.authentication as auth

    monkeypatch.setenv("ROBINHOOD_USERNAME", "someone")
    monkeypatch.setenv("ROBINHOOD_PASSWORD", "secret")
    monkeypatch.delenv("ROBINHOOD_MFA_SECRET", raising=False)
    monkeypatch.setattr(robinhood, "_failure_path", lambda: tmp_path / "failed.txt")
    monkeypatch.setattr(auth.os.path, "expanduser", lambda p: str(tmp_path))
    (tmp_path / ".tokens").mkdir()
    for folder in (tmp_path, tmp_path / ".tokens"):
        (folder / "robinhood.pickle").write_bytes(pickle.dumps(
            {"access_token": "a", "token_type": "Bearer", "refresh_token": "r", "device_token": "d"}))
    log = []
    monkeypatch.setattr(security, "record_access", lambda *a: log.append(a))
    monkeypatch.setattr(security, "harden_file", lambda *a: None)
    monkeypatch.setattr("time.sleep", lambda s: None)
    calls, session = [], rh.globals.SESSION
    monkeypatch.setattr(session, "headers", dict(session.headers))
    monkeypatch.delattr(session, "stocksage_timeout", raising=False)

    def network(answers):
        def request(method, url, **kwargs):
            calls.append((method, url, kwargs.get("timeout")))
            got = answers.pop(0) if answers else requests.exceptions.ReadTimeout("silent")
            if isinstance(got, Exception):
                raise got
            r = requests.Response()
            r.status_code, r._content = got, b"{}"
            return r
        monkeypatch.setattr(session, "request", request)
    yield network, calls, log, tmp_path / "failed.txt"
    session.__dict__.pop("stocksage_timeout", None)


def test_silence_ends_the_attempt_without_a_fresh_sign_in(broker):
    network, calls, log, failed = broker
    network([])
    assert robinhood.RobinhoodClient().login("daily") is False
    assert [m for m, *_ in calls] == ["GET"] * robinhood.SESSION_TRIES, "no sign-in was posted: no phone request"
    assert all(t == robinhood.TIMEOUT for *_, t in calls), "every request has a time limit"
    assert not failed.exists() and "no answer" in log[-1][2], "the next scheduled run may try at once"


def test_one_silent_moment_does_not_lose_the_session(broker):
    network, calls, log, _ = broker
    network([requests.exceptions.ConnectionError("blip"), 200])
    assert robinhood.RobinhoodClient().login("daily") is True
    assert len(calls) == 2 and log[-1][0] == security.SESSION_REUSED


def test_a_session_robinhood_rejects_still_leads_to_a_sign_in(broker):
    network, calls, *_ = broker
    network([401])
    robinhood.RobinhoodClient().login("daily")
    assert any(m == "POST" for m, *_ in calls), "an expired session is a different matter"


def test_an_approval_nobody_gives_ends_the_wait():
    """2026-12-30: "not approved yet" was asked again for an hour, until someone looked."""
    now, asked = [0.0], []

    def sleep(seconds):
        now[0] += seconds

    def real(url, *a, **k):
        asked.append(url)
        return {"challenge_status": "issued"}
    get = robinhood.patient_get(real, sleep=sleep, clock=lambda: now[0])
    with pytest.raises(TimeoutError, match="not approved"):
        get("https://api.robinhood.com/push/abc/get_prompts_status/")
    assert now[0] == robinhood.APPROVAL_WAIT and len(asked) == robinhood.APPROVAL_WAIT / robinhood.APPROVAL_POLL + 1


def test_the_time_limit_is_added_once():
    class Session:
        def request(self, method, url, **kwargs):
            return kwargs["timeout"]
    fake = type("rh", (), {"globals": type("g", (), {"SESSION": Session()})})
    robinhood._limit_waiting(fake)
    first = fake.globals.SESSION.request
    robinhood._limit_waiting(fake)
    assert fake.globals.SESSION.request is first
    assert first("GET", "u") == robinhood.TIMEOUT and first("POST", "u", timeout=16) == 16
