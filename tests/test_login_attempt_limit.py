"""Tests for the cached seafdav login-attempt limit."""

import base64
from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip("seaserv")

from wsgidav.dc import domain_controller, login_attempt
from wsgidav.http_authenticator import HTTPAuthenticator


class FakeCache:
    """Mimic the cache interface used by login_attempt."""

    def __init__(self):
        self.data = {}
        self.timeouts = {}
        self.increment_calls = []

    def get(self, key, default=None):
        return self.data.get(key, default)

    def increment(self, key, timeout):
        value = int(self.data.get(key, 0)) + 1
        self.data[key] = value
        self.increment_calls.append((key, timeout))
        if value == 1:
            self.timeouts[key] = timeout
        return value

    def delete(self, key):
        self.data.pop(key, None)
        self.timeouts.pop(key, None)


class FakeRedisClient:
    def __init__(self):
        self.data = {}
        self.expire_calls = []

    def get(self, key):
        return self.data.get(key)

    def incr(self, key, delta=1):
        value = self.data.get(key, 0) + delta
        self.data[key] = value
        return value

    def expire(self, key, timeout):
        self.expire_calls.append((key, timeout))
        return True

    def delete(self, key):
        self.data.pop(key, None)


class FakeMemcachedClient:
    def __init__(self):
        self.data = {}
        self.timeouts = {}
        self.add_calls = []
        self.incr_calls = []

    def get(self, key):
        return self.data.get(key)

    def add(self, key, value, timeout):
        self.add_calls.append((key, value, timeout))
        if key in self.data:
            return False
        self.data[key] = value
        self.timeouts[key] = timeout
        return True

    def incr(self, key, delta=1):
        self.incr_calls.append(key)
        if key not in self.data:
            raise login_attempt.pylibmc.NotFound(key)
        self.data[key] += delta
        return self.data[key]

    def delete(self, key):
        self.data.pop(key, None)
        self.timeouts.pop(key, None)
        return True


@pytest.fixture
def fake_cache(monkeypatch):
    fake = FakeCache()
    monkeypatch.setattr(login_attempt, "cache", fake)
    monkeypatch.setattr(login_attempt.seahub_settings, "LOGIN_ATTEMPT_TIMEOUT", 600)
    return fake


def test_counter_uses_dedicated_seafdav_prefix(fake_cache):
    login_attempt.incr_login_failed_attempts("alice", "203.0.113.9")

    keys = set(fake_cache.data)
    assert keys == {
        "SeafdavLoginAttempt_username_alice",
        "SeafdavLoginAttempt_ip_203.0.113.9",
    }
    assert all(key.startswith("SeafdavLoginAttempt_") for key in keys)
    assert not any("UserLoginAttempt_" in key for key in keys)


def test_incr_creates_keys_and_sets_timeout_once(fake_cache):
    assert login_attempt.incr_login_failed_attempts("alice", "192.0.2.5") == 1
    assert login_attempt.incr_login_failed_attempts("alice", "192.0.2.5") == 2
    assert fake_cache.timeouts == {
        "SeafdavLoginAttempt_username_alice": 600,
        "SeafdavLoginAttempt_ip_192.0.2.5": 600,
    }
    timeouts = dict(fake_cache.timeouts)

    assert login_attempt.incr_login_failed_attempts("alice", "192.0.2.5") == 3
    assert fake_cache.timeouts == timeouts


def test_get_login_failed_attempts_decodes_redis_values(fake_cache):
    fake_cache.data["SeafdavLoginAttempt_username_alice"] = b"4"
    fake_cache.data["SeafdavLoginAttempt_ip_192.0.2.5"] = "2"

    assert login_attempt.get_login_failed_attempts("alice", "192.0.2.5") == 4


def test_redis_client_uses_official_defaults(monkeypatch):
    for name in ("CACHE_PROVIDER", "REDIS_HOST", "REDIS_PORT", "REDIS_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    created = {}
    sentinel = object()

    def fake_redis(**kwargs):
        created.update(kwargs)
        return sentinel

    monkeypatch.setattr(login_attempt.redis, "Redis", fake_redis)

    assert login_attempt._create_redis_client() is sentinel
    assert created == {"host": "redis", "port": 6379, "password": None}


def test_redis_client_uses_env_overrides(monkeypatch):
    monkeypatch.setenv("CACHE_PROVIDER", "redis")
    monkeypatch.setenv("REDIS_HOST", "redis.internal")
    monkeypatch.setenv("REDIS_PORT", "6380")
    monkeypatch.setenv("REDIS_PASSWORD", "s3cret")
    created = {}

    def fake_redis(**kwargs):
        created.update(kwargs)
        return object()

    monkeypatch.setattr(login_attempt.redis, "Redis", fake_redis)

    login_attempt._create_redis_client()
    assert created == {
        "host": "redis.internal",
        "port": 6380,
        "password": "s3cret",
    }


def test_redis_client_treats_empty_password_as_none(monkeypatch):
    monkeypatch.setenv("REDIS_PASSWORD", "")
    created = {}

    def fake_redis(**kwargs):
        created.update(kwargs)
        return object()

    monkeypatch.setattr(login_attempt.redis, "Redis", fake_redis)

    login_attempt._create_redis_client()
    assert created["password"] is None


def test_default_cache_provider_uses_redis_adapter(monkeypatch):
    monkeypatch.delenv("CACHE_PROVIDER", raising=False)
    monkeypatch.setattr(login_attempt, "_create_redis_client", lambda: "redis-client")
    memcached_factory = MagicMock()
    monkeypatch.setattr(login_attempt, "_create_memcached_client", memcached_factory)

    cache = login_attempt._create_cache_client()

    assert isinstance(cache, login_attempt._RedisCache)
    assert cache._client == "redis-client"
    memcached_factory.assert_not_called()


def test_memcached_cache_provider_uses_memcached_adapter(monkeypatch):
    monkeypatch.setenv("CACHE_PROVIDER", "memcached")
    memcached_factory = MagicMock(return_value="memcached-client")
    monkeypatch.setattr(login_attempt, "_create_memcached_client", memcached_factory)
    redis_factory = MagicMock()
    monkeypatch.setattr(login_attempt, "_create_redis_client", redis_factory)

    cache = login_attempt._create_cache_client()

    assert isinstance(cache, login_attempt._MemcachedCache)
    assert cache._client == "memcached-client"
    memcached_factory.assert_called_once_with()
    redis_factory.assert_not_called()


@pytest.mark.parametrize(
    "provider", ["", "Redis", "MEMCACHED", " redis", "memcached ", "database"]
)
def test_invalid_cache_provider_raises_clear_error(monkeypatch, provider):
    monkeypatch.setenv("CACHE_PROVIDER", provider)
    redis_factory = MagicMock()
    memcached_factory = MagicMock()
    monkeypatch.setattr(login_attempt, "_create_redis_client", redis_factory)
    monkeypatch.setattr(login_attempt, "_create_memcached_client", memcached_factory)

    with pytest.raises(ValueError, match="CACHE_PROVIDER"):
        login_attempt._create_cache_client()
    redis_factory.assert_not_called()
    memcached_factory.assert_not_called()


def test_memcached_client_uses_official_defaults(monkeypatch):
    monkeypatch.delenv("MEMCACHED_HOST", raising=False)
    monkeypatch.delenv("MEMCACHED_PORT", raising=False)
    created = {}
    sentinel = object()

    def fake_client(servers):
        created["servers"] = servers
        return sentinel

    monkeypatch.setattr(login_attempt.pylibmc, "Client", fake_client)

    assert login_attempt._create_memcached_client() is sentinel
    assert created == {"servers": ["memcached:11211"]}


def test_memcached_client_uses_env_overrides(monkeypatch):
    monkeypatch.setenv("MEMCACHED_HOST", "memcached.internal")
    monkeypatch.setenv("MEMCACHED_PORT", "11212")
    created = {}

    def fake_client(servers):
        created["servers"] = servers
        return object()

    monkeypatch.setattr(login_attempt.pylibmc, "Client", fake_client)

    login_attempt._create_memcached_client()
    assert created == {"servers": ["memcached.internal:11212"]}


def test_redis_adapter_sets_timeout_only_on_first_increment():
    client = FakeRedisClient()
    cache = login_attempt._RedisCache(client)

    assert cache.increment("SeafdavLoginAttempt_test", 600) == 1
    assert cache.increment("SeafdavLoginAttempt_test", 600) == 2

    assert client.expire_calls == [("SeafdavLoginAttempt_test", 600)]


def test_memcached_adapter_adds_then_increments_without_refreshing_timeout():
    client = FakeMemcachedClient()
    cache = login_attempt._MemcachedCache(client)

    assert cache.increment("SeafdavLoginAttempt_test", 600) == 1
    assert cache.increment("SeafdavLoginAttempt_test", 600) == 2
    assert cache.increment("SeafdavLoginAttempt_test", 600) == 3

    assert client.add_calls == [("SeafdavLoginAttempt_test", 1, 600)]
    assert client.timeouts == {"SeafdavLoginAttempt_test": 600}


def test_memcached_adapter_recovers_when_add_loses_race():
    class RacingClient(FakeMemcachedClient):
        def __init__(self):
            super().__init__()
            self.data["SeafdavLoginAttempt_test"] = 1
            self.timeouts["SeafdavLoginAttempt_test"] = 600
            self.incr_failed_once = False

        def incr(self, key, delta=1):
            if not self.incr_failed_once:
                self.incr_failed_once = True
                raise login_attempt.pylibmc.NotFound(key)
            return super().incr(key, delta)

        def add(self, key, value, timeout):
            self.add_calls.append((key, value, timeout))
            return False

    client = RacingClient()
    cache = login_attempt._MemcachedCache(client)

    assert cache.increment("SeafdavLoginAttempt_test", 600) == 2
    assert client.add_calls == [("SeafdavLoginAttempt_test", 1, 600)]
    assert client.timeouts == {"SeafdavLoginAttempt_test": 600}


def test_memcached_cache_incr_get_and_clear(monkeypatch):
    client = FakeMemcachedClient()
    cache = login_attempt._MemcachedCache(client)
    monkeypatch.setattr(login_attempt, "cache", cache)
    monkeypatch.setattr(login_attempt.seahub_settings, "LOGIN_ATTEMPT_TIMEOUT", 600)

    assert login_attempt.incr_login_failed_attempts("alice", "192.0.2.5") == 1
    assert login_attempt.incr_login_failed_attempts("alice", "192.0.2.5") == 2
    assert login_attempt.get_login_failed_attempts("alice", "192.0.2.5") == 2
    assert client.timeouts == {
        "SeafdavLoginAttempt_username_alice": 600,
        "SeafdavLoginAttempt_ip_192.0.2.5": 600,
    }

    login_attempt.clear_login_failed_attempts("alice", "192.0.2.5")
    assert login_attempt.get_login_failed_attempts("alice", "192.0.2.5") == 0


def test_get_login_failed_attempts_returns_max_of_username_and_ip(fake_cache):
    login_attempt.incr_login_failed_attempts("alice", "192.0.2.5")
    login_attempt.incr_login_failed_attempts("alice", "192.0.2.5")
    login_attempt.incr_login_failed_attempts("bob", "203.0.113.9")
    login_attempt.incr_login_failed_attempts("alice", "203.0.113.9")

    assert login_attempt.get_login_failed_attempts("alice", "203.0.113.9") == 3
    assert login_attempt.get_login_failed_attempts("bob", "192.0.2.5") == 2
    assert login_attempt.get_login_failed_attempts("carol", "198.51.100.7") == 0


def test_clear_login_failed_attempts_deletes_username_and_ip_keys(fake_cache):
    login_attempt.incr_login_failed_attempts("alice", "192.0.2.5")
    login_attempt.incr_login_failed_attempts("bob", "203.0.113.9")

    login_attempt.clear_login_failed_attempts("alice", "192.0.2.5")

    assert "SeafdavLoginAttempt_username_alice" not in fake_cache.data
    assert "SeafdavLoginAttempt_ip_192.0.2.5" not in fake_cache.data
    assert login_attempt.get_login_failed_attempts("alice", "192.0.2.5") == 0
    assert login_attempt.get_login_failed_attempts("bob", "203.0.113.9") == 1


@pytest.mark.parametrize(
    "environ, expected",
    [
        (
            {
                "HTTP_X_FORWARDED_FOR": "203.0.113.9, 10.0.0.1",
                "REMOTE_ADDR": "192.0.2.5",
            },
            "203.0.113.9",
        ),
        ({"REMOTE_ADDR": "192.0.2.5"}, "192.0.2.5"),
        ({}, "-"),
        (None, "-"),
    ],
)
def test_get_login_ip_matches_record_login_failure_rule(environ, expected):
    assert login_attempt.get_login_ip(environ) == expected


@pytest.fixture
def dc(monkeypatch, fake_cache):
    monkeypatch.setattr(domain_controller.seahub_settings, "LOGIN_ATTEMPT_LIMIT", 3)
    monkeypatch.setattr(domain_controller.seahub_settings, "LOGIN_ATTEMPT_TIMEOUT", 600)
    records = []

    def fake_record_login_failure(session_cls, username, environ):
        records.append(
            {
                "username": username,
                "environ": environ,
                "login_success": False,
            }
        )

    monkeypatch.setattr(
        domain_controller.seahub_db, "record_login_failure", fake_record_login_failure
    )
    instance = domain_controller.SeafileDomainController.__new__(
        domain_controller.SeafileDomainController
    )
    instance.session_cls = None
    return instance, records


def test_failures_before_limit_do_not_mark_retry_after(monkeypatch, dc):
    controller, records = dc
    verified = []

    def fail(realm, username, password, environ):
        verified.append(username)
        return False

    monkeypatch.setattr(controller, "_basic_auth_user", fail)

    for expected_attempts in (1, 2):
        environ = {"REMOTE_ADDR": "192.0.2.5"}
        assert controller.basic_auth_user("realm", "alice", "wrong", environ) is False
        assert "wsgidav.auth.login_attempt_retry_after" not in environ
        assert (
            login_attempt.get_login_failed_attempts("alice", "192.0.2.5")
            == expected_attempts
        )

    assert verified == ["alice", "alice"]
    assert [record["login_success"] for record in records] == [False, False]


def test_attempt_reaching_limit_marks_retry_after(monkeypatch, dc):
    controller, records = dc
    verified = []

    def fail(realm, username, password, environ):
        verified.append(username)
        return False

    monkeypatch.setattr(controller, "_basic_auth_user", fail)

    for _ in range(2):
        assert (
            controller.basic_auth_user(
                "realm", "alice", "wrong", {"REMOTE_ADDR": "192.0.2.5"}
            )
            is False
        )

    environ = {"REMOTE_ADDR": "192.0.2.5"}
    assert controller.basic_auth_user("realm", "alice", "wrong", environ) is False
    assert environ["wsgidav.auth.login_attempt_retry_after"] == 600
    assert len(verified) == 3
    assert len(records) == 3

    blocked_environ = {"REMOTE_ADDR": "192.0.2.5"}
    assert (
        controller.basic_auth_user("realm", "alice", "wrong", blocked_environ) is False
    )
    assert blocked_environ["wsgidav.auth.login_attempt_retry_after"] == 600
    assert len(verified) == 3
    assert len(records) == 3


def test_success_clears_counter_and_does_not_record_success(monkeypatch, dc):
    controller, records = dc
    login_attempt.incr_login_failed_attempts("alice", "192.0.2.5")
    login_attempt.incr_login_failed_attempts("alice", "192.0.2.5")

    def succeed(realm, username, password, environ):
        environ["http_authenticator.username"] = "alice@example.com"
        return True

    monkeypatch.setattr(controller, "_basic_auth_user", succeed)
    environ = {"REMOTE_ADDR": "192.0.2.5"}

    assert controller.basic_auth_user("realm", "alice", "good", environ) is True
    assert login_attempt.get_login_failed_attempts("alice", "192.0.2.5") == 0
    assert records == []
    assert "wsgidav.auth.login_attempt_retry_after" not in environ


def test_failure_counts_first_forwarded_for_ip(monkeypatch, dc, fake_cache):
    controller, _ = dc
    monkeypatch.setattr(controller, "_basic_auth_user", lambda *args: False)
    environ = {
        "REMOTE_ADDR": "192.0.2.5",
        "HTTP_X_FORWARDED_FOR": "203.0.113.9, 10.0.0.1",
    }

    assert controller.basic_auth_user("realm", "alice", "wrong", environ) is False

    assert "SeafdavLoginAttempt_ip_203.0.113.9" in fake_cache.data
    assert "SeafdavLoginAttempt_ip_192.0.2.5" not in fake_cache.data


class StubDomainController:
    def __init__(self, retry_after=None):
        self.retry_after = retry_after
        self.calls = []

    def get_domain_realm(self, path, environ):
        return "test_realm"

    def require_authentication(self, realm, environ):
        return True

    def supports_http_digest_auth(self):
        return False

    def basic_auth_user(self, realm, user_name, password, environ):
        self.calls.append((user_name, password))
        if self.retry_after is not None:
            environ["wsgidav.auth.login_attempt_retry_after"] = self.retry_after
        return False


def make_auth(domain_controller):
    config = {
        "http_authenticator": {
            "accept_basic": True,
            "accept_digest": False,
            "default_to_digest": False,
        }
    }
    app = MagicMock(return_value=[b"OK"])
    with patch(
        "wsgidav.http_authenticator.make_domain_controller",
        return_value=domain_controller,
    ):
        return HTTPAuthenticator(app, domain_controller, config)


def basic_environ():
    credentials = base64.b64encode(b"alice:secret").decode()
    return {
        "PATH_INFO": "/share",
        "REQUEST_METHOD": "GET",
        "HTTP_AUTHORIZATION": f"Basic {credentials}",
        "REMOTE_ADDR": "192.0.2.5",
    }


def test_failed_basic_auth_without_limit_returns_401():
    dc = StubDomainController()
    auth = make_auth(dc)
    captured = {}

    def start_response(status, headers):
        captured["status"] = status
        captured["headers"] = dict(headers)

    body = auth.handle_basic_auth_request(basic_environ(), start_response)

    assert captured["status"] == "401 Not Authorized"
    assert "WWW-Authenticate" in captured["headers"]
    assert "Retry-After" not in captured["headers"]
    assert dc.calls == [("alice", "secret")]
    assert body


def test_limited_basic_auth_returns_429_with_retry_after():
    dc = StubDomainController(retry_after=600)
    auth = make_auth(dc)
    captured = {}

    def start_response(status, headers):
        captured["status"] = status
        captured["headers"] = dict(headers)

    body = auth.handle_basic_auth_request(basic_environ(), start_response)

    assert captured["status"] == "429 Too Many Requests"
    assert captured["headers"]["Retry-After"] == "600"
    assert "WWW-Authenticate" not in captured["headers"]
    assert captured["headers"]["Content-Type"] == "text/plain; charset=utf-8"
    assert int(captured["headers"]["Content-Length"]) == len(body[0])
    assert "Date" in captured["headers"]


def test_send_too_many_requests_response_reads_environ_marker():
    auth = make_auth(StubDomainController())
    environ = {"wsgidav.auth.login_attempt_retry_after": 900}
    captured = {}

    def start_response(status, headers):
        captured["status"] = status
        captured["headers"] = dict(headers)

    body = auth.send_too_many_requests_response(environ, start_response)

    assert captured["status"] == "429 Too Many Requests"
    assert captured["headers"]["Retry-After"] == "900"
    assert "WWW-Authenticate" not in captured["headers"]
    assert body


def test_basic_auth_end_to_end_enforces_limit(monkeypatch, dc):
    controller, records = dc
    monkeypatch.setattr(domain_controller.seahub_settings, "LOGIN_ATTEMPT_LIMIT", 2)
    verified = []

    def fail(realm, username, password, environ):
        verified.append(username)
        return False

    monkeypatch.setattr(controller, "_basic_auth_user", fail)
    auth = make_auth(controller)

    def send_request():
        captured = {}

        def start_response(status, headers):
            captured["status"] = status
            captured["headers"] = dict(headers)

        body = auth.handle_basic_auth_request(basic_environ(), start_response)
        return captured, body

    first, _ = send_request()
    assert first["status"] == "401 Not Authorized"
    assert "Retry-After" not in first["headers"]

    second, _ = send_request()
    assert second["status"] == "429 Too Many Requests"
    assert second["headers"]["Retry-After"] == "600"

    third, _ = send_request()
    assert third["status"] == "429 Too Many Requests"
    assert third["headers"]["Retry-After"] == "600"
    assert verified == ["alice", "alice"]
    assert len(records) == 2
