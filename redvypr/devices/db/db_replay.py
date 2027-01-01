"""
Publishes the packets saved by the database writers (SQLite, TimescaleDB) again.

The tables with whole packets (tabletype ``redvypr_datapacket``) of all chosen databases are
merged in the order in which the packets were received. A published packet keeps its device,
host and packet id, so subscriptions work as for the original data.
"""
import datetime
import heapq
import logging
import os
import queue
import sys
import time
import typing
from collections import defaultdict

import pydantic
import qtawesome
from PyQt6 import QtCore, QtGui, QtWidgets

import redvypr
import redvypr.metadata
import redvypr.redvypr_datadict as data_packets
from redvypr.datasource import DataSourceConfig, open_datasource
from redvypr.device import RedvyprDevice
from redvypr.redvypr_address import RedvyprAddress
from redvypr.serialize import deserialize_json
from redvypr.widgets.standard_device_widgets import RedvyprdevicewidgetSimple
from .db_engine_sqlite import SqliteConfig, DbSqlite

logging.basicConfig(stream=sys.stderr)
logger = logging.getLogger('redvypr.device.db.db_replay')
logger.setLevel(logging.INFO)

redvypr_devicemodule = True
display_name = 'Database replay'  # shown in "Add Device"

#: packets read from a table at once
CHUNK = 500


class DeviceBaseConfig(pydantic.BaseModel):
    publishes: bool = True
    subscribes: bool = False
    description: str = 'Replays data from redvypr style database(s)'
    gui_tablabel_display: str = 'DB Replay'


class DeviceCustomConfig(pydantic.BaseModel):
    databases: typing.List[DataSourceConfig] = pydantic.Field(default=[], description='Databases to replay')
    read_metadata: bool = pydantic.Field(default=True, description="Read metadata from the database and publish it")
    packet_filter: typing.List[RedvyprAddress] = pydantic.Field(
        default=[], description='Only packets matching one of these addresses (empty: all)')
    tstart: typing.Optional[datetime.datetime] = pydantic.Field(default=None, description='Packets received from')
    tend: typing.Optional[datetime.datetime] = pydantic.Field(default=None, description='Packets received until')
    speedup: float = pydantic.Field(default=1.0, gt=0, description='Speedup factor of the data in realtime mode')
    constant_dt: float = pydantic.Field(default=.1, ge=0,
                                        description='Constant time between to packets in constant mode')
    replay_mode: typing.Literal["realtime", "constant"] = pydantic.Field(default="realtime")
    dt_update: float = pydantic.Field(default=1.0, description='Time between two updates of the status')


class DbReader:
    def __init__(self, backends: typing.List[typing.Any] = None):
        """
        Aggregates multiple redvypr database backends (SQLite or TimescaleDB)
        into a seamless, unified timeseries view.

        Parameters
        ----------
        backends : list, optional
            A list of initialized database backend objects providing 'get_data'
            and 'get_data_tables' methods.
        """
        self.backends = backends if backends is not None else []

    def add_backend(self, backend: typing.Any):
        """
        Add a new database instance (SQLite or TimescaleDB) to the reader pipeline.

        Parameters
        ----------
        backend : Any
            The database instance to append.
        """
        self.backends.append(backend)

    def get_data_tables(self, tabletype: typing.Literal[
        'all', 'raw', 'flat'] = 'all') -> dict:
        """
        Get registered data tables filtered by their architectural type,
        merging metadata statistics dynamically across all registered database backends.

        Parameters
        ----------
        tabletype : {'all', 'raw', 'flat'}, default 'all'
            The structural type of the tables to retrieve.

        Returns
        -------
        dict
            A structured dictionary of merged tables, global stats, and containing metrics.
        """
        global_tables = {}

        for backend in self.backends:
            try:
                backend_tables = backend.get_data_tables(tabletype=tabletype)
                if not backend_tables:
                    continue

                for tablename, info in backend_tables.items():
                    if tablename not in global_tables:
                        # Initialize structure with the first backend's data
                        global_tables[tablename] = {
                            'tablename_db': info.get('tablename_db'),
                            'tabletype': info.get('tabletype'),
                            'num_entries': info.get('num_entries', 0),
                            't_first': info.get('t_first'),
                            't_last': info.get('t_last'),
                            't_packet_first': info.get('t_packet_first'),
                            't_packet_last': info.get('t_packet_last'),
                            'addresses': {}
                        }
                    else:
                        # Aggregate rows and expand time boundaries (MIN/MAX)
                        tgt = global_tables[tablename]
                        tgt['num_entries'] += info.get('num_entries', 0)

                        tgt['t_first'] = min(
                            filter(None, [tgt['t_first'], info.get('t_first')]),
                            default=None)
                        tgt['t_last'] = max(
                            filter(None, [tgt['t_last'], info.get('t_last')]),
                            default=None)
                        tgt['t_packet_first'] = min(filter(None, [tgt['t_packet_first'],
                                                                  info.get(
                                                                      't_packet_first')]),
                                                    default=None)
                        tgt['t_packet_last'] = max(filter(None, [tgt['t_packet_last'],
                                                                 info.get(
                                                                     't_packet_last')]),
                                                   default=None)

                    # Merge address metrics inside the current table
                    tgt_addresses = global_tables[tablename]['addresses']
                    for addr, addr_info in info.get('addresses', {}).items():
                        if addr not in tgt_addresses:
                            tgt_addresses[addr] = {
                                'address_db': addr_info.get('address_db'),
                                'num_entries': addr_info.get('num_entries', 0),
                                't_first': addr_info.get('t_first'),
                                't_last': addr_info.get('t_last'),
                                't_packet_first': addr_info.get('t_packet_first'),
                                't_packet_last': addr_info.get('t_packet_last')
                            }
                        else:
                            t_addr = tgt_addresses[addr]
                            t_addr['num_entries'] += addr_info.get('num_entries', 0)
                            t_addr['t_first'] = min(filter(None, [t_addr['t_first'],
                                                                  addr_info.get(
                                                                      't_first')]),
                                                    default=None)
                            t_addr['t_last'] = max(filter(None, [t_addr['t_last'],
                                                                 addr_info.get(
                                                                     't_last')]),
                                                   default=None)
                            t_addr['t_packet_first'] = min(filter(None, [
                                t_addr['t_packet_first'],
                                addr_info.get('t_packet_first')]), default=None)
                            t_addr['t_packet_last'] = max(filter(None, [
                                t_addr['t_packet_last'],
                                addr_info.get('t_packet_last')]), default=None)

            except Exception as e:
                logger.warning(
                    f"⚠️ Failed to query data tables from backend {backend}: {e}")

        return global_tables

    def get_data(
            self,
            tablename: str,
            addresses: typing.Union[str, typing.List[str]],
            query: typing.Optional[typing.Any] = None
    ) -> dict:
        """
        Retrieves, merges, deduplicates, and chronologically sorts datasets
        across all registered database backends.

        Parameters
        ----------
        tablename : str
            The logical name of the table to query.
        addresses : str or list of str
            The address string or list of address strings to query.
        query : DataQuery, optional
            A DataQuery object defining time windows, limits, offsets, and order.

        Returns
        -------
        dict
            An address-mapped dictionary containing unified timeline arrays.
            Format:
            {
                "address_string": {
                    "t": [...],
                    "t_packet": [...],
                    "numpacket": [...],
                    "data": [...]
                }
            }
        """
        # 1. Collect timeline chunks from all accessible backends
        raw_chunks = defaultdict(list)

        for backend in self.backends:
            try:
                data = backend.get_data(tablename=tablename, addresses=addresses,
                                        query=query)
                for addr, timeline in data.items():
                    if timeline and timeline.get(
                            "t"):  # Only process chunks containing actual data
                        raw_chunks[addr].append(timeline)
            except Exception as e:
                logger.warning(f"⚠️ Failed to query data from backend {backend}: {e}")

        # 2. Merge, sort and deduplicate timelines per metric address
        aggregated_result = {}

        for addr, chunks in raw_chunks.items():
            combined_rows = []
            for chunk in chunks:
                combined_rows.extend(
                    zip(chunk["t"], chunk["t_packet"], chunk["numpacket"],
                        chunk["data"])
                )

            if not combined_rows:
                continue

            # Interlace data by sorting chronologically via system timestamp 't' (Index 0)
            combined_rows.sort(key=lambda x: x[0])

            # Deduplication pass: Strip overlapping records across partition/backend boundaries
            deduplicated_rows = []
            seen_timestamps = set()
            for row in combined_rows:
                timestamp_t = row[0]
                if timestamp_t not in seen_timestamps:
                    seen_timestamps.add(timestamp_t)
                    deduplicated_rows.append(row)

            # Unzip rows back into parallel, single-type lists
            unzipped = list(zip(*deduplicated_rows))

            aggregated_result[addr] = {
                "t": list(unzipped[0]),
                "t_packet": list(unzipped[1]),
                "numpacket": list(unzipped[2]),
                "data": list(unzipped[3])
            }

        return aggregated_result


class DbReaderWidget(QtWidgets.QWidget):
    #: a database file was added (True) or removed (False), with its path
    backend_changed = QtCore.pyqtSignal(bool, str)

    def __init__(self, db_reader: 'DbReader', parent: QtWidgets.QWidget = None):
        super().__init__(parent)
        self.db_reader = db_reader
        self.current_tables_data = {}

        self.init_ui()
        self.load_initial_data()

    def init_ui(self):
        main_layout = QtWidgets.QVBoxLayout(self)
        self.splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        main_layout.addWidget(self.splitter)

        # --- 1. Tabelle: Backends (Files) mit Buttons ---
        self.backends_group = QtWidgets.QGroupBox("Registered Backends (Files)")
        backends_layout = QtWidgets.QVBoxLayout(self.backends_group)

        # Die Tabelle selbst
        self.backends_table = QtWidgets.QTableWidget()
        self.backends_table.setColumnCount(2)
        self.backends_table.setHorizontalHeaderLabels(["Index", "Backend Object"])
        self.backends_table.horizontalHeader().setSectionResizeMode(
            QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.backends_table.setEditTriggers(
            QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.backends_table.setSelectionBehavior(
            QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)

        # Kontextmenü für Rechtsklick aktivieren
        self.backends_table.setContextMenuPolicy(
            QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.backends_table.customContextMenuRequested.connect(
            self.show_backend_context_menu)

        backends_layout.addWidget(self.backends_table)

        # Button-Leiste für Backends
        btn_layout = QtWidgets.QHBoxLayout()
        self.btn_add_backend = QtWidgets.QPushButton("Add Backend...")
        self.btn_remove_backend = QtWidgets.QPushButton("Remove Selected")

        # Icons hinzufügen (Standard-System-Icons von Qt nutzen)
        # Verwendet garantiert existierende PyQt6 Standard-Symbole
        self.btn_add_backend.setIcon(self.style().standardIcon(
            QtWidgets.QStyle.StandardPixmap.SP_DialogOpenButton))
        self.btn_remove_backend.setIcon(self.style().standardIcon(
            QtWidgets.QStyle.StandardPixmap.SP_DialogDiscardButton))


        # Signale verbinden
        self.btn_add_backend.clicked.connect(self.on_add_backend_clicked)
        self.btn_remove_backend.clicked.connect(self.on_remove_backend_clicked)

        btn_layout.addWidget(self.btn_add_backend)
        btn_layout.addWidget(self.btn_remove_backend)
        backends_layout.addLayout(btn_layout)

        self.splitter.addWidget(self.backends_group)

        # --- 2. Tabelle: Tables ---
        self.tables_group = QtWidgets.QGroupBox("Database Tables")
        tables_layout = QtWidgets.QVBoxLayout(self.tables_group)
        self.tables_table = QtWidgets.QTableWidget()
        self.tables_table.setColumnCount(3)
        self.tables_table.setHorizontalHeaderLabels(
            ["Table Name", "Type", "Total Entries"])
        self.tables_table.horizontalHeader().setSectionResizeMode(
            QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.tables_table.setEditTriggers(
            QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tables_table.setSelectionBehavior(
            QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.tables_table.itemSelectionChanged.connect(self.on_table_selected)
        tables_layout.addWidget(self.tables_table)
        self.splitter.addWidget(self.tables_group)

        # --- 3. Tabelle: Data (Addresses & Stats) ---
        self.data_group = QtWidgets.QGroupBox("Table Data / Addresses")
        data_layout = QtWidgets.QVBoxLayout(self.data_group)
        self.data_table = QtWidgets.QTableWidget()
        self.data_table.setColumnCount(6)
        self.data_table.setHorizontalHeaderLabels([
            "Address / Context", "Entries", "First Time (t)", "Last Time (t)",
            "Packet First", "Packet Last"
        ])
        self.data_table.setEditTriggers(
            QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        data_layout.addWidget(self.data_table)
        self.splitter.addWidget(self.data_group)

        self.setWindowTitle("redvypr Database Reader Explorer")
        self.resize(1200, 600)

    def load_initial_data(self):
        """Aktualisiert die Backend-Liste und lädt danach die Tabellendaten neu."""
        # 1. Backends-Tabelle füllen
        self.backends_table.setRowCount(len(self.db_reader.backends))
        for row, backend in enumerate(self.db_reader.backends):
            self.backends_table.setItem(row, 0, QtWidgets.QTableWidgetItem(str(row)))
            self.backends_table.setItem(row, 1,
                                        QtWidgets.QTableWidgetItem(str(backend)))

        # 2. Globale Tabellenstruktur abfragen
        self.refresh_tables_and_data()

    def refresh_tables_and_data(self):
        """Holt die Tabellen-Metadaten neu aus dem db_reader und aktualisiert die UI."""
        # Aktuell ausgewählte Tabelle merken, um den Fokus nach dem Refresh nicht zu verlieren
        selected_ranges = self.tables_table.selectedRanges()
        selected_tablename = None
        if selected_ranges:
            row = selected_ranges[0].topRow()
            item = self.tables_table.item(row, 0)
            if item:
                selected_tablename = item.text()

        self.current_tables_data = self.db_reader.get_data_tables(tabletype='all')

        self.tables_table.setRowCount(len(self.current_tables_data))
        restore_row = -1

        for row, (tablename, info) in enumerate(self.current_tables_data.items()):
            self.tables_table.setItem(row, 0, QtWidgets.QTableWidgetItem(tablename))
            self.tables_table.setItem(row, 1, QtWidgets.QTableWidgetItem(
                str(info.get('tabletype', 'N/A'))))
            self.tables_table.setItem(row, 2, QtWidgets.QTableWidgetItem(
                str(info.get('num_entries', 0))))

            if tablename == selected_tablename:
                restore_row = row

        # Vorherige Auswahl wiederherstellen oder Data-Tabelle leeren
        if restore_row != -1:
            self.tables_table.selectRow(restore_row)
        else:
            self.data_table.setRowCount(0)

    # --- Backend-Aktionen (Buttons & Menüs) ---

    def show_backend_context_menu(self, pos: QtCore.QPoint):
        """Erzeugt das Rechtsklick-Kontextmenü für die Backend-Tabelle."""
        item = self.backends_table.itemAt(pos)
        menu = QtWidgets.QMenu(self)

        # Aktion: Hinzufügen (immer verfügbar)
        add_action = menu.addAction("Add New Backend...")
        add_action.setIcon(self.style().standardIcon(
            QtWidgets.QStyle.StandardPixmap.SP_DialogOpenButton))
        add_action.triggered.connect(self.on_add_backend_clicked)

        # Aktion: Entfernen (nur wenn auf eine gültige Zeile geklickt wurde)
        if item is not None:
            menu.addSeparator()
            remove_action = menu.addAction("Remove Selected Backend")
            remove_action.setIcon(self.style().standardIcon(
                QtWidgets.QStyle.StandardPixmap.SP_DialogDiscardButton))
            remove_action.triggered.connect(self.on_remove_backend_clicked)

        menu.exec(self.backends_table.mapToGlobal(pos))

    def on_add_backend_clicked(self):
        """Wird aufgerufen, wenn ein neues Backend hinzugefügt werden soll."""
        # Z.B. ein QFileDialog für SQLite-Dateien:
        file_path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Select SQLite Database Backend", "",
            "Database Files (*.db *.sql *.sqlite *.sqlite3);;All Files (*)"
        )

        if file_path:
            try:
                c = SqliteConfig(filepath=file_path)
                db_sql_reader = DbSqlite(c, mode='read')
                self.db_reader.add_backend(db_sql_reader)

                # GUI aktualisieren
                self.load_initial_data()
                self.backend_changed.emit(True, file_path)

            except Exception as e:
                QtWidgets.QMessageBox.critical(self, "Error",
                                               f"Could not add backend:\n{e}")

    def on_remove_backend_clicked(self):
        """Entfernt das ausgewählte Backend aus dem db_reader Pipeline."""
        selected_ranges = self.backends_table.selectedRanges()
        if not selected_ranges:
            QtWidgets.QMessageBox.information(self, "No Selection",
                                              "Please select a backend to remove.")
            return

        row = selected_ranges[0].topRow()

        # Sicherheitsabfrage
        reply = QtWidgets.QMessageBox.question(
            self, "Confirm Removal",
            f"Are you sure you want to remove backend at index {row} from the reader pipeline?",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No
        )

        if reply == QtWidgets.QMessageBox.StandardButton.Yes:
            # Aus der Liste im DbReader löschen
            if 0 <= row < len(self.db_reader.backends):
                removed = self.db_reader.backends.pop(row)
                self.backend_changed.emit(False, removed.filepath)

                # GUI komplett neu laden (Backends und gemergte Tabellen-Stats)
                self.load_initial_data()

    # --- Daten-Visualisierungs-Methoden (unverändert) ---

    def format_timestamp(self, ts) -> str:
        if ts is None: return "None"
        try:
            if isinstance(ts, (int, float)):
                return datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]
            return str(ts)
        except Exception:
            return str(ts)

    def on_table_selected(self):
        selected_ranges = self.tables_table.selectedRanges()
        if not selected_ranges:
            self.data_table.setRowCount(0)
            return

        row = selected_ranges[0].topRow()
        tablename_item = self.tables_table.item(row, 0)
        if not tablename_item: return

        tablename = tablename_item.text()
        table_info = self.current_tables_data.get(tablename, {})

        self.data_table.setRowCount(0)

        if tablename == "redvypr_datapacket":
            self.data_table.setRowCount(1)
            self.data_table.setItem(0, 0,
                                    QtWidgets.QTableWidgetItem("Global Packet Summary"))
            self.data_table.setItem(0, 1, QtWidgets.QTableWidgetItem(
                str(table_info.get('num_entries', 0))))
            self.data_table.setItem(0, 2, QtWidgets.QTableWidgetItem(
                self.format_timestamp(table_info.get('t_first'))))
            self.data_table.setItem(0, 3, QtWidgets.QTableWidgetItem(
                self.format_timestamp(table_info.get('t_last'))))
            self.data_table.setItem(0, 4, QtWidgets.QTableWidgetItem(
                self.format_timestamp(table_info.get('t_packet_first'))))
            self.data_table.setItem(0, 5, QtWidgets.QTableWidgetItem(
                self.format_timestamp(table_info.get('t_packet_last'))))
        else:
            addresses = table_info.get('addresses', {})
            self.data_table.setRowCount(len(addresses))
            for idx, (addr_name, addr_info) in enumerate(addresses.items()):
                self.data_table.setItem(idx, 0,
                                        QtWidgets.QTableWidgetItem(str(addr_name)))
                self.data_table.setItem(idx, 1, QtWidgets.QTableWidgetItem(
                    str(addr_info.get('num_entries', 0))))
                self.data_table.setItem(idx, 2, QtWidgets.QTableWidgetItem(
                    self.format_timestamp(addr_info.get('t_first'))))
                self.data_table.setItem(idx, 3, QtWidgets.QTableWidgetItem(
                    self.format_timestamp(addr_info.get('t_last'))))
                self.data_table.setItem(idx, 4, QtWidgets.QTableWidgetItem(
                    self.format_timestamp(addr_info.get('t_packet_first'))))
                self.data_table.setItem(idx, 5, QtWidgets.QTableWidgetItem(
                    self.format_timestamp(addr_info.get('t_packet_last'))))

        self.data_table.resizeColumnsToContents()




def packet_tables(reader) -> list:
    """Names of the tables with whole packets."""
    rows = reader._query("SELECT DISTINCT tablename_db FROM _redvypr_tables_ "
                         "WHERE tabletype = 'redvypr_datapacket'")
    return [r[0] for r in rows]


def _time_conditions(reader, t_start, t_end) -> tuple:
    ph = 'to_timestamp(%s)' if reader.config.dbtype == 'timescaledb' else reader.PH
    where, params = [], []
    if t_start is not None:
        where.append(f't_packet >= {ph}')
        params.append(t_start)
    if t_end is not None:
        where.append(f't_packet <= {ph}')
        params.append(t_end)
    return where, params


def count_packets(reader, table: str, t_start=None, t_end=None) -> int:
    where, params = _time_conditions(reader, t_start, t_end)
    where = f" WHERE {' AND '.join(where)}" if where else ''
    return reader._query(f"SELECT COUNT(*) FROM {reader._qi(table)}{where}", params)[0][0]


def read_table(reader, table: str, t_start=None, t_end=None, chunk=CHUNK):
    """(time received, data string) of the packets of a table, read in chunks."""
    where, params = _time_conditions(reader, t_start, t_end)
    name = reader._qi(table)
    if reader.config.dbtype == 'sqlite':        # in the order of the insert
        condition = ' AND '.join(['rowid > ?'] + where)
        last = 0
        if where:                               # found with the index of the time, not by reading the whole table
            first, final = reader._query(f"SELECT MIN(rowid), MAX(rowid) FROM {name} WHERE {' AND '.join(where)}", params)[0]
            if first is None:
                return
            last, condition, params = first - 1, condition + ' AND rowid <= ?', params + [final]
        while True:
            rows = reader._query(f"SELECT rowid, t_packet, data FROM {name} WHERE {condition} "
                                 f"ORDER BY rowid LIMIT {int(chunk)}", [last] + params)
            for rowid, t_packet, data in rows:
                yield float(t_packet), data
            if len(rows) < chunk:
                return
            last = rows[-1][0]
    else:                                       # by the time column of the hypertable
        ph, last = reader.PH, None
        while True:
            conditions = where + ([f't_packet > {ph}'] if last is not None else [])
            condition = f" WHERE {' AND '.join(conditions)}" if conditions else ''
            rows = reader._query(f"SELECT t_packet, data FROM {name}{condition} "
                                 f"ORDER BY t_packet LIMIT {int(chunk)}",
                                 params + ([last] if last is not None else []))
            full = len(rows) == chunk
            if full:                            # all packets of the last time, also beyond the chunk
                last = rows[-1][0]
                rows = [r for r in rows if r[0] != last]
                rows += reader._query(f"SELECT t_packet, data FROM {name} WHERE t_packet = {ph}", [last])
            for t_packet, data in rows:
                yield t_packet.timestamp(), data
            if not full:
                return


def merged_packets(sources: list, t_start=None, t_end=None):
    """(time received, data string) of all (reader, table) in the order of the time.
    A packet saved in two tables is given once."""
    def numbered(number, reader, table):
        for t_packet, data in read_table(reader, table, t_start, t_end):
            yield t_packet, number, data

    streams = [numbered(i, reader, table) for i, (reader, table) in enumerate(sources)]
    now, seen = None, {}
    for t_packet, number, data in heapq.merge(*streams, key=lambda row: row[0]):
        if t_packet != now:
            now, seen = t_packet, {}
        if seen.setdefault(data, number) != number:
            continue
        yield t_packet, data


def _send(statusqueue, status):
    if statusqueue is not None:
        try:
            statusqueue.put_nowait(status)
        except queue.Full:
            pass


def _stop_requested(datainqueue, timeout: float) -> bool:
    """Waits timeout seconds, True as soon as a stop command arrives."""
    end = time.time() + timeout
    while True:
        remaining = end - time.time()
        try:
            data = datainqueue.get(timeout=min(remaining, 0.2)) if remaining > 0 else datainqueue.get(block=False)
        except queue.Empty:
            if remaining <= 0:
                return False
            continue
        if data_packets.check_for_command(data) == 'stop':
            return True


def start(device_info, config={}, dataqueue=None, datainqueue=None, statusqueue=None):
    device_config = DeviceCustomConfig(**config)
    readers = []
    status = {'packets_total': 0, 'packets_published': 0, 'finished': False, 'error': ''}
    try:
        if not device_config.databases:
            raise ValueError('No database chosen')
        t_start = device_config.tstart.timestamp() if device_config.tstart else None
        t_end = device_config.tend.timestamp() if device_config.tend else None
        sources = []
        for database in device_config.databases:
            reader = open_datasource(database)
            readers.append(reader)
            tables = packet_tables(reader)
            if not tables:
                raise ValueError(f'{database.summary()} has no table with whole packets '
                                 '(tabletype redvypr_datapacket)')
            sources += [(reader, table) for table in tables]
        status['packets_total'] = sum(count_packets(r, table, t_start, t_end) for r, table in sources)
        _send(statusqueue, dict(status))

        if device_config.read_metadata:
            storage = {}
            for reader in readers:
                for address, entries in reader.metadata_storage().items():
                    storage.setdefault(address, []).extend(entries)
            if storage:
                packet = data_packets.create_redvypr_dict(device='db_replay', packetid='metadata')
                packet['_metadata'] = storage
                dataqueue.put(packet)

        t_first = None
        t_wall = t_update = time.time()
        for t_packet, text in merged_packets(sources, t_start, t_end):
            data = deserialize_json(text)
            # commands of redvypr that were saved with the data are not sent again
            if not data or '_redvypr' not in data or '_redvypr_command' in data:
                continue
            if device_config.packet_filter and not any(a.matches_packetfilter(data)
                                                       for a in device_config.packet_filter):
                continue
            if device_config.replay_mode == 'realtime':
                t_first = t_packet if t_first is None else t_first
                delay = t_wall + (t_packet - t_first) / device_config.speedup - time.time()
            else:
                delay = device_config.constant_dt if status['packets_published'] else 0
            if _stop_requested(datainqueue, max(delay, 0)):
                return
            # redvypr drops a packet that passed this instance twice already
            data['_redvypr']['tag'] = {}
            dataqueue.put(data)
            status['packets_published'] += 1
            if time.time() - t_update > device_config.dt_update:
                t_update = time.time()
                _send(statusqueue, dict(status))
        status['finished'] = True
        logger.info(f"Replay finished, {status['packets_published']} packets")
    except Exception as e:
        logger.error(f'Replay failed: {e}', exc_info=True)
        status['error'] = str(e)
    finally:
        _send(statusqueue, dict(status))
        for reader in readers:
            reader.close()


class Device(RedvyprDevice):
    """
    db_reader device
    """


class RedvyprDeviceWidget(RedvyprdevicewidgetSimple):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        settings = QtWidgets.QWidget()
        layout = QtWidgets.QHBoxLayout(settings)
        layout.setContentsMargins(0, 0, 0, 0)
        self.mode_combo = QtWidgets.QComboBox()
        self.mode_combo.addItems(['realtime', 'constant'])
        self.speedup_spin = QtWidgets.QDoubleSpinBox()
        self.speedup_spin.setRange(0.01, 10000)
        self.dt_spin = QtWidgets.QDoubleSpinBox()
        self.dt_spin.setRange(0, 3600)
        self.dt_spin.setDecimals(3)
        self.source_button = QtWidgets.QPushButton('Add data source ...')
        self.source_button.clicked.connect(self.choose_datasource)
        for label, widget in (('Mode', self.mode_combo), ('Speedup', self.speedup_spin),
                              ('Interval [s]', self.dt_spin)):
            layout.addWidget(QtWidgets.QLabel(label))
            layout.addWidget(widget)
        layout.addStretch(1)
        layout.addWidget(self.source_button)
        self.sources_label = QtWidgets.QLabel()
        self.sources_label.setWordWrap(True)
        self.status_label = QtWidgets.QLabel()
        self.status_label.setWordWrap(True)

        self.db_reader = DbReader()
        for database in self.device.custom_config.databases:
            if database.dbtype == 'sqlite' and os.path.isfile(database.filepath):
                self.db_reader.add_backend(DbSqlite(SqliteConfig(filepath=database.filepath), mode='read'))
        self.reader_widget = DbReaderWidget(db_reader=self.db_reader)
        self.reader_widget.backend_changed.connect(self.backend_changed)

        for widget in (settings, self.sources_label, self.status_label):
            self.layout.addWidget(widget)
        self.layout.addWidget(self.reader_widget, 1)
        self.config_widgets += [settings, self.reader_widget]

        self.config_to_widgets()
        self.mode_combo.currentTextChanged.connect(self.widgets_to_config)
        self.speedup_spin.valueChanged.connect(self.widgets_to_config)
        self.dt_spin.valueChanged.connect(self.widgets_to_config)
        self.device.config_changed_signal.connect(self.config_to_widgets)
        self.queue_timer = QtCore.QTimer(self)
        self.queue_timer.timeout.connect(self.read_status)
        self.queue_timer.start(500)

    def config_to_widgets(self):
        config = self.device.custom_config
        for widget, value in ((self.speedup_spin, config.speedup), (self.dt_spin, config.constant_dt)):
            widget.blockSignals(True)
            widget.setValue(value)
            widget.blockSignals(False)
        self.mode_combo.blockSignals(True)
        self.mode_combo.setCurrentText(config.replay_mode)
        self.mode_combo.blockSignals(False)
        self._update_widgets()

    def widgets_to_config(self, *_args):
        config = self.device.custom_config
        config.replay_mode = self.mode_combo.currentText()
        config.speedup = self.speedup_spin.value()
        config.constant_dt = self.dt_spin.value()
        self._update_widgets()

    def _update_widgets(self):
        config = self.device.custom_config
        self.speedup_spin.setEnabled(config.replay_mode == 'realtime')
        self.dt_spin.setEnabled(config.replay_mode == 'constant')
        names = [d.summary() for d in config.databases]
        self.sources_label.setText('Replayed: ' + ', '.join(names) if names else
                                   'Add a database (below) or a data source to replay it')

    def add_database(self, database: DataSourceConfig):
        config = self.device.custom_config
        config.databases = [d for d in config.databases if d != database] + [database]
        self._update_widgets()

    def backend_changed(self, added: bool, filepath: str):
        config = self.device.custom_config
        if added:
            self.add_database(DataSourceConfig(name=os.path.basename(filepath), filepath=filepath))
        else:
            config.databases = [d for d in config.databases
                                if d.dbtype != 'sqlite' or d.filepath != filepath]
            self._update_widgets()

    def choose_datasource(self):
        """One of the data sources of redvypr, e.g. a TimescaleDB server."""
        sources = {d.summary(): d for d in self.device.redvypr.datasource_registry.datasources}
        if not sources:
            QtWidgets.QMessageBox.information(self, 'Data sources', 'No data source is configured in redvypr.')
            return
        name, ok = QtWidgets.QInputDialog.getItem(self, 'Data source', 'Replay', list(sources), 0, False)
        if ok:
            self.add_database(sources[name])

    def start_clicked(self):
        if self.startbutton.isChecked():
            self.widgets_to_config()
            self.status_label.setText('')
        super().start_clicked()

    def read_status(self):
        while True:
            try:
                status = self.device.statusqueue.get_nowait()
            except queue.Empty:
                return
            self.show_status(status)

    def show_status(self, status: dict):
        text = f"{status['packets_published']} of {status['packets_total']} packets published"
        if status['finished']:
            text += ', finished'
        if status['error']:
            text = status['error']
        self.status_label.setStyleSheet('color: #d04437' if status['error'] else '')
        self.status_label.setText(text)
