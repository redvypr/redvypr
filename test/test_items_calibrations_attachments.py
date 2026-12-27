"""Items window: calibrations and attachments of an item (step 2 of the sensor manager merge)."""

import datetime
import math
import os

import pytest
import yaml
from PyQt6 import QtGui, QtWidgets

import redvypr
from redvypr import items
from redvypr import item_attachments as ia
from redvypr import metadata_sources as ms
from redvypr.devices.norlog import norlog_items  # noqa: F401
from redvypr.devices.sensors.calibration import item_calibration as ic
from redvypr.devices.sensors.calibration import sensor_and_calibration_definitions as sd
from redvypr.devices.sensors.calibration.calibration_models import CalibrationNTC
from redvypr.widgets import redvypr_items_widget as iw

UTC = datetime.timezone.utc
T0 = '2026-11-01T00:00:00+00:00'


def ntc_cal(sn, date, beta=3950.0, sensor_model='NA'):
    return CalibrationNTC(sn=sn, date=date, sensor_model=sensor_model,
                          coeff=[1 / beta, 1 / 298.15 - math.log(10000.0) / beta])


def write_calibrations(path, cals):
    with open(path, 'w', encoding='utf-8') as f:
        yaml.safe_dump_all([c.model_dump(mode='json') for c in cals], f)


@pytest.fixture
def window(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    inv = str(tmp_path / 'inventory_norlog.yaml')
    s = {}
    items.add_item(s, items.Item(itemtype='ntc_sensor', id='0042'), valid_from=T0)
    items.add_item(s, sd.HfSensor(sn='0042', name='hf'), valid_from=T0)
    ms.save_metadata_library(inv, s)
    r = redvypr.Redvypr(hostname='calatt')
    r.load_metadata_library(inv)
    w = iw.RedvyprItemsWidget(redvypr_instance=r)
    yield r, w, tmp_path, inv
    w.close()
    assert app is not None


def select(w, ref):
    w.current_ref = ref
    w.set_item(w.redvypr.get_item(ref))


def test_import_calibrations_by_serial_number_and_type(window):
    r, w, tmp, inv = window
    f = str(tmp / 'cal.yaml')
    old = ntc_cal('0042', datetime.datetime(2026, 1, 1, tzinfo=UTC), beta=3000.0)
    new = ntc_cal('0042', datetime.datetime(2026, 10, 1, tzinfo=UTC))
    other = ntc_cal('0099', datetime.datetime(2026, 10, 1, tzinfo=UTC))      # no item yet: created (ntc)
    write_calibrations(f, [old, new, other])
    select(w, 'ntc_sensor/0042')
    report = w.import_calibration(f)
    assert [ref for _c, ref, _n in report] == ['ntc_sensor/0042', 'ntc_sensor/0042', 'ntc_sensor/0099']
    assert [n for _c, _r, n in report] == [False, False, True]
    assert r.get_item('ntc_sensor/0099') is not None
    assert w.calibrations.rowCount() == 2
    assert [w.calibrations.item(i, 1).text() for i in range(2)] == ['', 'yes']      # the newer one is valid
    # the heat flux sensor with the same serial number does not get the NTC calibrations
    select(w, 'hf_sensor/0042')
    assert w.calibrations.rowCount() == 0
    # saved: new calibrations go into calibrations.yaml next to the inventory
    saved = r.save_metadata_libraries()
    cal_file = os.path.join(os.path.dirname(inv), 'calibrations.yaml')
    assert saved[cal_file] == 3 and 'calibrations:' not in open(inv, encoding='utf-8').read()
    lib = ms.load_metadata_library(cal_file)
    assert sorted(c.sn for c in ic.calibrations_from_metadata(lib)) == ['0042', '0042', '0099']
    # remove one
    select(w, 'ntc_sensor/0042')
    uuid0 = w.calibrations.item(0, 0).data(0x0100)
    assert w.remove_calibration(uuid0, confirm=lambda t: True)
    assert w.calibrations.rowCount() == 1


def test_calibration_without_serial_number_takes_the_selected_item(window):
    r, w, tmp, _inv = window
    cal = ntc_cal('NA', datetime.datetime(2026, 5, 1, tzinfo=UTC))
    report = ic.import_calibrations(r, [cal], item=r.get_item('ntc_sensor/0042'))
    assert report[0][1] == 'ntc_sensor/0042' and cal.sn == '0042' and cal.sensor_model == 'ntc_sensor'


def test_attachments(window):
    r, w, tmp, inv = window
    photo = tmp / 'photo.jpg'
    photo.write_bytes(b'\xff\xd8 not really a jpeg')
    select(w, 'hf_sensor/0042')
    att = w.add_attachment(str(photo), description='mounted')
    assert att is not None and w.attachments.rowCount() == 1
    base = r.item_attachments_folder()
    assert base == os.path.join(os.path.dirname(inv), 'attachments')
    path = os.path.join(base, 'hf_sensor', '0042', att.attachment_uuid, 'photo.jpg')
    assert os.path.exists(path)
    got = ia.attachments_of(r.get_item('hf_sensor/0042'))
    assert [(a.file_name, a.description) for a in got] == [('photo.jpg', 'mounted')]
    # the form does not show the list, saving the form keeps it
    assert 'attachments' not in w.form_fields
    w.form_fields['name'][0].setText('hf renamed')
    w.save_item()
    assert len(ia.attachments_of(r.get_item('hf_sensor/0042'))) == 1
    assert r.get_item('hf_sensor/0042').name == 'hf renamed'
    # saved into the library and back
    r.save_metadata_libraries()
    lib = ms.load_metadata_library(inv)
    assert ia.attachments_of(items.get_item(lib, 'hf_sensor/0042'))[0].sha256 == att.sha256
    # remove: entry and file
    assert w.remove_attachment(att.attachment_uuid, confirm=lambda t: True)
    assert not os.path.exists(path) and w.attachments.rowCount() == 0


def write_image(path, width, height, fmt):
    image = QtGui.QImage(width, height, QtGui.QImage.Format.Format_RGB32)
    image.fill(QtGui.QColor('darkgreen'))
    assert image.save(str(path), fmt)


def test_shrink_photos(window):
    r, w, tmp, _inv = window
    write_image(tmp / 'big.jpg', 4000, 3000, 'JPEG')
    write_image(tmp / 'small.jpg', 800, 600, 'JPEG')
    write_image(tmp / 'big.png', 4000, 3000, 'PNG')
    source = (tmp / 'big.jpg').read_bytes()
    select(w, 'hf_sensor/0042')
    base = r.item_attachments_folder()
    w.chk_shrink.setChecked(True)
    stored = {}
    for name in ('big.jpg', 'small.jpg', 'big.png'):
        att = w.add_attachment(str(tmp / name))
        path = ia.attachment_path(base, r.get_item('hf_sensor/0042'), att)
        assert att.sha256 == ia.sha256_of(path) and att.file_size_bytes == os.path.getsize(path)
        stored[name] = QtGui.QImage(path).size()
    assert (stored['big.jpg'].width(), stored['big.jpg'].height()) == (2000, 1500)
    assert (stored['small.jpg'].width(), stored['big.png'].width()) == (800, 4000)
    assert (tmp / 'big.jpg').read_bytes() == source
    # without the option the file is copied as it is
    w.chk_shrink.setChecked(False)
    assert w.add_attachment(str(tmp / 'big.jpg')).sha256 == ia.sha256_of(tmp / 'big.jpg')


def test_add_several_files_at_once(window, monkeypatch):
    r, w, tmp, _inv = window
    paths = []
    for name in ('a.pdf', 'b.pdf', 'c.pdf'):
        (tmp / name).write_bytes(name.encode())
        paths.append(str(tmp / name))
    monkeypatch.setattr(QtWidgets.QFileDialog, 'getOpenFileNames', lambda *a, **k: (paths, ''))
    monkeypatch.setattr(QtWidgets.QInputDialog, 'getText', lambda *a, **k: ('report', True))
    select(w, 'hf_sensor/0042')
    w.add_attachment()
    got = ia.attachments_of(r.get_item('hf_sensor/0042'))
    assert [(a.file_name, a.description) for a in got] == [(n, 'report') for n in ('a.pdf', 'b.pdf', 'c.pdf')]
    assert w.attachments.rowCount() == 3


def test_heatflow_calibration_creates_its_sensor(window):
    r, _w, _tmp, _inv = window
    cal = sd.HfCalibration(calibration_date='2026-03-01T10:00:00', date_produced='2025-12-01T00:00:00',
                                        manufacturer_sn='HF-0815', series='classic 50x50', calibration_HF_SI=12.3,
                                        calibration_data=[])
    assert cal.sensor_model == 'hf_sensor' and cal.calibration_uuid.startswith('CALHFC_')
    (_c, ref, created), = ic.import_calibrations(r, [cal])
    assert ref == 'hf_sensor/HF-0815' and created
    hf = r.get_item(ref)
    assert isinstance(hf, sd.HfSensor) and hf.series == 'classic 50x50'
    assert [ic.calibration_summary(c) for c in ic.calibrations_of_item(r._copy_metadata(), hf)] == \
        ['calibration_HF_SI = 12.3']


@pytest.mark.parametrize('where', ['beside', 'inside'])
@pytest.mark.parametrize('chosen', ['inventory', 'library'])
def test_load_inventory_or_library_folder(tmp_path, where, chosen):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    inv = tmp_path / 'inv'
    lib = inv / 'library'
    lib.mkdir(parents=True)
    (lib / ms.LIBRARY_MARKER).write_text('format: 1\n')
    s = {}
    items.add_item(s, items.Item(itemtype='ntc_sensor', id='0042'), valid_from=T0)
    ms.save_metadata_library(str(lib), s)
    folder = (inv if where == 'beside' else lib) / 'attachments'
    folder.mkdir()
    # a YAML file attached to an item is not metadata, also not inside the library
    other = {}
    items.add_item(other, items.Item(itemtype='ntc_sensor', id='9999'), valid_from=T0)
    ms.save_metadata_library(str(folder / 'attached.yaml'), other)
    r = redvypr.Redvypr(hostname='invfolder')
    w = iw.RedvyprItemsWidget(redvypr_instance=r)
    assert w.load_library(path=str(inv if chosen == 'inventory' else lib), folder=True) == 1
    assert r.metadata_libraries == [str(lib)]
    assert r.item_attachments_folder() == str(folder)
    assert r.get_item('ntc_sensor/9999') is None
    r.save_metadata_libraries()
    assert (folder / 'attached.yaml').exists()
    w.close()
    assert app is not None


@pytest.mark.parametrize('chosen', ['devices', 'devices/meta', 'devices/meta/library'])
@pytest.mark.parametrize('inside', ['', 'attachments'])
def test_attachments_found_by_inventory_id(tmp_path, chosen, inside):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    lib = tmp_path / 'devices' / 'meta' / 'library'
    lib.mkdir(parents=True)
    marker = 'format: 1\ninventory: ce-test\n'
    (lib / ms.LIBRARY_MARKER).write_text(marker)
    s = {}
    items.add_item(s, items.Item(itemtype='ntc_sensor', id='0042'), valid_from=T0)
    ms.save_metadata_library(str(lib), s)
    other = tmp_path / 'devices' / 'other_files'
    files = tmp_path / 'devices' / 'any_name' / inside      # the repository or its folder attachments
    for folder, inventory in ((other, 'something-else'), (files, 'ce-test')):
        folder.mkdir(parents=True)
        (folder / ms.ATTACHMENTS_MARKER).write_text(f'format: 1\ninventory: {inventory}\n')
    r = redvypr.Redvypr(hostname='invid')
    w = iw.RedvyprItemsWidget(redvypr_instance=r)
    assert w.load_library(path=str(tmp_path / chosen), folder=True) == 1
    assert r.metadata_libraries == [str(lib)]
    assert r.item_attachments_folder() == str(files) and r.item_attachments_problem() is None
    r.save_metadata_libraries()
    assert (lib / ms.LIBRARY_MARKER).read_text() == marker      # saving keeps the id
    # the files are not there: nothing is attached anywhere else
    (files / ms.ATTACHMENTS_MARKER).unlink()
    (tmp_path / 'a.pdf').write_bytes(b'a')
    select(w, 'ntc_sensor/0042')
    assert 'ce-test' in r.item_attachments_problem()
    assert w.add_attachment(str(tmp_path / 'a.pdf')) is None
    assert not (lib.parent / 'attachments').exists()
    w.close()
    assert app is not None


def test_original_with_thumbnail_and_preview(window):
    r, w, tmp, _inv = window
    write_image(tmp / 'photo.jpg', 4000, 3000, 'JPEG')
    (tmp / 'report.pdf').write_bytes(b'%PDF-1.4 no image')
    select(w, 'hf_sensor/0042')
    base = r.item_attachments_folder()
    assert not w.chk_shrink.isChecked()                     # default: the original is kept
    att = w.add_attachment(str(tmp / 'photo.jpg'))
    item = r.get_item('hf_sensor/0042')
    assert att.sha256 == ia.sha256_of(tmp / 'photo.jpg')
    thumb = QtGui.QImage(ia.thumbnail_path(base, item, att))
    assert (thumb.width(), thumb.height()) == (400, 300)
    assert not w.attachments.item(0, 0).icon().isNull()
    w.attachments.selectRow(0)
    assert not w.att_preview.pixmap().isNull()
    pdf = w.add_attachment(str(tmp / 'report.pdf'))
    assert not os.path.exists(ia.thumbnail_path(base, item, pdf))
    w.attachments.selectRow(1)
    assert w.att_preview.text() == 'no preview'
    # without a thumbnail (added before) the preview is made from the file; without the original from the thumbnail
    os.remove(ia.thumbnail_path(base, item, att))
    assert ia.preview_image(base, item, att).width() == 400
    ia.write_thumbnail(ia.attachment_path(base, item, att), ia.thumbnail_path(base, item, att))
    os.remove(ia.attachment_path(base, item, att))
    assert ia.preview_image(base, item, att).width() == 400
    # removing takes the thumbnail along
    assert w.remove_attachment(att.attachment_uuid, confirm=lambda t: True)
    assert not os.path.exists(os.path.dirname(ia.thumbnail_path(base, item, att)))


def test_copy_of_an_item(window):
    r, w, tmp, _inv = window
    write_image(tmp / 'photo.jpg', 800, 600, 'JPEG')
    select(w, 'hf_sensor/0042')
    item = r.get_item('hf_sensor/0042')
    item.sn = 'SN42'
    item.owner = 'lab'
    r.add_item(item)
    att = w.add_attachment(str(tmp / 'photo.jpg'))
    source = r.get_item('hf_sensor/0042')
    base = r.item_attachments_folder()
    # without the files: fields of the single piece are not taken over
    assert w.create_item('hf_sensor', '0043', source=source)
    new = r.get_item('hf_sensor/0043')
    assert new.owner == 'lab' and new.sn == '0043' and not new.attachments   # sensor types: sn = id
    assert not os.path.exists(os.path.join(base, 'hf_sensor', '0043'))
    # with sn, date and files
    assert w.create_item('hf_sensor', '0044', source=source, copy_attachments=True,
                         fields={'sn': 'SN44', 'date_produced': '2026-12-01'})
    new = r.get_item('hf_sensor/0044')
    assert new.sn == 'SN44' and new.date_produced.day == 1
    copied = ia.attachments_of(new)[0]
    assert os.path.isfile(ia.attachment_path(base, new, copied))
    assert os.path.isfile(ia.thumbnail_path(base, new, copied))
    assert ia.sha256_of(ia.attachment_path(base, new, copied)) == att.sha256
    # removing it from the copy leaves the original
    select(w, 'hf_sensor/0044')
    assert w.remove_attachment(att.attachment_uuid, confirm=lambda t: True)
    assert os.path.isfile(ia.attachment_path(base, source, att))
    # a missing file: nothing is created
    os.remove(ia.attachment_path(base, source, att))
    assert not w.create_item('hf_sensor', '0045', source=source, copy_attachments=True)
    assert r.get_item('hf_sensor/0045') is None


def test_copy_dialog(window):
    d = iw.NewItemDialog(itemtype='hf_sensor', copy_of='hf_sensor/0042')
    assert not d.copy_attachments.isChecked()
    d.sn.setText(' SN7 ')
    assert d.copy_options() == {'fields': {'sn': 'SN7'}, 'copy_attachments': False}
    assert iw.NewItemDialog(itemtype='hf_sensor').copy_options() == {}


def test_new_like_this_preset(window):
    from redvypr.widgets.redvypr_items_widget import NewItemDialog
    r, w, _tmp, _inv = window
    select(w, 'hf_sensor/0042')
    item = r.get_item('hf_sensor/0042')
    item.sn = 'SN42'
    r.add_item(item)
    preset = w.copy_preset(r.get_item('hf_sensor/0042'))
    assert preset == {'item_id': '0042_new_1', 'sn': 'SN42_new_1'}
    d = NewItemDialog(itemtype='hf_sensor', copy_of='hf_sensor/0042', **preset)
    assert d.windowTitle() == 'New like hf_sensor/0042'
    assert d.item_id.selectedText() == '_new_1' and d.sn.text() == 'SN42_new_1'
    # the next number if taken, no suffix twice
    assert w.create_item('hf_sensor', '0042_new_1', source=r.get_item('hf_sensor/0042'),
                         fields={'sn': 'SN42_new_1'})
    assert w.copy_preset(r.get_item('hf_sensor/0042_new_1')) == {'item_id': '0042_new_2', 'sn': 'SN42_new_2'}

