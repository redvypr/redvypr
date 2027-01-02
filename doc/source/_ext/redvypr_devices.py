"""
Sphinx directives for the devices that come with redvypr.

redvypr-devices
    tables of all devices, each one links to its page devices/<name of the module>.rst
redvypr-device:: <name of the module>
    what the device does; with the option :docstring: the text of the module instead of the short description
redvypr-device-settings:: <name of the module>
    tables of the settings with their defaults

The devices are searched as redvypr does it for "Add Device", everything is read from the code: DeviceBaseConfig,
DeviceCustomConfig. Devices without DeviceBaseConfig (tests) are not listed.

A device without a page gets one when the documentation is built (PAGE). The page is an ordinary file: commit it and
write own text into it, it is never overwritten.
"""
import datetime
import functools
import inspect
import os
import pathlib
import re
import types
import typing

import pydantic
from docutils import nodes
from docutils.parsers.rst import directives
from docutils.statemachine import StringList
from sphinx.util import logging
from sphinx.util.docutils import SphinxDirective

PAGE = """{title}
{line}

.. redvypr-device:: {name}

.. Own text about the device goes here.

Settings
--------

.. redvypr-device-settings:: {name}
"""
TYPES = {int: 'integer', float: 'number', str: 'text', bool: 'yes/no', bytes: 'bytes', list: 'list', dict: 'dictionary',
         datetime.datetime: 'time', 'RedvyprAddress': 'address', 'Color': 'color', 'Path': 'path'}
DEPTH = 2           # tables of settings within settings
LONG = 70           # characters of a default


class Device(typing.NamedTuple):
    name: str               # of the module, and of the page
    title: str
    label: str              # title and name of the module as text of the documentation
    group: str
    path: str
    module: types.ModuleType
    config: pydantic.BaseModel      # DeviceBaseConfig
    settings: typing.Any            # class DeviceCustomConfig or None


@functools.lru_cache(maxsize=None)
def find_devices():
    """{name of the module: Device}, sorted by title"""
    import redvypr.devices
    from redvypr.device import RedvyprDeviceScan
    scan = RedvyprDeviceScan(scan=False)
    scan.scan_redvypr(redvypr.devices)
    devices = {}
    for device in scan.redvypr_devices_flat:
        module = device['module']
        if not hasattr(module, 'DeviceBaseConfig'):
            continue
        path = device['name'].split('.')
        name = path[-1]
        if name in devices:
            raise ValueError(f'Two devices with the name {name}: {devices[name].path}, {device["name"]}')
        title = getattr(module, 'display_name', None)
        label = f':doc:`{title or name} </devices/{name}>`' + (f' (``{name}``)' if title else '')
        devices[name] = Device(name, title or name, label, path[2], device['name'], module, module.DeviceBaseConfig(),
                               getattr(module, 'DeviceCustomConfig', None))
    return dict(sorted(devices.items(), key=lambda d: d[1].title.lower()))


def write_missing_pages(app):
    folder = os.path.join(app.srcdir, 'devices')
    os.makedirs(folder, exist_ok=True)
    for device in find_devices().values():
        filename = os.path.join(folder, f'{device.name}.rst')
        if not os.path.exists(filename):
            with open(filename, 'w', encoding='utf-8', newline='\n') as f:
                f.write(PAGE.format(title=device.title, line='=' * len(device.title), name=device.name))
            logging.getLogger(__name__).info('New page devices/%s.rst', device.name)


# --- settings ---
def plain(text):
    """A text of the code as text of the documentation."""
    return re.sub(r'([\\*`|_])', r'\\\1', ' '.join(str(text).split()))


def is_model(a):
    return inspect.isclass(a) and issubclass(a, pydantic.BaseModel) and a.__name__ not in TYPES


def models_of(annotation):
    """The groups of settings in a type, e.g. configLine in List[configLine]"""
    if is_model(annotation):
        return [annotation]
    return [m for a in typing.get_args(annotation) for m in models_of(a)]


def type_text(a):
    origin, args = typing.get_origin(a), typing.get_args(a)
    if origin is typing.Annotated:
        return type_text(args[0])
    if origin is typing.Literal:
        return 'one of ' + ', '.join(f'``{x!r}``' for x in args)
    if origin in (typing.Union, types.UnionType):
        return ' or '.join(dict.fromkeys(type_text(x) for x in args if x is not type(None)))
    if origin is list:
        return f'list of {type_text(args[0])}' if args else 'list'
    if origin is dict:
        return f'dictionary of {type_text(args[1])}' if args else 'dictionary'
    name = getattr(a, '__name__', str(a))
    if isinstance(a, typing.TypeVar) or a is typing.Any:
        return 'any'
    return TYPES.get(a) or TYPES.get(name) or plain(name)


def default_text(field):
    if field.is_required():
        return 'required'
    value = field.get_default(call_default_factory=True)
    if field.default_factory is not None and not isinstance(value, pydantic.BaseModel) and \
            value != field.get_default(call_default_factory=True):
        return 'created'                # an uuid, the time
    if value is None or value == '':
        return ''
    if isinstance(value, pydantic.BaseModel) and is_model(type(value)):
        return 'see below'
    if isinstance(value, pathlib.PurePath):
        value = value.as_posix()
    elif type(value).__name__ in TYPES:
        value = str(value)
    text = repr(value)
    return f'``{text if len(text) <= LONG else text[:LONG] + " ..."}``'


def settings_lines(device, model, title, depth=0, seen=None):
    """The table of a class with settings, and the ones of the settings in it."""
    seen = {model} if seen is None else seen
    lines = [f'.. list-table:: {title}', '   :header-rows: 1', '   :widths: 24 20 20 36', '',
             '   * - Setting', '     - Type', '     - Default', '     - Description']
    below = []
    for name, field in model.model_fields.items():
        if typing.get_origin(field.annotation) is typing.Literal and len(typing.get_args(field.annotation)) == 1:
            continue                    # the kind of the class, nothing to set
        lines += [f'   * - ``{name}``', f'     - {type_text(field.annotation)}', f'     - {default_text(field)}',
                  f'     - {plain(field.description or "")}']
        for m in models_of(field.annotation):
            if m in seen:
                continue
            seen.add(m)
            other = next((d for d in find_devices().values() if d.name != device.name and d.settings and
                          issubclass(d.settings, m)), None)
            if other:
                below += [f'``{name}``, {plain(m.__name__)}: the settings of {other.label}.', '']
            elif depth < DEPTH:
                below += settings_lines(device, m, f'``{name}``: {plain(m.__name__)}', depth + 1, seen)
    if lines[-1].endswith('- Description'):
        return ['The device has no settings.', ''] if not depth else []
    return lines + [''] + below


# --- directives ---
class Lines(SphinxDirective):
    def parse(self, lines):
        node = nodes.container()
        self.state.nested_parse(StringList(lines, source=self.name), self.content_offset, node)
        return node.children

    def device(self):
        device = find_devices().get(self.arguments[0])
        if device is None:
            raise self.error(f'No device {self.arguments[0]}, there are: {", ".join(find_devices())}')
        self.env.note_dependency(device.module.__file__)
        return device


class RedvyprDevices(Lines):
    def run(self):
        from redvypr.device import DEVICE_CATEGORIES
        order = list(DEVICE_CATEGORIES)
        devices = find_devices().values()
        lines = []
        for group in sorted({d.group for d in devices}, key=lambda g: ((order + [g]).index(g), g)):
            lines += [f'.. list-table:: {DEVICE_CATEGORIES.get(group, group)}', '   :header-rows: 1', '   :widths: 30 70', '',
                      '   * - Device', '     - Description']
            for device in devices:
                if device.group == group:
                    lines += [f'   * - {device.label}', f'     - {plain(getattr(device.config, "description", ""))}']
            lines.append('')
        lines += ['.. toctree::', '   :hidden:', ''] + [f'   /devices/{device.name}' for device in devices]
        return self.parse(lines)


class RedvyprDevice(Lines):
    required_arguments = 1
    option_spec = {'docstring': directives.flag}

    def run(self):
        from redvypr.device import DEVICE_CATEGORIES
        device = self.device()
        if 'docstring' in self.options:
            lines = (inspect.getdoc(device.module) or '').splitlines()
        else:
            lines = [plain(getattr(device.config, 'description', '')).rstrip('.') + '.']
        receives, sends = getattr(device.config, 'subscribes', False), getattr(device.config, 'publishes', False)
        data = ' and '.join(t for t, yes in (('receives the data it has subscribed', receives), ('sends data', sends)) if yes)
        lines += ['', f'The device {data}.' if data else 'The device neither receives nor sends data.',
                  f'It is in the group *{DEVICE_CATEGORIES.get(device.group, device.group)}* of *Add Device*, its module is '
                  f'``{device.module.__name__}``.']
        return self.parse(lines)


class RedvyprDeviceSettings(Lines):
    required_arguments = 1

    def run(self):
        device = self.device()
        if device.settings is None:
            return self.parse(['The device has no settings.'])
        return self.parse(['They are changed with *Configure*, or in the configuration file below ``custom_config``.', ''] +
                          settings_lines(device, device.settings, 'Settings of the device'))


def setup(app):
    app.add_directive('redvypr-devices', RedvyprDevices)
    app.add_directive('redvypr-device', RedvyprDevice)
    app.add_directive('redvypr-device-settings', RedvyprDeviceSettings)
    app.connect('builder-inited', write_missing_pages)
    return {'version': '2', 'parallel_read_safe': True}
