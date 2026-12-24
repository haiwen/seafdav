import os

from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from sqlalchemy.event import contains as has_event_listener, listen as add_event_listener
from sqlalchemy.exc import DisconnectionError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import Pool
from sqlalchemy.ext.automap import automap_base

import wsgidav.util as util

Base = automap_base()
_logger = util.get_module_logger(__name__)
_DB_ERROR_PREFIX = 'Failed to init seahub database'


def init_db_session_class():
    _logger.info('Init seahub database...')
    try:
        engine = create_seahub_db_engine()
        Base.prepare(engine, reflect=True)
        Session = sessionmaker(bind=engine)
        return Session
    except Exception as e:
        detail = str(e) or repr(e)
        if isinstance(e, RuntimeError) and detail.startswith(_DB_ERROR_PREFIX):
            _logger.error('%s.', detail)
            raise
        msg = f'{_DB_ERROR_PREFIX}: {detail}'
        _logger.error(msg)
        raise RuntimeError(msg) from e


def create_seahub_db_engine():

    # import seahub_settings
    # db_infos = seahub_settings.DATABASES['default']
    # import local_settings
    # db_infos = local_settings.DATABASES['default']
    # if db_infos.get('ENGINE') != 'django.db.backends.mysql':
    #     _logger.warning('Failed to init seahub db, only mysql db supported.')
    #     return

    db_infos = {
        'HOST': os.environ.get('SEAFILE_MYSQL_DB_HOST'),
        'PORT': os.environ.get('SEAFILE_MYSQL_DB_PORT'),
        'USER': os.environ.get('SEAFILE_MYSQL_DB_USER'),
        'PASSWORD': os.environ.get('SEAFILE_MYSQL_DB_PASSWORD'),
        'NAME': os.environ.get('SEAFILE_MYSQL_DB_SEAHUB_DB_NAME')
    }

    db_host = db_infos.get('HOST')
    if db_host is None:
        db_host = '127.0.0.1'
    raw_port = db_infos.get('PORT')
    if raw_port is None:
        raw_port = '3306'
    try:
        db_port = int(raw_port)
    except (TypeError, ValueError):
        raise RuntimeError(
            f'{_DB_ERROR_PREFIX}: invalid db port: {raw_port!r}.'
        ) from None
    if not 1 <= db_port <= 65535:
        raise RuntimeError(f'{_DB_ERROR_PREFIX}: invalid db port: {raw_port!r}.')
    if not db_host:
        raise RuntimeError(f'{_DB_ERROR_PREFIX}: invalid db host: {db_host!r}.')

    if db_host.startswith('/'):
        # Unix socket paths may contain spaces; keep the raw path for pymysql.
        url_host = 'localhost'
        url_query = {'unix_socket': db_host, 'charset': 'utf8'}
    else:
        url_host = db_host
        if url_host.startswith('[') and url_host.endswith(']'):
            url_host = url_host[1:-1]
        url_query = {'charset': 'utf8'}

    db_name = db_infos.get('NAME')
    if not db_name:
        raise RuntimeError(f'{_DB_ERROR_PREFIX}: db name is not set.')
    db_user = db_infos.get('USER')
    if not db_user:
        raise RuntimeError(f'{_DB_ERROR_PREFIX}: db user is not set.')
    db_passwd = db_infos.get('PASSWORD')

    db_url = URL.create(
        'mysql+pymysql',
        username=db_user,
        password=db_passwd,
        host=url_host,
        port=db_port,
        database=db_name,
        query=url_query,
    )

    # Add pool recycle, or mysql connection will be closed by mysqld if idle
    # for too long.
    kwargs = dict(pool_recycle=300, echo=False, echo_pool=False)

    engine = create_engine(db_url, **kwargs)
    if not has_event_listener(Pool, 'checkout', ping_connection):
        # We use has_event_listener to double check in case we call create_engine
        # multipe times in the same process.
        add_event_listener(Pool, 'checkout', ping_connection)

    return engine


# This is used to fix the problem of "MySQL has gone away" that happens when
# mysql server is restarted or the pooled connections are closed by the mysql
# server beacause being idle for too long.
#
# See http://stackoverflow.com/a/17791117/1467959
# pylint: disable=unused-argument
def ping_connection(dbapi_connection, connection_record, connection_proxy):
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("SELECT 1")
        cursor.close()
    except Exception as e:
        _logger.error(e)
        _logger.info('fail to ping database server, disposing all cached connections')
        # pylint: disable=protected-access
        connection_proxy._pool.dispose()

        # Raise DisconnectionError so the pool would create a new connection
        raise DisconnectionError()
