"""
Old names of devices that have been renamed, so that saved configurations still load.

DEPRECATED: this table is only meant for the transition. It is planned to be removed in a
later release; configurations are written with the new names when they are saved again.
"""
import logging

logger = logging.getLogger('redvypr.devices.renamed_devices')

_fileio = 'redvypr.devices.fileio.'
_plot = 'redvypr.devices.plot.'

#: {old module name: new module name}
RENAMED_DEVICES = {
    _plot + 'XYPlotDevice': _plot + 'xy_plot',
    _plot + 'TablePlotDevice': _plot + 'table',
    _plot + 'PcolorPlotDevice': _plot + 'pcolor_plot',
    _plot + 'plot': _plot + 'dashboard',
    _plot + 'rawdatadisp': _plot + 'rawdata_display',
    _fileio + 'csvwriter.csvwriter': _fileio + 'csv_writer.csv_writer',
    _fileio + 'xlsxwriter.xlsxwriter': _fileio + 'xlsx_writer.xlsx_writer',
    _fileio + 'netcdfwriter.netcdfwriter': _fileio + 'netcdf_writer.netcdf_writer',
    _fileio + 'rawdatawriter.rawdatawriter': _fileio + 'rawdata.rawdata_writer',
    _fileio + 'rawdatawriter.rawdatareplay': _fileio + 'rawdata.rawdata_replay',
    _fileio + 'fileread': _fileio + 'file_reader',
    'redvypr.devices.processing.nmeaparser': 'redvypr.devices.processing.nmea_parser',
}


def resolve_device_name(name):
    """
    The new module name if name is an old one, else name unchanged.

    name can be the complete old module name or its end ('XYPlotDevice', 'plot.plot').
    """
    if not name:
        return name
    for old, new in RENAMED_DEVICES.items():
        if name == old or old.endswith('.' + name):
            logger.warning('The device "%s" is now called "%s". The old name is deprecated, '
                           'save the configuration again to update it.', name, new)
            return new
    return name
