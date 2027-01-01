"""git for the item libraries (redvypr.item_git): status and commit with the git program and dulwich."""

import os

import pytest
from dulwich import porcelain
from dulwich.repo import Repo

from redvypr import item_git as ig
from redvypr import items
from redvypr import metadata_sources as ms

T0 = '2026-11-01T00:00:00+00:00'
BACKENDS = ['dulwich'] + (['cli'] if ig.git_program_available() else [])


def make_repo(tmp_path):
    root = tmp_path / 'inventory'
    root.mkdir()
    porcelain.init(str(root))
    cfg = Repo(str(root)).get_config()
    cfg.set((b'user',), b'name', b'Test User')
    cfg.set((b'user',), b'email', b'test@example.org')
    cfg.write_to_path()
    (root / 'README.md').write_text('readme\n')
    s = {}
    items.add_item(s, items.Item(itemtype='gadget', id='G1', name='one'), valid_from=T0)
    ms.save_metadata_library(str(root / 'inventory.yaml'), s)
    s2 = {}
    items.add_item(s2, items.Item(itemtype='gadget', id='G2'), valid_from=T0)
    ms.save_metadata_library(str(root / 'lib'), s2)
    porcelain.add(str(root), paths=[str(root / 'README.md'), str(root / 'inventory.yaml'),
                                    str(root / 'lib' / 'redvypr_library.yaml'),
                                    str(root / 'lib' / 'items' / 'gadget' / 'G2.yaml')])
    porcelain.commit(str(root), message=b'start')
    return root


@pytest.mark.parametrize('backend', BACKENDS)
def test_status_and_commit_of_library_files(tmp_path, backend):
    root = make_repo(tmp_path)
    b = ig.backend_for(root / 'lib', prefer=backend)
    assert b is not None and b.root == str(root) and b.branch() in ('master', 'main')
    start = b.head()
    assert b.status() == []
    # changes: a modified file, a new file in the directory library, a deleted one, an unrelated file
    s = ms.read_library_storage(str(root / 'inventory.yaml'))
    items.add_item(s, items.Item(itemtype='gadget', id='G1', name='renamed'), valid_from='2026-11-05T00:00:00+00:00')
    ms.save_metadata_library(str(root / 'inventory.yaml'), s)
    s2 = ms.read_library_storage(str(root / 'lib'))
    items.add_item(s2, items.Item(itemtype='gadget', id='G3'), valid_from=T0)
    del s2[items.item_address('gadget', 'G2')]
    ms.save_metadata_library(str(root / 'lib'), s2)
    (root / 'notes.txt').write_text('not a library\n')
    paths = [root / 'inventory.yaml', root / 'lib']
    got = {(c.path, c.state) for c in b.status(paths)}
    assert got == {('inventory.yaml', 'modified'), ('lib/items/gadget/G3.yaml', 'untracked'),
                   ('lib/items/gadget/G2.yaml', 'deleted')}
    assert ('notes.txt', 'untracked') in {(c.path, c.state) for c in b.status()}
    sha = b.commit(paths, 'field changes')
    assert sha and sha != start
    assert b.status(paths) == []
    assert [(c.path, c.state) for c in b.status()] == [('notes.txt', 'untracked')]     # not committed
    log = [e.commit for e in Repo(str(root)).get_walker()]
    assert log[0].message.strip() == b'field changes' and log[0].author.startswith(b'Test User')
    assert b.commit(paths, 'nothing') is None


@pytest.mark.parametrize('backend', BACKENDS)
def test_commit_refused_with_other_staged_changes(tmp_path, backend):
    root = make_repo(tmp_path)
    b = ig.backend_for(root, prefer=backend)
    (root / 'README.md').write_text('changed\n')
    porcelain.add(str(root), paths=[str(root / 'README.md')])
    (root / 'inventory.yaml').write_text((root / 'inventory.yaml').read_text() + '\n')
    with pytest.raises(ig.GitError, match='README.md'):
        b.commit([root / 'inventory.yaml'], 'x')
    with pytest.raises(ig.GitError, match='message'):
        b.commit([root / 'inventory.yaml'], ' ')


def test_no_repository(tmp_path):
    assert ig.find_repo(tmp_path) is None or not str(ig.find_repo(tmp_path)).startswith(str(tmp_path))
    plain = tmp_path / 'plain'
    plain.mkdir()
    if ig.find_repo(plain) is None:
        assert ig.backend_for(plain) is None
    assert ig.group_by_repo([plain / 'x.yaml']) == {} or ig.find_repo(plain) is not None


@pytest.mark.parametrize('backend', BACKENDS)
def test_redvypr_commits_the_item_files(tmp_path, backend):
    import redvypr
    root = make_repo(tmp_path)
    r = redvypr.Redvypr(hostname='gitcommit')
    r.load_metadata_library(str(root / 'inventory.yaml'))
    r.load_metadata_library(str(root / 'lib'))
    assert all(st == [] for _b, st in r.item_git_status(prefer=backend).values())
    r.add_item(items.Item(itemtype='gadget', id='G9', name='new in the field'), valid_from=T0)
    (root / 'notes.txt').write_text('unrelated\n')
    res = r.item_git_commit('new gadget G9', prefer=backend)
    assert list(res) == [str(root)] and res[str(root)]
    backend_obj = ig.backend_for(root, prefer=backend)
    assert [c.path for c in backend_obj.status()] == ['notes.txt']
    assert str(root / 'inventory.yaml') in r.item_git_paths()


# --- pull and push ---------------------------------------------------------------------------

def two_computers(tmp_path):
    """A server repository and two clones (home and field) with a library file each."""
    server = str(tmp_path / 'server.git')
    porcelain.init(server, bare=True)
    home = make_repo(tmp_path)
    cfg = Repo(str(home)).get_config()
    cfg.set((b'remote', b'origin'), b'url', server.encode())
    cfg.set((b'remote', b'origin'), b'fetch', b'+refs/heads/*:refs/remotes/origin/*')
    cfg.write_to_path()
    branch = porcelain.active_branch(Repo(str(home)))
    porcelain.push(str(home), 'origin', b'refs/heads/' + branch + b':refs/heads/' + branch,
                   outstream=__import__('io').BytesIO(), errstream=__import__('io').BytesIO())
    field = tmp_path / 'field'
    porcelain.clone(server, str(field), errstream=__import__('io').BytesIO())
    cfg = Repo(str(field)).get_config()
    cfg.set((b'user',), b'name', b'Field User')
    cfg.set((b'user',), b'email', b'field@example.org')
    cfg.write_to_path()
    return home, field


def change_item(repo_root, item_id, name, when='2026-11-05T00:00:00+00:00'):
    s = ms.read_library_storage(str(repo_root / 'lib'))
    items.add_item(s, items.Item(itemtype='gadget', id=item_id, name=name), valid_from=when)
    ms.save_metadata_library(str(repo_root / 'lib'), s)


@pytest.mark.parametrize('backend', BACKENDS)
def test_push_and_pull(tmp_path, backend):
    home, field = two_computers(tmp_path)
    bh, bf = ig.backend_for(home, prefer=backend), ig.backend_for(field, prefer=backend)
    assert bh.pull().action == 'up to date' and bh.push().action == 'nothing to push'
    # field: new item, commit, push; home: fast-forward
    change_item(field, 'F1', 'from the field')
    bf.commit([field / 'lib'], 'field: F1')
    res = bf.push()
    assert res.action == 'pushed' and res.ahead == 1
    res = bh.pull()
    assert res.action == 'fast-forward' and res.behind == 1 and res.changed
    assert (home / 'lib' / 'items' / 'gadget' / 'F1.yaml').exists()
    # both sides new commits in different files: push refused, pull merges, then push
    change_item(home, 'H2', 'at home')
    bh.commit([home / 'lib'], 'home: H2')
    bh.push()
    change_item(field, 'F2', 'field again')
    bf.commit([field / 'lib'], 'field: F2')
    with pytest.raises(ig.GitError, match='pull first'):
        bf.push()
    res = bf.pull()
    assert res.action == 'merged' and res.ahead == 1 and res.behind == 1
    assert (field / 'lib' / 'items' / 'gadget' / 'H2.yaml').exists()
    assert bf.push().action == 'pushed'
    assert bh.pull().changed and (home / 'lib' / 'items' / 'gadget' / 'F2.yaml').exists()


@pytest.mark.parametrize('backend', BACKENDS)
def test_pull_needs_clean_tree_and_stops_at_conflicts(tmp_path, backend):
    home, field = two_computers(tmp_path)
    bh, bf = ig.backend_for(home, prefer=backend), ig.backend_for(field, prefer=backend)
    change_item(field, 'G2', 'field name')
    with pytest.raises(ig.GitError, match='commit first'):
        bf.pull()
    bf.commit([field / 'lib'], 'field: G2 renamed')
    change_item(home, 'G2', 'home name')
    bh.commit([home / 'lib'], 'home: G2 renamed')
    bh.push()
    before = bf.head()
    with pytest.raises(ig.GitError, match='(?i)nothing changed'):
        bf.pull()
    assert bf.head() == before and bf.status() == []          # as before the pull
    text = (field / 'lib' / 'items' / 'gadget' / 'G2.yaml').read_text()
    assert 'field name' in text and '<<<<' not in text


def test_credentials_are_asked_and_stored(monkeypatch):
    stored = {}

    class FakeCred:
        def __init__(self, u, p):
            self.username, self.password = u, p

    import keyring
    monkeypatch.setattr(keyring, 'get_credential',
                        lambda service, user: FakeCred(*stored[service]) if service in stored else None)
    monkeypatch.setattr(keyring, 'set_password', lambda service, user, pw: stored.__setitem__(service, (user, pw)))
    url = 'https://gitlab.example.org/group/inventory.git'
    assert ig.get_credentials(url) is None
    ig.store_credentials(url, 'peter', 'tok')
    assert ig.get_credentials(url) == ('peter', 'tok') and 'redvypr-git:gitlab.example.org' in stored


@pytest.mark.parametrize('backend', BACKENDS)
def test_redvypr_pull_reloads_and_push(tmp_path, backend):
    import redvypr
    home, field = two_computers(tmp_path)
    r_field = redvypr.Redvypr(hostname='field')
    r_field.load_metadata_library(str(field / 'lib'))
    r_home = redvypr.Redvypr(hostname='home')
    r_home.load_metadata_library(str(home / 'lib'))
    # in the field: rename G2, delete nothing; commit and push from redvypr
    r_field.add_item(items.Item(itemtype='gadget', id='G2', name='renamed in the field'),
                     valid_from='2026-11-06T00:00:00+00:00')
    assert all(r_field.item_git_commit('field: G2 renamed', prefer=backend).values())
    res = r_field.item_git_push(prefer=backend)
    assert [x.action for x in res.values()] == ['pushed']
    # at home: pull brings it in, the library is loaded again
    assert r_home.get_item('gadget/G2').name is None
    res = r_home.item_git_pull(prefer=backend)
    assert [x.action for x in res.values()] == ['fast-forward']
    assert r_home.get_item('gadget/G2').name == 'renamed in the field'
    # an item deleted elsewhere disappears after the pull (reload removes the old entries)
    s = ms.read_library_storage(str(field / 'lib'))
    del s[items.item_address('gadget', 'G2')]
    ms.save_metadata_library(str(field / 'lib'), s)
    ig.backend_for(field, prefer=backend).commit([field / 'lib'], 'G2 removed')
    ig.backend_for(field, prefer=backend).push()
    r_home.item_git_pull(prefer=backend)
    assert r_home.get_item('gadget/G2') is None
    # a new item (new file) does not stop a pull; a changed existing item not committed does
    r_home.add_item(items.Item(itemtype='gadget', id='H9'), valid_from=T0)
    assert not isinstance(list(r_home.item_git_pull(prefer=backend).values())[0], ig.GitError)
    r_home.load_metadata_library(str(home / 'inventory.yaml'))
    r_home.add_item(items.Item(itemtype='gadget', id='G1', name='changed, not committed'),
                    valid_from='2026-11-07T00:00:00+00:00')
    res = r_home.item_git_pull(prefer=backend)
    assert isinstance(list(res.values())[0], ig.GitError) and 'commit first' in str(list(res.values())[0])


@pytest.mark.parametrize('backend', BACKENDS)
def test_merge_of_one_file_changed_at_two_places(tmp_path, backend):
    # a single file library: home changes G1 (first item), the field adds an item at the end
    home, field = two_computers(tmp_path)
    bh, bf = ig.backend_for(home, prefer=backend), ig.backend_for(field, prefer=backend)
    s = ms.read_library_storage(str(home / 'inventory.yaml'))
    items.add_item(s, items.Item(itemtype='gadget', id='G1', name='home'), valid_from='2026-11-05T00:00:00+00:00')
    ms.save_metadata_library(str(home / 'inventory.yaml'), s)
    bh.commit([home / 'inventory.yaml'], 'home: G1')
    bh.push()
    s = ms.read_library_storage(str(field / 'inventory.yaml'))
    items.add_item(s, items.Item(itemtype='gadget', id='Z9', name='field'), valid_from=T0)
    ms.save_metadata_library(str(field / 'inventory.yaml'), s)
    bf.commit([field / 'inventory.yaml'], 'field: Z9')
    res = bf.pull()
    assert res.action == 'merged'
    merged = ms.read_library_storage(str(field / 'inventory.yaml'))
    assert items.get_item(merged, 'gadget/G1', at_time='2026-11-10T00:00:00+00:00').name == 'home'
    assert items.get_item(merged, 'gadget/Z9', at_time='2026-11-10T00:00:00+00:00') is not None
    assert '<<<<' not in (field / 'inventory.yaml').read_text()


@pytest.mark.parametrize('backend', BACKENDS)
def test_push_into_an_empty_repository(tmp_path, backend):
    """The server has no branch yet: the commits are pushed (not "nothing to push")."""
    from dulwich import porcelain
    server, work = str(tmp_path / 'server.git'), tmp_path / 'work'
    porcelain.init(server, bare=True).close()
    repo = porcelain.init(str(work))
    branch = porcelain.active_branch(repo)
    config = repo.get_config()
    config.set((b'user',), b'name', b't')
    config.set((b'user',), b'email', b't@example.org')
    config.set((b'remote', b'origin'), b'url', server.encode())
    config.set((b'remote', b'origin'), b'fetch', b'+refs/heads/*:refs/remotes/origin/*')
    config.set((b'branch', branch), b'remote', b'origin')
    config.set((b'branch', branch), b'merge', b'refs/heads/' + branch)
    config.write_to_path()
    (work / 'a.txt').write_text('a')
    porcelain.add(repo, paths=[str(work / 'a.txt')])
    porcelain.commit(repo, message=b'first', author=b't <t@example.org>', committer=b't <t@example.org>')
    repo.close()
    b = ig.backend_for(str(work), prefer=backend)
    assert b.ahead_behind() == (1, 0)
    assert b.pull().action == 'up to date'
    assert b.push().action == 'pushed'
    other = porcelain.open_repo(server)
    assert other.refs[b'refs/heads/' + branch].decode() == b.head()
    other.close()
    assert b.ahead_behind() == (0, 0)
    assert b.push().action == 'nothing to push'


def test_repository_name():
    for url in ('https://server/group/sensors.git', 'git@server:group/sensors.git', 'https://server/sensors/', 'C:\\x\\sensors'):
        assert ig.repository_name(url) == 'sensors'
    assert ig.repository_name('') == ''


@pytest.mark.parametrize('backend', BACKENDS)
def test_clone(tmp_path, backend):
    root = make_repo(tmp_path)
    reports = []
    target = tmp_path / 'project' / 'libraries' / 'inventory'
    b = ig.clone(str(root), str(target), prefer=backend, monitor=ig.Monitor(lambda *a: reports.append(a)))
    assert b.name == ('git' if backend == 'cli' else 'dulwich') and b.root == str(target)
    assert b.head() == ig.backend_for(root).head() and b.status() == [] and b.remote_url()
    assert [os.path.basename(p) for p in ms.find_libraries(target)] == ['inventory.yaml', 'lib']
    # a later pull works
    (root / 'README.md').write_text('new\n')
    porcelain.add(str(root), paths=[str(root / 'README.md')])
    porcelain.commit(str(root), message=b'second')
    assert b.pull().action == 'fast-forward' and (target / 'README.md').read_text() == 'new\n'
    with pytest.raises(ig.GitError, match='not empty'):
        ig.clone(str(root), str(target), prefer=backend)
    assert (target / 'README.md').exists()


@pytest.mark.parametrize('backend', BACKENDS)
def test_clone_which_fails_leaves_nothing(tmp_path, backend):
    empty = tmp_path / 'empty'
    empty.mkdir()
    for target in (tmp_path / 'new', empty):
        with pytest.raises(ig.GitError):
            ig.clone(str(tmp_path / 'missing'), str(target), prefer=backend)
    assert os.listdir(tmp_path) == ['empty'] and os.listdir(empty) == []
    for url in ('', '--upload-pack=x', 'https://me:secret@server/x.git'):
        with pytest.raises(ig.GitError) as e:
            ig.clone(url, str(tmp_path / 'new'), prefer=backend)
        assert 'secret' not in str(e.value)


@pytest.mark.parametrize('backend', BACKENDS)
def test_init_and_push(tmp_path, backend, monkeypatch):
    for who in ('AUTHOR', 'COMMITTER'):
        monkeypatch.setenv(f'GIT_{who}_NAME', 'test')
        monkeypatch.setenv(f'GIT_{who}_EMAIL', 'test@example.org')
    server = tmp_path / 'server.git'
    server.mkdir()
    porcelain.init(str(server), bare=True)
    library = tmp_path / 'library'
    ms.create_metadata_library(str(library))
    b = ig.init(str(library), str(server), 'first', prefer=backend)
    assert b.branch() == 'main' and b.head() and b.status() == [] and b.remote_url() == str(server)
    assert b.ahead_behind(fetch=False) == (1, 0) and b.push().action
    other = ig.clone(str(server), str(tmp_path / 'other'), prefer=backend)
    # also if the default branch of the server is another one (master), which does not exist
    assert other.branch() == 'main' and other.head() == b.head() and other.status() == []
    assert ms.libraries_in(other.root) == [other.root]
    with pytest.raises(ig.GitError, match='already'):
        ig.init(str(library), prefer=backend)
