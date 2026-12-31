"""Reading and writing stations as CSV."""
import os
import types

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PyQt6 import QtWidgets

import redvypr
from redvypr import metadata_sources, stations
from redvypr.devices.plot import map_plot, map_stations


def read(text, **kw):
    table = stations.read_csv(text)
    return stations.from_table(table, stations.default_columns(table), **kw)


def positions(found):
    return [(s.name, round(s.station.lat, 4), round(s.station.lon, 4)) for s in found]


EXPECTED = [('TF1', 54.5083, 12.25), ('TF2', 57.32, -20.05)]


@pytest.mark.parametrize('text', [
    'station,latitude,longitude\nTF1,54.5083,12.25\nTF2,57.32,-20.05\n',
    'Station;Breite;Länge\r\nTF1;54,5083;12,25\r\nTF2;57,32;-20,05\r\n',
    'TF1;54,5083;12,25\nTF2;57,32;-20,05',                      # no header, decimal comma
    'TF1,54.5083,12.25\nTF2,57.32,-20.05',
    'Name\tLat [deg]\tLon [deg]\nTF1\t54.5083\t12.25\nTF2\t57.32\t-20.05\n',
    '# a comment\n\nname lat lon\nTF1   54.5083  12.25\nTF2   57.32    -20.05\n',
    'Name;Position\nTF1;54 30.498 N 12 15 E\nTF2;57 19.2 N 20 03 W\n',
    'Name;Pos\nTF1;"54°30.498\'N, 12°15\'E"\nTF2;57.32, -20.05\n',
    'LON,LAT,ID\n12.25,54.5083,TF1\n20 03.0 W,57 19.2 N,TF2\n'])
def test_formats(text):
    assert positions(read(text)) == EXPECTED


def test_without_names():
    assert positions(read('54.5 12\n55 13')) == [('1', 54.5, 12), ('2', 55, 13)]
    assert positions(read('nr;lat;lon\n7;54;12\n8;55;13')) == [('7', 54, 12), ('8', 55, 13)]


def test_long_name():
    station = read('station;name;lat;lon\nTF1;Gotland deep;57.3;20')[0].station
    assert (station.id, station.name) == ('TF1', 'Gotland deep')


def test_fields_and_errors():
    text = ('Station,Lat,Lon,Water depth (m),Type,Cruise,Order,Remarks,Salinity,Owner\n'
            'A,54,12,-45.5 m,CTD,,3,"a, b",7.5,IOW\n'
            'B,95,12,,,,,,,\n'
            'A,55,13,,,,,,,\n'
            'C,55,,,,,,,,\n'
            "D'x,55,13,,,,,,,\n"
            'E,55,13,deep,,,,,,\n'
            ',55,14,10,,T2,,,,\n')
    found = read(text, defaults={'group': 'T1', 'station_type': 'mooring'}, prefix='X_')
    a = found[0].station
    assert (a.id, a.depth, a.station_type, a.group, a.sequence, a.comment) == ('X_A', 45.5, 'CTD', 'T1', 3, 'a, b')
    assert a.salinity == '7.5' and a.owner == 'IOW'
    assert [f.line for f in found] == [2, 3, 4, 5, 6, 7, 8]
    assert [bool(f.error) for f in found] == [False, True, True, True, True, True, False]
    assert 'line 2' in found[2].error and 'deep' in found[5].error
    last = found[-1].station
    assert (last.id, last.group, last.station_type) == ('X_7', 'T2', 'mooring')
    with pytest.raises(ValueError):
        stations.read_csv('# nothing\n\n')


def test_encodings(tmp_path):
    for encoding in ('utf-8', 'utf-8-sig', 'cp1252', 'utf-16'):
        path = tmp_path / f'{encoding}.csv'
        path.write_bytes('Name;Breite;Länge\nKüste;54;12\n'.encode(encoding))
        assert positions(read(stations.read_text(path))) == [('Küste', 54, 12)]


def test_export_is_read_again():
    old = [stations.new_station('A;1', 54.123456789, -12.5, depth=20.5, station_type='CTD', group='T, 1', sequence=2,
                                name='long', comment='x "y"', note='z'),
           stations.new_station('B', -1, 179)]
    found = [f.station for f in read(stations.to_csv(old))]
    assert [stations.compare(a, b)[0] for a, b in zip(old, found)] == ['same', 'same']


def test_compare():
    old = stations.new_station('A', 54, 12, depth=20, comment='keep')
    state, station = stations.compare(old, stations.new_station('A', 55, 12, depth=20))
    assert state == 'changed' and (station.lat, station.comment) == (55, 'keep')
    assert stations.compare(old, stations.new_station('A', 54, 12))[0] == 'same'
    assert stations.compare(None, old)[0] == 'new'


def test_import_into_the_map(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    r = redvypr.Redvypr(hostname='csv', nogui=True)
    plot = map_plot.MapPlotWidget(redvypr_device=types.SimpleNamespace(redvypr=r))
    tool = plot.stations
    path = tmp_path / 'cruise.csv'
    path.write_text('station;lat;lon;depth\nTF1;54,5;12;20\nTF2;55;13;30\nTF3;155;13;30\n', encoding='utf-8')
    dialog = map_stations.ImportDialog(tool, str(path))
    assert dialog.library == str(tmp_path / 'cruise.yaml') and dialog.delimiter.currentData() == ';'
    assert '2 new' in dialog.summary.text() and '1 lines' in dialog.summary.text() and dialog.ok.isEnabled()
    assert dialog.preview.rowCount() == 3 and dialog.preview.item(2, 0).text() == 'error'
    dialog.columns['lat'].setCurrentIndex(0)
    assert not dialog.ok.isEnabled()
    dialog.columns['lat'].setCurrentIndex(2)
    assert tool.import_stations(dialog.stations(), dialog.library) == 2
    library = tool.active_library()
    assert [tool.library_of(s) for s in tool.stations] == [library] * 2 and tool.save_library(library)
    # again with a change
    path.write_text('station;lat;lon\nTF1;54,5;12\nTF2;55,1;13\nTF4;56;13\n', encoding='utf-8')
    dialog = map_stations.ImportDialog(tool, str(path))
    assert dialog.library == library and [state for state, *_ in dialog.result] == ['same', 'changed', 'new']
    assert 'moved by 11.1 km' in dialog.preview.item(1, 8).text()
    dialog.change.setChecked(False)
    assert [s.id for s in dialog.stations()] == ['TF4'] and 'left out' in dialog.summary.text()
    dialog.change.setChecked(True)
    assert tool.import_stations(dialog.stations(), dialog.library) == 2
    assert tool.get('TF2').lat == 55.1 and tool.get('TF2').depth == 30
    tool.save_library(library)
    assert len(metadata_sources.read_library_storage(library)) == 3
    dialog.header.setChecked(False)
    assert dialog.result[0][0] == 'error'
    # export
    tool.export_csv(['TF1', 'TF4'], str(tmp_path / 'out.csv'))
    assert positions(read(stations.read_text(tmp_path / 'out.csv'))) == [('TF1', 54.5, 12), ('TF4', 56, 13)]
    plot.unsubscribe()
    plot.close()
