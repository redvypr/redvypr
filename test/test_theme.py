"""Color theme of the gui: configuration (entry gui), command line and menu."""
import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
import yaml
from PyQt6 import QtWidgets

import redvypr
from redvypr.redvypr_main_widget import redvyprMainWidget


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def saved(instance, path):
    instance.save_config(fname=str(path))
    with open(path) as f:
        return yaml.safe_load(f)


def test_menu_configuration_and_command_line(app, tmp_path):
    window = redvyprMainWidget(width=800, height=600, hostname='theme_test', theme='light')
    instance = window.redvypr_widget.redvypr
    assert instance.theme == 'light'
    assert saved(instance, tmp_path / 'a.yaml')['gui'] is None      # the command line is not saved
    # menu: replaces the command line and is saved
    dark = next(a for a in window.theme_actions.actions() if a.data() == 'dark')
    dark.trigger()
    assert instance.theme == 'dark' and dark.isChecked()
    assert saved(instance, tmp_path / 'b.yaml')['gui'] == {'theme': 'dark'}
    # a loaded configuration without gui keeps the theme, one with gui changes it
    instance.set_theme('light')
    instance.apply_config(str(tmp_path / 'a.yaml'), use_devices=False)
    assert instance.theme == 'light'
    instance.apply_config(str(tmp_path / 'b.yaml'), use_devices=False)
    assert instance.theme == 'dark'
    instance.set_theme('system')
    assert saved(instance, tmp_path / 'c.yaml')['gui'] is None


def test_theme_of_the_configuration_at_start(app):
    window = redvyprMainWidget(width=800, height=600, hostname='theme_test2', config=redvypr.RedvyprConfig(gui={'theme': 'dark'}))
    assert window.redvypr_widget.redvypr.theme == 'dark'
    window.redvypr_widget.redvypr.set_theme('system')


def test_unknown_theme():
    with pytest.raises(ValueError):
        redvypr.RedvyprConfig(gui={'theme': 'blue'})
