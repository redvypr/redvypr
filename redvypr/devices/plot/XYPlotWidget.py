import datetime
import queue
import threading
from sys import exc_info

from PyQt6 import QtWidgets, QtCore, QtGui
import time
import numpy as np
import logging
import sys
import yaml
import copy
import pydantic
#from pydantic.color import Color as pydColor
from pydantic_extra_types import Color as pydColor
import typing
from collections.abc import Iterable
import pyqtgraph
import redvypr.redvypr_datadict
import redvypr.gui
import redvypr.files as files
import redvypr.metadata
from redvypr.widgets.pydantic_config_widget import pydanticConfigWidget
from redvypr.widgets.redvypr_address_widget import RedvyprAddressWidget
from redvypr.redvypr_address import RedvyprAddress
from redvypr.devices.plot.subscriptions import PlotSubscriptions
from redvypr.datasource import DatasourceRegistry
from redvypr.widgets.datasource_widgets import DatastreamSelectDialog

_logo_file = files.logo_file
_icon_file = files.icon_file
pyqtgraph.setConfigOption('background', 'w')
pyqtgraph.setConfigOption('foreground', 'k')

logging.basicConfig(stream=sys.stderr)
logger = logging.getLogger('redvypr.device.XYPlotWidget(base)')
logger.setLevel(logging.DEBUG)
#logger.setLevel(logging.INFO)

# Colors of new lines (yellow was hardly visible on the light background)
colors = ['red','blue','green','orange','purple','gray','cyan','magenta']

class LineDataConversionError(TypeError):
    """
    A packet has the data of the line, but it cannot be plotted. cause: short text without the
    values, the same for all packets with this problem.
    """
    def __init__(self, message, cause=None):
        super().__init__(message)
        self.cause = cause or message


class LineStatistics:
    """Counts what happened to the packets of a line."""
    def __init__(self):
        self.reset()

    def reset(self):
        self.added = 0          # packets plotted
        self.skipped = 0        # the filter of the line matches, but the packet does not have the data
        self.errors = {}        # cause: number of packets
        self.last_error = ''    # the last error with the values
        self.t_last_error = None

    @property
    def num_errors(self):
        return sum(self.errors.values())

    def add_error(self, cause, message):
        """Returns True if it is the first error with this cause."""
        self.errors[cause] = self.errors.get(cause, 0) + 1
        self.last_error = message
        self.t_last_error = time.time()
        return self.errors[cause] == 1


def _conversion_cause(name, address, values):
    """Text for the first value that is not a number, None if all are numbers."""
    for value in values:
        try:
            float(value)
        except (TypeError, ValueError):
            return f"{name} ({address}) is {'None' if value is None else 'not a number: ' + type(value).__name__}"
    return None


class _DbLoader(QtCore.QObject):
    """
    Loads the data of the database lines in a thread. Only the latest request of a line
    is done (zooming quickly asks again and again). loaded(key, result) in the GUI thread.
    """
    loaded = QtCore.pyqtSignal(object, object)

    def __init__(self):
        super().__init__()
        self._pending = {}
        self._cond = threading.Condition()
        self._thread = None
        self._stop = False

    def request(self, key, func):
        with self._cond:
            self._pending[key] = func
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, daemon=True, name='XYPlot database')
                self._thread.start()
            self._cond.notify()

    def stop(self):
        with self._cond:
            self._stop = True
            self._cond.notify()

    def _run(self):
        while True:
            with self._cond:
                while not self._pending and not self._stop:
                    self._cond.wait()
                if self._stop:
                    return
                key = next(iter(self._pending))
                func = self._pending.pop(key)
            try:
                result = func()
            except Exception as e:
                logger.debug('Could not load from the database', exc_info=True)
                result = {'error': f'{type(e).__name__}: {e}'}
            self.loaded.emit(key, result)


class Databufferline(pydantic.BaseModel):
    model_config = {'extra': 'allow'}
    skip_bufferdata_when_serialized: bool = pydantic.Field(default=True, description='Do not save the buffer data when serialized')
    tdata: list = pydantic.Field(default=[])
    xdata: list = pydantic.Field(default=[])
    ydata: list = pydantic.Field(default=[])
    errordata: list = pydantic.Field(default=[])
    def clear(self):
        self.tdata = []
        self.xdata = []
        self.ydata = []
        self.errordata = []

    @pydantic.model_serializer
    def ser_model(self) -> typing.Dict[str, typing.Any]:
        if self.skip_bufferdata_when_serialized:
            return {'tdata': [],'xdata': [],'ydata': [],'errordata': [], 'skip_bufferdata_when_serialized':self.skip_bufferdata_when_serialized}
        else:
            return {'tdata': self.tdata, 'xdata': self.xdata, 'ydata': self.ydata, 'errordata': self.errordata,
                    'skip_bufferdata_when_serialized': self.skip_bufferdata_when_serialized}

class configLine(pydantic.BaseModel,extra='allow'):
    buffersize: int = pydantic.Field(default=20000,description='The size of the buffer holding the data of the line')
    numplot_max: int = pydantic.Field(default=2000, description='The number of data points to be plotted maximally')
    name: str = pydantic.Field(default='Line', description='The name of the line, this is shown in the legend, $y to use the redvypr address')
    unit_x: str = pydantic.Field(default='', description='The unit of the line')
    unit_y: str = pydantic.Field(default='', description='The unit of the line')
    label: str = pydantic.Field(default='', description='The of the line')
    label_format: str = pydantic.Field(default='{NAME} {Y_ADDR} [{UNIT}]', description='The name of the line, this is shown in the legend, $y to use the redvypr address')
    x_addr: RedvyprAddress = pydantic.Field(default=RedvyprAddress('t'), description='The realtimedata address of the x-axis')
    y_addr: RedvyprAddress = pydantic.Field(default=RedvyprAddress('data@d:somedevice'), description='The realtimedata address of the x-axis')
    error_addr: RedvyprAddress = pydantic.Field(default=RedvyprAddress(''), description='The realtimedata address for an optional error band around the line')
    error_mode: typing.Literal['off', 'standard', 'factor', 'constant'] = pydantic.Field(default='off', description='Error band: off, standard (from error_addr), factor (relative to y), constant')
    error_factor: float = pydantic.Field(default=1.1, description='Relative error for error_mode factor: error = |y| * (error_factor - 1), e.g. 1.1 = +-10 %')
    error_constant: float = pydantic.Field(default=.01, description='Error for error_mode constant')
    color: pydColor = pydantic.Field(default=pydColor('red'), description='The color of the line')
    linewidth: float = pydantic.Field(default=2.0, description='The linewidth')
    linestyle: typing.Literal['SolidLine','DashLine','DotLine','DashDotLine','DashDotDotLine'] = pydantic.Field(default='SolidLine', description='The linestyle, see also https://doc.qt.io/qt-6/qt.html#PenStyle-enum')
    databuffer: Databufferline = pydantic.Field(default=Databufferline(), description='The databuffer', json_schema_extra={"editable": False})
    databuffer_add_mode: typing.Literal['append', 'clear first'] = pydantic.Field(default='append', description='Behaviour off data handling with add_data()')
    plot_mode_x: typing.Literal['all', 'last_N_s', 'last_N_points'] = pydantic.Field(default='all', description='')
    last_N_s: float = pydantic.Field(default=60,
                                     description='Plots the last seconds, if plot_mode_x is set to last_N_s')
    last_N_points: int = pydantic.Field(default=1000,
                                        description='Plots the last points, if plot_mode_x is set to last_N_points')
    plot_every_Nth: int = pydantic.Field(default=1, description='Uses every Nth datapoint for plotting')
    source: typing.Literal['live', 'database', 'database+live'] = pydantic.Field(
        default='live', description='live: the packets of redvypr; database: the data of a data source (database) '
                                    'of redvypr, loaded for the time range shown (thinned out for long ranges, '
                                    'reloaded when zooming); database+live: both')
    datasource: str = pydantic.Field(default='', description='Name of the data source (database) of redvypr for the '
                                                             'sources database and database+live')

    _statistics: LineStatistics = pydantic.PrivateAttr(default_factory=LineStatistics)

    @property
    def statistics(self) -> LineStatistics:
        """Number of packets plotted, without the data and with errors, not saved."""
        return self._statistics

    def get_data(self, xlim=None, ylim=None):
        funcname = __name__ + '.get_data():'
        t = np.asarray(self.databuffer.tdata)  # The line to plot
        x = np.asarray(self.databuffer.xdata)  # The line to plot
        y = np.asarray(self.databuffer.ydata)  # The line to plot
        err = np.asarray(self.databuffer.errordata)  # The line to plot
        ind_x = np.ones(x.shape, dtype=bool)
        ind_y = np.ones(y.shape, dtype=bool)
        if xlim is not None:
            ind_x = (x > xlim[0]) & (x < xlim[1])

        if ylim is not None:
            ind_y = (y > ylim[0]) & (y < ylim[1])

        ind = ind_x & ind_y
        tdata_tmp = t[ind]
        xdata_tmp = x[ind]
        ydata_tmp = y[ind]
        err_tmp = err[ind]
        return {'x': xdata_tmp, 'y': ydata_tmp, 't': tdata_tmp, 'err': err_tmp}

    def add_data(self, data):
        """
        Adds the data of a packet to the buffer and counts it in statistics.

        Returns True if data was added, False if the packet does not have the data of the line. This
        is no error: e.g. a device sends its values in several packets with the same packetid.

        Raises LineDataConversionError if the data is there, but cannot be plotted.
        """
        if not (self.x_addr.matches(data) and self.y_addr.matches(data)):
            if self.x_addr.matches_packetfilter(data) and self.y_addr.matches_packetfilter(data):
                self._statistics.skipped += 1
            return False
        try:
            self._add_data(data)
        except Exception as e:
            cause = getattr(e, 'cause', None) or type(e).__name__
            # The first error of each cause is reported by the plot
            e.first = self._statistics.add_error(cause, str(e) or cause)
            raise
        self._statistics.added += 1
        return True

    def _add_data(self, data):
        if self.databuffer_add_mode == "clear first":
            self.databuffer.clear()

        rdata = redvypr.data_packets.RedvyprDatadict(data)
        # data can be a single float or a list, if its a list add it item by item
        #newt = data['t']  # Add also the time of the packet
        newt = data['_redvypr']['t']  # Add also the time of the packet
        newx = self.x_addr(rdata)
        newy = self.y_addr(rdata)

        if (type(newx) is not list):
            newx = [newx]
        if (type(newy) is not list):
            newy = [newy]

        # An empty address has no datakey (len() is not defined for RedvyprAddress)
        if self.error_mode == 'standard' and getattr(self.error_addr, 'datakey', None):
            # Error from its own address (same packet access as x and y)
            newerror = self.error_addr(rdata)
            if (type(newerror) is not list):
                newerror = [newerror]
        elif self.error_mode == 'factor':
            # Relative error: error_factor 1.1 -> +-10 % of |y|
            try:
                newerror = [abs(float(v)) * (self.error_factor - 1.0) for v in newy]
            except (TypeError, ValueError) as e:
                raise LineDataConversionError(f'y={self.y_addr}: {newy!r} not numeric ({e})',
                                              _conversion_cause('y', self.y_addr, newy)) from None
        elif self.error_mode == 'constant':
            newerror = [self.error_constant] * len(newx)
        else:
            # 'off', or 'standard' without an error address
            newerror = [0] * len(newx)

        if (len(newx) != len(newy)) or (len(newx) != len(newerror)):
            raise LineDataConversionError(
                f'lengths of x, y and error data different (x:{len(newx)}, y:{len(newy)}, err:{len(newerror)})',
                'x, y and error data have different lengths')

        # Convert everything first and append afterwards: if a value cannot be
        # converted (e.g. y is None or text), nothing is appended. Otherwise x
        # would already be in the buffer and x/y get different lengths for good.
        newvalues = []
        try:
            for inew in range(len(newx)):
                tval = float(newt[inew]) if isinstance(newt, Iterable) else float(newt)
                newvalues.append((tval, float(newx[inew]), float(newy[inew]), float(newerror[inew])))
        except (TypeError, ValueError) as e:
            cause = (_conversion_cause('x', self.x_addr, newx) or _conversion_cause('y', self.y_addr, newy)
                     or _conversion_cause('error', self.error_addr, newerror) or 'time of the packet is not a number')
            raise LineDataConversionError(
                f'x={self.x_addr}: {newx!r}, y={self.y_addr}: {newy!r} not numeric ({e})', cause) from None

        for tval, xval, yval, errval in newvalues:
            self.databuffer.tdata.append(tval)
            self.databuffer.xdata.append(xval)
            self.databuffer.ydata.append(yval)
            self.databuffer.errordata.append(errval)

        # Trim the buffer in steps: up to 10 % (min. 100 values) above buffersize are
        # allowed, then it is cut back to buffersize at once. pop(0) for every new
        # value moved the whole list each time (slow for 20000 values).
        nmax = self.buffersize + max(100, self.buffersize // 10)
        if len(self.databuffer.tdata) > nmax:
            ncut = len(self.databuffer.tdata) - self.buffersize
            del self.databuffer.tdata[:ncut]
            del self.databuffer.xdata[:ncut]
            del self.databuffer.ydata[:ncut]
            del self.databuffer.errordata[:ncut]

class ConfigXYplot(pydantic.BaseModel):
    location: list  = pydantic.Field(default=[])
    type: typing.Literal['XY-Plot'] = pydantic.Field(default='XY-Plot')
    dt_update: float = pydantic.Field(default=0.25,description='Update time of the plot [s]')
    dt_update_metadata: float = pydantic.Field(default=5.0, description='Update time of the metadata [s]')
    interactive: typing.Literal['standard', 'rectangle','xlim','ylim','xlim_keep','ylim_keep'] = pydantic.Field(default='standard',description='Interactive modes')
    data_dialog: typing.Literal['off', 'table'] = pydantic.Field(default='table', description='Option if a data dialog is shown when finished with the interactive mode')
    backgroundcolor: pydColor = pydantic.Field(default=pydColor('lightgray'),description='Backgroundcolor')
    bordercolor: pydColor = pydantic.Field(default=pydColor('lightgray'), description='Bordercolor')
    show_legend: bool = pydantic.Field(default=True, description='Show legend (True) or hide (False)')
    show_units: bool = pydantic.Field(default=True, description='Add the unit of the y-data to the legend, queried from the datakey')
    datetick_x: bool = pydantic.Field(default=True, description='x-axis is a date axis')
    datetick_y: bool = pydantic.Field(default=True, description='y-axis is a date axis')
    title: str = pydantic.Field(default='', description='')
    name: str = pydantic.Field(default='', description='The name of the plotWidget')
    xlabel: str = pydantic.Field(default='', description='')
    ylabel: str = pydantic.Field(default='', description='')
    lines: typing.Optional[typing.List[configLine]] = pydantic.Field(default_factory=list)
    plot_mode_x: typing.Literal['all', 'last_N_s', 'last_N_points'] = pydantic.Field(default='all', description='x-axis: autoscale, the last N seconds or the last N points')
    last_N_s: float = pydantic.Field(default=10,
                                     description='Plots the last seconds, if plot_mode_x is set to last_N_s')
    last_N_points: int = pydantic.Field(default=1000,
                                        description='Plots the last points, if plot_mode_x is set to last_N_points')
    y_autoscale: bool = pydantic.Field(default=True, description='Scale the y-axis automatically')
    y_min: float = pydantic.Field(default=0.0, description='Lower end of the y-axis, if not automatic')
    y_max: float = pydantic.Field(default=1.0, description='Upper end of the y-axis, if not automatic')
    automatic_subscription: bool = pydantic.Field(default=True,
                                                  description='subscribes automatically the adresses of the lines at the host device')


class XYDataViewer(QtWidgets.QWidget):
    def __init__(self, data, device = None, xyplotwidget=None):
        """
        Widget is used to select data in plot and display it

        """
        funcname = __name__ + '.init():'
        super().__init__()
        self.layout = QtWidgets.QGridLayout(self)
        self.tabs = QtWidgets.QTabWidget()
        self.xyplotwidget = xyplotwidget

        self.data = data
        self.device = device
        self.setWindowTitle('redvypr data selection')
        for i,d in enumerate(self.data['lines']):
            table = XYDataTable(d)
            tabname = 'Line {}'.format(i)
            #tabname = d['name']
            self.tabs.addTab(table,tabname)

        self.extras_widget = QtWidgets.QWidget()
        self.extras_widget_layout = QtWidgets.QFormLayout(self.extras_widget)
        self._comment_widget = QtWidgets.QLineEdit()
        self.extras_widget_layout.addRow('Comment',self._comment_widget)

        self.tabs.addTab(self.extras_widget, 'Extra')


        self.apply_button = QtWidgets.QPushButton('Send')
        self.cancel_button = QtWidgets.QPushButton('Cancel')
        self.apply_button.clicked.connect(self.send_clicked)
        self.cancel_button.clicked.connect(self.close)

        self.layout.addWidget(self.tabs, 0, 0,1,-1)
        self.layout.addWidget(self.apply_button, 1, 0)
        self.layout.addWidget(self.cancel_button, 1, 1)

    def send_clicked(self):
        logger.debug('Send clicked ...')
        comment_str = self._comment_widget.text()
        self.data['comment'] = comment_str
        if self.xyplotwidget is not None:
            logger.debug('Data:{}'.format(self.data))

            self.xyplotwidget.publish_data(self.data)


class XYDataTable(QtWidgets.QTableWidget):
    def __init__(self, data):
        """

        """
        funcname = __name__ + '.init():'
        super().__init__()
        self.data = data
        self.setColumnCount(3)
        t = self.data['t']
        x = self.data['x']
        y = self.data['y']
        rowoff = 2
        self.setRowCount(len(x) + rowoff)
        self.col_t = 0
        self.col_x = 1
        self.col_y = 2
        try:
            xaddrstr = self.data['x_addr'].get_str()
        except:
            xaddrstr = str(self.data['x_addr'])
        try:
            yaddrstr = self.data['y_addr'].get_str()
        except:
            yaddrstr = str(self.data['y_addr'])
        item = QtWidgets.QTableWidgetItem('Time')
        self.setItem(0, self.col_t, item)
        item = QtWidgets.QTableWidgetItem(xaddrstr)
        self.setItem(0, self.col_x, item)
        item = QtWidgets.QTableWidgetItem(yaddrstr)
        self.setItem(0, self.col_y, item)
        item = QtWidgets.QTableWidgetItem(str(self.data['unit_x']))
        self.setItem(1, self.col_x, item)
        item = QtWidgets.QTableWidgetItem(str(self.data['unit_y']))
        self.setItem(1, self.col_y, item)

        for irow, t_data in enumerate(t):
            t_str = datetime.datetime.fromtimestamp(t_data, tz=datetime.timezone.utc).strftime('%Y-%m-%d %H:%M:%S.%f')
            item = QtWidgets.QTableWidgetItem(t_str)
            item.setFlags(item.flags() & ~QtCore.Qt.ItemFlag.ItemIsEditable)
            self.setItem(irow + rowoff, self.col_t, item)

        for irow,x_data in enumerate(x):
            x_str = str(x_data)
            item = QtWidgets.QTableWidgetItem(x_str)
            item.setFlags(item.flags() & ~QtCore.Qt.ItemFlag.ItemIsEditable)
            self.setItem(irow+rowoff,self.col_x,item)

        for irow, y_data in enumerate(y):
            y_str = str(y_data)
            item = QtWidgets.QTableWidgetItem(y_str)
            item.setFlags(item.flags() & ~QtCore.Qt.ItemFlag.ItemIsEditable)
            self.setItem(irow+rowoff, self.col_y, item)

        self.resizeColumnsToContents()

    def keyPressEvent(self, event):
        # Prüfen, ob Strg+C gedrückt wurde
        if event.key() == QtCore.Qt.Key.Key_C and (event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier):
            self.handle_copy_event()
        else:
            # Standardverhalten für andere Tasten
            super().keyPressEvent(event)

    def handle_copy_event(self):
        #
        selected_items = self.selectedItems()
        copied_text = ''
        if selected_items:
            if len(selected_items) == 1:
                QtWidgets.QApplication.clipboard().setText(selected_items[0].text())
            else:
                for row in range(self.rowCount()):
                    for column in range(self.columnCount()):
                        for item in selected_items:
                            if (item.row() == row) and (item.column() == column):
                                copied_text += item.text()

                        copied_text += '\t'
                    copied_text += '\n'
                QtWidgets.QApplication.clipboard().setText(copied_text)


# config_template_graph['description'] = description_graph
class XYLineStatisticsWidget(QtWidgets.QDialog):
    """Shows for each line of a plot how many packets were plotted and why others were not."""
    COLUMNS = ['Line', 'Plotted', 'Without data', 'Errors', 'Causes', 'Last error']

    def __init__(self, xyplotwidget):
        super().__init__()          # no parent: it would inherit the colors (style sheet) of the plot
        self.xyplotwidget = xyplotwidget
        self.setWindowTitle('Data statistics')
        self.resize(900, 250)
        self.table = QtWidgets.QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.horizontalHeaderItem(2).setToolTip(
            'Packets of the source that do not have the datakey of the line.\nNormal if a device sends its '
            'values in several packets; if nothing is plotted, check the datakey.')
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.reset_button = QtWidgets.QPushButton('Reset')
        self.reset_button.clicked.connect(self.reset)
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(self.table)
        layout.addWidget(self.reset_button)
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.update_table)

    def showEvent(self, event):
        self.timer.start()
        super().showEvent(event)

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def reset(self):
        for line in self.xyplotwidget.config.lines:
            line.statistics.reset()
        self.update_table()

    def update_table(self):
        lines = self.xyplotwidget.config.lines
        self.table.setRowCount(len(lines))
        for row, line in enumerate(lines):
            st = line.statistics
            causes = '\n'.join('{}: {}'.format(num, cause) for cause, num in st.errors.items())
            last = ''
            if st.t_last_error is not None:
                last = datetime.datetime.fromtimestamp(st.t_last_error).strftime('%Y-%m-%d %H:%M:%S') + ' ' + st.last_error
            name = line.label or line.name
            if line.source == 'database':
                name += ' (database, no packets)'
            for col, text in enumerate([name, st.added, st.skipped, st.num_errors, causes, last]):
                item = self.table.item(row, col)
                if item is None:
                    item = QtWidgets.QTableWidgetItem()
                    self.table.setItem(row, col, item)
                if item.text() != str(text):
                    item.setText(str(text))
                    item.setToolTip(str(text))
        self.table.resizeRowsToContents()
        for col in range(len(self.COLUMNS) - 1):
            self.table.resizeColumnToContents(col)


class XYPlotWidget(QtWidgets.QFrame):
    """ Widget is plotting realtimedata using the pyqtgraph functionality

    """
    closing = QtCore.pyqtSignal()  # Signal notifying that a subscription changed
    interactive_signal = QtCore.pyqtSignal(dict)  # Signal notifying that a subscription changed
    def __init__(self, config=None, redvypr_device=None, add_line=True, loglevel=logging.INFO):
        """

        """
        funcname = __name__ + '.init():'
        super(QtWidgets.QFrame, self).__init__()
        self.device = redvypr_device
        if self.device is not None:
            self.redvypr = self.device.redvypr
        else:
            self.redvypr = None
        self.logger = logging.getLogger('XYplot')
        self.logger.setLevel(loglevel)
        self.description = 'XY plot'
        self.tlastupdate_metadata = 0
        self._subscriptions = PlotSubscriptions(redvypr_device)
        self._interactive_mode = ''
        self.x_min = np.inf     # smallest/largest x value plotted so far
        self.x_max = -np.inf
        if (config == None):  # Create a config from the template
            self.config = ConfigXYplot()
        else:
            self.config = config

        # Lines from a database: loaded in a thread, reloaded after zooming/panning
        self._db_registry_local = None
        self._db_loader = _DbLoader()
        self._db_loader.loaded.connect(self._db_loaded)
        self._db_reload_timer = QtCore.QTimer(self)
        self._db_reload_timer.setSingleShot(True)
        self._db_reload_timer.setInterval(300)
        self._db_reload_timer.timeout.connect(self._db_reload_visible)

        if add_line == False:
            try:
                self.config.lines.pop(0)
            except:
                logger.debug(funcname, exc_info=True)

        # self.logger.debug('plot widget config {:s}'.format(str(self.config)))
        backcolor = str(self.config.backgroundcolor.as_rgb())
        bordercolor = str(self.config.bordercolor.as_rgb())
        # logger.debug(funcname + 'backcolor {:s}'.format(str(backcolor)))
        style = "background-color : {:s};border : 1px solid {:s};".format(backcolor, bordercolor)
        logger.debug(funcname + 'Style: {:s}'.format(str(style)))
        self.setStyleSheet(style)
        self.layout = QtWidgets.QVBoxLayout(self)
        self.create_widgets()
        self.apply_config()
        self.xAxisLimitsChanged()

    def set_interactive_mode(self, mode):
        modes = ['standard', 'rectangle', 'xlim', 'ylim', 'xlim_keep', 'ylim_keep']
        if mode in modes:
            self.config.interactive = mode
            self.apply_config()
        else:
            raise ValueError('Unknown mode {}, choose between {}'.format(mode,modes))

    def create_widgets(self):

        """
        Creates the configuration

        Returns:

        """
        funcname = __name__ + '.create_widgets()'
        config = self.config
        self.logger.debug(funcname)
        i = 0
        if True:
            self.logger.debug(funcname + ': Adding plot ')  # + str(config))
            try:
                title = config.title
            except:
                title = "Plot {:d}".format(i)

            try:
                name = config.name
            except:
                name = "Plot {:d}".format(i)

            # https://stackoverflow.com/questions/44402399/how-to-disable-the-default-context-menu-of-pyqtgraph
            plot = pyqtgraph.PlotWidget(title=title, name=name)
            plot.plotItem.vb.menu.clear()
            # General config
            configAction = plot.plotItem.vb.menu.addAction('General config')
            configAction.triggered.connect(self.pyqtgraphConfigAction)
            # Data selection
            dataSelectionMenu = plot.plotItem.vb.menu.addMenu('Data selection')
            dataSelectionAction = QtWidgets.QWidgetAction(self)
            # Create Dataselection-Widget to choose from the different options
            dataSelectionMenuWidget = QtWidgets.QWidget()
            dataSelectionMenuWidget_layout = QtWidgets.QVBoxLayout(dataSelectionMenuWidget)
            self._dataSelection_radio_standard = QtWidgets.QRadioButton('Standard')
            self._dataSelection_radio_rectangle = QtWidgets.QRadioButton('Rectangle')
            self._dataSelection_radio_xlim = QtWidgets.QRadioButton('X-Range')
            self._dataSelection_radio_ylim = QtWidgets.QRadioButton('Y-Range')
            if self.config.interactive == 'standard':
                self._dataSelection_radio_standard.setChecked(True)
            elif self.config.interactive == 'rectangle':
                self._dataSelection_radio_rectangle.setChecked(True)
            elif self.config.interactive == 'xlim':
                self._dataSelection_radio_xlim.setChecked(True)
            elif self.config.interactive == 'ylim':
                self._dataSelection_radio_ylim.setChecked(True)
            self._dataSelection_radio_standard.toggled.connect(self.pyqtgraphdataSelectionAction)
            self._dataSelection_radio_rectangle.toggled.connect(self.pyqtgraphdataSelectionAction)
            self._dataSelection_radio_xlim.toggled.connect(self.pyqtgraphdataSelectionAction)
            self._dataSelection_radio_ylim.toggled.connect(self.pyqtgraphdataSelectionAction)
            dataSelectionMenuWidget_layout.addWidget(self._dataSelection_radio_standard)
            dataSelectionMenuWidget_layout.addWidget(self._dataSelection_radio_rectangle)
            dataSelectionMenuWidget_layout.addWidget(self._dataSelection_radio_xlim)
            dataSelectionMenuWidget_layout.addWidget(self._dataSelection_radio_ylim)
            dataSelectionAction.setDefaultWidget(dataSelectionMenuWidget)
            dataSelectionMenu.addAction(dataSelectionAction)
            # X-Axis
            xMenu = plot.plotItem.vb.menu.addMenu('X-Axis')
            xAction = QtWidgets.QWidgetAction(self)
            # Create X-Menu
            xMenuWidget = QtWidgets.QWidget()
            xMenuWidget_layout = QtWidgets.QVBoxLayout(xMenuWidget)
            self._xaxis_radio_auto = QtWidgets.QRadioButton('Autoscale')
            self._xaxis_radio_lasts = QtWidgets.QRadioButton('Last N-Seconds')
            self._xaxis_radio_lastn = QtWidgets.QRadioButton('Last N-Points')

            if self.config.plot_mode_x == 'last_N_s':
                self._xaxis_radio_lasts.setChecked(True)
            elif self.config.plot_mode_x == 'last_N_points':
                self._xaxis_radio_lastn.setChecked(True)
            else:
                self._xaxis_radio_auto.setChecked(True)

            self._xaxis_spin_lasts = QtWidgets.QDoubleSpinBox()
            self._xaxis_spin_lasts.setMinimum(0)
            self._xaxis_spin_lasts.setMaximum(1e12)
            self._xaxis_spin_lasts.setValue(self.config.last_N_s)
            self._xaxis_spin_lastn = QtWidgets.QSpinBox()
            self._xaxis_spin_lastn.setMinimum(1)
            self._xaxis_spin_lastn.setMaximum(10000000)
            self._xaxis_spin_lastn.setValue(self.config.last_N_points)
            # Connect after setting the values (otherwise the handler runs during construction)
            for radio in (self._xaxis_radio_auto, self._xaxis_radio_lasts, self._xaxis_radio_lastn):
                radio.toggled.connect(self.xAxisLimitsChanged)
            self._xaxis_spin_lasts.valueChanged.connect(self.xAxisLimitsChanged)
            self._xaxis_spin_lastn.valueChanged.connect(self.xAxisLimitsChanged)
            xMenuWidget_layout.addWidget(self._xaxis_radio_auto)
            xMenuWidget_layout.addWidget(self._xaxis_radio_lasts)
            xMenuWidget_layout.addWidget(self._xaxis_spin_lasts)
            xMenuWidget_layout.addWidget(self._xaxis_radio_lastn)
            xMenuWidget_layout.addWidget(self._xaxis_spin_lastn)
            xAction.setDefaultWidget(xMenuWidget)
            xMenu.addAction(xAction)
            #xMenu.triggered.connect(self.pyqtgraphXMenuAction)
            # Y-Axis
            yMenu = plot.plotItem.vb.menu.addMenu('Y-Axis')
            yAction = QtWidgets.QWidgetAction(self)
            yMenuWidget = QtWidgets.QWidget()
            yMenuWidget_layout = QtWidgets.QFormLayout(yMenuWidget)
            self._yaxis_auto = QtWidgets.QCheckBox('Autoscale')
            self._yaxis_auto.setChecked(self.config.y_autoscale)
            self._yaxis_min = QtWidgets.QDoubleSpinBox()
            self._yaxis_max = QtWidgets.QDoubleSpinBox()
            for spin, value in ((self._yaxis_min, self.config.y_min), (self._yaxis_max, self.config.y_max)):
                spin.setDecimals(6)
                spin.setRange(-1e12, 1e12)
                spin.setValue(value)
                spin.setKeyboardTracking(False)
                spin.setEnabled(not self.config.y_autoscale)
                spin.valueChanged.connect(self.yAxisLimitsChanged)
            self._yaxis_auto.toggled.connect(self.yAxisLimitsChanged)
            yMenuWidget_layout.addRow(self._yaxis_auto)
            yMenuWidget_layout.addRow('Min', self._yaxis_min)
            yMenuWidget_layout.addRow('Max', self._yaxis_max)
            yAction.setDefaultWidget(yMenuWidget)
            yMenu.addAction(yAction)
            #yMenu.triggered.connect(self.pyqtgraphYMenuAction)
            # Line config menu
            menu = plot.plotItem.vb.menu.addMenu('Line config')
            self.lineMenu = menu
            # Clear buffer
            bufferMenu = plot.plotItem.vb.menu.addMenu('Clear buffer')
            self.bufferMenu = bufferMenu
            # Remove menu
            removeMenu = plot.plotItem.vb.menu.addMenu('Remove line')
            self.removeMenu = removeMenu
            # Add line
            addLineAction = plot.plotItem.vb.menu.addAction('Add line')
            addLineAction.triggered.connect(self.pyqtgraphAddLineAction)
            addDbLineAction = plot.plotItem.vb.menu.addAction('Add line from database ...')
            addDbLineAction.triggered.connect(self.pyqtgraphAddDbLineAction)
            reloadDbAction = plot.plotItem.vb.menu.addAction('Reload database data')
            reloadDbAction.triggered.connect(lambda: self.db_reload(full=True))
            self.statisticsAction = plot.plotItem.vb.menu.addAction('Data statistics ...')
            self.statisticsAction.triggered.connect(self.show_statistics)
            plot.plotItem.vb.menu.aboutToShow.connect(self._update_statistics_action)
            # Database lines: load the range shown after zooming/panning, everything with "A"
            plot.plotItem.vb.sigRangeChangedManually.connect(self._db_range_changed)
            if getattr(plot.plotItem, 'autoBtn', None) is not None:
                plot.plotItem.autoBtn.clicked.connect(lambda: self.db_reload(full=True))

            # plot = redvyprPlotWidget(title=title,name=name)
            if name:        # only needed to link axes by name
                plot.register(name=name)
            # Add a legend
            legend = plot.addLegend()
            self.layout.addWidget(plot)
            self.plotWidget = plot
            self.legendWidget = legend
            # plot_dict = {'widget': plot, 'lines': []}

    def clean_all_interactive_items(self):
        """
        Cleans all potential old interactive items
        Returns
        -------

        """
        funcname = __name__ + '.clean_all_interactive_items():'
        self.logger.debug(funcname)

        plot = self.plotWidget
        # Items from xlim mode
        try:
            plot.removeItem(self.vLineMouse)
        except:
            pass

        # Items from rectangle mode
        try:
            self.plotWidget.removeItem(self.interactive_rectangle['rect'])
            self.interactive_rectangle['rect'] = None
        except:
            pass

        try:
            self.plotWidget.removeItem(self.interactive_rectangle['scatter'])
            self.interactive_rectangle['points'] = []
        except:
            pass

        try:
            for line in self.interactive_xylim['lines']:
                self.plotWidget.removeItem(line)

            self.interactive_xylim['lines'] = []
        except:
            pass

    def enable_interactive_standard(self,):
        """
        Enables the interactive xlim or ylim mode for data selection
        Returns
        -------

        """
        funcname = __name__ + '.enable_interactive_standard():'
        if 'standard' in self._interactive_mode:
            self.logger.debug(funcname + ' standard mode already enabled')
        else:
            self.logger.debug(funcname + ' Enabling standard mode')
            self.clean_all_interactive_items()
            self._interactive_mode = 'standard'

    def enable_interactive_xylim(self,mode='xlim'):
        """
        Enables the interactive xlim or ylim mode for data selection
        Returns
        -------

        """
        funcname = __name__ + '.enable_interactive_xylim():'
        if 'lim' in self._interactive_mode :
            self.logger.debug(funcname + ' xlim mode already enabled')
        else:
            self.logger.debug(funcname + ' Enabling xlim mode')
            self.clean_all_interactive_items()
            plot = self.plotWidget
            self.logger.debug('Adding interactive mouse (vertical line)')
            #plot.scene().sigMouseMoved.connect(self.mouse_moved)
            #plot.scene().sigMouseClicked.connect(self.mouse_clicked)
            self.interactive_xylim = {}
            self.interactive_xylim['lines'] = []
            if 'xlim' in self.config.interactive.lower():
                self.interactive_xylim['angle'] = 90
            else:
                self.interactive_xylim['angle'] = 0
            #self.vb = plot.plotItem.vb
            # Add a vertical line
            color = QtGui.QColor(200, 100, 100)
            linewidth = 2.0
            pen = pyqtgraph.mkPen(color, width=linewidth)
            self.vLineMouse = pyqtgraph.InfiniteLine(angle=self.interactive_xylim['angle'], movable=False, pen=pen)
            # print('Set pen 3')
            plot.addItem(self.vLineMouse, ignoreBounds=True)
            self._interactive_mode = self.config.interactive

    def enable_interactive_rectangle(self):
        """
        Enables the rectangle mode
        Returns
        -------

        """
        funcname = __name__ + '.enable_interactive_rectangle():'
        if self._interactive_mode == 'rectangle':
            self.logger.debug(funcname + ' Rectangle mode already enabled')
        else:
            self.logger.debug(funcname + ' Enabling rectangle mode')
            self.clean_all_interactive_items()
            plot = self.plotWidget
            self.interactive_rectangle = {}
            self.interactive_rectangle['points'] = []
            self.interactive_rectangle['rect'] = None
            self._interactive_mode = 'rectangle'

    def xAxisLimitsChanged(self):
        funcname = __name__ + '.xAxisLimitsChanged():'
        logger.debug(funcname)
        self.config.last_N_s = self._xaxis_spin_lasts.value()
        self.config.last_N_points = self._xaxis_spin_lastn.value()
        if self._xaxis_radio_auto.isChecked():
            logger.debug(funcname + 'Enabling auto scaling')
            self.config.plot_mode_x = 'all'
        if self._xaxis_radio_lasts.isChecked():
            logger.debug(funcname + 'Enabling last s range')
            self.config.plot_mode_x = 'last_N_s'
        if self._xaxis_radio_lastn.isChecked():
            logger.debug(funcname + 'Enabling last N points range')
            self.config.plot_mode_x = 'last_N_points'

        # Update if it is existing already ...
        try:
            self.plotWidget
            self.applyPlotRanges()
        except:
            pass

    def applyPlotRanges(self):
        funcname = __name__ + '.applyPlotRanges():'
        logger.debug(funcname)
        if self.config.plot_mode_x == 'all':
            self.plotWidget.enableAutoRange(axis='x')
            self.plotWidget.setAutoVisible(x=True)
        else:
            xrange = self._x_range()
            if xrange is not None:
                self.plotWidget.setXRange(*xrange)

        if self.config.y_autoscale:
            self.plotWidget.enableAutoRange(axis='y')
            self.plotWidget.setAutoVisible(y=True)
        elif self.config.y_max > self.config.y_min:
            self.plotWidget.setYRange(self.config.y_min, self.config.y_max, padding=0)

    def yAxisLimitsChanged(self):
        auto = self._yaxis_auto.isChecked()
        if not auto and self.config.y_autoscale:      # start with the range shown now
            low, high = self.plotWidget.plotItem.vb.viewRange()[1]
            for spin, value in ((self._yaxis_min, low), (self._yaxis_max, high)):
                spin.blockSignals(True)
                spin.setValue(value)
                spin.blockSignals(False)
        self.config.y_autoscale = auto
        self.config.y_min = self._yaxis_min.value()
        self.config.y_max = self._yaxis_max.value()
        self._yaxis_min.setEnabled(not auto)
        self._yaxis_max.setEnabled(not auto)
        self.applyPlotRanges()

    def _x_range(self):
        """x range for the modes last_N_s and last_N_points, None without data."""
        if not np.isfinite(self.x_max):
            return None
        if self.config.plot_mode_x == 'last_N_s':
            return self.x_max - self.config.last_N_s, self.x_max
        if self.config.plot_mode_x == 'last_N_points':
            # Start at the N-th last point of the line reaching back the furthest
            starts = [line.databuffer.xdata[-min(self.config.last_N_points, len(line.databuffer.xdata))]
                      for line in self.config.lines if len(line.databuffer.xdata) > 0]
            if starts:
                return min(starts), self.x_max
        return None

    def pyqtgraphdataSelectionAction(self):
        funcname = __name__ + '.pyqtgraphdataSelectionAction():'
        if self._dataSelection_radio_standard.isChecked():
            self.config.interactive = 'standard'
        elif self._dataSelection_radio_rectangle.isChecked():
            self.config.interactive = 'rectangle'
        elif self._dataSelection_radio_xlim.isChecked():
            self.config.interactive = 'xlim'
        elif self._dataSelection_radio_ylim.isChecked():
            self.config.interactive = 'ylim'

        self.logger.debug(funcname + ' Dataselction:{}'.format(self.config.interactive))
        self.apply_config()

    def pyqtgraphXMenuAction(self):
        funcname = __name__ + '.pyqtgraphXMenuAction()'
        self.logger.debug(funcname)

    def pyqtgraphYMenuAction(self):
        funcname = __name__ + '.pyqtgraphYMenuAction()'
        logger.debug(funcname)

    def pyqtgraphConfigAction(self):
        funcname = __name__ + '.pyqtgraphConfigAction()'
        logger.debug(funcname)
        self.ConfigWidget = pydanticConfigWidget(self.config, configname='new line',exclude=['lines'], redvypr=self.redvypr)
        self.ConfigWidget.config_changed_flag.connect(self.apply_config)
        self.ConfigWidget.show()

    def pyqtgraphRemLineAction(self):
        self.remove_lines([self.sender()._line])

    def remove_lines(self, lines):
        """Removes lines with their curves, error bands and subscriptions."""
        for line in list(lines):
            for item in (getattr(line, '_lineplot', None), getattr(line, '_errorplot', None)):
                if item is not None:
                    self.plotWidget.removeItem(item)
        self.config.lines = [l for l in self.config.lines if not any(l is r for r in lines)]
        self.apply_config()

    def _update_subscriptions(self):
        addresses = []
        if self.config.automatic_subscription:
            for line in self.config.lines:
                if line.source == 'database':
                    continue
                wanted = [line.x_addr, line.y_addr]
                if line.error_mode != 'off' and str(line.error_addr):
                    wanted.append(line.error_addr)
                addresses += [a for a in wanted if a not in addresses]
        self._subscriptions.set(addresses)

    def unsubscribe(self):
        """Removes the subscriptions of this plot (it is closed)."""
        self._subscriptions.clear()

    def pyqtgraphAddLineAction(self):
        funcname = __name__ + '.pyqtgraphAddLineAction()'
        logger.debug(funcname)
        newline = configLine(color=pydColor(self._next_color()))
        self.__newline = newline
        self.addLineConfigWidget = pydanticConfigWidget(newline, configname='new line', redvypr=self.redvypr)
        self.addLineConfigWidget.setWindowTitle('Add line')
        self.addLineConfigWidget.config_editing_done.connect(self.pyqtgraphAddLineDone)
        self.addLineConfigWidget.show()

    def pyqtgraphAddLineDone(self):
        if self.__newline is not None:
            self.config.lines.append(self.__newline)
        self.apply_config()

    def pyqtgraphLineAction(self):
        """ Function is called whenever a line is configured

        """
        funcname = __name__ + '.pyqtgraphLineAction()'
        self.logger.debug(funcname)
        config_mode = self.sender().text()
        if 'x-address' in config_mode.lower():
            #print('Address')
            linename = self.sender()._linename
            lineConfig = self.sender()._line
            addrstr = RedvyprAddress(lineConfig.x_addr).to_address_string()
            self.lineConfigWidget = RedvyprAddressWidget(redvypr=self.redvypr,
                                                         device=self.device,
                                                         datastreamstring=addrstr)
            self.lineConfigWidget.setWindowTitle('X-Address for {}'.format(linename))
            self.lineConfigWidget.apply.connect(self.apply_config_xaddress)
            self.lineConfigWidget._line = self.sender()._line
            self.lineConfigWidget.show()

        elif 'y-address' in config_mode.lower():
            # print('Address')
            linename = self.sender()._linename
            lineConfig = self.sender()._line
            addrstr = RedvyprAddress(lineConfig.y_addr).to_address_string()
            self.lineConfigWidget = RedvyprAddressWidget(redvypr=self.redvypr,
                                                         datastreamstring=addrstr,
                                                         device=self.device)
            self.lineConfigWidget.setWindowTitle('Y-Address for {}'.format(linename))
            self.lineConfigWidget.apply.connect(self.apply_config_yaddress)
            self.lineConfigWidget._line = self.sender()._line
            self.lineConfigWidget.show()

        elif 'color' in config_mode.lower():
            #print('Color')
            linename = self.sender()._linename
            lineConfig = self.sender()._line
            self.lineConfigWidget = QtWidgets.QColorDialog()
            self.lineConfigWidget._line = lineConfig
            #self.lineConfigWidget.currentColorChanged.connect(self.apply_config_color)
            self.lineConfigWidget.accepted.connect(self.apply_config_color)
            self.lineConfigWidget.show()

        elif 'settings' in config_mode.lower():
            linename = self.sender()._linename
            lineConfig = self.sender()._line
            self.lineConfigWidget = pydanticConfigWidget(lineConfig, configname=linename, redvypr=self.redvypr)
            self.lineConfigWidget.setWindowTitle('Config {}'.format(linename))
            self.lineConfigWidget.config_editing_done.connect(self.apply_config)
            self.lineConfigWidget.show()

    def pyqtgraphBufferAction(self):
        """ Function is called whenever a clear buffer action is called

        """
        funcname = __name__ + '.pyqtgraphBufferAction()'
        self.logger.debug(funcname)
        self.clear_buffer()

    def mouse_moved(self, evt):
        """Function if mouse has been moved
        """
        pos = (evt.x(), evt.y())
        if 'xlim' in self.config.interactive:
            mousePoint = self.plotWidget.plotItem.vb.mapSceneToView(evt)
            self.vLineMouse.setPos(mousePoint.x())
        elif 'ylim' in self.config.interactive:
            mousePoint = self.plotWidget.plotItem.vb.mapSceneToView(evt)
            self.vLineMouse.setPos(mousePoint.y())
        elif self.config.interactive == 'rectangle':
            mousePoint = self.plotWidget.plotItem.vb.mapSceneToView(evt)
            points = self.interactive_rectangle['points']
            #print('Hallo',len(points))
            if len(points) == 1:
                x0 = self.interactive_rectangle['points'][0]['pos'][0]
                y0 = self.interactive_rectangle['points'][0]['pos'][1]
                dx = mousePoint.x() - x0
                dy = mousePoint.y() - y0
                logger.debug('Rectangle:{} {}'.format(dx, dy))
                if self.interactive_rectangle['rect'] is None:
                    self.interactive_rectangle['rect'] = pyqtgraph.RectROI([x0, y0], [dx, dy],
                                                                           pen='r')  # Position [2, 2], Größe [3, 2]
                    self.plotWidget.addItem(self.interactive_rectangle['rect'])
                else:
                    self.interactive_rectangle['rect'].setSize([dx,dy])

    def mouse_clicked(self, event):
        #print('Click!')
        #print('Clicked: ' + str(event.scenePos()))
        data_user = None
        if 'lim' in self.config.interactive:
            color = QtGui.QColor(200, 100, 100)
            linewidth = 2.0
            pen = pyqtgraph.mkPen(color, width=linewidth)
            if event.button() == QtCore.Qt.MouseButton.LeftButton:
                nlines = 2
                vb = self.plotWidget.plotItem.vb
                # vb = self.plotWidget.vb
                mouse_point = vb.mapSceneToView(event.scenePos())
                x, y = mouse_point.x(), mouse_point.y()
                lines = self.interactive_xylim['lines']
                angle = self.interactive_xylim['angle']
                line = pyqtgraph.InfiniteLine(angle=angle, movable=False, pen=pen)
                if 'xlim' in self.config.interactive:
                    line.setPos(x)
                else:
                    line.setPos(y)
                self.plotWidget.addItem(line, ignoreBounds=True)
                lines.append(line)
                #if len(lines) < nlines:

                if len(lines) == nlines:
                    # This works at the moment only for nlines=2, but its a start
                    xlim_tmp = [lines[0].getXPos(),lines[-1].getXPos()]
                    xlim = [min(xlim_tmp),max(xlim_tmp)]
                    ylim_tmp = [lines[0].getYPos(), lines[-1].getYPos()]
                    ylim = [min(ylim_tmp), max(ylim_tmp)]
                    if 'xlim' in self.config.interactive:
                        data_user = self.get_data(xlim=xlim)
                    else:
                        data_user = self.get_data(ylim=ylim)

                    # Create data to be emitted
                    data_emit = {'xlines': [], 'ylines': []}
                    for l in lines:
                        if 'xlim' in self.config.interactive:
                            data_emit['xlines'].append(l.getXPos())
                        else:
                            data_emit['ylines'].append(l.getYPos())

                    # Emit a signal, that all lines are set
                    self.interactive_signal.emit(data_emit)
                    #print('Data user',data_user)
                    if not('_keep' in self.config.interactive):
                        for l in lines:
                            self.plotWidget.removeItem(l)

                        self.interactive_xylim['lines'] = []

                if len(lines) > nlines:
                    data_emit = {'xlines': [], 'ylines': []}
                    # Emit a signal, that there are no lines anymore
                    self.interactive_signal.emit(data_emit)
                    # Remove all lines and start from scratch
                    for l in lines:
                        self.plotWidget.removeItem(l)

                    self.interactive_xylim['lines'] = []

        elif self.config.interactive == 'rectangle':
            if event.button() == QtCore.Qt.MouseButton.LeftButton:
                vb = self.plotWidget.plotItem.vb
                #vb = self.plotWidget.vb
                mouse_point = vb.mapSceneToView(event.scenePos())
                x, y = mouse_point.x(), mouse_point.y()
                points = self.interactive_rectangle['points']
                points.append({'pos': (x, y), 'size': 10, 'pen': {'color': 'b', 'width': 2}, 'brush': 'r'})
                #print('Points',points,len(points))
                try:
                    logger.info('Set data')
                    #self.interactive_rectangle['scatter'].setData(points)
                except:
                    logger.info('Could not set data', exc_info=True)

                if len(points) == 1:
                    #print('Adding items')
                    self.interactive_rectangle['scatter'] = pyqtgraph.ScatterPlotItem()
                    self.plotWidget.addItem(self.interactive_rectangle['scatter'])
                    #self.interactive_rectangle['scatter'].setData(points)
                    # mouse_moved is connected once in apply_config(); connecting it here
                    # again added one more call per mouse move with every selection
                elif len(points) == 2:
                    #print('Two points, getting data')
                    xlim = np.sort([self.interactive_rectangle['points'][0]['pos'][0],
                                    self.interactive_rectangle['points'][1]['pos'][0]])
                    ylim = np.sort([self.interactive_rectangle['points'][0]['pos'][1],
                                    self.interactive_rectangle['points'][1]['pos'][1]])
                    #xlim = [min(), max(self.interactive_rectangle['points'][1]['pos'])]
                    #ylim = [min(self.interactive_rectangle['points'][0]['pos']), max(self.interactive_rectangle['points'][1]['pos'])]
                    data_user = self.get_data(xlim,ylim)
                    #print('Got data',data_user)
                    # Remove all items
                    self.plotWidget.removeItem(self.interactive_rectangle['rect'])
                    self.interactive_rectangle['rect'] = None
                    self.plotWidget.removeItem(self.interactive_rectangle['scatter'])
                    self.interactive_rectangle['points'] = []
                    #try:
                    #    self.plotWidget.scene().sigMouseMoved.disconnect(self.mouse_moved)
                    #except:
                    #    pass

        # Show the data, if available
        if data_user is not None:
            if self.config.data_dialog == 'table':
                # Here it could be decided what to do with the data
                self._data_table = XYDataViewer(data_user, device=self.device, xyplotwidget=self)
                self._data_table.show()
            elif self.config.data_dialog == 'off':
                self.publish_data(data_user)


    def set_title(self, title):
        """
        Sets the title of the plot
        """
        funcname = __name__ + '.set_title()'
        self.logger.debug(funcname)
        self.config.title = title
        self.plotWidget.setTitle(title)

    def set_line(self, index, y_addr, name='$y', x_addr='t', color=[255, 0, 0], linewidth=1, bufsize=2000):
        """
        Sets the line at index to the parameters
        """
        self.add_line(y_addr=y_addr, name=name, x_addr=x_addr, color=color, linewidth=linewidth, bufsize=bufsize, index=index)

    def add_line(self, y_addr, x_addr='t', name='$y', error_addr='', color=None, linewidth=1, bufsize=20000, numplot=2000, index=None,
                 source='live', datasource=''):
        """
        Adds a line to the plot
        """
        funcname = __name__ + '.add_line()'
        self.logger.debug(funcname)
        if not(isinstance(y_addr, redvypr.RedvyprAddress)):
            self.logger.debug('Redvypr y-address')
            y_addr = redvypr.RedvyprAddress(y_addr)
        if not(isinstance(x_addr, redvypr.RedvyprAddress)):
            self.logger.debug('Redvypr x-address')
            x_addr = redvypr.RedvyprAddress(x_addr)
        if not(isinstance(error_addr, redvypr.RedvyprAddress)):
            self.logger.debug('Redvypr error-address')
            error_addr = redvypr.RedvyprAddress(error_addr)
        #print('add line',y_addr,color)
        if color is None: # No color defined, take the next free color of the colors list
            color = self._next_color(exclude_index=index)
            self.logger.debug('Color')

        while index is not None and index >= len(self.config.lines):
            self.config.lines.append(configLine())
        if index is None:
            rconfig = configLine()
            self.config.lines.append(rconfig)
            index = len(self.config.lines) - 1

        self.config.lines[index].buffersize = bufsize
        self.config.lines[index].numplot_max = numplot
        self.config.lines[index].linewidth = linewidth
        #print('Using color',color)
        color_tmp = pydColor(color)
        self.config.lines[index].color = color_tmp
        self.config.lines[index].x_addr = x_addr
        self.config.lines[index].y_addr = y_addr
        self.config.lines[index].error_addr = error_addr
        self.config.lines[index].name = name
        self.config.lines[index].source = source
        self.config.lines[index].datasource = datasource
        self.config.lines[index]._xdata_addr_old = x_addr
        # Add the address as well to the data
        #self.config.lines[index].databuffer.xdata_addr = x_addr
        #self.config.lines[index].databuffer.ydata_addr = y_addr
        #self.config.lines[index].databuffer.errordata_addr = error_addr
        self.apply_config()

    def _next_color(self, exclude_index=None):
        """
        Color for a new line: the first color of the list that no other line uses,
        if all are used, the colors are repeated.
        exclude_index: line that gets the color (its old color does not count).
        """
        used = set()
        for i, line in enumerate(self.config.lines):
            if i != exclude_index:
                try:
                    used.add(pydColor(line.color).as_hex())
                except Exception:
                    pass
        for c in colors:
            if pydColor(c).as_hex() not in used:
                return c
        n = len(self.config.lines) if exclude_index is None else exclude_index
        return colors[n % len(colors)]

    def construct_labelname(self, line, labelformat=None):
        name = line.name
        unit = line.unit_y
        x_addr = RedvyprAddress(line.x_addr).to_address_string()
        y_addr = RedvyprAddress(line.y_addr).to_address_string()
        if labelformat == None:
            labelname = line.label_format
            labelname = labelname.format(NAME=name,UNIT=unit,X_ADDR=x_addr,Y_ADDR=y_addr)
        self.logger.debug('Labelname {}'.format(labelname))
        return labelname

    def apply_config_xaddress(self, address_dict):
        funcname = __name__ + '.apply_config_xaddress():'
        self.logger.debug(funcname)
        line = self.sender()._line
        # print('Line',line,line.y_addr)
        # line.y_addr = address_dict['datastream_str']
        # print('Address dict',address_dict)
        line.x_addr = address_dict['datastream_address']
        # print('Line config',line.confg)
        self.apply_config()

    def apply_config_yaddress(self, address_dict):
        funcname = __name__ + '.apply_config_yaddress():'
        self.logger.debug(funcname)
        line = self.sender()._line
        #print('Line',line,line.y_addr)
        #line.y_addr = address_dict['datastream_str']
        #print('Address dict',address_dict)
        line.y_addr = address_dict['datastream_address']
        #print('Line config',line.confg)
        self.apply_config()

    def apply_config_color(self):
        funcname = __name__ + 'apply_config_color():'
        logger.debug(funcname)
        try:
            color = self.sender().currentColor()  # ComboBox
            color1 = color.getRgb()
            color_tmp = (color1[0], color1[1], color1[2])
            rint = int(color1[0] * 255)
            gint = int(color1[1] * 255)
            bint = int(color1[2] * 255)
            data = pydColor(color_tmp)
            self.sender()._line.color = data
            self.apply_config()
        except:
            logger.info('Could not set color',exc_info=True)

    def apply_config_linewidth(self):
        spinbox = self.sender()
        spinbox._line.linewidth = spinbox.value()
        self.apply_config()

    def apply_config_linestyle(self):
        combobox = self.sender()
        combobox._line.linestyle = combobox.currentText()
        self.apply_config()

    def apply_config(self):
        """
        Function is called by the initialization or after the configuration was changed

        Returns:

        """
        funcname = __name__ + '.apply_config():'
        self.logger.debug(funcname)
        # Recreate the lineMenu
        self.lineMenu.clear()
        self.removeMenu.clear()
        self.bufferMenu.clear()
        # Add a clear buffer action
        bufferAction = self.bufferMenu.addAction('All lines')
        bufferAction.triggered.connect(self.pyqtgraphBufferAction)

        plot = self.plotWidget
        # Title
        title = self.config.title
        plot.setTitle(title)

        try:
            datetick_x = self.config.datetick_x
        except:
            datetick_x = False

        if datetick_x:
            self.logger.debug(funcname + 'Datetick')
            axis = pyqtgraph.DateAxisItem(orientation='bottom', utcOffset=0)
            plot.setAxisItems({"bottom": axis})
        else:
            self.logger.debug(funcname + ' No Datetick')
            axis = pyqtgraph.AxisItem(orientation='bottom')
            plot.setAxisItems({"bottom": axis})

        # Label
        # If a xlabel is defined
        try:
            plot.setLabel('left', self.config.ylabel)
        except:
            pass

        # If a ylabel is defined
        try:
            plot.setLabel('bottom', self.config.xlabel)
        except:
            pass

        # Legend update
        self.legendWidget.clear()
        # Add lines with the actual data to the graph
        for iline, line in enumerate(self.config.lines):
            self.logger.debug(funcname + ': Updating line {:d}'.format(iline))

            # Add the address as well to the data
            #line.databuffer.xdata_addr = line.x_addr
            #line.databuffer.ydata_addr = line.y_addr
            #line.databuffer.errordata_addr = line.error_addr
            #line.databuffer.error_mode = line.error_mode
            #line.databuffer.error_factor = line.error_factor
            #line.databuffer.error_constant = line.error_constant

            # print('Line',line)
            # FLAG_HAVE_LINE = False
            #self.get_metadata_for_line(line, force_update=False) # This is updating the unit
            self.get_metadata_for_line(line,
                                       force_update=True)  # This is updating the unit
            labelname = self.construct_labelname(line)
            line.label = labelname
            linename = "Line {}: {}".format(iline, labelname)
            linename_menu = "Line {}".format(iline)

            # check if we have already a lineplot, if yes, dont bother
            try:
                self.logger.debug(funcname + 'We have already a lineplot, no update')
                lineplot = line._lineplot
            except:
                self.logger.debug(funcname + 'Creating new line with labelname {}'.format(labelname), exc_info=True)
                lineplot = pyqtgraph.PlotDataItem(name=labelname)
                line._lineplot = lineplot  # Add the line as an attribute to the configuration
                plot.addItem(lineplot)

            try:
                line._name_applied = line.name
            except:
                line._name_applied = 'line {:d}'.format(iline)

            lineplot._line_config = line
            line._tlastupdate = 0
            try:
                #print('Color 1',self.config.lines[iline].color.as_rgb())
                #print('Color 2', self.config.lines[iline].color)
                #print('Color 3', type(self.config.lines[iline].color))
                color = redvypr.gui.get_QColor(self.config.lines[iline].color)
                # print('Set pen 2')
                linewidth = self.config.lines[iline].linewidth
                linestyle = self.config.lines[iline].linestyle
                style=eval('QtCore.Qt.' + linestyle)
                # print('Set pen 3')
                #color = QtGui.QColor(200, 100, 100)
                #print('COLOR!!!!', color, type(color), linewidth)
                pen = pyqtgraph.mkPen(color, width=float(linewidth),style=style)
                line._lineplot.setPen(pen)
                # Error band: only now the pen and the name of the line exist. An old
                # error band (from a previous apply_config) is removed first.
                if getattr(line, '_errorplot', None) is not None:
                    plot.removeItem(line._errorplot)
                if line.error_mode != 'off':
                    errorplot = pyqtgraph.ErrorBarItem(pen=pyqtgraph.mkPen(color, width=1.0))
                    errorplot._line_config = line
                    plot.addItem(errorplot)
                    line._errorplot = errorplot
                else:
                    line._errorplot = None
                # Other addresses: the numbers of the old ones do not apply any more
                addresses = [RedvyprAddress(a).key() for a in (line.x_addr, line.y_addr, line.error_addr)]
                if getattr(line, '_statistics_addresses', addresses) != addresses:
                    line.statistics.reset()
                line._statistics_addresses = addresses
                # Check if the addresses changed and clear the buffer if necessary
                try:
                    line._xdata_addr_old
                except:
                    line._xdata_addr_old = line.x_addr

                if line._xdata_addr_old == line.x_addr:
                    self.logger.debug('Address did not change')
                else:
                    self.logger.debug('Address changed')
                    line._xdata_addr_old = line.x_addr
                    line.databuffer.clear()
                    # TODO, here an unsubscribe and resubscribe would be better
                    #self.logger.debug('Address changed, clearing buffer')
                    #self.clear_buffer(line)

                #
                self.logger.debug(funcname + ' Setting the name')
                try:
                    self.legendWidget.removeItem(line._lineplot)
                except:
                    self.logger.debug(funcname + ' Could not remove line')
                self.legendWidget.addItem(line._lineplot, line.label)
                self.logger.debug('Setting the data')
                # Show the data of the buffer (empty if the address changed): an empty line
                # would stay empty until the next packet of that line arrives
                x, y, err = [], [], []
                if len(line.databuffer.xdata) > 0:
                    try:
                        x, y, err = self.__get_data_for_line(line)
                    except Exception:
                        self.logger.debug(funcname + ' Could not get the buffer data', exc_info=True)
                line._lineplot.setData(name=line.label, x=x, y=y)
                if line._errorplot is not None and len(x) > 0:
                    line._errorplot.setData(x=np.asarray(x), y=np.asarray(y), top=np.asarray(err),
                                            bottom=np.asarray(err))
                if line.source != 'live':
                    self._db_line_configured(line)
                # Create the menu to config the line
                #lineMenuline = QtWidgets.QMenu(linename_menu,self)
                lineMenuline = QtWidgets.QMenu(linename_menu, self.lineMenu)

                lineAction = lineMenuline.addAction('X-Address')
                lineAction._line = line
                lineAction._iline = iline
                lineAction._linename = linename
                lineAction.triggered.connect(self.pyqtgraphLineAction)

                lineAction = lineMenuline.addAction('Y-Address')
                lineAction._line = line
                lineAction._iline = iline
                lineAction._linename = linename
                lineAction.triggered.connect(self.pyqtgraphLineAction)

                # Create a widget for the linewidth
                linewidthAction = QtWidgets.QWidgetAction(lineMenuline)
                # Create add XYPlot-Menu
                linewidthWidget = QtWidgets.QWidget()
                linewidthWidget_layout = QtWidgets.QVBoxLayout(linewidthWidget)
                linewidthSpinBox = QtWidgets.QDoubleSpinBox()
                linewidthSpinBox.setValue(line.linewidth)
                linewidthSpinBox._line = line
                linewidthSpinBox.valueChanged.connect(self.apply_config_linewidth)
                # Add a widget for the linestyle
                linewidthWidget_layout.addWidget(QtWidgets.QLabel('Linewidth'))
                linewidthWidget_layout.addWidget(linewidthSpinBox)
                linewidthWidget_layout.addWidget(QtWidgets.QLabel('Linestyle'))
                linestyleComboBox = QtWidgets.QComboBox()
                linestyleComboBox._line = line
                linewidthWidget_layout.addWidget(linestyleComboBox)

                styles_tmp = typing.get_type_hints(line, include_extras=True)['linestyle']
                styles_tmp = typing.get_args(styles_tmp)
                i_style_set = 0
                for i_s,s in enumerate(styles_tmp):
                    linestyleComboBox.addItem(s)
                    if s == line.linestyle:
                        i_style_set = i_s

                linestyleComboBox.setCurrentIndex(i_style_set)
                linestyleComboBox.currentTextChanged.connect(self.apply_config_linestyle)
                #print('Styles',styles_tmp)

                linewidthAction.setDefaultWidget(linewidthWidget)
                lineMenuline.addAction(linewidthAction)

                colorAction = lineMenuline.addAction('Linecolor')
                colorAction._line = line
                colorAction._iline = iline
                colorAction._linename = linename
                colorAction.triggered.connect(self.pyqtgraphLineAction)

                lineAction = lineMenuline.addAction('All settings')
                lineAction._line = line
                lineAction._iline = iline
                lineAction._linename = linename
                lineAction.triggered.connect(self.pyqtgraphLineAction)
                self.lineMenu.addMenu(lineMenuline)
                # remove line menu
                # Remove line
                clearAction = self.bufferMenu.addAction(linename_menu + ': ' + labelname)
                clearAction.triggered.connect(lambda _c=False, l=line: self.clear_buffer(l))
                lineAction = self.removeMenu.addAction(linename_menu + ': ' + labelname)
                lineAction._line = line
                lineAction._iline = iline
                lineAction._linename = linename
                lineAction.triggered.connect(self.pyqtgraphRemLineAction)
            except Exception as e:
                self.logger.debug('Exception config lines: {:s}'.format(str(e)),exc_info=True)
                raise ValueError('')

        if self.config.lines:
            self.removeMenu.addSeparator()
            removeAll = self.removeMenu.addAction('All lines')
            removeAll.triggered.connect(lambda _c=False: self.remove_lines(self.config.lines))
        self._update_subscriptions()
        self.applyPlotRanges()

        # Enable/disable interactive modes, connect only once
        try:
            plot.scene().sigMouseMoved.disconnect(self.mouse_moved)
        except:
            pass
        try:
            plot.scene().sigMouseClicked.disconnect(self.mouse_clicked)
        except:
            pass

        plot.scene().sigMouseMoved.connect(self.mouse_moved)
        plot.scene().sigMouseClicked.connect(self.mouse_clicked)
        if self.config.interactive.lower() == 'rectangle':
            self.logger.debug(funcname + 'Interactive rectangle mode')
            self.enable_interactive_rectangle()
        elif 'lim' in self.config.interactive.lower():
            self.enable_interactive_xylim()
        elif 'standard' in self.config.interactive.lower():
            self.enable_interactive_standard()

        self.logger.debug(funcname + ' done.')

    def get_metadata_for_line(self, line, force_update=False):
        #metadata = self.device.get_metadata(line.y_addr)
        #print("Metadata for line",metadata)
        funcname = __name__ + '.get_metadata_for_line():'
        if self.redvypr is None:    # widget used without a redvypr device: no metadata
            return None
        iline = self.config.lines.index(line)
        self.logger.debug(funcname + 'Getting metadata for {}'.format(line.y_addr))

        try:
            line._metadata  # metadata found, doing nothing
            has_metadata = True
        except:
            has_metadata = False

        if has_metadata == False or force_update:
            metadata = self.redvypr.get_metadata(line.y_addr, mode='merge')
            line._metadata = metadata
            self.logger.debug(funcname + ' Datakeyinfo {:s}'.format(str(line._metadata)))
            try:
                unit = line._metadata['unit']
                self.logger.debug(funcname + 'Found a unit for {}'.format(line.y_addr))
            except:
                self.logger.debug(funcname + 'Did not find a unit', exc_info=True)
                unit = None

            # Only a changed unit is new (apply_config() is called for it)
            if unit is not None and unit != self.config.lines[iline].unit_y:
                self.config.lines[iline].unit_y = unit
                return True

        return None

    def _update_statistics_action(self):
        """The number of errors is shown in the menu entry."""
        num = sum(line.statistics.num_errors for line in self.config.lines)
        self.statisticsAction.setText('Data statistics ({} errors) ...'.format(num) if num else 'Data statistics ...')

    def show_statistics(self):
        """Window with the number of plotted, skipped and faulty packets of each line."""
        if getattr(self, '_statistics_widget', None) is None:
            self._statistics_widget = XYLineStatisticsWidget(self)
        self._statistics_widget.update_table()
        self._statistics_widget.show()
        self._statistics_widget.raise_()

    def clear_buffer(self, line=None):
        """ Clears the buffer of all lines
        """
        if line is not None:
            lines = [line]
        else:
            lines = self.config.lines

        for iline, line_tmp in enumerate(lines):
            line_tmp.databuffer = Databufferline()
            # Set the data
            line_tmp._lineplot.setData(x=line_tmp.databuffer.xdata, y=line_tmp.databuffer.ydata)

    def publish_data(self, datapacket_publish):
        """
        Publishes the data via the dataqueue or by a signal.

        Parameters
        ----------
        data

        Returns
        -------

        """
        funcname = __name__ + '.publish_data():'
        try:
            dataqueue = self.device.dataqueue
        except:
            dataqueue = None

        if dataqueue is not None:
            logger.debug(funcname + 'Sending datapacket')
            dataqueue.put(datapacket_publish)
            logger.debug('datapacket:{}'.format(datapacket_publish))

    def get_data(self, xlim=None, ylim=None):
        """
        Gets the data of the buffer in the limits of xlim and/or ylim
        """
        funcname = __name__ + '.get_data():'
        logger.debug(funcname + 'get data:{}'.format(xlim,ylim))
        data = []
        tdata = []
        xdata = []
        ydata = []
        datapacket = {}
        for iline, line in enumerate(self.config.lines):
            #print('Line', line)
            #print('Type Line', type(line))
            #line_dict = line.line_dict
            #line = line_dict['line']  # The line to plot
            #config = line_dict['config']  # The line to plot
            #t = np.asarray(line.databuffer.tdata)  # The line to plot
            #x = np.asarray(line.databuffer.xdata)  # The line to plot
            #y = np.asarray(line.databuffer.ydata)  # The line to plot
            #err = np.asarray(line.databuffer.errordata)  # The line to plot
            #ind_x = np.ones(x.shape, dtype=bool)
            #ind_y = np.ones(y.shape, dtype=bool)
            #print(funcname + 'xlim',xlim,'ylim',ylim)
            #if xlim is not None:
            #    ind_x = (x > xlim[0]) & (x < xlim[1])
            #
            #if ylim is not None:
            #    ind_y = (y > ylim[0]) & (y < ylim[1])

            #print('ind',ind_x,ind_y)
            #ind = ind_x & ind_y
            # check for relative data


            loaded = getattr(line, '_db_loaded', None)
            if line.source != 'live' and loaded is not None and loaded['decimated']:
                # Shown thinned out: all values of the range from the database
                data_tmp = self._db_raw_data(line, xlim, ylim)
            else:
                data_tmp = line.get_data(xlim,ylim)
            tdata_tmp = data_tmp['t']
            xdata_tmp = data_tmp['x']
            ydata_tmp = data_tmp['y']
            errdata_tmp = data_tmp['err']
            data.append({'x': xdata_tmp, 'y': ydata_tmp, 't': tdata_tmp, 'err':errdata_tmp,
                         'x_addr':line.x_addr, 'y_addr':line.y_addr,
                         'unit_x': line.unit_x, 'unit_y': line.unit_y,
                         'name':line.name})

            self.logger.debug(funcname + ' Got data of length {:d}'.format(len(tdata_tmp)))
            # print('get_data',datetime.datetime.utcfromtimestamp(tdata_tmp[0]),datetime.datetime.utcfromtimestamp(xdata_tmp[0]))
            try:
                x_addrstr = line.x_addr.get_str()
            except:
                x_addrstr = str(line.x_addr)

        datapacket['lines'] = data
        return datapacket

    def __get_data_for_line(self, line):
        """
        Provides the data for the line to plot
        :return:

        plot_mode_x: typing.Literal['all', 'last_N_s', 'last_N_points'] = pydantic.Field(default='all', description='')
    last_N_s: float = pydantic.Field(default=60,
                                     description='Plots the last seconds, if plot_mode_x is set to last_N_s')
    last_N_points: int = pydantic.Field(default=200,
                                        description='Plots the last points, if plot_mode_x is set to last_N_points')
    plot_every_Nth: int = pydantic.Field(default=1, description='Uses every Nth datapoint for plotting')

        """
        if line.plot_mode_x == 'all':
            ttmp = line.databuffer.tdata[::line.plot_every_Nth]
            xtmp = line.databuffer.xdata[::line.plot_every_Nth]
            ytmp = line.databuffer.ydata[::line.plot_every_Nth]
            errtmp = line.databuffer.errordata[::line.plot_every_Nth]
        elif line.plot_mode_x == 'last_N_s':
            ttmp = line.databuffer.tdata[::line.plot_every_Nth]
            xtmp = line.databuffer.xdata[::line.plot_every_Nth]
            ytmp = line.databuffer.ydata[::line.plot_every_Nth]
            errtmp = line.databuffer.errordata[::line.plot_every_Nth]
            # Find the index
            tnow = ttmp[-1]
            tsearch = tnow - line.last_N_s
            ttmp_ar = np.asarray(ttmp)
            iplot = np.where(ttmp_ar >= tsearch)[0]
            if len(iplot)>0:
                istart = iplot[0]
                ttmp = ttmp[istart:]
                xtmp = xtmp[istart:]
                ytmp = ytmp[istart:]
                errtmp = errtmp[istart:]
            else:
                ttmp = []
                xtmp = []
                ytmp = []
                errtmp = []

        elif line.plot_mode_x == 'last_N_points':
            ttmp = line.databuffer.tdata[::line.plot_every_Nth][-line.last_N_points:]
            xtmp = line.databuffer.xdata[::line.plot_every_Nth][-line.last_N_points:]
            ytmp = line.databuffer.ydata[::line.plot_every_Nth][-line.last_N_points:]
            errtmp = line.databuffer.errordata[::line.plot_every_Nth][-line.last_N_points:]
        else:
            pass

        # Reduce the number of points, if they are more than numplot_max (database lines
        # are thinned out when loaded, here the oldest values would be cut off)
        if line.source == 'live':
            x = xtmp[-line.numplot_max:]
            y = ytmp[-line.numplot_max:]
            err = errtmp[-line.numplot_max:]
        else:
            x, y, err = xtmp, ytmp, errtmp
        # pw.setXRange(min(x[:ind]),max(x[:ind]))
        return [x,y,err]

    def closeEvent(self, event):
        #print('Close event')
        self._db_loader.stop()
        if getattr(self, '_statistics_widget', None) is not None:
            self._statistics_widget.close()
        self.closing.emit()

    # --- lines from a database (data sources of redvypr, see redvypr.datasource) ---
    def datasource_registry(self):
        """The data sources: those of redvypr, without redvypr a list of the plot."""
        if self.redvypr is not None:
            return self.redvypr
        if self._db_registry_local is None:
            self._db_registry_local = DatasourceRegistry()
        return self._db_registry_local

    @staticmethod
    def _db_key(line):
        return line.source, line.datasource, RedvyprAddress(line.y_addr).to_address_string()

    def _db_line_configured(self, line):
        """apply_config(): load a database line that is new or whose source/address changed."""
        key = self._db_key(line)
        if getattr(line, '_db_key_loaded', None) == key:
            return
        if getattr(line, '_db_key_loaded', None) is not None:
            line.databuffer.clear()
        line._db_key_loaded = key
        line._db_loaded = None
        line._db_tmax = -np.inf
        line._db_metadata_loaded = False
        if str(RedvyprAddress(line.x_addr).datakey) != 't':
            self.logger.warning('Line {}: from a database only the time can be used as x (x address {})'.format(
                line.name, line.x_addr))
        self._db_request(line)

    def _db_request(self, line, t_start=None, t_end=None, max_points=None, refresh=False):
        """Load the data of a database line in the thread (t_start/t_end None: all)."""
        if not line.datasource:
            return
        registry = self.datasource_registry()
        name = line.datasource
        dbkey = self._db_key(line)
        address = dbkey[2]
        max_points = max_points or line.numplot_max
        want_metadata = refresh or not getattr(line, '_db_metadata_loaded', False)

        def load():
            reader = registry.get_datasource_reader(name, refresh=refresh)
            result = reader.get_data(address, t_start, t_end, max_points=max_points)
            result['range'] = (t_start, t_end)
            result['dbkey'] = dbkey
            if want_metadata:
                result['metadata'] = reader.get_metadata(address)
            return result

        self._db_loader.request(id(line), load)

    def _db_loaded(self, key, result):
        """Data of a database line arrived (GUI thread)."""
        line = next((l for l in self.config.lines if id(l) == key), None)
        if line is None or line.source == 'live':
            return
        if 'error' in result:
            if getattr(line, '_db_error', None) != result['error']:
                line._db_error = result['error']
                self.logger.warning('Line {}: could not load from the data source "{}": {}'.format(
                    line.name, line.datasource, result['error']))
            return
        if result['dbkey'] != self._db_key(line):  # changed meanwhile, the next result is coming
            return
        line._db_error = None
        t = np.asarray(result['t'], dtype=float)
        y = np.asarray(result['data'], dtype=float)
        if len(t) == 0 and not result['streams']:
            self.logger.warning('Line {}: no numeric datastream of the data source "{}" matches {}'.format(
                line.name, line.datasource, result['dbkey'][2]))
        # database+live: keep the live values newer than all values of the database
        tmax = max(getattr(line, '_db_tmax', -np.inf), t[-1] if len(t) else -np.inf)
        live = []
        if line.source == 'database+live':
            b = line.databuffer
            live = [v for v in zip(b.tdata, b.xdata, b.ydata, b.errordata) if v[1] > tmax]
        line._db_tmax = tmax
        buf = line.databuffer
        buf.tdata = list(t) + [v[0] for v in live]
        buf.xdata = list(t) + [v[1] for v in live]
        buf.ydata = list(y) + [v[2] for v in live]
        buf.errordata = [0.0] * len(t) + [v[3] for v in live]
        line._db_loaded = {'range': result['range'], 'decimated': result['decimated'], 'num': result['num']}
        self.logger.debug('Line {}: {} values from the database (range {}, thinned out: {})'.format(
            line.name, len(t), result['range'], result['decimated']))
        if 'metadata' in result:
            line._db_metadata_loaded = True
            unit = (result['metadata'] or {}).get('unit')
            if unit and unit != line.unit_y:
                line.unit_y = unit
                self._update_line_label(line)
        try:
            x, yplot, err = self.__get_data_for_line(line)
        except Exception:
            x, yplot, err = [], [], []
        line._lineplot.setData(x=x, y=yplot)
        if getattr(line, '_errorplot', None) is not None and len(x) > 0:
            line._errorplot.setData(x=np.asarray(x), y=np.asarray(yplot), top=np.asarray(err),
                                    bottom=np.asarray(err))
        if len(x) > 0:
            self.x_min = min(self.x_min, min(x))
            self.x_max = max(self.x_max, max(x))

    def _update_line_label(self, line):
        line.label = self.construct_labelname(line)
        try:
            self.legendWidget.removeItem(line._lineplot)
        except Exception:
            pass
        self.legendWidget.addItem(line._lineplot, line.label)

    def _db_lines(self):
        return [line for line in self.config.lines if line.source != 'live' and line.datasource]

    def _db_range_changed(self, *args):
        """Zoomed or panned by the user: load the range shown (delayed)."""
        if self._db_lines():
            self._db_reload_timer.start()

    def _db_reload_visible(self):
        """Load the range shown (and half of it on both sides) of the database lines."""
        x0, x1 = self.plotWidget.plotItem.vb.viewRange()[0]
        margin = 0.5 * (x1 - x0)
        for line in self._db_lines():
            loaded = getattr(line, '_db_loaded', None)
            if loaded is not None and not loaded['decimated']:
                r0, r1 = loaded['range']
                if (r0 is None or r0 <= x0) and (r1 is None or r1 >= x1):
                    continue    # all values of the range shown are there already
            self._db_request(line, x0 - margin, x1 + margin, max_points=2 * line.numplot_max)

    def db_reload(self, full=True):
        """
        Load the data of the database lines again (e.g. new data was written): full=True all
        (with new datastreams and metadata), otherwise the range shown.
        """
        if full:
            for line in self._db_lines():
                self._db_request(line, refresh=True)
        else:
            self._db_reload_visible()

    def _db_raw_data(self, line, xlim=None, ylim=None):
        """All values of a database line in xlim (default: the range shown), for the data table."""
        if xlim is None:
            xlim = self.plotWidget.plotItem.vb.viewRange()[0]
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
        try:
            reader = self.datasource_registry().get_datasource_reader(line.datasource)
            d = reader.get_data(self._db_key(line)[2], xlim[0], xlim[1], max_points=None)
        except Exception:
            self.logger.warning('Line {}: could not load the data'.format(line.name), exc_info=True)
            return line.get_data(xlim, ylim)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        t = np.asarray(d['t'], dtype=float)
        y = np.asarray(d['data'], dtype=float)
        ind = np.ones(t.shape, dtype=bool)
        if ylim is not None:
            ind = (y > ylim[0]) & (y < ylim[1])
        return {'x': t[ind], 'y': y[ind], 't': t[ind], 'err': np.zeros(int(ind.sum()))}

    def pyqtgraphAddDbLineAction(self):
        """Menu "Add line from database ...": select datastreams of a data source."""
        live = QtWidgets.QCheckBox('Also the live data of redvypr (new packets are added)')
        live.setEnabled(self.device is not None)
        dialog = DatastreamSelectDialog(self.datasource_registry(), parent=self, title='Add line from database',
                                        add_button_text='Add lines', extra_widget=live)
        if not dialog.exec():
            return
        name, streams = dialog.selected()
        source = 'database+live' if live.isChecked() else 'database'
        added = set()
        for stream in streams:
            if not stream.numeric:
                continue
            # Datakey, device, deviceid and packetid: the values of other hosts (e.g. written
            # live and converted) are the same datastream
            address = stream.raddress.to_address_string('k,d,di,i')
            if address in added:
                continue
            added.add(address)
            self.add_line(address, name=name, source=source, datasource=name)

    def update_plot(self, data_in, force_update=False):
        """ Updates the plot with data_in
        """
        funcname = self.__class__.__name__ + '.update_plot():'
        #self.logger.debug(funcname + 'Update {}'.format(len(self.config.lines)))
        tnow = time.time()
        if isinstance(data_in,dict):
            data_in = [data_in]

        for data in data_in:
            #print(funcname + 'got data',data,tnow)
            try:
                # Check if the device is to be plotted
                # Loop over all lines
                for iline, line in enumerate(self.config.lines):
                    line.__newdata = False
                    if line.source == 'database':
                        continue
                    try:
                        line.__newdata = line.add_data(data)
                    except Exception as e:
                        # Report once per line and cause, all are counted (menu "Data statistics")
                        if getattr(e, 'first', True):
                            self.logger.warning('Line {}: data not added, {} (further ones are only counted, see '
                                                '"Data statistics" in the menu of the plot)'.format(
                                                    line.label or line.name, e))
                        if not isinstance(e, LineDataConversionError):
                            self.logger.debug('Could not add data', exc_info=True)

                # Show the unit in the legend, if wished by the user, and we have access to the
                # device that can give us the metainformation. All lines are checked together
                # (the timer is shared); apply_config() only if a unit changed.
                if (self.config.show_units) and (self.device is not None):
                    dt_metadata = tnow - self.tlastupdate_metadata
                    if dt_metadata > self.config.dt_update_metadata:
                        self.tlastupdate_metadata = tnow
                        flag_new_metadata = False
                        for line in self.config.lines:
                            self.logger.debug(funcname + 'Getting metadata for {}'.format(line.y_addr))
                            if self.get_metadata_for_line(line, force_update=True):
                                flag_new_metadata = True
                        if flag_new_metadata:
                            self.apply_config()

                # Update the lines plot
                something_updated = False
                for iline, line in enumerate(self.config.lines):
                    tlastupdate = line._tlastupdate  # The time the plot was last updated
                    # Check if an update of the plot shall be done, or if only the buffer is updated
                    dt = tnow - tlastupdate
                    if dt > self.config.dt_update:
                        update = True
                    elif force_update:
                        update = True
                    else:
                        update = False
                        # print('no update')

                    if update and line.__newdata:  # We could check here if data was changed above the for given line
                        line._tlastupdate = tnow
                        try:
                            [x,y,err]= self.__get_data_for_line(line)
                            line._lineplot.setData(x=x, y=y)
                            if len(x) > 0:
                                self.x_min = min(self.x_min, min(x))
                                self.x_max = max(self.x_max, max(x))
                            something_updated = True
                            if line._errorplot is not None:
                                beamwidth = None
                                line._errorplot.setData(x=np.asarray(x), y=np.asarray(y), top=np.asarray(err) * 1,
                                                        bottom=np.asarray(err) * 1, beam=beamwidth)

                        except:
                            self.logger.info('Could not update line',exc_info=True)

                if something_updated:
                    try:
                        # Check if ranges need to be changed
                        if self.config.plot_mode_x != 'all':
                            xrange = self._x_range()
                            if xrange is not None:
                                self.plotWidget.setXRange(*xrange)
                    except:
                        logger.info(funcname,exc_info=True)

                if len(self.config.lines) > 1:
                    pass
                    #print('DONE DONE DONE')
            except:
                self.logger.info('Could not update data', exc_info=True)