"""The netCDF writer: nothing is lost or overwritten."""
import os
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import netCDF4
import numpy as np
import pytest
from PyQt6 import QtWidgets

from redvypr.devices.fileio.netcdf_writer import netcdf_writer as nw
from redvypr.redvypr_main_widget import redvyprMainWidget

INFO = {'thread_uuid': 't', 'hostinfo': {'uuid': 'u', 'host': 'h'}}


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def packet(t=None, **data):
    out = {'_redvypr': {'device': 'a', 'packetid': 'a', 'publisher': 'a', 't': 100.0, 'numpacket': 1,
                        'host': {'host': 'h', 'uuid': 'u', 'addr': 'x'}}}
    if t is not None:
        out['t'] = t
    out.update(data)
    return out


def writer(folder, metadata=None, **kwargs):
    config = nw.DeviceCustomConfig(datafolder=str(folder), **kwargs).model_dump()
    config['metadata_snapshot'] = metadata
    return nw.NetCDFWriter(INFO, config)


def read(filename, path, name=None):
    """(times, values) of a variable of device a."""
    with netCDF4.Dataset(filename) as nc:
        group = nc['h/a/a/' + path]
        return group['time'][:].tolist(), np.asarray(group[name or path.split('/')[-1]][:]).tolist()


def test_values_are_complete(tmp_path):
    w = writer(tmp_path)
    for i in range(25):
        w.add_datapacket(packet(t=float(i), x=i))
    w.add_datapacket(packet(t=25.0, x=2.7))
    w.close()
    times, values = read(w.filename, 'x')
    assert values == list(range(25)) + [2.7] and times == [float(i) for i in range(26)]


def test_kinds_of_values(tmp_path):
    w = writer(tmp_path)
    for i in range(3):
        w.add_datapacket(packet(t=float(i), flag=True, single=[5.0], text='hi', nested={'s': [1, 2], 'n': {'m': i}},
                                none=None if i else 4.0, time=7, raw=b'ab', mixed=[1, 'a'], **{'a/b': 1}))
    w.add_datapacket(packet(y=1))           # no t: the time of the packet header
    w.close()
    assert w.errors == {}
    assert read(w.filename, 'flag')[1] == [1, 1, 1]
    assert read(w.filename, 'single')[1] == [[5.0]] * 3
    assert read(w.filename, 'text')[1] == ['hi'] * 3
    assert read(w.filename, 'nested/s')[1] == [[1, 2]] * 3
    assert read(w.filename, 'nested/n/m')[1] == [0, 1, 2]
    values = read(w.filename, 'none')[1]
    assert values[0] == 4 and np.isnan(values[1:]).all()
    assert read(w.filename, 'time', 'time_data')[1] == [7, 7, 7]
    assert read(w.filename, 'a_b')[1] == [1, 1, 1]
    assert read(w.filename, 'raw')[1] == ['6162'] * 3
    assert read(w.filename, 'mixed')[1] == ['[1, "a"]'] * 3
    assert read(w.filename, 'y') == ([100.0], [1.0])


def test_changing_shapes_and_several_time_steps(tmp_path):
    w = writer(tmp_path)
    for i, v in enumerate(([1, 2, 3], [1, 2], [4, 5, 6])):
        w.add_datapacket(packet(t=float(i), v=v))
    w.add_datapacket(packet(t=[10.0, 11.0], c=[1, 2], m=[[1, 2], [3, 4]]))
    for n in range(1, 10):
        w.add_datapacket(packet(t=float(n), r=list(range(n + 1))))
    w.close()
    assert read(w.filename, 'v') == ([0.0, 2.0], [[1, 2, 3], [4, 5, 6]])
    assert read(w.filename, 'v_2', 'v') == ([1.0], [[1, 2]])
    assert read(w.filename, 'c') == ([10.0, 11.0], [1, 2])
    assert read(w.filename, 'm') == ([10.0, 11.0], [[1, 2], [3, 4]])
    with netCDF4.Dataset(w.filename) as nc:
        groups = [g for g in nc['h/a/a'].groups if g == 'r' or g.startswith('r_')]
    assert len(groups) == nw.MAX_SHAPES + 1         # the further shapes as strings


def test_new_files_and_no_overwriting(tmp_path):
    w = writer(tmp_path, filecountformat='', dt_newfile=1)
    for i in range(5):
        w.add_datapacket(packet(t=float(i), x=i))
    first = w.filename
    time.sleep(1.1)
    assert w.check_rotation_and_flush() is not None
    w.add_datapacket(packet(t=5.0, x=5))
    w.close()
    assert first != w.filename
    assert read(first, 'x')[1] == [0, 1, 2, 3, 4] and read(w.filename, 'x')[1] == [5]
    # a second writer started at once, also with a counter format as '04d'
    names = set()
    for _ in range(2):
        w = writer(tmp_path, filecountformat='04d', filedateformat='')
        w.close()
        names.add(w.filename)
    assert len(names) == 2


def test_buffer_is_written_without_new_packets(tmp_path):
    w = writer(tmp_path, dt_bufsync=0.1)
    w.add_datapacket(packet(t=1.0, x=1))
    time.sleep(0.2)
    w.check_rotation_and_flush()
    assert [s.written for s in w.series[('h', 'a', 'a', 'x')]] == [1]
    w.close()


def test_metadata(tmp_path):
    w = writer(tmp_path, metadata={"x@d:'a'": [{'key': 'unit', 'value': 'K', 'constraints': {}}],
                                   "@d:'a'": [{'key': 'location', 'value': 'lab', 'constraints': {}}]})
    w.add_datapacket(packet(t=1.0, x=1, y=2))
    w.set_metadata(dict(w.metadata, **{"y@d:'a'": [{'key': 'unit', 'value': 'm', 'constraints': {}}]}))
    w.close()
    with netCDF4.Dataset(w.filename) as nc:
        device = nc['h/a/a']
        assert device.location == 'lab' and 'unit' not in device.ncattrs()
        assert device['x']['x'].unit == 'K' and device['y']['y'].unit == 'm'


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
    window = redvyprMainWidget(width=900, height=700, hostname='nc')
    r = window.redvypr_widget.redvypr
    r.add_device(devicemodulename='redvypr.devices.test.test_device')
    source = r.devices[-1]['device']
    source.thread_start()
    assert wait(app, lambda: r._copy_metadata() != {})         # published before the writer starts
    r.add_device(devicemodulename='redvypr.devices.fileio.netcdf_writer.netcdf_writer')
    device = r.devices[-1]['device']
    widget = device.redvyprdevicewidget
    widget.folder_edit.setText(str(tmp_path))
    widget.widgets_to_config()
    device.subscribe_address("@d:'" + source.name + "'")
    widget.startbutton.click()
    assert wait(app, lambda: widget.filetable.rowCount() == 1 and
                int(widget.filetable.item(0, 2).text()) > 5), widget.error_label.text()
    widget.startbutton.click()
    assert wait(app, lambda: widget.filetable.item(0, 4).text() != '')
    source.thread_stop()
    filenames = list(tmp_path.glob('*.nc'))
    assert len(filenames) == 1
    with netCDF4.Dataset(filenames[0]) as nc:
        def units(group):
            out = [v.unit for v in group.variables.values() if 'unit' in v.ncattrs()]
            return out + [u for g in group.groups.values() for u in units(g)]
        assert 'g/kg' in units(nc)
