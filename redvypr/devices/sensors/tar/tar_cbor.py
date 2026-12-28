"""
Decoding of the CBOR sampling packets of the TAR firmware (TARC lines).

Line format (see cbor.h of the firmware):
    [$MAC1:$MAC2:...]$MAC,TARC,<base64 CBOR>,<CRC16 hex>\n
The leading macs are the devices the packet passed on its way to the host (added by the chain).
The CRC is CRC-16/CCITT-FALSE over the raw CBOR bytes.

CBOR packet: Tag(50010) around a map with integer keys:
    0 packet_num, 1 uptime_ms, 4 mac, 100 ntc_ohm, 101 ntc_temp, 102 imu, 103 t_sample,
    104 hop, 105 sample_str
The arrays are typed arrays (Tag 85, float32 little endian).

tarc_to_text_lines() converts a TARC line back into the text packets (R, T, IM, dn) of the firmware,
so that the existing text processing (tar_process.py) can be used unchanged.
"""

import base64
import binascii
import logging
import re
import struct

from redvypr.devices.norlog import cbor_mini

logger = logging.getLogger('redvypr.device.tar_cbor')

TAG_TAR_PACKET = 50010
TAG_F32LE_ARRAY = 85

KEY_PACKET_NUM = 0
KEY_UPTIME_MS = 1
KEY_MAC = 4
KEY_NTC_OHM = 100
KEY_NTC_TEMP = 101
KEY_IMU = 102
KEY_T_SAMPLE = 103
KEY_HOP = 104
KEY_SAMPLE_STR = 105

_re_tarc = re.compile(
    r'^(?P<route>[!$0-9A-F:]*)\$(?P<mac>[0-9A-F]{16}),TARC,'
    r'(?P<b64>[A-Za-z0-9+/]+={0,2}),(?P<crc>[0-9A-Fa-f]{4})$')

NPRINT = 32  # The text packets of the firmware contain 32 values each


def is_tarc_line(data):
    """Quick check if data (bytes or str) contains a TARC packet"""
    if isinstance(data, str):
        return ',TARC,' in data
    return b',TARC,' in data


def _f32_array(value):
    """Typed array (tag 85) -> list of floats"""
    if isinstance(value, cbor_mini.CBORTag):
        if value.tag != TAG_F32LE_ARRAY:
            raise ValueError('Unexpected tag {} for a float array'.format(value.tag))
        value = value.value
    if not isinstance(value, (bytes, bytearray)) or len(value) % 4 != 0:
        raise ValueError('Invalid float array')
    return list(struct.unpack('<{}f'.format(len(value) // 4), bytes(value)))


def decode_tarc_line(line):
    """
    Decodes a TARC line

    Returns a dictionary with the keys route (the leading macs of the chain as in the line),
    mac, packet_num, uptime_ms, ntc_ohm, ntc_temp, imu, t_sample, hop, sample_str
    (imu, hop and sample_str are None if they are not in the packet)
    Raises ValueError if the line is invalid (also if the CRC does not fit)
    """
    if isinstance(line, (bytes, bytearray)):
        line = bytes(line).decode('ascii', errors='replace')
    line = line.strip()
    m = _re_tarc.match(line)
    if m is None:
        raise ValueError('Not a valid TARC line')

    try:
        raw = base64.b64decode(m.group('b64'), validate=True)
    except binascii.Error as e:
        raise ValueError('Invalid base64: {}'.format(e))

    crc = binascii.crc_hqx(raw, 0xFFFF)
    if crc != int(m.group('crc'), 16):
        raise ValueError('CRC error ({:04X} != {})'.format(crc, m.group('crc')))

    try:
        obj = cbor_mini.loads(raw)
    except Exception as e:
        raise ValueError('Invalid CBOR: {}'.format(e))

    if not (isinstance(obj, cbor_mini.CBORTag) and obj.tag == TAG_TAR_PACKET and isinstance(obj.value, dict)):
        raise ValueError('Not a TAR packet')

    p = obj.value
    try:
        mac = '{:016X}'.format(p[KEY_MAC])
        if mac != m.group('mac'):
            raise ValueError('mac in the packet ({}) does not fit the line ({})'.format(mac, m.group('mac')))
        data = {'route': m.group('route'),
                'mac': mac,
                'packet_num': int(p[KEY_PACKET_NUM]),
                'uptime_ms': int(p[KEY_UPTIME_MS]),
                'ntc_ohm': _f32_array(p[KEY_NTC_OHM]),
                'ntc_temp': _f32_array(p[KEY_NTC_TEMP]),
                'imu': _f32_array(p[KEY_IMU]) if KEY_IMU in p else None,
                't_sample': float(p[KEY_T_SAMPLE]),
                'hop': int(p[KEY_HOP]) if KEY_HOP in p else None,
                'sample_str': p[KEY_SAMPLE_STR] if KEY_SAMPLE_STR in p else None}
    except KeyError as e:
        raise ValueError('Missing key {} in the packet'.format(e))

    if data['imu'] is not None and len(data['imu']) != 10:
        raise ValueError('Invalid length of the imu data')
    if len(data['ntc_ohm']) != len(data['ntc_temp']):
        raise ValueError('Length of ntc_ohm and ntc_temp differ')
    return data


def tarc_to_text_lines(line):
    """
    Converts a TARC line to the text packets the firmware sends in text mode (R, T, IM, dn).
    The packets have the same format as in the firmware, the order is the same (dn is the last one).
    The time to send the packets (dt_sent of the dn packet) is not known when the CBOR packet is
    created, it is set to 0.

    Returns a list of bytes
    """
    d = decode_tarc_line(line)
    header = '{}${},TAR'.format(d['route'], d['mac'])
    if d['hop'] is not None and d['sample_str'] is not None:
        header += '({},{})'.format(d['hop'], d['sample_str'])
    header += ','

    secs = d['uptime_ms'] / 1000.0
    num = d['packet_num']
    nntc = len(d['ntc_ohm'])
    lines = []
    for letter, values in (('R', d['ntc_ohm']), ('T', d['ntc_temp'])):
        for istart in range(0, nntc, NPRINT):
            iend = min(istart + NPRINT, nntc) - 1
            vals = ','.join('{:.3f}'.format(v) for v in values[istart:iend + 1])
            lines.append('{}{}B4,{}{}-{},{:.3f},{},{}\n'.format(header, nntc, letter, istart, iend, secs, num, vals))

    imu = d['imu']
    if imu is not None:
        lines.append(('{}IM,{:.3f},{},a,{:.3f},{:.3f},{:.3f},g,{:.2f},{:.2f},{:.2f},'
                      'm,{:.2f},{:.2f},{:.2f},T,{:.2f}\n').format(header, secs, num, *imu))

    lines.append('{}dn,{:.3f},{},{:f},{:f}\n'.format(header, secs, num, d['t_sample'], 0.0))
    return [l.encode('ascii') for l in lines]
