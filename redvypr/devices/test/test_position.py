"""
Test device that sends the position of a simulated ship, e.g. to try the map without a GPS.
"""
import logging
import random
import time
import typing

import pydantic
import pyproj

from redvypr.metadata import add_metadata2datapacket
from redvypr.redvypr_datadict import check_for_command, create_redvypr_dict

redvypr_devicemodule = True
display_name = 'Test position'  # shown in "Add Device"

logger = logging.getLogger('redvypr.device.test_position')
logger.setLevel(logging.INFO)

GEOD = pyproj.Geod(ellps='WGS84')
KNOT = 1852 / 3600      # m/s
#: From Warnemuende to the sea north of Gotland and back, without crossing land
BALTIC = '54.25, 12.1; 54.75, 12.6; 54.85, 13.6; 54.8, 15.3; 55.4, 16.9; 56.0, 18.8; 57.3, 20.0; 58.5, 19.9; ' \
         '57.3, 20.0; 56.0, 18.8; 55.4, 16.9; 54.8, 15.3; 54.85, 13.6; 54.75, 12.6'


class DeviceBaseConfig(pydantic.BaseModel):
    publishes: bool = True
    subscribes: bool = False
    description: str = 'Sends lat, lon, course and speed of a simulated ship'
    gui_icon: str = 'ph.boat'


class DeviceCustomConfig(pydantic.BaseModel):
    mode: typing.Literal['waypoints', 'circle', 'random'] = pydantic.Field(default='waypoints', description='waypoints: along the waypoints, again and again; circle: around the start position; random: from the start position with a slowly changing course')
    waypoints: str = pydantic.Field(default=BALTIC, description='Waypoints as "lat, lon; lat, lon; ..." in degrees')
    lat: float = pydantic.Field(default=57.3, ge=-90, le=90, description='Start position (circle, random)')
    lon: float = pydantic.Field(default=20.0, ge=-360, le=360, description='Start position (circle, random)')
    radius: float = pydantic.Field(default=20.0, gt=0, description='Radius of the circle [km]')
    speed: float = pydantic.Field(default=10.0, ge=0, description='Speed of the ship [knots]')
    speedup: float = pydantic.Field(default=600.0, gt=0, description='The ship moves this much faster, 1: real time')
    interval: float = pydantic.Field(default=1.0, gt=0, description='Time between two positions [s]')
    noise: float = pydantic.Field(default=0.0, ge=0, description='Standard deviation of the position [m], as of a GPS')


def read_waypoints(text: str) -> list:
    """List of (lat, lon). Raises ValueError."""
    points = []
    for entry in text.split(';'):
        if entry.strip():
            try:
                lat, lon = (float(v) for v in entry.split(','))
            except ValueError:
                raise ValueError(f'Waypoint "{entry.strip()}" is not "lat, lon"') from None
            if not (abs(lat) <= 90 and abs(lon) <= 360):
                raise ValueError(f'Waypoint "{entry.strip()}" is not a position in degrees')
            points.append((lat, lon))
    if len(set(points)) < 2:
        raise ValueError('At least two different waypoints are needed')
    return points


class Ship:
    """The simulated ship."""

    def __init__(self, config: DeviceCustomConfig):
        self.config = config
        self.course = random.uniform(0, 360) if config.mode == 'random' else 0.0
        self.lat, self.lon = config.lat, config.lon
        if config.mode == 'waypoints':
            self.waypoints = read_waypoints(config.waypoints)
            self.lat, self.lon = self.waypoints[0]
            self.next = 1
            self.length = sum(GEOD.inv(a[1], a[0], b[1], b[0])[2]
                              for a, b in zip(self.waypoints, self.waypoints[1:] + self.waypoints[:1]))
        elif config.mode == 'circle':
            self.angle = 0.0            # direction from the centre to the ship
            self.move(0.0)

    def move(self, distance: float):
        """Moves the ship by a distance [m]."""
        config = self.config
        if config.mode == 'waypoints':
            distance %= self.length
            while True:
                lat, lon = self.waypoints[self.next]
                course, _back, left = GEOD.inv(self.lon, self.lat, lon, lat)
                if left > 0.001:
                    self.course = course % 360
                if distance < left:
                    self.lon, self.lat, _back = GEOD.fwd(self.lon, self.lat, course, distance)
                    return
                distance -= left
                self.lat, self.lon = lat, lon
                self.next = (self.next + 1) % len(self.waypoints)
        elif config.mode == 'circle':
            radius = config.radius * 1000
            self.angle = (self.angle + distance / radius * 57.29577951308232) % 360
            self.lon, self.lat, back = GEOD.fwd(config.lon, config.lat, self.angle, radius)
            self.course = (back - 90) % 360             # back: from the ship to the centre
        else:
            self.course = (self.course + random.gauss(0, 5)) % 360
            self.lon, self.lat, back = GEOD.fwd(self.lon, self.lat, self.course, distance)
            self.course = (back + 180) % 360            # the same direction at the new position

    def data(self) -> dict:
        lon, lat = self.lon, self.lat
        if self.config.noise > 0:
            lon, lat, _back = GEOD.fwd(lon, lat, random.uniform(0, 360), abs(random.gauss(0, self.config.noise)))
        return {'lat': float(lat), 'lon': float(lon), 'cog': float(self.course), 'sog': float(self.config.speed)}


def start(device_info, config=None, dataqueue=None, datainqueue=None, statusqueue=None):
    config = DeviceCustomConfig.model_validate(config)
    name = device_info['device']
    try:
        ship = Ship(config)
    except ValueError as e:
        logger.warning(f'{name}: {e}, not started')
        return
    metadata = {'lat': ('degN', 'Latitude'), 'lon': ('degE', 'Longitude'),
                'cog': ('deg', 'Course over ground'), 'sog': ('kn', 'Speed over ground')}
    for datakey, (unit, description) in metadata.items():
        dataqueue.put(add_metadata2datapacket({}, address=f'{datakey} @ d:{name!r}',
                                              metadict={'unit': unit, 'description': description}))
    step = config.speed * KNOT * config.speedup * config.interval
    t_next = time.time()
    while True:
        while not datainqueue.empty():
            command = check_for_command(datainqueue.get(), thread_uuid=device_info['thread_uuid'])
            if command == 'stop':
                return
        now = time.time()
        if now >= t_next:
            packet = create_redvypr_dict(device=name, packetid='position')
            packet.update(ship.data())
            packet['t'] = now
            dataqueue.put(packet)
            ship.move(step)
            t_next = max(t_next + config.interval, now)
        time.sleep(min(0.05, config.interval / 2))
