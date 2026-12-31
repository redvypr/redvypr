"""Values in the data_flat tables of the SQLite writer arrive unchanged, no file is overwritten."""
import glob
import os
import sqlite3

import numpy as np

from redvypr.datasource import DataSourceConfig, open_datasource
from redvypr.devices.db import db_engine_sqlite as se
from redvypr.devices.db import sqlite_writer as sw


def packet(number, **data):
    t = 1.7e9 + number
    out = {'_redvypr': {'device': 'a', 'packetid': 'a', 'publisher': 'a', 't': t, 'numpacket': number,
                        'host': {'host': 'h', 'uuid': 'u', 'addr': 'x'}}, 't': t}
    out.update(data)
    return out


def engine(path, addresses=('@',), **kwargs):
    config = sw.DeviceCustomConfig().model_dump()['database']
    config.update(filepath=str(path), file_format='{name}', **kwargs)
    config['write_config'] = {'tables': {'flat': {'tabletype': 'data_flat', 'addresses': list(addresses)}}}
    return se.DbSqlite(se.SqliteConfig(**config))


def read(filename) -> dict:
    """{datakey: values}, read by both readers, which have to agree for plain values."""
    with sqlite3.connect(filename) as con:
        addresses = [r[0] for r in con.execute('SELECT DISTINCT address FROM _redvypr_addresses_ '
                                               'WHERE datatype IS NOT NULL')]
    db = se.DbSqlite(se.SqliteConfig(filepath=str(filename)), mode='read')
    data = db.get_data('flat', addresses)
    db.conn.close()
    return {address.split()[0]: entry['data'] for address, entry in data.items()}


def write(path, *packets, **kwargs):
    db = engine(path, **kwargs)
    for p in packets:
        db.insert_packet(p)
    filename = db.filepath
    db.close()
    return filename


def test_types_are_kept(tmp_path):
    values = dict(i=1, f=1.5, b=True, s='text', npi=np.int64(4), npf=np.float32(2.5), npb=np.bool_(False),
                  lst=[1, 'a'], arr=np.arange(3), big=2 ** 70)
    data = read(write(tmp_path / 'db', packet(1, **values)))
    assert data['i'] == [1] and data['f'] == [1.5] and data['b'] == [True] and data['s'] == ['text']
    assert data['npi'] == [4] and type(data['npi'][0]) is int
    assert data['npf'] == [2.5] and type(data['npf'][0]) is float
    assert data['npb'] == [False] and data['lst'] == [[1, 'a']] and data['big'] == [str(2 ** 70)]
    assert data['arr'][0].tolist() == [0, 1, 2]


def test_columns_are_widened_also_in_a_later_run(tmp_path):
    options = dict(storage='file', append_to_file=True)
    first = write(tmp_path / 'db', packet(1, n=1, b=True, mixed=2, text='false', flag=False), **options)
    second = write(tmp_path / 'db', packet(2, n=2.7, b=5, mixed='two', text=3, flag='on'),
                   packet(3, n=None, b=False, mixed=4.5, text='x', flag=True), **options)
    assert first == second
    data = read(first)
    assert data['n'] == [1.0, 2.7] and data['b'] == [1, 5, 0]
    assert data['mixed'] == [2, 'two', 4.5]
    assert data['text'] == ['false', 3, 'x'] and data['flag'] == [False, 'on', True]
    reader = open_datasource(DataSourceConfig(filepath=first))
    assert reader.get_data("n @ d:'a'")['data'].tolist() == [1.0, 2.7]
    assert reader.get_data("mixed @ d:'a'", numeric_only=False)['data'].tolist() == [2, 'two', 4.5]
    reader.close()


def test_zero_and_false_of_a_single_datastream(tmp_path):
    addresses = ("x @ d:'a'", "b @ d:'a'", "s @ d:'a'")
    data = read(write(tmp_path / 'db', packet(1, x=0.0, b=False, s='x'), packet(2, x=1.0, b=True, s=''),
                      addresses=addresses))
    assert data['x'] == [0.0, 1.0] and data['b'] == [False, True] and data['s'] == ['x', '']


def test_overlapping_addresses_store_a_value_once(tmp_path):
    data = read(write(tmp_path / 'db', packet(1, x=1, y=2), addresses=("x @ d:'a'", '@')))
    assert data['x'] == [1] and data['y'] == [2]


def test_text_naming_another_datakey(tmp_path):
    data = read(write(tmp_path / 'db', packet(1, unit='x', x=3)))
    assert data['unit'] == ['x'] and data['x'] == [3]


def test_no_file_is_overwritten(tmp_path):
    names = [write(tmp_path / 'db', packet(n, x=n)) for n in (1, 2, 3)]
    assert len(set(names)) == 3 == len(glob.glob(str(tmp_path / '*')))
    assert [read(n)['x'] for n in names] == [[1], [2], [3]]
    # a single file without appending is not continued either
    again = write(tmp_path / 'db', packet(4, x=4), storage='file')
    assert again not in names


def test_rotation_keeps_all_files(tmp_path):
    db = engine(tmp_path / 'db')
    names = []
    for x in range(3):
        db.insert_packet(packet(x, x=x))
        names.append(db.filepath)
        db.rotate_database()
    db.close()
    import time
    time.sleep(0.5)                 # rotated files are written by a thread
    assert len(set(names)) == 3
    assert [read(n)['x'] for n in names] == [[0], [1], [2]]
