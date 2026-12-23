"""Track failed seafdav logins in Seafile's Redis cache.

These functions use a seafdav-only key namespace so they do not interfere
with Seahub's own login-attempt counters.
"""

import os

import redis
import seahub.settings as seahub_settings

KEY_PREFIX = "SeafdavLoginAttempt_"


def _create_redis_client():
    provider = (os.environ.get("CACHE_PROVIDER") or "redis").strip().lower()
    if provider != "redis":
        raise ValueError(
            f"Unsupported CACHE_PROVIDER {provider!r}: "
            "seafdav login attempt cache requires 'redis'"
        )
    return redis.Redis(
        host=os.environ.get("REDIS_HOST") or "redis",
        port=int(os.environ.get("REDIS_PORT") or "6379"),
        password=os.environ.get("REDIS_PASSWORD") or None,
    )


cache = _create_redis_client()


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
    attempts = cache.incr(key)
    if attempts == 1:
        cache.expire(key, timeout)
    return attempts


def incr_login_failed_attempts(username, ip):
    timeout = seahub_settings.LOGIN_ATTEMPT_TIMEOUT
    username_attempts = _incr_login_failed_attempts(_username_key(username), timeout)
    ip_attempts = _incr_login_failed_attempts(_ip_key(ip), timeout)
    return max(username_attempts, ip_attempts)


def clear_login_failed_attempts(username, ip):
    cache.delete(_username_key(username))
    cache.delete(_ip_key(ip))
