"""Database replay: the packets saved by the SQLite writer are published again."""
import os
import queue
import sqlite3
import threading
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PyQt6 import QtWidgets

from redvypr.datasource import DataSourceConfig
from redvypr.devices.db import db_replay as rp
from redvypr.devices.db import sqlite_writer as sw
from redvypr.redvypr_address import RedvyprAddress
from redvypr.redvypr_main_widget import redvyprMainWidget

INFO = {'thread_uuid': 't', 'hostinfo': {'uuid': 'u', 'host': 'h'}}
STOP = {'_redvypr_command': {'command': 'stop', 'thread_uuid': 't'},
        '_redvypr': {'device': 'c', 'packetid': 'command', 'publisher': 'c', 't': 1.0,
                     'host': {'host': 'h', 'uuid': 'u', 'addr': 'x'}}}


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def packet(t, device='a', **data):
    out = {'_redvypr': {'device': device, 'packetid': device, 'publisher': device, 't': t, 'numpacket': 1,
                        'tag': {'u': 1}, 'host': {'host': 'h', 'uuid': 'u', 'addr': 'x'}}, 't': t}
    out.update(data)
    return out


def save(path, packets):
    """A database written by the SQLite writer."""
    config = sw.DeviceCustomConfig().model_dump()
    config['database'].update(filepath=str(path), file_format='{name}')
    qin, qout, status = queue.Queue(), queue.Queue(), queue.Queue()
    for p in packets + [STOP]:
        qin.put(p)
    sw.start(INFO, config, qout, qin, status)
    assert os.path.isfile(path)
    return DataSourceConfig(name=os.path.basename(path), filepath=str(path))


def replay(databases, **kwargs):
    """(published packets, last status)"""
    kwargs.setdefault('replay_mode', 'constant')
    kwargs.setdefault('constant_dt', 0)
    config = rp.DeviceCustomConfig(databases=databases, **kwargs).model_dump()
    qin, qout, status = queue.Queue(), queue.Queue(), queue.Queue()
    rp.start(INFO, config, qout, qin, status)
    return [qout.get() for _ in range(qout.qsize())], [status.get() for _ in range(status.qsize())][-1]


def test_all_packets_in_order_of_two_files(tmp_path, monkeypatch):
    monkeypatch.setattr(rp, 'CHUNK', 4)
    first = save(tmp_path / 'first.sqlite', [packet(1000.0 + 2 * i, x=2 * i) for i in range(12)])
    second = save(tmp_path / 'second.sqlite', [packet(1001.0 + 2 * i, 'b', x=2 * i + 1) for i in range(5)])
    packets, status = replay([first, second])
    assert [p['x'] for p in packets] == list(range(10)) + [10, 12, 14, 16, 18, 20, 22]
    assert status['finished'] and status['error'] == ''
    assert status['packets_published'] == 17
    assert all(p['_redvypr']['tag'] == {} for p in packets)
    assert not any('_redvypr_command' in p for p in packets)     # the stop command was saved too


def test_filter_time_range_and_realtime(tmp_path):
    import datetime
    t0 = 1.7e9
    database = save(tmp_path / 'db.sqlite',
                    [packet(t0 + i, 'a' if i % 2 else 'b', x=i) for i in range(10)])
    packets, _ = replay([database], packet_filter=[RedvyprAddress("@d:'a'")],
                        tstart=datetime.datetime.fromtimestamp(t0 + 3), tend=datetime.datetime.fromtimestamp(t0 + 7))
    assert [p['x'] for p in packets] == [3, 5, 7]
    t = time.time()
    packets, _ = replay([database], replay_mode='realtime', speedup=10)
    assert len(packets) == 10 and 0.8 < time.time() - t < 3


def test_metadata_is_published_first(tmp_path):
    path = tmp_path / 'meta.sqlite'
    database = save(path, [packet(1000.0, x=1)])
    with sqlite3.connect(path) as con:
        con.execute("INSERT INTO redvypr_metadata (redvypr_address, uuid, metadata) VALUES (?, ?, ?)",
                    ("x@d:'a'", 'u', '{"unit": "K"}'))
    packets, _ = replay([database])
    assert "x @ d:'a'" in packets[0]['_metadata'] and packets[1]['x'] == 1


def test_errors_are_reported(tmp_path):
    assert replay([])[1]['error'] == 'No database chosen'
    missing = DataSourceConfig(filepath=str(tmp_path / 'not_there.sqlite'))
    assert 'not found' in replay([missing])[1]['error']


def test_stop(tmp_path):
    database = save(tmp_path / 'db.sqlite', [packet(1000.0 + i, x=i) for i in range(100)])
    config = rp.DeviceCustomConfig(databases=[database]).model_dump()     # realtime: 100 s
    qin, qout, status = queue.Queue(), queue.Queue(), queue.Queue()
    thread = threading.Thread(target=rp.start, args=(INFO, config, qout, qin, status), daemon=True)
    thread.start()
    time.sleep(0.5)
    qin.put(STOP)
    thread.join(5)
    assert not thread.is_alive() and qout.qsize() < 5


def wait(app, condition, timeout=30):
    end = time.time() + timeout
    while not condition() and time.time() < end:
        app.processEvents()
        time.sleep(0.05)
    return condition()


def test_device_delivers_to_subscribers(app, tmp_path):
    database = save(tmp_path / 'db.sqlite', [packet(1000.0 + i, x=i) for i in range(8)])
    window = redvyprMainWidget(width=900, height=700, hostname='replay')
    r = window.redvypr_widget.redvypr
    r.add_device(devicemodulename='redvypr.devices.db.db_replay')
    device = r.devices[-1]['device']
    widget = device.redvyprdevicewidget
    widget.backend_changed(True, database.filepath)
    assert database.filepath in widget.sources_label.text()
    widget.mode_combo.setCurrentText('constant')
    widget.dt_spin.setValue(0.02)

    config = sw.DeviceCustomConfig().model_dump()
    config['database'].update(filepath=str(tmp_path / 'copy.sqlite'), file_format='{name}', storage='file',
                              append_to_file=True, dt_commit=0.1)
    r.add_device(devicemodulename='redvypr.devices.db.sqlite_writer',
                 custom_config=sw.DeviceCustomConfig(**config))
    receiver = r.devices[-1]['device']
    receiver.thread_start()

    def received():
        try:
            with sqlite3.connect(tmp_path / 'copy.sqlite') as con:
                return con.execute("SELECT COUNT(*) FROM redvypr_raw WHERE device = 'a'").fetchone()[0]
        except sqlite3.Error:
            return 0

    assert wait(app, lambda: os.path.isfile(tmp_path / 'copy.sqlite'))
    time.sleep(0.5)                 # the writer subscribes
    widget.startbutton.click()
    assert wait(app, lambda: 'finished' in widget.status_label.text()), widget.status_label.text()
    assert wait(app, lambda: received() == 8), received()
    receiver.thread_stop()
