"""Warning before metadata are lost which are in no configuration and no library."""
import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
import yaml
from PyQt6 import QtWidgets

import redvypr
from redvypr import items, redvypr_main_widget as main

BUTTON = QtWidgets.QMessageBox.StandardButton


@pytest.fixture
def r():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    yield redvypr.Redvypr(hostname='ship', nogui=True)
    assert app is not None


def test_unsaved(r, tmp_path):
    assert r.metadata_unsaved() == [] == r.metadata_lost_without()
    r.add_metadata("@d:'ctd'", {'location': 'Winch'})
    r.add_items([items.Item(itemtype='logger', id='L1')])
    assert len(r.metadata_unsaved()) == 2                       # no library: the item is only in the configuration
    fname = str(tmp_path / 'c.yaml')
    r.save_config(fname, add_metadata=False)
    assert len(r.metadata_unsaved()) == 2 and "@d:'ctd'" not in (yaml.safe_load(open(fname))['metadata'] or {})
    r.save_config(fname)
    assert r.metadata_unsaved() == [] and len(r.metadata_lost_without()) == 2
    r.add_metadata("@d:'ctd'", {'location': 'Deck'})
    assert r.metadata_unsaved() == ["@d:'ctd'"]
    r.save_config(fname)
    r.rem_metadata("@d:'ctd'", metadata_keys=[])
    assert r.metadata_unsaved() == ["@d:'ctd'"]                 # removed, but still in the file
    # loaded: nothing to save, changes made before stay changes
    r2 = redvypr.Redvypr(hostname='ship', nogui=True)
    r2.add_metadata("@d:'adcp'", {'location': 'Hull'})
    r2.apply_config(fname)
    assert r2.metadata_unsaved() == ["@d:'adcp'"]


def test_libraries_and_devices(r, tmp_path):
    r.create_metadata_library(str(tmp_path / 'lib.yaml'))
    r.add_items([items.Item(itemtype='logger', id='L1')])
    assert r.library_unsaved() and r.metadata_unsaved() == []   # asked for the libraries
    r.save_metadata_libraries()
    assert r.metadata_unsaved() == [] == r.metadata_lost_without()
    # sent by a device: the address names the run
    r.add_metadata(f"temp@d:'ctd' and u:'{r.hostinfo['uuid']}'", {'unit': 'degC'})
    assert r.metadata_unsaved() == []


def test_item_moves_from_the_configuration_into_a_library(r, tmp_path):
    r.add_items([items.Item(itemtype='logger', id='L1')])
    r.save_config(str(tmp_path / 'c.yaml'))
    r.create_metadata_library(str(tmp_path / 'lib.yaml'))
    r.save_metadata_libraries()
    assert r.library_unsaved() == [] == r.metadata_unsaved()


def test_questions(r, tmp_path, monkeypatch):
    answers, asked, saved = [], [], []
    monkeypatch.setattr(QtWidgets.QMessageBox, 'question', lambda *a, **k: asked.append(a[2]) or answers.pop(0))

    class Widget(QtWidgets.QWidget):
        redvypr = r
        config_folder = str(tmp_path)
        save_project = main.redvyprWidget.save_project      # without a project: save_config()

        def save_config(self):
            return saved.append(1) or answers.pop(0)

    class Window(QtWidgets.QWidget):
        redvypr_widget = Widget()

    window, widget = Window(), Window.redvypr_widget
    assert main.redvyprMainWidget.confirm_unsaved_metadata(window) and not asked
    assert main.redvyprWidget.ask_save_metadata(widget) is False and not asked
    r.add_metadata("@d:'ctd'", {'location': 'Winch'})
    for given, result in (([BUTTON.Cancel], False), ([BUTTON.Discard], True), ([BUTTON.Save, True], True),
                          ([BUTTON.Save, False], False)):       # False: the file dialog was cancelled
        answers[:] = given
        assert main.redvyprMainWidget.confirm_unsaved_metadata(window) is result
    assert len(saved) == 2 and "@d:'ctd'" in asked[0]
    for given, result in ((BUTTON.Yes, True), (BUTTON.No, False), (BUTTON.Cancel, None)):
        answers[:] = [given]
        assert main.redvyprWidget.ask_save_metadata(widget) is result

    # the whole way: "Save metadata" off, answered with Yes and with Cancel
    class Dialog:
        def __init__(self, *a, **k): pass
        def exec(self): return True
        def selectedFiles(self): return str(tmp_path / 'c.yaml')
        def get_custom_option(self): return {'autostart': False, 'loglevel': 'INFO', 'save_metadata': False}
    monkeypatch.setattr(main, 'RedvyprSaveFileDialog', Dialog)
    answers[:] = [BUTTON.Cancel]
    widget.ask_save_metadata = lambda: main.redvyprWidget.ask_save_metadata(widget)
    assert main.redvyprWidget.save_config(widget) is False and not (tmp_path / 'c.yaml').exists()
    answers[:] = [BUTTON.Yes]
    assert main.redvyprWidget.save_config(widget) is True
    assert "@d:'ctd'" in yaml.safe_load(open(tmp_path / 'c.yaml'))['metadata'] and r.metadata_unsaved() == []
