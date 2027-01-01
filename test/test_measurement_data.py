"""The recorded data of a measurement: databases, check and export."""
import csv
import datetime
import os
import queue
import re
import sqlite3
import zipfile

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import netCDF4
import pytest
import yaml
from PyQt6 import QtWidgets

from redvypr import events, measurement_data as md
from redvypr.datasource import DataSourceConfig
from redvypr.devices.db import db_replay, sqlite_writer
from redvypr.metadata_sources import LoadCancelled
from redvypr.redvypr_main_widget import redvyprMainWidget
from redvypr.widgets.redvypr_measurement_data_widget import MeasurementDataWidget

UTC = datetime.timezone.utc
T0 = 1.75e9
INFO = {'thread_uuid': 't', 'hostinfo': {'uuid': 'u', 'host': 'h'}}
STREAMS = {'Temperature': "temp @ d:'ctd'", 'Latitude': "lat @ d:'gps'"}


def packet(t, device, numpacket=1, **data):
    return {'_redvypr': {'device': device, 'packetid': device, 'publisher': device, 't': t, 'numpacket': numpacket,
                         'tag': {'u': 1}, 'host': {'host': 'h', 'uuid': 'u', 'addr': 'x'}}, 't': t, **data}


STOP = {**packet(1.0, 'c'), '_redvypr_command': {'command': 'stop', 'thread_uuid': 't'}}


def save(path, packets, tables=None) -> DataSourceConfig:
    """A database written by the SQLite writer."""
    config = sqlite_writer.DeviceCustomConfig().model_dump()
    config['database'].update(filepath=str(path), file_format='{name}')
    for name in set(config['database']['write_config']['tables']) - set(tables or config['database']['write_config']['tables']):
        del config['database']['write_config']['tables'][name]
    qin = queue.Queue()
    for p in packets + [STOP]:
        qin.put(p)
    sqlite_writer.start(INFO, config, queue.Queue(), qin, queue.Queue())
    return DataSourceConfig(name=os.path.basename(path), filepath=str(path))


def data(n=100, gap=(), ctd=True):
    """ctd with 1 Hz and gps with 0.5 Hz, seconds since T0. No ctd in the gap."""
    out = []
    for i in range(n):
        if ctd and i not in gap:
            out.append(packet(T0 + i, 'ctd', i, temp=i / 10, cond=float(i), note='x'))
        if i % 2 == 0:
            out.append(packet(T0 + i + .1, 'gps', i, lat=54.0 + i / 1000, lon=12.0))
    return out


def measurement(start=20, end=60, streams=STREAMS, **fields):
    return events.new_event(**{'name': 'CTD: 1/2', 'num': 1, 'eventtype': 'measurement', 'datastreams': streams,
                               'tstart': datetime.datetime.fromtimestamp(T0 + start, UTC),
                               'tend': datetime.datetime.fromtimestamp(T0 + end, UTC), **fields})


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def main(app):
    main = redvyprMainWidget(width=800, height=600, hostname='data')
    main.r = main.redvypr_widget.redvypr
    yield main


def checked(event, sources):
    with md.Recording(event, sources) as recording:
        return md.check(recording)


def test_find_gaps():
    assert md.find_gaps([], 0, 10) == (None, [(0, 10)])
    assert md.find_gaps([5], 0, 10) == (None, [])
    assert md.find_gaps(range(101), 0, 100) == (1, [])
    times = [t for t in range(20, 90) if not 40 < t < 50]
    assert md.find_gaps(times, 0, 100) == (1, [(0, 20), (40, 50), (89, 100)])
    assert md.find_gaps(range(0, 6000, 600), 0, 6000) == (600, [])      # a slow logger has no gaps


def test_check(tmp_path):
    result = checked(measurement(), [save(tmp_path / 'a.sqlite', data())])
    temp, lat = result.streams
    assert (temp.num, temp.minimum, temp.maximum, temp.interval) == (41, 2.0, 6.0, 1.0)
    assert (lat.num, lat.interval) == (20, 2.0) and lat.t_first == T0 + 20.1
    assert result.complete and result.packets == 61 and result.devices == ['ctd', 'gps']


def test_check_finds_what_is_missing(tmp_path):
    source = save(tmp_path / 'a.sqlite', data(50, gap=range(30, 41)) + [packet(T0 + 51, 'ctd', temp=float('nan'))])
    streams = {**STREAMS, 'Other': "salt @ d:'ctd'", 'bad': "@d:'ctd'"}
    result = checked(measurement(-60, 120, streams), [source])
    states = {s.name: s.state(result) for s in result.streams}
    assert states['Temperature'] == 'starts 60 s late, gap of 12 s, ends 69 s early, 1 without a value'
    assert states['Other'] == 'no data' and 'cannot be read' in states['bad'] and not result.complete
    running = measurement(streams={'temp': 'temp'}).model_copy(update={'tend': None})
    assert checked(running, [source]).streams[0].state(result).startswith('starts') is False


def test_packets_of_several_databases_once(tmp_path):
    """Hourly files, and the same packets in a second database which writes them in another way."""
    packets = data()
    sources = [save(tmp_path / '1.sqlite', packets[:70]), save(tmp_path / '2.sqlite', packets[70:]),
               save(tmp_path / 'copy.sqlite', packets)]
    with sqlite3.connect(tmp_path / 'copy.sqlite') as con:
        table, = con.execute("SELECT tablename_db FROM _redvypr_tables_ WHERE tabletype='redvypr_datapacket'").fetchone()
        con.execute(f"UPDATE {table} SET data = replace(data, ': ', ' :  '), t_packet = t_packet + 0.0000004")
    result = checked(measurement(), sources)
    assert result.packets == 61 and result.databases == ['1.sqlite', '2.sqlite', 'copy.sqlite']
    # not a part of the packets, and things which are no databases
    (tmp_path / 'no.sqlite').write_text('no database' * 100)
    others = [DataSourceConfig(name='gone', filepath=str(tmp_path / 'gone.sqlite')),
              DataSourceConfig(name='no', filepath=str(tmp_path / 'no.sqlite')),
              save(tmp_path / 'flat.sqlite', packets, ['redvypr_flat'])]
    result = checked(measurement(), others)
    assert result.packets == 0 and [p.split()[0] for p in result.problems] == ['gone', 'no', 'flat.sqlite']


def test_period_is_read_with_the_index(tmp_path):
    from redvypr.datasource import open_datasource
    reader = open_datasource(save(tmp_path / 'a.sqlite', data()))
    table, = db_replay.packet_tables(reader)
    rows = list(db_replay.read_table(reader, table, T0 + 20, T0 + 60, chunk=7))
    assert len(rows) == 61 and rows[0][0] == T0 + 20 and rows[-1][0] == T0 + 60
    assert list(db_replay.read_table(reader, table, T0 + 2000, None)) == []
    reader.close()


def unit(value, start=None, end=None):
    limits = {k: datetime.datetime.fromtimestamp(T0 + t, UTC).isoformat()
              for k, t in (('valid_from', start), ('valid_until', end)) if t is not None}
    return {'key': 'unit', 'value': value, 'constraints': limits}


def test_export(tmp_path):
    sources = [save(tmp_path / 'a.sqlite', data())]
    metadata = {"temp@d:'ctd'": [unit('K', None, 10), unit('degC', 10, 100), unit('degF', 100)]}
    with md.Recording(measurement(), sources) as recording:
        out = md.export(recording, str(tmp_path / 'exports'), md.FORMATS, metadata=metadata, hostinfo=INFO['hostinfo'])
        again = md.export(recording, str(tmp_path / 'exports'), ['netcdf'], everything=True)
    name = f'{datetime.datetime.fromtimestamp(T0 + 20, UTC):%Y-%m-%d_%H%M%S}_CTD_1_2'
    assert os.path.basename(out.folder) == name and os.path.basename(again.folder) == name + '_2'
    assert sorted(os.listdir(out.folder)) == sorted([name + '.csv', name + '.nc', name + '.xlsx', 'measurement.yaml'])
    assert out.packets == 61 and out.warnings == []
    with open(os.path.join(out.folder, name + '.csv'), newline='', encoding='utf-8') as f:
        rows = list(csv.reader(f))
    assert rows[5][4:] == ['Temperature', 'Latitude'] and rows[4][4:] == ['degC', '']
    assert len(rows) == 6 + 61 and rows[6][4:] == ['2.0', ''] and rows[7][4:] == ['', '54.02']
    with netCDF4.Dataset(os.path.join(out.folder, name + '.nc')) as nc:
        ctd = nc['h/ctd/ctd']
        assert list(ctd.groups) == ['temp'] and ctd['temp/temp'].unit == 'degC' and len(ctd['temp/temp']) == 41
        assert list(nc['h/gps/gps'].groups) == ['lat'] and nc.measurement_name == 'CTD: 1/2'
    with netCDF4.Dataset(os.path.join(again.folder, name + '_2.nc')) as nc:
        assert len(nc.groups) == 1 and sorted(next(iter(nc.groups.values()))['ctd/ctd'].groups) == ['cond', 'note', 'temp']
    with zipfile.ZipFile(os.path.join(out.folder, name + '.xlsx')) as book:
        sheets = re.findall(r'<sheet name="(.*?)"', book.read('xl/workbook.xml').decode())
    assert sheets == ['summary', 'metadata', '01_ctd', '02_gps']
    with open(os.path.join(out.folder, 'measurement.yaml'), encoding='utf-8') as f:
        about = yaml.safe_load(f)
    assert about['measurement']['name'] == 'CTD: 1/2' and about['datastreams'][0]['state'] == 'complete'


def test_nothing_is_left_of_a_failed_export(tmp_path):
    sources = [save(tmp_path / 'a.sqlite', data())]

    def cancel(text, _done, _total):
        if text.startswith('Writing'):
            raise LoadCancelled()
    with md.Recording(measurement(), sources) as recording:
        with pytest.raises(LoadCancelled):
            md.export(recording, str(tmp_path / 'exports'), md.FORMATS, progress=cancel)
        for formats in ([], ['pdf']):
            with pytest.raises(ValueError):
                md.export(recording, str(tmp_path / 'exports'), formats)
    with md.Recording(measurement(streams=None), sources) as recording:
        with pytest.raises(ValueError, match='datastreams'):
            md.export(recording, str(tmp_path / 'exports'), ['netcdf'])
    with md.Recording(measurement(1000, 1010), sources) as recording:
        with pytest.raises(ValueError, match='no data'):
            md.export(recording, str(tmp_path / 'exports'), ['netcdf'], everything=True)
    assert os.listdir(tmp_path / 'exports') == []


def test_candidates(main, tmp_path):
    """Data sources, files of the writers with their counter and date, and the folder of the project."""
    config = main.r.create_project(str(tmp_path / 'p'))
    assert not os.path.exists(tmp_path / 'p' / 'exports')
    writer_files = [tmp_path / 'w' / n for n in ('ctd_000_2026-01-01_000000.db', 'ctd_001_2026-01-01_010000_2.db')]
    (tmp_path / 'w').mkdir()
    for path in writer_files + [tmp_path / 'w' / 'other.db', tmp_path / 'p' / 'data' / 'old.sqlite',
                                tmp_path / 'p' / 'data' / 'notes.txt']:
        path.write_bytes(b'')
    main.r.add_datasource(DataSourceConfig(name='gone', filepath=str(tmp_path / 'gone.sqlite')))
    main.r.add_datasource(DataSourceConfig(name='mine', filepath=str(writer_files[0])))
    main.r.add_device(devicemodulename='redvypr.devices.db.sqlite_writer')
    device = main.r.devices[-1]['device']
    device.custom_config.database.filepath = str(tmp_path / 'w' / 'ctd.db')
    assert [c.name for c in md.candidates(main.r)] == ['gone', 'mine', writer_files[1].name]
    from redvypr import project
    main.r.project = project.ProjectConfig(name='p', folder=str(tmp_path / 'p'), file=config)
    assert [c.name for c in md.candidates(main.r)][-1] == 'old.sqlite'
    main.r.project = None


def test_note_about_a_writer_with_data_in_the_memory(main, monkeypatch):
    main.r.add_device(devicemodulename='redvypr.devices.db.sqlite_writer')
    device = main.r.devices[-1]['device']
    now = measurement().model_copy(update={'tstart': datetime.datetime.now(UTC), 'tend': None})
    assert md.writer_notes(main.r, now) == []
    monkeypatch.setattr(device, 'thread_running', lambda: True)
    assert 'every 120 s' in md.writer_notes(main.r, now)[0] and md.writer_notes(main.r, measurement()) == []
    monkeypatch.undo()


def test_window(main, tmp_path):
    main.r.add_device(devicemodulename='redvypr.devices.measurement.event')
    event_list = main.r.devices[-1]['device'].redvyprdevicewidget.list
    button = event_list.buttons['Data ...']
    event = events.add(main.r, measurement())
    moment = events.add(main.r, measurement(20, 20, name='moment'))
    event_list.refresh()
    event_list.select({moment.id})
    assert not button.isEnabled()
    event_list.select({event.id})
    assert button.isEnabled()
    button.click()
    window, = event_list.findChildren(MeasurementDataWidget)
    assert window.check() and 'no database' in window.summary.text() and not window.export_button.isEnabled()
    main.r.add_datasource(save(tmp_path / 'a.sqlite', data()))
    assert window.check() and '61 packets of ctd, gps' in window.summary.text()
    assert [window.table.item(i, 1).text() for i in range(2)] == ['complete', 'complete']
    window.folder.setText(str(tmp_path / 'exports'))
    window.formats['csv'].setChecked(True)
    assert window.export(), window.message.text()
    assert len(os.listdir(window.exported.folder)) == 3 and window.open_button.isEnabled()
    # without datastreams: only all data, no csv
    events.add(main.r, event.model_copy(update={'datastreams': None}))
    assert window.check() and window.content.currentData() and not window.formats['csv'].isEnabled()
    assert window.chosen_formats() == ['netcdf'] and window.export(), window.message.text()
    window.close()
