"""Changes of items not saved into a library yet (Redvypr.library_unsaved())."""
import datetime

from PyQt6 import QtWidgets

import redvypr
from redvypr import items
from redvypr import metadata_sources as ms
from redvypr.redvypr_main_widget import redvyprMainWidget
from redvypr.widgets import redvypr_items_widget as iw

T0 = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)


def library(tmp_path):
    lib = tmp_path / 'library'
    s = {}
    items.add_item(s, items.Item(itemtype='item', id='A', owner='lab'), valid_from=T0)
    ms.save_metadata_library(str(lib), s)
    return str(lib)


def test_unsaved_changes(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    lib = library(tmp_path)
    r = redvypr.Redvypr(hostname='unsaved')
    r.add_item(items.Item(itemtype='item', id='before'))
    assert r.library_unsaved() == []                      # no library: nothing to save into
    r.load_metadata_library(lib)
    assert len(r.library_unsaved()) == 1                  # the item made before is in no file
    r.save_metadata_libraries()
    assert r.library_unsaved() == []
    # generic metadata is not part of a library
    r.add_metadata('temp@d:x', {'unit': 'degC'})
    assert r.library_unsaved() == []
    r.add_item(items.Item(itemtype='item', id='new'))
    r.add_item(r.get_item('item/A'), fields={'owner': 'lab'})        # same value: no change
    assert len(r.library_unsaved()) == 1
    a = r.get_item('item/A')
    a.owner = 'field'
    r.add_item(a)
    assert len(r.library_unsaved()) == 2
    button = QtWidgets.QPushButton('Save libraries')
    iw.show_unsaved(button, r)
    assert button.text() == 'Save libraries (2)'
    r.save_metadata_libraries()
    iw.show_unsaved(button, r)
    assert r.library_unsaved() == [] and button.text() == 'Save libraries'
    # loading again keeps it clean; a removed item is a change
    r.reload_metadata_library(lib)
    assert r.library_unsaved() == []
    r.remove_item('item/new')
    assert len(r.library_unsaved()) == 1
    r.save_metadata_libraries()
    assert r.library_unsaved() == []
    assert app is not None


def test_close_asks(tmp_path, monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    r = redvypr.Redvypr(hostname='closeask')
    r.load_metadata_library(library(tmp_path))

    class Window(QtWidgets.QWidget):
        redvypr_widget = type('W', (), {'redvypr': r})()

    box = QtWidgets.QMessageBox
    asked = []

    def answer(value):
        monkeypatch.setattr(box, 'question', lambda *a, **k: asked.append(1) or value)
        return redvyprMainWidget.confirm_unsaved_libraries(Window())

    assert answer(box.StandardButton.Cancel) and not asked      # nothing unsaved: not asked
    r.add_item(items.Item(itemtype='item', id='new'))
    assert not answer(box.StandardButton.Cancel)
    assert answer(box.StandardButton.Discard) and r.library_unsaved()
    assert answer(box.StandardButton.Save) and not r.library_unsaved() and len(asked) == 3
    assert app is not None


def test_save_with_progress(tmp_path, monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    r = redvypr.Redvypr(hostname='savestatus')
    r.load_metadata_library(library(tmp_path))
    r.add_item(items.Item(itemtype='item', id='new'))
    button = QtWidgets.QPushButton('Save libraries')
    steps = []
    r.save_metadata_libraries(progress=lambda *a: steps.append(a))
    assert steps[0][0] == 'Collecting the entries' and steps[-1] == ('Writing library', 1, 2)
    assert list(r.last_save.values()) == [{'written': 1, 'removed': 0}]
    r.remove_item('item/new')
    saved, message = iw.save_with_progress(None, r, button)
    assert saved and '0 files written, 1 removed; library/ (1)' in message
    assert button.text() == iw.SAVED_TEXT
    r.add_item(items.Item(itemtype='item', id='other'))         # a change ends "Saved"
    iw.show_unsaved(button, r)
    assert button.text() == 'Save libraries (1)'
    # an error: message box
    shown = []
    monkeypatch.setattr(QtWidgets.QMessageBox, 'critical', lambda *a: shown.append(a[2]))
    monkeypatch.setattr(r, 'save_metadata_libraries', lambda progress=None: 1 / 0)
    assert iw.save_with_progress(None, r, button)[0] is None and 'not saved' in shown[0]
    assert app is not None

