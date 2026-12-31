"""The CSV writer: values arrive unchanged in their columns, nothing is overwritten."""
import csv
import glob
import gzip
import os
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import numpy as np
import pytest
from PyQt6 import QtWidgets

from redvypr.devices.fileio.csv_writer import csv_writer as cw
from redvypr.redvypr_address import RedvyprAddress
from redvypr.redvypr_main_widget import redvyprMainWidget


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def packet(t=1.7e9, device='a', **data):
    out = {'_redvypr': {'device': device, 'packetid': device, 'publisher': device, 't': t, 'numpacket': 1,
                        'host': {'host': 'h', 'uuid': 'u', 'addr': 'x'}}, 't': t}
    out.update(data)
    return out


def writer(folder, *keys, metadata=None, streams=None, **kwargs):
    streams = streams or [cw.csv_datastream_config(address=f"{k} @ d:'a'") for k in keys]
    config = cw.DeviceCustomConfig(datafolder=str(folder), datastreams=streams, **kwargs).model_dump()
    config['metadata_snapshot'] = metadata
    return cw.CsvWriter(config)


def read(filename, separator=','):
    opener = gzip.open if filename.endswith('.gz') else open
    with opener(filename, 'rt', encoding='utf-8', newline='') as f:
        rows = list(csv.reader(f, delimiter=separator))
    header = {row[0]: row[4:] for row in rows[1:6]}
    return header, [row[4:] for row in rows[6:]]


def test_values_stay_in_their_columns(tmp_path):
    w = writer(tmp_path, 's', 'x', 'b', 'unit', 'lst', "d['m']", 'n', metadata={"x@d:'a'": [{'key': 'unit', 'value': 'K', 'constraints': {}}]})
    w.add_datapacket(packet(s='a,"b"\nc', x=0.0, b=False, unit='s', lst=[1, 2], d={'m': 3}, n=np.int64(4)))
    w.add_datapacket(packet(x=np.float32(0.5)))
    w.add_datapacket(packet(device='other', x=1))       # not selected
    w.close()
    header, rows = read(w.filename)
    assert rows == [['a,"b"\nc', '0.0', 'False', 's', '[1, 2]', '3', '4'], ['', '0.5', '', '', '', '', '']]
    assert header['Unit'][1] == 'K' and header['Address found'][0].startswith('s @')
    assert w.packets_written == 2 and w.errors == {}


def test_formats(tmp_path):
    strf = cw.csv_datastream_strformat(float_type='{:.2f}', int_type='{:s}', str_type='"{:s}"')
    streams = [cw.csv_datastream_config(address=f"{k} @ d:'a'", strformat=strf) for k in ('f', 'i', 's')]
    w = writer(tmp_path, streams=streams, separator=';')
    w.add_datapacket(packet(f=np.float64(1.5), i=3, s='text'))
    w.close()
    assert read(w.filename, ';')[1] == [['1.50', '3', 'text']]
    assert len(w.errors) == 1           # the format of the integer does not fit


def test_time_steps_are_rows(tmp_path):
    w = writer(tmp_path, 'x')
    w.add_datapacket(packet(t=[1.7e9, 1.7e9 + 1], x=[1, 2]))
    w.close()
    assert read(w.filename)[1] == [['1'], ['2']] and w.packets_written == 1


@pytest.mark.parametrize('options', [{}, {'filecountformat': '', 'filedateformat': ''}, {'filegzipformat': 'gz'}])
def test_no_file_is_overwritten(tmp_path, options):
    names = []
    for value in (1, 2, 3):
        w = writer(tmp_path, 'x', filedateformat=options.get('filedateformat', ''),
                   **{k: v for k, v in options.items() if k != 'filedateformat'})
        w.add_datapacket(packet(x=value))
        w.close()
        names.append(w.filename)
    assert len(set(names)) == 3 == len(glob.glob(str(tmp_path / '*')))
    assert [read(n)[1] for n in names] == [[['1']], [['2']], [['3']]]


def test_new_file_after_size(tmp_path):
    w = writer(tmp_path, 'x', size_newfile=1, dt_waitbeforewrite=0)
    names = []
    for value in (1, 2):
        w.add_datapacket(packet(x=value))
        names.append(w.filename)
        assert w.check_rotation_and_flush()
    assert w.check_rotation_and_flush() is None        # no empty files one after another
    w.close()
    assert [read(n)[1] for n in names] == [[['1']], [['2']]]


def test_missing_folder_and_bad_separator(tmp_path):
    with pytest.raises(FileNotFoundError):
        writer(tmp_path / 'nothing', 'x')
    with pytest.raises(ValueError):
        writer(tmp_path, 'x', separator='ab')


def run(app, seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


def test_device_and_widget(app, tmp_path):
    main = redvyprMainWidget(width=900, height=700, hostname='csv')
    redvypr = main.redvypr_widget.redvypr
    redvypr.add_device(devicemodulename='redvypr.devices.test.test_device')
    source = redvypr.devices[-1]['device']
    source.thread_start()
    redvypr.add_device(devicemodulename=cw.__name__,
                       custom_config=cw.DeviceCustomConfig(datafolder=str(tmp_path), dt_waitbeforewrite=0))
    device = redvypr.devices[-1]['device']
    widget = device.redvyprdevicewidget
    widget.datastreams_chosen({'datastreams_address': [
        RedvyprAddress(f"sine_rand @ d:'{source.name}'")]})
    assert widget.table.rowCount() == 1
    widget.table.item(0, 1).setText('V')
    assert device.custom_config.datastreams[0].unit == 'V'
    device.thread_start()
    run(app, 4)
    device.thread_stop()
    source.thread_stop()
    run(app, 1)
    files = glob.glob(str(tmp_path / '*.csv'))
    header, rows = read(files[0])
    assert header['Unit'] == ['V'] and rows and all(row[0] for row in rows)
    assert widget.filetable.rowCount() == 1
    widget.remove_selected()
    widget.table.selectRow(0)
    widget.remove_selected()
    assert device.custom_config.datastreams == []
