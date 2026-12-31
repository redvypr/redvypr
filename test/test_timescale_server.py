"""The TimescaleDB writer, reader and replay against a real server.

Skipped without a server. The tables of the database are removed before every test, therefore
only a database with a name ending in ``_test`` is used. Default (see the environment variables
below): localhost:5433, database redvypr_test, user and password redvypr."""
import os
import queue
import time

import numpy as np
import psycopg
import pytest

from redvypr.datasource import DataSourceConfig, open_datasource
from redvypr.devices.db import db_engine_timescale as ts
from redvypr.devices.db import db_replay as rp
from redvypr.devices.db import timescale_writer as tw

SERVER = {'host': os.environ.get('REDVYPR_TEST_DB_HOST', 'localhost'),
          'port': int(os.environ.get('REDVYPR_TEST_DB_PORT', 5433)),
          'dbname': os.environ.get('REDVYPR_TEST_DB_NAME', 'redvypr_test'),
          'user': os.environ.get('REDVYPR_TEST_DB_USER', 'redvypr'),
          'password': os.environ.get('REDVYPR_TEST_DB_PASSWORD', 'redvypr')}
INFO = {'thread_uuid': 't', 'hostinfo': {'uuid': 'u', 'host': 'h'}}


@pytest.fixture
def database():
    assert SERVER['dbname'].endswith('_test'), 'only a test database: its tables are removed'
    try:
        connection = psycopg.connect(connect_timeout=3, autocommit=True, **SERVER)
    except psycopg.OperationalError:
        pytest.skip('no TimescaleDB server')
    with connection:
        tables = connection.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'").fetchall()
        for (table,) in tables:
            connection.execute(f'DROP TABLE IF EXISTS "{table}" CASCADE')
        yield connection


def packet(x, **data):
    t = 1.7e9 + x
    out = {'_redvypr': {'device': 'a', 'packetid': 'a', 'publisher': 'a', 't': t, 'numpacket': x,
                        'host': {'host': 'h', 'uuid': 'u', 'addr': 'x'}}, 't': t, 'x': x}
    out.update(data)
    return out


def engine(**kwargs):
    config = tw.DeviceCustomConfig().model_dump()
    config['database'].update(SERVER, **kwargs)
    return ts.DbTimescaleWriter(config=tw.DeviceCustomConfig(**config).database)


def count(connection, table):
    return connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]


def test_write_read_and_replay(database, monkeypatch):
    db = engine()
    for x in range(20):
        db.insert_packet(packet(x, temperature=20.0 + x, text=f'n{x}'))
    db.add_metadata(address="temperature@d:'a'", uuid='u', metadata_dict={'unit': 'degC'})
    db.disconnect()
    assert count(database, 'redvypr_raw') == 20

    source = DataSourceConfig(dbtype='timescaledb', **SERVER)
    reader = open_datasource(source)
    data = reader.get_data("temperature @ d:'a'")
    assert data['data'].tolist() == [20.0 + x for x in range(20)] and data['t'][0] == 1.7e9
    assert reader.get_metadata("temperature @ d:'a'")['unit'] == 'degC'
    reader.close()

    monkeypatch.setattr(rp, 'CHUNK', 7)
    config = rp.DeviceCustomConfig(databases=[source], replay_mode='constant', constant_dt=0).model_dump()
    qin, qout, status = queue.Queue(), queue.Queue(), queue.Queue()
    rp.start(INFO, config, qout, qin, status)
    packets = [qout.get() for _ in range(qout.qsize())]
    last = [status.get() for _ in range(status.qsize())][-1]
    assert last['finished'] and last['error'] == '' and last['packets_total'] == 20
    assert "temperature @ d:'a'" in packets[0]['_metadata']
    assert [p['x'] for p in packets[1:]] == list(range(20))


def test_replay_of_packets_with_the_same_time(database, monkeypatch):
    db = engine()
    for x in range(12):
        p = packet(x)
        p['_redvypr']['t'] = 1.7e9 + x // 5           # several packets per time, more than a chunk
        db.insert_packet(p)
    db.disconnect()
    monkeypatch.setattr(rp, 'CHUNK', 3)
    reader = open_datasource(DataSourceConfig(dbtype='timescaledb', **SERVER))
    rows = list(rp.read_table(reader, 'redvypr_raw', chunk=3))
    reader.close()
    assert len(rows) == 12 and len({data for _, data in rows}) == 12


def test_a_lost_connection_loses_nothing(database, monkeypatch):
    monkeypatch.setattr(ts.DbTimescaleWriter, 'RETRY_INTERVAL', 0.1)
    db = engine(dt_commit=60)
    db.insert_packet(packet(1))
    db.flush()
    db.insert_packet(packet(2))
    database.execute('SELECT pg_terminate_backend(%s)', (db.conn.info.backend_pid,))
    db.flush()                              # notices the lost connection
    assert db.connection_state == 'lost' and db.rows_pending > 0
    time.sleep(0.2)
    db.flush()
    assert db.connection_state == 'connected' and db.rows_pending == 0
    db.disconnect()
    assert count(database, 'redvypr_raw') == 2


def flat_engine():
    config = tw.DeviceCustomConfig().model_dump()
    config['database'].update(SERVER)
    config['database']['write_config'] = {'tables': {'flat': {'tabletype': 'data_flat', 'addresses': ['@']}}}
    return ts.DbTimescaleWriter(config=tw.DeviceCustomConfig(**config).database)


def read_flat(name):
    reader = open_datasource(DataSourceConfig(dbtype='timescaledb', **SERVER))
    data = reader.get_data(f"{name} @ d:'a'", numeric_only=False)
    reader.close()
    return data['data'].tolist() if len(data['data']) else []


def test_types_are_kept_and_columns_widened(database):
    db = flat_engine()
    db.insert_packet(packet(1, i=1, b=True, s='text', npi=np.int64(4), npf=np.float32(2.5), lst=[1, float('nan')],
                            arr=np.arange(3), n=1, flag=False, mixed=2, num=True, Upper=1, unit='s', zero=0.0))
    db.disconnect()
    assert db.rows_failed == 0
    assert read_flat('i') == [1] and read_flat('s') == ['text'] and read_flat('b') == [True]
    assert read_flat('npi') == [4] and read_flat('npf') == [2.5] and read_flat('lst') == [[1, None]]
    assert read_flat('arr') == [[0, 1, 2]]
    assert read_flat('unit') == ['s'] and read_flat('zero') == [0.0]
    db = flat_engine()                          # a later run of the writer
    db.insert_packet(packet(2, n=2.7, flag='on', mixed='two', num=2 ** 40, Upper=2, b=False))
    db.insert_packet(packet(3, n=3, mixed=4.5, num=2.5))
    db.disconnect()
    assert db.rows_failed == 0
    assert read_flat('n') == [1.0, 2.7, 3.0] and read_flat('b') == [True, False]
    assert read_flat('flag') == [False, 'on'] and read_flat('mixed') == [2, 'two', 4.5]
    assert read_flat('num') == [1.0, float(2 ** 40), 2.5] and read_flat('Upper') == [1, 2]
