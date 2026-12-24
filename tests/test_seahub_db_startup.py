"""Regression tests for failing fast when the seahub database is unavailable."""

from types import SimpleNamespace

import pytest

pytest.importorskip("sqlalchemy")

from sqlalchemy.engine import URL
from sqlalchemy.orm import sessionmaker

from wsgidav.dc import seahub_db


def assert_db_url(url, *, host, port, database, username, password, query):
    assert isinstance(url, URL)
    assert url.drivername == "mysql+pymysql"
    assert url.host == host
    assert url.port == port
    assert url.database == database
    assert url.username == username
    assert url.password == password
    assert dict(url.query) == query


def set_valid_db_env(monkeypatch):
    monkeypatch.setenv("SEAFILE_MYSQL_DB_HOST", "db")
    monkeypatch.setenv("SEAFILE_MYSQL_DB_PORT", "3306")
    monkeypatch.setenv("SEAFILE_MYSQL_DB_USER", "root")
    monkeypatch.setenv("SEAFILE_MYSQL_DB_PASSWORD", "secret")
    monkeypatch.setenv("SEAFILE_MYSQL_DB_SEAHUB_DB_NAME", "seahub")


def capture_engine_url(monkeypatch):
    captured = {}
    engine = object()

    def fake_create_engine(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return engine

    monkeypatch.setattr(seahub_db, "create_engine", fake_create_engine)
    monkeypatch.setattr(seahub_db, "has_event_listener", lambda *args: True)
    return captured, engine


def test_init_db_session_class_returns_bound_sessionmaker(monkeypatch):
    engine = object()
    prepare_calls = []

    class FakeBase:
        @staticmethod
        def prepare(bind, reflect=False):
            prepare_calls.append((bind, reflect))

    monkeypatch.setattr(seahub_db, "Base", FakeBase)
    monkeypatch.setattr(seahub_db, "create_seahub_db_engine", lambda: engine)

    session_cls = seahub_db.init_db_session_class()

    assert isinstance(session_cls, sessionmaker)
    assert session_cls.kw["bind"] is engine
    assert prepare_calls == [(engine, True)]


def test_db_connection_failure_raises_runtime_error(monkeypatch):
    cause = OSError("Can't connect to MySQL server on 'db'")

    def fail_prepare(bind, reflect=False):
        raise cause

    monkeypatch.setattr(seahub_db, "create_seahub_db_engine", lambda: object())
    monkeypatch.setattr(seahub_db, "Base", SimpleNamespace(prepare=fail_prepare))

    with pytest.raises(RuntimeError) as exc_info:
        seahub_db.init_db_session_class()

    message = str(exc_info.value)
    assert "seahub database" in message
    assert "Can't connect to MySQL server" in message
    assert exc_info.value.__cause__ is cause


def test_engine_creation_failure_raises_runtime_error(monkeypatch):
    cause = ImportError("No module named 'pymysql'")

    def fail_engine():
        raise cause

    monkeypatch.setattr(seahub_db, "create_seahub_db_engine", fail_engine)

    with pytest.raises(RuntimeError) as exc_info:
        seahub_db.init_db_session_class()

    message = str(exc_info.value)
    assert "seahub database" in message
    assert "pymysql" in message
    assert exc_info.value.__cause__ is cause


@pytest.mark.parametrize(
    "missing_key, expected",
    [
        ("SEAFILE_MYSQL_DB_SEAHUB_DB_NAME", "db name"),
        ("SEAFILE_MYSQL_DB_USER", "db user"),
    ],
)
def test_missing_db_config_raises_runtime_error(monkeypatch, missing_key, expected):
    set_valid_db_env(monkeypatch)
    monkeypatch.delenv(missing_key, raising=False)

    with pytest.raises(RuntimeError) as exc_info:
        seahub_db.init_db_session_class()

    message = str(exc_info.value)
    assert "seahub database" in message
    assert expected in message


@pytest.mark.parametrize("port", ["not-a-port", "0", "65536"])
def test_invalid_db_port_raises_runtime_error(monkeypatch, port):
    set_valid_db_env(monkeypatch)
    monkeypatch.setenv("SEAFILE_MYSQL_DB_PORT", port)

    with pytest.raises(RuntimeError, match="seahub database.*invalid db port"):
        seahub_db.init_db_session_class()


def test_empty_db_host_raises_runtime_error(monkeypatch):
    set_valid_db_env(monkeypatch)
    monkeypatch.setenv("SEAFILE_MYSQL_DB_HOST", "")

    with pytest.raises(RuntimeError, match="seahub database.*invalid db host"):
        seahub_db.init_db_session_class()


def test_normal_tcp_url_unchanged(monkeypatch):
    set_valid_db_env(monkeypatch)
    monkeypatch.setenv("SEAFILE_MYSQL_DB_PASSWORD", "p@ss word")
    captured, engine = capture_engine_url(monkeypatch)

    assert seahub_db.create_seahub_db_engine() is engine
    assert_db_url(
        captured["url"],
        host="db",
        port=3306,
        database="seahub",
        username="root",
        password="p@ss word",
        query={"charset": "utf8"},
    )
    assert captured["kwargs"] == {
        "pool_recycle": 300,
        "echo": False,
        "echo_pool": False,
    }


def test_normal_unix_socket_url_unchanged(monkeypatch):
    set_valid_db_env(monkeypatch)
    monkeypatch.delenv("SEAFILE_MYSQL_DB_PASSWORD", raising=False)
    monkeypatch.setenv("SEAFILE_MYSQL_DB_HOST", "/var/run/mysqld/mysqld.sock")
    captured, engine = capture_engine_url(monkeypatch)

    assert seahub_db.create_seahub_db_engine() is engine
    assert_db_url(
        captured["url"],
        host="localhost",
        port=3306,
        database="seahub",
        username="root",
        password=None,
        query={
            "unix_socket": "/var/run/mysqld/mysqld.sock",
            "charset": "utf8",
        },
    )


@pytest.mark.parametrize("host", ["[::1]", "::1"])
def test_ipv6_host_is_preserved(monkeypatch, host):
    set_valid_db_env(monkeypatch)
    monkeypatch.setenv("SEAFILE_MYSQL_DB_HOST", host)
    captured, engine = capture_engine_url(monkeypatch)

    assert seahub_db.create_seahub_db_engine() is engine
    url = captured["url"]
    assert_db_url(
        url,
        host="::1",
        port=3306,
        database="seahub",
        username="root",
        password="secret",
        query={"charset": "utf8"},
    )
    assert "[::1]" in url.render_as_string(hide_password=False)


def test_unix_socket_path_with_space(monkeypatch):
    set_valid_db_env(monkeypatch)
    socket_path = "/var/run/my sql/mysqld.sock"
    monkeypatch.setenv("SEAFILE_MYSQL_DB_HOST", socket_path)
    captured, engine = capture_engine_url(monkeypatch)

    assert seahub_db.create_seahub_db_engine() is engine
    assert_db_url(
        captured["url"],
        host="localhost",
        port=3306,
        database="seahub",
        username="root",
        password="secret",
        query={"unix_socket": socket_path, "charset": "utf8"},
    )


def test_default_host_and_port(monkeypatch):
    set_valid_db_env(monkeypatch)
    monkeypatch.delenv("SEAFILE_MYSQL_DB_HOST")
    monkeypatch.delenv("SEAFILE_MYSQL_DB_PORT")
    captured, engine = capture_engine_url(monkeypatch)

    assert seahub_db.create_seahub_db_engine() is engine
    assert_db_url(
        captured["url"],
        host="127.0.0.1",
        port=3306,
        database="seahub",
        username="root",
        password="secret",
        query={"charset": "utf8"},
    )


def test_domain_controller_init_propagates_db_error(monkeypatch):
    pytest.importorskip("seaserv")
    pytest.importorskip("seahub.settings")
    from wsgidav.dc import domain_controller

    def fail():
        raise RuntimeError("Failed to init seahub database: connection refused")

    monkeypatch.setattr(domain_controller.seahub_db, "init_db_session_class", fail)

    with pytest.raises(RuntimeError, match="seahub database"):
        domain_controller.SeafileDomainController(None, {})
