import pytest

from redvypr import geodesy


def test_distance():
    distance, course = geodesy.distance_course(0, 0, 0, 1)
    assert distance == pytest.approx(111319.49, abs=.1) and course == pytest.approx(90)
    distance, course = geodesy.distance_course(54, 179.5, 54, -179.5)      # across the dateline
    assert distance == pytest.approx(65600, abs=100) and course == pytest.approx(89.6, abs=.1)
    lat, lon = geodesy.geodesic(50, -5, 45, -70)
    parts = [geodesy.distance_course(*a, *b)[0] for a, b in zip(zip(lat, lon), zip(lat[1:], lon[1:]))]
    assert sum(parts) == pytest.approx(geodesy.distance_course(50, -5, 45, -70)[0]) and max(parts) <= 20001
    assert [len(v) for v in geodesy.geodesic(1, 1, 1, 1)] == [2, 2]


def test_text():
    assert geodesy.format_distance(1852) == '1.85 km (1.00 nmi)' and geodesy.format_distance(500) == '500 m (0.27 nmi)'
    assert geodesy.format_course(359.7) == '000°' and geodesy.format_course(7) == '007°'
    assert [geodesy.format_duration(s) for s in (90, 3599, 7500, 200000)] == ['2 min', '1 h 00 min', '2 h 05 min', '2 d 8 h']
    assert geodesy.format_position(54.5, -12.25, 'decimal') == '54.50000, -12.25000'
    assert geodesy.format_position(54.508333, -12.25) == "54°30.500'N 12°15.000'W"
    assert geodesy.format_position(-54.9999999, 190, 'seconds') == '55°00\'00.0"S 170°00\'00.0"W'


@pytest.mark.parametrize('text, value', [
    ('54.5083', 54.5083), ('54,5083', 54.5083), (' -54.5 ', -54.5), ('54 30.5 N', 54.508333), ("54°30.5'S", -54.508333),
    ('N54 30 30', 54.508333), ('54° 30\' 30" n', 54.508333), ('54 30,5', 54.508333), ('-54 30', -54.5), (54.5, 54.5),
    ('0°30\'S', -.5), ('54:30:30', 54.508333)])
def test_parse(text, value):
    assert geodesy.parse_angle(text) == pytest.approx(value, abs=1e-6)


def test_parse_longitude():
    assert geodesy.parse_angle('12 30 E', 'lon') == geodesy.parse_angle('12 30 O', 'lon') == 12.5
    assert geodesy.parse_angle('170W', 'lon') == -170


@pytest.mark.parametrize('text', ['', 'a', '95', '54 30 E', '54 70', '54.5 30', '-54 N', '1 2 3 4', '54-30', 'nan',
                                  '54 N 12', '54 30 N E', float('nan'), None, '54/30', '1.2.3', 'N 54 S'])
def test_parse_wrong(text):
    with pytest.raises(ValueError):
        geodesy.parse_angle(text)


def test_all_formats_are_read_again():
    for style in geodesy.POSITION_FORMATS:
        for value in (54.123456, -0.0123, 89.99999, 0):
            text = geodesy.format_angle(value, 'NS', style)
            assert geodesy.parse_angle(text) == pytest.approx(value, abs=2e-5)
