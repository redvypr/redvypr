"""Start with a configuration: libraries are loaded with progress, folder of the config dialogs."""
import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PyQt6 import QtWidgets

import redvypr
import redvypr.items as ritems
from redvypr.redvypr_main_widget import RedvyprSaveFileDialog, redvyprMainWidget


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def library(tmp_path):
    path = str(tmp_path / 'library')
    os.makedirs(path)
    r = redvypr.Redvypr(hostname='write', nogui=True)
    r.add_item(ritems.get_item_type('item')(itemtype='item', id='a'))
    r.save_metadata_library(path)
    return path


def test_libraries_of_the_configuration(app, tmp_path):
    path = library(tmp_path)
    seen = []
    r = redvypr.Redvypr(config=redvypr.RedvyprConfig(metadata_libraries=[path]), hostname='start', nogui=True,
                        library_progress=lambda text, done=0, total=0: seen.append((text, done, total)))
    assert r.metadata_libraries == [path] and seen and seen[-1][0].startswith('Library 1/1')
    assert r.library_unsaved() == []
    # an item deleted after the start counts as a change
    assert r.remove_item('item/a')
    assert r.library_unsaved() == [ritems.item_address('item', 'a')]


def test_folder_of_the_config_dialogs(app, tmp_path):
    window = redvyprMainWidget(width=800, height=600, hostname='folder')
    assert window.redvypr_widget.config_folder == os.getcwd()
    window = redvyprMainWidget(width=800, height=600, hostname='folder2', config_folder=str(tmp_path))
    assert window.redvypr_widget.config_folder == str(tmp_path)
    dialog = RedvyprSaveFileDialog(default_file='c.yaml', folder=str(tmp_path))
    assert os.path.normcase(os.path.abspath(dialog.selectedFiles())) == os.path.normcase(str(tmp_path / 'c.yaml'))
