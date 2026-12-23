"""Track failed seafdav logins in Seafile's cache.

Redis and Memcached are supported, matching Seahub's CACHE_PROVIDER setting.
These functions use a seafdav-only key namespace so they do not interfere
with Seahub's own login-attempt counters.
"""

import os

import pylibmc
import redis
import seahub.settings as seahub_settings

KEY_PREFIX = "SeafdavLoginAttempt_"


class _RedisCache:
    """Adapter exposing the cache operations used by this module."""

    def __init__(self, client):
        self._client = client

    def get(self, key):
        return self._client.get(key)

    def increment(self, key, timeout):
        attempts = self._client.incr(key)
        if attempts == 1:
            self._client.expire(key, timeout)
        return attempts

    def delete(self, key):
        self._client.delete(key)


class _MemcachedCache:
    """Adapter for pylibmc, which raises NotFound when incrementing a missing key."""

    def __init__(self, client):
        self._client = client

    def get(self, key):
        return self._client.get(key)

    def increment(self, key, timeout):
        for _ in range(3):
            try:
                attempts = self._client.incr(key)
            except pylibmc.NotFound:
                attempts = None
            if attempts is not None:
                return attempts
            if self._client.add(key, 1, timeout):
                return 1
        raise RuntimeError(f"Unable to increment memcached key {key!r}")

    def delete(self, key):
        self._client.delete(key)


def _create_redis_client():
    return redis.Redis(
        host=os.environ.get("REDIS_HOST") or "redis",
        port=int(os.environ.get("REDIS_PORT") or "6379"),
        password=os.environ.get("REDIS_PASSWORD") or None,
    )


def _create_memcached_client():
    host = os.environ.get("MEMCACHED_HOST") or "memcached"
    port = int(os.environ.get("MEMCACHED_PORT") or "11211")
    return pylibmc.Client([f"{host}:{port}"])


def _create_cache_client():
    provider = os.environ.get("CACHE_PROVIDER", "redis")
    if provider == "redis":
        return _RedisCache(_create_redis_client())
    if provider == "memcached":
        return _MemcachedCache(_create_memcached_client())
    raise ValueError(
        f"Unsupported CACHE_PROVIDER {provider!r}: "
        "seafdav login attempt cache requires 'redis' or 'memcached'"
    )


cache = _create_cache_client()


def _username_key(username):
    return f"{KEY_PREFIX}username_{username}"


def _ip_key(ip):
    return f"{KEY_PREFIX}ip_{ip}"


def _as_int(value):
    if not value:
        return 0
    if isinstance(value, bytes):
        value = value.decode("ascii")
    return int(value)


def get_login_ip(environ):
    """Return the client IP using the same rule as seahub_db.record_login_failure."""
    environ = environ or {}
    x_forwarded_for = environ.get("HTTP_X_FORWARDED_FOR")
    if x_forwarded_for:
        return x_forwarded_for.split(",")[0]
    return environ.get("REMOTE_ADDR", "-")


def get_login_failed_attempts(username, ip):
    username_attempts = _as_int(cache.get(_username_key(username)))
    ip_attempts = _as_int(cache.get(_ip_key(ip)))
    return max(username_attempts, ip_attempts)


def _incr_login_failed_attempts(key, timeout):
    return cache.increment(key, timeout)


def incr_login_failed_attempts(username, ip):
    timeout = seahub_settings.LOGIN_ATTEMPT_TIMEOUT
    username_attempts = _incr_login_failed_attempts(_username_key(username), timeout)
    ip_attempts = _incr_login_failed_attempts(_ip_key(ip), timeout)
    return max(username_attempts, ip_attempts)


def clear_login_failed_attempts(username, ip):
    cache.delete(_username_key(username))
    cache.delete(_ip_key(ip))
