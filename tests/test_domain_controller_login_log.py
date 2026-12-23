"""Tests for recording failed WebDAV logins in the Seahub login log."""

import datetime
from types import SimpleNamespace

import pytest

pytest.importorskip("seaserv")

from wsgidav.dc import domain_controller, login_attempt, seahub_db


class FakeSession:
    def __init__(self):
        self.added = []
        self.committed = False
        self.closed = False

    def add(self, obj):
        self.added.append(obj)

    def commit(self):
        self.committed = True

    def close(self):
        self.closed = True


class FakeSessionFactory:
    def __init__(self):
        self.sessions = []

    def __call__(self):
        session = FakeSession()
        self.sessions.append(session)
        return session


class FakeUserLoginLog:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


class FakeLoginAttemptCache:
    def __init__(self):
        self.data = {}
        self.timeouts = {}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def incr(self, key, delta=1):
        current = int(self.data.get(key, 0))
        self.data[key] = current + delta
        return current + delta

    def expire(self, key, timeout):
        self.timeouts[key] = timeout
        return True

    def delete(self, key):
        self.data.pop(key, None)
        self.timeouts.pop(key, None)


@pytest.fixture
def controller(monkeypatch):
    monkeypatch.setattr(login_attempt, "cache", FakeLoginAttemptCache())
    monkeypatch.setattr(
        domain_controller.seahub_settings, "ENABLE_WEBDAV_SECRET", False, raising=False
    )
    monkeypatch.setattr(
        domain_controller, "enableTwoFactorAuth", lambda session, email: False
    )
    monkeypatch.setattr(domain_controller, "multi_tenancy_enabled", lambda: False)
    monkeypatch.setattr(
        domain_controller.seahub_db,
        "Base",
        SimpleNamespace(
            classes=SimpleNamespace(sysadmin_extra_userloginlog=FakeUserLoginLog)
        ),
    )
    factory = FakeSessionFactory()
    instance = domain_controller.SeafileDomainController.__new__(
        domain_controller.SeafileDomainController
    )
    instance.session_cls = factory
    return instance, factory


def _set_user(monkeypatch, is_active=True):
    user = SimpleNamespace(
        email="alice@example.com", role="member", is_active=is_active
    )
    monkeypatch.setattr(domain_controller.api, "get_emailuser", lambda username: user)
    monkeypatch.setattr(
        domain_controller.api, "validate_emailuser", lambda email, password: -1
    )
    return user


def test_wrong_password_records_failed_login(monkeypatch, controller):
    dc, factory = controller
    _set_user(monkeypatch)
    environ = {"REMOTE_ADDR": "192.0.2.5"}

    result = dc.basic_auth_user(
        "Seafile Authentication", "alice@example.com", "wrong", environ
    )

    assert result is False
    records = [item for session in factory.sessions for item in session.added]
    assert len(records) == 1
    record = records[0]
    assert record.username == "alice@example.com"
    assert record.login_ip == "192.0.2.5"
    assert record.login_success is False
    assert isinstance(record.login_date, datetime.datetime)
    recording_session = next(s for s in factory.sessions if s.added)
    assert recording_session.committed is True


def test_login_failure_is_logged(monkeypatch, controller):
    dc, factory = controller
    _set_user(monkeypatch)
    messages = []
    monkeypatch.setattr(
        domain_controller.seahub_db._logger,
        "warning",
        lambda msg, *args: messages.append(msg % args),
    )

    assert (
        dc.basic_auth_user(
            "Seafile Authentication",
            "alice@example.com",
            "wrong",
            {"REMOTE_ADDR": "192.0.2.5"},
        )
        is False
    )

    assert any("alice@example.com" in m and "192.0.2.5" in m for m in messages)


def test_uses_first_forwarded_for_address(monkeypatch, controller):
    dc, factory = controller
    _set_user(monkeypatch)
    environ = {
        "REMOTE_ADDR": "192.0.2.5",
        "HTTP_X_FORWARDED_FOR": "203.0.113.9, 10.0.0.1",
    }

    assert (
        dc.basic_auth_user("Seafile Authentication", "alice", "wrong", environ) is False
    )

    records = [item for session in factory.sessions for item in session.added]
    assert records[0].login_ip == "203.0.113.9"


def test_successful_login_does_not_record_failure(monkeypatch, controller):
    dc, factory = controller
    _set_user(monkeypatch)
    monkeypatch.setattr(
        domain_controller.api, "validate_emailuser", lambda email, password: 0
    )

    assert dc.basic_auth_user("Seafile Authentication", "alice", "good", {}) is True

    records = [item for session in factory.sessions for item in session.added]
    assert records == []


def test_deactivated_user_records_failed_login(monkeypatch, controller):
    dc, factory = controller
    _set_user(monkeypatch, is_active=False)
    monkeypatch.setattr(
        domain_controller.api, "validate_emailuser", lambda email, password: 0
    )

    assert dc.basic_auth_user("Seafile Authentication", "alice", "good", {}) is False

    records = [item for session in factory.sessions for item in session.added]
    assert len(records) == 1
    assert records[0].login_success is False


def test_rejected_username_records_failed_login(monkeypatch, controller):
    dc, factory = controller

    assert dc.basic_auth_user("Seafile Authentication", "o'hara", "x", {}) is False

    records = [item for session in factory.sessions for item in session.added]
    assert len(records) == 1
    assert records[0].username == "o'hara"


def test_authentication_exception_records_failed_login(monkeypatch, controller):
    dc, factory = controller

    def raise_error(username):
        raise RuntimeError("ccnet unavailable")

    monkeypatch.setattr(domain_controller.api, "get_emailuser", raise_error)

    assert dc.basic_auth_user("Seafile Authentication", "alice", "x", {}) is False

    records = [item for session in factory.sessions for item in session.added]
    assert len(records) == 1
    assert records[0].username == "alice"


def test_recording_error_does_not_change_auth_result(monkeypatch, controller):
    dc, factory = controller
    _set_user(monkeypatch)

    class BrokenLoginLog:
        def __init__(self, **kwargs):
            raise RuntimeError("database unavailable")

    monkeypatch.setattr(
        domain_controller.seahub_db.Base.classes,
        "sysadmin_extra_userloginlog",
        BrokenLoginLog,
        raising=False,
    )

    assert dc.basic_auth_user("Seafile Authentication", "alice", "wrong", {}) is False


def test_record_login_failure_is_defined_in_seahub_db():
    assert callable(seahub_db.record_login_failure)
