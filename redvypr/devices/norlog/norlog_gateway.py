"""
norlog gateway device

norlogs connected via UART (one or more serial ports), and the Thread networks of norlog
sensor nodes behind them. The device

- provides a console to the norlog Zephyr shell of each port,
- forms a Thread network and shows its state (OpenThread CLI, "ot ..."),
- flashes the firmware over UART (MCUmgr/SMP via the norlog_loader),
- publishes norlog data packets received from the Thread network.

Serial ports (design note doc/design_verbindungen.md of the firmware): the device list shows the
serial ports at the top level (found ones, and the configured ports in 'ports', found again by their
USB serial number), the members of a Thread network below their gateway. A port is opened only when
it is connected (right click, stored in 'ports'); a foreign device at a port gets no commands. Role
of a port: 'auto' (may become the gateway of its Thread network), 'gateway' (preferred), 'node'
(never the way into the network). Each Thread network (Extended PAN ID) has one active gateway
(device_list.choose_gateways), it is the sink of the live data; a packet received twice (mac, boot,
packet_num) is published once. The modules: ports (search, open port), links (SerialLink: shell of
the norlog at a port, ThreadLink: CoAP through a gateway), device_list (entries, keys, gateway).

Live data over Thread (firmware >= 0.4.32): a device sends its logged packets with
'norlog pub <types> [sinks|<ipv6> ...]', the gateway receives them as sink ('norlog sink on')
and prints each one as

    #NLD <source> <base64 encoded norlog CBOR packet>

<source> is the RLOC16 of the sending node. The packets are identical to the log on the SD
card. The tab "Live data" shows the incoming packets with the lost ones (gaps in
packet_num_type); its "Subscriptions" sets what the devices send (stored on them and in the
configuration: live_pub per hardware ID, set again at the start with live_apply; the gateway
is always the sink, live_sink).

"Save data" (save_data) starts the writer devices of save_channels (gear button next to it):
ordinary redvypr writer devices (for now sqlite_writer) that subscribe to the packets of this
gateway ("@p:'<gateway>'", optionally only some packet types) and are shown in the device list.

All packets carry the norlog they belong to in the header:

    device   = 'norlog_<sn>', or 'norlog' without serial number (or before
               the info of the norlog was read)
    deviceid = hardware ID (hwid, FICR device ID of the nRF52840, unique per
               chip; the 'mac' of the CBOR packets), None if not known yet
    sensorid = serial number (user property 'sn'), if set
    publisher = this gateway device (set by redvypr)

Published packets (packetid = type of the packet):

    info            device info (gateway: 'norlog info json', members: CoAP GET /info)
    <packet_type>   decoded '#NLD' data packet (e.g. 'board_temp')

The messages for the GUI of this device (console, command_result,
thread_status with the device list, flash_status, props, fs_progress,
fs_result, time_result, sync_progress, sync_result) go through the statusqueue of the device to its widget. They are
published as well only with the option publish_raw_data (default off), with
the same header. Messages about a norlog keep its key in 'target': its hardware ID, before its
first info 'port:<port>' (serial) or 'rloc:<RLOC16>@<gateway port>' (Thread member); 'gateway' in
a command is the first active gateway.

Data download (tab "Datafiles", or "Data" of the settings window): the log files of the SD card
are copied 1:1 into <archive_folder>/<hwid>/ (only what is new, see
norlog_archive) and converted automatically into <archive_folder>/<hwid>/<hwid>.sqlite,
a data source of redvypr (norlog_datafiles). The tab shows the files and an overview of
their packets; right click: plot (also together with live data) or publish the packets of
the selected types with their measurement time. "Convert to SQLite" turns
selected archive files into an SQLite database in the redvypr format: the packets in
redvypr_raw and optionally a data_flat table for the plots (norlog_convert, also on the
command line). Live data and SD card packets have the same deviceid (mac), boot and
packet_num (uid_keys of the raw table): in one database each packet is stored once. Their
time 't' is uptime_ms + offset_ms of the node (t_source 'node', firmware >= 0.4.35).

The info packet contains the info JSON as it is (nested) plus 'link': the radio
link as seen from the gateway (RSSI, LQ, role, next hop, ...). Metadata is
attached to the addresses '@di:<hwid>' (user properties, board, firmware) and
'<key>@di:<hwid>' (units); it is sent with the first info packet of a device
and again when it changes. These addresses name the norlog (deviceid), so redvypr
does not bind them to the device name or packetid: they stay valid after a
change of the serial number and apply to the '#NLD' data as well.
"""

import base64
import collections
import datetime
import copy
import binascii
import logging
import pathlib
import queue
import re
import secrets
import sys
import threading
import time
import typing

import pydantic
import qtawesome
import serial
import serial.tools.list_ports
from PyQt6 import QtCore, QtGui, QtWidgets

import redvypr.metadata
import redvypr.items as ritems
from redvypr.device import RedvyprDeviceCustomConfig
from redvypr.gui import iconnames
from redvypr.project import PROJECT_FOLDER
from redvypr.redvypr_address import RedvyprAddress
from redvypr.redvypr_datadict import check_for_command, create_redvypr_dict
from redvypr.widgets.standard_device_widgets import RedvyprdevicewidgetSimple

from . import adc_sequence
from . import adc_setups
from . import device_list
from . import links
from . import mag_calibration
from . import norlog_items      # registers the norlog item types (redvypr.items)
from . import norlog_archive
from . import norlog_cbor
from . import norlog_convert
from . import norlog_datafiles
from . import ot_cli
from . import poly_calibration
from . import ports
from . import smp_serial
from .cbor_mini import CBORDecodeError

logging.basicConfig(stream=sys.stderr)
logger = logging.getLogger('redvypr.device.norlog_gateway')
logger.setLevel(logging.INFO)

# Item types of the norlog main boards per board revision (redvypr.items, Items window)
BOARD_ITEM_TYPES = {'v02': norlog_items.NorlogV02.ITEMTYPE, 'v02.1': norlog_items.NorlogV021.ITEMTYPE}

redvypr_devicemodule = True

DATA_PREFIX = "#NLD "
LIVE_GATEWAY_DEFAULT = "all"    # 'norlog pub' of the gateway without an entry in live_pub: all own packets


class DeviceBaseConfig(pydantic.BaseModel):
    publishes: bool = True
    subscribes: bool = False
    description: str = 'norlog Thread gateway (UART): console, Thread network, firmware update, data'
    gui_tablabel_display: str = 'norlog gateway'


class PortConfig(pydantic.BaseModel):
    """A serial port with a norlog (entry of DeviceCustomConfig.ports)."""
    port: str = pydantic.Field(default='', description='Name of the serial port (the last one seen)')
    usb_sn: str = pydantic.Field(default='', description='USB serial number of the port: finds the port again '
                                                         'under another name (COM number)')
    hwid: str = pydantic.Field(default='', description='Hardware ID of the norlog at the port (known after the '
                                                       'first connection)')
    role: typing.Literal['auto', 'gateway', 'node'] = pydantic.Field(
        default='auto', description='auto: may become the gateway of its Thread network, gateway: preferred '
                                    'gateway, node: only addressed directly, never the way into the Thread network')
    connect: bool = pydantic.Field(default=True, description='Open the port when it is found')


class DeviceCustomConfig(RedvyprDeviceCustomConfig):
    comport: str = pydantic.Field(default='', description='Not used anymore (one gateway port): taken over into '
                                                          'ports as role gateway when ports is empty')
    ports: typing.List[PortConfig] = pydantic.Field(default_factory=list, description='Serial ports with a '
                                                                                      'norlog (right click in '
                                                                                      'the device list)')
    ports_show_all: bool = pydantic.Field(default=True, description='Device list: show also serial ports that do '
                                                                    'not look like a norlog (not opened)')
    baud: int = pydantic.Field(default=115200, description='Baud rate of the norlog shell UART')
    network_name: str = pydantic.Field(default='NorlogMesh', description='Thread network name')
    channel: int = pydantic.Field(default=18, ge=11, le=26, description='IEEE 802.15.4 channel (11-26)')
    panid: str = pydantic.Field(default='0x1234', description='PAN ID, empty for random')
    extpanid: str = pydantic.Field(default='', description='Extended PAN ID (16 hex digits), empty for random')
    networkkey: str = pydantic.Field(default='', description='Network key (32 hex digits), empty for random. '
                                                             'Stored in plain text in the redvypr configuration!')
    status_interval_s: float = pydantic.Field(default=10.0, description='Interval for reading the Thread '
                                                                        'status and device list, '
                                                                        '0 = only on request')
    info_interval_s: float = pydantic.Field(default=10.0, ge=0, description='Interval for reading the device '
                                                                            'info (battery, temperature, '
                                                                            'firmware) of all devices, '
                                                                            '0 = only on request')
    extinfo_interval_s: float = pydantic.Field(default=60.0, ge=0, description='Interval for reading the '
                                                                               'rarely changing part of the '
                                                                               'device info of the members '
                                                                               '(CoAP extinfo: firmware, '
                                                                               'serial number, temperatures, '
                                                                               'radio, ...; firmware >= '
                                                                               '0.4.50), read together with '
                                                                               'the info; 0 = only once and '
                                                                               'on "Read device info"')
    coap_timeout_s: int = pydantic.Field(default=5, ge=1, le=60, description='Timeout of a CoAP request to a '
                                                                             'Thread member')
    console_show_commands: bool = pydantic.Field(default=False, description='Show the traffic of internal '
                                                                            'ot commands in the console')
    archive_folder: str = pydantic.Field(default='norlog_archive', json_schema_extra={PROJECT_FOLDER: 'data'},
                                        description='Folder of the downloaded log files '
                                                                          '(one subfolder per hardware ID)')
    archive_publish: bool = pydantic.Field(default=False, description='Not used anymore: publish selected packets '
                                                                      'in the tab Datafiles (right click)')
    publish_raw_data: bool = pydantic.Field(default=False, description='Publish also the raw data of the gateway: '
                                                                       'console lines, command results, Thread '
                                                                       'status with device list, transfer status')
    dataset_tlvs: str = pydantic.Field(default='', description='Active operational dataset (hex TLVs) used to '
                                                               'provision nodes. Contains the network key!')
    node_comport: str = pydantic.Field(default='', description='Serial port of a node to be provisioned')
    firmware_image: str = pydantic.Field(default='', description='Signed firmware image (zephyr.signed.bin)')
    firmware_force: bool = pydantic.Field(default=False, description='Flash even if the image is already installed')
    loader_image: str = pydantic.Field(default='', description='Signed loader image '
                                                                '(build/norlog_loader/zephyr/zephyr.signed.bin)')
    prefer_leader: bool = pydantic.Field(default=False, description='The gateway prefers the Thread leader role: '
                                                                    'leader weight 72 (default 64, set again after '
                                                                    'a restart of the gateway); if it is not '
                                                                    'leader, it becomes leader again (at most '
                                                                    'every 10 minutes)')
    live_sink: bool = pydantic.Field(default=True, description='Live data: the gateway is a sink of the Thread '
                                                               'network ("norlog sink on", firmware >= 0.4.32): '
                                                               'devices that send to "sinks" send to it, and it '
                                                               'outputs its own packets (firmware >= 0.4.33)')
    live_sink_types: typing.List[str] = pydantic.Field(default_factory=list, description='Not used anymore: the '
                                                                                         'gateway is the sink for '
                                                                                         'all packet types')
    live_pub: typing.Dict[str, str] = pydantic.Field(default_factory=dict, description='Live data sent by the '
                                                                                       'devices ("norlog pub"), '
                                                                                       'key: hardware ID, value: '
                                                                                       '"off" or "<types> '
                                                                                       '[sinks|<ipv6> ...]"')
    live_apply: bool = pydantic.Field(default=True, description='Set live_sink on the gateway at the start and '
                                                                'live_pub on each device once per start when it '
                                                                'is seen (both are also stored on the devices)')
    save_data: bool = pydantic.Field(default=False, description='Save data: start the writer devices of '
                                                                'save_channels (stop them when switched off)')
    save_channels: typing.List[str] = pydantic.Field(default_factory=list, description='Names of the writer '
                                                                                       'devices (e.g. '
                                                                                       'sqlite_writer) that save '
                                                                                       'the data of this gateway')
    live_split: bool = pydantic.Field(default=False, description='Live data: one row per value')
    live_plots: typing.List[str] = pydantic.Field(default_factory=list, description='Names of the XY-Plot devices '
                                                                                    'made from the live data or '
                                                                                    'the data files (right click '
                                                                                    '"Plot data")')
    devices_hidden_columns: typing.List[str] = pydantic.Field(default_factory=list, description='Hidden columns '
                                                                                                'of the device '
                                                                                                'table (right '
                                                                                                'click on the '
                                                                                                'header)')


def configured_ports(cfg):
    """The serial ports of the configuration; an older one with comport only: that port as gateway."""
    if cfg.ports:
        return cfg.ports
    if cfg.comport:
        return [PortConfig(port=cfg.comport, role='gateway')]
    return []


# --------------------------------------------------------------------------
# Device thread
# --------------------------------------------------------------------------

class RateMeter:
    """
    Transfer rate over a sliding window. The clock starts with the first progress
    report, so waiting times before the transfer (e.g. erasing slot 0) do not count.
    """

    def __init__(self, window_s=5.0):
        self.window_s = window_s
        self.samples = collections.deque()
        self.first = None

    def update(self, done):
        """Add a progress value (bytes); returns the current rate in KB/s."""
        now = time.monotonic()
        if self.first is None:
            self.first = (now, done)
        self.samples.append((now, done))
        while len(self.samples) > 2 and now - self.samples[0][0] > self.window_s:
            self.samples.popleft()
        t, d = self.samples[0]
        return (done - d) / (now - t) / 1024 if now > t else 0.0

    def average(self):
        """Average rate in KB/s from the first to the last progress report."""
        if self.first is None or len(self.samples) < 1:
            return 0.0
        (t0, d0), (t1, d1) = self.first, self.samples[-1]
        return (d1 - d0) / (t1 - t0) / 1024 if t1 > t0 else 0.0


class _Gateway:
    """
    State of the running device thread: the serial ports (ports.Port) and what is known about the
    norlogs behind them. Devices are named by their key (device_list): the hardware ID, before the
    first info 'port:<port>' or 'rloc:<RLOC16>@<gateway port>'; 'gateway' (older commands) is the
    first active gateway.
    """

    # Data packets seen (mac, boot, packet_num): the same packet received twice (two sinks after a
    # change of the gateway, two ports) is published once
    SEEN_PACKETS = 4096
    PORT_SCAN_S = 3.0

    def __init__(self, device_info, pdconfig, dataqueue, datainqueue, statusqueue=None):
        self.device_info = device_info
        self.device = device_info['device']
        self.config = pdconfig
        self.dataqueue = dataqueue
        self.datainqueue = datainqueue
        self.statusqueue = statusqueue  # messages for the GUI (not published)
        self.ports = {}                 # port name -> ports.Port (open or failed)
        self.port_rows = []             # ports.match(): configured and found ports
        self.port_configs = {}          # port name -> PortConfig
        self.t_scan = None
        self.open_failed = {}           # port name -> time.monotonic() of the last failed open
        self.port_errors = {}           # port name -> error text of the last failed open
        self.gateways = {}              # Thread network -> port name of its active gateway
        self.member_hwid = {}           # (gateway port, RLOC16) -> hardware ID of the member
        self.devices = []               # last device list (device_list.build_devices)
        self.stop_requested = False
        self.deferred = []              # commands that arrived during a flash, download or file list
        self.npackets = 0
        self.seen_packets = collections.OrderedDict()
        self.duplicates = 0
        self.infos = {}                 # key -> info dict (norlog info / CoAP /info)
        self.info_times = {}            # key -> time.time() of the last successful read
        self.info_mid = {}              # ... middle of that request (device time of the info ~ this PC time)
        self.info_rtt = {}              # ... duration of that request [s]
        self.ext_infos = {}             # hwid -> (CoAP /extinfo dict, time.time()), firmware >= 0.4.50
        self.props_cache = {}           # key -> user properties (sn, desc, loc, ...)
        self.meta_sent = {}             # hwid -> device metadata sent last
        self.units_sent = {}            # hwid -> set of keys whose unit was sent
        self.live_applied = set()       # hwids whose live_pub was set in this start

    # --- ports ---

    def open_ports(self):
        return [p for p in self.ports.values() if p.is_open]

    def primary(self):
        """First active gateway, else the first open port (target 'gateway' of older commands)."""
        for name in self.gateways.values():
            p = self.ports.get(name)
            if p is not None and p.is_open:
                return p
        return next(iter(self.open_ports()), None)

    def port_of(self, target):
        """Open port of a serial device: target = key, port name or 'gateway'."""
        if not target or target == 'gateway':
            port = self.primary()
        elif target.startswith('port:'):
            port = self.ports.get(target[5:])
        else:
            port = self.ports.get(target) or next((p for p in self.open_ports() if p.hwid == target), None)
        if port is None or not port.is_open:
            raise ValueError(f'{target or "gateway"}: no open serial port')
        return port

    def update_ports(self, force_scan=False):
        """
        Search the serial ports (every PORT_SCAN_S), open the configured ones (connect), close the
        ports no longer wanted or gone. Returns True if something changed.
        """
        now = time.monotonic()
        if not force_scan and self.t_scan is not None and now - self.t_scan < self.PORT_SCAN_S:
            return False
        self.t_scan = now
        try:
            found = ports.scan()
        except Exception as exc:     # never stop the thread because of the port search
            logger.debug(f'Port search failed: {exc}')
            found = []
        self.port_rows, self.port_configs = ports.match(configured_ports(self.config), found)
        present = {r['name'] for r in self.port_rows if r['found'] is not None}
        changed = False
        for name, port in list(self.ports.items()):
            cfg = self.port_configs.get(name)
            if cfg is None or not cfg.connect or name not in present:
                port.close()
                del self.ports[name]
                self.console(f'[{name}] closed' + ('' if name in present else ' (port gone)'))
                changed = True
            else:
                port.role = cfg.role
        for name, cfg in self.port_configs.items():
            if not cfg.connect or name in self.ports or name not in present:
                continue
            if now - self.open_failed.get(name, -1e9) < ports.OPEN_RETRY_S:
                continue
            port = ports.Port(name, self.config.baud, cfg.role, self.on_port_line)
            try:
                port.open()
            except (serial.SerialException, OSError, ValueError) as exc:
                self.open_failed[name] = now
                self.port_errors[name] = str(exc)
                continue
            self.open_failed.pop(name, None)
            self.port_errors.pop(name, None)
            self.ports[name] = port
            self.console(f'[{name}] opened with {self.config.baud} baud')
            changed = True
            self.connect_port(port)
        return changed

    def connect_port(self, port):
        """A port was opened: its info first (hardware ID, serial number), its Thread state."""
        try:
            self.query_info([device_list.port_key(port.name)], report=False)
        except (ot_cli.OtError, TimeoutError, ValueError) as exc:
            logger.debug(f'{port.name}: info not read: {exc}')
        cfg = self.port_configs.get(port.name)
        if cfg is not None and port.hwid and cfg.hwid != port.hwid:
            cfg.hwid = port.hwid
            self.to_gui('port_config', {'port': port.name, 'hwid': port.hwid})
        self.result('connect', True, f'Connected to {port.name}' + (f' ({port.hwid})' if port.hwid else ''))

    def close_ports(self):
        for port in self.ports.values():
            port.close()

    # --- publishing ---

    def resolve_key(self, target):
        """Current key of a target ('gateway', port name, temporary key or hwid)."""
        if not target or target == 'gateway':
            p = self.primary()
            return p.key if p is not None else 'gateway'
        if target.startswith('port:') and target[5:] in self.ports:
            return self.ports[target[5:]].key
        return target

    def identity(self, target='gateway', hwid=None):
        """
        device, deviceid and sensorid of a norlog for the packet header.
        target: key of the device (its read info gives the hwid), or hwid directly.
        """
        key = hwid or self.resolve_key(target)
        info = self.infos.get(key) or {}
        hwid = hwid or info.get('hwid')
        props = (self.props_cache.get(hwid) if hwid else None) or self.props_cache.get(key) or {}
        sn = props.get('sn') or info.get('sn') or None
        return (f'norlog_{sn}' if sn else 'norlog'), hwid, sn

    def to_gui(self, packetid, payload):
        """
        Message for the GUI of this device (console, results, device list, ...). It goes
        through the statusqueue and is not published as redvypr data. Same form as a
        packet, the header names the norlog payload['target'] (default: the gateway).
        """
        device, hwid, sn = self.identity(payload.get('target', 'gateway'))
        data = create_redvypr_dict(device=device, deviceid=hwid, sensorid=sn, packetid=packetid)
        data.update(payload)
        if self.config.publish_raw_data:
            # Own header for the published copy: redvypr changes it when distributing
            pub = dict(data)
            pub['_redvypr'] = copy.deepcopy(data['_redvypr'])
            self.dataqueue.put(pub)
        if self.statusqueue is None:
            return
        try:
            self.statusqueue.put_nowait(data)
        except queue.Full:
            logger.debug('statusqueue full, GUI message dropped')

    def console(self, line, port=None):
        self.to_gui('console', {'line': line, **({'port': port} if port else {})})

    def result(self, command, ok, message='', **extra):
        self.to_gui('command_result', {'command': command, 'ok': ok, 'message': message, **extra})

    # --- incoming lines ---

    def on_port_line(self, port, line, is_response=False):
        if line.startswith(DATA_PREFIX):
            self.handle_data_line(line, port)
            return
        if is_response and not self.config.console_show_commands:
            return
        self.console(f'[{port.name}] {line}' if len(self.ports) > 1 else line, port=port.name)

    def on_line(self, line, is_response=False):
        """Lines of a port that is not managed here (provisioning of a second port)."""
        if is_response and not self.config.console_show_commands:
            return
        self.console(line)

    def is_duplicate(self, pkt):
        """True if this packet (mac, boot, packet_num) was published already."""
        if pkt.get('packet_num') is None or not pkt.get('mac'):
            return False
        key = (pkt.get('mac'), pkt.get('boot'), pkt.get('packet_num'))
        if key in self.seen_packets:
            self.duplicates += 1
            return True
        self.seen_packets[key] = None
        while len(self.seen_packets) > self.SEEN_PACKETS:
            self.seen_packets.popitem(last=False)
        return False

    def handle_data_line(self, line, port=None):
        parts = line.split(" ", 2)
        if len(parts) != 3:
            self.console(line)
            return
        _, source, payload = parts
        try:
            pkt = norlog_cbor.decode_bytes(base64.b64decode(payload, validate=True))
        except (binascii.Error, CBORDecodeError, ValueError) as exc:
            logger.warning(f'Could not decode data line from {source}: {exc}')
            return
        if pkt is None:
            return
        if port is not None:
            src = port.data_sources.setdefault(source, {'packets': 0})
            src['packets'] += 1
            src['last_seen'] = time.time()
            src['mac'] = pkt.get('mac', '')
        if self.is_duplicate(pkt):
            return
        pkt['source'] = source
        t, t_source = norlog_cbor.packet_time(pkt)
        if t is None:
            t, t_source = time.time(), 'received'
        # 'mac' of the CBOR packets is the hwid of the sending norlog
        device, hwid, sn = self.identity(hwid=pkt.get('mac')) if pkt.get('mac') else self.identity()
        data = create_redvypr_dict(device=device, deviceid=hwid, sensorid=sn,
                                   packetid=pkt.get('packet_type', 'data'), tu=t)
        data.update(pkt)
        data['t'] = t
        data['t_source'] = t_source
        self.dataqueue.put(data)
        self.npackets += 1
        if port is not None:
            port.npackets += 1

    def poll_ports(self):
        for name, port in list(self.ports.items()):
            if not port.is_open:
                continue
            try:
                port.poll()
            except (serial.SerialException, OSError) as exc:
                self.result('serial', False, f'{name}: serial port error: {exc}')
                port.close()
                del self.ports[name]
                self.open_failed[name] = time.monotonic()
                self.port_errors[name] = str(exc)
                self.publish_devices()

    # --- commands ---

    def check_commands(self, during_flash=False):
        """
        Process commands from the GUI. Returns True if a running flash shall be cancelled.
        during_flash: only stop/cancel act at once (flash, download, file list are running); other
        commands wait and run afterwards, e.g. "List files" of a second device.
        """
        cancel = False
        if not during_flash:
            while self.deferred and not self.stop_requested:
                self.execute(*self.deferred.pop(0))
        while True:
            try:
                data = self.datainqueue.get(block=False)
            except queue.Empty:
                break
            command, comdata = check_for_command(data, thread_uuid=self.device_info['thread_uuid'],
                                                 add_data=True)
            if command is None:
                continue
            args = {}
            try:
                args = comdata['command_data']['data'] or {}
            except (KeyError, TypeError):
                pass

            if command == 'stop':
                self.stop_requested = True
                cancel = True
            elif during_flash:
                if command in ('flash_cancel', 'sync_cancel', 'mag_cal_stop'):
                    cancel = True
                elif (command, args) not in self.deferred:
                    logger.info(f'Command {command!r} waits for the running flash/download')
                    self.deferred.append((command, args))
            else:
                self.execute(command, args)
        return cancel

    def execute(self, command, args):
        try:
            if command == 'config':
                self.config = DeviceCustomConfig.model_validate(args['config'])
                if self.update_ports(force_scan=True):
                    self.read_status()
                else:
                    self.publish_devices()
            elif command == 'send':
                port = self.port_of(args.get('port'))
                port.ser.write((args.get('text', '') + "\r\n").encode())
                port.ser.flush()
            elif command == 'ot_status':
                self.read_status()
            elif command == 'make_leader':
                self.make_leader(self.port_of(args.get('port')))
            elif command == 'form_network':
                port = self.port_of(args.get('port'))
                ot_cli.form_network(port.cli, network_name=args.get('network_name', ''),
                                    channel=args.get('channel'), panid=args.get('panid', ''),
                                    extpanid=args.get('extpanid', ''), networkkey=args.get('networkkey', ''))
                self.result(command, True, f'{port.name}: Thread network formed, waiting for leader role')
                time.sleep(1.0)
                self.read_status()
            elif command == 'dataset':
                tlvs = ot_cli.active_dataset_tlvs(self.port_of(args.get('port')).cli)
                # Not published as data (contains the network key), only as command result
                self.result(command, True, 'Active dataset', dataset_tlvs=tlvs)
            elif command == 'read_device_info':
                self.query_info(args.get('targets', 'all'))
            elif command == 'refresh':
                self.update_ports(force_scan=True)
                self.read_status()
                self.query_info('all', refresh_props=True)
            elif command == 'data_sync':
                self.data_sync(args.get('target', 'gateway'), args.get('folder') or self.config.archive_folder,
                               args.get('stems'), bool(args.get('newest_first', False)), args.get('reload'))
            elif command == 'sd_op':
                self.sd_op(args.get('target', 'gateway'), args.get('op', ''), args.get('name', ''))
            elif command == 'publish_archive':
                self.publish_archive(args.get('dir', ''), args.get('names'), args.get('types'))
            elif command == 'data_list':
                self.data_list(args.get('target', 'gateway'), args.get('folder') or self.config.archive_folder,
                               bool(args.get('verify', False)))
            elif command == 'set_time':
                self.set_time(args.get('targets') or ['gateway'], force=bool(args.get('force')))
            elif command == 'radio_set':
                self.set_radio(args.get('target') or 'gateway', args.get('dbm'))
            elif command == 'mag_read':
                self.mag_read(args.get('target') or 'gateway')
            elif command == 'mag_cal':
                self.mag_calibration_record(args.get('target') or 'gateway', int(args.get('dur', 60)),
                                            int(args.get('hz', 10)))
            elif command == 'cal_get':
                self.cal_get(args.get('target') or 'gateway')
            elif command == 'cal_set':
                self.cal_set(args.get('target') or 'gateway', args.get('name', 'mag'), args.get('text', ''))
            elif command in ('adc_get', 'adc_set', 'adc_read', 'adc_cal_set'):
                self.adc_command(args.get('target') or 'gateway', command[4:], args.get('sensor', 'adc_brd'),
                                 args.get('text', ''), args.get('channel', ''))
            elif command in ('nmea_get', 'nmea_set'):
                self.nmea_command(args.get('target') or 'gateway', command[5:], args.get('values') or {})
            elif command == 'props_read':
                self.props_command(args.get('target', 'gateway'), {})
            elif command == 'props_set':
                self.props_command(args.get('target', 'gateway'), args.get('values', {}))
            elif command == 'fs':
                self.fs_command(args)
            elif command == 'fw_update_node':
                self.fw_update_node(args.get('target', ''), args.get('image', ''), bool(args.get('force', False)))
            elif command == 'loader_update':
                self.loader_update(args.get('target', ''), args.get('image', ''))
            elif command == 'live_read':
                self.live_read(args.get('targets', 'all'))
            elif command == 'live_pub_set':
                self.live_pub_set(args.get('target', 'gateway'), args.get('text', 'off'), args.get('hwid'))
            elif command == 'live_sink_set':
                self.live_sink_apply(report=True)
            elif command == 'battery_upload':
                self.battery_upload(args.get('path', ''), args.get('target'))
            elif command == 'provision':
                self.provision(args.get('port', ''), args.get('dataset', ''))
            elif command == 'flash':
                self.flash(args.get('image', ''), bool(args.get('force', False)), args.get('target'))
            else:
                # e.g. redvypr's own 'info' broadcast: not for us, ignore quietly
                logger.debug(f'Ignoring command {command!r}')
        except (ot_cli.OtError, TimeoutError, smp_serial.SmpError, OSError, ValueError) as exc:
            self.result(command, False, str(exc))
        except Exception as exc:    # never let a single command kill the device thread
            logger.exception(f'Command {command!r} failed')
            self.result(command, False, f'Internal error: {exc!r}')

    def battery_upload(self, path, target=None):
        """Load a battery model (.inc from nPM PowerUP) into a norlog at a serial port."""
        p = pathlib.Path(path)
        if not p.is_file():
            raise ValueError(f'Battery model not found: {path}')
        port = self.port_of(target)
        text = p.read_text(errors='replace')
        last = [0.0]

        def progress(done, total):
            if time.monotonic() - last[0] >= 1.0 or done >= total:
                last[0] = time.monotonic()
                self.result('battery_upload', True, f'{p.name}: {done * 100 // total} %',
                            progress=done * 100 // total)

        name = ot_cli.upload_battery_model(port.cli, text, progress=progress)
        self.result('battery_upload', True, f'Battery model "{name}" loaded and active (custom)',
                    progress=100, done=True)
        self.query_info([port.key], report=False)

    def provision(self, port, dataset):
        """Store the dataset on a node (an open port or another serial port) and start Thread."""
        if not dataset:
            raise ValueError('No dataset available, read it from the gateway first')
        own = self.ports.get(port) if port else self.primary()
        if own is not None and own.is_open:
            node_cli, node_ser, label = own.cli, None, own.name
        else:
            node_ser = serial.Serial(port, self.config.baud, timeout=0.05)
            label = port
            node_cli = ot_cli.OtCli(node_ser, ot_cli.LineReader(),
                                    lambda line, is_resp: self.on_line(f'[{port}] {line}', is_resp))
        try:
            self.result('provision', True, f'Provisioning {label} ...')
            st = ot_cli.provision_node(node_cli, dataset)
            if st['attached']:
                self.result('provision', True, f"{label} joined the network as {st['state']} "
                                               f"(extaddr {st['extaddr']})")
            else:
                self.result('provision', False, f"{label}: dataset stored, but not attached yet "
                                                f"(state {st['state']!r}). Out of range or no "
                                                f"leader running?")
        finally:
            if node_ser is not None:
                node_ser.close()

    # Automatic leader role (prefer_leader): at most one attempt in this time [s]
    LEADER_RETRY_S = 600

    def make_leader(self, port, automatic=False):
        """Make a gateway port the Thread leader (button, or prefer_leader)."""
        port.t_leader_attempt = time.monotonic()
        what = f'{port.name} is not leader (prefer leader role): ' if automatic else f'{port.name}: '
        self.result('make_leader', True, what + 'becoming leader, the network is interrupted shortly ...')
        res = ot_cli.make_leader(port.cli)
        if res['leader']:
            self.result('make_leader', True, f"{port.name} is leader (leader weight {res['leader_weight']}, "
                                             f"partition {res['partition_id']})")
        else:
            self.result('make_leader', False, f"{port.name} is not leader yet (state {res['state']!r}), "
                                              f"see 'Read status' later")
        self.read_status(check_leader=False)

    def check_prefer_leader(self, port):
        """prefer_leader: leader weight after a restart of the gateway, leader role again."""
        status = port.status
        if not self.config.prefer_leader or status.get('state') not in ('child', 'router', 'leader'):
            return False
        if status.get('state') in ('router', 'leader') and status.get('leader_weight') is not None \
                and status['leader_weight'] != ot_cli.LEADER_WEIGHT_PREFERRED:
            ot_cli.ensure_leader_weight(port.cli)
            self.result('make_leader', True, f'{port.name}: leader weight set to {ot_cli.LEADER_WEIGHT_PREFERRED} '
                                             f'(prefer leader role)')
        last = port.t_leader_attempt
        if status.get('state') != 'leader' and (last is None or time.monotonic() - last >= self.LEADER_RETRY_S):
            self.make_leader(port, automatic=True)
            return True
        return False

    def read_status(self, check_leader=True):
        """Thread state of all open ports, gateway of each network, device list to the GUI."""
        for port in self.open_ports():
            try:
                port.status = ot_cli.read_status(port.cli)
            except (ot_cli.OtError, TimeoutError) as exc:
                logger.debug(f'{port.name}: status not read: {exc}')
        self.choose_gateways()
        self.publish_devices()
        if check_leader:
            for name in list(self.gateways.values()):
                port = self.ports.get(name)
                if port is not None and port.is_open and self.check_prefer_leader(port):
                    return

    def choose_gateways(self):
        """Active gateway of each Thread network; the sink follows a change (live_sink)."""
        rows = [{'name': p.name, 'role': p.role, 'status': p.status, 'opened': p.opened}
                for p in self.open_ports()]
        new = device_list.choose_gateways(rows, self.gateways)
        old = self.gateways
        self.gateways = new
        if new != old:
            for net, name in new.items():
                if old.get(net) != name:
                    self.console(f'[{name}] gateway of the Thread network {net}'
                                 + (f' (instead of {old[net]})' if old.get(net) else ''))
            if self.config.live_apply:
                self.live_sink_apply()

    @property
    def last_status(self):
        """Thread status of the first active gateway (older users: one gateway)."""
        p = self.primary()
        return p.status if p is not None else {}

    def build_devices(self):
        active = set(self.gateways.values())
        rows = []
        for r in self.port_rows or [{'name': n, 'config': self.port_configs.get(n), 'found': {}}
                                    for n in self.ports]:
            name, cfg, found = r['name'], r['config'], r['found'] or {}
            port = self.ports.get(name)
            if port is not None and port.is_open:
                state = device_list.PORT_OPEN
            elif name in self.port_errors:
                state = device_list.PORT_ERROR
            elif cfg is not None and r['found'] is None:
                state = device_list.PORT_GONE
            else:
                state = device_list.PORT_CLOSED
            if (cfg is None and state == device_list.PORT_CLOSED and not self.config.ports_show_all
                    and not ports.looks_like_norlog(found)):
                continue
            key = port.key if port is not None else (cfg.hwid if cfg is not None and cfg.hwid else None)
            rows.append({
                'name': name, 'state': state, 'key': key,
                'role': cfg.role if cfg is not None else device_list.PORT_ROLE_AUTO,
                'description': found.get('description', ''), 'error': self.port_errors.get(name, ''),
                'active': name in active and port is not None,
                'status': port.status if port is not None else {},
                'rx_age_s': port.rx_age() if port is not None else None,
                'data_sources': port.data_sources if port is not None else None,
                'member_keys': {rloc: h for (pn, rloc), h in self.member_hwid.items() if pn == name},
            })
        devices = device_list.build_devices(rows, infos=self.infos)
        now = time.time()
        for d in devices:
            key = d['key']
            d['configured'] = d.get('connection') != device_list.CONNECTION_SERIAL or \
                d.get('port') in self.port_configs
            if key in self.info_times:
                d['info_age_s'] = now - self.info_times[key]
                d['clock_offset_s'] = self._clock_offset(d.get('info'), self.info_mid.get(key, self.info_times[key]))
                d['clock_tolerance_s'] = self._clock_tolerance(d.get('info'), self.info_rtt.get(key))
            props = self.props_cache.get(key) or {}
            d['props'] = props
            for name in ('sn', 'desc', 'loc'):
                if props.get(name):
                    d[name] = props[name]
        self.devices = devices
        return devices

    def entry(self, key):
        """Entry of the device list (built again if the key is not in it)."""
        for refresh in (False, True):
            if refresh or not self.devices:
                self.build_devices()
            e = next((d for d in self.devices if d['key'] == key), None)
            if e is not None:
                return e
        return None

    @staticmethod
    def _clock_has_ms(info):
        t = (info or {}).get('time') or ''
        return '.' in t     # firmware >= 0.4.8: system time with ms

    @classmethod
    def _clock_offset(cls, info, read_time):
        """
        System clock of the device (info 'time') minus this PC in the middle of the
        info request; None without a time. Firmware < 0.4.8 sends whole seconds
        (truncated: +0.5 s on average).
        """
        t = (info or {}).get('time')
        if not t or t == '-':
            return None
        try:
            dt = datetime.datetime.fromisoformat(t.replace('Z', '+00:00'))
        except ValueError:
            return None
        return dt.timestamp() + (0.0 if cls._clock_has_ms(info) else 0.5) - read_time

    @classmethod
    def _clock_tolerance(cls, info, rtt):
        """Offsets within this are 'ok': half the request time (+ margin), whole seconds: 2 s."""
        if not cls._clock_has_ms(info):
            return 2.0
        return 0.25 + (rtt or 0.0) / 2

    def status_payload(self, devices):
        return {'thread_status': {**self.last_status, 'packets_received': self.npackets}, 'devices': devices,
                'gateways': dict(self.gateways), 'duplicates': self.duplicates,
                'port_status': {p.name: {**p.status, 'packets_received': p.npackets} for p in self.open_ports()}}

    def publish_devices(self):
        self.to_gui('thread_status', self.status_payload(self.build_devices()))

    # --- info packets (one redvypr device per norlog, device = hwid) ---

    # Radio link as seen from the gateway (entry of the device list) -> 'link'
    LINK_FIELDS = ('rloc16', 'extaddr', 'connection', 'link', 'thread_role', 'quality', 'rssi_avg',
                   'rssi_last', 'lq_in', 'lq_out', 'path_cost', 'next_hop', 'age_s', 'port', 'via')
    # Units of the info values, sent once per device as metadata
    INFO_UNITS = {
        "uptime_s": 's', "board_temp_c": 'degC', "nrf_temp_c": 'degC', "gnss['cno']": 'dB-Hz', "gnss['age']": 's', "gnss['lat']": 'degN', "gnss['lon']": 'degE', "gnss['alt']": 'm',
        "battery['mv']": 'mV', "battery['soc']": '%', "battery['current_ma']": 'mA',
        "battery['tte_min']": 'min', "battery['ttf_min']": 'min',
        "radio['txpower_dbm']": 'dBm', "radio['antenna_dbm']": 'dBm', "radio['soc_dbm']": 'dBm',
        "radio['pa_gain_db']": 'dB', "radio['max_dbm']": 'dBm',
        "thread['parent']['rssi']": 'dBm',
        "link['rssi_avg']": 'dBm', "link['rssi_last']": 'dBm', "link['age_s']": 's',
    }

    @staticmethod
    def _has_key(data, key):
        """True if the (nested) key "a['b']['c']" exists in data."""
        node = data
        for part in key.replace("']", '').split("['"):
            if not isinstance(node, dict) or part not in node:
                return False
            node = node[part]
        return True

    def publish_info(self, entry, values=None):
        """
        Publish the info of one device (entry of build_devices()) as packet 'info'.
        values: the values read now (only the compact info if the extinfo was not read again,
        so older extinfo values are not published as new); default: the whole info.
        """
        info = entry.get('info') or {}
        hwid = info.get('hwid')
        if not hwid or (len(info) == 1 and 'error' in info):
            return
        key = entry['key']
        props = entry.get('props') or {}
        device, hwid, sn = self.identity(key, hwid=hwid)

        t = self.info_times.get(key) or time.time()
        data = create_redvypr_dict(device=device, deviceid=hwid, packetid='info', sensorid=sn, tu=t)
        data.update({k: v for k, v in (info if values is None else values).items() if k != 'error'})
        data['link'] = {f: entry.get(f) for f in self.LINK_FIELDS}
        data['t'] = t

        # Device metadata: user properties, board and firmware; sent again on changes.
        # A deleted property is sent once with an empty value.
        meta = {'hwid': hwid, 'board': info.get('board', ''), 'firmware': info.get('image') or
                info.get('firmware', ''), **{k: v for k, v in props.items() if v not in (None, '')}}
        if isinstance(info.get('setup'), dict) and info['setup']:
            meta['setup'] = dict(info['setup'])      # {sensor: profile}, see redvypr.items.setup_of()
        for k in self.meta_sent.get(hwid, {}):
            meta.setdefault(k, '')
        if meta != self.meta_sent.get(hwid):
            redvypr.metadata.add_metadata2datapacket(data, address=f"@di:'{hwid}'", metadict=meta)
            self.meta_sent[hwid] = {k: v for k, v in meta.items() if v != ''}

        # Units of the values present (once per device and key)
        sent = self.units_sent.setdefault(hwid, set())
        for datakey, unit in self.INFO_UNITS.items():
            if datakey not in sent and self._has_key(data, datakey):
                redvypr.metadata.add_metadata2datapacket(data, address=f"{datakey}@di:'{hwid}'",
                                                         metadict={'unit': unit})
                sent.add(datakey)
        self.dataqueue.put(data)

    def store_info(self, key, info=None, error=None, t_request=None):
        """
        Store a read info; on error the last good values are kept and marked with the error.
        t_request: time.time() when the request was sent (for the clock offset).
        """
        if error is None:
            now = time.time()
            self.infos[key] = info
            self.info_times[key] = now
            self.info_mid[key] = (t_request + now) / 2 if t_request else now
            self.info_rtt[key] = now - t_request if t_request else None
        else:
            last = {k: v for k, v in (self.infos.get(key) or {}).items() if k != 'error'}
            self.infos[key] = {**last, 'error': error}

    def update_props(self, key, link, force=False):
        """Read the user properties of a device once (or again with force) into the cache."""
        if key in self.props_cache and not force:
            return
        try:
            self.props_cache[key] = ot_cli.props_read(link.cli, link.address)
        except (ot_cli.OtError, TimeoutError, ValueError):
            self.props_cache[key] = {}       # e.g. firmware without properties: do not ask on every poll

    def query_info(self, targets='all', report=True, refresh_props=False):
        """
        Read the device info: serial devices via 'norlog info json', members via
        CoAP GET /info ('norlog coap get' on their gateway). The info gives the hardware ID,
        the key of the device from now on.
        targets: 'all' or a list of keys.
        report: publish a command result (False for the periodic poll).
        refresh_props: read the user properties again (otherwise only once per device).
        """
        if not any(p.status for p in self.open_ports()):
            self.read_status()
        devices = self.build_devices()
        if targets == 'all':
            keys = [d['key'] for d in devices if d.get('port_state') == device_list.PORT_OPEN
                    or d.get('connection') == device_list.CONNECTION_THREAD]
        else:
            keys = [self.resolve_key(t) for t in targets]
        done, failed = 0, 0
        read_ok = set()     # keys whose info was read now -> 'info' packets
        values_now = {}     # key -> values read now, if not the whole info (compact info only)

        for key in keys:
            try:
                link = self.link(key)
                t_request = time.time()
                info = link.info(timeout=10.0 if link.is_local else self.config.coap_timeout_s)
                if device_list.is_compact_info(info):
                    merged, fresh = self.with_extinfo(link, info, force=report or refresh_props)
                    if not fresh:
                        values_now[key] = info
                    info = merged
            except (ot_cli.OtError, TimeoutError, ValueError) as exc:
                self.store_info(key, error=str(exc))
                failed += 1
                continue
            hwid = info.get('hwid')
            if hwid and hwid != key:
                self.rename_key(key, hwid, link)
                if key in values_now:
                    values_now[hwid] = values_now.pop(key)
                key = hwid
            self.store_info(key, info, t_request=t_request)
            self.update_props(key, link, refresh_props)
            read_ok.add(key)
            done += 1

        devices = self.build_devices()
        self.to_gui('thread_status', self.status_payload(devices))
        for d in devices:
            if d['key'] in read_ok:
                self.publish_info(d, values_now.get(d['key']))
        self.live_apply_seen(devices, read_ok)
        if report:
            self.result('read_device_info', failed == 0, f'Device info read: {done} ok, {failed} failed')

    def rename_key(self, old, hwid, link):
        """The info of a device gave its hardware ID: remember it for the port or the RLOC16."""
        if link.is_local:
            port = self.ports.get(link.port)
            if port is not None:
                port.hwid = hwid
        else:
            e = next((d for d in self.devices if d['key'] == old), None)
            if e is not None and e.get('via') and e.get('rloc16'):
                # the RLOC16 of a member changes with its role: forget the old one of this hwid
                for k in [k for k, h in self.member_hwid.items() if h == hwid]:
                    del self.member_hwid[k]
                self.member_hwid[(e['via'], e['rloc16'])] = hwid
        for store in (self.infos, self.info_times, self.info_mid, self.info_rtt, self.props_cache):
            store.pop(old, None)

    def with_extinfo(self, link, info, force=False):
        """
        Compact info (firmware >= 0.4.50): add the rarely changing part (CoAP /extinfo), read
        again after extinfo_interval_s (0: only once) or with force, otherwise from the cache.
        Returns (merged info, True if the extinfo was read now). On an error the cached
        extinfo (if any) is used; the compact info alone is still valid.
        """
        hwid = info.get('hwid')
        cached, t_ext = self.ext_infos.get(hwid, (None, 0.0))
        interval = self.config.extinfo_interval_s
        due = cached is None or force or (interval > 0 and time.time() - t_ext >= interval)
        fresh = False
        if due:
            try:
                ext = link.extinfo(timeout=self.config.coap_timeout_s)
                if ext.get('hwid') == hwid:
                    cached = ext
                    self.ext_infos[hwid] = (ext, time.time())
                    fresh = True
            except (ot_cli.OtError, TimeoutError, ValueError) as exc:
                logger.debug(f'extinfo of {link}: {exc}')
        return device_list.merge_info(cached, info), fresh

    # --- firmware update ---

    # --- files (SD card) and firmware update over Thread ---

    GATEWAY_XFER_FILE = '/fw/push.bin'      # firmware image on the gateway's SD card for 'fs push'

    def link(self, target):
        """
        Way to a norlog (target = key, 'gateway' or a port name):
        - a norlog at an open serial port: its shell (SerialLink)
        - a Thread member: CoAP through its gateway port (ThreadLink), to its Mesh-Local EID if
          its info gave it (firmware >= 0.4.49, stays the same when the RLOC16 changes),
          otherwise to its RLOC address
        """
        if not target or target == 'gateway' or target.startswith('port:') or target in self.ports:
            return self.port_of(target).link()
        port = next((p for p in self.open_ports() if p.hwid == target), None)
        if port is not None:
            return port.link()
        if target.startswith('rloc:'):
            rloc, _, via = target[5:].partition('@')
            e = {'rloc16': rloc, 'via': via}
        else:
            e = self.entry(target)
            if e is None or e.get('connection') != device_list.CONNECTION_THREAD:
                raise ValueError(f'{target}: not reachable (not in the device list)')
        gw = self.port_of(e['via'])
        mleid = ((self.infos.get(target) or {}).get('thread') or {}).get('mleid')
        if mleid:
            return links.ThreadLink(gw.link(), mleid)
        prefix = ot_cli.mesh_local_prefix(gw.cli, gw.status.get('ipaddr'))
        return links.ThreadLink(gw.link(), ot_cli.rloc_address(prefix, e['rloc16']))

    @staticmethod
    def has_sd(link):
        """True if the norlog of the link has a mounted SD card."""
        try:
            link.fs_op('stat', '/')
            return True
        except (ot_cli.OtError, TimeoutError, ValueError):
            return False

    def fs_progress(self, target, op, done, total):
        self.to_gui('fs_progress', {'target': target, 'op': op, 'done': done, 'total': total})

    def fs_result(self, target, op, ok, message='', **extra):
        self.to_gui('fs_result', {'target': target, 'op': op, 'ok': ok, 'message': message, **extra})

    # --- data download (archive of the SD card log files) ---

    def data_list(self, target, folder, verify=False):
        """
        Log files of the card compared with the archive, without download: answer 'sync_list'.
        verify: compare the archived files completely by CRC (slow), progress as 'sync_progress'.
        """
        last = [0.0]

        def progress(i, n, name):
            if time.monotonic() - last[0] >= 0.3 or i >= n:
                last[0] = time.monotonic()
                self.to_gui('sync_progress', {'target': target, 'verify': True, 'done': i, 'total': n,
                                              'file': name})

        def list_progress(entries, total=None):
            # each page of the directory (about 12 entries) at once to the table
            self.to_gui('sync_list_partial', {'target': target, 'n': len(entries), 'total': total,
                                              'files': [{'name': e['n'], 'card': e.get('s', 0)} for e in entries
                                                        if not e.get('d') and e['n'].startswith('data_')]})
            if self.check_commands(during_flash=True):
                raise norlog_archive.ArchiveError('cancelled while reading the file list')

        def catalog_progress(done, total):
            if time.monotonic() - last[0] >= 0.3 or done >= total:
                last[0] = time.monotonic()
                self.to_gui('sync_progress', {'target': target, 'catalog': True, 'done': done, 'total': total})

        try:
            hwid = (self.infos.get(self.resolve_key(target)) or {}).get('hwid')
            link = self.link(target)
            remote = norlog_archive.RemoteFiles(link.cli, link.address)
            res = norlog_archive.plan(remote, folder, hwid=hwid, verify=verify,
                                      progress=progress if verify else None,
                                      cancel=lambda: self.check_commands(during_flash=True),
                                      list_progress=list_progress, catalog_progress=catalog_progress)
        except (norlog_archive.ArchiveError, ot_cli.OtError, TimeoutError, OSError, ValueError) as exc:
            self.to_gui('sync_list', {'target': target, 'ok': False, 'message': str(exc)})
            return
        self.to_gui('sync_list', {'target': target, 'ok': True, **res})

    def data_sync(self, target, folder, stems=None, newest_first=False, reload=None):
        """
        Copy the new log data of a norlog into the archive folder (converted into its database
        by the tab Datafiles).
        stems: only these data files (norlog_archive.file_stem), None = all; newest_first: order;
        reload: file names to load again (found different by a verified list).
        """
        meter = RateMeter()
        last = [0.0]

        def progress(done, total, name):
            now = time.monotonic()
            if now - last[0] >= 0.3 or done >= total:
                last[0] = now
                self.to_gui('sync_progress', {'target': target, 'done': done, 'total': total, 'file': name,
                                              'rate': meter.update(done)})

        try:
            link = self.link(target)
            hwid = (self.infos.get(self.resolve_key(target)) or {}).get('hwid')
            remote = norlog_archive.RemoteFiles(link.cli, link.address)
            res = norlog_archive.sync(remote, folder, hwid=hwid, progress=progress,
                                      cancel=lambda: self.check_commands(during_flash=True),
                                      stems=set(stems) if stems is not None else None, newest_first=newest_first,
                                      reload=set(reload or ()))
        except (norlog_archive.ArchiveError, ot_cli.OtError, TimeoutError, OSError, ValueError) as exc:
            self.to_gui('sync_result', {'target': target, 'ok': False, 'message': str(exc)})
            return
        changed = [f for f in res['files'] if f['new'] != f['old'] or f['status'] == 'replaced']
        replaced = [f['name'] for f in res['files'] if f['status'] == 'replaced']
        text = (f"{res['bytes'] / 1024:.1f} KB in {len(changed)} file(s) "
                f"({meter.average():.1f} KB/s) to {res['dir']}" if res['bytes'] else
                f"nothing new, archive {res['dir']}")
        if replaced:
            text += f"; card changed, old copies kept: {', '.join(replaced)}"
        if res['cancelled']:
            text = 'cancelled after ' + text
        errors = res.get('errors') or []
        if errors:
            text += f"; {len(errors)} file(s) FAILED (loaded again at the next download): " + "; ".join(errors)
        self.to_gui('sync_result', {'target': target, 'ok': not res['cancelled'] and not errors, 'message': text,
                                    'files': res['files'], 'dir': res['dir']})

    def sd_op(self, target, op, name=''):
        """Archive/delete the log files or format the SD card of a device: answer 'sd_op_result'."""
        def progress(st):
            n = st.get('deleted')
            self.to_gui('sd_op_progress', {'target': target, 'op': op,
                                           'message': f'{n} file(s) deleted ...' if op == 'delete' and n
                                           else f'{op} running ...'})

        try:
            st = self.link(target).sd_op(op, name, progress=progress)
        except (ot_cli.OtError, TimeoutError, ValueError) as exc:
            self.to_gui('sd_op_result', {'target': target, 'op': op, 'ok': False, 'message': str(exc)})
            return
        text = {'archive': f"log files moved to {st.get('path', '?')} on the card",
                'delete': f"{st.get('deleted', '?')} log file(s) deleted on the card",
                'format': 'card formatted'}.get(op, op)
        self.to_gui('sd_op_result', {'target': target, 'op': op, 'ok': True, 'status': st,
                                     'message': f"{text}, logging: {'on' if st.get('logging') else 'off'}"})

    def publish_archive(self, dev_dir, names=None, types=None):
        """Publish the packets of the archive files (all or names) of the types (None = all): 'archive_publish_result'."""
        n = 0
        try:
            for pkt in norlog_datafiles.iter_packets(dev_dir, names=names, types=set(types) if types else None):
                self.publish_archive_packet(pkt)
                n += 1
                if n % 1000 == 0 and self.check_commands(during_flash=True):
                    self.to_gui('archive_publish_result', {'dir': dev_dir, 'ok': False,
                                                           'message': f'cancelled after {n} packet(s)'})
                    return
        except (OSError, ValueError) as exc:
            self.to_gui('archive_publish_result', {'dir': dev_dir, 'ok': False, 'message': f'{n} packet(s), {exc}'})
            return
        self.to_gui('archive_publish_result', {'dir': dev_dir, 'ok': True, 'message': f'{n} packet(s) published'})

    def publish_archive_packet(self, pkt):
        """Publish a packet of the archive like the live data: header of its norlog, measurement time."""
        _device, _hwid, sn = self.identity(hwid=pkt.get('mac'))
        self.dataqueue.put(norlog_archive.to_redvypr_packet(pkt, sn))

    # --- clock ---

    TIME_MAX_OFFSET_S = 0.5     # set again if the clock is further off after setting
    TIME_ATTEMPTS = 3

    def measure_time(self, link):
        """
        Read the clock of a device and compare it with this PC: offset = device time
        minus PC time in the middle of the request, error bound = half the round trip.
        """
        t1 = time.time()
        st = ot_cli.time_get(link.cli, link.address, timeout=self.config.coap_timeout_s)
        t4 = time.time()
        return st, st['t'] / 1000.0 - (t1 + t4) / 2, (t4 - t1) / 2

    # --- magnetometer and calibrations (firmware >= 0.4.12) ---

    def mag_read(self, target):
        result = {'target': target, 'ok': False}
        try:
            link = self.link(target)
            result.update(ok=True, mag=ot_cli.mag_read(link.cli, link.address, timeout=self.config.coap_timeout_s))
        except (ot_cli.OtError, TimeoutError, ValueError) as exc:
            result['message'] = str(exc)
        self.to_gui('mag_result', result)

    def mag_calibration_record(self, target, dur, hz):
        """
        Record points for the magnetometer calibration on the device: start, then every
        second the status and the new values (to the GUI as 'mag_cal_progress'), at the end
        all values ('mag_cal_done'). 'mag_cal_stop' from the GUI ends the recording.
        """
        address = None
        points = []
        result = {'target': target, 'ok': False, 'points': points}
        try:
            link = self.link(target)
            cli, address = link.cli, link.address
            st = ot_cli.mag_cal_start(cli, dur, hz, address, timeout=self.config.coap_timeout_s)
            stopped = False
            deadline = time.monotonic() + dur + 30
            while True:
                if self.check_commands(during_flash=True) and not stopped:
                    ot_cli.mag_cal_stop(cli, address, timeout=self.config.coap_timeout_s)
                    stopped = True
                time.sleep(1.0)
                st = ot_cli.mag_cal_status(cli, address, timeout=self.config.coap_timeout_s)
                while len(points) < st.get('n', 0):
                    chunk = ot_cli.mag_cal_data(cli, len(points), address=address,
                                                timeout=self.config.coap_timeout_s)
                    if not chunk:
                        break
                    points.extend(chunk)
                    self.to_gui('mag_cal_progress', {'target': target, 'state': st.get('state'), 'n': len(points),
                                                     'total': st.get('total'), 'new': chunk})
                if st.get('state') != 'run' or time.monotonic() > deadline:
                    break
            result.update(ok=bool(points), state=st.get('state'),
                          message=f"{len(points)} values recorded" + (' (stopped)' if stopped else ''))
        except (ot_cli.OtError, TimeoutError, ValueError, KeyError) as exc:
            result['message'] = str(exc)
        self.to_gui('mag_cal_done', result)

    def cal_get(self, target):
        result = {'target': target, 'ok': False}
        try:
            link = self.link(target)
            result.update(ok=True, cal=ot_cli.cal_get(link.cli, link.address, timeout=self.config.coap_timeout_s))
        except (ot_cli.OtError, TimeoutError, ValueError) as exc:
            result['message'] = str(exc)
        self.to_gui('cal_result', result)

    def cal_set(self, target, name, text):
        result = {'target': target, 'ok': False}
        try:
            link = self.link(target)
            cli, address = link.cli, link.address
            ot_cli.cal_set(cli, name, text, address, timeout=self.config.coap_timeout_s)
            result.update(ok=True, message=f"calibration {name} {'stored' if text else 'deleted'}",
                          cal=ot_cli.cal_get(cli, address, timeout=self.config.coap_timeout_s))
        except (ot_cli.OtError, TimeoutError, ValueError) as exc:
            result['message'] = str(exc)
        self.to_gui('cal_result', result)

    # --- ADC measurement sequence (firmware >= 0.4.15) ---

    def adc_command(self, target, op, sensor, text='', channel=''):
        """
        op 'get': read the sequence and the calibrations of its channels, 'set': write the text,
        'read': measure once, 'cal_set': set (text) or delete (empty) the calibration of a channel.
        Answer 'adc_result' (with 'cals' {channel: {...}} for 'get' and 'cal_set').
        """
        result = {'target': target, 'sensor': sensor, 'op': op, 'ok': False}
        try:
            link = self.link(target)
            cli, address = link.cli, link.address
            timeout = self.config.coap_timeout_s
            if op == 'set':
                ot_cli.adc_set(cli, sensor, text, address, timeout=timeout)
                st = ot_cli.adc_get(cli, sensor, address, timeout=timeout)
                result['message'] = f"{sensor}: configuration {st.get('cfg_id')} stored"
                # the setup profile is part of extinfo: read it again with the next info
                self.ext_infos.pop(self.resolve_key(target), None)
            elif op == 'read':
                st = ot_cli.adc_measure(cli, sensor, address, timeout=timeout)
                result['message'] = f"{sensor}: measured"
            elif op == 'cal_set':
                ot_cli.cal_set(cli, f"{sensor}.{channel}", text, address, timeout=timeout)
                result['message'] = f"{sensor}.{channel}: calibration {'stored' if text else 'deleted'}"
                try:
                    # the last run is from before: measure once, so that the calibrated value is shown at once
                    st = ot_cli.adc_measure(cli, sensor, address, timeout=timeout)
                    result['message'] += ', measured once'
                except (ot_cli.OtError, TimeoutError, ValueError):
                    st = ot_cli.adc_get(cli, sensor, address, timeout=timeout)
            else:
                st = ot_cli.adc_get(cli, sensor, address, timeout=timeout)
            if op in ('get', 'cal_set'):
                try:
                    result['cals'] = ot_cli.adc_calibrations(cli, sensor, address, timeout=timeout)
                except (ot_cli.OtError, TimeoutError, ValueError) as exc:
                    result['cal_message'] = f"calibrations not readable: {exc}"
            result.update(ok=True, adc=st)
        except (ot_cli.OtError, TimeoutError, ValueError) as exc:
            result['message'] = str(exc)
        self.to_gui('adc_result', result)

    # --- NMEA sensor at UART1 (status firmware >= 0.4.13, settings >= 0.4.21) ---

    def nmea_command(self, target, op, values):
        """op 'get': status, 'set': store values {'on', 'baud', 'raw'} and read back. Answer 'nmea_result'."""
        result = {'target': target, 'op': op, 'ok': False}
        try:
            link = self.link(target)
            cli, address = link.cli, link.address
            timeout = self.config.coap_timeout_s
            if op == 'set':
                ot_cli.nmea_set(cli, values.get('on'), values.get('baud'), values.get('raw'), address,
                                timeout=timeout)
                result['message'] = 'NMEA settings stored'
            result.update(ok=True, nmea=ot_cli.nmea_get(cli, address, timeout=timeout))
        except (ot_cli.OtError, TimeoutError, ValueError) as exc:
            result['message'] = str(exc)
        self.to_gui('nmea_result', result)

    # --- live data over Thread: 'norlog pub' / 'norlog sink' (firmware >= 0.4.32) ---

    def _live_result(self, target, ok, message='', status=None, hwid=None):
        self.to_gui('live_result', {'target': target, 'ok': ok, 'message': message, 'status': status or {},
                                    'hwid': hwid or (self.infos.get(self.resolve_key(target)) or {}).get('hwid', ''),
                                    'gateway': target in {self.ports[n].key for n in self.gateways.values()
                                                          if n in self.ports}})

    def live_read(self, targets='all'):
        """Read what the devices send and whether they are sinks. Answer 'live_result' per device."""
        keys = [d['key'] for d in self.build_devices() if d.get('port_state') == device_list.PORT_OPEN
                or d.get('connection') == device_list.CONNECTION_THREAD]
        if targets != 'all':
            wanted = {self.resolve_key(t) for t in targets}
            keys = [k for k in keys if k in wanted]
        for key in keys:
            try:
                link = self.link(key)
                status = ot_cli.pub_status(link.cli, link.address, timeout=self.config.coap_timeout_s)
                self._live_result(key, True, status=status)
            except (ot_cli.OtError, TimeoutError, ValueError) as exc:
                self._live_result(key, False, str(exc))

    def live_pub_set(self, target, text, hwid=None):
        """Set 'norlog pub <text>' on a device (stored there)."""
        try:
            link = self.link(target)
            status = ot_cli.pub_set(link.cli, text, link.address, timeout=self.config.coap_timeout_s)
            hwid = hwid or (self.infos.get(self.resolve_key(target)) or {}).get('hwid')
            if hwid:
                self.live_applied.add(hwid)
            self._live_result(target, True, f'pub {text}', status, hwid)
        except (ot_cli.OtError, TimeoutError, ValueError) as exc:
            self._live_result(target, False, f'pub {text}: {exc}', hwid=hwid)

    def live_sink_apply(self, report=False):
        """
        The active gateways are sinks for all packet types ('norlog sink on'), or not (live_sink).
        A port that was made a sink and is not the gateway anymore: 'norlog sink off' (it announces
        mask 0, the members stop sending to it).
        """
        active = set(self.gateways.values())
        for port in self.open_ports():
            on = port.name in active and self.config.live_sink
            if port.name not in active and not port.sink:
                continue            # never made a sink by us: leave it
            if port.sink == on and not report:
                continue
            text = ot_cli.sink_text(on)
            try:
                status = ot_cli.sink_set(port.cli, text)
                port.sink = on
                self._live_result(port.key, True, f'{port.name}: sink {text}', status)
            except (ot_cli.OtError, TimeoutError, ValueError) as exc:
                if report or on:
                    self._live_result(port.key, False, f'{port.name}: sink {text}: {exc}')

    def live_apply_seen(self, devices, read_ok):
        """
        live_pub of the configuration, once per start for each device whose info was just read.
        The gateway without an entry: all its own packets (LIVE_GATEWAY_DEFAULT).
        """
        if not self.config.live_apply:
            return
        for d in devices:
            is_gateway = d.get('role') == device_list.ROLE_GATEWAY
            key = d['key']
            hwid = d.get('hwid')
            if key not in read_ok or not hwid or hwid in self.live_applied:
                continue
            text = self.config.live_pub.get(hwid) or (LIVE_GATEWAY_DEFAULT if is_gateway else None)
            if text:
                self.live_applied.add(hwid)         # also on error: not on every poll
                self.live_pub_set(key, text, hwid)

    def set_radio(self, target, dbm):
        """Set the transmit power at the antenna of the gateway or a member (stored on the device)."""
        result = {'target': target, 'ok': False}
        try:
            link = self.link(target)
            cli, address = link.cli, link.address
            st = ot_cli.radio_set(cli, int(dbm), address, timeout=self.config.coap_timeout_s)
            result.update(ok=True, radio=st,
                          message=f"{st.get('antenna_dbm')} dBm at the antenna (set {st.get('txpower_dbm')} dBm, "
                                  f"nRF {st.get('soc_dbm')} dBm + PA {st.get('pa_gain_db')} dB), stored")
            if int(dbm) > st.get('max_dbm', int(dbm)):
                result['message'] += f"; at most {st['max_dbm']} dBm possible"
        except (ot_cli.OtError, TimeoutError, ValueError, KeyError, TypeError) as exc:
            text = str(exc)
            if not target.startswith('port:') and target not in self.ports and                     not any(p.hwid == target for p in self.open_ports()) and ('4.04' in text or 'Not Found' in text or 'not found' in text):
                text += ' (firmware >= 0.4.5 required)'
            result['message'] = text
        self.to_gui('radio_result', result)
        if result['ok']:
            try:
                self.query_info([target], report=False)
            except (ot_cli.OtError, TimeoutError, ValueError):
                pass

    def set_time(self, targets, force=False):
        """
        Set the clock of the gateway and/or members ('gateway' or RLOC16) to the
        time of this PC: read (offset before), set, read again; set again while the
        offset is larger than TIME_MAX_OFFSET_S (e.g. a CoAP retransmission delivered
        the old time). Devices whose time came from GNSS within the last 2 minutes
        are skipped unless force.
        """
        done, failed, skipped = 0, 0, 0
        for target in targets:
            result = {'target': target, 'ok': False}
            try:
                link = self.link(target)
                st0, off0, err0 = self.measure_time(link)
                # uncertainty of the time sent: the delay of the request, at most its round trip
                # (2 x half round trip of the measurement); firmware >= 0.4.35 (offset_ms in the status)
                unc_ms = round(2000 * err0) if 'offset_ms' in st0 else None
                result['offset_before_s'] = off0 if st0.get('valid') else None
                result['src_before'] = st0.get('src')
                if st0.get('src') == 'gnss' and 0 <= st0.get('set_age_s', -1) < 120 and not force:
                    result.update(ok=True, skipped=True,
                                  message=f'skipped: clock from GNSS ({off0 * 1000:+.0f} ms)')
                    skipped += 1
                else:
                    for attempt in range(1, self.TIME_ATTEMPTS + 1):
                        ot_cli.time_set(link.cli, link.address, timeout=self.config.coap_timeout_s, unc_ms=unc_ms)
                        st, off, err = self.measure_time(link)
                        if abs(off) <= self.TIME_MAX_OFFSET_S:
                            break
                    result.update(ok=abs(off) <= self.TIME_MAX_OFFSET_S, attempts=attempt,
                                  offset_s=off, error_s=err, src=st.get('src'))
                    before = (f'{off0:+.3f} s' if result['offset_before_s'] is not None
                              else 'not set')
                    result['message'] = (f'before {before}, now {off * 1000:+.0f} ms '
                                         f'(± {err * 1000:.0f} ms)'
                                         + (f', {attempt} attempts' if attempt > 1 else ''))
                    if result['ok']:
                        done += 1
                    else:
                        failed += 1
            except (ot_cli.OtError, TimeoutError, ValueError, KeyError) as exc:
                result['message'] = str(exc)
                failed += 1
            self.to_gui('time_result', result)
        self.result('set_time', failed == 0,
                    f'Clock set: {done} ok, {skipped} skipped (GNSS), {failed} failed')
        if done:
            self.query_info(targets, report=False)      # RTC column of the device table

    def props_command(self, target, values):
        """Set (values: {name: text}, '' deletes) and/or read the user properties of a device."""
        try:
            link = self.link(target)
            cli, address = link.cli, link.address
            for name, value in values.items():
                ot_cli.props_write(cli, name, value, address)
            props = ot_cli.props_read(cli, address)
            self.props_cache[self.resolve_key(target)] = props
            self.to_gui('props', {'target': target, 'ok': True, 'props': props,
                                   'message': f'{len(values)} propert(y/ies) saved' if values else 'read'})
            if values:
                self.query_info([target], report=False)     # serial number in the device list
            else:
                self.publish_devices()
        except (ot_cli.OtError, TimeoutError, ValueError) as exc:
            self.to_gui('props', {'target': target, 'ok': False, 'message': str(exc)})

    def fs_command(self, args):
        """File operations on the SD card of the gateway (target 'gateway') or of a member."""
        target, op, path = args.get('target', 'gateway'), args.get('op', ''), args.get('path', '/')
        try:
            link = self.link(target)
            cli, address = link.cli, link.address
            if op == 'ls':
                self.fs_result(target, op, True, path=path, entries=ot_cli.fs_list(cli, address, path))
            elif op in ('stat', 'mkdir', 'rm'):
                res = link.fs_op(op, path)
                self.fs_result(target, op, True, f'{op} {path}', path=path, data=res)
            elif op == 'crc':
                crc, size = ot_cli.fs_crc(cli, address, path)
                self.fs_result(target, op, True, f'{path}: {size} bytes, CRC32 0x{crc:08x}', path=path,
                               crc=crc, size=size)
            elif op == 'upload':
                data = pathlib.Path(args['local']).read_bytes()
                progress = lambda d, t: self.fs_progress(target, op, d, t)
                if link.is_local or not link.has_gateway_sd():
                    skipped = link.fs_upload(data, path, progress)
                else:
                    res = link.push(data, path, lambda phase, d, t: progress(
                        d // 2 if phase != 'thread' else len(data) // 2 + d // 2, len(data)))
                    skipped = res.get('resumed', 0)
                note = f', resumed after {skipped} bytes' if skipped else ''
                self.fs_result(target, op, True, f'{len(data)} bytes written to {path} (CRC verified{note})',
                               path=path)
            elif op == 'download':
                data = ot_cli.fs_download(cli, address, path,
                                          lambda d, t: self.fs_progress(target, op, d, t))
                pathlib.Path(args['local']).write_bytes(data)
                self.fs_result(target, op, True, f'{len(data)} bytes saved to {args["local"]}', path=path)
            else:
                raise ValueError(f'unknown file operation {op!r}')
        except (ot_cli.OtError, TimeoutError, OSError, ValueError, KeyError) as exc:
            self.fs_result(target, op, False, str(exc), path=path)

    def fw_update_node(self, target, image_path, force):
        """
        Firmware update of a member over Thread: image -> /fw/update.bin on the member
        (through the gateway's SD card and 'norlog fs push', or chunk by chunk without
        gateway SD card), then POST fw?op=install; the member's loader installs it.
        """
        def status(state, message, progress=None):
            self.flash_status(state, message, progress, target=target)

        try:
            path = pathlib.Path(image_path)
            if not path.is_file():
                raise ValueError(f'Image not found: {image_path}')
            image = path.read_bytes()
            info = smp_serial.image_info(image)
            link = self.link(target)
            if link.is_local:
                raise ValueError('Use the serial flash for the gateway')
            status('start', f'{path.name}: version {info["version"]}, {len(image) // 1024} KB -> {target}')

            fw = link.fw_status()
            status('loader', f'Node runs {fw.get("running", "?")}, auto update {"on" if fw.get("auto") else "off"}')
            if fw.get('running') == info['version'] and not force:
                status('done', 'This version is already installed, nothing to do', 100)
                return

            self.image_to_node(link, image, '/fw/update.bin', status)
            link.fw_install()
            status('done', 'Installing: the node reboots into its loader and starts the new firmware '
                           '(about 1 min, check the version with "Read info")', 100)
        except (ot_cli.OtError, TimeoutError, OSError, ValueError, smp_serial.SmpError) as exc:
            status('error', str(exc))

    def image_to_node(self, link, image, remote, status, share_to=95):
        """
        Write an image to a file on a member: through the gateway's SD card and
        'norlog fs push', or chunk by chunk without gateway SD card.
        """
        last = [0.0]
        to_gw = share_to * 30 // 95

        def progress(share_from, share_to, label):
            meter = RateMeter()

            def cb(done, total):
                now = time.monotonic()
                rate = meter.update(done)
                if now - last[0] >= 1.0 or done >= total:
                    last[0] = now
                    pct = share_from + (share_to - share_from) * done // max(total, 1)
                    text = f'{label}: {done // 1024}/{total // 1024} KB, {rate:.1f} KB/s'
                    if done >= total:
                        text += f' (average {meter.average():.1f} KB/s)'
                    status('upload', text, pct)
            return cb

        if link.has_gateway_sd():
            to_gateway = progress(0, to_gw, 'PC -> gateway SD')
            over_thread = progress(to_gw, share_to, 'Gateway -> node over Thread')
            def cb(phase, done, total):
                if phase == 'cached':
                    status('upload', 'Image already on the gateway SD card', to_gw)
                elif phase == 'gateway':
                    to_gateway(done, total)
                else:
                    over_thread(done, total)

            res = link.push(image, remote, cb, tmp=self.GATEWAY_XFER_FILE, keep=True)
            resumed = f', resumed after {res["resumed"] // 1024} KB' if res.get('resumed') else ''
            status('upload', f'Node has the image ({res.get("seconds", "?")} s, CRC {res.get("crc")}'
                             f'{resumed})', share_to)
        else:
            status('upload', 'Gateway without SD card: sending directly (slower)', 0)
            link.fs_upload(image, remote, progress(0, share_to, 'PC -> node over Thread'))

    LOADER_SLOT_SIZE = 144 * 1024     # slot1 (norlog_flash_layout.dtsi)

    def loader_update(self, target, image_path):
        """
        Install a new norlog_loader without SWD (firmware >= 0.4.42): signed loader image
        -> /fw/loader.bin on the SD card of the gateway or a member, then the app writes it
        to slot1 ('norlog fw loader' / POST fw?op=loader). No reboot; if it fails, only
        the loader is invalid and the app keeps running: try again.
        """
        def status(state, message, progress=None):
            self.flash_status(state, message, progress, target=target)

        try:
            path = pathlib.Path(image_path)
            if not path.is_file():
                raise ValueError(f'Loader image not found: {image_path}')
            image = path.read_bytes()
            info = smp_serial.image_info(image)
            if len(image) > self.LOADER_SLOT_SIZE:
                raise ValueError(f'{path.name} has {len(image) // 1024} KB, slot1 holds '
                                 f'{self.LOADER_SLOT_SIZE // 1024} KB: an app image instead of '
                                 f'build/norlog_loader/zephyr/zephyr.signed.bin?')
            status('start', f'Loader {path.name}: version {info["version"]}, {len(image) // 1024} KB -> {target}')

            link = self.link(target)
            fw = link.fw_status()
            if link.is_local:
                status('loader', f'Gateway loader {fw.get("loader") or "?"}')
                if not self.has_sd(link):
                    raise ValueError(f'{link.port}: no SD card mounted')
                link.fs_op('mkdir', '/fw')
                link.fs_upload(image, ot_cli.LOADER_FILE,
                               lambda d, t: status('upload', f'PC -> gateway SD: {d // 1024}/'
                                                             f'{t // 1024} KB', 80 * d // max(t, 1)))
                status('upload', 'Writing the loader to slot1 ...', 85)
            else:
                if 'loader' not in fw:
                    raise ValueError(f'{target} runs {fw.get("running", "?")}: firmware >= 0.4.42 '
                                     f'required to install the loader')
                status('loader', f'Node loader {fw.get("loader") or "?"}')
                self.image_to_node(link, image, ot_cli.LOADER_FILE, status, share_to=85)
                status('upload', 'Writing the loader to slot1 ...', 90)
            fw = link.fw_loader()
            same = fw.get('loader_state') == 'same'
            status('done', f'Loader {fw.get("loader") or info["version"]} '
                           f'{"was already installed" if same else "installed and verified"}', 100)
        except (ot_cli.OtError, TimeoutError, OSError, ValueError, smp_serial.SmpError) as exc:
            status('error', str(exc))

    def flash_status(self, state, message='', progress=None, **extra):
        payload = {'state': state, 'message': message}
        if progress is not None:
            payload['progress'] = progress
        payload.update(extra)
        self.to_gui('flash_status', payload)

    def flash(self, image_path, force, target=None):
        """Firmware update of a norlog at a serial port over its loader (MCUmgr/SMP)."""
        port = self.port_of(target)
        key = port.key
        path = pathlib.Path(image_path)
        if not path.is_file():
            raise ValueError(f'Image not found: {image_path}')
        image = path.read_bytes()
        info = smp_serial.image_info(image)

        def flash_status(state, message='', progress=None):
            self.flash_status(state, message, progress, target=key)
        flash_status('start', f'{port.name}: {path.name}: version {info["version"]}, {info["size"] // 1024} KB')

        smp = smp_serial.SmpSerial(port.ser, text_callback=lambda line: self.console(f'[{port.name}] {line}'))
        others = [p for p in self.open_ports() if p is not port]

        def cancel():
            for p in others:        # the other ports keep running (live data)
                try:
                    p.poll()
                except (serial.SerialException, OSError):
                    pass
            return self.check_commands(during_flash=True)
        port.reader.reset()
        try:
            flash_status('loader', "Rebooting into the loader ('norlog dfu') ...")
            if not smp.enter_loader(timeout=20.0, cancel=cancel):
                raise smp_serial.SmpError('Loader does not respond')

            images = smp.image_state()
            slot0 = next((i for i in images if i.get('image', 0) == 0 and i.get('slot', 0) == 0), {})
            flash_status('loader', f'Loader ready, installed version: {slot0.get("version", "-")}')

            if slot0.get('hash') == info['hash'] and not force:
                smp.reset()
                flash_status('done', 'Image already installed, nothing to do', progress=100)
                return

            last = [0.0]
            meter = RateMeter()

            def progress(off, size):
                now = time.monotonic()
                rate = meter.update(off)    # first call: after erasing slot 0
                if now - last[0] >= 0.5 or off >= size:
                    last[0] = now
                    flash_status('upload', f'{off // 1024}/{size // 1024} KB, {rate:.1f} KB/s',
                                      progress=off * 100 // size)

            flash_status('upload', 'Erasing slot 0 (about 20 s) ...', progress=0)
            smp.upload(image, progress=progress, cancel=cancel)
            images = smp.image_state()
            slot0 = next((i for i in images if i.get('image', 0) == 0 and i.get('slot', 0) == 0), {})
            smp.reset()
            flash_status('done', f'Installed version {slot0.get("version", "?")}, rebooting '
                                      f'(upload average {meter.average():.1f} KB/s)', progress=100)
        except smp_serial.SmpCancelled:
            flash_status('cancelled', 'Cancelled. The loader restarts the app after 5 min '
                                           '(or press RESET).')
        except (smp_serial.SmpError, TimeoutError) as exc:
            flash_status('error', str(exc))
        finally:
            port.reader.reset()


def start(device_info, config=None, dataqueue=None, datainqueue=None, statusqueue=None):
    funcname = __name__ + '.start():'
    pdconfig = DeviceCustomConfig.model_validate(config)
    gw = _Gateway(device_info, pdconfig, dataqueue, datainqueue, statusqueue)

    if not configured_ports(pdconfig):
        gw.result('start', False, 'No serial port configured: right click on a port in the device list, "Connect"')
    gw.update_ports(force_scan=True)
    names = ', '.join(p.name for p in gw.open_ports())
    logger.info(funcname + f'Opened {names or "no port"}')
    try:
        gw.read_status()
    except (ot_cli.OtError, TimeoutError, ValueError) as exc:
        logger.debug(funcname + f'Status not read: {exc}')
    gw.result('start', True, f'Connected to {names}' if names else 'Running, no serial port open')
    t_status = time.monotonic()
    t_info = None                   # first info read right after the first status

    try:
        while not gw.stop_requested:
            gw.check_commands()
            if gw.stop_requested:
                break
            gw.poll_ports()
            try:
                if gw.update_ports():
                    gw.read_status()
            except (ot_cli.OtError, TimeoutError, ValueError) as exc:
                logger.debug(funcname + f'Port update: {exc}')

            interval = gw.config.status_interval_s
            if interval > 0 and time.monotonic() - t_status >= interval:
                t_status = time.monotonic()
                try:
                    gw.read_status()
                except (ot_cli.OtError, TimeoutError, ValueError) as exc:
                    logger.debug(funcname + f'Status poll failed: {exc}')

            interval = gw.config.info_interval_s
            if interval > 0 and (t_info is None or time.monotonic() - t_info >= interval):
                t_info = time.monotonic()
                try:
                    gw.query_info('all', report=False)
                except (ot_cli.OtError, TimeoutError, ValueError) as exc:
                    logger.debug(funcname + f'Info poll failed: {exc}')
            if not gw.open_ports():
                time.sleep(0.05)    # nothing to read: do not spin
    finally:
        gw.close_ports()
        logger.info(funcname + 'Stopped')


# --------------------------------------------------------------------------
# GUI
# --------------------------------------------------------------------------

class RedvyprDeviceWidget(RedvyprdevicewidgetSimple):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.cfg = self.device.custom_config
        if not self.cfg.ports and self.cfg.comport:
            # Older configuration with one gateway port: the first entry of the port list
            self.cfg.ports = [PortConfig(port=self.cfg.comport, role='gateway')]
            self.cfg.comport = ''
        self.run_widgets = []       # only enabled while the thread is running
        self.settings_dialogs = {}  # device key -> open DeviceSettingsDialog
        self.last_scan = []         # ports.scan() of this GUI (also while the thread is stopped)
        self.port_status = {}       # port name -> Thread status (thread running)
        self.gateways = {}          # Thread network -> port of its active gateway

        self.tabs = QtWidgets.QTabWidget()
        # Scroll areas: otherwise the highest tab sets the minimum height of the redvypr main window,
        # which then reaches under the taskbar on small or scaled screens
        scroll = DeviceSettingsDialog._scrollable
        self.live_dialog = None
        self.device_live_dialogs = {}   # hwid -> LiveSubscriptionsDialog of one device
        # Devices without scroll area: the table scrolls itself (horizontal scrollbar always visible)
        self.tabs.addTab(self._build_devices_tab(), 'Devices')
        # Live data over Thread ('#NLD')
        self.live_tab = LiveDataTab(self)
        self.tabs.addTab(self.live_tab, 'Live data')
        self.datafiles_tab = DatafilesTab(self)
        self.tabs.addTab(self.datafiles_tab, 'Datafiles')
        self.tabs.addTab(self._build_console_tab(), 'Console')
        self.tabs.addTab(scroll(self._build_thread_tab()), 'Thread network')
        self.live_status = {}       # hwid -> last 'norlog pub json' status of the device
        self.save_dialog = None
        self.save_was_running = False   # gateway thread: start the save channels when it starts
        self.layout.addWidget(self._build_port_row())
        self.layout.addWidget(self.tabs)

        self.device.new_data.connect(self.on_new_data)       # published data ('#NLD')
        self.status_timer = QtCore.QTimer()                  # messages of the device thread
        self.status_timer.timeout.connect(self.read_statusqueue)
        self.status_timer.start(100)
        self.run_timer = QtCore.QTimer()
        self.run_timer.timeout.connect(self.update_run_state)
        self.run_timer.start(500)
        # Port search: the ports found appear in the device list also while the thread is stopped
        self.port_timer = QtCore.QTimer()
        self.port_timer.timeout.connect(self.scan_ports)
        self.port_timer.start(3000)
        self.scan_ports()

    # --- port ---

    def _build_port_row(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QHBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        self.baud_edit = QtWidgets.QSpinBox()
        self.baud_edit.setRange(1200, 3000000)
        self.baud_edit.setValue(self.cfg.baud)
        self.baud_edit.setToolTip('Baud rate of the norlog shell UART (all ports)')
        self.baud_edit.valueChanged.connect(lambda v: setattr(self.cfg, 'baud', v))
        lay.addWidget(QtWidgets.QLabel('Baud'))
        lay.addWidget(self.baud_edit)
        self.show_all_ports = QtWidgets.QCheckBox('All serial ports')
        self.show_all_ports.setToolTip('Show also serial ports that do not look like a norlog (USB vendor '
                                       'Nordic/Zephyr). They are never opened unless you connect them.')
        self.show_all_ports.setChecked(self.cfg.ports_show_all)
        self.show_all_ports.toggled.connect(self.show_all_ports_changed)
        lay.addWidget(self.show_all_ports)
        # Can be changed while running (sent to the device thread)
        self.publish_raw = QtWidgets.QCheckBox('Publish raw data')
        self.publish_raw.setToolTip('Publish also the console lines, command results, Thread status with '
                                    'device list and transfer status of the gateway as redvypr data '
                                    '(otherwise only for this window)')
        self.publish_raw.setChecked(self.cfg.publish_raw_data)
        self.publish_raw.toggled.connect(self.publish_raw_changed)
        lay.addWidget(self.publish_raw)
        self.save_data = QtWidgets.QCheckBox('Save data')
        self.save_data.setToolTip('Save the live data packets of the Thread network (#NLD) into the channels '
                                  'of the options (gear button), e.g. an SQLite file')
        self.save_data.setChecked(self.cfg.save_data)
        self.save_data.toggled.connect(self.save_data_changed)
        lay.addWidget(self.save_data)
        self.save_options = QtWidgets.QToolButton()
        self.save_options.setIcon(qtawesome.icon(iconnames['settings']))
        self.save_options.setToolTip('Options of "Save data": channels (SQLite, ...), files, packet types')
        self.save_options.clicked.connect(self.open_save_options)
        lay.addWidget(self.save_options)
        lay.addStretch(1)
        # Disabled while the thread is running (handled by the base class)
        self.config_widgets.extend([self.baud_edit])
        return w

    def ports_in_use(self):
        """Serial ports configured in the other devices of this redvypr (not opened to test them)."""
        used = set()
        rv = getattr(self.device, 'redvypr', None)
        for d in getattr(rv, 'devices', None) or []:
            dev = d.get('device')
            cfg = getattr(dev, 'custom_config', None)
            if dev is None or dev is self.device or cfg is None:
                continue
            for name in ('comport', 'node_comport', 'port', 'serial_port'):
                value = getattr(cfg, name, None)
                if isinstance(value, str) and value:
                    used.add(value)
            for pc in getattr(cfg, 'ports', None) or []:     # another norlog gateway
                if getattr(pc, 'connect', False) and getattr(pc, 'port', ''):
                    used.add(pc.port)
        return used

    def scan_ports(self):
        """Search the serial ports; while the thread is stopped the device list shows them."""
        try:
            self.last_scan = ports.scan()
        except Exception as exc:
            logger.debug(f'Port search failed: {exc}')
            return
        _rows, by_name = ports.match(configured_ports(self.cfg), self.last_scan)
        for name, pc in by_name.items():
            if pc.port != name:
                pc.port = name          # found again by its USB serial number under another name
        if not self.device.get_thread_status()['thread_running']:
            self.show_devices(self.offline_devices())

    def offline_devices(self):
        """Device list without the thread: the configured and the found serial ports."""
        rows, _by_name = ports.match(configured_ports(self.cfg), self.last_scan)
        entries = []
        for r in rows:
            pc, found = r['config'], r['found']
            if pc is None and not self.cfg.ports_show_all and not ports.looks_like_norlog(found or {}):
                continue
            state = device_list.PORT_GONE if pc is not None and found is None else device_list.PORT_CLOSED
            e = device_list.port_entry(r['name'], state, pc.role if pc is not None else 'auto',
                                       pc.hwid if pc is not None and pc.hwid else None,
                                       (found or {}).get('description', ''))
            e['configured'] = pc is not None
            e['connect'] = pc.connect if pc is not None else False
            entries.append(e)
        return entries

    def port_config(self, name, create=False):
        """PortConfig of the port name (found again by USB serial number); create: add it."""
        _rows, by_name = ports.match(self.cfg.ports, self.last_scan)
        pc = by_name.get(name)
        if pc is None and create:
            found = next((f for f in self.last_scan if f['name'] == name), {})
            pc = PortConfig(port=name, usb_sn=found.get('usb_sn', ''))
            self.cfg.ports.append(pc)
        return pc

    def ports_changed(self):
        """The port list of the configuration changed: to the thread, or show it."""
        if self.device.get_thread_status()['thread_running']:
            self.send_config()
        else:
            self.show_devices(self.offline_devices())

    def port_connect(self, name, connect):
        if connect:
            used = self.ports_in_use()
            if name in used and QtWidgets.QMessageBox.question(
                    self, 'Connect port', f'{name} is configured in another device of this redvypr. '
                                          f'Connect it here anyway?') != QtWidgets.QMessageBox.StandardButton.Yes:
                return
        pc = self.port_config(name, create=connect)
        if pc is None:
            return
        pc.connect = bool(connect)
        self.ports_changed()

    def port_set_role(self, name, role):
        pc = self.port_config(name, create=True)
        pc.role = role
        self.ports_changed()

    def port_forget(self, name):
        pc = self.port_config(name)
        if pc is not None:
            self.cfg.ports = [x for x in self.cfg.ports if x is not pc]
            self.ports_changed()

    def show_all_ports_changed(self, checked):
        self.cfg.ports_show_all = bool(checked)
        self.ports_changed()

    def publish_raw_changed(self, checked):
        self.cfg.publish_raw_data = bool(checked)
        if self.device.get_thread_status()['thread_running']:
            self.device.thread_command('config', {'config': self.cfg.model_dump()})

    # --- devices ---

    # Link details and firmware at the right end: useful, but not needed at first glance.
    # 'Connection' is the tree column: the way to the device. Serial ports at the top level, the
    # members of a gateway below it ('thread'; later other kinds of links the same way).
    DEVICE_COLUMNS = ['Connection', '', 'HW ID', 'SN', 'Description', 'Location', 'Setup', 'Port', 'RLOC16',
                      'Ext. MAC', 'Role',
                      'Thread role', 'Link', 'Quality',
                      'Battery', 'Board temp [C]', 'nRF temp [C]', 'GNSS', 'Clock', 'Info age [s]',
                      'RSSI avg/last [dBm]', 'LQ in/out', 'Path cost', 'Seen [s]', 'Packets', 'Firmware']

    QUALITY_COLORS = {
        device_list.QUALITY_GOOD: '#7bc96f',
        device_list.QUALITY_FAIR: '#f2c14e',
        device_list.QUALITY_POOR: '#e8743b',
        device_list.QUALITY_NONE: '#d64545',
    }

    @staticmethod
    def board_temp_warning(info):
        """Text if the board temperature (ADC) is implausible compared with the nRF chip, else ''."""
        info = info or {}
        adc, nrf = info.get('board_temp_c'), info.get('nrf_temp_c')
        text = ''
        if adc is not None and nrf is not None and abs(adc - nrf) > 15:
            text = (f"Board temperature {adc:.1f} C differs from the nRF chip ({nrf:.1f} C): the ADC is "
                    f"probably misconfigured (firmware >= 0.4.7 resets it).")
        if info.get('adc_resets'):
            text += (' ' if text else '') + (f"ADC reset {info['adc_resets']} time(s) since the start because of "
                                             f"an implausible board temperature.")
        return text

    @staticmethod
    def gnss_position(info, altitude=True):
        """'lat, lon[, alt m]' of the last fix (firmware >= 0.4.11), '' without position."""
        st = (info or {}).get('gnss')
        if not isinstance(st, dict) or st.get('lat') is None or st.get('lon') is None:
            return ''
        text = f"{st['lat']:.6f}, {st['lon']:.6f}"
        if altitude and st.get('alt') is not None:
            text += f", {st['alt']:.1f} m"
        return text

    @staticmethod
    def fmt_gnss(info):
        """(text, quality color key, tooltip) of the GNSS reception (firmware >= 0.4.10)."""
        info = info or {}
        receiver = (info.get('hw') or {}).get('gnss') or ''
        st = info.get('gnss')
        if not isinstance(st, dict):
            if not receiver:
                return '', None, ''
            return 'no status', None, f'{receiver}: no reception status (firmware >= 0.4.10, "norlog gnss")'
        used, view, trk = st.get('used', 0), st.get('view', 0), st.get('trk', 0)
        tip = (f"{receiver}: {'fix' if st.get('fix') else 'no fix'}, satellites used {used}, in view {view}, "
               f"received {trk}, best signal {st.get('cno', 0)} dB-Hz (good > 35, weak < 25), "
               f"last message {st.get('age', '?')} s ago")
        pos = RedvyprDeviceWidget.gnss_position(info)
        if pos:
            tip += f"\nPosition: {pos} (right click: copy)"
        if st.get('age') is not None and st['age'] > 10:
            return 'no data', device_list.QUALITY_NONE, tip + '\nNo NMEA data from the receiver for > 10 s'
        if st.get('fix'):
            return f'fix, {used} sat.', device_list.QUALITY_GOOD, tip
        if trk > 0:
            return f'no fix, {trk}/{view} sat.', device_list.QUALITY_FAIR, tip
        return 'no satellites', device_list.QUALITY_NONE, tip + '\nAntenna connected? Free view of the sky?'

    @staticmethod
    def fem_stuck(radio):
        """TX_EN (almost) always HIGH: the PA of the front end hangs in transmit mode."""
        fem = (radio or {}).get('fem') or {}
        return fem.get('tx') is not None and fem['tx'] >= 90

    def _build_devices_tab(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        row = QtWidgets.QHBoxLayout()
        refresh = QtWidgets.QPushButton('Refresh')
        refresh.setToolTip('Read the Thread status and the info (battery, temperature, firmware) of all devices')
        refresh.clicked.connect(lambda: self.device.thread_command('refresh', {}))
        info_sel = QtWidgets.QPushButton('Read info (selected)')
        info_sel.clicked.connect(self.read_info_selected)
        self.info_interval = QtWidgets.QSpinBox()
        self.info_interval.setRange(0, 3600)
        self.info_interval.setSuffix(' s')
        self.info_interval.setSpecialValueText('off')
        self.info_interval.setToolTip('Interval for reading the info of all devices (CoAP /info), 0 = off')
        self.info_interval.setValue(int(self.cfg.info_interval_s))
        self.info_interval.valueChanged.connect(self.info_interval_changed)
        self.devices_info = QtWidgets.QLabel('No data yet (refreshed with the Thread status)')
        row.addWidget(refresh)
        row.addWidget(info_sel)
        row.addWidget(QtWidgets.QLabel('Auto info'))
        row.addWidget(self.info_interval)
        row.addWidget(self.devices_info, 1)
        self.current_devices = []
        self.collapsed = set()      # keys of the serial entries whose members are hidden
        self.devices_table = QtWidgets.QTreeWidget()
        self.devices_table.setColumnCount(len(self.DEVICE_COLUMNS))
        self.devices_table.setHeaderLabels(self.DEVICE_COLUMNS)
        self.devices_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.devices_table.header().setStretchLastSection(True)
        self.devices_table.setRootIsDecorated(True)
        self.devices_table.setUniformRowHeights(True)
        self.devices_table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.devices_table.itemChanged.connect(self.device_item_changed)
        self.devices_table.itemCollapsed.connect(lambda item: self.collapsed.add(self._item_key(item)))
        self.devices_table.itemExpanded.connect(lambda item: self.collapsed.discard(self._item_key(item)))
        header = self.devices_table.header()
        header.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self.devices_header_menu)
        header.setToolTip('Right click: show or hide columns')
        self.apply_hidden_columns()
        legend = QtWidgets.QLabel('Serial ports at the top level (right click: connect, role auto / gateway / '
                                  'node), the members of the Thread network below their gateway. '
                                  'Quality: Thread links from link quality (0-3) and average RSSI '
                                  '(good >= -70 dBm, fair >= -85 dBm); multi-hop routers from the path '
                                  'cost (good <= 3, fair <= 6, 16 = unreachable); serial = data from the port within 30 s.')
        legend.setWordWrap(True)
        legend.setStyleSheet('color: gray;')
        self.devices_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.devices_table.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.devices_table.customContextMenuRequested.connect(self.devices_context_menu)
        lay.addLayout(row)
        lay.addWidget(self.devices_table, 1)
        lay.addWidget(legend)
        self.run_widgets.extend([refresh, info_sel])
        return w

    def apply_hidden_columns(self):
        hidden = set(self.cfg.devices_hidden_columns)
        for col, name in enumerate(self.DEVICE_COLUMNS):
            if name and name != 'Connection':   # the tree column stays
                self.devices_table.setColumnHidden(col, name in hidden)

    def devices_header_menu(self, point):
        """Right click on the header of the device table: show or hide columns."""
        menu = QtWidgets.QMenu(self)
        hidden = set(self.cfg.devices_hidden_columns)
        for name in self.DEVICE_COLUMNS:
            if not name or name == 'Connection':
                continue
            act = menu.addAction(name)
            act.setCheckable(True)
            act.setChecked(name not in hidden)
            act.toggled.connect(lambda on, n=name: self.set_column_visible(n, on))
        menu.addSeparator()
        menu.addAction('Show all columns', lambda: self.set_hidden_columns([]))
        menu.exec(self.devices_table.header().mapToGlobal(point))

    def set_column_visible(self, name, visible):
        hidden = [n for n in self.cfg.devices_hidden_columns if n != name]
        if not visible:
            hidden.append(name)
        self.set_hidden_columns(hidden)

    def set_hidden_columns(self, hidden):
        self.cfg.devices_hidden_columns = list(hidden)
        self.apply_hidden_columns()
        self.send_config()

    def info_interval_changed(self, value):
        self.cfg.info_interval_s = float(value)
        if self.device.get_thread_status()['thread_running']:
            self.device.thread_command('config', {'config': self.cfg.model_dump()})

    @staticmethod
    def _device_key(d):
        return d.get('key', '')

    @classmethod
    def device_key(cls, d):
        """Key of a device (device_list: hardware ID, 'port:<port>' or 'rloc:<RLOC16>@<port>')."""
        return cls._device_key(d) or d.get('id', '')

    @staticmethod
    def _item_key(item):
        return item.data(0, QtCore.Qt.ItemDataRole.UserRole + 1) or ''

    def _item_device(self, item):
        i = item.data(0, QtCore.Qt.ItemDataRole.UserRole) if item is not None else None
        return self.current_devices[i] if isinstance(i, int) and i < len(self.current_devices) else {}

    @staticmethod
    def is_reachable(d):
        """An open serial port or a Thread member: commands can be sent to it."""
        return d.get('port_state') == device_list.PORT_OPEN or d.get('connection') == device_list.CONNECTION_THREAD

    def _settings_button(self, d):
        btn = QtWidgets.QPushButton()
        btn.setIcon(qtawesome.icon(iconnames['settings']))
        btn.setToolTip('Settings and firmware update of this device')
        btn.setFlat(True)
        key = self.device_key(d)
        btn.clicked.connect(lambda checked=False, k=key: self.open_settings(k))
        return btn

    def _row_buttons(self, d):
        """First column: settings and live data subscriptions of the device."""
        w = QtWidgets.QWidget()
        lay = QtWidgets.QHBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        btn = self._settings_button(d)
        btn.setEnabled(self.is_reachable(d))
        lay.addWidget(btn)
        sub = QtWidgets.QPushButton('Subscribe')
        hwid = d.get('hwid')
        sub.setEnabled(bool(hwid) and self.is_reachable(d))
        sub.setToolTip('Packet types this device sends live (norlog pub, firmware >= 0.4.32)' if hwid
                       else 'Hardware ID not known yet (Refresh)')
        sub.clicked.connect(lambda checked=False, h=hwid: self.open_device_subscriptions(h))
        lay.addWidget(sub)
        return w

    def open_settings(self, key):
        dlg = self.settings_dialogs.get(key)
        if dlg is None:
            dlg = DeviceSettingsDialog(self, key)
            dlg.finished.connect(lambda _r, k=key: self.settings_dialogs.pop(k, None))
            self.settings_dialogs[key] = dlg
        entry = next((d for d in self.current_devices if self.device_key(d) == key), None)
        if entry is not None:
            dlg.update_entry(entry)
        dlg.update_run_state(self.device.get_thread_status()['thread_running'])
        if dlg.running and not dlg.props_loaded:
            dlg.read_props()
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def serial_dialogs(self):
        """Open settings dialogs of devices connected via serial (the flash target)."""
        return [dlg for dlg in self.settings_dialogs.values() if dlg.is_serial()]

    def device_item_changed(self, item, column):
        """Checkbox of a serial port in the device list: connect or disconnect the port."""
        if column != 0 or not (item.flags() & QtCore.Qt.ItemFlag.ItemIsUserCheckable):
            return
        device = self._item_device(item)
        if device.get('connection') != device_list.CONNECTION_SERIAL or not device.get('port'):
            return
        self.port_connect(device['port'], item.checkState(0) == QtCore.Qt.CheckState.Checked)
        QtCore.QTimer.singleShot(0, lambda: self.show_devices(self.current_devices))     # shows what happened

    def devices_context_menu(self, point):
        """Right click in the device list: serial port (connect, role), copy the GNSS position or the cell."""
        item = self.devices_table.itemAt(point)
        if item is None:
            return
        col = self.devices_table.columnAt(point.x())
        device = self._item_device(item)
        info = device.get('info') or {}
        menu = QtWidgets.QMenu(self)
        clipboard = QtWidgets.QApplication.clipboard()
        if device.get('connection') == device_list.CONNECTION_SERIAL and device.get('port'):
            name = device['port']
            pc = self.port_config(name)
            connected = pc is not None and pc.connect
            if connected:
                act = menu.addAction(f'Disconnect {name}')
                act.triggered.connect(lambda: self.port_connect(name, False))
            else:
                act = menu.addAction(f'Connect {name}')
                act.setToolTip('Open the port now and whenever it is found')
                act.triggered.connect(lambda: self.port_connect(name, True))
            role_menu = menu.addMenu('Role')
            texts = {'auto': 'auto: may become the gateway of its network',
                     'gateway': 'gateway: preferred gateway',
                     'node': 'node: only this device, never the way into the network'}
            for role in device_list.PORT_ROLES:
                act = role_menu.addAction(texts[role])
                act.setCheckable(True)
                act.setChecked((pc.role if pc is not None else 'auto') == role)
                act.triggered.connect(lambda _c=False, r=role: self.port_set_role(name, r))
            act = menu.addAction(f'Remove {name} from the configuration')
            act.setEnabled(pc is not None)
            act.triggered.connect(lambda: self.port_forget(name))
            menu.addSeparator()
        pos = self.gnss_position(info, altitude=False)
        pos_alt = self.gnss_position(info)
        act = menu.addAction(f'Copy GNSS position ({pos})' if pos else 'Copy GNSS position (no fix)')
        act.setEnabled(bool(pos))
        act.triggered.connect(lambda: clipboard.setText(pos))
        act = menu.addAction('Copy GNSS position with altitude')
        act.setEnabled(bool(pos_alt))
        act.triggered.connect(lambda: clipboard.setText(pos_alt))
        menu.addSeparator()
        text = item.text(col) if col >= 0 else ''
        act = menu.addAction('Copy cell')
        act.triggered.connect(lambda: clipboard.setText(text))
        tip = item.toolTip(col) if col >= 0 else ''
        act = menu.addAction('Copy tooltip')
        act.setEnabled(bool(tip))
        act.triggered.connect(lambda: clipboard.setText(tip))
        menu.exec(self.devices_table.viewport().mapToGlobal(point))

    def selected_devices(self):
        return [d for d in (self._item_device(i) for i in self.devices_table.selectedItems()) if d]

    def read_info_selected(self):
        keys = [self._device_key(d) for d in self.selected_devices() if self.is_reachable(d)]
        keys = [k for k in keys if k]
        if keys:
            self.device.thread_command('read_device_info', {'targets': keys})

    @staticmethod
    def _fmt_battery(d):
        if d.get('battery_mv') is None:
            return ''
        text = f"{d['battery_mv'] / 1000:.2f} V"
        if d.get('battery_soc') is not None:
            text += f" {d['battery_soc']} %"
        ma = d.get('battery_current_ma')
        if ma is not None:
            # firmware: positive current = charging, "charging" from the current direction
            text += f", {'chg' if d.get('battery_charging') else 'dischg'} {abs(ma)} mA"
        elif d.get('battery_charging'):
            text += ', chg'
        return text

    @staticmethod
    def _short(text, n=32):
        """Long property texts shortened for the table (full text as tooltip)."""
        return text if len(text) <= n else text[:n - 1] + '\u2026'

    @staticmethod
    def _fmt_pair(a, b):
        if a is None and b is None:
            return ''
        return f"{'' if a is None else a} / {'' if b is None else b}"

    @staticmethod
    def _fmt_rtc(info):
        """RTC compared with the system clock (firmware >= 0.4.8), text or ''."""
        rtc = (info or {}).get('rtc') or {}
        if rtc.get('off_ms') is None:
            return ''
        return (f"System clock - RTC: {rtc['off_ms']:+d} ms (measured {rtc.get('chk_s', '?')} s ago at the second "
                f"change of the RTC; the system clock is set to the RTC every minute from 5 ms)")

    def _fmt_clock(self, d):
        """(text, quality color key, tooltip) of the Clock column: system clock of the device vs. this PC."""
        info = d.get('info') or {}
        if 'time' not in info:
            return '', None, ''
        rtc = info.get('rtc') or {}
        off = d.get('clock_offset_s')
        tol = d.get('clock_tolerance_s') or 2.0
        tip = (f"System clock of the device {info.get('time')} at the last info read "
               f"(RTC {'valid' if rtc.get('valid') else 'not valid'})")
        no_rtc = '' if rtc.get('present', True) else ', no RTC'
        if no_rtc:
            tip += '\nNo RTC chip: the time is lost at a restart'
        rtc_text = self._fmt_rtc(info)
        if rtc_text:
            tip += '\n' + rtc_text
        try:
            year_ok = info['time'][:4].isdigit() and int(info['time'][:4]) >= 2025
        except (TypeError, ValueError):
            year_ok = False
        if off is None or not year_ok:
            return 'not set' + no_rtc, device_list.QUALITY_NONE, tip + '\nSet it with "Set clock" in the settings'
        tip += f'\nOffset to this PC: {off:+.2f} s (uncertainty about ±{tol:.2f} s'
        tip += ')' if self._clock_has_ms_info(info) else ', firmware < 0.4.8 sends whole seconds)'
        if abs(off) <= tol:
            return 'ok' + no_rtc, device_list.QUALITY_GOOD, tip
        return (f'{off:+.1f} s' if abs(off) < 10 else f'{off:+.0f} s') + no_rtc, device_list.QUALITY_FAIR, tip

    @staticmethod
    def _clock_has_ms_info(info):
        return '.' in ((info or {}).get('time') or '')

    def _fmt_port(self, d):
        """(text, tooltip) of the Port column: serial port and its state, or the gateway port of a member."""
        if d.get('connection') == device_list.CONNECTION_THREAD:
            return (f"via {d['via']}" if d.get('via') else ''), ''
        state = d.get('port_state', '')
        text = d.get('port', '')
        if state and state != device_list.PORT_OPEN:
            text += f' ({state})'
        tip = d.get('port_description', '')
        if d.get('port_error'):
            tip += ('\n' if tip else '') + f"Error: {d['port_error']}"
        tl = d.get('thread_link')
        if tl:
            tip += ('\n' if tip else '') + (f"Also member of the Thread network via {tl.get('via')} "
                                             f"(RLOC16 {tl.get('rloc16')}, {tl.get('quality')})")
        return text, tip

    def show_devices(self, devices):
        selected = {d.get('key') for d in self.selected_devices()}
        self.current_devices = devices
        tree = self.devices_table
        tree.blockSignals(True)
        tree.clear()
        cols = self.DEVICE_COLUMNS
        stale_cols = [cols.index(c) for c in ('Firmware', 'Battery', 'Board temp [C]', 'nRF temp [C]', 'GNSS', 'Clock',
                                              'Info age [s]')]
        items = {}
        for index, d in enumerate(devices):
            serial_entry = d.get('connection') == device_list.CONNECTION_SERIAL
            # The way to the device: its serial port, or the kind of link through the gateway above
            if serial_entry:
                name = d.get('port') or d.get('id', '')
                name_tip = d.get('port_description', '')
            else:
                name = d.get('connection') or d.get('link') or ''
                name_tip = (f"{name} via {d.get('via') or '?'}"
                            + (f", {d['link']}" if d.get('link') else '')
                            + (f", Extended MAC {d['extaddr']}" if d.get('extaddr') else ''))
            seen = d.get('age_s')
            if seen is None:
                seen = d.get('last_data_s')
            port_text, port_tip = self._fmt_port(d)
            setup_text, setup_tip = adc_setups.device_setups_text((d.get('info') or {}).get('setup'))
            role = d.get('role', '')
            if serial_entry and d.get('port_role') and d['port_role'] != device_list.PORT_ROLE_AUTO:
                role += f" ({d['port_role']})"
            values = {
                '': '',
                'HW ID': d.get('hwid', ''),
                'Connection': name,
                'SN': d.get('sn', ''),
                'Description': self._short(d.get('desc', '')),
                'Location': self._short(d.get('loc', '')),
                'Setup': setup_text,
                'Port': port_text,
                'RLOC16': d.get('rloc16', ''),
                'Ext. MAC': d.get('extaddr', ''),
                'Role': role,
                'Thread role': d.get('thread_role', ''),
                'Link': d.get('link', ''),
                'Quality': d.get('quality', ''),
                'RSSI avg/last [dBm]': self._fmt_pair(d.get('rssi_avg'), d.get('rssi_last')),
                'LQ in/out': self._fmt_pair(d.get('lq_in'), d.get('lq_out')),
                'Path cost': '' if d.get('path_cost') is None else str(d['path_cost']),
                'Seen [s]': '' if seen is None else f'{seen:.0f}',
                'Packets': str(d.get('packets', 0) or ''),
                'Firmware': d.get('firmware') or ('error' if d.get('info_error') else ''),
                'Battery': self._fmt_battery(d),
                'Board temp [C]': '' if d.get('board_temp_c') is None else f"{d['board_temp_c']:.1f}",
                'nRF temp [C]': '' if (d.get('info') or {}).get('nrf_temp_c') is None
                else f"{d['info']['nrf_temp_c']:.1f}",
                'GNSS': self.fmt_gnss(d.get('info'))[0],
                'Clock': self._fmt_clock(d)[0],
                'Info age [s]': '' if d.get('info_age_s') is None else f"{d['info_age_s']:.0f}",
            }
            parent = items.get(d.get('parent')) if d.get('parent') else None
            item = QtWidgets.QTreeWidgetItem(parent if parent is not None else tree)
            if serial_entry and d.get('port'):
                # Checkbox at the left: connect the port (stored, opened whenever it is found)
                pc = self.port_config(d['port'])
                on = pc.connect if pc is not None else d.get('port_state') == device_list.PORT_OPEN
                item.setFlags(item.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(0, QtCore.Qt.CheckState.Checked if on else QtCore.Qt.CheckState.Unchecked)
            item.setData(0, QtCore.Qt.ItemDataRole.UserRole, index)
            item.setData(0, QtCore.Qt.ItemDataRole.UserRole + 1, d.get('key', ''))
            items[d.get('key')] = item
            closed = serial_entry and d.get('port_state') not in (None, device_list.PORT_OPEN)
            full_text = {cols.index('Description'): d.get('desc', ''), cols.index('Location'): d.get('loc', ''),
                         cols.index('Port'): port_tip, cols.index('Connection'): name_tip,
                         cols.index('Setup'): setup_tip}
            for col, text in enumerate(values[c] for c in cols):
                item.setText(col, str(text))
                if full_text.get(col) and full_text[col] != text:
                    item.setToolTip(col, full_text[col])
                if closed:
                    item.setForeground(col, QtGui.QColor('gray'))
                    continue
                if cols[col] == 'Quality' and d.get('quality') in self.QUALITY_COLORS:
                    item.setBackground(col, QtGui.QColor(self.QUALITY_COLORS[d['quality']]))
                if cols[col] == 'GNSS':
                    _text, quality, tip = self.fmt_gnss(d.get('info'))
                    if quality in self.QUALITY_COLORS:
                        item.setBackground(col, QtGui.QColor(self.QUALITY_COLORS[quality]))
                    item.setToolTip(col, tip)
                if cols[col] == 'Clock':
                    _text, quality, tip = self._fmt_clock(d)
                    if quality in self.QUALITY_COLORS:
                        item.setBackground(col, QtGui.QColor(self.QUALITY_COLORS[quality]))
                    item.setToolTip(col, tip)
                radio = (d.get('info') or {}).get('radio')
                if cols[col] == 'Quality' and self.fem_stuck(radio):
                    item.setText(col, f"{text} / PA stuck?")
                    item.setBackground(col, QtGui.QColor(self.QUALITY_COLORS[device_list.QUALITY_NONE]))
                    item.setToolTip(col, f"Front end: TX_EN {radio['fem']['tx']} % HIGH - the PA seems to hang in "
                                         f"transmit mode (reception only by leakage). Restart the device; "
                                         f"details in its settings (TX power).")
                if cols[col] == 'Board temp [C]':
                    warn = self.board_temp_warning(d.get('info'))
                    if warn:
                        item.setBackground(col, QtGui.QColor(self.QUALITY_COLORS[device_list.QUALITY_FAIR]))
                        item.setToolTip(col, warn)
                if col in stale_cols and d.get('info_error'):
                    # Last read failed: older values in gray, error as tooltip
                    item.setForeground(col, QtGui.QColor('gray'))
                    item.setToolTip(col, f"Last read failed: {d['info_error']}")
            if d.get('port_state') == device_list.PORT_ERROR:
                item.setBackground(cols.index('Port'), QtGui.QColor(self.QUALITY_COLORS[device_list.QUALITY_POOR]))
            buttons = self._row_buttons(d)
            tree.setItemWidget(item, cols.index(''), buttons)
            # Fixed row height: with uniform row heights Qt takes the height of the first row, which differs
            # with and without the widget (and changes with every rebuild of the tree)
            row_h = max(buttons.sizeHint().height(), tree.fontMetrics().height() + 8)
            item.setSizeHint(cols.index(''), QtCore.QSize(-1, row_h))
        for key, item in items.items():
            if item.childCount():
                item.setExpanded(key not in self.collapsed)
            if key in selected:
                item.setSelected(True)
        tree.blockSignals(False)
        for col in range(len(cols)):
            tree.resizeColumnToContents(col)
        # Settings dialogs: the key of a serial device changes from 'port:<port>' to its hardware ID
        for key, dlg in list(self.settings_dialogs.items()):
            entry = next((d for d in devices if self.device_key(d) == key), None)
            if entry is None and key.startswith('port:'):
                entry = next((d for d in devices if d.get('connection') == device_list.CONNECTION_SERIAL
                              and d.get('port') == key[5:] and d.get('hwid')), None)
                if entry is not None:
                    self.settings_dialogs[entry['key']] = self.settings_dialogs.pop(key)
                    dlg.key = entry['key']
            if entry is not None:
                dlg.update_entry(entry)
        n_open = sum(1 for d in devices if d.get('port_state') == device_list.PORT_OPEN)
        members = sum(1 for d in devices if d.get('connection') == device_list.CONNECTION_THREAD)
        self.devices_info.setText(f'{n_open} port(s) open, {members} member(s), updated {time.strftime("%H:%M:%S")}')
        self.update_port_combos(devices)
        # Datafiles: reachable devices appear in its tree (only when the devices changed)
        known = sorted((d['hwid'], d.get('sn') or '', d.get('desc') or '') for d in devices
                       if d.get('hwid') and self.is_reachable(d))
        if known != getattr(self, '_datafiles_known', None) and hasattr(self, 'datafiles_tab'):
            self._datafiles_known = known
            self.datafiles_tab.rebuild_tree()

    def update_port_combos(self, devices):
        """Port choice of the console and the Thread network tab: the open serial ports."""
        names = [d['port'] for d in devices if d.get('connection') == device_list.CONNECTION_SERIAL
                 and d.get('port_state') == device_list.PORT_OPEN]
        labels = {}
        for d in devices:
            if d.get('port') in names and d.get('connection') == device_list.CONNECTION_SERIAL:
                extra = ', '.join(x for x in (d.get('sn') and f"SN {d['sn']}", d.get('role')) if x)
                labels[d['port']] = f"{d['port']} ({extra})" if extra else d['port']
        for combo in (getattr(self, 'console_port', None), getattr(self, 'thread_port', None)):
            if combo is None:
                continue
            current = combo.currentData()
            if [combo.itemData(i) for i in range(combo.count())] == names and \
                    [combo.itemText(i) for i in range(combo.count())] == [labels[n] for n in names]:
                continue
            combo.blockSignals(True)
            combo.clear()
            for n in names:
                combo.addItem(labels[n], n)
            idx = combo.findData(current)
            if idx < 0 and self.gateways:
                idx = combo.findData(next(iter(self.gateways.values())))
            combo.setCurrentIndex(max(idx, 0))
            combo.blockSignals(False)
            if combo is getattr(self, 'thread_port', None):
                self.show_port_status()

    # --- console ---

    def _build_console_tab(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        self.console_text = QtWidgets.QPlainTextEdit()
        self.console_text.setReadOnly(True)
        self.console_text.setMaximumBlockCount(5000)
        font = self.console_text.font()
        font.setFamily('Consolas')
        self.console_text.setFont(font)
        row = QtWidgets.QHBoxLayout()
        self.console_port = QtWidgets.QComboBox()
        self.console_port.setToolTip('Serial port the command is sent to')
        self.console_port.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.console_input = QtWidgets.QLineEdit()
        self.console_input.setPlaceholderText('Shell command, e.g. "ot state" or "norlog fw status"')
        self.console_input.returnPressed.connect(self.send_console)
        send = QtWidgets.QPushButton('Send')
        send.clicked.connect(self.send_console)
        clear = QtWidgets.QPushButton('Clear')
        clear.clicked.connect(self.console_text.clear)
        row.addWidget(self.console_port)
        row.addWidget(self.console_input, 1)
        row.addWidget(send)
        row.addWidget(clear)
        lay.addWidget(self.console_text)
        lay.addLayout(row)
        self.run_widgets.extend([self.console_port, self.console_input, send])
        return w

    def send_console(self):
        text = self.console_input.text()
        if text:
            port = self.console_port.currentData()
            self.console_text.appendPlainText(f'{port or ""}> {text}')
            self.device.thread_command('send', {'text': text, 'port': port})
            self.console_input.clear()

    # --- Thread network ---

    def _build_thread_tab(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)

        form_box = QtWidgets.QGroupBox('Network parameters')
        form = QtWidgets.QFormLayout(form_box)
        self.net_name = QtWidgets.QLineEdit(self.cfg.network_name)
        self.net_name.textChanged.connect(lambda t: setattr(self.cfg, 'network_name', t))
        self.net_channel = QtWidgets.QSpinBox()
        self.net_channel.setRange(11, 26)
        self.net_channel.setValue(self.cfg.channel)
        self.net_channel.valueChanged.connect(lambda v: setattr(self.cfg, 'channel', v))
        self.net_panid = QtWidgets.QLineEdit(self.cfg.panid)
        self.net_panid.textChanged.connect(lambda t: setattr(self.cfg, 'panid', t))
        self.net_extpanid = QtWidgets.QLineEdit(self.cfg.extpanid)
        self.net_extpanid.setPlaceholderText('empty = random')
        self.net_extpanid.textChanged.connect(lambda t: setattr(self.cfg, 'extpanid', t))
        key_row = QtWidgets.QHBoxLayout()
        self.net_key = QtWidgets.QLineEdit(self.cfg.networkkey)
        self.net_key.setPlaceholderText('empty = random')
        self.net_key.setEchoMode(QtWidgets.QLineEdit.EchoMode.PasswordEchoOnEdit)
        self.net_key.textChanged.connect(lambda t: setattr(self.cfg, 'networkkey', t))
        gen_key = QtWidgets.QPushButton('Generate')
        gen_key.clicked.connect(self.generate_credentials)
        key_row.addWidget(self.net_key, 1)
        key_row.addWidget(gen_key)
        form.addRow('Network name', self.net_name)
        form.addRow('Channel', self.net_channel)
        form.addRow('PAN ID', self.net_panid)
        form.addRow('Ext. PAN ID', self.net_extpanid)
        form.addRow('Network key', key_row)
        import_btn = QtWidgets.QPushButton('Import autoexec.txt ...')
        import_btn.setToolTip('Take the network parameters (and the dataset for provisioning) from an '
                              'autoexec.txt, e.g. one exported here or from the SD card of a node')
        import_btn.clicked.connect(self.import_autoexec)
        import_row = QtWidgets.QHBoxLayout()
        import_row.addWidget(import_btn)
        import_row.addStretch(1)
        form.addRow('', import_row)

        port_row = QtWidgets.QHBoxLayout()
        self.thread_port = QtWidgets.QComboBox()
        self.thread_port.setToolTip('Serial port (norlog) that "Form network", "Make leader", "Read dataset" '
                                    'and the status below are about; default: the gateway')
        self.thread_port.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.thread_port.currentIndexChanged.connect(lambda _i: self.show_port_status())
        port_row.addWidget(QtWidgets.QLabel('Device at port'))
        port_row.addWidget(self.thread_port)
        port_row.addStretch(1)
        self.run_widgets.append(self.thread_port)

        btn_row = QtWidgets.QHBoxLayout()
        form_btn = QtWidgets.QPushButton('Form network')
        form_btn.clicked.connect(self.form_network)
        status_btn = QtWidgets.QPushButton('Read status')
        status_btn.clicked.connect(lambda: self.device.thread_command('ot_status', {}))
        leader_btn = QtWidgets.QPushButton('Make leader')
        leader_btn.setToolTip('The norlog at the chosen port becomes the leader of the Thread network (leader weight '
                              f'{ot_cli.LEADER_WEIGHT_PREFERRED}, the nodes have 64). The network is '
                              'interrupted shortly, RLOC16 addresses may change.')
        leader_btn.clicked.connect(self.make_leader)
        self.prefer_leader = QtWidgets.QCheckBox('Gateways prefer leader role')
        self.prefer_leader.setToolTip('While redvypr is connected: leader weight '
                                      f'{ot_cli.LEADER_WEIGHT_PREFERRED} also after a restart of the '
                                      'gateway, and the gateway becomes leader again if it is not '
                                      '(checked with the status, at most every 10 minutes)')
        self.prefer_leader.setChecked(self.cfg.prefer_leader)
        self.prefer_leader.toggled.connect(self.prefer_leader_changed)
        for b in (form_btn, status_btn, leader_btn):
            btn_row.addWidget(b)
        btn_row.addWidget(self.prefer_leader)
        btn_row.addStretch(1)
        self.run_widgets.extend([form_btn, status_btn, leader_btn])

        self.status_tree = QtWidgets.QTreeWidget()
        self.status_tree.setHeaderLabels(['Item', 'Value'])
        self.status_tree.setColumnWidth(0, 160)

        prov_box = QtWidgets.QGroupBox('Provision nodes (the dataset contains the network key)')
        prov = QtWidgets.QGridLayout(prov_box)
        self.dataset_label = QtWidgets.QLabel()
        read_ds = QtWidgets.QPushButton('Read dataset')
        read_ds.setToolTip('Read the active dataset of the norlog at the chosen port (above)')
        read_ds.clicked.connect(lambda: self.device.thread_command('dataset', {'port': self.thread_port.currentData()}))
        copy_ds = QtWidgets.QPushButton('Copy')
        copy_ds.clicked.connect(lambda: QtWidgets.QApplication.clipboard().setText(self.cfg.dataset_tlvs))
        self.node_port = QtWidgets.QComboBox()
        self.node_port.setEditable(True)
        self.node_port.currentTextChanged.connect(self.node_port_changed)
        node_refresh = QtWidgets.QPushButton('Refresh')
        node_refresh.clicked.connect(self.refresh_node_ports)
        prov_btn = QtWidgets.QPushButton('Provision node via UART')
        prov_btn.clicked.connect(self.provision_node)
        export_btn = QtWidgets.QPushButton('Export autoexec.txt ...')
        export_btn.clicked.connect(self.export_autoexec)
        prov.addWidget(QtWidgets.QLabel('Dataset'), 0, 0)
        prov.addWidget(self.dataset_label, 0, 1)
        prov.addWidget(read_ds, 0, 2)
        prov.addWidget(copy_ds, 0, 3)
        prov.addWidget(QtWidgets.QLabel('Node port'), 1, 0)
        prov.addWidget(self.node_port, 1, 1)
        prov.addWidget(node_refresh, 1, 2)
        prov.addWidget(prov_btn, 1, 3)
        prov.addWidget(export_btn, 2, 2, 1, 2)
        prov.addWidget(QtWidgets.QLabel('A port that is open here (device list) is provisioned through its '
                                        'connection, another port is opened for this only.'), 3, 0, 1, 4)
        self.prov_btn = prov_btn
        self.provision_worker = None
        # Provisioning works also without a running gateway (directly on the node port)
        self.run_widgets.append(read_ds)
        self.refresh_node_ports()
        self.update_dataset_label()

        lay.addLayout(port_row)
        lay.addWidget(form_box)
        lay.addLayout(btn_row)
        lay.addWidget(prov_box)
        lay.addWidget(self.status_tree, 1)
        return w

    def refresh_node_ports(self):
        current = self.cfg.node_comport
        self.node_port.blockSignals(True)
        self.node_port.clear()
        for p in serial.tools.list_ports.comports():
            self.node_port.addItem(f'{p.device}  ({p.description})', p.device)
        idx = self.node_port.findData(current)
        if idx >= 0:
            self.node_port.setCurrentIndex(idx)
        else:
            self.node_port.setEditText(current)
        self.node_port.blockSignals(False)

    def node_port_changed(self, text):
        data = self.node_port.currentData()
        self.cfg.node_comport = data if data else text.split()[0] if text.strip() else ''

    def update_dataset_label(self):
        if not self.cfg.dataset_tlvs:
            self.dataset_label.setText('none - read it from the gateway')
            return
        try:
            info = ot_cli.parse_dataset_tlvs(self.cfg.dataset_tlvs)
            self.dataset_label.setText(f"{info['network_name']}, channel {info['channel']}, "
                                       f"PAN ID {info['panid']}"
                                       + ('' if info['has_networkkey'] else ' (no network key!)'))
        except ValueError as exc:
            self.dataset_label.setText(f'invalid dataset: {exc}')

    def provision_node(self):
        if not self.cfg.dataset_tlvs:
            QtWidgets.QMessageBox.warning(self, 'Provision node', 'No dataset: read it from the gateway or '
                                                                  'import an autoexec.txt first.')
            return
        port = self.cfg.node_comport
        running = self.device.get_thread_status()['thread_running']
        target = f'the device at {port} (open here)' if running and port in self.port_status else port
        if not port:
            QtWidgets.QMessageBox.warning(self, 'Provision node', 'Choose the node port first.')
            return
        answer = QtWidgets.QMessageBox.question(
            self, 'Provision node',
            f'Store the Thread dataset on {target}? The node leaves its current network.')
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        if running:
            # The gateway thread has the gateway port (and opens a second port itself)
            self.device.thread_command('provision', {'port': self.cfg.node_comport, 'dataset': self.cfg.dataset_tlvs})
            return
        # Gateway not running: directly on the node port
        self.provision_worker = ProvisionWorker(port, self.cfg.baud, self.cfg.dataset_tlvs, parent=self)
        self.provision_worker.message.connect(
            lambda ok, text: self.console_text.appendPlainText(f"[provision] {'OK' if ok else 'ERROR'}: {text}"))
        self.provision_worker.finished_result.connect(self.on_provision_done)
        self.prov_btn.setEnabled(False)
        self.provision_worker.start()

    def on_provision_done(self, ok, text):
        self.provision_worker = None
        self.prov_btn.setEnabled(True)
        if ok:
            QtWidgets.QMessageBox.information(self, 'Provision node', text)
        else:
            QtWidgets.QMessageBox.warning(self, 'Provision node', text)

    def export_autoexec(self):
        if not self.cfg.dataset_tlvs:
            QtWidgets.QMessageBox.warning(self, 'Export autoexec.txt', 'Read the dataset from the gateway first.')
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, 'Save autoexec.txt (copy to the SD card root)',
                                                        'autoexec.txt', 'Text files (*.txt)')
        if not path:
            return
        try:
            with open(path, 'w', newline='\n') as f:
                f.write(ot_cli.autoexec_text(self.cfg.dataset_tlvs))
        except (OSError, ValueError) as exc:
            QtWidgets.QMessageBox.critical(self, 'Export autoexec.txt', str(exc))

    def import_autoexec(self):
        """Network parameters (and dataset) from an autoexec.txt, counterpart of export_autoexec()."""
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, 'Import autoexec.txt', 'autoexec.txt',
                                                        'Text files (*.txt);;All files (*)')
        if not path:
            return
        try:
            with open(path, encoding='utf-8', errors='replace') as f:
                net = ot_cli.parse_autoexec(f.read())
        except (OSError, ValueError) as exc:
            QtWidgets.QMessageBox.critical(self, 'Import autoexec.txt', str(exc))
            return
        if net['network_name'] is not None:
            self.net_name.setText(net['network_name'])
        if net['channel'] is not None:
            self.net_channel.setValue(int(net['channel']))
        if net['panid'] is not None:
            self.net_panid.setText(net['panid'])
        if net['extpanid'] is not None:
            self.net_extpanid.setText(net['extpanid'])
        if net['networkkey'] is not None:
            self.net_key.setText(net['networkkey'])
        found = [name for name, key in (('network name', 'network_name'), ('channel', 'channel'),
                                         ('PAN ID', 'panid'), ('ext. PAN ID', 'extpanid'),
                                         ('network key', 'networkkey')) if net[key] is not None]
        text = f'Taken from {pathlib.Path(path).name}: {", ".join(found)}.'
        if net['dataset_tlvs']:
            # The complete dataset (also mesh-local prefix, PSKc, ...): for provisioning nodes
            self.cfg.dataset_tlvs = net['dataset_tlvs']
            self.update_dataset_label()
            text += ('\n\nThe complete dataset is now used for provisioning nodes. To start the gateway '
                     'itself in exactly this network (instead of "Form network", which creates new values '
                     'for the other parameters), use "Provision node via UART" with the gateway port as '
                     'node port.')
        else:
            text += '\n\nThe file has no complete dataset; "Form network" creates a network with these parameters.'
        QtWidgets.QMessageBox.information(self, 'Import autoexec.txt', text)

    def generate_credentials(self):
        self.net_key.setText(secrets.token_hex(16))
        if not self.net_extpanid.text():
            self.net_extpanid.setText(secrets.token_hex(8))

    def form_network(self):
        answer = QtWidgets.QMessageBox.question(
            self, 'Form Thread network',
            f'The norlog at {self.thread_port.currentData() or "?"} leaves its current Thread network and '
            'creates a new one '
            f'("{self.cfg.network_name}", channel {self.cfg.channel}). Continue?')
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        self.device.thread_command('form_network', {
            'port': self.thread_port.currentData(),
            'network_name': self.cfg.network_name, 'channel': self.cfg.channel,
            'panid': self.cfg.panid, 'extpanid': self.cfg.extpanid, 'networkkey': self.cfg.networkkey})

    def make_leader(self):
        answer = QtWidgets.QMessageBox.question(
            self, 'Make leader',
            f'The norlog at {self.thread_port.currentData() or "?"} becomes the leader of the Thread network. '
            'It starts a new partition that the '
            'other devices join; the network is interrupted shortly (seconds up to about a minute), '
            'RLOC16 addresses may change and running transfers can fail. Continue?')
        if answer == QtWidgets.QMessageBox.StandardButton.Yes:
            self.device.thread_command('make_leader', {'port': self.thread_port.currentData()})

    def prefer_leader_changed(self, checked):
        self.cfg.prefer_leader = bool(checked)
        if self.device.get_thread_status()['thread_running']:
            self.device.thread_command('config', {'config': self.cfg.model_dump()})

    def show_port_status(self):
        """Thread status of the port chosen in the tab Thread network."""
        port = self.thread_port.currentData() if hasattr(self, 'thread_port') else None
        status = self.port_status.get(port) if port else None
        self.show_status(status if status is not None else {})

    def show_status(self, status):
        self.status_tree.clear()
        for key in ('state', 'network_name', 'channel', 'panid', 'extpanid', 'rloc16', 'extaddr',
                    'leader_weight', 'partition_id', 'packets_received'):
            QtWidgets.QTreeWidgetItem(self.status_tree, [key, str(status.get(key, ''))])
        ip = QtWidgets.QTreeWidgetItem(self.status_tree, ['ipaddr', str(len(status.get('ipaddr', [])))])
        for a in status.get('ipaddr', []):
            QtWidgets.QTreeWidgetItem(ip, ['', a])
        for name in ('children', 'routers'):
            entries = status.get(name, [])
            node = QtWidgets.QTreeWidgetItem(self.status_tree, [name, str(len(entries))])
            for e in entries:
                label = e.get('RLOC16', e.get('Router ID', ''))
                child = QtWidgets.QTreeWidgetItem(node, [label, e.get('Extended MAC', '')])
                for k, v in e.items():
                    QtWidgets.QTreeWidgetItem(child, [k, v])
        self.status_tree.expandToDepth(0)

    # --- live data over Thread ---

    def open_device_subscriptions(self, hwid):
        """Live data subscriptions of one device (same dialog as Subscriptions, one row)."""
        if not hwid:
            return
        dlg = self.device_live_dialogs.get(hwid)
        if dlg is None:
            dlg = LiveSubscriptionsDialog(self, hwid=hwid)
            dlg.finished.connect(lambda _r, h=hwid: self.device_live_dialogs.pop(h, None))
            self.device_live_dialogs[hwid] = dlg
        dlg.populate()
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        if self.device.get_thread_status()['thread_running'] and dlg.read_targets():
            self.device.thread_command('live_read', {'targets': dlg.read_targets()})

    def open_live_subscriptions(self):
        if self.live_dialog is None:
            self.live_dialog = LiveSubscriptionsDialog(self)
            self.live_dialog.finished.connect(lambda _r: setattr(self, 'live_dialog', None))
        self.live_dialog.populate()
        self.live_dialog.show()
        self.live_dialog.raise_()
        self.live_dialog.activateWindow()
        if self.device.get_thread_status()['thread_running']:
            self.device.thread_command('live_read', {'targets': 'all'})

    # --- save data: writer devices of redvypr (save_channels) ---

    def save_channel_devices(self):
        """[(name, device or None)] of save_channels; None: not (any more) in redvypr."""
        rv = getattr(self.device, 'redvypr', None)
        devices = {d['device'].name: d['device'] for d in (getattr(rv, 'devices', None) or [])}
        return [(name, devices.get(name)) for name in self.cfg.save_channels]

    def create_save_channel(self, kind='SQLite'):
        """New writer device for the data of this gateway, added to save_channels; returns it or None."""
        rv = getattr(self.device, 'redvypr', None)
        if rv is None or kind not in SAVE_CHANNEL_TYPES:
            return None
        module, make_config = SAVE_CHANNEL_TYPES[kind]
        devicemodulename = rv.get_devicemodulename_from_str(module)
        dev = rv.add_device(devicemodulename=devicemodulename, custom_config=make_config(self.device.name),
                            base_config={'name': f'{self.device.name}_{module}'})
        if dev is None:
            self.console_text.appendPlainText(f'[save data] ERROR: could not add a {module} device')
            return None
        self.cfg.save_channels.append(dev.name)
        self.console_text.appendPlainText(f'[save data] added the device {dev.name} ({module})')
        return dev

    def remove_save_channel(self, name, remove_device=True):
        dev = dict(self.save_channel_devices()).get(name)
        if name in self.cfg.save_channels:
            self.cfg.save_channels.remove(name)
        if dev is not None and remove_device:
            self.device.redvypr.rem_device(dev)

    def start_save_channels(self):
        if not any(dev for _name, dev in self.save_channel_devices()):
            self.create_save_channel()
        for _name, dev in self.save_channel_devices():
            if dev is not None and not dev.thread_running():
                dev.thread_start()

    def stop_save_channels(self):
        for _name, dev in self.save_channel_devices():
            if dev is not None and dev.thread_running():
                dev.thread_stop()

    def save_data_changed(self, checked):
        self.cfg.save_data = bool(checked)
        if checked:
            self.start_save_channels()
        else:
            self.stop_save_channels()
        self.update_save_text()

    def open_save_options(self):
        if self.save_dialog is None:
            self.save_dialog = SaveOptionsDialog(self)
            self.save_dialog.finished.connect(lambda _r: setattr(self, 'save_dialog', None))
        self.save_dialog.refresh()
        self.save_dialog.show()
        self.save_dialog.raise_()
        self.save_dialog.activateWindow()

    def update_save_text(self):
        parts = []
        for name, dev in self.save_channel_devices():
            if dev is None:
                parts.append(f'{name}: missing')
            else:
                parts.append(f"{name}: {'running' if dev.thread_running() else 'stopped'}, "
                             f"{save_channel_file(dev)}")
        text = '; '.join(parts) or 'no channel (a SQLite writer is added when switched on)'
        self.save_data.setToolTip('Save data: start the writer devices of this gateway (gear button: channels), '
                                  'they are in the device list of redvypr\n\n' + text.replace('; ', '\n'))
        self.live_tab.set_save_text(f'Save data: {text}' if self.cfg.save_data else '')

    def send_config(self):
        """Hand the changed configuration to the running device thread."""
        if self.device.get_thread_status()['thread_running']:
            self.device.thread_command('config', {'config': self.cfg.model_dump()})

    def on_live_result(self, data):
        hwid = data.get('hwid')
        if data.get('ok') and hwid:
            self.live_status[hwid] = data.get('status') or {}
        if data.get('message'):
            state = 'OK' if data.get('ok') else 'ERROR'
            self.console_text.appendPlainText(f"[live {data.get('target')}] {state}: {data['message']}")
        for dlg in [self.live_dialog] + list(self.device_live_dialogs.values()):
            if dlg is not None:
                dlg.on_result(data)

    # --- data from the device thread ---

    def read_statusqueue(self):
        """Messages of the device thread for the GUI (not published as data)."""
        q = getattr(self.device, 'statusqueue', None)
        if q is None:
            return
        messages = []
        while len(messages) < 1000:
            try:
                messages.append(q.get_nowait())
            except queue.Empty:
                break
            except Exception:
                break
        if messages:
            self.on_new_data(messages)

    def on_new_data(self, data_list):
        for data in data_list:
            try:
                packetid = data['_redvypr']['packetid']
            except (KeyError, TypeError):
                continue
            if packetid == 'console':
                self.console_text.appendPlainText(data.get('line', ''))
            elif packetid == 'thread_status':
                self.port_status = data.get('port_status') or {}
                self.gateways = data.get('gateways') or {}
                if 'devices' in data:
                    self.show_devices(data['devices'])
                self.show_port_status()
            elif packetid == 'port_config':
                # The norlog at a port told its hardware ID: stored with the port
                pc = self.port_config(data.get('port', ''))
                if pc is not None and data.get('hwid'):
                    pc.hwid = data['hwid']
            elif packetid == 'flash_status':
                # Thread update: dialog of that member; serial flash: dialog of the serial device
                dialogs = ([self.settings_dialogs[data['target']]] if data.get('target') in self.settings_dialogs
                           else [] if data.get('target') else self.serial_dialogs())
                for dlg in dialogs:
                    dlg.on_flash_status(data)
            elif packetid == 'props':
                dlg = self.settings_dialogs.get(data.get('target'))
                if dlg is not None:
                    dlg.on_props(data)
                if not data.get('ok'):
                    self.console_text.appendPlainText(f"[props {data.get('target')}] ERROR: {data.get('message')}")
            elif packetid in ('fs_progress', 'fs_result'):
                dlg = self.settings_dialogs.get(data.get('target'))
                if dlg is not None:
                    dlg.on_fs_message(packetid, data)
                if packetid == 'fs_result':
                    self.console_text.appendPlainText(
                        f"[fs {data.get('op')} {data.get('target')}] {'OK' if data.get('ok') else 'ERROR'}: "
                        f"{data.get('message', '')}")
            elif packetid in ('sync_progress', 'sync_result', 'sync_list', 'sync_list_partial'):
                dlg = self.settings_dialogs.get(data.get('target'))
                if dlg is not None:
                    dlg.on_sync_message(packetid, data)
                self.datafiles_tab.on_sync_message(packetid, data)
                if packetid == 'sync_result':
                    self.console_text.appendPlainText(
                        f"[data {data.get('target')}] {'OK' if data.get('ok') else 'ERROR'}: {data.get('message', '')}")
            elif packetid == 'sd_op_progress':
                hwid = self.datafiles_tab.hwid_of_target(data.get('target')) or data.get('target')
                self.datafiles_tab.status.setText(f"{hwid}: SD card {data.get('message', '')}")
                dlg = self.settings_dialogs.get(data.get('target'))
                if dlg is not None:
                    dlg.data_status.setStyleSheet('')
                    dlg.data_status.setText(f"SD card {data.get('message', '')}")
            elif packetid == 'sd_op_result':
                self.datafiles_tab.status.setText('')
                self.datafiles_tab.on_sd_op_result(data)
                dlg = self.settings_dialogs.get(data.get('target'))
                if dlg is not None:
                    dlg.on_sd_op_result(data)
                self.console_text.appendPlainText(f"[sd {data.get('op')} {data.get('target')}] "
                                                  f"{'OK' if data.get('ok') else 'ERROR'}: {data.get('message', '')}")
            elif packetid == 'archive_publish_result':
                self.datafiles_tab.on_publish_result(data)
                self.console_text.appendPlainText(f"[publish {data.get('dir')}] {'OK' if data.get('ok') else 'ERROR'}: "
                                                  f"{data.get('message', '')}")
            elif packetid in ('mag_result', 'mag_cal_progress', 'mag_cal_done', 'cal_result'):
                if packetid in ('mag_cal_done', 'cal_result') and data.get('message'):
                    state = 'OK' if data.get('ok') else 'ERROR'
                    self.console_text.appendPlainText(f"[{packetid.split('_')[0]} {data.get('target')}] {state}: "
                                                      f"{data.get('message', '')}")
                dlg = self.settings_dialogs.get(data.get('target'))
                if dlg is not None:
                    dlg.on_mag_message(packetid, data)
            elif packetid == 'adc_result':
                if data.get('message'):
                    state = 'OK' if data.get('ok') else 'ERROR'
                    self.console_text.appendPlainText(f"[adc {data.get('target')}] {state}: {data.get('message')}")
                dlg = self.settings_dialogs.get(data.get('target'))
                if dlg is not None:
                    dlg.on_adc_message(data)
            elif packetid == 'nmea_result':
                if data.get('message'):
                    state = 'OK' if data.get('ok') else 'ERROR'
                    self.console_text.appendPlainText(f"[nmea {data.get('target')}] {state}: {data.get('message')}")
                dlg = self.settings_dialogs.get(data.get('target'))
                if dlg is not None:
                    dlg.on_nmea_message(data)
            elif packetid == 'radio_result':
                state = 'OK' if data.get('ok') else 'ERROR'
                self.console_text.appendPlainText(f"[radio {data.get('target')}] {state}: {data.get('message', '')}")
                dlg = self.settings_dialogs.get(data.get('target'))
                if dlg is not None:
                    dlg.on_radio_result(data)
            elif packetid == 'time_result':
                state = 'OK' if data.get('ok') else 'ERROR'
                self.console_text.appendPlainText(f"[clock {data.get('target')}] {state}: {data.get('message', '')}")
                dlg = self.settings_dialogs.get(data.get('target'))
                if dlg is not None:
                    dlg.on_time_result(data)
            elif packetid == 'command_result':
                self.show_result(data)
            elif packetid == 'live_result':
                self.on_live_result(data)
            elif 'packet_type' in data and 'source' in data:    # '#NLD' packet (archive packets: no source)
                self.live_tab.add_packet(data)

    def show_result(self, data):
        text = f"[{data.get('command')}] {'OK' if data.get('ok') else 'ERROR'}: {data.get('message', '')}"
        self.console_text.appendPlainText(text)
        if data.get('command') == 'dataset' and data.get('ok'):
            self.cfg.dataset_tlvs = data.get('dataset_tlvs', '')
            self.update_dataset_label()
        elif data.get('command') == 'battery_upload':
            for dlg in self.serial_dialogs():
                dlg.on_battery_upload(data)
        elif data.get('command') == 'flash' and not data.get('ok'):
            for dlg in self.serial_dialogs():
                dlg.fw_log.appendPlainText(text)
        elif data.get('command') in ('connect', 'serial'):
            self.show_port_status()

    def update_run_state(self):
        running = self.device.get_thread_status()['thread_running']
        if running and not self.save_was_running and self.cfg.save_data:
            self.start_save_channels()
        self.save_was_running = running
        self.update_save_text()
        for w in self.run_widgets:
            w.setEnabled(running)
        for dlg in self.settings_dialogs.values():
            dlg.update_run_state(running)
        if not running:
            self.datafiles_tab.sync_target = None
        self.datafiles_tab.update_run_state(running)


def _live_pub_text(status):
    """'norlog pub' text of a device from its status ({'pub': {...}}), '' if unknown."""
    pub = (status or {}).get('pub')
    if not pub:
        return ''
    types = ot_cli.types_from_mask(int(pub.get('mask', 0)))
    targets = (['sinks'] if pub.get('sinks') else []) + list(pub.get('to') or [])
    return ot_cli.pub_text(types, targets)


def _live_parse(text):
    """'norlog pub' text -> (frozenset of types, tuple of targets); no target = sinks, 'off' = nothing."""
    parts = (text or 'off').split()
    if parts[0] == 'off':
        return frozenset(), ()
    types = frozenset(ot_cli.PACKET_TYPES) if parts[0] == 'all' else frozenset(parts[0].split(','))
    return types, tuple(parts[1:]) or ('sinks',)


def _live_text(types, targets):
    """(types, targets) -> 'norlog pub' text: 'off', 'all' or '<types> [targets]' (sinks is the default)."""
    if not types:
        return 'off'
    names = 'all' if set(types) == set(ot_cli.PACKET_TYPES) else ','.join(t for t in ot_cli.PACKET_TYPES
                                                                          if t in types)
    extra = [] if tuple(targets) in ((), ('sinks',)) else list(targets)
    return ' '.join([names] + extra)


class LiveSubscriptionsDialog(QtWidgets.QDialog):
    """
    Live data over Thread: one row per device (the gateway too), ticks = the packet types that
    come live from it ('norlog pub' of the device, stored there and in live_pub of the
    configuration). The gateway is always the sink for all types (set at the start).
    Yellow: changed, not applied yet; grey: state of the device not known (not read).
    """
    COL_DEVICE, COL_HWID, COL_RLOC = range(3)
    COL_TYPES = 3
    COL_RECEIVED = COL_TYPES + len(ot_cli.PACKET_TYPES)
    COL_LAST = COL_RECEIVED + 1
    PENDING = QtGui.QColor('#fff2b3')
    UNKNOWN = QtGui.QColor('#e6e6e6')

    def __init__(self, widget, hwid=None):
        super().__init__(widget)
        self.widget = widget
        self.cfg = widget.cfg
        self.only_hwid = hwid       # None: all devices, else only this device
        self.setWindowTitle('norlog live data: subscriptions' if hwid is None
                            else f'norlog live data: subscriptions of {self._device_name(widget, hwid)}')
        self.setModal(False)
        self.resize(1100, 480 if hwid is None else 260)
        lay = QtWidgets.QVBoxLayout(self)
        self.sink_status = QtWidgets.QLabel('Gateway: not read yet')
        self.sink_status.setWordWrap(True)
        self.sink_status.setVisible(hwid is None)
        lay.addWidget(self.sink_status)
        lay.addWidget(QtWidgets.QLabel('Ticked packet types come live from the device. Right click: all, none, '
                                       'targets. Yellow: not applied yet, grey: device not read.'))
        self.table = QtWidgets.QTableWidget(0, self.COL_LAST + 1)
        self.table.setHorizontalHeaderLabels(['Device', 'HW ID', 'RLOC16'] + list(ot_cli.PACKET_TYPES)
                                             + ['Received', 'Last [s]'])
        self.table.verticalHeader().setVisible(False)
        self.table.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.context_menu)
        self.table.itemChanged.connect(self.item_changed)
        lay.addWidget(self.table, 1)
        row = QtWidgets.QHBoxLayout()
        self.all_box = QtWidgets.QCheckBox('All')
        self.all_box.setToolTip('Tick or untick all packet types' + (' of all devices' if hwid is None else ''))
        self.all_box.clicked.connect(self.all_clicked)
        row.addWidget(self.all_box)
        self.apply_button = QtWidgets.QPushButton('Apply')
        self.apply_button.setToolTip('Send the changed rows to the devices (stored there and in the configuration)')
        self.apply_button.clicked.connect(self.apply_devices)
        self.read_button = QtWidgets.QPushButton('Reload')
        self.read_button.setToolTip('Read again what the devices send')
        self.read_button.clicked.connect(
            lambda: self.read_targets() and self.widget.device.thread_command('live_read',
                                                                              {'targets': self.read_targets()}))
        self.apply_start = QtWidgets.QCheckBox('Set at every start of the gateway device')
        self.apply_start.setChecked(self.cfg.live_apply)
        self.apply_start.toggled.connect(self.apply_start_changed)
        row.addWidget(self.apply_button)
        row.addWidget(self.read_button)
        row.addStretch(1)
        row.addWidget(self.apply_start)
        lay.addLayout(row)
        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(200)
        self.log.setMaximumHeight(70)
        lay.addWidget(self.log)
        self.rows = {}              # hwid -> row
        self.targets = {}           # hwid -> targets of the row (default ('sinks',))
        self.actual = {}            # hwid -> (types, targets) read from the device
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1000)
        self.refresh()

    # --- table ---

    @staticmethod
    def _device_name(widget, hwid):
        d = next((d for d in getattr(widget, 'current_devices', []) if d.get('hwid') == hwid), {})
        return f"{d.get('sn') or '?'} ({hwid})"

    def read_targets(self):
        """Targets of 'live_read': 'all', or the key of the single device ([] if it is not in the list)."""
        if self.only_hwid is None:
            return 'all'
        d = next((d for d in getattr(self.widget, 'current_devices', []) if d.get('hwid') == self.only_hwid), None)
        key = self.widget.device_key(d) if d is not None else ''
        return [key] if key else []

    def populate(self):
        """One row per device with a hardware ID: state of the device, or the stored wish if it differs."""
        devices = [d for d in getattr(self.widget, 'current_devices', []) if d.get('hwid')
                   and (self.only_hwid is None or d['hwid'] == self.only_hwid)]
        self.table.blockSignals(True)
        self.table.setRowCount(len(devices))
        self.rows = {}
        for row, d in enumerate(devices):
            hwid = d['hwid']
            self.rows[hwid] = row
            is_gateway = d.get('role') == device_list.ROLE_GATEWAY
            name = d.get('sn') or ''
            name = f'{name} (gateway)' if is_gateway else name
            for col, text in ((self.COL_DEVICE, name), (self.COL_HWID, hwid), (self.COL_RLOC, d.get('rloc16', ''))):
                item = QtWidgets.QTableWidgetItem(text)
                item.setFlags(item.flags() & ~QtCore.Qt.ItemFlag.ItemIsEditable)
                if col == self.COL_DEVICE:
                    item.setData(QtCore.Qt.ItemDataRole.UserRole, self.widget.device_key(d))
                self.table.setItem(row, col, item)
            for col in (self.COL_RECEIVED, self.COL_LAST):
                item = QtWidgets.QTableWidgetItem('')
                item.setFlags(item.flags() & ~QtCore.Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(row, col, item)
            now = _live_pub_text(self.widget.live_status.get(hwid))
            if now:
                self.actual[hwid] = _live_parse(now)
            wanted = self.cfg.live_pub.get(hwid) or now or (LIVE_GATEWAY_DEFAULT if is_gateway else 'off')
            self._set_row(row, hwid, _live_parse(wanted))
        self.table.blockSignals(False)
        self.table.resizeColumnsToContents()
        self.refresh()

    def _set_row(self, row, hwid, wanted):
        types, targets = wanted
        self.targets[hwid] = targets
        self.table.blockSignals(True)
        for i, name in enumerate(ot_cli.PACKET_TYPES):
            item = QtWidgets.QTableWidgetItem()
            item.setFlags(QtCore.Qt.ItemFlag.ItemIsUserCheckable | QtCore.Qt.ItemFlag.ItemIsEnabled)
            item.setCheckState(QtCore.Qt.CheckState.Checked if name in types else QtCore.Qt.CheckState.Unchecked)
            self.table.setItem(row, self.COL_TYPES + i, item)
        self.table.blockSignals(False)
        self._color_row(row, hwid)
        self.update_all_box()

    def _checks(self):
        """All packet type items of the table."""
        items = (self.table.item(r, self.COL_TYPES + i) for r in self.rows.values()
                 for i in range(len(ot_cli.PACKET_TYPES)))
        return [it for it in items if it is not None]

    def update_all_box(self):
        checks = self._checks()
        n = sum(it.checkState() == QtCore.Qt.CheckState.Checked for it in checks)
        state = (QtCore.Qt.CheckState.Checked if checks and n == len(checks) else
                 QtCore.Qt.CheckState.Unchecked if n == 0 else QtCore.Qt.CheckState.PartiallyChecked)
        self.all_box.setTristate(state == QtCore.Qt.CheckState.PartiallyChecked)
        self.all_box.setCheckState(state)

    def all_clicked(self, _checked=False):
        """'All': tick everything unless everything is ticked already, then untick everything."""
        checks = self._checks()
        on = not (checks and all(it.checkState() == QtCore.Qt.CheckState.Checked for it in checks))
        types = frozenset(ot_cli.PACKET_TYPES) if on else frozenset()
        for hwid, row in self.rows.items():
            self._set_row(row, hwid, (types, (self.targets.get(hwid) or ('sinks',)) if on else ()))
        self.update_all_box()

    def _wanted(self, row, hwid):
        types = frozenset(name for i, name in enumerate(ot_cli.PACKET_TYPES)
                          if self.table.item(row, self.COL_TYPES + i).checkState() == QtCore.Qt.CheckState.Checked)
        return types, (self.targets.get(hwid) or ('sinks',)) if types else ()

    def _color_row(self, row, hwid):
        actual = self.actual.get(hwid)
        color = self.UNKNOWN if actual is None else self.PENDING if actual != self._wanted(row, hwid) else None
        tip = ('state of the device not known' if actual is None else
               f'device sends: {_live_text(*actual)}' if color is None else
               f'not applied yet; device sends: {_live_text(*actual)}')
        targets = ' '.join(self.targets.get(hwid) or ('sinks',))
        self.table.blockSignals(True)
        for col in range(self.table.columnCount()):
            item = self.table.item(row, col)
            if item is not None:
                item.setBackground(color if color is not None else QtGui.QBrush())
                item.setToolTip(f'{tip}\ntargets: {targets}')
        self.table.blockSignals(False)

    def item_changed(self, item):
        hwid = next((h for h, r in self.rows.items() if r == item.row()), None)
        if hwid is not None:
            self._color_row(item.row(), hwid)
            self.update_all_box()

    def refresh(self):
        """Received packets and their age per device (from the device list), run state of the buttons."""
        running = self.widget.device.get_thread_status()['thread_running']
        self.apply_button.setEnabled(running)
        self.read_button.setEnabled(running)
        by_hwid = {d.get('hwid'): d for d in getattr(self.widget, 'current_devices', []) if d.get('hwid')}
        self.table.blockSignals(True)
        for hwid, row in self.rows.items():
            d = by_hwid.get(hwid) or {}
            last = d.get('last_data_s')
            for col, text in ((self.COL_RECEIVED, str(d.get('packets') or '')),
                              (self.COL_LAST, '' if last is None else f'{last:.0f}')):
                item = self.table.item(row, col)
                if item is not None and item.text() != text:
                    item.setText(text)
        self.table.blockSignals(False)

    def context_menu(self, point):
        item = self.table.itemAt(point)
        if item is None:
            return
        row = item.row()
        hwid = next((h for h, r in self.rows.items() if r == row), None)
        if hwid is None:
            return
        menu = QtWidgets.QMenu(self)
        menu.addAction('All packet types', lambda: self._set_row(row, hwid, (frozenset(ot_cli.PACKET_TYPES),
                                                                              self.targets.get(hwid) or ('sinks',))))
        menu.addAction('No packet types', lambda: self._set_row(row, hwid, (frozenset(), ())))
        menu.addSeparator()
        menu.addAction('Targets ...', lambda: self.edit_targets(row, hwid))
        menu.exec(self.table.viewport().mapToGlobal(point))

    def edit_targets(self, row, hwid):
        current = ' '.join(self.targets.get(hwid) or ('sinks',))
        text, ok = QtWidgets.QInputDialog.getText(
            self, 'Targets', 'Where the device sends: "sinks" (all sinks, e.g. this gateway) and/or IPv6 '
                             'addresses (ML-EID) of single devices, separated by spaces (at most 4 addresses)',
            text=current)
        if ok:
            self.targets[hwid] = tuple(text.split()) or ('sinks',)
            self._color_row(row, hwid)

    # --- apply ---

    def apply_start_changed(self, checked):
        self.cfg.live_apply = bool(checked)
        self.widget.send_config()

    def apply_devices(self):
        sent = 0
        for hwid, row in self.rows.items():
            wanted = self._wanted(row, hwid)
            if self.actual.get(hwid) == wanted:
                continue
            text = _live_text(*wanted)
            self.cfg.live_pub[hwid] = text
            key = self.table.item(row, self.COL_DEVICE).data(QtCore.Qt.ItemDataRole.UserRole)
            self.widget.device.thread_command('live_pub_set', {'target': key, 'text': text, 'hwid': hwid})
            sent += 1
            for dlg in [self.widget.live_dialog] + list(self.widget.device_live_dialogs.values()):
                if dlg is not None and dlg is not self and hwid in dlg.rows:
                    dlg._set_row(dlg.rows[hwid], hwid, wanted)    # other open dialogs show the new wish
        self.widget.send_config()
        self.log.appendPlainText(f'{sent} device(s) set' if sent else 'Nothing to change')

    def on_result(self, data):
        hwid = data.get('hwid')
        if self.only_hwid is not None and hwid != self.only_hwid:
            return
        if data.get('message'):
            self.log.appendPlainText(f"{data.get('target')}: {'OK' if data.get('ok') else 'ERROR'} "
                                     f"{data['message']}")
        status = data.get('status') or {}
        row = self.rows.get(hwid)
        if data.get('ok') and status.get('pub') and row is not None:
            self.actual[hwid] = _live_parse(_live_pub_text(status))
            if hwid not in self.cfg.live_pub:
                self._set_row(row, hwid, self.actual[hwid])
            else:
                self._color_row(row, hwid)
        if data.get('ok') and data.get('gateway'):
            sink = status.get('sink') or {}
            others = [k for k in sink.get('known') or []]
            self.sink_status.setText(
                f"Gateway {data.get('target')}: {'sink for the live data of the network' if sink.get('on') else 'NOT a sink'}, "
                f"received {sink.get('received', 0)} packets, dropped {sink.get('rx_dropped', 0)}"
                + (f"; other sinks: {', '.join(k.get('addr', '') for k in others)}" if others else ''))


FILTER_TOOLTIP = ('Text filter, not case sensitive: words separated by blank or AND must all be found, '
                  'OR separates alternatives (AND binds stronger), -word excludes rows with the word. '
                  'Example: 003 AND hf0 OR ntc1 -batt')


def parse_filter(text):
    """
    Text filter -> list of alternatives (OR); each is a list of (negated, word) that must all hold.
    'AND' and 'OR' (upper case) are operators, a word with a leading '-' is excluded, the rest is
    lower case text that has to be contained in the row.
    """
    groups, cur = [], []
    for w in text.split():
        if w == 'OR':
            groups.append(cur)
            cur = []
        elif w == 'AND':
            continue
        elif w.startswith('-') and len(w) > 1:
            cur.append((True, w[1:].lower()))
        else:
            cur.append((False, w.lower()))
    groups.append(cur)
    return [g for g in groups if g]


def filter_matches(groups, text):
    """True if text passes the filter of parse_filter(); no filter (no groups) passes everything."""
    if not groups:
        return True
    text = text.lower()
    return any(all((w in text) != neg for neg, w in g) for g in groups)


class _SortItem(QtWidgets.QTableWidgetItem):
    """Table cell that sorts numbers as numbers (and before text)."""

    def _key(self):
        text = self.text().strip()
        try:
            return 0, float(text), ''
        except ValueError:
            return 1, 0.0, text.lower()

    def __lt__(self, other):
        if isinstance(other, _SortItem):
            return self._key() < other._key()
        return super().__lt__(other)


class LiveDataTab(QtWidgets.QWidget):
    """
    Tab "Live data": live data received from the Thread network ('#NLD'), last packet per
    device and packet type with the lost packets (gaps in packet_num_type). The log of the incoming
    packets is in its own window ("Log ..."). "Subscriptions" sets what the devices send.
    "One row per value" splits the packets into their values (columns Key, Value and Unit); the filter
    (words, all must be found in the row) hides the other rows and log lines; click on a header sorts.
    Right click: plot the selected rows (new XY-Plot device or add to one made here before).
    """
    COLUMNS = ['Device', 'HW ID', 'Type', 'CBOR type', 'Measured', 'Received', 'Packet # (type)', 'Lost', 'Count',
               'Redvypr address', 'Key', 'Value', 'Unit']
    SKIP = {'packet_type', 'mac', 'packet_num', 'packet_num_type', 'uptime_ms', 'boot', 'source', 't',
            'rtc_time', 'rtc_time_iso', 'gps_time_iso', 'raw_data', 'offset_ms', 't_source'}
    TAG_OF_TYPE = {name: tag for tag, name in norlog_cbor.PACKET_TAGS.items()}

    def __init__(self, widget):
        super().__init__()
        self.widget = widget
        lay = QtWidgets.QVBoxLayout(self)
        row = QtWidgets.QHBoxLayout()
        self.summary = QtWidgets.QLabel('No live data yet (devices send with "norlog pub", see Subscriptions)')
        self.subs_button = QtWidgets.QPushButton('Subscriptions ...')
        self.subs_button.setToolTip('What each device sends live (norlog pub, firmware >= 0.4.32); the gateway '
                                    'is the sink')
        self.subs_button.clicked.connect(widget.open_live_subscriptions)
        self.log_button = QtWidgets.QPushButton('Log ...')
        self.log_button.setToolTip('Open the log of the incoming packets in its own window')
        self.log_button.clicked.connect(self.show_log)
        self.split = QtWidgets.QCheckBox('One row per value')
        self.split.setToolTip('Split the packets into their values: one row per device, packet type and value, '
                              'with the redvypr address, the value and its unit')
        self.split.setChecked(bool(getattr(widget.cfg, 'live_split', False)))
        self.split.toggled.connect(self.split_changed)
        self.pause = QtWidgets.QCheckBox('Pause log')
        clear = QtWidgets.QPushButton('Clear')
        clear.clicked.connect(self.clear)
        row.addWidget(self.summary, 1)
        row.addWidget(self.subs_button)
        row.addWidget(self.log_button)
        row.addWidget(self.split)
        row.addWidget(self.pause)
        row.addWidget(clear)
        lay.addLayout(row)
        self.filter = QtWidgets.QLineEdit()
        self.filter.setPlaceholderText('filter: e.g. norlog_001 AND hf0 OR ntc1 -batt')
        self.filter.setClearButtonEnabled(True)
        self.filter.setToolTip('Hides the other rows of the table and the other lines of the log. ' + FILTER_TOOLTIP)
        self.filter.textChanged.connect(self.apply_filter)
        lay.addWidget(self.filter)
        self.save_label = QtWidgets.QLabel('')
        self.save_label.setWordWrap(True)
        self.save_label.setVisible(False)
        lay.addWidget(self.save_label)
        self.table = QtWidgets.QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.context_menu)
        self.table.setToolTip('Click on a header: sort. Right click: plot the selected rows, copy the redvypr address')
        self.table.setSortingEnabled(True)
        lay.addWidget(self.table, 1)
        # The log has its own window
        self.log_window = QtWidgets.QDialog(self)
        self.log_window.setWindowTitle('norlog live data: log')
        self.log_window.setModal(False)
        self.log_window.resize(1000, 500)
        wlay = QtWidgets.QVBoxLayout(self.log_window)
        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(1000)
        self.log.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.SystemFont.FixedFont))
        wlay.addWidget(self.log)
        wrow = QtWidgets.QHBoxLayout()
        wpause = QtWidgets.QCheckBox('Pause log')
        wpause.toggled.connect(self.pause.setChecked)
        self.pause.toggled.connect(wpause.setChecked)
        wclear = QtWidgets.QPushButton('Clear')
        wclear.clicked.connect(self.log.clear)
        wrow.addWidget(wpause)
        wrow.addStretch(1)
        wrow.addWidget(wclear)
        wlay.addLayout(wrow)
        self.clear()
        self.update_columns()

    def show_log(self):
        self.log_window.show()
        self.log_window.raise_()
        self.log_window.activateWindow()

    def clear(self):
        self.rows = {}              # (hwid, packet_type[, key]) -> first cell of its row (the row moves when sorted)
        self.last = {}              # (hwid, packet_type) -> last packet with its table texts
        self.gaps = {}              # (hwid, base type) -> {'boot', 'num', 'lost'}
        self.counts = {}            # (hwid, packet_type) -> packets
        self.total = 0
        self.table.setRowCount(0)
        self.log.clear()

    def row_of(self, rkey):
        """Current row of the key (sorting moves rows), None if there is none."""
        item = self.rows.get(rkey)
        return None if item is None else self.table.row(item)

    def update_columns(self):
        split = self.split.isChecked()
        for name in ('Key', 'Unit'):
            self.table.setColumnHidden(self.COLUMNS.index(name), not split)
        self.table.horizontalHeaderItem(self.COLUMNS.index('Value')).setText('Value' if split else 'Values')

    def set_save_text(self, text):
        self.save_label.setText(text)
        self.save_label.setVisible(bool(text))

    @staticmethod
    def base_type(data):
        return norlog_cbor.base_type(data)

    @classmethod
    def cbor_type(cls, data):
        """CBOR packet type (tag) of the packet, e.g. 'adcseq (50009)' for a packet named after its sensor."""
        base = cls.base_type(data)
        tag = cls.TAG_OF_TYPE.get(base)
        return f'{base} ({tag})' if tag is not None else base

    @classmethod
    def value_items(cls, data):
        return [(k, v) for k, v in data.items() if k not in cls.SKIP and not k.startswith('_')]

    @staticmethod
    def fmt_value(v):
        return f'{v:.4g}' if isinstance(v, float) else str(v)

    @staticmethod
    def is_number(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool)

    @staticmethod
    def address(data, key=None):
        """
        Redvypr address of a value (key) or of the packet: hardware ID (deviceid) and packet ID, the same
        for live data and the data files (the device name changes with the serial number).
        """
        rv = data.get('_redvypr') or {}
        addr = RedvyprAddress(datakey=key, deviceid=rv.get('deviceid') or None, packetid=rv.get('packetid') or None)
        return addr.to_address_string()

    # --- filter ---

    def _words(self):
        return parse_filter(self.filter.text())

    @staticmethod
    def _matches(words, text):
        return filter_matches(words, text)

    def row_text(self, row):
        # the text of the row and the redvypr addresses of all its values (also if one row shows a packet)
        text = ' '.join(self.table.item(row, c).text() for c in range(len(self.COLUMNS))
                        if self.table.item(row, c) is not None)
        first = self.table.item(row, 0)
        extra = first.data(QtCore.Qt.ItemDataRole.UserRole) if first is not None else None
        return text + (' ' + extra if extra else '')

    def apply_filter(self, *_args):
        words = self._words()
        for row in range(self.table.rowCount()):
            self.table.setRowHidden(row, bool(words) and not self._matches(words, self.row_text(row)))

    def add_packet(self, data):
        hwid = str(data.get('mac', '?'))
        ptype = data.get('packet_type', '?')
        try:
            device = data['_redvypr']['device']
        except (KeyError, TypeError):
            device = ''
        num = data.get('packet_num_type')
        gap = self.gaps.setdefault((hwid, self.base_type(data)), {'boot': None, 'num': None, 'lost': 0})
        if isinstance(num, int):
            if gap['boot'] == data.get('boot') and gap['num'] is not None and num > gap['num'] + 1:
                gap['lost'] += num - gap['num'] - 1
            gap['boot'], gap['num'] = data.get('boot'), num
        key = (hwid, ptype)
        self.counts[key] = self.counts.get(key, 0) + 1
        self.total += 1
        t = data.get('t')
        measured = time.strftime('%H:%M:%S', time.localtime(t)) if isinstance(t, (int, float)) else ''
        received = time.strftime('%H:%M:%S')
        values = ', '.join(f'{k}={self.fmt_value(v)}' for k, v in self.value_items(data))
        self.last[key] = {'data': data, 'device': device, 'hwid': hwid, 'ptype': ptype, 'measured': measured,
                          'received': received, 'num': num, 'gap': gap}
        self.show_packet(key)
        lost = sum(g['lost'] for g in self.gaps.values())
        self.summary.setText(f'{self.total} packets from {len({k[0] for k in self.last})} device(s), '
                             f'{lost} lost (gaps in packet_num_type)')
        if not self.pause.isChecked():
            line = f'{received} {device or hwid} {ptype} #{num if num is not None else "-"} {values}'
            if self._matches(self._words(), line + f' {hwid}'):
                self.log.appendPlainText(line)

    def _row(self, rkey):
        """Row of the key, a new one at the end if there is none (the table must not sort meanwhile)."""
        item = self.rows.get(rkey)
        if item is not None:
            return self.table.row(item)
        row = self.table.rowCount()
        self.table.insertRow(row)
        return row

    def show_packet(self, key):
        """Rows of the last packet of (hwid, packet type): one row, or one per value."""
        p = self.last[key]
        data = p['data']
        common = [p['device'], p['hwid'], p['ptype'], self.cbor_type(data), p['measured'], p['received'],
                  '' if p['num'] is None else str(p['num']), str(p['gap']['lost']), str(self.counts[key])]
        if self.split.isChecked():
            rows = []
            for k, v in self.value_items(data):
                rows.append((key + (k,), self.address(data, k), [k, self.fmt_value(v), norlog_cbor.UNITS.get(k, '')]))
        else:
            rows = [(key, self.address(data), ['', ', '.join(f'{k}={self.fmt_value(v)}'
                                                             for k, v in self.value_items(data)), ''])]
        words = self._words()
        addresses = ' '.join(self.address(data, k) for k, _v in self.value_items(data))
        self.table.setSortingEnabled(False)         # items change in place: no resorting in between
        try:
            for rkey, addr, rest in rows:
                row = self._row(rkey)
                for col, text in enumerate(common + [addr] + rest):
                    item = self.table.item(row, col)
                    if item is None:
                        item = _SortItem(text)
                        self.table.setItem(row, col, item)
                    elif item.text() != text:
                        item.setText(text)
                self.rows[rkey] = self.table.item(row, 0)
                self.rows[rkey].setData(QtCore.Qt.ItemDataRole.UserRole, '' if self.split.isChecked() else addresses)
                self.table.setRowHidden(row, bool(words) and not self._matches(words, self.row_text(row)))
        finally:
            self.table.setSortingEnabled(True)          # sorts by the column of the header again

    def split_changed(self, checked):
        self.widget.cfg.live_split = bool(checked)
        self.rows = {}
        self.table.setRowCount(0)
        self.update_columns()
        for key in self.last:
            self.show_packet(key)
        self.table.resizeColumnsToContents()

    # --- plot ---

    def selected_lines(self):
        """Plot lines (plot_line()) of the numeric values of the selected rows."""
        lines = []
        by_row = {self.table.row(item): rkey for rkey, item in self.rows.items()}
        for row in sorted({i.row() for i in self.table.selectedIndexes()}):
            rkey = by_row.get(row)
            if rkey is None:
                continue
            p = self.last.get(rkey[:2])
            if p is None:
                continue
            data = p['data']
            keys = [rkey[2]] if len(rkey) > 2 else [k for k, _v in self.value_items(data)]
            for k in keys:
                if self.is_number(data.get(k)):
                    addr = self.address(data, k)
                    if addr not in [line['addr'] for line in lines]:
                        lines.append(plot_line(addr, f"{p['device'] or p['hwid']} {k}", norlog_cbor.UNITS.get(k, '')))
        return lines

    def say(self, text):
        self.summary.setText(text)
        self.log.appendPlainText(text)

    def context_menu(self, point):
        item = self.table.itemAt(point)
        if item is None:
            return
        menu = QtWidgets.QMenu(self)
        add_plot_actions(menu, self.widget, self.selected_lines(), self.say,
                         disabled_text=' (no numeric value selected)')
        menu.addSeparator()
        addr = self.table.item(item.row(), self.COLUMNS.index('Redvypr address'))
        clipboard = QtWidgets.QApplication.clipboard()
        if addr is not None:
            menu.addAction('Copy redvypr address', lambda: clipboard.setText(addr.text()))
        menu.addAction('Copy cell', lambda: clipboard.setText(item.text()))
        menu.exec(self.table.viewport().mapToGlobal(point))


# --------------------------------------------------------------------------
# XY plots made from the tabs "Live data" and "Datafiles"
# --------------------------------------------------------------------------

PLOT_COLORS = ['red', 'blue', 'green', 'darkorange', 'purple', 'brown', 'magenta', 'teal', 'olive', 'black']


def plot_line(addr, name, unit='', datasource=''):
    """A line for plot_new()/plot_add(): live data, or with datasource from that database."""
    return {'addr': addr, 'name': name, 'unit': unit, 'datasource': datasource}


def _plot_line_config(plot_cfg, line):
    from redvypr.devices.plot import XYPlotWidget
    used = {str(getattr(c, 'color', '')) for c in plot_cfg.lines}
    color = next((c for c in PLOT_COLORS if c not in used), PLOT_COLORS[len(plot_cfg.lines) % len(PLOT_COLORS)])
    y_addr = RedvyprAddress(line['addr'])
    # x: measurement time of the same packets (a bare 't' would subscribe to all packets with a time)
    x_addr = RedvyprAddress(y_addr, datakey='t')
    unit = line.get('unit') or ''
    cfg = XYPlotWidget.configLine(name=line['name'], y_addr=y_addr, x_addr=x_addr, unit_y=unit, color=color,
                                  label_format='{NAME} [{UNIT}]' if unit else '{NAME}')
    if line.get('datasource'):
        cfg.source = 'database'
        cfg.datasource = line['datasource']
    return cfg


def _line_key(line_cfg):
    return (RedvyprAddress(line_cfg.y_addr).to_address_string(), getattr(line_cfg, 'source', 'live'))


def plot_devices(widget):
    """XY-Plot devices made from the live data or the data files that still exist in redvypr."""
    rv = getattr(widget.device, 'redvypr', None)
    devices = {d['device'].name: d['device'] for d in (getattr(rv, 'devices', None) or [])}
    names = [n for n in widget.cfg.live_plots if n in devices]
    if names != widget.cfg.live_plots:
        widget.cfg.live_plots = names
    return [devices[n] for n in names]


def plot_new(widget, lines):
    """New XY-Plot device with the lines, started. Returns a message."""
    rv = getattr(widget.device, 'redvypr', None)
    if rv is None or not lines:
        return 'Plot: nothing to plot'
    from redvypr.devices.plot import xy_plot
    cfg = xy_plot.DeviceCustomConfig(lines=[])
    for line in lines:
        cfg.lines.append(_plot_line_config(cfg, line))
    devicemodulename = rv.get_devicemodulename_from_str('xy_plot')
    dev = rv.add_device(devicemodulename=devicemodulename, custom_config=cfg,
                        base_config={'name': f'{widget.device.name}_plot'})
    if dev is None:
        return 'Plot: could not add an XY-Plot device'
    widget.cfg.live_plots.append(dev.name)
    widget.send_config()
    dev.thread_start()
    return f'Plot: new device {dev.name} with {len(lines)} line(s)'


def plot_add(dev, lines):
    """Add the lines (not yet in it) to an XY-Plot device made here. Returns a message."""
    cfg = dev.custom_config
    have = {_line_key(c) for c in cfg.lines}
    new = []
    for line in lines:
        c = _plot_line_config(cfg, line)
        if _line_key(c) not in have:
            cfg.lines.append(c)
            have.add(_line_key(c))
            new.append(line)
    if new:
        dev.config_changed()
    if not dev.thread_running():
        dev.thread_start()
    return (f'Plot: {len(new)} line(s) added to {dev.name}'
            + (f' ({len(lines) - len(new)} already in it)' if len(new) < len(lines) else ''))


def add_plot_actions(menu, widget, lines, log, disabled_text=''):
    """'Plot data' and 'Add to <plot>' for the lines; log(text) gets the result."""
    text = f'Plot data ({len(lines)} line(s), new XY-Plot)' if lines else f'Plot data{disabled_text}'
    act = menu.addAction(text, lambda: log(plot_new(widget, lines)))
    act.setEnabled(bool(lines))
    for dev in plot_devices(widget):
        act = menu.addAction(f'Add to {dev.name}', lambda d=dev: log(plot_add(d, lines)))
        act.setEnabled(bool(lines))


def register_datasource(rv, db_path, description='norlog log files'):
    """The database as data source of redvypr (once per file, refreshed); returns its name or None."""
    if rv is None or not hasattr(rv, 'add_datasource'):
        return None
    try:
        path = pathlib.Path(db_path).resolve()
        for d in rv.datasources:
            if d.dbtype == 'sqlite' and d.filepath and pathlib.Path(d.filepath).resolve() == path:
                rv.get_datasource_reader(d.name, refresh=True)   # new datastreams and metadata
                return d.name
        names = {d.name for d in rv.datasources}
        name, i = path.stem, 2
        while name in names:
            name, i = f'{path.stem}_{i}', i + 1
        rv.add_datasource({'name': name, 'dbtype': 'sqlite', 'filepath': str(path), 'description': description})
        return name
    except Exception:
        logger.info('could not add the database as data source', exc_info=True)
        return None


# --------------------------------------------------------------------------
# Tab "Datafiles"
# --------------------------------------------------------------------------

class DatafilesWorker(QtCore.QThread):
    """Overview (summary.json) and conversion into <hwid>.sqlite of device folders, one job after the other."""
    progress = QtCore.pyqtSignal(str, str, int, int, str)       # hwid, phase, done, total, file
    job_done = QtCore.pyqtSignal(str, str, object, str)         # hwid, phase, result, error text

    def __init__(self, parent=None):
        super().__init__(parent)
        self.jobs = collections.deque()
        self.lock = threading.Lock()
        self.active = False
        self.cancel_requested = False

    def add(self, phase, dev_dir, sn=None, rebuild=False):
        """phase 'scan' (overview) or 'convert'; a job already waiting is not added again."""
        job = (phase, str(dev_dir), sn, rebuild)
        with self.lock:
            if any(j[:2] == job[:2] and j[3] == rebuild for j in self.jobs):
                return
            self.jobs.append(job)
            start = not self.active
            self.active = True
        if start:
            self.wait()
            self.cancel_requested = False
            self.start()

    def busy(self):
        return self.active

    def cancel(self):
        with self.lock:
            self.jobs.clear()
        self.cancel_requested = True

    def stop(self):
        """Cancel and wait (the thread must not run when Qt deletes it)."""
        self.cancel()
        self.wait(30000)

    def run(self):
        while True:
            with self.lock:
                if not self.jobs:
                    self.active = False
                    return
                phase, dev_dir, sn, rebuild = self.jobs.popleft()
            hwid = pathlib.Path(dev_dir).name

            def progress(done, total, name, phase=phase, hwid=hwid):
                self.progress.emit(hwid, phase, done, total, name)

            try:
                if phase == 'scan':
                    res = norlog_datafiles.summarize(dev_dir, progress=progress,
                                                     cancel=lambda: self.cancel_requested)
                else:
                    res = norlog_datafiles.convert_device(dev_dir, sn=sn, progress=progress, rebuild=rebuild,
                                                          cancel=lambda: self.cancel_requested)
            except Exception as exc:     # shown in the tab, the GUI must not die
                logger.warning(f'{phase} {dev_dir}', exc_info=True)
                self.job_done.emit(hwid, phase, {}, f'{type(exc).__name__}: {exc}')
                continue
            self.job_done.emit(hwid, phase, res, '')


SD_OPS_MENU = (('Archive log files on the card ...', 'archive'), ('Delete log files on the card ...', 'delete'),
               ('Format the card ...', 'format'))


def sd_ops_menu(parent, run):
    """Menu of the SD card operations; run(op) with op 'archive', 'delete' or 'format'."""
    menu = QtWidgets.QMenu(parent)
    for text, op in SD_OPS_MENU:
        menu.addAction(text, lambda o=op: run(o))
    return menu


class DatafilesTab(QtWidgets.QWidget):
    """
    Tab "Datafiles": the archive of the SD card log files, one folder per device (hardware ID).
    Left the devices and their files (with "List card": state on the card), right the overview of
    the packets of the selected devices/files (one row per packet type and value). Downloaded data
    is converted automatically into <hwid>.sqlite (data source of redvypr). Right click: plot
    (database lines in a new XY-Plot or one made here, also together with live data), publish the
    packets of the selected types, copy the redvypr address.
    """
    TREE_COLUMNS = ['Device / file', 'Size', 'Packets', 'From', 'To', 'Card', 'Database']
    COLUMNS = ['Device', 'HW ID', 'Type', 'CBOR type', 'Value', 'Unit', 'Packets', 'From', 'To', 'Lost', 'Boots',
               'Redvypr address']
    CARD_TEXT = {'unchanged': 'loaded', 'grown': 'grown on card', 'new': 'only on card', 'mismatch': 'DIFFERENT',
                 'loading': 'loading ...', 'fetched': 'loaded'}
    # 'loading'/'fetched': set during a download from its progress, confirmed by the result

    def __init__(self, widget):
        super().__init__()
        self.widget = widget
        self.cfg = widget.cfg
        self.infos = {}             # hwid -> summary (norlog_datafiles.summarize)
        self.card = {}              # hwid -> {file name: plan entry} from "List card"
        self.db_state = {}          # hwid -> text of the database column
        self.datasources = {}       # hwid -> name of the data source of its database
        self.sync_target = None     # hwid of the running download/list
        self.sync_file = None       # file being downloaded (progress)
        self.worker = DatafilesWorker()     # no parent: stopped at aboutToQuit, not deleted by Qt
        self.worker.progress.connect(self.on_worker_progress)
        self.worker.job_done.connect(self.on_worker_done)
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.worker.stop)

        lay = QtWidgets.QVBoxLayout(self)
        row = QtWidgets.QHBoxLayout()
        self.folder = QtWidgets.QLineEdit(self.cfg.archive_folder)
        self.folder.setToolTip('Archive: one folder per device (hardware ID) with the copies of the SD card '
                               'log files, summary.json and <hwid>.sqlite')
        self.folder.editingFinished.connect(self.folder_changed)
        browse = QtWidgets.QPushButton('Browse ...')
        browse.clicked.connect(self.browse)
        open_btn = QtWidgets.QPushButton('Open')
        open_btn.clicked.connect(lambda: self.open_folder(self.archive_root()))
        rescan = QtWidgets.QPushButton('Rescan')
        rescan.setToolTip('Read the archive folder again (new files are added to the overview and the database)')
        rescan.clicked.connect(self.rescan)
        row.addWidget(QtWidgets.QLabel('Archive'))
        row.addWidget(self.folder, 1)
        row.addWidget(browse)
        row.addWidget(open_btn)
        row.addWidget(rescan)
        lay.addLayout(row)
        row = QtWidgets.QHBoxLayout()
        self.list_btn = QtWidgets.QPushButton('List card')
        self.list_btn.setToolTip('Compare the files on the SD card of the selected device with the archive '
                                 '(device must be reachable)')
        self.list_btn.clicked.connect(self.list_card)
        self.download_btn = QtWidgets.QPushButton('Download')
        self.download_btn.setToolTip('Load what is new on the card of the selected device (selected files only, '
                                     'if files are selected); converted into its database afterwards')
        self.download_btn.clicked.connect(self.download)
        self.cancel_btn = QtWidgets.QPushButton('Cancel')
        self.cancel_btn.clicked.connect(self.cancel)
        self.sd_btn = QtWidgets.QPushButton('SD card')
        self.sd_btn.setToolTip('Log files on the SD card of the selected device: archive (move to /archive on the '
                               'card), delete, or format the card (firmware >= 0.4.44)')
        self.sd_btn.setMenu(sd_ops_menu(self, lambda op: self.sd_op(self.selected_target()[0], op)))
        self.progress = QtWidgets.QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setMaximumWidth(220)
        self.status = QtWidgets.QLabel('')
        row.addWidget(self.list_btn)
        row.addWidget(self.download_btn)
        row.addWidget(self.cancel_btn)
        row.addWidget(self.sd_btn)
        row.addWidget(self.progress)
        row.addWidget(self.status, 1)
        lay.addLayout(row)

        split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        self.tree = QtWidgets.QTreeWidget()
        self.tree.setHeaderLabels(self.TREE_COLUMNS)
        self.tree.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.itemSelectionChanged.connect(self.show_summary)
        self.tree.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.tree_menu)
        self.table = QtWidgets.QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.table_menu)
        self.table.setToolTip('Packets of the devices/files selected on the left. Right click: plot, publish, '
                              'copy the redvypr address')
        split.addWidget(self.tree)
        split.addWidget(self.table)
        split.setSizes([450, 750])
        self.filter = QtWidgets.QLineEdit()
        self.filter.setPlaceholderText('filter the packets: e.g. 003 AND hf0 OR ntc1 -batt')
        self.filter.setClearButtonEnabled(True)
        self.filter.setToolTip('Hides the other rows of the table on the right. ' + FILTER_TOOLTIP)
        self.filter.textChanged.connect(self.apply_filter)
        lay.addWidget(self.filter)
        vsplit = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)
        vsplit.addWidget(split)
        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(500)
        vsplit.addWidget(self.log)
        vsplit.setSizes([450, 90])
        lay.addWidget(vsplit, 1)
        self.table_rows = []        # row -> (hwid, summary row)
        self.update_run_state(False)
        QtCore.QTimer.singleShot(0, self.rescan)

    # --- helpers ---

    def archive_root(self):
        return self.cfg.archive_folder or 'norlog_archive'

    def dev_dir(self, hwid):
        return pathlib.Path(self.archive_root()) / hwid

    def device_entry(self, hwid):
        return next((d for d in getattr(self.widget, 'current_devices', []) if d.get('hwid') == hwid), None)

    def device_label(self, hwid):
        d = self.device_entry(hwid) or {}
        return ' '.join(x for x in (d.get('sn') or '', d.get('desc') or '') if x)

    @staticmethod
    def fmt_time(t):
        return datetime.datetime.fromtimestamp(t).strftime('%Y-%m-%d %H:%M:%S') if t is not None else ''

    @staticmethod
    def fmt_size(n):
        return f'{n / 1024 / 1024:.1f} MB' if n >= 1024 * 1024 else f'{n / 1024:.1f} KB'

    def say(self, text):
        self.log.appendPlainText(f"{time.strftime('%H:%M:%S')} {text}")

    def update_run_state(self, running):
        self.running = running
        busy = self.sync_target is not None
        self.list_btn.setEnabled(running and not busy)
        self.download_btn.setEnabled(running and not busy)
        self.sd_btn.setEnabled(running and not busy)
        self.cancel_btn.setEnabled(busy or self.worker.busy())

    # --- archive ---

    def folder_changed(self):
        text = self.folder.text().strip() or 'norlog_archive'
        if text != self.cfg.archive_folder:
            self.cfg.archive_folder = text
            self.widget.send_config()
            self.card = {}
            self.rescan()

    def browse(self):
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, 'Archive folder', self.archive_root())
        if folder:
            self.folder.setText(folder)
            self.folder_changed()

    @staticmethod
    def open_folder(path):
        path = pathlib.Path(path)
        if path.exists():
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(path.resolve())))

    def rescan(self):
        """Devices of the archive: overview and database of each (only what is new is read)."""
        self.folder.setText(self.archive_root())
        for dev_dir in norlog_datafiles.device_dirs(self.archive_root()):
            self.worker.add('scan', dev_dir)
            self.worker.add('convert', dev_dir, sn=(self.device_entry(dev_dir.name) or {}).get('sn') or None)
        self.update_run_state(self.running)
        self.rebuild_tree()

    def on_worker_progress(self, hwid, phase, done, total, name):
        what = 'Reading' if phase == 'scan' else 'Converting into the database'
        self.progress.setValue(int(100 * done / total) if total else 0)
        self.status.setText(f'{hwid}: {what} file {done} of {total} {name}')
        if phase == 'convert':
            self.db_state[hwid] = f'converting {done}/{total}'
            self.set_device_column(hwid)
        self.update_run_state(self.running)

    def on_worker_done(self, hwid, phase, res, error):
        if error:
            self.say(f'{hwid}: {phase} FAILED: {error}')
            self.db_state[hwid] = 'error' if phase == 'convert' else self.db_state.get(hwid, '')
        elif phase == 'scan':
            self.infos[hwid] = res
        else:
            db = res.get('db')
            if res.get('files'):
                self.say(f"{hwid}: {norlog_convert.summary(res, db)}")
            name = register_datasource(getattr(self.widget.device, 'redvypr', None), db) if db else None
            if name:
                self.datasources[hwid] = name
            self.db_state[hwid] = (f'data source "{name}"' if name else 'converted') if db else ''
        if not self.worker.busy():
            self.progress.setValue(100)
            self.status.setText('')
        self.rebuild_tree()
        self.update_run_state(self.running)

    # --- tree ---

    def selection(self):
        """{hwid: None (whole device) or [file names]} of the tree selection."""
        sel = {}
        for item in self.tree.selectedItems():
            kind = item.data(0, QtCore.Qt.ItemDataRole.UserRole)
            if not kind:
                continue
            if kind[0] == 'dev':
                sel[kind[1]] = None
            elif sel.get(kind[1], []) is not None:
                sel.setdefault(kind[1], []).append(kind[2])
        return sel

    def set_device_column(self, hwid):
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            if item.data(0, QtCore.Qt.ItemDataRole.UserRole) == ('dev', hwid):
                item.setText(6, self.db_state.get(hwid, ''))

    def rebuild_tree(self):
        selected = {tuple(i.data(0, QtCore.Qt.ItemDataRole.UserRole) or ()) for i in self.tree.selectedItems()}
        expanded = {self.tree.topLevelItem(i).data(0, QtCore.Qt.ItemDataRole.UserRole)
                    for i in range(self.tree.topLevelItemCount()) if self.tree.topLevelItem(i).isExpanded()}
        self.tree.blockSignals(True)
        self.tree.clear()
        # devices of the archive, of "List card" and the reachable ones (to list/download a first time)
        hwids = ({d.name for d in norlog_datafiles.device_dirs(self.archive_root())} | set(self.card) |
                 {d['hwid'] for d in getattr(self.widget, 'current_devices', []) if d.get('hwid')})
        for hwid in sorted(hwids):
            info = self.infos.get(hwid, {})
            local = dict(norlog_datafiles.data_files(self.dev_dir(hwid))) if self.dev_dir(hwid).is_dir() else {}
            card = {n: e for n, e in self.card.get(hwid, {}).items() if n.endswith('.cbor')}
            label = self.device_label(hwid)
            dev = QtWidgets.QTreeWidgetItem([f'{hwid} {label}'.strip(), self.fmt_size(sum(local.values())), '', '',
                                             '', '', self.db_state.get(hwid, '')])
            dev.setData(0, QtCore.Qt.ItemDataRole.UserRole, ('dev', hwid))
            packets = 0
            t_all = []
            for name in sorted(set(local) | set(card)):
                n, t0, t1 = norlog_datafiles.file_info(info, name)
                packets += n or 0
                t_all += [t for t in (t0, t1) if t is not None]
                c = card.get(name)
                item = QtWidgets.QTreeWidgetItem([name, self.fmt_size(local.get(name, 0)) if name in local else '',
                                                  '' if n is None else str(n), self.fmt_time(t0), self.fmt_time(t1),
                                                  self.CARD_TEXT.get(c['state'], c['state']) if c else '', ''])
                item.setData(0, QtCore.Qt.ItemDataRole.UserRole, ('file', hwid, name))
                if name not in local:
                    for col in range(len(self.TREE_COLUMNS)):
                        item.setForeground(col, QtGui.QColor('gray'))
                if c and c['state'] == 'mismatch':
                    item.setForeground(5, QtGui.QColor('red'))
                dev.addChild(item)
                if ('file', hwid, name) in selected:
                    item.setSelected(True)
            dev.setText(2, str(packets) if packets else '')
            dev.setText(3, self.fmt_time(min(t_all)) if t_all else '')
            dev.setText(4, self.fmt_time(max(t_all)) if t_all else '')
            if card:
                todo = sum(1 for e in card.values() if e['state'] not in ('unchanged', 'fetched'))
                dev.setText(5, f'{todo} file(s) to load' if todo else 'all loaded')
            self.tree.addTopLevelItem(dev)
            dev.setExpanded(('dev', hwid) in expanded)
            if ('dev', hwid) in selected:
                dev.setSelected(True)
        self.tree.blockSignals(False)
        for col in range(1, len(self.TREE_COLUMNS)):
            self.tree.resizeColumnToContents(col)
        if not self.tree.selectedItems() and self.tree.topLevelItemCount():
            self.tree.topLevelItem(0).setSelected(True)
        self.show_summary()

    def tree_menu(self, point):
        item = self.tree.itemAt(point)
        if item is None:
            return
        kind = item.data(0, QtCore.Qt.ItemDataRole.UserRole)
        hwid = kind[1]
        menu = QtWidgets.QMenu(self)
        menu.addAction('Open folder', lambda: self.open_folder(self.dev_dir(hwid)))
        act = menu.addAction('List card', self.list_card)
        act.setEnabled(self.list_btn.isEnabled())
        act = menu.addAction('Download', self.download)
        act.setEnabled(self.download_btn.isEnabled())
        menu.addSeparator()
        menu.addAction('Rebuild database', lambda: self.rebuild_db(hwid))
        menu.addSeparator()
        on_card = self.running and self.device_entry(hwid) is not None
        for text, op in SD_OPS_MENU:
            act = menu.addAction(text, lambda o=op: self.sd_op(hwid, o))
            act.setEnabled(on_card)
        menu.exec(self.tree.viewport().mapToGlobal(point))

    def sd_op(self, hwid, op, parent=None):
        """Archive/delete the log files or format the SD card of the device (firmware >= 0.4.44)."""
        parent = parent or self
        if hwid is None:
            self.say('Select one device (or files of one device)')
            return False
        d = self.device_entry(hwid)
        if d is None:
            self.say(f'{hwid} is not in the device list (not reachable)')
            return False
        label = f"{hwid} {self.device_label(hwid)}".strip()
        name = ''
        if op == 'archive':
            name, ok = QtWidgets.QInputDialog.getText(
                parent, 'Archive log files', f'{label}: move /log on the card to /archive/<name>_<date_time>; '
                                           f'logging continues in a new /log.\nName (letters, digits, - and _, '
                                           f'at most 32):', text='log')
            if not ok:
                return False
            name = name.strip()
            if not ot_cli.SD_NAME_RE.fullmatch(name):
                self.say(f'invalid archive name {name!r}')
                QtWidgets.QMessageBox.warning(parent, 'SD card', f'Invalid archive name {name!r}: letters, digits, '
                                                                 f'- and _, at most 32')
                return False
        else:
            text = (f'{label}: delete ALL log files in /log on the card (data, index, catalog)? Files not '
                    f'downloaded are lost.' if op == 'delete' else
                    f'{label}: FORMAT the SD card? Everything on it is lost (log files, archive, firmware '
                    f'files, autoexec.txt).')
            if QtWidgets.QMessageBox.warning(
                    parent, 'SD card', text, QtWidgets.QMessageBox.StandardButton.Yes |
                    QtWidgets.QMessageBox.StandardButton.Cancel,
                    QtWidgets.QMessageBox.StandardButton.Cancel) != QtWidgets.QMessageBox.StandardButton.Yes:
                return False
        self.widget.device.thread_command('sd_op', {'target': self.widget.device_key(d), 'op': op, 'name': name})
        self.say(f'{hwid}: SD card {op} ...')
        return True

    def on_sd_op_result(self, data):
        hwid = self.hwid_of_target(data.get('target')) or data.get('target')
        self.say(f"{hwid}: SD card {data.get('op')} {'OK' if data.get('ok') else 'ERROR'}: "
                 f"{data.get('message', '')}")
        if data.get('ok'):
            self.card.pop(hwid, None)       # the files on the card changed: "List card" again
            self.rebuild_tree()

    def rebuild_db(self, hwid):
        db = norlog_datafiles.db_path(self.dev_dir(hwid))
        if QtWidgets.QMessageBox.question(
                self, 'Rebuild database', f'Delete {db} and convert all data files of {hwid} again?') != \
                QtWidgets.QMessageBox.StandardButton.Yes:
            return
        rv = getattr(self.widget.device, 'redvypr', None)
        name = self.datasources.pop(hwid, None)
        if rv is not None and name and hasattr(rv, 'remove_datasource'):
            rv.remove_datasource(name)          # closes the reader of the file
        self.worker.add('convert', self.dev_dir(hwid), sn=(self.device_entry(hwid) or {}).get('sn') or None,
                        rebuild=True)
        self.update_run_state(self.running)

    # --- card: list and download (thread of the gateway) ---

    def selected_target(self):
        """(hwid, device key) of the device selected in the tree, key None if it is not in the device list."""
        sel = self.selection()
        if len(sel) != 1:
            return None, None
        hwid = next(iter(sel))
        d = self.device_entry(hwid)
        return hwid, (self.widget.device_key(d) if d else None)

    def _target_or_warn(self):
        hwid, key = self.selected_target()
        if hwid is None:
            self.say('Select one device (or files of one device)')
        elif key is None:
            self.say(f'{hwid} is not in the device list (not reachable)')
        return hwid, key

    def list_card(self):
        hwid, key = self._target_or_warn()
        if key is None:
            return
        self.sync_target = hwid
        self.widget.device.thread_command('data_list', {'target': key, 'folder': self.archive_root()})
        self.status.setText(f'{hwid}: reading the file list of the card ...')
        self.update_run_state(self.running)

    def download(self):
        hwid, key = self._target_or_warn()
        if key is None:
            return
        names = self.selection()[hwid]
        args = {'target': key, 'folder': self.archive_root()}
        if names:
            args['stems'] = sorted({norlog_archive.file_stem(n) for n in names})
            args['reload'] = [n for n, e in self.card.get(hwid, {}).items()
                              if e['state'] == 'mismatch' and norlog_archive.file_stem(n) in args['stems']]
        self.sync_target = hwid
        self.widget.device.thread_command('data_sync', args)
        self.status.setText(f'{hwid}: download ...')
        self.progress.setValue(0)
        self.update_run_state(self.running)

    def cancel(self):
        if self.sync_target is not None:
            self.widget.device.thread_command('sync_cancel', {})
        self.worker.cancel()

    def hwid_of_target(self, target):
        d = next((d for d in getattr(self.widget, 'current_devices', [])
                  if self.widget.device_key(d) == target), None)
        return (d or {}).get('hwid')

    def on_sync_message(self, packetid, data):
        """Messages of 'data_list'/'data_sync' (also those started in the device settings)."""
        hwid = self.hwid_of_target(data.get('target')) or (pathlib.Path(data['dir']).name if data.get('dir')
                                                           else None)
        if packetid == 'sync_progress':
            if hwid == self.sync_target:
                total = data.get('total') or 0
                self.progress.setValue(int(100 * data.get('done', 0) / total) if total else 0)
                if data.get('file'):
                    self.status.setText(f"{hwid}: {data['file']} ({data.get('rate', 0):.1f} KB/s)")
            # also a download started in the device settings
            if hwid and not data.get('catalog') and not data.get('verify'):
                self._track_file(hwid, pathlib.PurePath(data.get('file') or '').name)
        elif packetid == 'sync_list':
            if data.get('ok'):
                hwid = data.get('hwid') or hwid
                self.card[hwid] = {f['name']: f for f in data.get('files', [])}
                self.say(f"{hwid}: {len([n for n in self.card[hwid] if n.endswith('.cbor')])} data file(s) on "
                         f"the card")
            else:
                self.say(f"{hwid or data.get('target')}: list FAILED: {data.get('message', '')}")
            self._sync_finished(hwid)
        elif packetid == 'sync_result':
            self.say(f"{hwid or data.get('target')}: download {'OK' if data.get('ok') else 'ERROR'}: "
                     f"{data.get('message', '')}")
            if data.get('dir'):
                hwid = pathlib.Path(data['dir']).name
                # states shown during the download: the result decides
                for e in self.card.get(hwid, {}).values():
                    if e['state'] in ('loading', 'fetched'):
                        e['state'] = e.pop('before', 'new')
                for f in data.get('files') or []:
                    e = self.card.get(hwid, {}).get(f['name'])
                    if e is not None and f.get('new') == e.get('card'):
                        e['state'] = 'unchanged'
                self.worker.add('scan', data['dir'])
                self.worker.add('convert', data['dir'], sn=(self.device_entry(hwid) or {}).get('sn') or None)
            self._sync_finished(hwid)

    def _track_file(self, hwid, name):
        """Download progress: the previous file is loaded, name is loading (tree updated per file)."""
        if not name or name == self.sync_file:
            return
        card = self.card.get(hwid, {})
        prev = card.get(self.sync_file)
        if prev is not None and prev['state'] == 'loading':
            prev['state'] = 'fetched'
        e = card.get(name)
        if e is not None and e['state'] not in ('unchanged', 'loading', 'fetched'):
            e['before'] = e['state']
            e['state'] = 'loading'
        self.sync_file = name
        self.rebuild_tree()             # also the new file and its size in the archive

    def _sync_finished(self, hwid):
        self.sync_file = None
        if self.sync_target is not None and (hwid is None or hwid == self.sync_target):
            self.sync_target = None
            self.status.setText('')
            self.progress.setValue(100)
        self.update_run_state(self.running)
        self.rebuild_tree()

    # --- overview ---

    def show_summary(self):
        self.table_rows = []
        for hwid, names in sorted(self.selection().items()):
            info = self.infos.get(hwid)
            if info is None:
                continue
            for r in norlog_datafiles.summary_rows(info, names):
                self.table_rows.append((hwid, r))
        self.table.setRowCount(len(self.table_rows))
        for row, (hwid, r) in enumerate(self.table_rows):
            tag = LiveDataTab.TAG_OF_TYPE.get(r['base'])
            addr = RedvyprAddress(datakey=r['key'] or None, deviceid=hwid,
                                  packetid=r['type']).to_address_string()
            cells = [self.device_label(hwid).split(' ')[0] or '', hwid, r['type'],
                     f"{r['base']} ({tag})" if tag else r['base'], r['key'], r['unit'], str(r['count']),
                     self.fmt_time(r['t_min']), self.fmt_time(r['t_max']), str(r['lost']), str(r['boots']), addr]
            for col, text in enumerate(cells):
                item = QtWidgets.QTableWidgetItem(text)
                if col == self.COLUMNS.index('Value') and not r['numeric']:
                    item.setForeground(QtGui.QColor('gray'))
                    item.setToolTip('not a number: cannot be plotted')
                self.table.setItem(row, col, item)
        self.table.resizeColumnsToContents()
        self.apply_filter()

    def apply_filter(self, *_args):
        groups = parse_filter(self.filter.text())
        for row in range(self.table.rowCount()):
            text = ' '.join(self.table.item(row, c).text() for c in range(len(self.COLUMNS))
                            if self.table.item(row, c) is not None)
            self.table.setRowHidden(row, not filter_matches(groups, text))

    def selected_rows(self):
        return [self.table_rows[r] for r in sorted({i.row() for i in self.table.selectedIndexes()})
                if r < len(self.table_rows)]

    def table_menu(self, point):
        item = self.table.itemAt(point)
        if item is None:
            return
        rows = self.selected_rows()
        lines, missing = [], set()
        for hwid, r in rows:
            if not r['numeric'] or not r['key']:
                continue
            source = self.datasources.get(hwid)
            if source is None:
                missing.add(hwid)
                continue
            addr = RedvyprAddress(datakey=r['key'], deviceid=hwid, packetid=r['type']).to_address_string()
            name = f"{self.device_label(hwid).split(' ')[0] or hwid} {r['key']} (SD)"
            lines.append(plot_line(addr, name, r['unit'], source))
        menu = QtWidgets.QMenu(self)
        add_plot_actions(menu, self.widget, lines, self.say,
                         disabled_text=' (database not ready yet)' if missing else ' (no numeric value selected)')
        menu.addSeparator()
        types = {}
        for hwid, r in rows:
            types.setdefault(hwid, {})[r['type']] = r['count']
        n = sum(sum(t.values()) for t in types.values())
        act = menu.addAction(f'Publish packets ({n} packet(s) of {sum(len(t) for t in types.values())} type(s)) ...',
                             lambda: self.publish(types))
        act.setEnabled(bool(n) and self.running)
        if not self.running:
            act.setToolTip('the gateway device must be running')
        menu.addSeparator()
        clipboard = QtWidgets.QApplication.clipboard()
        addr = self.table.item(item.row(), self.COLUMNS.index('Redvypr address'))
        if addr is not None:
            menu.addAction('Copy redvypr address', lambda: clipboard.setText(addr.text()))
        menu.addAction('Copy cell', lambda: clipboard.setText(item.text()))
        menu.exec(self.table.viewport().mapToGlobal(point))

    def publish(self, types):
        """Publish the packets of the selected types (of the selected files) into redvypr."""
        sel = self.selection()
        n = sum(sum(t.values()) for t in types.values())
        if QtWidgets.QMessageBox.question(
                self, 'Publish packets', f'Publish {n} packet(s) with their measurement time into redvypr '
                                         f'(e.g. for writers or plots that subscribe to them)?') != \
                QtWidgets.QMessageBox.StandardButton.Yes:
            return
        for hwid, t in types.items():
            self.widget.device.thread_command('publish_archive', {'dir': str(self.dev_dir(hwid)),
                                                                  'names': sel.get(hwid), 'types': sorted(t)})
        self.say(f'Publishing {n} packet(s) ...')

    def on_publish_result(self, data):
        self.say(f"{pathlib.Path(data.get('dir', '')).name}: {'OK' if data.get('ok') else 'ERROR'}: "
                 f"{data.get('message', '')}")


def _sqlite_channel_config(gateway):
    """
    sqlite_writer configuration: the packets of this gateway as they are (raw data, no flat table), each
    packet once (uid_keys boot, packet_num: also with the same packets converted from the SD card into
    the same file).
    """
    from redvypr.devices.db import sqlite_writer
    from redvypr.devices.db.db_config_util import DbTableConfig
    cfg = sqlite_writer.DeviceCustomConfig()
    cfg.database = cfg.database.model_copy(deep=True)
    cfg.database.filepath = f'{gateway}.sqlite'
    cfg.database.write_config.name = f'norlog gateway {gateway}'
    addresses = save_addresses(gateway, [])
    cfg.database.write_config.tables = {
        'redvypr_raw': DbTableConfig(tablename='redvypr_raw', tabletype='redvypr_datapacket', addresses=addresses,
                                     skip_duplicates=True, uid_keys=norlog_convert.UID_KEYS)}
    return cfg


# "Save data" channels: label -> (redvypr device module, configuration for a gateway)
SAVE_CHANNEL_TYPES = {'SQLite': ('sqlite_writer', _sqlite_channel_config)}


def save_addresses(gateway, packetids):
    """Subscriptions of a channel: all packets of the gateway or only these packet IDs (packet types)."""
    if not packetids:
        return [f"@p:'{gateway}'"]
    return [f"@p:'{gateway}' and i:'{p}'" for p in packetids]


def save_channel_packetids(dev):
    """Packet IDs the channel saves (from its table addresses), [] = all packets of the gateway."""
    tables = getattr(getattr(getattr(dev.custom_config, 'database', None), 'write_config', None), 'tables', {})
    ids = []
    for t in tables.values():
        for a in t.addresses:
            ids += [p for p in re.findall(r"\bi:'([^']*)'", a) if p not in ids]
    return ids


def save_channel_file(dev):
    db = getattr(dev.custom_config, 'database', None)
    return getattr(db, 'filepath', '') or '?'


class SaveOptionsDialog(QtWidgets.QDialog):
    """
    Options of "Save data": the channels are writer devices of redvypr (for now sqlite_writer) that
    subscribe to the packets of this gateway; here: add, remove, file and packet types. All other
    settings in the device itself (device list of redvypr).
    """

    def __init__(self, widget):
        super().__init__(widget)
        self.widget = widget
        self.setWindowTitle(f'{widget.device.name}: save data')
        self.setModal(False)
        self.resize(820, 460)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(QtWidgets.QLabel('Channels: writer devices of redvypr that save the data of this gateway. '
                                       '"Save data" starts and stops them.'))
        self.table = QtWidgets.QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(['Device', 'Type', 'State', 'File'])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.table.itemSelectionChanged.connect(self.select)
        lay.addWidget(self.table, 1)
        row = QtWidgets.QHBoxLayout()
        add = QtWidgets.QToolButton()
        add.setText('Add')
        add.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QtWidgets.QMenu(add)
        for kind in SAVE_CHANNEL_TYPES:
            menu.addAction(kind, lambda k=kind: self.add_channel(k))
        add.setMenu(menu)
        self.remove_button = QtWidgets.QPushButton('Remove')
        self.remove_button.clicked.connect(self.remove_channel)
        row.addWidget(add)
        row.addWidget(self.remove_button)
        row.addStretch(1)
        lay.addLayout(row)
        self.editor = QtWidgets.QGroupBox('Channel')
        form = QtWidgets.QFormLayout(self.editor)
        file_row = QtWidgets.QHBoxLayout()
        self.e_file = QtWidgets.QLineEdit()
        self.e_file.setToolTip('SQLite file; the writer makes <name>_<count>_<date>.sqlite of it unless it '
                               'continues one file (settings of the device)')
        browse = QtWidgets.QToolButton()
        browse.setText('...')
        browse.clicked.connect(self.browse_file)
        file_row.addWidget(self.e_file, 1)
        file_row.addWidget(browse)
        form.addRow('File', file_row)
        types = QtWidgets.QWidget()
        grid = QtWidgets.QGridLayout(types)
        grid.setContentsMargins(0, 0, 0, 0)
        self.e_all = QtWidgets.QCheckBox('all packets of the gateway')
        self.e_all.toggled.connect(self.all_toggled)
        grid.addWidget(self.e_all, 0, 0, 1, 4)
        self.e_types = {}
        for i, name in enumerate(t for t in ot_cli.PACKET_TYPES if not t.startswith('adcseq')):
            cb = QtWidgets.QCheckBox(name)
            grid.addWidget(cb, 1 + i // 4, i % 4)
            self.e_types[name] = cb
        self.e_other = QtWidgets.QLineEdit()
        self.e_other.setPlaceholderText('more packet IDs, e.g. ADC sequences by sensor name: adc_brd hfm; info')
        grid.addWidget(self.e_other, 3, 0, 1, 4)
        form.addRow('Packet types', types)
        self.apply_button = QtWidgets.QPushButton('Apply')
        self.apply_button.setToolTip('Store file and packet types in the device (a running device is restarted)')
        self.apply_button.clicked.connect(self.apply)
        hint = QtWidgets.QLabel('More settings (storage, new files, tables): the device itself in the device '
                                'list of redvypr.')
        hint.setWordWrap(True)
        form.addRow(self.apply_button, hint)
        lay.addWidget(self.editor)
        self.log = QtWidgets.QLabel('')
        lay.addWidget(self.log)
        close = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        lay.addWidget(close)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.update_states)
        self.timer.start(1000)
        self.refresh()

    def refresh(self):
        selected = self.current_name()
        channels = self.widget.save_channel_devices()
        self.table.blockSignals(True)
        self.table.setRowCount(len(channels))
        for row, (name, dev) in enumerate(channels):
            kind = next((k for k, (m, _f) in SAVE_CHANNEL_TYPES.items()
                         if dev is not None and str(dev.devicemodulename).split('.')[-1] == m), '?')
            for col, text in enumerate([name, kind, '', '' if dev is None else save_channel_file(dev)]):
                self.table.setItem(row, col, QtWidgets.QTableWidgetItem(text))
        self.table.blockSignals(False)
        self.update_states()
        names = [n for n, _d in channels]
        if names:
            self.table.selectRow(names.index(selected) if selected in names else 0)
        self.select()

    def update_states(self):
        for row, (_name, dev) in enumerate(self.widget.save_channel_devices()):
            item = self.table.item(row, 2)
            if item is not None:
                item.setText('missing (removed from redvypr)' if dev is None else
                             'running' if dev.thread_running() else 'stopped')

    def current_name(self):
        rows = self.table.selectionModel().selectedRows()
        item = self.table.item(rows[0].row(), 0) if rows else None
        return item.text() if item is not None else None

    def current_device(self):
        return dict(self.widget.save_channel_devices()).get(self.current_name())

    def select(self):
        dev = self.current_device()
        self.editor.setEnabled(dev is not None)
        self.remove_button.setEnabled(self.current_name() is not None)
        if dev is None:
            return
        self.editor.setTitle(f'Channel {dev.name}')
        self.e_file.setText(save_channel_file(dev))
        ids = save_channel_packetids(dev)
        self.e_all.setChecked(not ids)
        for name, cb in self.e_types.items():
            cb.setChecked(name in ids)
        self.e_other.setText(' '.join(i for i in ids if i not in self.e_types))
        self.all_toggled(not ids)

    def all_toggled(self, checked):
        for cb in self.e_types.values():
            cb.setEnabled(not checked)
        self.e_other.setEnabled(not checked)

    def browse_file(self):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, 'SQLite file', self.e_file.text(), 'SQLite (*.sqlite *.db);;All files (*)',
            options=QtWidgets.QFileDialog.Option.DontConfirmOverwrite)
        if path:
            self.e_file.setText(path)

    def add_channel(self, kind):
        dev = self.widget.create_save_channel(kind)
        if dev is not None and self.widget.cfg.save_data:
            dev.thread_start()
        self.refresh()
        if dev is not None:
            self.table.selectRow(self.table.rowCount() - 1)
        self.log.setText(f'Added {dev.name}' if dev is not None else 'Could not add the device')

    def remove_channel(self):
        name = self.current_name()
        if name is None:
            return
        answer = QtWidgets.QMessageBox.question(
            self, 'Remove channel', f'Remove the channel {name} and its device from redvypr? (The files stay.)')
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        self.widget.remove_save_channel(name)
        self.refresh()
        self.log.setText(f'Removed {name}')

    def apply(self):
        dev = self.current_device()
        if dev is None:
            return
        path = self.e_file.text().strip()
        if not path:
            QtWidgets.QMessageBox.warning(self, 'Save data', 'The channel needs a file.')
            return
        ids = [] if self.e_all.isChecked() else (
            [n for n, cb in self.e_types.items() if cb.isChecked()] + self.e_other.text().replace(',', ' ').split())
        db = dev.custom_config.database
        db.filepath = path
        for t in db.write_config.tables.values():
            t.addresses = save_addresses(self.widget.device.name, ids)
        if dev.thread_running():
            dev.thread_stop()
            restart = QtCore.QTimer(self)

            def start_when_stopped():
                if not dev.thread_running():
                    restart.stop()
                    dev.thread_start()
            restart.timeout.connect(start_when_stopped)
            restart.start(200)
            self.log.setText(f'{dev.name}: stored, restarting')
        else:
            self.log.setText(f'{dev.name}: stored (used at the next start)')
        self.refresh()


class ProvisionWorker(QtCore.QThread):
    """Stores the dataset on a node at a serial port (gateway not running), without blocking the GUI."""
    message = QtCore.pyqtSignal(bool, str)              # ok, text (progress for the console)
    finished_result = QtCore.pyqtSignal(bool, str)      # ok, text

    def __init__(self, port, baud, dataset, parent=None):
        super().__init__(parent)
        self.port, self.baud, self.dataset = port, baud, dataset

    def run(self):
        try:
            ser = serial.Serial(self.port, self.baud, timeout=0.05)
        except (serial.SerialException, OSError) as exc:
            self.finished_result.emit(False, f'Could not open {self.port}: {exc}')
            return
        try:
            cli = ot_cli.OtCli(ser, ot_cli.LineReader(), lambda line, is_resp: None)
            self.message.emit(True, f'Provisioning {self.port} ...')
            st = ot_cli.provision_node(cli, self.dataset)
            if st['attached']:
                text = f"{self.port} joined the network as {st['state']} (extaddr {st['extaddr']})"
            else:
                text = (f"{self.port}: dataset stored, but not attached yet (state {st['state']!r}). "
                        f"Out of range or no leader running?")
            self.message.emit(st['attached'], text)
            self.finished_result.emit(st['attached'], text)
        except Exception as exc:        # shown in the GUI, the GUI must not die
            text = f'{self.port}: {type(exc).__name__}: {exc}'
            self.message.emit(False, text)
            self.finished_result.emit(False, text)
        finally:
            ser.close()


class ConvertWorker(QtCore.QThread):
    """Converts *.cbor files into an SQLite database (norlog_convert) without blocking the GUI."""
    progress = QtCore.pyqtSignal(int, int, str)
    finished_result = QtCore.pyqtSignal(dict, str)     # result, error text

    def __init__(self, files, db_path, sn=None, flat=True, parent=None):
        super().__init__(parent)
        self.files, self.db_path, self.sn, self.flat = files, db_path, sn, flat

    def run(self):
        try:
            res = norlog_convert.convert(self.files, self.db_path, sn=self.sn, flat=self.flat,
                                         progress=lambda i, n, name: self.progress.emit(i, n, name),
                                         cancel=self.isInterruptionRequested)
        except Exception as exc:        # shown in the dialog, the GUI must not die
            self.finished_result.emit({}, f'{type(exc).__name__}: {exc}')
            return
        self.finished_result.emit(res, '')


class AdcCalibrationDialog(QtWidgets.QDialog):
    """
    Calibration of one channel of the ADC sequence, stored and applied on the device:
    - Polynomial (firmware >= 0.4.16): y = c0 + c1*x + ... + c5*x^5, x = value of the step
    - NTC (firmware >= 0.4.17), like redvypr's CalibrationNTC: R = x * R_ref,
      T = 1 / (c0 + c1*ln(R) + ...) - Toff
    The kind chosen in the dropdown decides which parameters are shown: Linear (factor and offset, e.g. heat
    flux sensors, stored as polynomial of order 1), Polynomial (coefficients) or NTC. Calibrations come from the
    metadata ("From metadata ...") or a redvypr calibration file.
    """

    SCALES = {'V': 1.0, 'mV': 1e-3, 'µV': 1e-6}
    KIND_LABELS = {'linear': 'Linear (factor, offset)', 'poly': 'Polynomial', 'ntc': 'NTC (Steinhart-Hart / Hoge, as redvypr CalibrationNTC)'}

    def __init__(self, parent, name, x_unit, cal=None, x_value=None, preset=None, board_scale=None,
                 catalog=None, slot_info=None):
        """
        preset: adc_setups.ChannelCal of the setup profile, used for a new calibration (cal None).
        board_scale: (R_ref in Ohm, text) of the item of the channel (e.g. R1 of the breakout), offered
        for the NTC scale and used for a new calibration.
        catalog: function that returns the calibrations of the metadata (item_calibration.CalibrationEntry
        list) for "From metadata ..."; slot_info: what the slot of the channel says ({types, sn, itemtype,
        output}, see redvypr.devices.sensors.calibration.calibration_picker), preselects the filters.
        """
        super().__init__(parent)
        self.catalog = catalog
        self.slot_info = slot_info or {}
        self.setWindowTitle(f'Calibration {name}')
        preset = preset if cal is None else None
        self.name = name
        self.x_unit = x_unit
        self.x_value = x_value
        self.calibration = None
        self.delete_requested = False
        lay = QtWidgets.QVBoxLayout(self)
        xu = {'degC': '°C', '1': 'U_in/U_ref'}.get(x_unit, x_unit)
        self.xu = xu
        head = QtWidgets.QLabel(f'<b>{name}</b>: x = value of the step [{xu}]'
                                + (f', last measured x = {x_value:.7g}' if x_value is not None else ''))
        head.setWordWrap(True)
        lay.addWidget(head)
        if preset is not None and preset.hint:
            hint = QtWidgets.QLabel(f'Setup profile: {preset.hint}')
            hint.setStyleSheet('color: gray;')
            lay.addWidget(hint)

        form = QtWidgets.QGridLayout()
        self.kind = QtWidgets.QComboBox()
        for kind, label in self.KIND_LABELS.items():
            self.kind.addItem(label, kind)
        self.kind.currentIndexChanged.connect(self.kind_changed)
        self.formula = QtWidgets.QLabel('')
        self.formula.setStyleSheet('color: gray;')
        self.unit = QtWidgets.QLineEdit(cal.unit if cal else (preset.unit if preset else ''))
        self.unit.setPlaceholderText('e.g. W/m2, degC, Pa')
        self.unit.setMaxLength(poly_calibration.UNIT_MAX)
        self.unit.textChanged.connect(self.update_preview)
        self.ident = QtWidgets.QLineEdit(cal.id if cal else '')
        self.ident.setPlaceholderText('optional, e.g. serial number of the sensor')
        self.ident.setMaxLength(poly_calibration.ID_MAX)
        self.scale = QtWidgets.QLineEdit(f'{cal.scale:.12g}' if cal and cal.kind == 'ntc' else
                                         (f'{preset.scale:.12g}' if preset and preset.kind == 'ntc' else '10000'))
        self.scale.setToolTip('R = x * R_ref: the reference resistor of a ratiometric measurement (x = R/R_ref); '
                              '1 if x is already the resistance in Ohm')
        self.scale.textChanged.connect(self.update_preview)
        self.board_scale = board_scale
        if board_scale is not None and cal is None:
            self.scale.setText(f'{board_scale[0]:.12g}')
        self.toff = QtWidgets.QLineEdit(f'{cal.toff:.12g}' if cal and cal.kind == 'ntc' else '273.15')
        self.toff.setToolTip('T = 1/(...) - Toff; 273.15 for degC')
        self.toff.textChanged.connect(self.update_preview)
        form.addWidget(QtWidgets.QLabel('Kind'), 0, 0)
        form.addWidget(self.kind, 0, 1, 1, 3)
        form.addWidget(self.formula, 1, 0, 1, 4)
        form.addWidget(QtWidgets.QLabel('Unit of y'), 2, 0)
        form.addWidget(self.unit, 2, 1)
        form.addWidget(QtWidgets.QLabel('Id'), 2, 2)
        form.addWidget(self.ident, 2, 3)
        self.ntc_widgets = [QtWidgets.QLabel('R_ref [Ohm]'), self.scale, QtWidgets.QLabel('Toff'), self.toff]
        for i, wdg in enumerate(self.ntc_widgets):
            form.addWidget(wdg, 3, i)
        self.board_scale_btn = None
        if board_scale is not None:
            self.board_scale_btn = QtWidgets.QPushButton(f'R_ref = {board_scale[1]}: {board_scale[0]:.12g} Ohm')
            self.board_scale_btn.setToolTip('Take R_ref from the item of the channel (Items window of redvypr)')
            self.board_scale_btn.clicked.connect(lambda: self.scale.setText(f'{self.board_scale[0]:.12g}'))
            form.addWidget(self.board_scale_btn, 4 + (poly_calibration.ORDER_MAX + 2) // 2, 0, 1, 4)
            self.ntc_widgets.append(self.board_scale_btn)
        self.coeffs = []
        self.coeff_widgets = []
        for i in range(poly_calibration.ORDER_MAX + 1):
            edit = QtWidgets.QLineEdit()
            if cal and i < len(cal.coeffs):
                edit.setText(f'{cal.coeffs[i]:.12g}')
            edit.textChanged.connect(self.update_preview)
            self.coeffs.append(edit)
            label = QtWidgets.QLabel(f'c{i}')
            self.coeff_widgets += [label, edit]
            form.addWidget(label, 4 + i // 2, 2 * (i % 2))
            form.addWidget(edit, 4 + i // 2, 2 * (i % 2) + 1)
        # linear: y = offset + factor * x, the factor in unit of y per unit of x
        self.factor = QtWidgets.QLineEdit()
        self.factor.setPlaceholderText('e.g. 71.364')
        self.factor_scale = QtWidgets.QComboBox()
        self.factor_scale.addItems(list(self.SCALES) if x_unit == 'V' else [xu])
        if x_unit == 'V':
            self.factor_scale.setCurrentText('mV')   # as calibration_HF_SI of heat flux sensors: W/m2 per mV
        self.offset = QtWidgets.QLineEdit()
        self.offset.setPlaceholderText('0')
        self.factor.textChanged.connect(self.update_preview)
        self.factor_scale.currentIndexChanged.connect(self.update_preview)
        self.offset.textChanged.connect(self.update_preview)
        self.lin_widgets = [QtWidgets.QLabel('Factor'), self.factor, QtWidgets.QLabel('y per'),
                            self.factor_scale, QtWidgets.QLabel('Offset'), self.offset]
        lin_grid = QtWidgets.QGridLayout()
        for wdg, (r, c) in zip(self.lin_widgets, ((0, 0), (0, 1), (0, 2), (0, 3), (1, 0), (1, 1))):
            lin_grid.addWidget(wdg, r, c)
        lin_grid.setColumnStretch(1, 1)
        form.addLayout(lin_grid, 3, 0, 2, 4)

        lay.addLayout(form)

        row = QtWidgets.QHBoxLayout()
        meta_btn = QtWidgets.QPushButton('From metadata ...')
        meta_btn.setToolTip('Choose one of the calibrations of the loaded metadata (libraries): filtered by '
                            'the sensor in the slot of the channel and the types the slot suggests')
        meta_btn.setEnabled(self.catalog is not None)
        meta_btn.clicked.connect(self.pick_from_metadata)
        row.addWidget(meta_btn)
        load_btn = QtWidgets.QPushButton('Load redvypr calibration ...')
        load_btn.setToolTip('Calibration file of redvypr (calibration device): ntc, polynom, linearfactor, heatflow')
        load_btn.clicked.connect(self.load_redvypr)
        save_btn = QtWidgets.QPushButton('Save as redvypr calibration ...')
        save_btn.clicked.connect(self.save_redvypr)
        row.addWidget(load_btn)
        row.addWidget(save_btn)
        row.addStretch(1)
        lay.addLayout(row)

        self.preview = QtWidgets.QLabel('')
        self.preview.setWordWrap(True)
        self.preview.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.preview)
        buttons = QtWidgets.QDialogButtonBox()
        apply_btn = buttons.addButton('Apply to device', QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        apply_btn.clicked.connect(self.apply)
        if cal is not None:
            delete_btn = buttons.addButton('Delete on device', QtWidgets.QDialogButtonBox.ButtonRole.DestructiveRole)
            delete_btn.clicked.connect(self.delete)
        buttons.addButton(QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self._kind = None
        kind = self._kind_of(cal) if cal else (preset.kind if preset else 'poly')
        if cal is None and kind == 'poly':
            kind = 'linear'                            # the usual case of a new calibration
        self.kind.setCurrentIndex(list(self.KIND_LABELS).index(kind) if kind in self.KIND_LABELS else 0)
        self.kind_changed()
        if kind == 'linear':
            self._coeffs_to_linear()

    def current_kind(self):
        return self.kind.currentData() or 'poly'

    @staticmethod
    def _kind_of(cal):
        """Kind shown for a calibration of the device: a polynomial of order 1 is linear."""
        if cal.kind == 'poly' and len(cal.coeffs) == 2 and cal.coeffs[1] != 0:
            return 'linear'
        return cal.kind

    def kind_changed(self, *_args):
        kind = self.current_kind()
        if self._kind == 'linear' and kind != 'linear':
            self._linear_to_coeffs()                  # keep the values when changing the kind
        elif kind == 'linear' and self._kind not in (None, 'linear'):
            self._coeffs_to_linear()
        self._kind = kind
        ntc = kind == 'ntc'
        lin = kind == 'linear'
        for wdg in self.ntc_widgets:
            wdg.setVisible(ntc)
        for wdg in self.lin_widgets:
            wdg.setVisible(lin)
        for wdg in self.coeff_widgets:
            wdg.setVisible(not lin)
        self.formula.setText('T = 1 / (c0 + c1·ln R + c2·(ln R)² + c3·(ln R)³ ...) - Toff,  R = x · R_ref [Ohm]'
                             if ntc else 'y = offset + factor · x' if lin
                             else 'y = c0 + c1·x + c2·x² + ... + c5·x⁵')
        if ntc and not self.unit.text():
            self.unit.setText('degC')
        self.update_preview()

    def _linear_to_coeffs(self):
        """Coefficients of the linear fields (offset, factor per V); unchanged if the fields are empty."""
        try:
            c = self._linear_coeffs()
        except ValueError:
            return
        if c is not None:
            self._set_coeffs(c)

    def _linear_coeffs(self):
        if not self.factor.text().strip():
            return None
        f = self._num(self.factor.text()) / self.SCALES.get(self.factor_scale.currentText(), 1.0)
        offset = self._num(self.offset.text()) if self.offset.text().strip() else 0.0
        return [offset, f]

    def _coeffs_to_linear(self):
        """Fills factor and offset from c0, c1 (empty if the coefficients are not linear)."""
        try:
            c = [self._num(e.text()) if e.text().strip() else 0.0 for e in self.coeffs]
        except ValueError:
            c = []
        if len(c) > 1 and c[1] != 0 and not any(c[2:]):
            self.factor.setText(f'{c[1] * self.SCALES.get(self.factor_scale.currentText(), 1.0):.12g}')
            self.offset.setText(f'{c[0]:.12g}' if c[0] else '')
        else:
            self.factor.setText('')
            self.offset.setText('')

    def _set_coeffs(self, coeffs):
        for i, edit in enumerate(self.coeffs):
            edit.setText(f'{coeffs[i]:.12g}' if i < len(coeffs) else '')

    def _set_calibration(self, cal):
        self.unit.setText(cal.unit)
        if cal.id:
            self.ident.setText(cal.id)
        if cal.kind == 'ntc':
            self.scale.setText(f'{cal.scale:.12g}')
            self.toff.setText(f'{cal.toff:.12g}')
        self._set_coeffs(cal.coeffs)
        kind = self._kind_of(cal)
        self._kind = 'poly' if kind == 'linear' else kind        # coefficients are set: no transfer on the change
        self.kind.setCurrentIndex(list(self.KIND_LABELS).index(kind))
        self.kind_changed()
        if kind == 'linear':
            self._coeffs_to_linear()

    def _error(self, text):
        self.preview.setStyleSheet('color: #d64545;')
        self.preview.setText(text)

    @staticmethod
    def _num(text):
        return float(text.strip().replace(',', '.'))

    def current(self):
        """Calibration of the fields (coefficients up to the last one filled in)."""
        kind = self.current_kind()
        if kind == 'linear':
            coeffs = self._linear_coeffs()
            if coeffs is None:
                raise poly_calibration.CalibrationError('enter the factor')
            kind = 'poly'
        else:
            texts = [e.text().strip().replace(',', '.') for e in self.coeffs]
            n = max([i + 1 for i, t in enumerate(texts) if t] + [2])
            coeffs = [float(t) if t else 0.0 for t in texts[:n]]
        cal = poly_calibration.PolyCalibration(
            coeffs=coeffs, unit=self.unit.text().strip(), id=self.ident.text().strip(), date=int(time.time()),
            name=self.name, kind=kind, scale=self._num(self.scale.text()) if kind == 'ntc' else 1.0,
            toff=self._num(self.toff.text()) if kind == 'ntc' else 273.15)
        cal.check()
        return cal

    def update_preview(self, *_args):
        try:
            cal = self.current()
        except (ValueError, poly_calibration.CalibrationError) as exc:
            self._error(str(exc))
            return
        self.preview.setStyleSheet('')
        text = cal.summary()
        if self.x_value is not None:
            text += f';  last x = {self.x_value:.7g} → y = {cal.apply(self.x_value):.7g} {cal.unit}'
        self.preview.setText(text)

    def load_redvypr(self):
        from redvypr.devices.sensors.calibration.calibration_models import CalibrationList
        fname, _ = QtWidgets.QFileDialog.getOpenFileName(self, 'redvypr calibration', '',
                                                         'Calibration (*.yaml *.yml);;All files (*)')
        if not fname:
            return
        cals = [c for c in (CalibrationList().read_calibration_file(fname) or [])
                if getattr(c, 'calibration_type', '') in ('ntc', 'polynom', 'linearfactor', 'heatflow', 'hf_sensor')]
        if not cals:
            self._error(f'no usable calibration (ntc, polynom, linearfactor, heatflow, hf_sensor) in {fname}')
            return
        cal = cals[0]
        if len(cals) > 1:
            labels = [f"{i}: {c.calibration_type}  sn {c.sn}  channel {c.channel}  {c.date:%Y-%m-%d}  "
                      f"{c.calibration_id}" for i, c in enumerate(cals)]
            choice, ok = QtWidgets.QInputDialog.getItem(self, 'redvypr calibration', 'Calibration', labels, 0, False)
            if not ok:
                return
            cal = cals[labels.index(choice)]
        self.take_redvypr_calibration(cal, pathlib.Path(fname).name)

    def take_redvypr_calibration(self, cal, source, ask_scale=True):
        """
        Takes a redvypr calibration model into the fields. An NTC calibration takes R in Ohm: the scale R_ref
        is that of the slot of the channel (board_scale) if ask_scale is False and there is one, else asked.
        Returns True if it was taken.
        """
        scale, scale_note = None, ''
        if cal.calibration_type == 'ntc':
            if not ask_scale and self.board_scale is not None:
                scale, scale_note = self.board_scale[0], f', R_ref = {self.board_scale[1]}'
            else:
                try:
                    scale = self._num(self.scale.text())
                except ValueError:
                    scale = 10000.0
                scale, ok = QtWidgets.QInputDialog.getDouble(
                    self, 'NTC', 'redvypr NTC calibrations take R in Ohm.\nR_ref of the ratiometric measurement '
                                 '(x = R/R_ref) in Ohm, 1 if x is already R:', scale, 1e-6, 1e12, 3)
                if not ok:
                    return False
        try:
            self._set_calibration(poly_calibration.from_redvypr(cal, scale=scale))
        except poly_calibration.CalibrationError as exc:
            self._error(str(exc))
            return False
        self.preview.setText(self.preview.text() + f'; loaded {cal.calibration_type} of sn {cal.sn} '
                                                   f'({source}){scale_note}')
        return True

    def pick_from_metadata(self):
        """Chooses a calibration of the metadata (window with search and filters) and takes it."""
        from redvypr.devices.sensors.calibration import calibration_picker
        entries = self.catalog() if self.catalog is not None else []
        if not entries:
            self._error('no calibrations in the metadata (load a metadata library first)')
            return
        info = self.slot_info
        dlg = calibration_picker.CalibrationPickerDialog(
            self, entries, types=info.get('types'), sn=info.get('sn'), itemtype=info.get('itemtype'),
            output=info.get('output'), allowed_types=('ntc', 'polynom', 'linearfactor', 'heatflow', 'hf_sensor'),
            title=f'Calibration for {self.name}',
            hint=(f"Slot {info['slot']}" + (f", sensor {info['sn']}" if info.get('sn') else '') if info.get('slot')
                  else 'No slot found for this channel in the items: no preselection.'))
        if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        ce = dlg.selected()
        if ce is not None:
            self.take_redvypr_calibration(ce.calibration, ce.source or 'metadata', ask_scale=False)

    def save_redvypr(self):
        from redvypr.devices.sensors.calibration.calibration_models import CalibrationList
        try:
            cal = self.current()
        except (ValueError, poly_calibration.CalibrationError) as exc:
            self._error(str(exc))
            return
        channel = self.name.split('.', 1)[-1]
        fname, _ = QtWidgets.QFileDialog.getSaveFileName(self, 'Save as redvypr calibration',
                                                         f'calibration_{self.name.replace(".", "_")}.yaml',
                                                         'Calibration (*.yaml)')
        if not fname:
            return
        rv = poly_calibration.to_redvypr(cal, channel=channel, sn=cal.id or 'NA')
        CalibrationList([rv]).save([fname])
        self.preview.setText(self.preview.text() + f'; saved as redvypr {rv.calibration_type}: {fname}')

    def apply(self):
        try:
            self.calibration = self.current()
            self.calibration.to_text()
        except (ValueError, poly_calibration.CalibrationError) as exc:
            self._error(str(exc))
            return
        self.accept()

    def delete(self):
        if QtWidgets.QMessageBox.question(self, 'Delete calibration',
                                          f'Delete the calibration {self.name} on the device?') \
                == QtWidgets.QMessageBox.StandardButton.Yes:
            self.delete_requested = True
            self.accept()


class DeviceSettingsDialog(QtWidgets.QDialog):
    """
    Settings of one norlog of the device table: general info and firmware
    update. Firmware updates are only possible over serial (the gateway port)
    so far; for Thread members the firmware tab is disabled.
    """

    GENERAL_FIELDS = ['Device', 'RLOC16', 'Connection', 'Role', 'Thread role', 'Thread', 'Image', 'Firmware', 'Build',
                      'Board', 'HW ID', 'Battery', 'Board temp', 'GNSS', 'Uptime', 'Clock', 'Reset cause', 'Hardware',
                      'SD card',
                      'Battery model', 'USB', 'TX power', 'Log level', 'Info age']

    USB_MODES = ['auto', 'manual', 'off']
    # Battery models built into the firmware ('custom' = loaded with "Load .inc")
    BATTERY_MODELS = ['akyga_lp805080', 'nordic_example', 'custom']

    def __init__(self, widget, key):
        super().__init__(widget)
        self.widget = widget
        self.device = widget.device
        self.cfg = widget.cfg
        self.key = key
        self.entry = {}
        self.running = False
        self.setWindowTitle(f'norlog settings: {key}')
        self.setWindowIcon(qtawesome.icon(iconnames['settings']))
        # Höchstens 85 % der Bildschirmhöhe; der Inhalt der Reiter scrollt
        screen = QtWidgets.QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen is not None else None
        self.resize(640, min(720, int(avail.height() * 0.85)) if avail is not None else 720)

        self.tabs = QtWidgets.QTabWidget()
        self.tabs.addTab(self._scrollable(self._build_general_tab()), 'General')
        self.fw_tab_index = self.tabs.addTab(self._build_firmware_tab(), 'Firmware')
        self.files_tab_index = self.tabs.addTab(self._build_files_tab(), 'Files')
        self.data_tab_index = self.tabs.addTab(self._build_data_tab(), 'Data')
        self.mag_tab_index = self.tabs.addTab(self._scrollable(self._build_mag_tab()), 'Magnetometer')
        self.adc_tab_index = self.tabs.addTab(self._scrollable(self._build_adc_tab()), 'ADC')
        self.nmea_tab_index = self.tabs.addTab(self._scrollable(self._build_nmea_tab()), 'NMEA')
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(self.tabs)
        lay.addWidget(buttons)

    @staticmethod
    def _scrollable(widget):
        """Wrap a tab in a scroll area (vertical scrollbar when the window is too small)."""
        area = QtWidgets.QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setWidget(widget)
        return area

    def is_serial(self):
        return self.entry.get('connection') == device_list.CONNECTION_SERIAL

    # --- general ---

    def _build_general_tab(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        form = QtWidgets.QFormLayout()
        self.general_labels = {}
        for name in self.GENERAL_FIELDS:
            label = QtWidgets.QLabel('')
            label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
            label.setWordWrap(True)
            self.general_labels[name] = label
            form.addRow(name, label)
        row = QtWidgets.QHBoxLayout()
        self.read_info_btn = QtWidgets.QPushButton('Read info')
        self.read_info_btn.setToolTip('Read the info of this device now (norlog info / CoAP /info)')
        self.read_info_btn.clicked.connect(
            lambda: self.device.thread_command('read_device_info', {'targets': [self.key]}))
        self.info_error = QtWidgets.QLabel('')
        self.info_error.setStyleSheet('color: #d64545;')
        self.info_error.setWordWrap(True)
        row.addWidget(self.read_info_btn)
        row.addWidget(self.info_error, 1)
        lay.addLayout(form)
        lay.addLayout(row)
        lay.addWidget(self._build_clock_box())
        lay.addWidget(self._build_props_box())
        lay.addWidget(self._build_battery_box())
        lay.addWidget(self._build_usb_box())
        lay.addWidget(self._build_radio_box())
        lay.addStretch(1)
        return w

    def _build_radio_box(self):
        box = QtWidgets.QGroupBox('Radio (Thread transmit power)')
        grid = QtWidgets.QGridLayout(box)
        self.radio_power = QtWidgets.QSpinBox()
        self.radio_power.setRange(-40, 30)
        self.radio_power.setSuffix(' dBm')
        self.radio_power.setToolTip('Transmit power at the antenna. The firmware splits it into the power of '
                                    'the nRF52840 and the fixed gain of the power amplifier (PA).')
        self.radio_btn = QtWidgets.QPushButton('Set')
        self.radio_btn.setToolTip('Set the transmit power of this device; stored on the device (also after a '
                                  'restart). Needs firmware >= 0.4.5.')
        self.radio_btn.clicked.connect(self.set_radio)
        self.radio_status = QtWidgets.QLabel('')
        self.radio_status.setWordWrap(True)
        self.radio_status.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        note = QtWidgets.QLabel('Observe the permitted transmit power of the country. BMD-345 data sheet '
                                '(PA gain 24 dB): CE-RED (EU) at most -16 dBm of the nRF52840, i.e. about 8 dBm '
                                'here; FCC/ISED -8 dBm, i.e. about 16 dBm (channel 26: bypass mode only). A lower '
                                'power of a node can also break its link to the network.')
        note.setWordWrap(True)
        note.setStyleSheet('color: gray;')
        grid.addWidget(QtWidgets.QLabel('At the antenna'), 0, 0)
        grid.addWidget(self.radio_power, 0, 1)
        grid.addWidget(self.radio_btn, 0, 2)
        grid.addWidget(self.radio_status, 0, 3)
        grid.setColumnStretch(3, 1)
        grid.addWidget(note, 1, 0, 1, 4)
        return box

    def set_radio(self):
        dbm = self.radio_power.value()
        radio = ((self.entry or {}).get('info') or {}).get('radio') or {}
        if not self.is_serial() and radio.get('antenna_dbm') is not None and dbm < radio['antenna_dbm']:
            answer = QtWidgets.QMessageBox.question(
                self, 'Transmit power',
                f"Lower the transmit power of this node from {radio['antenna_dbm']} to {dbm} dBm? If its link "
                f"gets too weak, it can no longer be reached over Thread (only over UART).")
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                return
        self.radio_status.setStyleSheet('')
        self.radio_status.setText('Setting ...')
        self.radio_btn.setEnabled(False)
        self.device.thread_command('radio_set', {'target': self.key, 'dbm': dbm})

    def on_radio_result(self, data):
        self.radio_btn.setEnabled(self.running)
        self.radio_status.setStyleSheet('' if data.get('ok') else 'color: #d64545;')
        self.radio_status.setText(data.get('message', ''))

    def _build_clock_box(self):
        box = QtWidgets.QGroupBox('Clock')
        lay = QtWidgets.QHBoxLayout(box)
        self.clock_btn = QtWidgets.QPushButton('Set clock')
        self.clock_btn.setToolTip('Set the clock of this device to the time of this PC (system clock in ms, '
                                  'RTC in whole seconds), read it back and set it again if it is more than '
                                  '0.5 s off. Needs firmware >= 0.4.4.')
        self.clock_btn.clicked.connect(self.set_clock)
        self.clock_gnss = QtWidgets.QCheckBox('also if the time comes from GNSS')
        self.clock_gnss.setToolTip('Without: a device whose clock was set by GNSS within the last 2 minutes '
                                   'is not changed')
        self.clock_status = QtWidgets.QLabel('')
        self.clock_status.setWordWrap(True)
        self.clock_status.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.clock_btn)
        lay.addWidget(self.clock_gnss)
        lay.addWidget(self.clock_status, 1)
        return box

    def set_clock(self):
        self.clock_status.setStyleSheet('')
        self.clock_status.setText('Setting ...')
        self.clock_btn.setEnabled(False)
        self.device.thread_command('set_time', {'targets': [self.key], 'force': self.clock_gnss.isChecked()})

    def on_time_result(self, data):
        self.clock_btn.setEnabled(self.running)
        self.clock_status.setStyleSheet('' if data.get('ok') else 'color: #d64545;')
        self.clock_status.setText(data.get('message', ''))

    def _build_props_box(self):
        box = QtWidgets.QGroupBox('Properties (stored on the device)')
        lay = QtWidgets.QVBoxLayout(box)
        self.props_table = QtWidgets.QTableWidget(0, 2)
        self.props_table.setHorizontalHeaderLabels(['Name', 'Value'])
        self.props_table.horizontalHeader().setStretchLastSection(True)
        self.props_table.verticalHeader().setVisible(False)
        self.props_table.setToolTip('sn: serial number (max. 64 bytes), desc: description, loc: location '
                                    '(max. 256 bytes). Further names: a-z, 0-9, _ (max. 16). '
                                    'An empty value deletes the property.')
        self.props_table.setMaximumHeight(150)
        row = QtWidgets.QHBoxLayout()
        self.props_read_btn = QtWidgets.QPushButton('Read')
        self.props_read_btn.clicked.connect(self.read_props)
        self.props_add_btn = QtWidgets.QPushButton('Add row')
        self.props_add_btn.clicked.connect(lambda: self._props_add_row('', ''))
        self.props_save_btn = QtWidgets.QPushButton('Save')
        self.props_save_btn.clicked.connect(self.save_props)
        self.props_note = QtWidgets.QLabel('')
        self.props_note.setStyleSheet('color: gray;')
        self.props_note.setWordWrap(True)
        for w in (self.props_read_btn, self.props_add_btn, self.props_save_btn):
            row.addWidget(w)
        row.addWidget(self.props_note, 1)
        lay.addWidget(self.props_table)
        lay.addLayout(row)
        self.props_loaded = False
        self.props_device = {}
        self.show_props({})
        return box

    def _props_add_row(self, name, value, name_editable=True):
        r = self.props_table.rowCount()
        self.props_table.insertRow(r)
        item = QtWidgets.QTableWidgetItem(name)
        if not name_editable:
            item.setFlags(item.flags() & ~QtCore.Qt.ItemFlag.ItemIsEditable)
        self.props_table.setItem(r, 0, item)
        self.props_table.setItem(r, 1, QtWidgets.QTableWidgetItem(value))
        if name_editable and not name:
            self.props_table.editItem(item)

    def show_props(self, props):
        self.props_device = dict(props)
        self.props_table.setRowCount(0)
        for name in ot_cli.STANDARD_PROPS:
            self._props_add_row(name, props.get(name, ''), name_editable=False)
        for name in sorted(set(props) - set(ot_cli.STANDARD_PROPS)):
            self._props_add_row(name, props[name], name_editable=False)
        self.props_table.resizeColumnToContents(0)

    def read_props(self):
        self.props_note.setText('reading ...')
        self.device.thread_command('props_read', {'target': self.key})

    def save_props(self):
        values = {}
        for r in range(self.props_table.rowCount()):
            name = (self.props_table.item(r, 0).text() if self.props_table.item(r, 0) else '').strip()
            value = (self.props_table.item(r, 1).text() if self.props_table.item(r, 1) else '').strip()
            if not name:
                continue
            if value != self.props_device.get(name, ''):
                try:
                    ot_cli._prop_check(name, value)
                except ValueError as exc:
                    self.props_note.setText(str(exc))
                    return
                values[name] = value
        if not values:
            self.props_note.setText('nothing changed')
            return
        self.props_note.setText(f'saving {", ".join(values)} ...')
        self.device.thread_command('props_set', {'target': self.key, 'values': values})

    def on_props(self, data):
        if data.get('ok'):
            self.props_loaded = True
            self.show_props(data.get('props', {}))
            self.props_note.setText(data.get('message', ''))
        else:
            self.props_note.setText(f"Error: {data.get('message', '')}")

    def _build_battery_box(self):
        box = QtWidgets.QGroupBox('Battery model (state of charge via nRF Fuel Gauge)')
        grid = QtWidgets.QGridLayout(box)
        self.bat_model = QtWidgets.QComboBox()
        self.bat_model.addItems(self.BATTERY_MODELS)
        self.bat_model.setToolTip('Battery model used for the state of charge (stored on the device). '
                                  '"custom" is the model loaded last with "Load .inc ...".')
        self.bat_model.activated.connect(
            lambda i: self.usb_command(f'norlog battery model {self.BATTERY_MODELS[i]}'))
        self.bat_upload = QtWidgets.QPushButton('Load .inc ...')
        self.bat_upload.setToolTip('Load a battery model exported by nPM PowerUP (.inc) into the device; '
                                   'it becomes the model "custom"')
        self.bat_upload.clicked.connect(self.upload_battery_model)
        self.bat_progress = QtWidgets.QProgressBar()
        self.bat_progress.setRange(0, 100)
        self.bat_progress.setVisible(False)
        self.bat_note = QtWidgets.QLabel('')
        self.bat_note.setStyleSheet('color: gray;')
        self.bat_note.setWordWrap(True)
        grid.addWidget(QtWidgets.QLabel('Model'), 0, 0)
        grid.addWidget(self.bat_model, 0, 1)
        grid.addWidget(self.bat_upload, 0, 2)
        grid.addWidget(self.bat_progress, 1, 0, 1, 3)
        grid.addWidget(self.bat_note, 2, 0, 1, 3)
        return box

    def upload_battery_model(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, 'Battery model (nPM PowerUP)', '',
                                                        'Battery models (*.inc);;All files (*)')
        if not path:
            return
        self.bat_progress.setValue(0)
        self.bat_progress.setVisible(True)
        self.bat_note.setText(f'Loading {pathlib.Path(path).name} ...')
        self.device.thread_command('battery_upload', {'path': path, 'target': self.key})

    def on_battery_upload(self, data):
        if 'progress' in data:
            self.bat_progress.setValue(int(data['progress']))
        if not data.get('ok') or data.get('done'):
            self.bat_progress.setVisible(False)
            self.bat_note.setText(('' if data.get('ok') else 'Error: ') + data.get('message', ''))

    def _build_usb_box(self):
        box = QtWidgets.QGroupBox('USB (SD card as mass storage)')
        grid = QtWidgets.QGridLayout(box)
        self.usb_mode = QtWidgets.QComboBox()
        self.usb_mode.addItems(self.USB_MODES)
        self.usb_mode.setToolTip('auto: a connected computer gets the SD card (logging stops)\n'
                                 'manual: USB only powers/charges, release the card with "SD card to USB"\n'
                                 'off: never mass storage, only power/charging\n'
                                 'Stored on the device (norlog usb mode).')
        self.usb_mode.activated.connect(self.set_usb_mode)
        self.usb_msc_on = QtWidgets.QPushButton('SD card to USB')
        self.usb_msc_on.setToolTip('Stop logging and give the SD card to the connected computer '
                                   '(until "SD card back" or the cable is unplugged)')
        self.usb_msc_on.clicked.connect(lambda: self.usb_command('norlog usb msc on'))
        self.usb_msc_off = QtWidgets.QPushButton('SD card back')
        self.usb_msc_off.setToolTip('Take the SD card back from the computer and continue logging')
        self.usb_msc_off.clicked.connect(lambda: self.usb_command('norlog usb msc off'))
        self.usb_note = QtWidgets.QLabel('')
        self.usb_note.setStyleSheet('color: gray;')
        grid.addWidget(QtWidgets.QLabel('Mode'), 0, 0)
        grid.addWidget(self.usb_mode, 0, 1)
        grid.addWidget(self.usb_msc_on, 0, 2)
        grid.addWidget(self.usb_msc_off, 0, 3)
        grid.addWidget(self.usb_note, 1, 0, 1, 4)
        return box

    def send_shell(self, text):
        """Shell command to the serial port of this device."""
        self.device.thread_command('send', {'text': text, 'port': self.entry.get('port') or self.key})

    def usb_command(self, text):
        # USB settings work over the serial shell only (Thread: no CoAP command yet)
        self.send_shell(text)
        self.device.thread_command('read_device_info', {'targets': [self.key]})

    def set_usb_mode(self, index):
        self.usb_command(f'norlog usb mode {self.USB_MODES[index]}')

    @staticmethod
    def _yes_no(d):
        return ', '.join(f"{k}: {v if not isinstance(v, bool) else ('yes' if v else 'no')}"
                         for k, v in (d or {}).items())

    def update_entry(self, entry):
        self.entry = entry
        info = {k: v for k, v in (entry.get('info') or {}).items() if k != 'error'}
        name = entry.get('extaddr') or entry.get('mac') or entry.get('port') or entry.get('id', '')
        self.setWindowTitle(f'norlog settings: {name}'
                            + (f" ({entry['rloc16']})" if entry.get('rloc16') else ''))
        batt = RedvyprDeviceWidget._fmt_battery(entry)
        uptime = info.get('uptime_s')
        values = {
            'Device': name,
            'RLOC16': entry.get('rloc16', ''),
            'Connection': entry.get('connection', '') + (f" ({entry['port']})" if entry.get('port') else ''),
            'Role': entry.get('role', ''),
            'Thread role': entry.get('thread_role', ''),
            'Image': info.get('image', ''),
            'Firmware': info.get('firmware', ''),
            'Build': info.get('build', ''),
            'Board': info.get('board', ''),
            'HW ID': info.get('hwid', ''),
            'Battery': batt,
            'Board temp': self._fmt_temps(info),
            'GNSS': ' - '.join(x for x in (RedvyprDeviceWidget.fmt_gnss(info)[0],
                                           RedvyprDeviceWidget.gnss_position(info),
                                           RedvyprDeviceWidget.fmt_gnss(info)[2].split('\n')[0]) if x),
            'Uptime': '' if uptime is None else f"{uptime // 3600} h {uptime // 60 % 60} min {uptime % 60} s",
            'Clock': ' - '.join(x for x in (info.get('time', ''), RedvyprDeviceWidget._fmt_rtc(info)) if x),
            'Reset cause': str(info.get('reset_cause', '')),
            'Hardware': self._yes_no(info.get('hw')),
            'SD card': self._yes_no(info.get('sd')),
            'USB': self._fmt_usb(info.get('usb')),
            'Thread': self._fmt_thread(info.get('thread')),
            'Battery model': self._fmt_battery_model(info.get('battery')),
            'TX power': self._fmt_radio(info.get('radio')),
            'Log level': str(info.get('log', '')),
            'Info age': '' if entry.get('info_age_s') is None else f"{entry['info_age_s']:.0f} s",
        }
        for k, v in values.items():
            self.general_labels[k].setText(str(v))
        batt = info.get('battery') or {}
        if batt.get('model') in self.BATTERY_MODELS:
            self.bat_model.setCurrentIndex(self.BATTERY_MODELS.index(batt['model']))
        if not self.is_serial():
            self.bat_note.setText('Battery model settings over Thread are not available yet (serial only)')
        elif info and not batt.get('model'):
            self.bat_note.setText('No battery model info (firmware without fuel gauge?)')
        radio = info.get('radio') or {}
        if radio.get('min_dbm') is not None and radio.get('max_dbm') is not None:
            self.radio_power.setRange(int(radio['min_dbm']), int(radio['max_dbm']))
        if radio.get('txpower_dbm') is not None and not self.radio_power.hasFocus():
            self.radio_power.setValue(int(radio['txpower_dbm']))
        usb = info.get('usb') or {}
        if usb.get('mode') in self.USB_MODES:
            self.usb_mode.setCurrentIndex(self.USB_MODES.index(usb['mode']))
        if not self.is_serial():
            self.usb_note.setText('USB settings over Thread are not available yet (serial only)')
        elif not usb:
            self.usb_note.setText('No USB info (firmware without "norlog usb"?)')
        else:
            self.usb_note.setText('')
        self.info_error.setText(f"Last read failed: {entry['info_error']}" if entry.get('info_error') else '')

        if self.is_serial():
            self.fw_method.setText('Serial: the gateway reboots into its loader, upload via MCUmgr (UART).')
            self.fw_flash.setText('Flash device')
        else:
            self.fw_method.setText('Thread: the image is copied to the node\'s SD card (/fw/update.bin, through '
                                   'the gateway\'s SD card if present), then the node installs it with its loader. '
                                   'The node needs an SD card.')
            self.fw_flash.setText('Update over Thread')
        if 'fw_auto' in info:
            self.fw_auto.blockSignals(True)
            self.fw_auto.setChecked(bool(info['fw_auto']))
            self.fw_auto.blockSignals(False)
        self.update_run_state(self.running)

    @staticmethod
    def _fmt_thread(th):
        if not th:
            return ''
        if not th.get('commissioned'):
            return f"not commissioned ({th.get('role', '?')})"
        parts = [f"{th.get('role', '?')}, {th.get('network', '')}, channel {th.get('channel', '?')}"]
        if th.get('panid'):
            parts.append(f"PAN {th['panid']}")
        if 'partition' in th:
            parts.append(f"partition {th['partition']}, leader ID {th.get('leader_id', '?')}")
            parts.append(f"{th.get('neighbors', 0)} neighbor(s), {th.get('children', 0)} child(ren)")
        parent = th.get('parent')
        if parent:
            parts.append(f"parent {parent.get('rloc16', '?')} ({parent.get('rssi', '?')} dBm, "
                         f"LQ {parent.get('lq_in', '?')})")
        return '\n'.join(parts)

    @staticmethod
    def _fmt_battery_model(batt):
        if not batt or not batt.get('model'):
            return ''
        text = batt['model']
        if not batt.get('gauge'):
            text += ' (no fuel gauge result yet, SoC from voltage)'
        elif batt.get('tte_min') is not None:
            text += f", remaining {batt['tte_min'] // 60} h {batt['tte_min'] % 60} min"
        elif batt.get('ttf_min') is not None:
            text += f", full in {batt['ttf_min'] // 60} h {batt['ttf_min'] % 60} min"
        return text

    @staticmethod
    def _fmt_temps(info):
        parts = []
        if info.get('board_temp_c') is not None:
            parts.append(f"{info['board_temp_c']:.2f} \u00b0C (ADC)")
        if info.get('nrf_temp_c') is not None:
            parts.append(f"nRF chip {info['nrf_temp_c']:.2f} \u00b0C")
        warn = RedvyprDeviceWidget.board_temp_warning(info)
        return ', '.join(parts) + (f" - {warn}" if warn else '')

    @staticmethod
    def _fmt_radio(radio):
        if not radio:
            return ''
        text = f"{radio.get('antenna_dbm', '?')} dBm at the antenna"
        details = []
        if radio.get('txpower_dbm') is not None and radio.get('txpower_dbm') != radio.get('antenna_dbm'):
            details.append(f"set {radio['txpower_dbm']} dBm")
        if radio.get('soc_dbm') is not None:
            details.append(f"nRF {radio['soc_dbm']} dBm + PA {radio.get('pa_gain_db', 0)} dB")
        if radio.get('max_dbm') is not None:
            details.append(f"max {radio['max_dbm']} dBm")
        text += f" ({', '.join(details)})" if details else ''
        fem = radio.get('fem')
        if fem:
            # Share of 50 samples (5 ms) with the pin HIGH (firmware >= 0.4.6)
            text += (f"; front end pins HIGH: TX_EN {fem.get('tx')} %, RX_EN {fem.get('rx')} %, "
                     f"MODE {fem.get('mode')} %")
            if RedvyprDeviceWidget.fem_stuck(radio):
                text += ' - PA STUCK IN TRANSMIT MODE?'
        return text

    @staticmethod
    def _fmt_usb(usb):
        if not usb:
            return ''
        return (f"mode {usb.get('mode', '?')}, cable {'connected' if usb.get('vbus') else 'not connected'}, "
                f"SD card {'on USB (logging stopped)' if usb.get('msc') else 'logger'}")

    def update_run_state(self, running):
        self.running = running
        for w in self.mag_run_widgets:
            w.setEnabled(running and not self.mag_recording)
        self.mag_stop_btn.setEnabled(running and self.mag_recording)
        self.mag_update_buttons()
        for w in self.adc_run_widgets:
            w.setEnabled(running and not self.adc_busy)
        for w in self.nmea_run_widgets:
            w.setEnabled(running and not self.nmea_busy)
        self.read_info_btn.setEnabled(running)
        self.clock_btn.setEnabled(running)
        self.radio_btn.setEnabled(running)
        for w in (self.props_read_btn, self.props_add_btn, self.props_save_btn):
            w.setEnabled(running)
        for w in (self.usb_mode, self.usb_msc_on, self.usb_msc_off, self.bat_model, self.bat_upload):
            w.setEnabled(running and self.is_serial())
        self.fw_flash.setEnabled(running)
        # gateway (serial) or Thread member; other serial devices are not reachable by key
        self.loader_install.setEnabled(running)
        self.fw_cancel.setEnabled(running and self.is_serial())
        self.fw_auto.setEnabled(running and self.is_serial())
        for w in self.files_run_widgets:
            w.setEnabled(running)
        self.data_sync_btn.setEnabled(running and not self.data_busy)
        self.data_list_btn.setEnabled(running and not self.data_busy)
        for w in self.data_select_widgets:
            w.setEnabled(not self.data_busy)
        self.data_cancel_btn.setEnabled((running and self.data_busy) or self.convert_worker is not None)

    # --- firmware ---

    # --- ADC measurement sequence (firmware >= 0.4.15; bias and calibrations >= 0.4.16) ---

    ADC_COLS = ['Name', 'p', 'n', 'Gain', 'Ref', 'IDAC µA', 'IDAC1', 'IDAC2', 'Delay ms', 'Bias', 'Value',
                'Calibrated', 'Raw']
    COL_DELAY, COL_BIAS, COL_VALUE, COL_CAL, COL_RAW = 8, 9, 10, 11, 12
    ADC_HINTS = {
        'adc_brd': 'norlog rev02: COM (AINCOM) is GND - measure voltages near 0 V with gain "off" (the PGA needs '
                   'headroom to the supply rails). Floating sensors with small voltages (thermopiles, heat flux '
                   'sensors): differential between two inputs, bias (AVDD/2) on the negative one, high gain. Bias '
                   'is possible at AIN0-5. REF0 is not usable (REFP0 open); an external reference goes to '
                   'REF1 = AIN6 (+) / AIN7 (-). J15 pins 3-12 = AIN0-9, J17 pins 3-14 = AIN0-11, J17 pin 16 = '
                   'REFOUT (2.5 V while the internal reference is used), pin 1 = GND.',
        'adc_hfm': 'hfmeter module at J1: the NTC is connected to AIN5 (IDAC 50 µA, measured separately as ntc '
                   'packet).',
    }

    def _build_adc_tab(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        self.adc_state = {}             # sensor -> last answer of the device (adc_get)
        self.adc_cals = {}              # sensor -> {channel: PolyCalibration} on the device
        self.adc_busy = False
        self.adc_loading = False

        row = QtWidgets.QHBoxLayout()
        self.adc_sensor = QtWidgets.QComboBox()
        self.adc_sensor.addItems(adc_sequence.SENSORS)
        for i, name in enumerate(adc_sequence.SENSORS):
            self.adc_sensor.setItemData(i, adc_sequence.SENSOR_INFO.get(name, ''),
                                        QtCore.Qt.ItemDataRole.ToolTipRole)
        self.adc_sensor.currentTextChanged.connect(self.adc_sensor_changed)
        self.adc_info = QtWidgets.QLabel('- (Read from device)')
        self.adc_info.setWordWrap(True)
        row.addWidget(QtWidgets.QLabel('Sensor'))
        row.addWidget(self.adc_sensor)
        row.addWidget(self.adc_info, 1)
        lay.addLayout(row)

        box = QtWidgets.QGroupBox('Sequence')
        grid = QtWidgets.QGridLayout(box)
        self.adc_on = QtWidgets.QCheckBox('run and store on the SD card')
        self.adc_on.setToolTip('Off: nothing is stored; "Measure once" still works')
        self.adc_sps = QtWidgets.QComboBox()
        self.adc_sps.addItems(adc_sequence.SPS)
        self.adc_filter = QtWidgets.QComboBox()
        self.adc_filter.addItems(adc_sequence.FILTERS)
        self.adc_filter.setToolTip('sinc3: 3 periods per conversion, best noise; ll: low latency, 1 period')
        self.adc_interval = QtWidgets.QDoubleSpinBox()
        self.adc_interval.setRange(0.1, 86400.0)
        self.adc_interval.setDecimals(1)
        self.adc_interval.setValue(10.0)
        self.adc_interval.setSuffix(' s')
        self.adc_on.toggled.connect(self.adc_changed)
        for wdg in (self.adc_sps, self.adc_filter):
            wdg.currentTextChanged.connect(self.adc_changed)
        self.adc_interval.valueChanged.connect(self.adc_changed)
        grid.addWidget(self.adc_on, 0, 0, 1, 2)
        grid.addWidget(QtWidgets.QLabel('Data rate'), 0, 2)
        grid.addWidget(self.adc_sps, 0, 3)
        grid.addWidget(QtWidgets.QLabel('SPS, filter'), 0, 4)
        grid.addWidget(self.adc_filter, 0, 5)
        grid.addWidget(QtWidgets.QLabel('Interval'), 0, 6)
        grid.addWidget(self.adc_interval, 0, 7)
        grid.setColumnStretch(8, 1)

        self.adc_table = QtWidgets.QTableWidget(0, len(self.ADC_COLS))
        self.adc_table.setHorizontalHeaderLabels(self.ADC_COLS)
        self.adc_table.verticalHeader().setDefaultSectionSize(26)
        self.adc_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.adc_table.setMinimumHeight(220)
        self.adc_table.horizontalHeader().setStretchLastSection(True)
        self.adc_table.itemChanged.connect(lambda _item: self.adc_changed())
        self.adc_table.cellDoubleClicked.connect(
            lambda r, c: self.adc_calibrate(r) if c == self.COL_CAL else None)
        self.adc_table.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.adc_table.customContextMenuRequested.connect(self.adc_table_menu)
        tips = ['Channel name: 1-11 characters a-z A-Z 0-9 _, field name in the data',
                'Positive input: AIN0-11, COM or internal: TEMP (chip temperature), AVDD, DVDD (supply), '
                'OFS (inputs shorted)', 'Negative input: AIN0-11 or COM',
                'PGA gain; off = PGA bypassed (inputs may go down to GND)',
                'Reference: INT 2.5 V (value in V) or external REF0/REF1 (value = U_in / U_ref)',
                'Current of the excitation current sources', 'Output of IDAC1', 'Output of IDAC2',
                'Wait after switching (e.g. settling of the IDAC current or the bias)',
                'Input that gets the bias voltage AVDD/2 (AIN0-5, firmware >= 0.4.16): common mode for floating '
                'sensors measured with the PGA', 'Last measured value',
                'Calibrated value (calibration on the device, firmware >= 0.4.16); double click here or right click '
                'the row: Calibration ...',
                'Raw value (24 bit)']
        for i, tip in enumerate(tips):
            self.adc_table.horizontalHeaderItem(i).setToolTip(tip)
        grid.addWidget(self.adc_table, 1, 0, 1, 9)

        # Setup profile (firmware >= 0.4.51): known hardware setup, stored with the sequence
        self.adc_setup = QtWidgets.QComboBox()
        self.adc_setup.setToolTip('Setup profile stored with the sequence (setup=, firmware >= 0.4.51); redvypr '
                                  'recognises the setup of the device by it')
        self.adc_setup.currentIndexChanged.connect(lambda _i: self.adc_changed())
        # chosen by the user (not set from the device): load the profile at once, otherwise only the
        # name would be written
        self.adc_setup.activated.connect(lambda _i: adc_setups.get(self.adc_setup.currentData())
                                         and self.adc_load_setup())
        setup_btn = QtWidgets.QPushButton('Load profile')
        setup_btn.setToolTip('Fill the table again with the sequence of the chosen profile (then "Write to device"); '
                             'choosing a profile loads it as well')
        setup_btn.clicked.connect(self.adc_load_setup)
        self.adc_save_setup_btn = QtWidgets.QPushButton('Save as profile ...')
        self.adc_save_setup_btn.setToolTip('Save the sequence of the table as setup profile: an item of type '
                                           '"setup" in the metadata of redvypr (Items window, item library)')
        self.adc_save_setup_btn.clicked.connect(lambda: self.adc_save_profile())
        self.adc_setup_state = QtWidgets.QLabel('')
        self.adc_setup_state.setWordWrap(True)
        setup_row = QtWidgets.QHBoxLayout()
        setup_row.addWidget(QtWidgets.QLabel('Setup'))
        setup_row.addWidget(self.adc_setup)
        setup_row.addWidget(setup_btn)
        setup_row.addWidget(self.adc_save_setup_btn)
        setup_row.addWidget(self.adc_setup_state, 1)
        grid.addLayout(setup_row, 4, 0, 1, 9)
        # Items of the channels (redvypr.items): sensor and board, R_ref of the board
        self.adc_items_state = QtWidgets.QLabel('')
        self.adc_items_state.setWordWrap(True)
        self.adc_items_state.setToolTip('Sensors and boards of the channels from the items of redvypr '
                                        '(Items window: tree norlog -> board -> sensor with slot = channel)')
        grid.addWidget(self.adc_items_state, 5, 0, 1, 9)

        btns = QtWidgets.QHBoxLayout()
        add_btn = QtWidgets.QPushButton('Add step')
        add_btn.clicked.connect(self.adc_add_step)
        del_btn = QtWidgets.QPushButton('Remove')
        del_btn.clicked.connect(self.adc_remove_step)
        up_btn = QtWidgets.QPushButton('Up')
        up_btn.clicked.connect(lambda: self.adc_move_step(-1))
        down_btn = QtWidgets.QPushButton('Down')
        down_btn.clicked.connect(lambda: self.adc_move_step(1))
        for b_ in (add_btn, del_btn, up_btn, down_btn):
            btns.addWidget(b_)
        btns.addStretch(1)
        self.adc_dur_label = QtWidgets.QLabel('')
        btns.addWidget(self.adc_dur_label)
        grid.addLayout(btns, 2, 0, 1, 9)

        self.adc_text = QtWidgets.QLineEdit()
        self.adc_text.setToolTip('Configuration as text (as "norlog adc set <sensor> <text>" on the shell); '
                                 'edit or paste and press "Use text"')
        text_btn = QtWidgets.QPushButton('Use text')
        text_btn.clicked.connect(self.adc_use_text)
        grid.addWidget(QtWidgets.QLabel('Text'), 3, 0)
        grid.addWidget(self.adc_text, 3, 1, 1, 7)
        grid.addWidget(text_btn, 3, 8)
        lay.addWidget(box)

        row = QtWidgets.QHBoxLayout()
        read_btn = QtWidgets.QPushButton('Read from device')
        read_btn.setToolTip('Read the sequence and the calibrations of its channels')
        read_btn.clicked.connect(lambda: self.adc_command('get'))
        write_btn = QtWidgets.QPushButton('Write to device')
        write_btn.setToolTip('Store the sequence on the device (settings); every change increases the '
                             'configuration number')
        write_btn.clicked.connect(self.adc_write)
        measure_btn = QtWidgets.QPushButton('Measure once')
        measure_btn.setToolTip('Run the sequence stored on the device once and show the values (not stored)')
        measure_btn.clicked.connect(lambda: self.adc_command('read'))
        for b_ in (read_btn, write_btn, measure_btn):
            row.addWidget(b_)
        row.addStretch(1)
        lay.addLayout(row)
        self.adc_status = QtWidgets.QLabel('')
        self.adc_status.setWordWrap(True)
        self.adc_status.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.adc_status)
        self.adc_hint = QtWidgets.QLabel('')
        self.adc_hint.setWordWrap(True)
        self.adc_hint.setStyleSheet('color: gray;')
        lay.addWidget(self.adc_hint)
        lay.addStretch(1)
        self.adc_run_widgets = [read_btn, write_btn, measure_btn]
        self.adc_fill_setups(self.adc_sensor.currentText())
        self.adc_sensor_changed(self.adc_sensor.currentText())
        return w

    def _adc_combo(self, items, value):
        cb = QtWidgets.QComboBox()
        cb.addItems(items)
        if value in items:
            cb.setCurrentText(value)
        cb.currentTextChanged.connect(lambda _t: self.adc_changed())
        return cb

    def _adc_set_row(self, r, st, value='', cal='', raw=''):
        t = self.adc_table
        t.setItem(r, 0, QtWidgets.QTableWidgetItem(st.name))
        t.setCellWidget(r, 1, self._adc_combo(adc_sequence.P_INPUTS, st.p))
        t.setCellWidget(r, 2, self._adc_combo(adc_sequence.INPUTS, st.n if st.n != '-' else 'COM'))
        t.setCellWidget(r, 3, self._adc_combo(adc_sequence.GAINS, st.gain))
        t.setCellWidget(r, 4, self._adc_combo(adc_sequence.REFS, st.ref))
        t.setCellWidget(r, 5, self._adc_combo([str(v) for v in adc_sequence.IDAC_UA], str(st.idac_ua)))
        t.setCellWidget(r, 6, self._adc_combo(adc_sequence.IDAC_PINS, st.i1))
        t.setCellWidget(r, 7, self._adc_combo(adc_sequence.IDAC_PINS, st.i2))
        delay = QtWidgets.QSpinBox()
        delay.setRange(0, 2000)
        delay.setValue(st.delay_ms)
        delay.valueChanged.connect(lambda _v: self.adc_changed())
        t.setCellWidget(r, self.COL_DELAY, delay)
        t.setCellWidget(r, self.COL_BIAS, self._adc_combo(adc_sequence.BIAS_PINS, st.bias))
        for col, text in ((self.COL_VALUE, value), (self.COL_CAL, cal), (self.COL_RAW, raw)):
            item = QtWidgets.QTableWidgetItem(text)
            item.setFlags(item.flags() & ~QtCore.Qt.ItemFlag.ItemIsEditable)
            t.setItem(r, col, item)

    def _adc_row_step(self, r):
        t = self.adc_table
        item = t.item(r, 0)
        st = adc_sequence.AdcStep(name=item.text().strip() if item else '')
        st.p = t.cellWidget(r, 1).currentText()
        st.n = t.cellWidget(r, 2).currentText()
        st.gain = t.cellWidget(r, 3).currentText()
        st.ref = t.cellWidget(r, 4).currentText()
        st.idac_ua = int(t.cellWidget(r, 5).currentText())
        st.i1 = t.cellWidget(r, 6).currentText()
        st.i2 = t.cellWidget(r, 7).currentText()
        st.delay_ms = t.cellWidget(r, self.COL_DELAY).value()
        st.bias = t.cellWidget(r, self.COL_BIAS).currentText()
        if st.internal:
            st.n = '-'
            st.bias = '-'
        return st

    def adc_sequence_from_gui(self):
        return adc_sequence.AdcSequence(on=self.adc_on.isChecked(), sps=self.adc_sps.currentText(),
                                        filter=self.adc_filter.currentText(),
                                        interval_ms=int(round(self.adc_interval.value() * 1000)),
                                        steps=[self._adc_row_step(r) for r in range(self.adc_table.rowCount())],
                                        setup=self.adc_setup.currentData() or '')

    def adc_sync_setup_items(self):
        """Profiles from the items of type 'setup' of redvypr (they win over the built-in ones)."""
        rv = self._redvypr()
        self.adc_save_setup_btn.setEnabled(rv is not None and hasattr(rv, 'add_item'))
        if rv is None or not hasattr(rv, 'list_items'):
            return
        try:
            adc_setups.update_from_items(rv.list_items(itemtype=ritems.SetupItem.ITEMTYPE))
        except Exception:
            logger.warning('could not read the setup items', exc_info=True)

    def adc_fill_setups(self, sensor, current=''):
        """Profiles of the sensor in the setup combo box; an unknown name of the device is added."""
        self.adc_sync_setup_items()
        loading, self.adc_loading = self.adc_loading, True
        self.adc_setup.clear()
        self.adc_setup.addItem('- none -', '')
        for setup in adc_setups.for_sensor(sensor):
            self.adc_setup.addItem(setup.name, setup.name)
            origin = 'built-in' if setup.builtin else 'item setup/' + setup.name
            self.adc_setup.setItemData(self.adc_setup.count() - 1,
                                       f'{setup.title}\n{setup.description}\n({origin})',
                                       QtCore.Qt.ItemDataRole.ToolTipRole)
        if current and self.adc_setup.findData(current) < 0:
            self.adc_setup.addItem(f'{current} (unknown)', current)
        self.adc_setup.setCurrentIndex(max(0, self.adc_setup.findData(current)))
        self.adc_loading = loading

    def adc_load_setup(self):
        setup = adc_setups.get(self.adc_setup.currentData())
        if setup is None:
            self.adc_status.setStyleSheet('color: #d64545;')
            self.adc_status.setText('choose a known profile first')
            return
        self.adc_show_sequence(setup.sequence(), self._adc_table_values())
        self.adc_status.setStyleSheet('color: #c08000;')
        self.adc_status.setText(f'profile {setup.name} loaded - not yet written to the device. {setup.description}')

    def adc_save_profile(self, name=None, title=None, valid_from=None):
        """
        Save the sequence of the table as setup profile (item 'setup/<name>' of redvypr). The channels
        keep the properties of the chosen profile (slot, R_ref from the board), others get the kind and
        unit of their calibration on the device. Returns the name or None.
        """
        rv = self._redvypr()
        if rv is None or not hasattr(rv, 'add_item'):
            return None
        sensor = self.adc_sensor.currentText()
        base = adc_setups.get(self.adc_setup.currentData())
        if name is None:
            name, ok = QtWidgets.QInputDialog.getText(self, 'Save as profile',
                                                      'Name (1-23 characters a-z A-Z 0-9 _):',
                                                      text=self.adc_setup.currentData() or '')
            if not ok:
                return None
            title, ok = QtWidgets.QInputDialog.getText(self, 'Save as profile', 'Title (optional):',
                                                       text=base.title if base else '')
            if not ok:
                return None
        name = (name or '').strip()
        try:
            adc_sequence.parse(f'setup={name};x,0,COM')
        except adc_sequence.SequenceError as exc:
            self.adc_status.setStyleSheet('color: #d64545;')
            self.adc_status.setText(f'profile not saved: {exc}')
            return None
        seq = self.adc_sequence_from_gui()
        seq.setup = ''
        cals = self.adc_cals.get(sensor, {})
        channels = {}
        for st in seq.steps:
            if base is not None and st.name in base.channels:
                channels[st.name] = base.channels[st.name]
                continue
            cal = cals.get(st.name)
            if cal is not None:
                channels[st.name] = adc_setups.ChannelCal(cal.kind, cal.unit,
                                                          scale=cal.scale if cal.kind == 'ntc' else 1.0)
        setup = adc_setups.Setup(name=name, title=(title or '').strip() or (base.title if base else name),
                                 description=base.description if base else '', sensor=sensor, text=seq.to_text(),
                                 channels=channels, board_type=base.board_type if base else '', builtin=False)
        try:
            rv.add_item(adc_setups.to_item(setup), valid_from=valid_from)
        except Exception as exc:
            self.adc_status.setStyleSheet('color: #d64545;')
            self.adc_status.setText(f'profile not saved: {exc}')
            return None
        self.adc_fill_setups(sensor, name)
        self.adc_changed()
        self.adc_status.setStyleSheet('color: #c08000;')
        self.adc_status.setText(f'profile {name} saved as item setup/{name} - "Write to device" stores the name '
                                f'on the device; save the item library to keep it')
        return name

    def _redvypr(self):
        return getattr(self.device, 'redvypr', None)

    def adc_channel_address(self, channel, sensor=None):
        """Address of a channel of the ADC sequence of this norlog (deviceid = hardware ID)."""
        sensor = sensor or self.adc_sensor.currentText()
        return f"{channel} @ i:'{sensor}' and di:'{self.key}'"

    def adc_items(self, channel, sensor=None):
        """Items ({role: item}) of a channel, {} without redvypr or items."""
        rv = self._redvypr()
        if rv is None or not hasattr(rv, 'get_items'):
            return {}
        try:
            return rv.get_items(self.adc_channel_address(channel, sensor))
        except Exception:
            logger.debug('could not get the items of a channel', exc_info=True)
            return {}

    def adc_board_scale(self, channel, preset, found=None):
        """(R_ref, 'field of item') of a channel whose profile takes the NTC scale from an item, else None."""
        if preset is None or not getattr(preset, 'scale_ref', ()):
            return None
        role, key = preset.scale_ref
        found = self.adc_items(channel) if found is None else found
        value, item = ritems.param_from(found, role, key)
        if value is None or not value > 0:
            return None
        return value, f'{key} of {item.ref}'

    def adc_show_items(self):
        """Sensor and board of every channel; warns if an NTC calibration differs from R_ref of the board."""
        sensor = self.adc_sensor.currentText()
        setup = adc_setups.get(self.adc_setup.currentData())
        cals = self.adc_cals.get(sensor, {})
        parts, warnings = [], []
        for r in range(self.adc_table.rowCount()):
            cell = self.adc_table.item(r, 0)
            name = cell.text() if cell is not None else ''
            if not name:
                continue
            found = self.adc_items(name, sensor)
            sens, board = found.get('sensor'), found.get('board')
            if sens is not None:
                parts.append(f"{name}: {sens.ref}" + (f" ({board.ref})" if board is not None else ''))
            tip = '\n'.join(f'{role}: {it.ref}' for role, it in found.items())
            cell.setToolTip(tip or 'no items (Items window of redvypr)')
            preset = setup.channels.get(name) if setup is not None else None
            bscale = self.adc_board_scale(name, preset, found)
            cal = cals.get(name)
            if bscale is not None and cal is not None and cal.kind == 'ntc' and \
                    abs(cal.scale - bscale[0]) > 1e-9 * max(1.0, abs(bscale[0])):
                warnings.append(f'{name}: calibration R_ref {cal.scale:.12g} differs from {bscale[1]} '
                                f'= {bscale[0]:.12g} Ohm')
        if not parts and not warnings:
            self.adc_items_state.setStyleSheet('color: gray;')
            self.adc_items_state.setText('items: none assigned' if self._redvypr() is not None else '')
            return
        text = 'items: ' + ('; '.join(parts) if parts else 'none assigned')
        if warnings:
            text += '\n' + '\n'.join(warnings)
        self.adc_items_state.setStyleSheet('color: #c08000;' if warnings else '')
        self.adc_items_state.setText(text)

    def adc_show_setup_state(self):
        """Setup of the device compared with its profile and the calibrations on the device."""
        self.adc_show_items()
        sensor = self.adc_sensor.currentText()
        st = self.adc_state.get(sensor)
        if st is None:
            self.adc_setup_state.setText('')
            return
        try:
            seq = adc_sequence.parse(st.get('cfg', ''))
        except adc_sequence.SequenceError:
            self.adc_setup_state.setText('')
            return
        if 'setup' not in st and not seq.setup:
            self.adc_setup_state.setStyleSheet('color: gray;')
            self.adc_setup_state.setText('device: setup profiles need firmware >= 0.4.51')
            return
        cals = self.adc_cals.get(sensor) if sensor in self.adc_cals else None
        text, ok = adc_setups.status_text(seq, seq.setup, cals)
        self.adc_setup_state.setStyleSheet('' if ok else 'color: #c08000;')
        self.adc_setup_state.setText(f'device: {text}' if text else 'device: no setup profile')

    def adc_show_sequence(self, seq, values=None):
        """Fill the table; values: {name: (value text, calibrated text, raw text)}."""
        values = values or {}
        self.adc_loading = True
        try:
            self.adc_on.setChecked(seq.on)
            self.adc_sps.setCurrentText(seq.sps)
            self.adc_filter.setCurrentText(seq.filter)
            self.adc_interval.setValue(seq.interval_ms / 1000.0)
            self.adc_fill_setups(self.adc_sensor.currentText(), seq.setup)
            self.adc_table.setRowCount(len(seq.steps))
            for r, st in enumerate(seq.steps):
                self._adc_set_row(r, st, *values.get(st.name, ('', '', '')))
            self.adc_show_calibrations()
            self.adc_table.resizeColumnsToContents()
        finally:
            self.adc_loading = False
        self.adc_changed()

    def adc_show_calibrations(self):
        """Tooltips of the 'Calibrated' cells, unit for channels with a calibration but no value yet."""
        cals = self.adc_cals.get(self.adc_sensor.currentText(), {})
        loading, self.adc_loading = self.adc_loading, True
        for r in range(self.adc_table.rowCount()):
            name = self.adc_table.item(r, 0).text() if self.adc_table.item(r, 0) else ''
            item = self.adc_table.item(r, self.COL_CAL)
            if item is None:
                continue
            cal = cals.get(name)
            item.setToolTip(cal.summary() + (f' ({cal.id})' if cal.id else '') if cal
                            else 'no calibration (double click to add one)')
            if cal and not item.text():
                item.setText(f'[{cal.unit}]')
            elif not cal and item.text().startswith('['):
                item.setText('')
        self.adc_loading = loading

    def adc_changed(self, *_args):
        if self.adc_loading:
            return
        t = self.adc_table
        for r in range(t.rowCount()):
            if t.cellWidget(r, 1) is None:
                continue
            internal = t.cellWidget(r, 1).currentText() in adc_sequence.INTERNAL
            idac = t.cellWidget(r, 5).currentText() != '0'
            for col in range(2, self.COL_BIAS + 1):
                t.cellWidget(r, col).setEnabled(not internal and (col not in (6, 7) or idac))
        seq = self.adc_sequence_from_gui()
        text = seq.to_text()
        if self.adc_text.text() != text:
            self.adc_text.setText(text)
        dur = seq.duration_ms()
        self.adc_dur_label.setText(f'one run approx. {dur / 1000:.2f} s'
                                   + (' - longer than the interval, runs without pause'
                                      if seq.steps and dur > seq.interval_ms else ''))
        device = self.adc_state.get(self.adc_sensor.currentText())
        try:
            canonical = adc_sequence.parse(text).to_text()
            error = ''
        except adc_sequence.SequenceError as exc:
            canonical, error = None, str(exc)
        if error:
            self.adc_status.setStyleSheet('color: #d64545;')
            self.adc_status.setText(f'invalid: {error}')
        elif device is not None and canonical != device.get('cfg'):
            self.adc_status.setStyleSheet('color: #c08000;')
            self.adc_status.setText('changed - not yet written to the device')
        elif device is not None:
            self.adc_status.setStyleSheet('')
            self.adc_status.setText('same as on the device')

    def adc_add_step(self):
        names = {self._adc_row_step(r).name for r in range(self.adc_table.rowCount())}
        i = 0
        while f'ch{i}' in names:
            i += 1
        if self.adc_table.rowCount() >= adc_sequence.MAX_STEPS:
            return
        r = self.adc_table.rowCount()
        self.adc_loading = True
        self.adc_table.insertRow(r)
        self._adc_set_row(r, adc_sequence.AdcStep(name=f'ch{i}', p=str(min(r, 11)), n='COM', gain='off'))
        self.adc_loading = False
        self.adc_changed()

    def adc_remove_step(self):
        rows = sorted({i.row() for i in self.adc_table.selectedIndexes()}, reverse=True)
        for r in rows:
            self.adc_table.removeRow(r)
        self.adc_changed()

    def adc_move_step(self, delta):
        r = self.adc_table.currentRow()
        seq = self.adc_sequence_from_gui()
        if not 0 <= r < len(seq.steps) or not 0 <= r + delta < len(seq.steps):
            return
        seq.steps[r], seq.steps[r + delta] = seq.steps[r + delta], seq.steps[r]
        self.adc_show_sequence(seq, self._adc_table_values())
        self.adc_table.selectRow(r + delta)

    def _adc_table_values(self):
        t = self.adc_table

        def text(r, c):
            return t.item(r, c).text() if t.item(r, c) else ''
        return {self._adc_row_step(r).name: (text(r, self.COL_VALUE), text(r, self.COL_CAL), text(r, self.COL_RAW))
                for r in range(t.rowCount())}

    def adc_use_text(self):
        try:
            seq = adc_sequence.parse(self.adc_text.text(), base=self.adc_sequence_from_gui())
        except adc_sequence.SequenceError as exc:
            self.adc_status.setStyleSheet('color: #d64545;')
            self.adc_status.setText(f'invalid: {exc}')
            return
        self.adc_show_sequence(seq, self._adc_table_values())

    def adc_sensor_changed(self, sensor):
        self.adc_hint.setText(self.ADC_HINTS.get(sensor, ''))
        st = self.adc_state.get(sensor)
        if st is not None:
            self.adc_show_device(st)
        else:
            self.adc_info.setText('- (Read from device)')
            self.adc_show_sequence(adc_sequence.AdcSequence())
            self.adc_status.setText('')
        self.adc_show_setup_state()

    def adc_command(self, op, text='', channel=''):
        self.adc_busy = True
        self.update_run_state(self.running)
        self.adc_status.setStyleSheet('')
        self.adc_status.setText({'get': 'reading ...', 'set': 'writing ...', 'read': 'measuring ...',
                                 'cal_set': 'storing the calibration ...'}[op])
        self.device.thread_command(f'adc_{op}', {'target': self.key, 'sensor': self.adc_sensor.currentText(),
                                                 'text': text, 'channel': channel})

    def adc_write(self):
        seq = self.adc_sequence_from_gui()
        try:
            text = seq.validate()
        except adc_sequence.SequenceError as exc:
            self.adc_status.setStyleSheet('color: #d64545;')
            self.adc_status.setText(f'invalid: {exc}')
            return
        if not seq.steps and seq.on:
            self.adc_status.setStyleSheet('color: #d64545;')
            self.adc_status.setText('add at least one step')
            return
        device = self.adc_state.get(self.adc_sensor.currentText())
        if seq.setup and device is not None and 'setup' not in device:
            self.adc_status.setStyleSheet('color: #d64545;')
            self.adc_status.setText('setup profiles need firmware >= 0.4.51 (choose "- none -" or update)')
            return
        if seq.setup and not seq.steps:
            self.adc_status.setStyleSheet('color: #d64545;')
            self.adc_status.setText(f'setup {seq.setup} without steps: press "Load profile" first')
            return
        self.adc_command('set', text)

    def _adc_last_value(self, name):
        """(value, unit) of the last measurement of a channel on the device, or (None, unit)."""
        st = self.adc_state.get(self.adc_sensor.currentText()) or {}
        try:
            seq = adc_sequence.parse(st.get('cfg', ''))
        except adc_sequence.SequenceError:
            return None, ''
        last = st.get('last') or {}
        for i, step in enumerate(seq.steps):
            if step.name == name:
                vals = last.get('val') or []
                ok = last.get('cfg_id') == st.get('cfg_id') and i < len(vals) and not last.get('err', 0) & (1 << i)
                return (vals[i] if ok else None), step.unit()
        return None, ''

    def adc_calibration_catalog(self):
        """Function returning the calibrations of the metadata of redvypr, None without redvypr."""
        rv = self._redvypr()
        if rv is None or not hasattr(rv, '_copy_metadata'):
            return None
        from redvypr.devices.sensors.calibration import item_calibration
        return lambda: item_calibration.calibration_entries(rv._copy_metadata())

    def adc_slot_info(self, channel, sensor=None):
        """
        What the item tree says about a channel: ({slot, types, sn, itemtype, output}, (R_ref, text) or None).
        The slot is the slot of the channel in the tree of this norlog (even without a sensor in it); sn and
        itemtype are those of the sensor in it. R_ref is the reference of the slot output (R1 of the board).
        """
        rv = self._redvypr()
        if rv is None or not hasattr(rv, 'get_channel_slot'):
            return {}, None
        from redvypr.devices.sensors.calibration import item_calibration as ic
        try:
            address = self.adc_channel_address(channel, sensor)
            owner, slot, spec = rv.get_channel_slot(address)
            found = self.adc_items(channel, sensor)
        except Exception:
            logger.debug('could not get the slot of a channel', exc_info=True)
            return {}, None
        if slot is None:
            return {}, None
        item = found.get('sensor')
        out = ic.slot_output(spec)
        info = {'slot': slot, 'types': (spec.get('calibration') or {}).get('types'), 'output': out,
                'sn': ic.item_sn(item) if item is not None else None,
                'itemtype': item.itemtype if item is not None else None}
        scale = None
        if out is not None and isinstance(out.get('reference'), dict):
            value, unit, source, _problems = ic.slot_reference(found, owner, out['reference'])
            factor = ic.unit_factor(unit, 'Ohm')
            if value is not None and factor is not None:
                scale = (value * factor, source)
                info['output'] = dict(out, reference=dict(out['reference'], unit=unit))
        return info, scale

    def adc_table_menu(self, point):
        """Right click on a channel: its calibration (stored and applied on the device, firmware >= 0.4.16)."""
        row = self.adc_table.rowAt(point.y())
        if row < 0:
            return
        self.adc_table.selectRow(row)
        item = self.adc_table.item(row, 0)
        name = item.text() if item is not None and item.text() else f'channel {row + 1}'
        menu = QtWidgets.QMenu(self)
        act = menu.addAction(f'Calibration of {name} ...', lambda: self.adc_calibrate(row))
        act.setEnabled(self.running and not self.adc_busy)
        if not self.running:
            act.setToolTip('the gateway device must be running')
        menu.exec(self.adc_table.viewport().mapToGlobal(point))

    def adc_calibrate(self, row):
        if not 0 <= row < self.adc_table.rowCount():
            self.adc_status.setStyleSheet('color: #d64545;')
            self.adc_status.setText('select a channel (row) first')
            return
        step = self._adc_row_step(row)
        sensor = self.adc_sensor.currentText()
        x, x_unit = self._adc_last_value(step.name)
        setup = adc_setups.get(self.adc_setup.currentData())
        preset = setup.channels.get(step.name) if setup is not None else None
        slot_info, slot_scale = self.adc_slot_info(step.name, sensor)
        dlg = AdcCalibrationDialog(self, poly_calibration.cal_name(sensor, step.name), x_unit or step.unit(),
                                   self.adc_cals.get(sensor, {}).get(step.name), x, preset=preset,
                                   board_scale=slot_scale or self.adc_board_scale(step.name, preset),
                                   catalog=self.adc_calibration_catalog(), slot_info=slot_info)
        if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        if dlg.delete_requested:
            self.adc_command('cal_set', '', step.name)
        else:
            self.adc_command('cal_set', dlg.calibration.to_text(), step.name)

    @staticmethod
    def _adc_fmt_value(value, unit, err=False, ovr=False):
        if err:
            return 'error'
        if value is None:
            return '-'
        unit = {'degC': '°C', '1': ''}.get(unit, unit)
        text = f'{value:.7g} {unit}'.strip()
        return text + (' OVERRANGE' if ovr else '')

    def adc_show_device(self, st, table=True):
        """
        Show the answer of the device: state, last values and (table=True) its configuration.
        table=False: only the values of the steps with the same name (unsaved changes stay).
        """
        try:
            seq = adc_sequence.parse(st.get('cfg', ''))
        except adc_sequence.SequenceError as exc:
            self.adc_status.setStyleSheet('color: #d64545;')
            self.adc_status.setText(f"configuration of the device not readable: {exc}")
            return
        values = {}
        last = st.get('last') or {}
        cals = self.adc_cals.get(st.get('sensor', self.adc_sensor.currentText()), {})
        if last and last.get('cfg_id') == st.get('cfg_id'):
            vals, raws, cvals = last.get('val') or [], last.get('raw') or [], last.get('cal') or []
            for i, step in enumerate(seq.steps):
                if i < len(vals):
                    err = bool(last.get('err', 0) & (1 << i))
                    ovr = bool(last.get('ovr', 0) & (1 << i))
                    cal = cals.get(step.name)
                    cval = cvals[i] if i < len(cvals) else None
                    values[step.name] = (self._adc_fmt_value(vals[i], step.unit(), err, ovr),
                                         self._adc_fmt_value(cval, cal.unit, err)
                                         if cval is not None and cal is not None else '',
                                         str(raws[i]) if i < len(raws) and not err else '')
        if table:
            self.adc_show_sequence(seq, values)
        else:
            self.adc_loading = True
            for r in range(self.adc_table.rowCount()):
                item = self.adc_table.item(r, 0)
                for col, text in zip((self.COL_VALUE, self.COL_CAL, self.COL_RAW),
                                     values.get(item.text() if item else '', ('', '', ''))):
                    self.adc_table.item(r, col).setText(text)
            self.adc_show_calibrations()
            self.adc_loading = False
            self.adc_changed()
        age = f", last run {last.get('age_ms', 0) / 1000:.0f} s ago" if last else ''
        ncal = len(cals)
        self.adc_info.setText(f"{'found' if st.get('present') else 'NOT FOUND'}, sequence "
                              f"{'on' if st.get('on') else 'off'}, configuration {st.get('cfg_id')}, "
                              f"{st.get('runs', 0)} runs{age}" + (f", {ncal} calibrated" if ncal else ''))

    def adc_unsaved(self):
        """True if the table differs from the configuration last read from the device."""
        device = self.adc_state.get(self.adc_sensor.currentText())
        if device is None:
            return False
        try:
            return adc_sequence.parse(self.adc_sequence_from_gui().to_text()).to_text() != device.get('cfg')
        except adc_sequence.SequenceError:
            return True

    def on_adc_message(self, data):
        self.adc_busy = False
        self.update_run_state(self.running)
        if not data.get('ok'):
            if data.get('sensor') == self.adc_sensor.currentText():
                self.adc_status.setStyleSheet('color: #d64545;')
                self.adc_status.setText(data.get('message', 'error'))
            return
        sensor = data['sensor']
        current = sensor == self.adc_sensor.currentText()
        keep_table = current and data.get('op') in ('read', 'cal_set') and self.adc_unsaved()
        if 'cals' in data:
            self.adc_cals[sensor] = {ch: poly_calibration.PolyCalibration.from_device(d)
                                     for ch, d in (data.get('cals') or {}).items()}
        self.adc_state[sensor] = data['adc']
        if current:
            self.adc_show_device(data['adc'], table=not keep_table)
            message = data.get('message', '')
            if data.get('cal_message'):
                message = (message + '; ' if message else '') + data['cal_message']
            if keep_table:
                self.adc_status.setStyleSheet('color: #c08000;')
                self.adc_status.setText((message + ' - ' if message else '') +
                                        'the changes in the table are not yet written')
            elif message:
                self.adc_status.setStyleSheet('')
                self.adc_status.setText(message)
            self.adc_show_setup_state()

    # --- NMEA sensor at UART1, e.g. a wind meter (status firmware >= 0.4.13, settings >= 0.4.21) ---

    def _build_nmea_tab(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        self.nmea_busy = False
        self.nmea_device = None         # last answer of the device (nmea_get)

        box = QtWidgets.QGroupBox('Settings (stored on the device)')
        grid = QtWidgets.QGridLayout(box)
        self.nmea_on = QtWidgets.QCheckBox('receive at UART1 (RX: J1 pin 16 / J10 pin 4)')
        self.nmea_on.setToolTip('The receiver keeps the high frequency clock of the nRF52840 running '
                                '(about 0.5-1 mA). Every $xxMWV sentence is stored as wind packet on the SD card.')
        self.nmea_baud = QtWidgets.QComboBox()
        self.nmea_baud.setEditable(True)
        self.nmea_baud.addItems(['auto'] + [str(b) for b in ot_cli.NMEA_BAUDS])
        self.nmea_baud.setToolTip('auto: without a valid sentence the next of '
                                  + ', '.join(str(b) for b in ot_cli.NMEA_BAUDS) + ' baud is tried every 4 s')
        self.nmea_raw = QtWidgets.QCheckBox('store every sentence as raw packet on the SD card')
        self.nmea_raw.setToolTip('For diagnosis or sentences the norlog does not decode; '
                                 'about twice the amount of data')
        grid.addWidget(self.nmea_on, 0, 0, 1, 3)
        grid.addWidget(QtWidgets.QLabel('Baud rate'), 1, 0)
        grid.addWidget(self.nmea_baud, 1, 1)
        grid.addWidget(self.nmea_raw, 2, 0, 1, 3)
        grid.setColumnStretch(2, 1)
        lay.addWidget(box)

        box = QtWidgets.QGroupBox('Status')
        form = QtWidgets.QFormLayout(box)
        self.nmea_labels = {}
        for name in ('State', 'Sentences', 'Wind', 'Last sentence'):
            label = QtWidgets.QLabel('-')
            label.setWordWrap(True)
            label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
            form.addRow(name, label)
            self.nmea_labels[name] = label
        self.nmea_labels['Last sentence'].setFont(QtGui.QFontDatabase.systemFont(
            QtGui.QFontDatabase.SystemFont.FixedFont))
        lay.addWidget(box)

        row = QtWidgets.QHBoxLayout()
        read_btn = QtWidgets.QPushButton('Read from device')
        read_btn.clicked.connect(lambda: self.nmea_command('get'))
        write_btn = QtWidgets.QPushButton('Write to device')
        write_btn.setToolTip('Store the settings on the device, effective at once (firmware >= 0.4.21)')
        write_btn.clicked.connect(self.nmea_write)
        self.nmea_auto = QtWidgets.QCheckBox('refresh every 2 s')
        self.nmea_auto.setToolTip('Read the status repeatedly (over Thread one CoAP request every 2 s)')
        self.nmea_timer = QtCore.QTimer(self)
        self.nmea_timer.setInterval(2000)
        self.nmea_timer.timeout.connect(self.nmea_refresh)
        self.nmea_auto.toggled.connect(lambda on: self.nmea_timer.start() if on else self.nmea_timer.stop())
        self.finished.connect(lambda _r: self.nmea_timer.stop())
        for b_ in (read_btn, write_btn, self.nmea_auto):
            row.addWidget(b_)
        row.addStretch(1)
        lay.addLayout(row)
        self.nmea_status = QtWidgets.QLabel('')
        self.nmea_status.setWordWrap(True)
        self.nmea_status.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.nmea_status)
        hint = QtWidgets.QLabel('Shell of the device: "norlog nmea" (status), "norlog nmea monitor" (sentences '
                                'live, firmware >= 0.4.19). Wind packets: wind_dir [deg], wind_speed [m/s], '
                                'wind_ref (0 relative, 1 true), wind_valid.')
        hint.setWordWrap(True)
        hint.setStyleSheet('color: gray;')
        lay.addWidget(hint)
        lay.addStretch(1)
        self.nmea_run_widgets = [read_btn, write_btn, self.nmea_auto]
        return w

    def nmea_command(self, op, values=None):
        self.nmea_busy = True
        self.update_run_state(self.running)
        if op == 'set':
            self.nmea_status.setStyleSheet('')
            self.nmea_status.setText('writing ...')
        self.device.thread_command(f'nmea_{op}', {'target': self.key, 'values': values or {}})

    def nmea_refresh(self):
        if self.running and not self.nmea_busy:
            self.nmea_command('get')

    def nmea_write(self):
        baud = self.nmea_baud.currentText().strip().lower()
        try:
            values = {'on': self.nmea_on.isChecked(), 'raw': self.nmea_raw.isChecked(),
                      'baud': 'auto' if baud in ('auto', '0', '') else int(baud)}
            ot_cli.nmea_settings_text(**values)
        except ValueError:
            self.nmea_status.setStyleSheet('color: #d64545;')
            self.nmea_status.setText('baud rate: auto or 1200..1000000')
            return
        self.nmea_command('set', values)

    def nmea_show_device(self, st, settings=True):
        """Show the status of the device; settings=True also takes over its settings into the controls."""
        if settings:
            self.nmea_on.setChecked(bool(st.get('on')))
            self.nmea_raw.setChecked(bool(st.get('raw')))
            self.nmea_baud.setCurrentText('auto' if st.get('auto', True) else str(st.get('baud', '')))
        on = bool(st.get('on'))
        self.nmea_labels['State'].setText(
            f"{'on' if on else 'off'}, {st.get('baud', '?')} baud "
            f"({'automatic' if st.get('auto', True) else 'fixed'}), raw packets {'on' if st.get('raw') else 'off'}")
        age = st.get('age_ms', -1)
        self.nmea_labels['Sentences'].setText(
            f"{st.get('ok', 0)} valid, {st.get('err', 0)} checksum wrong"
            + (f", last {age / 1000:.1f} s ago" if age is not None and age >= 0 else ', none yet'))
        wind = st.get('wind')
        if wind:
            ref = 'true' if wind.get('ref') == 'T' else 'relative'
            self.nmea_labels['Wind'].setText(
                f"{wind.get('dir', 0):.1f}° ({ref}), {wind.get('spd', 0):.2f} m/s"
                f"{'' if wind.get('ok', True) else ', INVALID'}, {wind.get('age_ms', 0) / 1000:.1f} s ago")
        else:
            self.nmea_labels['Wind'].setText('- (no MWV sentence yet)')
        self.nmea_labels['Last sentence'].setText(st.get('last') or '-')

    def nmea_unsaved(self):
        st = self.nmea_device
        if st is None:
            return False
        baud = self.nmea_baud.currentText().strip().lower()
        device_baud = 'auto' if st.get('auto', True) else str(st.get('baud'))
        return (self.nmea_on.isChecked() != bool(st.get('on')) or self.nmea_raw.isChecked() != bool(st.get('raw'))
                or (baud or 'auto') != device_baud)

    def on_nmea_message(self, data):
        self.nmea_busy = False
        self.update_run_state(self.running)
        if not data.get('ok'):
            self.nmea_status.setStyleSheet('color: #d64545;')
            self.nmea_status.setText(data.get('message', 'error'))
            return
        # Refreshing keeps settings the user is editing; reading or writing takes over the device's
        keep = data.get('op') == 'get' and self.nmea_auto.isChecked() and self.nmea_unsaved()
        self.nmea_device = data['nmea']
        self.nmea_show_device(data['nmea'], settings=not keep)
        if keep:
            self.nmea_status.setStyleSheet('color: #c08000;')
            self.nmea_status.setText('the changed settings are not yet written')
        elif data.get('message') or not self.nmea_auto.isChecked():
            self.nmea_status.setStyleSheet('')
            self.nmea_status.setText(data.get('message', ''))

    # --- magnetometer: measurement and calibration (firmware >= 0.4.12) ---

    MAG_PLANES = (('x', 'y', 0, 1), ('x', 'z', 0, 2), ('y', 'z', 1, 2))

    def _build_mag_tab(self):
        import pyqtgraph
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        self.mag_points = []            # recorded points (µT)
        self.mag_fit = None             # MagCalibration of the last fit
        self.mag_device_cal = None      # calibration on the device
        self.mag_recording = False
        self.mag_run_widgets = []

        box = QtWidgets.QGroupBox('On the device')
        grid = QtWidgets.QGridLayout(box)
        self.mag_cal_label = QtWidgets.QLabel('calibration: - (Read)')
        self.mag_cal_label.setWordWrap(True)
        self.mag_cal_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.mag_value_label = QtWidgets.QLabel('field: -')
        self.mag_value_label.setWordWrap(True)
        self.mag_value_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        read_btn = QtWidgets.QPushButton('Read')
        read_btn.setToolTip('Read the calibration and the last measurement of the device (firmware >= 0.4.12)')
        read_btn.clicked.connect(self.mag_read_device)
        del_btn = QtWidgets.QPushButton('Delete calibration')
        del_btn.clicked.connect(self.mag_delete_calibration)
        grid.addWidget(self.mag_cal_label, 0, 0, 1, 3)
        grid.addWidget(self.mag_value_label, 1, 0, 1, 3)
        grid.addWidget(read_btn, 2, 0)
        grid.addWidget(del_btn, 2, 1)
        grid.setColumnStretch(2, 1)
        lay.addWidget(box)

        box = QtWidgets.QGroupBox('Calibrate (hard and soft iron)')
        grid = QtWidgets.QGridLayout(box)
        note = QtWidgets.QLabel('Mount the device as it will be used (battery, housing). Start the recording and turn '
                                'the device slowly in all directions (all sides up, rotate around every axis) until '
                                'all directions are covered. Keep away from iron, magnets and cables with current.')
        note.setWordWrap(True)
        note.setStyleSheet('color: gray;')
        self.mag_dur = QtWidgets.QSpinBox()
        self.mag_dur.setRange(10, 120)
        self.mag_dur.setValue(60)
        self.mag_dur.setSuffix(' s')
        self.mag_hz = QtWidgets.QSpinBox()
        self.mag_hz.setRange(1, 20)
        self.mag_hz.setValue(10)
        self.mag_hz.setSuffix(' Hz')
        for spin in (self.mag_dur, self.mag_hz):
            spin.setToolTip('The device stores at most 600 values (firmware >= 0.4.45, before 1200), e.g. 60 s at '
                         '10 Hz; a longer recording ends at 600 values')
        self.mag_start_btn = QtWidgets.QPushButton('Start recording')
        self.mag_start_btn.clicked.connect(self.mag_start_recording)
        self.mag_stop_btn = QtWidgets.QPushButton('Stop')
        self.mag_stop_btn.setEnabled(False)
        self.mag_stop_btn.clicked.connect(lambda: self.device.thread_command('mag_cal_stop', {}))
        self.mag_progress = QtWidgets.QProgressBar()
        self.mag_progress.setRange(0, 100)
        self.mag_status = QtWidgets.QLabel('')
        self.mag_status.setWordWrap(True)
        self.mag_kind = QtWidgets.QComboBox()
        self.mag_kind.addItems(['auto', 'ellipsoid', 'sphere'])
        self.mag_kind.setToolTip('auto: hard and soft iron (ellipsoid) if enough directions are covered, otherwise '
                                 'hard iron only (sphere)')
        self.mag_fit_btn = QtWidgets.QPushButton('Fit')
        self.mag_fit_btn.clicked.connect(self.mag_do_fit)
        self.mag_apply_btn = QtWidgets.QPushButton('Apply to device')
        self.mag_apply_btn.setEnabled(False)
        self.mag_apply_btn.clicked.connect(self.mag_apply)
        save_btn = QtWidgets.QPushButton('Save points ...')
        save_btn.clicked.connect(self.mag_save_points)
        load_btn = QtWidgets.QPushButton('Load points ...')
        load_btn.clicked.connect(self.mag_load_points)
        self.mag_fit_label = QtWidgets.QLabel('')
        self.mag_fit_label.setWordWrap(True)
        self.mag_fit_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        grid.addWidget(note, 0, 0, 1, 6)
        grid.addWidget(QtWidgets.QLabel('Duration'), 1, 0)
        grid.addWidget(self.mag_dur, 1, 1)
        grid.addWidget(QtWidgets.QLabel('Rate'), 1, 2)
        grid.addWidget(self.mag_hz, 1, 3)
        grid.addWidget(self.mag_start_btn, 1, 4)
        grid.addWidget(self.mag_stop_btn, 1, 5)
        grid.addWidget(self.mag_progress, 2, 0, 1, 6)
        grid.addWidget(self.mag_status, 3, 0, 1, 6)
        grid.addWidget(QtWidgets.QLabel('Fit'), 4, 0)
        grid.addWidget(self.mag_kind, 4, 1)
        grid.addWidget(self.mag_fit_btn, 4, 2)
        grid.addWidget(self.mag_apply_btn, 4, 3)
        grid.addWidget(save_btn, 4, 4)
        grid.addWidget(load_btn, 4, 5)
        grid.addWidget(self.mag_fit_label, 5, 0, 1, 6)
        lay.addWidget(box)

        plots = QtWidgets.QHBoxLayout()
        self.mag_plots = []
        for a, b, _i, _j in self.MAG_PLANES:
            pw = pyqtgraph.PlotWidget()
            pw.setBackground('w')
            pw.setAspectLocked(True)
            pw.showGrid(x=True, y=True, alpha=0.3)
            pw.setLabel('bottom', f'{a} [µT]')
            pw.setLabel('left', f'{b} [µT]')
            pw.setMinimumHeight(220)
            raw = pyqtgraph.ScatterPlotItem(size=4, pen=None, brush=pyqtgraph.mkBrush(150, 150, 150, 160))
            cal = pyqtgraph.ScatterPlotItem(size=4, pen=None, brush=pyqtgraph.mkBrush(30, 100, 220, 200))
            circle = pyqtgraph.PlotDataItem(pen=pyqtgraph.mkPen((220, 60, 60), width=1.5))
            for item in (raw, cal, circle):
                pw.addItem(item)
            self.mag_plots.append((raw, cal, circle))
            plots.addWidget(pw)
        lay.addLayout(plots)
        legend = QtWidgets.QLabel('gray: recorded (raw), blue: calibrated, red: sphere of the calibration')
        legend.setStyleSheet('color: gray;')
        lay.addWidget(legend)
        self.mag_run_widgets = [read_btn, del_btn, self.mag_start_btn, self.mag_dur, self.mag_hz]
        self.mag_update_buttons()
        return w

    def mag_update_buttons(self):
        self.mag_fit_btn.setEnabled(len(self.mag_points) >= mag_calibration.MIN_POINTS and not self.mag_recording)
        self.mag_apply_btn.setEnabled(self.running and self.mag_fit is not None and not self.mag_recording)

    def mag_read_device(self):
        self.device.thread_command('cal_get', {'target': self.key})
        self.device.thread_command('mag_read', {'target': self.key})

    def mag_delete_calibration(self):
        answer = QtWidgets.QMessageBox.question(self, 'Delete calibration',
                                                'Delete the magnetometer calibration on the device? The device then '
                                                'stores the raw field only.')
        if answer == QtWidgets.QMessageBox.StandardButton.Yes:
            self.device.thread_command('cal_set', {'target': self.key, 'name': 'mag', 'text': ''})

    def mag_start_recording(self):
        self.mag_points = []
        self.mag_fit = None
        self.mag_recording = True
        self.mag_progress.setValue(0)
        self.mag_status.setStyleSheet('')
        self.mag_status.setText('Starting ... turn the device slowly in all directions')
        self.mag_fit_label.setText('')
        self.mag_plot()
        self.update_run_state(self.running)
        self.mag_update_buttons()
        self.device.thread_command('mag_cal', {'target': self.key, 'dur': self.mag_dur.value(),
                                               'hz': self.mag_hz.value()})

    def on_mag_message(self, packetid, data):
        if packetid == 'mag_result':
            if data.get('ok'):
                m = data['mag']
                text = f"field raw: x {m['x']:.2f}, y {m['y']:.2f}, z {m['z']:.2f} µT"
                if 'xc' in m:
                    text += f"; calibrated: x {m['xc']:.2f}, y {m['yc']:.2f}, z {m['zc']:.2f} µT"
                text += f"; |B| {m.get('b', 0):.2f} µT, heading {m.get('heading', 0):.1f}° (only level)"
                self.mag_value_label.setText(text)
            else:
                self.mag_value_label.setText(f"field: {data.get('message', '')}")
        elif packetid == 'cal_result':
            if data.get('ok'):
                self.mag_device_cal = mag_calibration.MagCalibration.from_device((data.get('cal') or {}).get('mag'))
                self.mag_cal_label.setText('calibration: ' + (self.mag_device_cal.summary() if self.mag_device_cal
                                                              else 'none (raw field)'))
                if data.get('message'):
                    self.mag_status.setStyleSheet('')
                    self.mag_status.setText(data['message'])
            else:
                self.mag_cal_label.setText(f"calibration: {data.get('message', '')}")
        elif packetid == 'mag_cal_progress':
            self.mag_points.extend(tuple(p) for p in data.get('new', []))
            total = data.get('total') or 1
            self.mag_progress.setValue(int(100 * len(self.mag_points) / total))
            self.mag_status.setText(f"{len(self.mag_points)} of {total} values, {self.mag_coverage_text()}"
                                    + (" - keep turning" if len(self.mag_points) < total else ""))
            self.mag_plot()
        elif packetid == 'mag_cal_done':
            self.mag_recording = False
            if data.get('points') and len(data['points']) >= len(self.mag_points):
                self.mag_points = [tuple(p) for p in data['points']]
            self.mag_progress.setValue(100 if data.get('ok') else self.mag_progress.value())
            self.mag_status.setStyleSheet('' if data.get('ok') else 'color: #d64545;')
            self.mag_status.setText(f"{data.get('message', '')}; {self.mag_coverage_text()}")
            self.update_run_state(self.running)
            self.mag_update_buttons()
            if len(self.mag_points) >= mag_calibration.MIN_POINTS:
                self.mag_do_fit()
            else:
                self.mag_plot()

    def mag_coverage_text(self):
        import numpy as np
        if len(self.mag_points) < mag_calibration.MIN_POINTS:
            return 'coverage: -'
        try:
            center, _r = mag_calibration.fit_sphere(np.array(self.mag_points))
            return f'coverage {mag_calibration.coverage(self.mag_points, center)} of 26 directions'
        except (mag_calibration.CalibrationError, np.linalg.LinAlgError):
            return 'coverage: -'

    def mag_do_fit(self):
        import numpy as np
        try:
            self.mag_fit = mag_calibration.fit(np.array(self.mag_points), kind=self.mag_kind.currentText())
            self.mag_fit.id = f"redvypr {datetime.datetime.now():%Y%m%d}"
            f = self.mag_fit
            what = 'hard and soft iron (ellipsoid)' if f.kind == 'ellipsoid' else 'hard iron only (sphere)'
            self.mag_fit_label.setStyleSheet('')
            self.mag_fit_label.setText(
                f"Fit: {what}, {f.n} values, {f.coverage} of 26 directions\n"
                f"hard iron b = {f.b[0]:.2f}, {f.b[1]:.2f}, {f.b[2]:.2f} µT; field {f.field_ut:.2f} µT "
                f"(earth field about 25-65 µT, Germany about 49 µT); residual {f.rms_ut:.2f} µT\n"
                f"A = {np.array2string(f.A, precision=4, suppress_small=True).replace(chr(10), ' ')}")
        except (mag_calibration.CalibrationError, np.linalg.LinAlgError) as exc:
            self.mag_fit = None
            self.mag_fit_label.setStyleSheet('color: #d64545;')
            self.mag_fit_label.setText(f'Fit: {exc}')
        self.mag_update_buttons()
        self.mag_plot()

    def mag_apply(self):
        if self.mag_fit is None:
            return
        answer = QtWidgets.QMessageBox.question(
            self, 'Apply calibration', f'Store this calibration on the device?\n\n{self.mag_fit.summary()}')
        if answer == QtWidgets.QMessageBox.StandardButton.Yes:
            self.device.thread_command('cal_set', {'target': self.key, 'name': 'mag', 'text': self.mag_fit.to_text()})

    def mag_plot(self):
        import numpy as np
        pts = np.array(self.mag_points, dtype=float).reshape(-1, 3)
        cal = self.mag_fit.apply(pts) if self.mag_fit is not None and len(pts) else np.zeros((0, 3))
        phi = np.linspace(0, 2 * np.pi, 120)
        for (raw_item, cal_item, circle), (_a, _b, i, j) in zip(self.mag_plots, self.MAG_PLANES):
            raw_item.setData(pts[:, i], pts[:, j]) if len(pts) else raw_item.clear()
            cal_item.setData(cal[:, i], cal[:, j]) if len(cal) else cal_item.clear()
            if self.mag_fit is not None:
                r = self.mag_fit.field_ut
                circle.setData(r * np.cos(phi), r * np.sin(phi))
            else:
                circle.clear()

    def mag_save_points(self):
        if not self.mag_points:
            return
        name = (self.entry or {}).get('hwid') or self.key
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, 'Save magnetometer points',
                                                        f'mag_points_{name}.csv', 'CSV (*.csv)')
        if path:
            with open(path, 'w', encoding='utf-8') as f:
                f.write('x_ut,y_ut,z_ut\n')
                for x, y, z in self.mag_points:
                    f.write(f'{x:.4f},{y:.4f},{z:.4f}\n')

    def mag_load_points(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, 'Load magnetometer points', '', 'CSV (*.csv)')
        if not path:
            return
        points = []
        with open(path, encoding='utf-8') as f:
            for line in f:
                try:
                    points.append(tuple(float(v) for v in line.strip().split(',')[:3]))
                except ValueError:
                    continue        # header
        self.mag_points = [p for p in points if len(p) == 3]
        self.mag_fit = None
        self.mag_status.setText(f'{len(self.mag_points)} values loaded; {self.mag_coverage_text()}')
        self.mag_do_fit() if len(self.mag_points) >= mag_calibration.MIN_POINTS else self.mag_plot()

    def _build_firmware_tab(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        row = QtWidgets.QHBoxLayout()
        self.fw_path = QtWidgets.QLineEdit(self.cfg.firmware_image)
        self.fw_path.setPlaceholderText('.../build/norlog_firmware_v0_X_rev02/zephyr/zephyr.signed.bin')
        self.fw_path.textChanged.connect(lambda t: setattr(self.cfg, 'firmware_image', t))
        browse = QtWidgets.QPushButton('Browse ...')
        browse.clicked.connect(self.browse_image)
        row.addWidget(QtWidgets.QLabel('Image'))
        row.addWidget(self.fw_path, 1)
        row.addWidget(browse)
        self.fw_info = QtWidgets.QLabel('')
        self.fw_method = QtWidgets.QLabel('')
        self.fw_method.setWordWrap(True)
        self.fw_method.setStyleSheet('color: gray;')
        self.fw_auto = QtWidgets.QCheckBox('Auto update at power-up: install a newer /fw/update.bin '
                                           '(or /fw/zephyr.signed.bin) from the SD card')
        self.fw_auto.setToolTip('Stored on the device (norlog fw auto on|off); serial only for now')
        self.fw_auto.toggled.connect(
            lambda on: self.send_shell(f'norlog fw auto {"on" if on else "off"}'))
        self.fw_force = QtWidgets.QCheckBox('Flash even if this image is already installed')
        self.fw_force.setChecked(self.cfg.firmware_force)
        self.fw_force.toggled.connect(lambda v: setattr(self.cfg, 'firmware_force', v))
        btn_row = QtWidgets.QHBoxLayout()
        self.fw_flash = QtWidgets.QPushButton('Flash device')
        self.fw_flash.clicked.connect(self.flash)
        self.fw_cancel = QtWidgets.QPushButton('Cancel')
        self.fw_cancel.clicked.connect(lambda: self.device.thread_command('flash_cancel', {}))
        btn_row.addWidget(self.fw_flash)
        btn_row.addWidget(self.fw_cancel)
        self.fw_progress = QtWidgets.QProgressBar()
        self.fw_progress.setRange(0, 100)
        self.fw_log = QtWidgets.QPlainTextEdit()
        self.fw_log.setReadOnly(True)
        lay.addLayout(row)
        lay.addWidget(self.fw_info)
        lay.addWidget(self.fw_method)
        lay.addWidget(self.fw_force)
        lay.addWidget(self.fw_auto)
        lay.addLayout(btn_row)
        lay.addWidget(self.fw_progress)

        # Loader (slot1) without SWD, firmware >= 0.4.42
        box = QtWidgets.QGroupBox('Loader (slot1, without SWD)')
        box_lay = QtWidgets.QVBoxLayout(box)
        row = QtWidgets.QHBoxLayout()
        self.loader_path = QtWidgets.QLineEdit(self.cfg.loader_image)
        self.loader_path.setPlaceholderText('.../build/norlog_loader/zephyr/zephyr.signed.bin')
        self.loader_path.textChanged.connect(lambda t: setattr(self.cfg, 'loader_image', t))
        browse = QtWidgets.QPushButton('Browse ...')
        browse.clicked.connect(self.browse_loader)
        row.addWidget(QtWidgets.QLabel('Image'))
        row.addWidget(self.loader_path, 1)
        row.addWidget(browse)
        self.loader_info = QtWidgets.QLabel('')
        self.loader_install = QtWidgets.QPushButton('Install loader')
        self.loader_install.setToolTip('Copies the image to /fw/loader.bin on the SD card; the app writes it to '
                                       'slot1 and verifies it (no reboot, firmware >= 0.4.42). If it fails, only '
                                       'the loader is invalid and the app keeps running: try again.')
        self.loader_install.clicked.connect(self.install_loader)
        box_lay.addLayout(row)
        box_lay.addWidget(self.loader_info)
        box_lay.addWidget(self.loader_install)
        lay.addWidget(box)

        lay.addWidget(self.fw_log, 1)
        self.fw_path.textChanged.connect(self.update_image_info)
        self.loader_path.textChanged.connect(self.update_loader_info)
        self.update_image_info()
        self.update_loader_info()
        return w

    def browse_loader(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, 'Signed loader image', self.loader_path.text(),
                                                        'MCUboot images (*.signed.bin);;All files (*)')
        if path:
            self.loader_path.setText(path)

    def update_loader_info(self):
        path = pathlib.Path(self.loader_path.text())
        if not path.is_file():
            self.loader_info.setText('')
            return
        try:
            image = path.read_bytes()
            info = smp_serial.image_info(image)
            text = f'Version {info["version"]}, {len(image) // 1024} KB'
            if len(image) > _Gateway.LOADER_SLOT_SIZE:
                text += ' - too large for slot1 (app image?)'
            self.loader_info.setText(text)
        except (ValueError, OSError, TypeError) as exc:
            self.loader_info.setText(f'Invalid image: {exc}')

    def install_loader(self):
        self.fw_progress.setValue(0)
        self.fw_log.clear()
        self.device.thread_command('loader_update', {'target': self.key, 'image': self.cfg.loader_image})

    def browse_image(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, 'Signed firmware image', self.fw_path.text(),
                                                        'MCUboot images (*.signed.bin);;All files (*)')
        if path:
            self.fw_path.setText(path)

    def update_image_info(self):
        path = pathlib.Path(self.fw_path.text())
        if not path.is_file():
            self.fw_info.setText('')
            return
        try:
            info = smp_serial.image_info(path.read_bytes())
            self.fw_info.setText(f'Version {info["version"]}, {info["size"] // 1024} KB, '
                                 f'hash {info["hash"].hex()[:16]}...')
        except (ValueError, OSError, TypeError) as exc:
            self.fw_info.setText(f'Invalid image: {exc}')

    def flash(self):
        self.fw_progress.setValue(0)
        self.fw_log.clear()
        if self.is_serial():
            self.device.thread_command('flash', {'image': self.cfg.firmware_image, 'target': self.key,
                                                 'force': self.cfg.firmware_force})
        else:
            self.device.thread_command('fw_update_node', {'target': self.key, 'image': self.cfg.firmware_image,
                                                          'force': self.cfg.firmware_force})

    # --- files (SD card) ---

    def _build_data_tab(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        info = QtWidgets.QLabel('Copies the log files of the SD card (data_*.cbor, index, catalog) 1:1 into the '
                                'archive folder, one subfolder per hardware ID. Only what is new is loaded; an '
                                'interrupted download continues where it stopped.')
        info.setWordWrap(True)
        lay.addWidget(info)
        row = QtWidgets.QHBoxLayout()
        self.data_folder = QtWidgets.QLineEdit(self.cfg.archive_folder)
        self.data_folder.editingFinished.connect(
            lambda: setattr(self.cfg, 'archive_folder', self.data_folder.text().strip() or 'norlog_archive'))
        browse = QtWidgets.QPushButton('Browse ...')
        browse.clicked.connect(self.data_browse)
        open_btn = QtWidgets.QPushButton('Open')
        open_btn.setToolTip('Open the archive folder of this device')
        open_btn.clicked.connect(self.data_open_folder)
        row.addWidget(QtWidgets.QLabel('Archive folder'))
        row.addWidget(self.data_folder, 1)
        row.addWidget(browse)
        row.addWidget(open_btn)
        lay.addLayout(row)
        show = QtWidgets.QPushButton('Show in Datafiles')
        show.setToolTip('The tab Datafiles of the gateway: overview of the packets, plot, publish')
        show.clicked.connect(self.show_in_datafiles)
        row.addWidget(show)
        row = QtWidgets.QHBoxLayout()
        self.data_list_btn = QtWidgets.QPushButton('List files')
        self.data_list_btn.setToolTip('Compare the log files of the SD card with the archive, nothing is '
                                      'downloaded; then select the files to load')
        self.data_list_btn.clicked.connect(self.data_list)
        self.data_verify = QtWidgets.QCheckBox('verify (CRC)')
        self.data_verify.setToolTip('Also compare every archived file completely with the card (CRC). Slow: over '
                                    'Thread one request per 64 KB. Without it, files of the same size count as '
                                    'up to date (the names are unique, downloads are verified by CRC).')
        self.data_order = QtWidgets.QComboBox()
        self.data_order.addItems(['oldest first', 'newest first'])
        self.data_order.setToolTip('Order of the download (the file names are chronological)')
        self.data_order.currentIndexChanged.connect(lambda _i: self.data_show_rows())
        sel_all = QtWidgets.QPushButton('All')
        sel_all.setToolTip('Select all files with something to load')
        sel_all.clicked.connect(lambda: self.data_select('all'))
        sel_none = QtWidgets.QPushButton('None')
        sel_none.clicked.connect(lambda: self.data_select('none'))
        sel_rows = QtWidgets.QPushButton('Marked rows')
        sel_rows.setToolTip('Select only the rows marked in the table (click, Shift/Ctrl+click)')
        sel_rows.clicked.connect(lambda: self.data_select('rows'))
        self.data_sel_label = QtWidgets.QLabel('')
        row.addWidget(self.data_list_btn)
        row.addWidget(self.data_verify)
        row.addWidget(QtWidgets.QLabel('Order'))
        row.addWidget(self.data_order)
        row.addWidget(QtWidgets.QLabel('Select'))
        for b_ in (sel_all, sel_none, sel_rows):
            row.addWidget(b_)
        row.addWidget(self.data_sel_label, 1)
        lay.addLayout(row)
        self.data_select_widgets = [sel_all, sel_none, sel_rows, self.data_order, self.data_verify]
        row = QtWidgets.QHBoxLayout()
        self.data_sync_btn = QtWidgets.QPushButton('Download')
        self.data_sync_btn.setToolTip('Load the selected files (all new data if the list was not read)')
        self.data_sync_btn.clicked.connect(self.data_sync)
        self.data_cancel_btn = QtWidgets.QPushButton('Cancel')
        self.data_cancel_btn.clicked.connect(self.data_cancel)
        self.data_convert_btn = QtWidgets.QPushButton('Convert to SQLite ...')
        self.data_convert_btn.setToolTip('Convert selected log files (*.cbor) of the archive into an SQLite '
                                         'database in the redvypr format: the packets in the table redvypr_raw '
                                         '(like "Save data" of the gateway) with their measurement time. Works '
                                         'without the device; packets already in the database (also received '
                                         'live) are not added twice.')
        self.data_convert_flat = QtWidgets.QCheckBox('Flat table for plots')
        self.data_convert_flat.setChecked(True)
        self.data_convert_flat.setToolTip('Also a data_flat table (one column per datastream): needed by the '
                                          'redvypr data sources, e.g. XY plot "Add line from database ..."')
        self.data_convert_btn.clicked.connect(self.data_convert)
        self.data_progress = QtWidgets.QProgressBar()
        self.data_progress.setRange(0, 100)
        self.data_progress.setValue(0)
        self.data_sd_btn = QtWidgets.QPushButton('SD card')
        self.data_sd_btn.setToolTip('Log files on the SD card: archive (move /log to /archive/<name>_<date_time> '
                                    'on the card, logging continues in a new /log), delete, or format the card '
                                    '(firmware >= 0.4.44)')
        self.data_sd_btn.setMenu(sd_ops_menu(self, self.data_sd_op))
        row.addWidget(self.data_sync_btn)
        row.addWidget(self.data_convert_btn)
        row.addWidget(self.data_convert_flat)
        row.addWidget(self.data_cancel_btn)
        row.addWidget(self.data_sd_btn)
        row.addWidget(self.data_progress, 1)
        lay.addLayout(row)
        self.data_status = QtWidgets.QLabel('')
        self.data_status.setWordWrap(True)
        self.data_status.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.data_status)
        self.data_files = QtWidgets.QTableWidget(0, len(self.DATA_COLS))
        self.data_files.setHorizontalHeaderLabels(self.DATA_COLS)
        self.data_files.horizontalHeader().setStretchLastSection(True)
        self.data_files.verticalHeader().setVisible(False)
        self.data_files.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.data_files.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.data_files.itemChanged.connect(self.data_item_changed)
        lay.addWidget(self.data_files, 1)
        self.data_busy = False
        self.data_dir = None
        self.convert_worker = None
        self.data_rows = {}             # stem -> {'files': {name: {'card', 'local', 'state'}}, 'sel', 'run'}
        self.data_listed = False        # list read: download only the selected files
        self.data_loading = False
        self.data_current = None        # (stem, done at its start, bytes to load) during the download
        self.data_queue = None          # selected stems in download order
        return w

    # --- data: file list, selection and order ---

    DATA_COLS = ['File', 'No.', 'Boot', 'Start', 'On card', 'In archive', 'To load', 'State']
    COL_DATA_STATE = 7
    DATA_NAME_RE = re.compile(r'data_(\d+)_(\d{4}-\d{2}-\d{2})_(\d{2})(\d{2})(\d{2})_(\d+)$')
    DATA_STATES = {'unchanged': 'up to date', 'new': 'new', 'grown': 'more on the card',
                   'mismatch': 'differs from the card: load again (old copy kept)', 'listing': 'reading ...'}

    @staticmethod
    def _kb(n):
        return f'{n / 1024:.1f} KB' if n < 1024 * 1024 else f'{n / 1024 / 1024:.2f} MB'

    @staticmethod
    def _data_to_load(files):
        return sum(f['card'] if f['state'] == 'mismatch' else max(0, f['card'] - f['local'])
                   for f in files.values())

    def _data_state(self, files):
        for state in ('mismatch', 'grown', 'new'):
            if any(f['state'] == state for f in files.values()):
                return state
        return 'unchanged'

    def data_list(self):
        self.cfg.archive_folder = self.data_folder.text().strip() or 'norlog_archive'
        self.data_busy = True
        self.update_run_state(self.running)
        self.data_status.setStyleSheet('')
        verify = self.data_verify.isChecked()
        self.data_prev_rows = self.data_rows if self.data_listed else {}    # keeps the selection
        self.data_progress.setRange(0, 0)       # number of files unknown until the listing is complete
        self.data_status.setText('Reading the file list' + (' and comparing the archive by CRC' if verify else '')
                                 + ' ...')
        self.device.thread_command('data_list', {'target': self.key, 'folder': self.cfg.archive_folder,
                                                 'verify': verify})

    def data_stems(self):
        """Stems in download order."""
        return sorted(self.data_rows, reverse=self.data_order.currentIndex() == 1)

    def data_show_rows(self):
        self.data_loading = True
        t = self.data_files
        stems = self.data_stems()
        t.setRowCount(len(stems))
        for r, stem in enumerate(stems):
            d = self.data_rows[stem]
            data = d['files'].get(stem + '.cbor') or next(iter(d['files'].values()))
            m = self.DATA_NAME_RE.match(stem)
            # file name: data_<file number>_<start date>_<time>_<uptime s>; the boot comes from the catalog
            number, start = (str(int(m.group(1))), f'{m.group(2)} {m.group(3)}:{m.group(4)}:{m.group(5)}') if m \
                else ('', '')
            boot = '' if data.get('boot') is None else str(data['boot'])
            todo = self._data_to_load(d['files'])
            listing = data['state'] == 'listing'
            state = 'reading ...' if listing else \
                (d.get('run') or self.DATA_STATES.get(self._data_state(d['files']), ''))
            item = QtWidgets.QTableWidgetItem(stem + '.cbor')
            if self.data_listed:
                item.setFlags(item.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(QtCore.Qt.CheckState.Checked if d.get('sel') else QtCore.Qt.CheckState.Unchecked)
            item.setData(QtCore.Qt.ItemDataRole.UserRole, stem)
            t.setItem(r, 0, item)
            local = '...' if listing else self._kb(data['local'])
            todo_text = '...' if listing else (self._kb(todo) if todo else '-')
            for col, text in enumerate([number, boot, start, self._kb(data['card']), local, todo_text, state],
                                       start=1):
                it = QtWidgets.QTableWidgetItem(text)
                if col in (1, 2, 4, 5, 6):
                    it.setTextAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
                t.setItem(r, col, it)
        t.resizeColumnsToContents()
        self.data_loading = False
        self.data_update_selection_label()

    def data_update_selection_label(self):
        if not self.data_listed:
            self.data_sel_label.setText('')
            return
        sel = [s for s, d in self.data_rows.items() if d.get('sel')]
        todo = sum(self._data_to_load(self.data_rows[s]['files']) for s in sel)
        new = sum(1 for d in self.data_rows.values() if self._data_to_load(d['files']))
        self.data_sel_label.setText(f'{len(sel)} of {len(self.data_rows)} files selected, {self._kb(todo)} to load '
                                    f'({new} with new data)')

    def data_item_changed(self, item):
        if self.data_loading or item.column() != 0:
            return
        stem = item.data(QtCore.Qt.ItemDataRole.UserRole)
        if stem in self.data_rows:
            self.data_rows[stem]['sel'] = item.checkState() == QtCore.Qt.CheckState.Checked
            self.data_update_selection_label()

    def data_select(self, how):
        if not self.data_listed:
            self.data_status.setStyleSheet('color: #c08000;')
            self.data_status.setText('read the file list first ("List files")')
            return
        rows = {self.data_files.item(i.row(), 0).data(QtCore.Qt.ItemDataRole.UserRole)
                for i in self.data_files.selectedIndexes()}
        for stem, d in self.data_rows.items():
            d['sel'] = (how == 'all' and self._data_to_load(d['files']) > 0) or (how == 'rows' and stem in rows)
        self.data_show_rows()

    def on_data_list_partial(self, data):
        """A page of the directory listing: show the files already, the comparison follows."""
        self.data_listed = False
        self.data_rows = {}
        for f in data.get('files', []):
            d = self.data_rows.setdefault(norlog_archive.file_stem(f['name']), {'files': {}})
            d['files'][f['name']] = {'card': f['card'], 'local': 0, 'state': 'listing'}
        self.data_show_rows()
        n, total = data.get('n', 0), data.get('total')
        if total:       # firmware >= 0.4.22: number of entries known, otherwise the bar keeps running
            self.data_progress.setRange(0, 100)
            self.data_progress.setValue(int(100 * n / total))
        self.data_status.setText(f"Reading the file list: {n}" + (f" of {total}" if total else '')
                                 + f" entries ({len(self.data_rows)} data files) ...")

    def on_data_list(self, data):
        self.data_busy = False
        self.update_run_state(self.running)
        self.data_progress.setRange(0, 100)
        if not data.get('ok'):
            self.data_status.setStyleSheet('color: #d64545;')
            self.data_status.setText(data.get('message', 'error'))
            return
        self.data_dir = data.get('dir') or self.data_dir
        old = getattr(self, 'data_prev_rows', {})
        self.data_rows = {}
        for f in data.get('files', []):
            stem = norlog_archive.file_stem(f['name'])
            d = self.data_rows.setdefault(stem, {'files': {}})
            d['files'][f['name']] = {k: f.get(k) for k in ('card', 'local', 'state', 'boot')}
        for stem, d in self.data_rows.items():
            # keep a selection made before, otherwise everything with new data
            d['sel'] = old[stem].get('sel', False) if stem in old else self._data_to_load(d['files']) > 0
        self.data_listed = True
        self.data_show_rows()
        todo = sum(self._data_to_load(d['files']) for d in self.data_rows.values())
        self.data_status.setStyleSheet('')
        self.data_status.setText(f"{len(self.data_rows)} data files on the card, {self._kb(todo)} not in the archive "
                                 f"({data.get('dir')})")

    def _data_row_of(self, stem):
        for r in range(self.data_files.rowCount()):
            item = self.data_files.item(r, 0)
            if item is not None and item.data(QtCore.Qt.ItemDataRole.UserRole) == stem:
                return r
        return -1

    def _data_set_run(self, stem, text, active=False):
        """State text of a row during the download; the active row is highlighted and kept visible."""
        d = self.data_rows.get(stem)
        if d is None:
            return
        d['run'] = text
        r = self._data_row_of(stem)
        if r < 0:
            return
        self.data_loading = True
        self.data_files.item(r, self.COL_DATA_STATE).setText(text)
        font = self.data_files.item(r, 0).font()
        font.setBold(active)
        for c in range(self.data_files.columnCount()):
            self.data_files.item(r, c).setFont(font)
        self.data_loading = False
        if active:
            self.data_files.scrollToItem(self.data_files.item(r, 0))

    def _device_archive_dir(self):
        hwid = (self.entry.get('info') or {}).get('hwid') if getattr(self, 'entry', None) else None
        folder = self.data_dir or (str(pathlib.Path(self.cfg.archive_folder) / hwid) if hwid else
                                   self.cfg.archive_folder)
        return folder if pathlib.Path(folder).exists() else self.cfg.archive_folder

    def data_cancel(self):
        if self.convert_worker is not None:
            self.convert_worker.requestInterruption()
        else:
            self.device.thread_command('sync_cancel', {})

    def data_convert(self):
        folder = self._device_archive_dir()
        files, _ = QtWidgets.QFileDialog.getOpenFileNames(self, 'Log files to convert', folder,
                                                          'norlog log files (data_*.cbor);;All files (*)')
        if not files:
            return
        default = str(pathlib.Path(folder) / f'{pathlib.Path(folder).name}.sqlite')
        db_path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, 'SQLite database (new or extended)', default, 'SQLite (*.sqlite *.db);;All files (*)',
            options=QtWidgets.QFileDialog.Option.DontConfirmOverwrite)
        if not db_path:
            return
        self.start_convert(files, db_path)

    def start_convert(self, files, db_path):
        sn = (getattr(self, 'entry', None) or {}).get('sn')
        self.convert_flat = self.data_convert_flat.isChecked()
        self.convert_worker = ConvertWorker(files, db_path, sn=sn, flat=self.convert_flat, parent=self)
        self.convert_worker.progress.connect(self.on_convert_progress)
        self.convert_worker.finished_result.connect(lambda res, err: self.on_convert_done(res, err, db_path))
        self.data_convert_btn.setEnabled(False)
        self.data_cancel_btn.setEnabled(True)
        self.data_progress.setValue(0)
        self.data_status.setStyleSheet('')
        self.data_status.setText(f'Converting {len(files)} file(s) into {db_path} ...')
        self.convert_worker.start()

    def on_convert_progress(self, i, n, name):
        self.data_progress.setValue(int(100 * i / n) if n else 0)
        if name:
            self.data_status.setText(f'Converting {name} ({i + 1}/{n}) ...')

    def on_convert_done(self, res, err, db_path):
        self.convert_worker = None
        self.data_convert_btn.setEnabled(True)
        self.update_run_state(self.running)
        if err:
            self.data_status.setStyleSheet('color: #d64545;')
            self.data_status.setText(f'Conversion failed: {err}')
            return
        self.data_progress.setValue(100)
        text = norlog_convert.summary(res, db_path)
        name = self._register_datasource(db_path) if self.convert_flat else None
        if name:
            text += f'; data source "{name}" of redvypr (XY plot: "Add line from database ...")'
        self.data_status.setText(text)

    def _register_datasource(self, db_path):
        """The converted database as data source of redvypr (once per file); returns its name."""
        return register_datasource(getattr(self.device, 'redvypr', None), db_path,
                                   description='norlog log files (norlog_convert)')

    def data_sd_op(self, op):
        entry = getattr(self, 'entry', None) or {}
        hwid = entry.get('hwid') or (entry.get('info') or {}).get('hwid')
        if self.widget.datafiles_tab.sd_op(hwid, op, parent=self):
            self.data_status.setStyleSheet('')
            self.data_status.setText(f'SD card {op} ...')
        elif hwid is None:
            self.data_status.setText('hardware ID of the device unknown (not read yet)')

    def on_sd_op_result(self, data):
        ok = data.get('ok')
        self.data_status.setStyleSheet('' if ok else 'color: red;')
        self.data_status.setText(f"SD card {data.get('op')} {'OK' if ok else 'ERROR'}: {data.get('message', '')}")
        if ok:
            self.data_listed = False

    def show_in_datafiles(self):
        w = self.widget
        w.tabs.setCurrentWidget(w.datafiles_tab)
        w.window().raise_()
        w.window().activateWindow()

    def data_browse(self):
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, 'Archive folder', self.data_folder.text())
        if folder:
            self.data_folder.setText(folder)
            self.cfg.archive_folder = folder

    def data_open_folder(self):
        folder = self._device_archive_dir()
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(pathlib.Path(folder).resolve())))

    def data_sync(self):
        self.cfg.archive_folder = self.data_folder.text().strip() or 'norlog_archive'
        args = {'target': self.key, 'folder': self.cfg.archive_folder,
                'newest_first': self.data_order.currentIndex() == 1}
        if self.data_listed:
            stems = [s for s in self.data_stems() if self.data_rows[s].get('sel')]
            if not stems:
                self.data_status.setStyleSheet('color: #c08000;')
                self.data_status.setText('no file selected')
                return
            args['stems'] = stems
            # found different by a verified list: the same size does not show it to the download
            args['reload'] = [n for s in stems for n, f in self.data_rows[s]['files'].items()
                              if f['state'] == 'mismatch']
            for s in self.data_rows:
                self.data_rows[s]['run'] = 'waiting' if s in stems else None
            self.data_show_rows()
        self.data_queue = args.get('stems')
        self.data_current = None
        self.data_busy = True
        self.update_run_state(self.running)
        self.data_progress.setValue(0)
        self.data_status.setStyleSheet('')
        self.data_status.setText('Comparing with the archive ...')
        self.device.thread_command('data_sync', args)

    def data_track_progress(self, data):
        """Rows during the download: finished files 'loaded', the current one with its percentage."""
        stem = norlog_archive.file_stem(data.get('file', ''))
        done = data.get('done', 0)
        if stem not in self.data_rows:
            return
        if self.data_current is None or self.data_current[0] != stem:
            if self.data_current is not None:
                self._data_set_run(self.data_current[0], 'loaded')
            # the files before it in the order are loaded (or had nothing to load); its bytes start after theirs
            start = 0
            for s in (self.data_queue or []):
                if s == stem:
                    break
                start += self._data_to_load(self.data_rows[s]['files'])
                if self.data_rows[s].get('run') == 'waiting':
                    self._data_set_run(s, 'loaded')
            self.data_current = (stem, start, self._data_to_load(self.data_rows[stem]['files']))
        _stem, start, size = self.data_current
        pct = max(0, min(99, int(100 * (done - start) / size))) if size else 0
        self._data_set_run(stem, f'loading {pct} %', active=True)

    def on_sync_message(self, packetid, data):
        if packetid == 'sync_list':
            self.on_data_list(data)
            return
        if packetid == 'sync_list_partial':
            self.on_data_list_partial(data)
            return
        if packetid == 'sync_progress' and data.get('catalog'):
            n = data.get('total') or 0
            self.data_progress.setRange(0, 100)
            self.data_progress.setValue(int(100 * data.get('done', 0) / n) if n else 0)
            self.data_status.setText(f"Reading the catalog of the card: {self._kb(data.get('done', 0))} of "
                                     f"{self._kb(n)} (only what is new) ...")
            return
        if packetid == 'sync_progress' and data.get('verify'):
            n = data.get('total') or 0
            self.data_progress.setRange(0, 100)
            self.data_progress.setValue(int(100 * data.get('done', 0) / n) if n else 0)
            self.data_status.setText(f"Comparing the archive by CRC: file {data.get('done', 0)} of {n} "
                                     f"({data.get('file', '')}) ...")
            return
        if packetid == 'sync_progress':
            total = data.get('total') or 0
            done = data.get('done', 0)
            rate = data.get('rate', 0)
            self.data_progress.setValue(int(100 * done / total) if total else 0)
            eta = (total - done) / 1024 / rate if rate > 0 else None
            n_files = len(self.data_queue) if self.data_queue else None
            pos = ''
            if n_files and data.get('file'):
                stem = norlog_archive.file_stem(data['file'])
                if stem in self.data_queue:
                    pos = f'file {self.data_queue.index(stem) + 1} of {n_files}, '
            self.data_status.setText(
                f"{pos}{data.get('file', '')}: {self._kb(done)} of {self._kb(total)}, {rate:.1f} KB/s"
                + (f", about {int(eta // 60)}:{int(eta % 60):02d} min left" if eta is not None else ''))
            self.data_track_progress(data)
            return
        self.data_busy = False
        self.update_run_state(self.running)
        if data.get('ok'):
            self.data_progress.setValue(100)
        self.data_dir = data.get('dir') or self.data_dir
        self.data_status.setStyleSheet('' if data.get('ok') else 'color: #d64545;')
        self.data_status.setText(data.get('message', ''))
        # Archive sizes from the result; rows of a download without list are added
        failed = set()
        for f in data.get('files') or []:
            stem = norlog_archive.file_stem(f['name'])
            if f.get('status') == 'failed':
                failed.add(stem)
            d = self.data_rows.setdefault(stem, {'files': {}})
            entry = d['files'].setdefault(f['name'], {'card': f['new'], 'local': 0, 'state': 'new'})
            entry['local'] = f['new']
            entry['card'] = max(entry['card'], f['new'])
            entry['state'] = 'unchanged' if entry['local'] >= entry['card'] else 'grown'
        for stem, d in self.data_rows.items():
            left = self._data_to_load(d['files'])
            # the row interrupted by a cancel or error says so; all others show their state again
            d['run'] = 'FAILED (CRC), try again' if stem in failed else \
                ('stopped' if left and (d.get('run') or '').startswith('loading') else None)
            if not left:
                d['sel'] = False
        self.data_current = None
        self.data_show_rows()

    def _build_files_tab(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        row = QtWidgets.QHBoxLayout()
        self.files_path = QtWidgets.QLineEdit('/')
        self.files_path.returnPressed.connect(self.files_list)
        up = QtWidgets.QPushButton('Up')
        up.clicked.connect(self.files_up)
        refresh = QtWidgets.QPushButton('List')
        refresh.clicked.connect(self.files_list)
        row.addWidget(QtWidgets.QLabel('Directory'))
        row.addWidget(self.files_path, 1)
        row.addWidget(up)
        row.addWidget(refresh)
        self.files_table = QtWidgets.QTableWidget(0, 2)
        self.files_table.setHorizontalHeaderLabels(['Name', 'Size'])
        self.files_table.horizontalHeader().setStretchLastSection(True)
        self.files_table.verticalHeader().setVisible(False)
        self.files_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.files_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.files_table.cellDoubleClicked.connect(self.files_open)
        btns = QtWidgets.QHBoxLayout()
        actions = [('Upload ...', self.files_upload), ('Download ...', self.files_download),
                   ('New folder ...', self.files_mkdir), ('Delete', self.files_delete),
                   ('CRC', self.files_crc)]
        self.files_run_widgets = [up, refresh]
        for label, fn in actions:
            b = QtWidgets.QPushButton(label)
            b.clicked.connect(fn)
            btns.addWidget(b)
            self.files_run_widgets.append(b)
        self.files_progress = QtWidgets.QProgressBar()
        self.files_progress.setRange(0, 100)
        self.files_progress.setVisible(False)
        self.files_status = QtWidgets.QLabel('SD card of this device; for Thread members over CoAP via the gateway.')
        self.files_status.setWordWrap(True)
        self.files_status.setStyleSheet('color: gray;')
        lay.addLayout(row)
        lay.addWidget(self.files_table, 1)
        lay.addLayout(btns)
        lay.addWidget(self.files_progress)
        lay.addWidget(self.files_status)
        self.files_entries = []
        return w

    def _files_cmd(self, op, **args):
        self.files_status.setText(f'{op} ...')
        self.device.thread_command('fs', {'target': self.key, 'op': op, **args})

    def _files_selected(self):
        rows = sorted({i.row() for i in self.files_table.selectedIndexes()})
        return [self.files_entries[r] for r in rows if r < len(self.files_entries)]

    def _files_join(self, name):
        base = self.files_path.text().rstrip('/')
        return f'{base}/{name}' if base else f'/{name}'

    def files_list(self):
        path = self.files_path.text().strip() or '/'
        self._files_cmd('ls', path=path)

    def files_up(self):
        path = self.files_path.text().rstrip('/')
        self.files_path.setText(path.rsplit('/', 1)[0] or '/')
        self.files_list()

    def files_open(self, row, _col):
        if row < len(self.files_entries) and self.files_entries[row].get('d'):
            self.files_path.setText(self._files_join(self.files_entries[row]['n']))
            self.files_list()

    def files_upload(self):
        local, _ = QtWidgets.QFileDialog.getOpenFileName(self, 'Upload file to the SD card')
        if local:
            self.files_progress.setValue(0)
            self.files_progress.setVisible(True)
            self._files_cmd('upload', local=local, path=self._files_join(pathlib.Path(local).name))

    def files_download(self):
        sel = [e for e in self._files_selected() if not e.get('d')]
        if not sel:
            return
        local, _ = QtWidgets.QFileDialog.getSaveFileName(self, 'Save file', sel[0]['n'])
        if local:
            self.files_progress.setValue(0)
            self.files_progress.setVisible(True)
            self._files_cmd('download', path=self._files_join(sel[0]['n']), local=local)

    def files_mkdir(self):
        name, ok = QtWidgets.QInputDialog.getText(self, 'New folder', 'Name')
        if ok and name.strip():
            self._files_cmd('mkdir', path=self._files_join(name.strip()))

    def files_delete(self):
        sel = self._files_selected()
        if not sel:
            return
        names = ', '.join(e['n'] for e in sel)
        if QtWidgets.QMessageBox.question(self, 'Delete', f'Delete {names} on the device?') == \
                QtWidgets.QMessageBox.StandardButton.Yes:
            for e in sel:
                self._files_cmd('rm', path=self._files_join(e['n']))

    def files_crc(self):
        for e in self._files_selected():
            if not e.get('d'):
                self._files_cmd('crc', path=self._files_join(e['n']))

    def show_files(self, path, entries):
        self.files_path.setText(path)
        self.files_entries = sorted(entries, key=lambda e: (not e.get('d'), e.get('n', '').lower()))
        self.files_table.setRowCount(len(self.files_entries))
        for row, e in enumerate(self.files_entries):
            self.files_table.setItem(row, 0, QtWidgets.QTableWidgetItem(e['n'] + ('/' if e.get('d') else '')))
            self.files_table.setItem(row, 1, QtWidgets.QTableWidgetItem('' if e.get('d') else str(e.get('s', ''))))
        self.files_table.resizeColumnsToContents()

    def on_fs_message(self, packetid, data):
        if packetid == 'fs_progress':
            total = max(int(data.get('total', 0)), 1)
            self.files_progress.setVisible(True)
            self.files_progress.setValue(int(data.get('done', 0)) * 100 // total)
            return
        self.files_progress.setVisible(False)
        op = data.get('op')
        if not data.get('ok'):
            self.files_status.setText(f'{op} failed: {data.get("message", "")}')
            return
        if op == 'ls':
            self.show_files(data.get('path', '/'), data.get('entries', []))
            self.files_status.setText(f'{len(data.get("entries", []))} entries')
        else:
            self.files_status.setText(data.get('message', 'OK'))
            if op in ('upload', 'mkdir', 'rm'):
                self.files_list()

    def on_flash_status(self, data):
        if 'progress' in data:
            self.fw_progress.setValue(int(data['progress']))
        self.fw_log.appendPlainText(f"[{data.get('state')}] {data.get('message', '')}")
