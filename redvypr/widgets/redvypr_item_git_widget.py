"""
Git of the item libraries (redvypr.item_git): repositories of the item files with
their changes, commit, pull and push. Opened from the Items window ("Git ...").
"""

import datetime
import logging
import os
import threading
import typing

from PyQt6 import QtCore, QtGui, QtWidgets

import redvypr.item_git as ritem_git
from redvypr.metadata_sources import LoadCancelled
from redvypr.project import LIBRARIES
from redvypr.widgets.load_progress import LoadProgress

logger = logging.getLogger('redvypr.widgets.item_git')

ROLE_ROOT = QtCore.Qt.ItemDataRole.UserRole + 1


class CredentialsDialog(QtWidgets.QDialog):
    """User name and personal access token of a git server (HTTPS)."""

    def __init__(self, host: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f'Access to {host}')
        lay = QtWidgets.QFormLayout(self)
        info = QtWidgets.QLabel(
            f'{host} needs a user name and a personal access token (GitLab: Preferences, Access tokens, '
            'scope write_repository). It is kept in the key store of the system once it was accepted.')
        info.setWordWrap(True)
        self.user = QtWidgets.QLineEdit()
        self.token = QtWidgets.QLineEdit()
        self.token.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        lay.addRow(info)
        lay.addRow('User name', self.user)
        lay.addRow('Access token', self.token)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok |
                                             QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addRow(buttons)

    @classmethod
    def ask(cls, host: str, parent=None) -> typing.Optional[typing.Tuple[str, str]]:
        dlg = cls(host, parent)
        if dlg.exec() and dlg.user.text().strip() and dlg.token.text():
            return dlg.user.text().strip(), dlg.token.text()
        return None


class CloneDialog(QtWidgets.QDialog):
    """Address of a repository and the folder for it, in a project proposed within its libraries."""

    def __init__(self, redvypr_instance, parent=None):
        super().__init__(parent)
        self.setWindowTitle('New repository from a server')
        self.setMinimumWidth(620)
        project = redvypr_instance.project
        self.base = os.path.join(project.folder, LIBRARIES) if project else ''
        self.url = QtWidgets.QLineEdit()
        self.url.setPlaceholderText('https://server/group/sensors.git')
        self.folder = QtWidgets.QLineEdit()
        choose = QtWidgets.QPushButton('Choose ...')
        choose.clicked.connect(self.choose)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.folder)
        row.addWidget(choose)
        self.buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok |
                                                  QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        self.ok = self.buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        lay = QtWidgets.QFormLayout(self)
        lay.addRow('Address', self.url)
        lay.addRow('New folder', row)
        lay.addRow(self.buttons)
        self._proposed = ''
        self.url.textChanged.connect(self._propose)
        self.folder.textChanged.connect(self._check)
        self._check()

    def _propose(self):
        name = ritem_git.repository_name(self.url.text())
        if self.base and self.folder.text() == self._proposed:
            self._proposed = os.path.join(self.base, name) if name else ''
            self.folder.setText(self._proposed)
        self._check()

    def _check(self):
        self.ok.setEnabled(bool(self.url.text().strip() and self.folder.text().strip()))

    def choose(self):
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, 'Make the new folder in', self.base)
        if folder:
            self.base = folder
            self._proposed = os.path.join(folder, ritem_git.repository_name(self.url.text()))
            self.folder.setText(self._proposed)
            self._check()

    def values(self) -> tuple:
        return self.url.text().strip(), os.path.abspath(self.folder.text().strip())


class RedvyprItemGitWidget(QtWidgets.QWidget):
    """Repositories of the item files: changes, commit, pull, push."""

    libraries_changed = QtCore.pyqtSignal()
    # from the thread of a network operation to the GUI thread
    _reported = QtCore.pyqtSignal(str, object, bool)
    _asked = QtCore.pyqtSignal(str, object)
    _finished = QtCore.pyqtSignal()

    def __init__(self, redvypr_instance, parent=None, prefer: typing.Optional[str] = None):
        super().__init__(parent)
        self.redvypr = redvypr_instance
        self.prefer = prefer
        self.setWindowTitle('Items: git')
        # callback (host) -> (user, token) or None; tests replace it
        self.ask_credentials = lambda host: CredentialsDialog.ask(host, self)
        self._state = {}            # root -> (backend, [FileChange])

        self.repos = QtWidgets.QTableWidget(0, 6)
        self.repos.setHorizontalHeaderLabels(['Repository', 'Branch', 'Uses', 'Changes', 'To push', 'To pull'])
        self.repos.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.repos.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.repos.horizontalHeader().setStretchLastSection(True)
        self.repos.setToolTip('"To push"/"To pull": commits not on the server / new on the server, '
                              'as of the last fetch ("Fetch")')
        self.repos.itemSelectionChanged.connect(self.show_files)
        self.files = QtWidgets.QTableWidget(0, 2)
        self.files.setHorizontalHeaderLabels(['State', 'File'])
        self.files.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.files.horizontalHeader().setStretchLastSection(True)
        self.message = QtWidgets.QLineEdit()
        self.message.setPlaceholderText('commit message, e.g. "breakout BO-001 moved to norlog sn 003"')
        self.message.returnPressed.connect(lambda: self.commit())
        self.btn_commit = QtWidgets.QPushButton('Commit')
        self.btn_commit.setToolTip('Save the libraries and commit the changed item files of every repository')
        self.btn_refresh = QtWidgets.QPushButton('Refresh')
        self.btn_fetch = QtWidgets.QPushButton('Fetch')
        self.btn_fetch.setToolTip('Ask the servers for new commits (network)')
        self.btn_pull = QtWidgets.QPushButton('Pull')
        self.btn_pull.setToolTip('Get the new commits of the servers; the libraries are loaded again')
        self.btn_push = QtWidgets.QPushButton('Push')
        self.btn_export = QtWidgets.QPushButton('Export bundle ...')
        self.btn_export.setToolTip('The selected repository as one file (git bundle) for a computer without network')
        self.btn_import = QtWidgets.QPushButton('Import bundle ...')
        self.btn_import.setToolTip('The commits of a bundle (e.g. from the field) into the selected repository, '
                                   'like a pull')
        self.btn_clone = QtWidgets.QPushButton('New from bundle ...')
        self.btn_clone.setToolTip('A new repository from a bundle (e.g. on a field computer); its libraries '
                                  'are loaded')
        self.btn_clone_url = QtWidgets.QPushButton('New from server ...')
        self.btn_clone_url.setToolTip('A new repository from its address (git clone); its libraries are loaded')
        self.btn_clone_url.clicked.connect(lambda: self.clone_url())
        self.btn_export.clicked.connect(lambda: self.export_bundle())
        self.btn_import.clicked.connect(lambda: self.import_bundle())
        self.btn_clone.clicked.connect(lambda: self.clone_bundle())
        self.btn_commit.clicked.connect(lambda: self.commit())
        self.btn_refresh.clicked.connect(lambda: self.refresh())
        self.btn_fetch.clicked.connect(lambda: self.fetch())
        self.btn_pull.clicked.connect(lambda: self.pull())
        self.btn_push.clicked.connect(lambda: self.push())
        self.status = QtWidgets.QLabel('')
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)

        self.monitor = None         # of the running network operation
        self.progress_bar = QtWidgets.QProgressBar()
        self.progress_text = QtWidgets.QLabel('')
        self.progress_text.setWordWrap(True)
        self.btn_cancel = QtWidgets.QPushButton('Cancel')
        self.btn_cancel.clicked.connect(lambda: self.cancel())
        self.progress_widget = QtWidgets.QWidget()
        pl = QtWidgets.QGridLayout(self.progress_widget)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.addWidget(self.progress_bar, 0, 0)
        pl.addWidget(self.btn_cancel, 0, 1)
        pl.addWidget(self.progress_text, 1, 0, 1, 2)
        self.progress_widget.hide()
        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(5000)
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.addTab(self.files, 'Changed files')
        self.tabs.setTabToolTip(0, 'Changed item files of the selected repository')
        self.tabs.addTab(self.log, 'Log')
        self._reported.connect(self._show_report)
        self._asked.connect(self._answer_credentials)

        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(self.repos, 1)
        lay.addWidget(self.progress_widget)
        lay.addWidget(self.tabs, 2)
        cl = QtWidgets.QHBoxLayout()
        cl.addWidget(self.message, 1)
        cl.addWidget(self.btn_commit)
        lay.addLayout(cl)
        bl = QtWidgets.QHBoxLayout()
        for b in (self.btn_refresh, self.btn_fetch, self.btn_pull, self.btn_push):
            bl.addWidget(b)
        bl.addStretch(1)
        lay.addLayout(bl)
        bb = QtWidgets.QHBoxLayout()
        bb.addWidget(QtWidgets.QLabel('Without network:'))
        for b in (self.btn_export, self.btn_import, self.btn_clone, self.btn_clone_url):
            bb.addWidget(b)
        bb.addStretch(1)
        lay.addLayout(bb)
        lay.addWidget(self.status)
        self.refresh()

    # --- helpers ---
    def set_status(self, text, error=False):
        self.status.setText(text)
        self.status.setStyleSheet('color: red' if error else '')

    def _busy(self, on: bool):
        app = QtWidgets.QApplication.instance()
        if app is None:
            return
        if on:
            app.setOverrideCursor(QtGui.QCursor(QtCore.Qt.CursorShape.WaitCursor))
        else:
            app.restoreOverrideCursor()

    def add_log(self, text: str):
        self.log.appendPlainText(f'{datetime.datetime.now():%H:%M:%S}  {text}')

    # --- network operations in a thread ---
    def _show_report(self, text, percent, done):
        if done:
            self.add_log(text)
        if text.startswith('---'):              # next repository
            self.progress_bar.setRange(0, 0)
        elif percent is not None:
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(percent)
        self.progress_text.setText(text)

    def _answer_credentials(self, host, answer):
        try:
            answer['value'] = self.ask_credentials(host)
        finally:
            answer['event'].set()

    def _credentials_from_thread(self, host):
        answer = {'value': None, 'event': threading.Event()}
        self._asked.emit(host, answer)
        answer['event'].wait()
        return answer['value']

    def cancel(self):
        if self.monitor is not None:
            self.add_log('cancelling ...')
            self.monitor.cancel()

    def _run_network(self, what: str, func):
        """
        func(ask_credentials=..., prefer=..., monitor=...) in a thread; the window keeps
        working meanwhile. Returns its result.
        """
        if self.monitor is not None:
            return None
        result, loop = {}, QtCore.QEventLoop()
        self.monitor = ritem_git.Monitor(report=self._reported.emit)
        dulwich = any(b.name == 'dulwich' for b, _ch in self._state.values()) if self._state else \
            self.prefer == 'dulwich' or not ritem_git.git_program_available()

        def work():
            try:
                result['value'] = func(ask_credentials=self._credentials_from_thread, prefer=self.prefer,
                                       monitor=self.monitor)
            except Exception as e:
                logger.warning(f'git {what} failed', exc_info=True)
                result['error'] = e
            finally:
                self._finished.emit()

        buttons = (self.btn_commit, self.btn_refresh, self.btn_fetch, self.btn_pull, self.btn_push,
                   self.btn_export, self.btn_import, self.btn_clone, self.btn_clone_url, self.message)
        for b in buttons:
            b.setEnabled(False)
        self.progress_bar.setRange(0, 0)
        self.progress_text.setText(f'{what} ...')
        self.btn_cancel.setVisible(not dulwich)
        self.progress_widget.show()
        self.tabs.setCurrentWidget(self.log)
        self.add_log(f'{what} started')
        if dulwich:
            self.add_log('With dulwich there is no progress display and no cancel (install git for that).')
        self._finished.connect(loop.quit)
        thread = threading.Thread(target=work, daemon=True, name=f'item git {what}')
        try:
            thread.start()
            loop.exec()
            thread.join()
        finally:
            self._finished.disconnect(loop.quit)
            QtCore.QCoreApplication.sendPostedEvents(self)      # the last reports
            self.monitor = None
            self.progress_widget.hide()
            for b in buttons:
                b.setEnabled(True)
        if 'error' in result:
            self.add_log(f'{what}: {result["error"]}')
            self.set_status(f'{what}: {result["error"]}', error=True)
            return None
        return result.get('value')

    def fetch(self):
        """Asks the servers for new commits."""
        res = self._run_network('fetch', self.redvypr.item_git_fetch)
        if res is None:
            return None
        self.refresh()
        problems = [f'{os.path.basename(r)}: {e}' for r, e in res.items() if e is not None]
        for text in problems or ['fetched']:
            self.add_log(text)
        if problems:
            self.set_status('; '.join(problems), error=True)
        return self._state

    def selected_root(self) -> typing.Optional[str]:
        row = self.repos.currentRow()
        cell = self.repos.item(row, 0) if row >= 0 else None
        return cell.data(ROLE_ROOT) if cell is not None else None

    # --- view ---
    def refresh(self, fetch: bool = False):
        """Status of the repositories (fetch: ask the servers for new commits as well)."""
        current = self.selected_root()
        self._busy(True)
        problems = []
        try:
            self._state = self.redvypr.item_git_status(prefer=self.prefer)
            rows = []
            for root, (backend, changes) in self._state.items():
                ahead = behind = ''
                try:
                    a, b = backend.ahead_behind(fetch=fetch, ask_credentials=self.ask_credentials) if fetch \
                        else backend._ahead_behind()
                    ahead, behind = str(a), str(b)
                except Exception as e:
                    problems.append(f'{os.path.basename(root)}: {e}')
                rows.append((root, backend, changes, ahead, behind))
        finally:
            self._busy(False)
        self.repos.setRowCount(len(rows))
        for r, (root, backend, changes, ahead, behind) in enumerate(rows):
            for c, text in enumerate((os.path.basename(root), backend.branch(), backend.name, str(len(changes)),
                                      ahead, behind)):
                cell = QtWidgets.QTableWidgetItem(text)
                cell.setData(ROLE_ROOT, root)
                cell.setToolTip(f'{root}\n{backend.remote_url() or "no remote"}')
                self.repos.setItem(r, c, cell)
            if root == current or (current is None and r == 0):
                self.repos.selectRow(r)
        self.repos.resizeColumnsToContents()
        if not rows:
            self.set_status('the item libraries are not in a git repository', error=False)
        elif problems:
            self.set_status('; '.join(problems), error=True)
        else:
            n = sum(len(ch) for _b, ch in self._state.values())
            self.set_status(f'{n} changed item file(s)' + (' (fetched)' if fetch else ''))
        self.show_files()
        return self._state

    def show_files(self):
        root = self.selected_root()
        changes = self._state.get(root, (None, []))[1] if root else []
        self.files.setRowCount(len(changes))
        for r, ch in enumerate(changes):
            self.files.setItem(r, 0, QtWidgets.QTableWidgetItem(ch.state))
            self.files.setItem(r, 1, QtWidgets.QTableWidgetItem(ch.path))
        self.files.resizeColumnToContents(0)

    # --- actions ---
    def commit(self, message: typing.Optional[str] = None):
        message = (message if message is not None else self.message.text()).strip()
        if not message:
            self.set_status('a commit needs a message', error=True)
            return None
        self._busy(True)
        try:
            with LoadProgress(self, 'Saving libraries', cancel=False) as progress:
                res = self.redvypr.item_git_commit(message, prefer=self.prefer, progress=progress)
        except ritem_git.GitError as e:
            self.set_status(f'not committed: {e}', error=True)
            return None
        finally:
            self._busy(False)
        done = {os.path.basename(r): sha[:7] for r, sha in res.items() if sha}
        self.message.clear()
        self.refresh()
        self.set_status('committed: ' + ', '.join(f'{k} {v}' for k, v in done.items()) if done
                        else 'nothing to commit')
        return res

    def _sync(self, what: str):
        if what == 'push':
            res = self._run_network('push', self.redvypr.item_git_push)
        else:
            fetched = self._run_network('pull', self.redvypr.item_git_fetch)
            res = None
            if fetched is not None:
                # merging and loading the libraries again: in the GUI thread
                progress = LoadProgress(self, 'Pull')
                progress('Pull: updating the files', 0, 0)
                self._busy(True)
                try:
                    res = self.redvypr.item_git_pull(prefer=self.prefer, progress=progress, fetched=fetched)
                except LoadCancelled:
                    self.refresh()
                    self.set_status('pull: reloading the libraries cancelled; the files are updated, '
                                    'the libraries in redvypr are not (load them again)', error=True)
                    return None
                finally:
                    self._busy(False)
                    progress.close()
        if res is None:
            return None
        texts, error, changed = [], False, False
        for root, r in res.items():
            name = os.path.basename(root)
            if isinstance(r, Exception):
                texts.append(f'{name}: {r}')
                error = True
            else:
                texts.append(f'{name}: {r.action}')
                changed = changed or r.changed
        self.refresh()
        for text in texts:
            self.add_log(f'{what}: {text}')
        self.set_status(f'{what}: ' + '; '.join(texts) if texts else f'{what}: no repository', error=error)
        if changed:
            self.libraries_changed.emit()
        return res

    def pull(self):
        return self._sync('pull')

    # --- bundles ---
    def export_bundle(self, path=None):
        root = self.selected_root()
        if root is None:
            self.set_status('no repository selected', error=True)
            return None
        if not path:
            import datetime
            name = f'{os.path.basename(root)}_{datetime.date.today().isoformat()}.bundle'
            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, 'Export bundle', name, 'git bundle (*.bundle)')
        if not path:
            return None
        self._busy(True)
        try:
            out = self.redvypr.item_git_export_bundle(root, path, prefer=self.prefer)
        except Exception as e:
            self.set_status(f'no bundle written: {e}', error=True)
            return None
        finally:
            self._busy(False)
        self.set_status(f'bundle written: {out} (and {os.path.basename(out)}.txt); '
                        'on the other computer: "New from bundle" or "Import bundle"')
        return out

    def import_bundle(self, path=None):
        root = self.selected_root()
        if root is None:
            self.set_status('no repository selected', error=True)
            return None
        if not path:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, 'Import bundle', '', 'git bundle (*.bundle)')
        if not path:
            return None
        progress = LoadProgress(self, 'Import bundle')
        self._busy(True)
        try:
            res = self.redvypr.item_git_import_bundle(root, path, prefer=self.prefer, progress=progress)
        except LoadCancelled:
            self.set_status('bundle imported, reloading the libraries cancelled (load them again)', error=True)
            return None
        except Exception as e:
            self.set_status(f'bundle not imported: {e}', error=True)
            return None
        finally:
            self._busy(False)
            progress.close()
        self.refresh()
        self.set_status(f'{os.path.basename(path)}: {res.action}')
        if res.changed:
            self.libraries_changed.emit()
        return res

    def clone_url(self, url=None, target=None):
        """A new repository from the address of a server; its libraries are loaded. Returns their paths."""
        if not url or not target:
            dialog = CloneDialog(self.redvypr, self)
            if not dialog.exec():
                return None
            url, target = dialog.values()
        backend = self._run_network('clone', lambda **kw: ritem_git.clone(url, target, **kw))
        if backend is None:
            return None
        try:
            with LoadProgress(self, 'Loading the libraries') as progress:
                libs = self.redvypr.load_libraries_of(backend.root, progress=progress)
        except LoadCancelled:
            self.set_status('repository made, loading the libraries cancelled (load them again)', error=True)
            return None
        except Exception as e:
            self.set_status(f'repository {target} made, its libraries were not loaded: {e}', error=True)
            return None
        self.refresh()
        if libs:
            self.set_status(f'repository {target} made, libraries loaded: ' + ', '.join(os.path.basename(p) for p in libs) +
                            '. Save the redvypr configuration to load them at the start.')
        else:
            self.set_status(f'repository {target} made, but it has no library in its main folder', error=True)
        self.libraries_changed.emit()
        return libs

    def clone_bundle(self, path=None, target=None):
        if not path:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, 'New repository from bundle', '',
                                                            'git bundle (*.bundle)')
        if not path:
            return None
        if not target:
            target = QtWidgets.QFileDialog.getExistingDirectory(self, 'Empty folder for the new repository')
        if not target:
            return None
        progress = LoadProgress(self, 'New repository from bundle')
        self._busy(True)
        try:
            libs = self.redvypr.item_git_clone_bundle(path, target, prefer=self.prefer, progress=progress)
        except LoadCancelled:
            self.set_status('repository made, loading the libraries cancelled (load them again)', error=True)
            return None
        except Exception as e:
            self.set_status(f'no repository made: {e}', error=True)
            return None
        finally:
            self._busy(False)
            progress.close()
        self.refresh()
        self.set_status(f'repository {target} made, libraries loaded: ' +
                        ', '.join(os.path.basename(p) for p in libs) +
                        '. Save the redvypr configuration to load them at the start.')
        self.libraries_changed.emit()
        return libs

    def push(self):
        return self._sync('push')
