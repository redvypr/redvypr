"""The XLSX writer: all data arrives in the file, nothing is overwritten."""
import os
import re
import time
import zipfile
from xml.etree import ElementTree

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import numpy as np
import pytest
from PyQt6 import QtWidgets

from redvypr.devices.fileio.xlsx_writer import xlsx_writer as xw
from redvypr.redvypr_main_widget import redvyprMainWidget

INFO = {'thread_uuid': 't', 'hostinfo': {'uuid': 'u', 'host': 'h'}}
NS = {'x': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def packet(t=1.7e9, device='a', **data):
    out = {'_redvypr': {'device': device, 'packetid': device, 'publisher': device, 't': t, 'numpacket': 1,
                        'host': {'host': 'h', 'uuid': 'u', 'addr': 'x'}}, 't': t}
    out.update(data)
    return out


def writer(folder, metadata=None, **kwargs):
    config = xw.DeviceCustomConfig(datafolder=str(folder), **kwargs).model_dump()
    config['metadata_snapshot'] = metadata
    return xw.XlsxWriter(INFO, config)


def sheets(filename) -> dict:
    """{name: rows as lists} of an xlsx file (no reader library needed)."""
    with zipfile.ZipFile(filename) as z:
        strings = []
        if 'xl/sharedStrings.xml' in z.namelist():
            for item in ElementTree.fromstring(z.read('xl/sharedStrings.xml')).findall('x:si', NS):
                strings.append(''.join(t.text or '' for t in item.iter('{%s}t' % NS['x'])))
        names = [s.get('name') for s in
                 ElementTree.fromstring(z.read('xl/workbook.xml')).find('x:sheets', NS)]
        out = {}
        for number, name in enumerate(names, 1):
            cells = {}
            root = ElementTree.fromstring(z.read(f'xl/worksheets/sheet{number}.xml'))
            for c in root.iter('{%s}c' % NS['x']):
                letters, row = re.match(r'([A-Z]+)(\d+)', c.get('r')).groups()
                column = 0
                for letter in letters:
                    column = column * 26 + ord(letter) - ord('A') + 1
                value = c.find('x:v', NS)
                if value is None:
                    continue
                kind = c.get('t')
                value = strings[int(value.text)] if kind == 's' else (
                    bool(int(value.text)) if kind == 'b' else float(value.text))
                cells[(int(row) - 1, column - 1)] = value
            n_rows = max((r for r, _ in cells), default=-1) + 1
            n_columns = max((c for _, c in cells), default=-1) + 1
            out[name] = [[cells.get((r, c)) for c in range(n_columns)] for r in range(n_rows)]
    return out


def data_of(filename, sheet='01_a') -> dict:
    """{datakey: values} of a sheet."""
    rows = sheets(filename)[sheet]
    return {key: [row[i] for row in rows[xw.row_firstdata:]]
            for i, key in enumerate(rows[xw.row_datakey]) if i >= 2}


def test_values_and_types(tmp_path):
    w = writer(tmp_path)
    w.add_datapacket(packet(i=1, x=2.5, s='=1+1', b=True, n=np.int64(5), f=np.float32(0.5),
                            v=float('nan'), nothing=None, big=2 ** 60))
    w.add_datapacket(packet(i=2, x=float('inf'), s='a,b', b=False, n=np.int64(6), f=np.float32(1.5),
                            v=3.0, nothing=None, big=1))
    w.add_datapacket(packet(device='other/1', y=1))
    w.close()
    assert w.errors == {}
    data = data_of(w.filename)
    assert data['i'] == [1, 2] and data['x'] == [2.5, 'inf'] and data['s'] == ['=1+1', 'a,b']
    assert data['b'] == [True, False] and data['n'] == [5, 6] and data['f'] == [0.5, 1.5]
    assert data['v'] == ['nan', 3.0] and data['nothing'] == [None, None]
    assert data['big'] == [str(2 ** 60), 1] and data['t'] == [1.7e9, 1.7e9]
    assert data_of(w.filename, '02_other_1')['y'] == [1]
    rows = sheets(w.filename)['01_a']
    assert rows[xw.row_host][2] == 'h' and rows[xw.row_uuid][2] == 'u' and rows[xw.row_device][2] == 'a'
    assert rows[xw.row_firstdata][1] > 45000            # an Excel date


def test_several_time_steps_and_nested_values(tmp_path):
    w = writer(tmp_path)
    w.add_datapacket(packet(t=[1.7e9, 1.7e9 + 1], c=[1, 2], k=7, d={'m': 3}))
    w.close()
    data = data_of(w.filename)
    assert data['t'] == [1.7e9, 1.7e9 + 1] and data['c'] == [1, 2] and data['k'] == [7, 7]
    assert [v for key, v in data.items() if 'm' in key] == [[3, 3]]


def test_text_that_is_the_name_of_a_datakey(tmp_path):
    w = writer(tmp_path)
    w.add_datapacket(packet(unit='x', x=3, d={'name': 'x', 'x': 4}))
    w.close()
    data = data_of(w.filename)
    assert data['unit'] == ['x'] and data['x'] == [3]
    assert [v for key, v in data.items() if 'name' in key] == [['x']]


def test_units_and_metadata(tmp_path):
    w = writer(tmp_path, metadata={"x@d:'a'": [{'key': 'unit', 'value': 'K', 'constraints': {}}]})
    w.add_datapacket(packet(x=1, y=2))
    w.set_metadata(dict(w.metadata, **{"y@d:'a'": [{'key': 'unit', 'value': 'm', 'constraints': {}}]}))
    w.close()
    rows = sheets(w.filename)['01_a']
    units = dict(zip(rows[xw.row_datakey], rows[xw.row_dataunit]))
    assert units['x'] == 'K' and units['y'] == 'm' and units['t'] == 'unix time'
    metadata = sheets(w.filename)['metadata']
    assert metadata[xw.row_datakey][1:] == ['x', 'y'] and metadata[xw.row_firstdata] == ['unit', 'K', 'm']


def test_new_files_and_no_overwriting(tmp_path):
    w = writer(tmp_path, filecountformat='', filedateformat='', rows_newfile=3)
    for i in range(3):
        w.add_datapacket(packet(x=i))
    first = w.filename
    assert w.check_rotation_and_flush() is not None
    w.add_datapacket(packet(x=3))
    w.close()
    assert first != w.filename
    assert data_of(first)['x'] == [0, 1, 2] and data_of(w.filename)['x'] == [3]
    again = writer(tmp_path, filecountformat='', filedateformat='')
    again.close()
    assert again.filename not in (first, w.filename)


def test_saved_while_running(tmp_path):
    w = writer(tmp_path, dt_sync=1)
    w.add_datapacket(packet(x=1))
    time.sleep(1.1)
    assert w.check_rotation_and_flush() is None
    assert data_of(w.filename)['x'] == [1]
    w.close()
    assert not list(tmp_path.glob('*.tmp'))


def test_missing_folder(tmp_path):
    with pytest.raises(FileNotFoundError):
        writer(tmp_path / 'not_there')


def wait(app, condition, timeout=30):
    end = time.time() + timeout
    while not condition() and time.time() < end:
        app.processEvents()
        time.sleep(0.05)
    return condition()


def test_device(app, tmp_path):
    window = redvyprMainWidget(width=900, height=700, hostname='xlsx')
    r = window.redvypr_widget.redvypr
    r.add_device(devicemodulename='redvypr.devices.test.test_device')
    source = r.devices[-1]['device']
    source.thread_start()
    assert wait(app, lambda: r._copy_metadata() != {})         # published before the writer starts
    r.add_device(devicemodulename='redvypr.devices.fileio.xlsx_writer.xlsx_writer')
    device = r.devices[-1]['device']
    widget = device.redvyprdevicewidget
    widget.folder_edit.setText(str(tmp_path))
    widget.widgets_to_config()
    device.subscribe_address("@d:'" + source.name + "'")
    widget.startbutton.click()
    assert wait(app, lambda: widget.filetable.rowCount() == 1 and
                int(widget.filetable.item(0, 2).text()) > 5), widget.error_label.text()
    widget.startbutton.click()
    assert wait(app, lambda: widget.filetable.item(0, 4).text() != ''), widget.error_label.text()
    source.thread_stop()
    filenames = list(tmp_path.glob('*.xlsx'))
    assert len(filenames) == 1
    content = sheets(filenames[0])
    units = [u for name, rows in content.items() if name[:2].isdigit() for u in rows[xw.row_dataunit]]
    assert 'g/kg' in units
