"""
The latest values of chosen datastreams: a position and any others (e.g. a temperature). The device 'event' shows
them and saves them with an event.
"""
import datetime
import logging
import math
import re
import time
import typing

import numpy as np
import pydantic

from redvypr.redvypr_address import RedvyprAddress

logger = logging.getLogger('redvypr.live_values')
logger.setLevel(logging.INFO)

POSITION = 'Position'


def find_positions(datastreams) -> list:
    """
    Pairs of latitude and longitude in a list of datastreams: list of (name, latitude address,
    longitude address).
    """
    streams = {}
    for stream in datastreams:
        address = RedvyprAddress(stream)
        if address.datakey:
            streams[(str(address.datakey), address.device, address.packetid, address.host)] = address
    found = {}
    for (key, *source), address in streams.items():
        match = re.search(r'(?<![a-zA-Z])lat(itude)?(?![a-zA-Z])', key, re.IGNORECASE)
        if match is None:
            continue
        lat = match.group(0)
        lon = 'lon' + ('gitude' if match.group(1) else '')
        lon = lon.upper() if lat.isupper() else lon.capitalize() if lat[0].isupper() else lon
        other = streams.get((key[:match.start()] + lon + key[match.end():], *source))
        if other is not None:
            texts = [a.to_address_string('k,d,i') for a in (address, other)]
            found[tuple(texts)] = f'{address.device} ({address.packetid})' if address.packetid != address.device \
                else str(address.device)
    return [(name, *texts) for texts, name in found.items()]


def same_stream(a, b) -> bool:
    """Two addresses of the same datastream, a part which only one of them has does not matter."""
    a, b = RedvyprAddress(a), RedvyprAddress(b)
    return bool(a.datakey) and a.datakey == b.datakey and all(
        x is None or y is None or x == y for x, y in ((getattr(a, k), getattr(b, k)) for k in ('device', 'packetid', 'host')))


class LiveStream(pydantic.BaseModel):
    name: str = pydantic.Field(default='', description='Name of the value')
    address: RedvyprAddress = pydantic.Field(default=RedvyprAddress(''), description='Datastream')


class LiveConfig(pydantic.BaseModel):
    lat_addr: RedvyprAddress = pydantic.Field(default=RedvyprAddress(''), description='Latitude [degrees, north is positive]')
    lon_addr: RedvyprAddress = pydantic.Field(default=RedvyprAddress(''), description='Longitude [degrees, east is positive]')
    streams: typing.List[LiveStream] = pydantic.Field(default_factory=list, description='Further datastreams')

    @property
    def has_position(self) -> bool:
        return bool(self.lat_addr.datakey and self.lon_addr.datakey)

    def addresses(self) -> list:
        position = [self.lat_addr, self.lon_addr] if self.has_position else []
        return position + [s.address for s in self.streams]

    def named(self) -> dict:
        """{name: address} of all datastreams."""
        position = {'Latitude': str(self.lat_addr), 'Longitude': str(self.lon_addr)} if self.has_position else {}
        return {**position, **{s.name: str(s.address) for s in self.streams}}

    def add(self, address, name=None) -> typing.Optional[LiveStream]:
        """Adds a datastream with a name of its own. None if it has no datakey or is there already."""
        address = RedvyprAddress(address)
        if not address.datakey or any(str(s.address) == str(address) for s in self.streams):
            return None
        stream = LiveStream(name=self.free_name(name or str(address.datakey)), address=address)
        self.streams.append(stream)
        return stream

    def free_name(self, name, but=None) -> str:
        """The name, with a number if another stream has it."""
        used = {POSITION.lower(), 'latitude', 'longitude'} | {s.name.lower() for s in self.streams if s is not but}
        number, free = 2, name
        while free.lower() in used:
            free, number = f'{name} {number}', number + 1
        return free


def latest(value):
    """A value of a packet as a number or text: of a list the last one which is not nan. None: there is none."""
    if isinstance(value, np.ndarray):
        value = value.tolist()
    if isinstance(value, (list, tuple)):
        return next((v for v in map(latest, reversed(value)) if v is not None), None)
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, datetime.datetime):
        return value.isoformat()
    return value if isinstance(value, (bool, int, float, str)) else None


def format_value(value, unit='') -> str:
    text = f'{value:.6g}' if isinstance(value, float) else str(value)
    return f'{text} {unit}' if unit else text


def value_entry(value, t, address, now, unit='') -> dict:
    """A value as it is saved with an event. t: time of its reception [unix]."""
    out = {'value': value, 't': datetime.datetime.fromtimestamp(t, datetime.timezone.utc).isoformat(),
           'age': round(max(now - t, 0.0), 1), 'address': address}
    return {**out, 'unit': unit} if unit else out


def position_entry(position, t, lat_addr, lon_addr, now) -> dict:
    return value_entry(list(position), t, [str(lat_addr), str(lon_addr)], now)


class LiveValues:
    """The latest value of each datastream of a LiveConfig, with the time redvypr has received it."""

    def __init__(self, config: LiveConfig, redvypr=None):
        self.config, self.redvypr = config, redvypr
        self._values = {}           # address -> (value, time)
        self._units = {}

    def add_data(self, data):
        """Takes the values out of a packet."""
        for address in self.config.addresses():
            try:
                value = latest(address(data)) if address.matches(data) else None
            except Exception:       # the packet does not have it
                continue
            if value is not None:
                t = data.get('_redvypr', {}).get('t')
                self._values[str(address)] = value, time.time() if t is None else float(t)

    def value(self, address) -> tuple:
        """(value, time [unix]), (None, None) without one."""
        return self._values.get(str(address), (None, None))

    def position(self) -> tuple:
        """((lat, lon), time), (None, None) without a valid one."""
        if not self.config.has_position:
            return None, None
        (lat, t_lat), (lon, t_lon) = self.value(self.config.lat_addr), self.value(self.config.lon_addr)
        try:
            lat, lon = float(lat), float(lon)
        except (TypeError, ValueError):
            return None, None
        return ((lat, lon), min(t_lat, t_lon)) if abs(lat) <= 90 and abs(lon) <= 360 else (None, None)

    def unit(self, address) -> str:
        """The unit in the metadata, which can arrive later than the data."""
        key = str(address)
        if not self._units.get(key) and self.redvypr is not None:
            try:
                self._units[key] = str(self.redvypr.get_metadata(address, mode='merge').get('unit') or '')
            except Exception:
                logger.debug('no unit', exc_info=True)
        return self._units.get(key, '')

    def snapshot(self, now: typing.Optional[float] = None) -> dict:
        """{name: {value, unit, t, age, address}} of everything that has a value, t and age [s] of its reception."""
        now = time.time() if now is None else now
        out = {}
        position, t = self.position()
        if position is not None:
            out[POSITION] = position_entry(position, t, self.config.lat_addr, self.config.lon_addr, now)
        for stream in self.config.streams:
            value, t = self.value(stream.address)
            if value is not None:
                out[stream.name] = value_entry(value, t, str(stream.address), now, self.unit(stream.address))
        return out
