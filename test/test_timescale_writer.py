"""The TimescaleDB writer keeps running and keeps its data when the server is not reachable.

The server is a fake of the psycopg connection: the SQL itself is not tested here."""
import queue
import threading
import time

import psycopg
import pytest

from redvypr.devices.db import db_engine_timescale as ts
from redvypr.devices.db import timescale_writer as tw

INFO = {'thread_uuid': 't', 'hostinfo': {'uuid': 'u', 'host': 'h'}}


class Server:
    def __init__(self):
        self.down = False
        self.bad_value = None       # an insert with this text in its parameters fails
        self.committed = []         # parameters of the committed inserts

    def connect(self, **kwargs):
        if self.down:
            raise psycopg.OperationalError('connection refused')
        return Connection(self)


class Cursor:
    description = None
    rowcount = 1

    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def close(self):
        pass

    def fetchone(self):
        return None

    def execute(self, sql, params=()):
        server = self.connection.server
        if server.down:
            self.connection.broken = True
            raise psycopg.OperationalError('server closed the connection unexpectedly')
        if 'INSERT' in sql:
            if server.bad_value is not None and server.bad_value in str(params):
                raise psycopg.DataError('invalid value')
            self.connection.transaction.append(params)


class Connection:
    def __init__(self, server):
        self.server = server
        self.closed = self.broken = False
        self.transaction = []

    def cursor(self):
        return Cursor(self)

    def commit(self):
        self.server.committed += self.transaction
        self.transaction = []

    def rollback(self):
        if self.broken:
            raise psycopg.OperationalError('the connection is lost')
        self.transaction = []

    def close(self):
        self.closed = True


@pytest.fixture
def server(monkeypatch):
    server = Server()
    monkeypatch.setattr(psycopg, 'connect', server.connect)

    def init(self):
        self.connect()
        self.numconfig = 1
        for table in self.config.write_config.tables:
            self.file_statistics_total['columns_flat_active'][table] = {}

    monkeypatch.setattr(ts.DbTimescaleWriter, 'init_db_write', init)
    monkeypatch.setattr(ts.DbTimescaleWriter, 'RETRY_INTERVAL', 0.1)
    return server


def config(**kwargs):
    c = tw.DeviceCustomConfig().model_dump()
    c['database'].update(kwargs)
    c['database']['write_config'] = {'tables': {'redvypr_raw': {'tabletype': 'redvypr_datapacket',
                                                                'addresses': ['@']}}}
    return c


def packet(x):
    return {'_redvypr': {'device': 'a', 'packetid': 'a', 'publisher': 'a', 't': 100.0 + x, 'numpacket': x,
                         'host': {'host': 'h', 'uuid': 'u', 'addr': 'x'}}, 't': 100.0 + x, 'x': x}


def engine(**kwargs):
    return ts.DbTimescaleWriter(config=tw.DeviceCustomConfig(**config(**kwargs)).database)


def written(server):
    """The values x of the committed packets."""
    import json
    out = []
    for params in server.committed:
        for p in params:
            if isinstance(p, str) and p.startswith('{') and '"x"' in p:
                out.append(json.loads(p)['x'])
    return out


def test_rows_are_kept_and_written_after_an_outage(server):
    db = engine(dt_commit=0, batch_size=1)
    db.insert_packet(packet(1))
    server.down = True
    db.insert_packet(packet(2))
    db.add_metadata(address="x@d:'a'", uuid='u', metadata_dict={'unit': 'K'})
    db.insert_packet(packet(3))
    assert db.connection_state == 'lost' and db.rows_pending == 3 and written(server) == [1]
    time.sleep(0.15)
    db.flush()                                  # still down: another attempt, nothing is lost
    assert db.rows_pending == 3
    server.down = False
    time.sleep(0.15)
    db.insert_packet(packet(4))
    assert written(server) == [1, 2, 3, 4] and db.rows_pending == 0
    assert db.connection_state == 'connected'
    assert db.get_status()['metadata_written'] == 1


def test_one_bad_row_does_not_stop_the_others(server):
    db = engine(dt_commit=60)
    server.bad_value = '"x": 2'
    for x in (1, 2, 3):
        db.insert_packet(packet(x))
    db.flush()
    assert written(server) == [1, 3] and db.rows_pending == 0


def test_the_memory_is_limited(server):
    db = engine(dt_commit=60, max_pending=3)
    server.down = True
    for x in range(10):
        db.insert_packet(packet(x))
    db.flush()
    assert db.rows_pending == 3 and db.rows_dropped == 7
    server.down = False
    db.disconnect()                             # a last attempt at once
    assert written(server) == [7, 8, 9]


def test_the_device_thread_survives_an_outage(server):
    qin, qout, status = queue.Queue(), queue.Queue(), queue.Queue()
    thread = threading.Thread(target=tw.start, args=(INFO, config(dt_commit=0.4), qout, qin, status), daemon=True)
    thread.start()
    states = []

    def wait(condition):
        end = time.time() + 15
        while time.time() < end:
            while not status.empty():
                states.append(status.get())
            if condition():
                return True
            time.sleep(0.05)
        return False

    qin.put(packet(1))
    assert wait(lambda: written(server) == [1])
    qin.put(packet(2))
    qin.put(packet(3))
    server.down = True
    assert wait(lambda: states and states[-1]['connection'] == 'lost')    # also without new data
    assert thread.is_alive()
    qin.put(packet(4))
    server.down = False
    assert wait(lambda: written(server)[-1] == 4)
    assert written(server) == [1, 2, 3, 4]
    qin.put({'_redvypr_command': {'command': 'stop', 'thread_uuid': 't'},
             '_redvypr': {'device': 'c', 'packetid': 'command', 'publisher': 'c', 't': 1.0,
                          'host': {'host': 'h', 'uuid': 'u', 'addr': 'x'}}})
    thread.join(10)
    assert not thread.is_alive()
