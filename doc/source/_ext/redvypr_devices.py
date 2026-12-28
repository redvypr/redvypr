"""
Sphinx directive "redvypr-devices": tables of the devices that come with redvypr.

The devices are searched as redvypr does it for "Add Device"; the descriptions are read
from the DeviceBaseConfig of the modules. Devices without DeviceBaseConfig (tests) are not listed.
"""
from docutils import nodes
from docutils.statemachine import StringList
from sphinx.util.docutils import SphinxDirective

def find_devices():
    """{group: [(name, description)]}"""
    import redvypr.devices
    from redvypr.device import RedvyprDeviceScan
    scan = RedvyprDeviceScan(scan=False)
    scan.scan_redvypr(redvypr.devices)
    groups = {}
    for device in scan.redvypr_devices_flat:
        if not hasattr(device['module'], 'DeviceBaseConfig'):
            continue
        config = device['module'].DeviceBaseConfig()
        path = device['name'].split('.')
        name = path[-1]
        display_name = getattr(device['module'], 'display_name', None)
        label = f'{display_name} (``{name}``)' if display_name else f'``{name}``'
        groups.setdefault(path[2], []).append((label, getattr(config, 'description', '')))
    return groups


class RedvyprDevices(SphinxDirective):
    def run(self):
        from redvypr.device import DEVICE_CATEGORIES
        order = list(DEVICE_CATEGORIES)
        groups = find_devices()
        lines = []
        for group in sorted(groups, key=lambda g: (order + [g]).index(g)):
            lines += [f'.. list-table:: {DEVICE_CATEGORIES.get(group, group)}', '   :header-rows: 1', '   :widths: 30 70', '',
                      '   * - Device', '     - Description']
            for name, description in sorted(groups[group], key=lambda d: d[0].lower()):
                lines += [f'   * - {name}', f'     - {description}']
            lines.append('')
        node = nodes.container()
        self.state.nested_parse(StringList(lines, source='redvypr-devices'), self.content_offset, node)
        return node.children


def setup(app):
    app.add_directive('redvypr-devices', RedvyprDevices)
    return {'version': '1', 'parallel_read_safe': True}
