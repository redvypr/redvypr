"""Git window of the item libraries (redvypr.widgets.redvypr_item_git_widget)."""

import shutil
import subprocess
import time
from PyQt6 import QtCore
from redvypr import metadata_sources as ms
from redvypr.widgets.redvypr_item_git_widget import RedvyprItemGitWidget
import os

import pytest
from PyQt6 import QtWidgets

import redvypr
from redvypr import item_git as ig
from redvypr import items, project
from redvypr.widgets import redvypr_item_git_widget as gw
from redvypr.widgets import redvypr_items_widget as iw

from test_item_git import BACKENDS, two_computers  # noqa: E402


@pytest.fixture
def app():
    a = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    yield a


@pytest.mark.parametrize('backend', BACKENDS)
def test_git_window_commit_push_pull(app, tmp_path, backend):
    home, field = two_computers(tmp_path)
    r_field = redvypr.Redvypr(hostname='gitwin_field')
    r_field.load_metadata_library(str(field / 'lib'))
    r_home = redvypr.Redvypr(hostname='gitwin_home')
    r_home.load_metadata_library(str(home / 'lib'))
    wf = gw.RedvyprItemGitWidget(r_field, prefer=backend)
    assert wf.repos.rowCount() == 1 and wf.repos.item(0, 3).text() == '0'
    r_field.add_item(items.Item(itemtype='gadget', id='F7', name='field'), valid_from='2026-11-02T00:00:00+00:00')
    r_field.save_metadata_libraries()
    wf.refresh()
    assert wf.repos.item(0, 3).text() == '1' and wf.files.item(0, 1).text() == 'lib/items/gadget/F7.yaml'
    assert wf.commit('') is None and 'message' in wf.status.text()
    assert wf.commit('field: F7') and 'committed' in wf.status.text()
    wf.refresh(fetch=True)
    assert wf.repos.item(0, 4).text() == '1'                 # one commit to push
    wf.push()
    assert 'pushed' in wf.status.text()
    # home: the Items window opens the git window; a pull changes the libraries and the tree
    items_window = iw.RedvyprItemsWidget(redvypr_instance=r_home)
    wh = items_window.open_git(prefer=backend)
    assert items_window.open_git() is wh
    seen = []
    wh.libraries_changed.connect(lambda: seen.append(True))
    wh.pull()
    assert 'fast-forward' in wh.status.text() and seen
    assert r_home.get_item('gadget/F7').name == 'field'
    assert 'gadget/F7' in [ref for _d, ref in _tree(items_window)]
    for w in (wf, wh, items_window):
        w.close()


def _tree(w):
    out = []

    def walk(node, depth):
        out.append((depth, node.text(0)))
        for i in range(node.childCount()):
            walk(node.child(i), depth + 1)
    for i in range(w.tree.topLevelItemCount()):
        walk(w.tree.topLevelItem(i), 0)
    return out


def test_git_window_without_repository(app, tmp_path):
    r = redvypr.Redvypr(hostname='gitwin_none')
    lib = tmp_path / 'plain' / 'inventory.yaml'
    lib.parent.mkdir()
    from redvypr import metadata_sources as ms
    ms.save_metadata_library(str(lib), {})
    if ig.find_repo(lib) is not None:
        pytest.skip('temporary folder inside a git repository')
    r.load_metadata_library(str(lib))
    w = gw.RedvyprItemGitWidget(r)
    assert w.repos.rowCount() == 0 and 'not in a git repository' in w.status.text()
    w.close()


def test_credentials_asked_once_and_stored(monkeypatch, tmp_path):
    # dulwich backend: an HTTPS remote rejecting without credentials, accepting the asked ones
    from dulwich import porcelain
    from dulwich.client import HTTPUnauthorized
    root = tmp_path / 'r'
    root.mkdir()
    porcelain.init(str(root))
    b = ig.DulwichBackend(str(root))
    monkeypatch.setattr(b, 'remote_url', lambda: 'https://git.example.org/x/inv.git')
    stored = {}
    monkeypatch.setattr(ig, 'get_credentials', lambda url: stored.get('cred'))
    monkeypatch.setattr(ig, 'store_credentials', lambda url, u, t: stored.__setitem__('cred', (u, t)))
    calls = []

    def remote_op(**kw):
        calls.append(kw)
        if kw.get('password') != 'good':
            raise HTTPUnauthorized('www-authenticate', 'https://git.example.org/x/inv.git')
        return 'ok'

    asked = []
    assert b._with_credentials(remote_op, lambda host: asked.append(host) or ('peter', 'good')) == 'ok'
    assert asked == ['git.example.org'] and stored['cred'] == ('peter', 'good')
    assert calls[0] == {} and calls[1] == {'username': 'peter', 'password': 'good'}
    # next time from the key store, no question
    asked.clear()
    assert b._with_credentials(remote_op, lambda host: asked.append(host)) == 'ok' and asked == []
    # rejected and cancelled
    stored['cred'] = ('peter', 'bad')
    with pytest.raises(ig.GitError, match='cancelled'):
        b._with_credentials(remote_op, lambda host: None)


@pytest.mark.parametrize('backend', BACKENDS)
def test_git_window_bundles(app, tmp_path, backend):
    home, _field = two_computers(tmp_path)
    r_home = redvypr.Redvypr(hostname='gitwin_bh')
    r_home.load_metadata_library(str(home / 'lib'))              # loaded first: new items go here
    r_home.load_metadata_library(str(home / 'inventory.yaml'))
    wh = gw.RedvyprItemGitWidget(r_home, prefer=backend)
    out = wh.export_bundle(str(tmp_path / 'b1.bundle'))
    assert out and 'bundle written' in wh.status.text()
    # field computer: new repository from the bundle
    r_field = redvypr.Redvypr(hostname='gitwin_bf')
    wf = gw.RedvyprItemGitWidget(r_field, prefer=backend)
    libs = wf.clone_bundle(out, str(tmp_path / 'fieldrepo'))
    assert [os.path.basename(p) for p in libs] == ['lib', 'inventory.yaml']      # order of home
    assert r_field.get_item('gadget/G2') is not None and wf.repos.rowCount() == 1
    r_field.add_item(items.Item(itemtype='gadget', id='F8', name='field'), valid_from='2026-11-03T00:00:00+00:00')
    wf.commit('field: F8')
    back = wf.export_bundle(str(tmp_path / 'b2.bundle'))
    res = wh.import_bundle(back)
    assert res.action == 'fast-forward' and r_home.get_item('gadget/F8').name == 'field'
    assert (tmp_path / 'fieldrepo' / 'lib' / 'items' / 'gadget' / 'F8.yaml').exists()
    for w in (wh, wf):
        w.close()


@pytest.mark.skipif(shutil.which('git') is None, reason='git not installed')
def test_push_progress_and_cancel(app, tmp_path):
    """Push runs in a thread: progress in the log, the GUI keeps working, cancel ends it."""
    def git(*args, cwd):
        subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True)

    server, work = tmp_path / 'server.git', tmp_path / 'work'
    git('init', '--bare', '-b', 'main', str(server), cwd=tmp_path)
    git('clone', str(server), str(work), cwd=tmp_path)
    for key, value in (('user.name', 't'), ('user.email', 't@example.org')):
        git('config', key, value, cwd=work)
    s = {}
    items.add_item(s, items.Item(itemtype='item', id='A'))
    ms.save_metadata_library(str(work / 'library'), s)
    git('add', '-A', cwd=work)
    git('commit', '-m', 'first', cwd=work)
    git('push', '-u', 'origin', 'main', cwd=work)
    (work / 'photo.bin').write_bytes(os.urandom(300000))
    git('add', '-A', cwd=work)
    git('commit', '-m', 'photo', cwd=work)
    r = redvypr.Redvypr(hostname='pushprogress')
    r.load_metadata_library(str(work / 'library'))
    w = RedvyprItemGitWidget(redvypr_instance=r, prefer='git')
    res = w.push()
    assert [x.action for x in res.values()] == ['pushed']
    log = w.log.toPlainText()
    assert 'Writing objects: 100%' in log and 'push: work: pushed' in log
    assert w.btn_push.isEnabled() and w.progress_widget.isHidden()

    # a push that hangs: the window processes events and Cancel ends it
    hook = work / '.git' / 'hooks' / 'pre-push'
    hook.write_text('#!/bin/sh\nsleep 60\n', newline='\n')
    hook.chmod(0o755)
    (work / 'note.txt').write_text('x')
    git('add', '-A', cwd=work)
    git('commit', '-m', 'second', cwd=work)
    seen = []
    QtCore.QTimer.singleShot(2000, lambda: (seen.append(w.btn_push.isEnabled()), w.cancel()))
    t0 = time.monotonic()
    res = w.push()
    assert time.monotonic() - t0 < 20 and seen == [False]
    assert 'cancelled' in w.status.text() and w.btn_push.isEnabled()


@pytest.mark.parametrize('backend', BACKENDS)
def test_repository_from_a_server(app, tmp_path, backend, monkeypatch):
    monkeypatch.chdir(tmp_path)
    home, _field = two_computers(tmp_path)
    r = redvypr.Redvypr(hostname='gitwin_clone', nogui=True)
    r.project = project.ProjectConfig(name='cruise', folder=str(tmp_path / 'cruise'))
    dialog = gw.CloneDialog(r)
    assert not dialog.ok.isEnabled()
    dialog.url.setText('https://server/group/sensors.git')
    assert dialog.ok.isEnabled() and dialog.values()[1] == str(tmp_path / 'cruise' / 'libraries' / 'sensors')
    dialog.folder.setText('own')
    dialog.url.setText('https://server/group/other.git')
    assert dialog.folder.text() == 'own'
    w = gw.RedvyprItemGitWidget(r, prefer=backend)
    target = tmp_path / 'cruise' / 'libraries' / 'home'
    libs = w.clone_url(str(home), str(target))
    assert str(target / 'lib') in libs and libs == r.metadata_libraries and w.repos.rowCount() == 1
    assert w.clone_url(str(home), str(target)) is None and 'not empty' in w.status.text()
    w.close()
