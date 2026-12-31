"""The form for the metadata of the setup."""
import datetime
import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PyQt6 import QtWidgets

import redvypr
from redvypr.widgets import redvypr_setup_widget as sw

UTC = datetime.timezone.utc


@pytest.fixture
def r():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    yield redvypr.Redvypr(hostname='ship', nogui=True)
    assert app is not None


def merged(r, address, **kw):
    return r.get_metadata(address, mode='merge', **kw)


CTD = "temp@d:'ctd' and h:'ship'"


def test_form(r):
    w = sw.SetupWidget(r)
    assert not w.btn_apply.isEnabled() and w.address == "@h:'ship'"
    w.edits['cruise'].setText('EMB300')
    w.edits['location'].setText('Gotland')
    w.edits['setup_description'].setPlainText('two\nlines')
    assert w.btn_apply.isEnabled()
    assert w.apply() == ['cruise', 'location', 'setup_description'] and not w.btn_apply.isEnabled()
    found = merged(r, CTD)
    assert (found['cruise'], found['location'], found['setup_description']) == ('EMB300', 'Gotland', 'two\nlines')
    assert 'cruise' not in merged(r, "temp@d:'ctd' and h:'other'")
    # an own location of a device wins
    r.add_metadata("@d:'ctd' and h:'ship'", {'location': 'Winch'})
    assert merged(r, CTD)['location'] == 'Winch' and merged(r, "x@d:'adcp' and h:'ship'")['location'] == 'Gotland'
    # all data
    w.scope.setCurrentIndex(1)
    assert w.edits['cruise'].text() == ''
    w.edits['user'].setText('PH')
    w.apply()
    assert merged(r, "temp@d:'ctd' and h:'other'")['user'] == 'PH'


def test_change_and_end_keep_the_history(r):
    address = sw.setup_address(r)
    t0 = datetime.datetime(2026, 5, 1, tzinfo=UTC)
    assert sw.write_setup(r, address, {'location': 'Kiel', 'cruise': 'A'}, t0) == ['location', 'cruise']
    assert sw.write_setup(r, address, {'location': 'Kiel', 'cruise': 'A'}) == []
    sw.write_setup(r, address, {'location': 'Gotland'}, t0 + datetime.timedelta(days=2))
    sw.write_setup(r, address, {'cruise': ''}, t0 + datetime.timedelta(days=3))
    now = merged(r, CTD)
    assert now['location'] == 'Gotland' and 'cruise' not in now
    before = merged(r, CTD, at_time=t0 + datetime.timedelta(days=1))
    assert (before['location'], before['cruise']) == ('Kiel', 'A')
    with pytest.raises(ValueError):
        sw.write_setup(r, address, {'location': ''}, t0)
    # again after the end
    sw.write_setup(r, address, {'cruise': 'B'})
    assert merged(r, CTD)['cruise'] == 'B'


def test_edits_are_not_lost(r):
    w = sw.SetupWidget(r)
    w.edits['cruise'].setText('EMB')
    r.add_metadata(w.address, {'location': 'X'})
    w.refresh()
    assert w.edits['cruise'].text() == 'EMB'
    w.btn_reset.click()
    assert w.edits['cruise'].text() == '' and w.edits['location'].text() == 'X'


def test_restart(r, tmp_path):
    sw.write_setup(r, sw.setup_address(r), {'cruise': 'EMB300'})
    fname = str(tmp_path / 'c.yaml')
    r.save_config(fname)
    r2 = redvypr.Redvypr(hostname='ship', nogui=True)
    r2.apply_config(fname)
    assert merged(r2, CTD)['cruise'] == 'EMB300'
    assert sw.SetupWidget(r2).edits['cruise'].text() == 'EMB300'
