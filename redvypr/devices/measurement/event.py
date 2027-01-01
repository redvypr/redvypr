import datetime
import os
from PyQt6 import QtWidgets, QtCore, QtGui
import logging
import sys

from redvypr.device import RedvyprDeviceCustomConfig, RedvyprDevice
from redvypr.widgets.standard_device_widgets import RedvyprdevicewidgetStartonly
from redvypr.widgets.redvypr_events_widget import EventEditor, EventList, started_text
from redvypr.widgets.redvypr_live_values_widget import LiveValuesPanel
from redvypr.redvypr_datadict import check_for_command
from .event_definitions import EventBaseConfig
import pydantic
import typing
import qtawesome
from redvypr import events
from redvypr.live_values import POSITION, LiveConfig, LiveValues

logging.basicConfig(stream=sys.stderr)
logger = logging.getLogger('redvypr.device.event')
logger.setLevel(logging.INFO)

redvypr_devicemodule = True

class DeviceBaseConfig(pydantic.BaseModel):
    publishes: bool = False
    subscribes: bool = True
    description: str = 'Events (things which happen at a time) and measurements (periods with datastreams), with live values, saved in the metadata'


class DeviceCustomConfig(RedvyprDeviceCustomConfig):
    events: typing.List[EventBaseConfig] = pydantic.Field(
        default_factory=list, description='Copies of the events which are not in a library file')
    event_library: typing.Optional[str] = pydantic.Field(default=None, description='Library into which new events are saved')
    live: LiveConfig = pydantic.Field(default_factory=LiveConfig, description='Datastreams which are shown and saved with an event')
    now_type: str = pydantic.Field(default='generic', description='Type of the events created with "Event now"')


def start(device_info, config=None, dataqueue=None, datainqueue=None, statusqueue=None):
    funcname = __name__ + '.start():'
    logger.debug(funcname)
    # print('Config',config)
    pdconfig = DeviceCustomConfig.model_validate(config)
    while True:
        try:
            data = datainqueue.get()
        except:
            data = None
        if (data is not None):
            command = check_for_command(data, thread_uuid=device_info['thread_uuid'])
            logger.debug('Got a command: {:s}'.format(str(data)))
            if (command == 'stop'):
                logger.debug('Command is for me: {:s}'.format(str(command)))
                break

        dataqueue.put(data)


class Device(RedvyprDevice):
    """
    A measurement device
    """
    def __init__(self, **kwargs):
        """
        """
        funcname = __name__ + '.__init__()'
        super(Device, self).__init__(**kwargs)
        self._live = {}         # editor or 'panel' -> addresses it needs
        self.live_values = LiveValues(self.custom_config.live, self.redvypr)
        self.new_data.connect(self._new_data)

    def _new_data(self, data_list):
        for data in data_list:
            self.live_values.add_data(data)

    def update_live(self):
        """Subscribes to the chosen datastreams, to be called after a change."""
        self.set_live_addresses('panel', self.custom_config.live.addresses())

    def event_now(self):
        """Writes an event of this moment."""
        return events.create_now(self.redvypr, self.live_values, self.custom_config.now_type)

    def finish_event(self, event):
        """Ends an event. It gets the position, if it was created with the same datastreams and the position is up to date."""
        return events.finish(self.redvypr, event, events.position_now(self.redvypr, event))

    def start_measurement(self):
        """Writes a measurement which starts now. Returns it and the name of the one its datastreams are of."""
        return events.start_measurement(self.redvypr, self.live_values)

    def set_live_addresses(self, owner, addresses):
        """Subscribes to the addresses all open editors need, the thread runs only as long as there are some."""
        before = {str(a) for wanted in self._live.values() for a in wanted}
        self._live.pop(owner, None)
        if addresses:
            self._live[owner] = list(addresses)
        wanted = {str(a): a for needed in self._live.values() for a in needed}
        if set(wanted) != before:
            self.unsubscribe_all()
            for address in wanted.values():
                self.subscribe_address(address)
        if wanted and not self.thread_running():
            self.thread_start()
        elif not wanted and self.thread_running():
            self.thread_stop()

    # --- the events are items of the metadata (redvypr.events) ---
    def take_over_config_events(self):
        """
        Writes the events of the configuration into the metadata, with the time of their last change: a newer
        state in the metadata stays.
        """
        known = {e.id: e for e in events.of_redvypr(self.redvypr)}
        for config in self.custom_config.events:
            try:
                event = events.from_config(config)
            except ValueError:
                logger.warning(f'Event {config.name} ({config.uuid}) is not valid', exc_info=True)
                continue
            old = known.get(event.id)
            if old is None or (event.tmodified and old.tmodified and event.tmodified > old.tmodified):
                t = event.tmodified or event.tcreated or event.tstart or datetime.datetime.now(datetime.timezone.utc)
                self.redvypr.add_items([event], valid_from=t, library=events.active_library(self.redvypr))

    def list_events(self) -> list:
        """The events of the metadata. The ones which are not in a library file are also kept in the configuration."""
        found = events.of_redvypr(self.redvypr)
        unsaved = set(self.redvypr.library_unsaved())
        self.custom_config.events[:] = [EventBaseConfig.model_validate(e.model_dump(exclude_none=True))
                                        for e in found if e.address in unsaved or self.redvypr.library_of(e.address) is None]
        return found


#
#
#
# Redvypr device
#
#
#
class RedvyprDeviceWidget(RedvyprdevicewidgetStartonly):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Access the central configuration
        self.custom_config = self.device.custom_config

        # Clean up existing UI from the inherited class, the bar with the state of the thread stays
        if self.layout is not None:
            while self.layout.count():
                item = self.layout.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()

        # Initialize Main Tab Widget
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.layout.addWidget(self.tabs)

        self.device.take_over_config_events()
        r = self.device.redvypr
        self.list = EventList(r, new=lambda: self.open_event_widget(new=True), edit=self.edit_event,
                              finish=self.device.finish_event, read=self.device.list_events, set_library=self.set_library)
        self.live = LiveValuesPanel(self.device)
        self.live.create.connect(self.event_now)
        self.live.measurement.started.connect(self.start_measurement)
        self.live.measurement.stopped.connect(self.stop_measurement)
        self.list.refreshed.connect(self.live.measurement.set_events)
        self.live.measurement.set_events(self.list.model.event_list)
        page = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)
        page.addWidget(self.live)
        page.addWidget(self.list)
        page.setStretchFactor(1, 1)
        page.setChildrenCollapsible(False)
        self.tabs.addTab(page, qtawesome.icon('fa5s.layer-group'), 'Events')     # always there

        QtCore.QTimer.singleShot(0, self.device.update_live)        # the device is added to redvypr after this

    def event_now(self):
        event = self.device.event_now()
        self.list.refresh()
        self.list.show_event(event)
        text = f'{event.name} created at {event.tstart:%H:%M:%S} UTC'
        if event.position is None:
            self.live.show_message(text + ' without a position', warning=True)
        elif event.values[POSITION]['age'] > events.OLD:
            self.live.show_message(f'{text}, {events.values_text(event)}', warning=True)
        else:
            self.live.show_message(text)

    def start_measurement(self):
        event, source = self.device.start_measurement()
        self.list.refresh()
        self.list.show_event(event)
        self.live.show_message(*started_text(event, source))

    def stop_measurement(self, event):
        event = self.device.finish_event(event)
        self.list.refresh()
        self.live.show_message(f'{event.name or event.num} stopped')

    def set_library(self, path):
        self.custom_config.event_library = path
        events.choose_library(self.device.redvypr, path)        # also for the maps

    def open_event_widget(self, new=False, event=None):
        """Opens the form of a new event, of this one or of the selected one in a new tab."""
        if new:
            number = events.next_number(events.of_redvypr(self.device.redvypr))
            event = events.new_event(name=f'Event {number}', num=number)
        elif event is None:
            event = next(iter(self.list.selected()), None)
            if event is None:
                return
        editor = EventEditor(event, redvypr=self.device.redvypr, device=self.device, new=new)
        editor.event_id = None if new else event.id
        editor.saved.connect(self.save_event)
        editor.request_close.connect(lambda: self.close_active_editor_tab(editor))
        icon = qtawesome.icon('fa5s.plus-circle' if new else 'fa5s.edit')
        self.tabs.setCurrentIndex(self.tabs.addTab(editor, icon, 'New event' if new else f'Edit: {event.name or event.num}'))

    def edit_event(self, event):
        """The form of an event, the open one if there is one."""
        for i in range(1, self.tabs.count()):
            if self.tabs.widget(i).event_id == event.id:
                self.tabs.setCurrentIndex(i)
                return
        self.open_event_widget(event=event)

    def save_event(self, event, library=None):
        """Writes a new or changed event into the metadata."""
        events.save(self.device.redvypr, event, library)
        self.list.refresh()

    def close_active_editor_tab(self, widget):
        """Schließt den Tab, der das spezifische Widget enthält."""
        index = self.tabs.indexOf(widget)
        if index != -1:
            self.tabs.removeTab(index)
            widget.stop()
            widget.deleteLater()

    def close_tab(self, index):
        """Handler für das 'X' am Tab-Header."""
        # Tab 0 (Event Liste) sollte permanent bleiben
        if index == 0:
            return

        widget = self.tabs.widget(index)
        if widget:
            self.tabs.removeTab(index)
            widget.stop()
            widget.deleteLater()
