"""
Distances and courses on the WGS84 ellipsoid, and positions as text.
"""
import re

import numpy as np
import pyproj

GEOD = pyproj.Geod(ellps='WGS84')
NAUTICAL_MILE = 1852.0          # m
KNOT = NAUTICAL_MILE / 3600     # m/s
POSITION_FORMATS = {'decimal': 'Decimal degrees', 'minutes': 'Degrees and minutes',
                    'seconds': 'Degrees, minutes and seconds'}


def distance_course(lat0, lon0, lat1, lon1) -> tuple:
    """Shortest distance [m] and the course at the beginning [degrees from north, 0 to 360]."""
    course, _back, distance = GEOD.inv(lon0, lat0, lon1, lat1)
    return float(distance), float(course) % 360


def geodesic(lat0, lon0, lat1, lon1, step=20000.0, most=500) -> tuple:
    """Latitudes and longitudes of points on the shortest line between two positions, with both ends."""
    distance, _course = distance_course(lat0, lon0, lat1, lon1)
    n = int(np.clip(np.ceil(distance / step), 1, most)) - 1
    between = np.array(GEOD.npts(lon0, lat0, lon1, lat1, n) if n else []).reshape(-1, 2)
    return np.concatenate([[lat0], between[:, 1], [lat1]]), np.concatenate([[lon0], between[:, 0], [lon1]])


def format_distance(distance: float) -> str:
    """Kilometres and nautical miles, metres below 1 km."""
    miles = distance / NAUTICAL_MILE
    if distance < 999.5:
        return f'{distance:.0f} m ({miles:.2f} nmi)'
    decimals = 2 if distance < 1e4 else 1 if distance < 1e6 else 0
    return f'{distance / 1000:.{decimals}f} km ({miles:.{decimals}f} nmi)'


def format_course(course: float) -> str:
    return f'{round(course) % 360:03d}°'


def format_duration(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes < 60:
        return f'{minutes} min'
    if minutes < 48 * 60:
        return f'{minutes // 60} h {minutes % 60:02d} min'
    days, hours = divmod(round(seconds / 3600), 24)
    return f'{days} d {hours} h'


def format_angle(value: float, letters: str, style='minutes') -> str:
    """A latitude (letters 'NS') or longitude ('EW') as text, see POSITION_FORMATS."""
    if style == 'decimal':
        return f'{value:.5f}'
    letter = letters[0] if value >= 0 else letters[1]
    if style == 'minutes':
        degrees, thousandths = divmod(round(abs(value) * 60000), 60000)
        return f'{degrees}°{thousandths / 1000:06.3f}\'{letter}'
    degrees, tenths = divmod(round(abs(value) * 36000), 36000)
    minutes, tenths = divmod(tenths, 600)
    return f'{degrees}°{minutes:02d}\'{tenths / 10:04.1f}"{letter}'


def format_position(lat: float, lon: float, style='minutes') -> str:
    lon = (lon + 180) % 360 - 180
    separator = ', ' if style == 'decimal' else ' '
    return separator.join([format_angle(lat, 'NS', style), format_angle(lon, 'EW', style)])


_NUMBER = re.compile(r'\d+(?:[.,]\d+)?|[.,]\d+')


def parse_angle(text, axis='lat') -> float:
    """
    Reads a latitude (axis 'lat') or longitude ('lon'): 54.5083, 54,5083, 54 30.5 N, 54°30.5'N,
    N 54° 30' 30", -12.25. Raises ValueError.
    """
    limit, letters = (90, 'NS') if axis == 'lat' else (360, 'EWO')      # O: Ost
    if isinstance(text, (int, float)):
        value = float(text)
    else:
        original, text = text, str(text).strip().upper().replace('−', '-')
        found = re.findall(r'[A-Z]+', text)
        inside = found and not (text.startswith(found[0]) or text.endswith(found[0]))
        if len(found) > 1 or inside or (found and found[0] not in letters):
            raise ValueError(f'"{original}" is not a {"latitude" if axis == "lat" else "longitude"}')
        numbers = [float(n.replace(',', '.')) for n in _NUMBER.findall(text)]
        rest = re.sub(r'[A-Z\s°º˚\'"′″’”:+-]', '', _NUMBER.sub(' ', text))
        sign = text.lstrip('NSEWO ')[:1]
        if rest or not 1 <= len(numbers) <= 3 or text.count('-') > (sign == '-'):
            raise ValueError(f'"{original}" is not a position in degrees')
        if any(n >= 60 for n in numbers[1:]) or any(n % 1 for n in numbers[:-1]):
            raise ValueError(f'"{original}" is not a position in degrees and minutes')
        if found and sign == '-':
            raise ValueError(f'"{original}" has a sign and a letter')
        value = sum(n / 60 ** i for i, n in enumerate(numbers))
        if sign == '-' or (found and found[0] in 'SW'):
            value = -value
    if not abs(value) <= limit:         # also nan
        raise ValueError(f'{value:g} is not a {"latitude" if axis == "lat" else "longitude"} in degrees')
    return value
