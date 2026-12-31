"""Several plots and tables as docks in one tab."""
import logging
import typing

import pydantic
import pyqtgraph.dockarea
from PyQt6 import QtCore, QtWidgets

import redvypr.widgets.standard_device_widgets
from redvypr.device import RedvyprDevice, device_start_standard
from redvypr.devices.plot.TablePlotWidget import TablePlotWidget, ConfigTablePlot
from redvypr.devices.plot.XYPlotWidget import XYPlotWidget, ConfigXYplot
from redvypr.devices.plot.pcolor_plot import PcolorPlotWidget, ConfigPcolorPlot
from redvypr.redvypr_datadict import RedvyprDatadict

logger = logging.getLogger('redvypr.device.dashboard')
logger.setLevel(logging.INFO)

redvypr_devicemodule = True
display_name = 'Dashboard'  # shown in "Add Device"

#: plot type -> (name shown, widget, configuration)
PLOT_TYPES = {'XY-Plot': ('XY plot', XYPlotWidget, ConfigXYplot),
              'Datatable': ('Table', TablePlotWidget, ConfigTablePlot),
              'PColorPlot': ('Color plot (pcolor)', PcolorPlotWidget, ConfigPcolorPlot)}
LOCATIONS = ('right', 'bottom', 'left', 'top')


class DeviceBaseConfig(pydantic.BaseModel):
    publishes: bool = True
    subscribes: bool = True
    description: str = 'Several plots and tables in one tab'
    gui_icon: str = 'ph.chart-line-fill'


class PlotConfig(pydantic.BaseModel):
    plottype: typing.Literal['XY-Plot', 'Datatable', 'PColorPlot'] = pydantic.Field(default='XY-Plot')
    docklabel: str = pydantic.Field(default='Dock')
    location: typing.Literal['left', 'right', 'top', 'bottom'] = pydantic.Field(default='left')
    config: typing.Optional[typing.Union[ConfigXYplot, ConfigTablePlot, ConfigPcolorPlot]] = \
        pydantic.Field(default=None, discriminator='type')


class DeviceCustomConfig(pydantic.BaseModel, extra='allow'):
    plots: typing.Optional[typing.Dict[str, PlotConfig]] = pydantic.Field(default={})
    dockstate: typing.Optional[dict] = pydantic.Field(default=None)


# Use the standard start function as the start function
start = device_start_standard


def plain(value):
    """Tuples of a dock state as lists, so that the saved configuration is plain YAML."""
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value


class Device(RedvyprDevice):
    def get_config(self):
        config = super().get_config()
        widget = getattr(self, 'redvyprdevicewidget', None)
        if widget is not None:      # not without a gui: the loaded state stays
            config.custom_config.dockstate = plain(widget.dockarea.saveState())
        return config


class AddPlotDialog(QtWidgets.QDialog):
    def __init__(self, parent=None, name=lambda plottype: ''):
        """name(plottype): suggestion for the name of a new plot."""
        super().__init__(parent)
        self.setWindowTitle('Add to the dashboard')
        lay = QtWidgets.QFormLayout(self)
        self.plottype = QtWidgets.QComboBox()
        for key, (label, _w, _c) in PLOT_TYPES.items():
            self.plottype.addItem(label, key)
        self.docklabel = QtWidgets.QLineEdit()
        self.location = QtWidgets.QComboBox()
        self.location.addItems(LOCATIONS)
        self.plottype.currentIndexChanged.connect(
            lambda _i: self.docklabel.setText(name(self.plottype.currentData())))
        self.docklabel.setText(name(self.plottype.currentData()))
        lay.addRow('Type', self.plottype)
        lay.addRow('Name', self.docklabel)
        lay.addRow('Position', self.location)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok |
                                             QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addRow(buttons)

    def values(self) -> tuple:
        return self.plottype.currentData(), self.docklabel.text().strip(), self.location.currentText()


class RedvyprDeviceWidget(redvypr.widgets.standard_device_widgets.RedvyprdevicewidgetSimple):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.dockarea = pyqtgraph.dockarea.DockArea()
        self.plot_widgets = {}
        self.hint = QtWidgets.QLabel('The dashboard is empty: "Add ..." puts a plot or a table here.')
        self.hint.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.add_button = QtWidgets.QPushButton('Add ...')
        self.add_button.clicked.connect(self.add_dialog)
        self.layout.addWidget(self.hint)
        self.layout.addWidget(self.dockarea, 1)
        self.layout_buttons.removeWidget(self.subscribe_button)
        self.layout_buttons.removeWidget(self.configure_button)
        self.layout_buttons.addWidget(self.add_button, 2, 0, 1, 2)
        self.layout_buttons.addWidget(self.configure_button, 2, 2, 1, 1)
        self.layout_buttons.addWidget(self.subscribe_button, 2, 3, 1, 1)
        self.add_plots_from_config()

    # --- docks ---
    def free_name(self, plottype: str) -> str:
        label = PLOT_TYPES[plottype][0].split(' (')[0]
        n = 1
        while f'{label} {n}' in self.device.custom_config.plots:
            n += 1
        return f'{label} {n}'

    def add_dialog(self):
        dialog = AddPlotDialog(self, name=self.free_name)
        if dialog.exec():
            self.add_plot(*dialog.values())

    def add_plot(self, plottype: str, docklabel: str = '', location: str = 'right') -> bool:
        docklabel = docklabel or self.free_name(plottype)
        if docklabel in self.device.custom_config.plots:
            QtWidgets.QMessageBox.warning(self, 'Dashboard', f'There is already a dock named {docklabel}.')
            return False
        config = PlotConfig(plottype=plottype, docklabel=docklabel, location=location)
        self.device.custom_config.plots[docklabel] = config
        self._add_dock(config)
        return True

    def _add_dock(self, plotconfig):
        _label, widget_class, config_class = PLOT_TYPES[plotconfig.plottype]
        if plotconfig.config is None:
            plotconfig.config = config_class()
        widget = widget_class(redvypr_device=self.device, config=plotconfig.config)
        if plotconfig.plottype == 'PColorPlot':
            widget.applyConfig()        # subscribes its datastream
        dock = pyqtgraph.dockarea.Dock(plotconfig.docklabel, size=(1, 1), closable=True)
        dock.addWidget(widget)
        dock.sigClosed.connect(self._dock_closed)
        dock.label.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        dock.label.customContextMenuRequested.connect(lambda _pos, d=dock: self.rename_dialog(d))
        dock.label.setToolTip('Right click: rename')
        self.plot_widgets[plotconfig.docklabel] = widget
        self.dockarea.addDock(dock, plotconfig.location)
        self.hint.setVisible(False)

    def add_plots_from_config(self):
        for docklabel, plotconfig in self.device.custom_config.plots.items():
            if docklabel not in self.plot_widgets:
                self._add_dock(plotconfig)
        state = self.device.custom_config.dockstate
        if state is not None:
            try:
                self.dockarea.restoreState(state, missing='ignore')
            except Exception:
                logger.warning('could not restore the arrangement of the docks', exc_info=True)

    def _dock_closed(self, dock):
        docklabel = dock.name()
        widget = self.plot_widgets.pop(docklabel, None)
        self.device.custom_config.plots.pop(docklabel, None)
        if widget is not None:
            if hasattr(widget, 'unsubscribe'):
                widget.unsubscribe()
            widget.close()
        self.hint.setVisible(not self.plot_widgets)

    def rename_dialog(self, dock):
        new, ok = QtWidgets.QInputDialog.getText(self, 'Rename', 'Name of the dock', text=dock.name())
        if ok:
            self.rename(dock.name(), new.strip())

    def rename(self, old: str, new: str) -> bool:
        plots = self.device.custom_config.plots
        if not new or new in plots or old not in plots:
            return False
        dock = self.dockarea.docks[old]
        dock._name = new            # pyqtgraph has no setter; the dock state uses the name
        dock.label.setText(new)
        self.dockarea.docks[new] = dock
        del self.dockarea.docks[old]
        self.plot_widgets[new] = self.plot_widgets.pop(old)
        plots[old].docklabel = new
        self.device.custom_config.plots = {new if k == old else k: v for k, v in plots.items()}
        return True

    # --- data ---
    def update_plot(self, data):
        for docklabel, widget in list(self.plot_widgets.items()):
            try:
                if isinstance(widget, PcolorPlotWidget):
                    if widget.config.datastream(data, strict=False) is not None:
                        widget.update_data(RedvyprDatadict(data))
                else:
                    widget.update_plot(data)
            except Exception:
                logger.debug(f'could not update {docklabel}', exc_info=True)
