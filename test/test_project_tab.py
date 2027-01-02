"""The tab "Project": what is not saved yet, and saving it."""
import os
import shutil
import subprocess
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PyQt6 import QtWidgets

import redvypr
from redvypr import items, project
from redvypr.redvypr import merge_configuration
from redvypr.redvypr_main_widget import redvyprMainWidget
from test_project_files import T0, app, make_library, outside      # noqa: F401 (fixtures)

POSITION, WRITER = 'redvypr.devices.test.test_position', 'redvypr.devices.db.sqlite_writer'
BUTTON = QtWidgets.QMessageBox.StandardButton


@pytest.fixture
def main(app, tmp_path, monkeypatch):
    """Main window with a project, a position and a writer."""
    monkeypatch.chdir(tmp_path)
    creator = redvypr.Redvypr(hostname='ship', nogui=True)
    creator.add_device(devicemodulename=POSITION)
    file = creator.create_project(str(tmp_path / 'cruise'), options=project.ProjectOptions(data=['sqlite']))
    window = redvyprMainWidget(width=900, height=700, hostname='ship', config=merge_configuration(file))
    window.show()
    window.redvypr_widget.devicetabs.setCurrentWidget(window.redvypr_widget.project_widget)
    yield window
    window.hide()


def look(main):
    tab = main.redvypr_widget.project_widget
    tab.refresh()
    return {(k if isinstance(k, str) else k[0] + ' ' + os.path.basename(k[1])): (state.text(), button)
            for k, (state, button) in tab.rows.items()}


def tab_name(main):
    tabs = main.redvypr_widget.devicetabs
    return tabs.tabText(tabs.indexOf(main.redvypr_widget.project_widget))


def add_station(r, name):
    r.add_item(items.Item(itemtype='station', id=name), valid_from=T0)


def test_nothing_to_save_after_the_start(main, app):
    for _i in range(20):
        app.processEvents()
        time.sleep(.01)
    rows = look(main)
    assert main.redvypr_widget.redvypr.settings_unsaved() == []
    assert rows['configuration'][0].startswith('saved ') and rows['library project.yaml'][0] == 'saved'
    assert rows['writer sqlite_writer'][0].startswith('not running')
    assert tab_name(main) == 'Project' and not main.redvypr_widget.project_widget.save_all_button.isEnabled()


def test_settings(main):
    r, tab = main.redvypr_widget.redvypr, main.redvypr_widget.project_widget
    device = r.devices[0]['device']
    device.custom_config.speed = 3.0
    assert r.settings_unsaved() == ['test_position']
    assert look(main)['configuration'][0].startswith('changed: test_position') and tab_name(main) == 'Project \u25cf'
    device.custom_config.speed = 10.0
    assert r.settings_unsaved() == []           # as it was
    r.add_device(devicemodulename='redvypr.devices.plot.map_plot')
    r.rem_device(device)
    device = next(d['device'] for d in r.devices if d['device'].name == 'map_plot')
    device.subscribe_address("@d:'x'")
    assert r.settings_unsaved() == ['map_plot (new)', 'test_position (removed)']
    look(main)['configuration'][1].click()
    assert r.settings_unsaved() == [] and tab_name(main) == 'Project'
    assert r.config_saved[0] == os.path.abspath(r.project.file)
    saved = merge_configuration(r.project.file)
    assert [d.devicemodulename.split('.')[-1] for d in saved.devices] == ['sqlite_writer', 'map_plot']
    assert tab.files.tree.topLevelItemCount()


def test_starting_changes_nothing(main, app):
    """The writer subscribes to its data itself when it is started."""
    r = main.redvypr_widget.redvypr
    writer = next(d['device'] for d in r.devices if d['device'].name == 'sqlite_writer')
    before = len(writer.subscribed_addresses)
    for d in r.devices:
        d['device'].thread_start()
    end = time.time() + 20
    while len(writer.subscribed_addresses) == before and time.time() < end:
        app.processEvents()
        time.sleep(.02)
    assert len(writer.subscribed_addresses) > before and r.settings_unsaved() == []
    assert look(main)['writer sqlite_writer'][0].startswith('running')
    writer.custom_config.dt_update_gui = 7
    assert r.settings_unsaved() == ['sqlite_writer']
    for d in r.devices:
        d['device'].thread_stop()
    end = time.time() + 10
    while any(d['device'].thread_running() for d in r.devices) and time.time() < end:
        app.processEvents()
        time.sleep(.02)


def test_libraries_one_by_one_and_all(main, outside):
    r, tab = main.redvypr_widget.redvypr, main.redvypr_widget.project_widget
    r.load_metadata_library(make_library(outside / 'sensors.yaml'))
    assert 'list of the libraries' in look(main)['configuration'][0]
    add_station(r, 'S1')
    r.add_item(items.Item(itemtype='gadget', id='G1', name='changed'), valid_from=T0)
    r.add_item(items.Item(itemtype='gadget', id='G2'), valid_from=T0)
    rows = look(main)
    assert rows['library project.yaml'][0] == '1 change not saved' and rows['library sensors.yaml'][0] == '2 changes not saved'
    rows['library sensors.yaml'][1].click()
    rows = look(main)
    assert rows['library project.yaml'][0] == '1 change not saved' and rows['library sensors.yaml'][0] == 'saved'
    assert 'changed' in (outside / 'sensors.yaml').read_text() and not rows['library sensors.yaml'][1].isEnabled()
    r.add_metadata("@d:'ctd'", {'location': 'Winch'})
    assert 'metadata of 1 address' in look(main)['configuration'][0]
    tab.save_all_button.click()
    assert not r.library_unsaved() and not r.metadata_unsaved() and not r.settings_unsaved()
    assert 'S1' in open(r.metadata_libraries[0]).read() and 'Winch' in open(r.project.file).read()
    assert tab_name(main) == 'Project' and not tab.save_all_button.isEnabled()
    os.remove(outside / 'sensors.yaml')
    r._library_failed(str(outside / 'gone.yaml'))
    assert look(main)['missing gone.yaml'][0] == 'could not be loaded'


def test_an_entry_removed_from_a_library(main):
    r = main.redvypr_widget.redvypr
    add_station(r, 'S1')
    r.save_metadata_libraries()
    address, = [i.address for i in r.list_items('station')]
    r.rem_metadata(address) if hasattr(r, 'rem_metadata') else r.remove_item(address)
    assert r.library_unsaved_of(r.metadata_libraries[0]) == r.library_unsaved() != []
    assert look(main)['library project.yaml'][0] == '1 change not saved'


def test_saving_fails(main, monkeypatch):
    r, widget, told = main.redvypr_widget.redvypr, main.redvypr_widget, []
    monkeypatch.setattr(QtWidgets.QMessageBox, 'warning', lambda *a: told.append(a[2]))
    add_station(r, 'S1')
    r.devices[0]['device'].custom_config.speed = 3.0

    def fail(*_args, **_kwargs):
        raise OSError('disk full')
    monkeypatch.setattr(r, 'save_metadata_libraries', fail)
    assert widget.save_all() is False and 'disk full' in told[0]
    assert r.settings_unsaved() and r.library_unsaved()


@pytest.mark.skipif(shutil.which('git') is None, reason='needs git')
def test_git(main, app, outside):
    r = main.redvypr_widget.redvypr
    library = make_library(outside / 'sensors.yaml')
    for args in (['init', '-q'], ['add', '.'], ['-c', 'user.name=a', '-c', 'user.email=a@b', 'commit', '-q', '-m', 'x']):
        subprocess.run(['git', '-C', str(outside), *args], check=True)
    r.load_metadata_library(library)

    def state(text):
        end = time.time() + 20
        look(main)
        while time.time() < end:
            app.processEvents()
            found = {os.path.basename(k[1]): s.text() for k, (s, _b) in main.redvypr_widget.project_widget.rows.items() if k[0] == 'library'}
            if text in found['sensors.yaml']:
                return True
            time.sleep(.02)
        raise AssertionError(found)
    assert state('saved, committed')
    r.add_item(items.Item(itemtype='gadget', id='G2'), valid_from=T0)
    r.save_metadata_library(library)
    assert state('1 file not committed')


def test_question_when_closing(main, monkeypatch):
    asked, answers = [], []
    monkeypatch.setattr(QtWidgets.QMessageBox, 'question', lambda *a, **k: asked.append(a[2]) or answers.pop(0))
    r = main.redvypr_widget.redvypr
    assert main.confirm_unsaved_metadata() and not asked
    r.devices[0]['device'].custom_config.speed = 3.0
    answers[:] = [BUTTON.Cancel, BUTTON.Discard, BUTTON.Save]
    assert [main.confirm_unsaved_metadata() for _i in range(3)] == [False, True, True]
    assert 'test_position' in asked[0] and 'speed: 3.0' in open(r.project.file).read()
    assert main.confirm_unsaved_metadata() and len(asked) == 3


def test_without_a_project(app, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    window = redvyprMainWidget(width=800, height=600, hostname='ship')
    window.show()
    widget = window.redvypr_widget
    files = widget.open_files()
    assert widget.devicetabs.currentWidget() is widget.project_widget and files is widget.project_widget.files
    assert look(window)['configuration'][0] == 'no changes' and 'No project' in widget.project_widget.title.text()
    assert not widget.project_widget.folder_button.isEnabled()
    widget.redvypr.add_device(devicemodulename=POSITION)
    saved = []
    monkeypatch.setattr(widget, 'save_config', lambda: saved.append(1) or widget.redvypr.save_config(str(tmp_path / 'c.yaml')))
    look(window)['configuration'][1].click()        # asks for a file
    assert saved and look(window)['configuration'][0].startswith('saved ')
    # opening a project in an empty instance: nothing has changed
    window2 = redvyprMainWidget(width=800, height=600, hostname='ship')
    window2.redvypr_widget.open_project(widget.redvypr.create_project(str(tmp_path / 'new')))
    r = window2.redvypr_widget.redvypr
    assert r.project.name == 'new' and r.devices and r.settings_unsaved() == []
    window.hide()
