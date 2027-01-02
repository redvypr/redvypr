"""Options of a new project: library, attachments, writers; the dialog and the command line."""
import os
import subprocess
import sys

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
import yaml
from PyQt6 import QtWidgets

import redvypr
from redvypr import events, item_attachments, item_git, items, project, redvypr_main
from redvypr import metadata_sources as ms
from redvypr.project import ProjectOptions
from redvypr.redvypr import merge_configuration
from redvypr.widgets import redvypr_project_widget as pw

T0 = '2026-11-01T00:00:00+00:00'
NO_GIT = not item_git.git_program_available()


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture(autouse=True)
def start_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, 'path', list(sys.path))
    (tmp_path / 'start').mkdir()
    monkeypatch.chdir(tmp_path / 'start')
    for who in ('AUTHOR', 'COMMITTER'):
        monkeypatch.setenv(f'GIT_{who}_NAME', 'test')
        monkeypatch.setenv(f'GIT_{who}_EMAIL', 'test@example.org')


@pytest.fixture
def r(app):
    return redvypr.Redvypr(hostname='ship', nogui=True)


def open_(file):
    return redvypr.Redvypr(config=merge_configuration(str(file)), hostname='ship', nogui=True)


def create(r, folder, **options):
    return open_(r.create_project(str(folder), use_current=False, options=ProjectOptions(**options)))


def relative(p, path):
    return project.inside(os.path.realpath(path), os.path.realpath(p.project.folder))


def attach(p, tmp_path, item):
    (tmp_path / 'note.txt').write_text('x')
    item_attachments.add_attachment(p, item, str(tmp_path / 'note.txt'), p.item_attachments_folder(item))


def event_with_file(p, tmp_path):
    item = events.create_now(p)
    attach(p, tmp_path, item)
    p.save_metadata_libraries()
    return item


@pytest.mark.parametrize('options, library, attachments, repositories', [
    ({}, 'project.yaml', 'libraries/attachments', []),
    ({'library': 'folder'}, 'project', 'libraries/attachments', []),
    ({'library': 'folder', 'attachments': 'library'}, 'project', 'libraries/project/attachments', []),
    ({'library': 'git', 'attachments': 'library'}, 'project', 'libraries/project/attachments', ['project']),
    ({'library': 'git', 'attachments': 'git'}, 'project', 'libraries/attachments', ['attachments', 'project']),
    ({'attachments': 'git'}, 'project.yaml', 'libraries/attachments', ['attachments'])])
def test_libraries(r, tmp_path, options, library, attachments, repositories):
    if repositories and NO_GIT:
        pytest.skip('git not installed')
    p = create(r, tmp_path / 'cruise', **options)
    assert [relative(p, x) for x in p.metadata_libraries] == [f'libraries/{library}']
    assert relative(p, p.item_attachments_folder()) == attachments and p.item_attachments_problem() is None
    found = [n for n in sorted(os.listdir('libraries')) if os.path.exists(f'libraries/{n}/.git')]
    assert found == repositories
    for name in found:
        backend = item_git.backend_for(f'libraries/{name}')
        assert backend.head() and not backend.status() and backend.branch() == 'main' and not backend.remote_url()
    event_with_file(p, tmp_path)
    assert os.path.isdir(f'{attachments}/event')
    for name in found:
        assert item_git.backend_for(f'libraries/{name}').status()
    assert len(events.of_redvypr(open_(tmp_path / 'cruise'))) == 1


@pytest.mark.skipif(NO_GIT, reason='git not installed')
def test_repositories_of_two_computers(r, tmp_path):
    """The first one makes the repositories and pushes, the second one clones them."""
    urls = []
    for name in ('library', 'attachments'):
        urls.append(str(tmp_path / 'server' / f'cruise_{name}.git'))
        subprocess.run(['git', 'init', '-q', '--bare', urls[-1]], check=True)
    one = create(r, tmp_path / 'one', library='git', library_url=urls[0], attachments='git', attachments_url=urls[1])
    event_with_file(one, tmp_path)
    for name in ('project', 'attachments'):
        backend = item_git.backend_for(f'libraries/{name}')
        backend.commit([backend.root], 'an event')
        assert backend.push().action
    os.chdir(tmp_path)
    two = create(r, tmp_path / 'two', library='server', library_url=urls[0], attachments='server', attachments_url=urls[1])
    # the library is for the events of the cruise, there is no other one
    assert [relative(two, x) for x in two.metadata_libraries] == ['libraries/cruise_library']
    item = two.list_items('event')[0]
    attachment = item_attachments.attachments_of(item)[0]
    path = item_attachments.attachment_path(two.item_attachments_folder(item), item, attachment)
    assert relative(two, path).startswith('libraries/cruise_attachments/') and os.path.exists(path)
    # only the library: redvypr knows that the attachments are missing
    os.chdir(tmp_path)
    three = create(r, tmp_path / 'three', library='server', library_url=urls[0])
    assert 'cloned' in three.item_attachments_problem(library=three.metadata_libraries[0])


def sensors_repository(tmp_path):
    folder = tmp_path / 'sensors'
    ms.create_metadata_library(str(folder))
    storage = {}
    items.add_item(storage, items.Item(itemtype='gadget', id='G1'), valid_from=T0)
    ms.save_metadata_library(str(folder), storage)
    item_git.init(str(folder))
    return str(folder)


@pytest.mark.skipif(NO_GIT, reason='git not installed')
def test_library_of_sensors_from_a_server(r, tmp_path):
    p = create(r, tmp_path / 'cruise', library='server', library_url=sensors_repository(tmp_path))
    assert [relative(p, x) for x in p.metadata_libraries] == ['libraries/project.yaml', 'libraries/sensors']
    event_with_file(p, tmp_path)
    assert p.library_of(p.list_items('event')[0].address) == p.metadata_libraries[0] and len(p.list_items('gadget')) == 1


@pytest.mark.skipif(NO_GIT, reason='git not installed')
def test_nothing_is_left_after_an_error(r, tmp_path):
    url = sensors_repository(tmp_path)
    (tmp_path / 'empty').mkdir()
    item_git.init(str(tmp_path / 'empty'))
    mine = tmp_path / 'mine'
    (mine / 'libraries').mkdir(parents=True)
    (mine / 'notes.txt').write_text('mine')
    for folder in (tmp_path / 'new', mine):
        for options in ({'library_url': str(tmp_path / 'missing')}, {'library_url': str(tmp_path / 'empty')},
                        {'library_url': url, 'attachments': 'server', 'attachments_url': str(tmp_path / 'missing')}):
            with pytest.raises(Exception):
                create(r, folder, library='server', **options)
    assert not (tmp_path / 'new').exists() and sorted(os.listdir(mine)) == ['libraries', 'notes.txt']
    assert not os.listdir(mine / 'libraries')
    # a folder that is a project already is not touched
    create(r, mine)
    before = sorted(os.listdir(mine / 'libraries'))
    with pytest.raises(FileExistsError):
        r.create_project(str(mine), use_current=False)
    assert sorted(os.listdir(mine / 'libraries')) == before and (mine / 'redvypr.yaml').exists()


def test_problems():
    for options in ({'attachments': 'library'}, {'attachments': 'server', 'attachments_url': 'https://server/a.git'},
                    {'library': 'server'}, {'library': 'git', 'library_url': 'https://me:secret@server/a.git'},
                    {'library_url': 'https://server/a.git'}):
        problem = ProjectOptions(**options).problem()
        assert problem and 'secret' not in problem
    assert not ProjectOptions(library='git').problem()


def test_writers(r, tmp_path):
    p = create(r, tmp_path / 'cruise', data=list(project.WRITERS))
    devices = [d['device'] for d in p.devices]
    assert [d.devicemodulename for d in devices] == [module for module, _subscribe in project.WRITERS.values()]
    by_name = {d.name: d for d in devices}
    assert os.path.normpath(by_name['sqlite_writer'].custom_config.database.filepath) == os.path.abspath('data/data.sqlite')
    for name in ('netcdf_writer', 'xlsx_writer', 'rawdata_writer'):
        assert by_name[name].custom_config.datafolder == os.path.abspath('data')
        assert '@' in [str(a) for a in by_name[name].subscribed_addresses]
    assert not any(d.autostart for d in devices)
    # taken over: not a second one
    file = p.create_project(str(tmp_path / 'next'), options=ProjectOptions(data=['sqlite']))
    assert len(open_(file).devices) == len(devices)


def test_attachments_beside_another_library(r, tmp_path):
    """A linked library without an inventory id: its files are found, although the library of the project comes first."""
    lab = redvypr.Redvypr(hostname='lab', nogui=True)
    (tmp_path / 'lab').mkdir()
    library = lab.create_metadata_library(str(tmp_path / 'lab' / 'sensors.yaml'))
    for name in ('G1', 'G2'):
        lab.add_item(items.Item(itemtype='gadget', id=name), valid_from=T0)
    attach(lab, tmp_path, next(i for i in lab.list_items('gadget') if i.id == 'G1'))
    lab.save_metadata_libraries()
    p = create(r, tmp_path / 'cruise')
    p.load_metadata_library(library)
    g1, g2 = sorted(p.list_items('gadget'), key=lambda i: i.id)
    assert p.item_attachments_folder(g1) == str(tmp_path / 'lab' / 'attachments')
    assert relative(p, p.item_attachments_folder(g2)) == 'libraries/attachments'


def test_dialog(app, tmp_path):
    dialog = pw.NewProjectDialog(folder=str(tmp_path), has_content=False)
    dialog.name.setText('cruise')
    assert dialog.options() == ProjectOptions(data=['sqlite'], events='database') and dialog.ok.isEnabled()
    dialog.library.choose('git')
    dialog.attachments.choose('library')
    dialog.library.address.setText('https://server/a.git')
    assert dialog.options().attachments == 'library' and dialog.options().library_url and dialog.ok.isEnabled()
    dialog.library.choose('file')               # does not fit any more
    assert dialog.options() == ProjectOptions(data=['sqlite'], events='database')
    dialog.library.choose('server')
    dialog.library.address.clear()
    assert not dialog.ok.isEnabled() and 'address' in dialog.info.text()
    dialog = pw.NewProjectDialog(folder=str(tmp_path), has_content=True)
    assert dialog.options().data == [] and dialog.options().events == 'library'
    dialog.use_current.setChecked(False)
    assert dialog.options().data == ['sqlite'] and dialog.options().events == 'database'
    dialog.data['sqlite'].setChecked(False)
    assert dialog.options().events == 'library'
    dialog.events.setCurrentIndex(0)            # needs the database
    assert dialog.options().data == ['sqlite'] and dialog.options().events == 'database'
    dialog.events.setCurrentIndex(1)
    assert dialog.options() == ProjectOptions(data=['sqlite'])


@pytest.mark.skipif(NO_GIT, reason='git not installed')
def test_clone_with_progress(app, r, tmp_path):
    url = sensors_repository(tmp_path)
    parent = QtWidgets.QWidget()
    file = r.create_project(str(tmp_path / 'cruise'), options=ProjectOptions(library='server', library_url=url),
                            clone=pw.Cloner(parent))
    assert os.path.exists(tmp_path / 'cruise' / 'libraries' / 'sensors' / '.git') and project.is_project(file)
    with pytest.raises(item_git.GitError):
        pw.Cloner(parent)(str(tmp_path / 'missing'), str(tmp_path / 'x'))


# --- command line ---
@pytest.fixture
def start(app, monkeypatch, capsys):
    """Runs redvypr with these arguments up to its window; returns the configuration and the folder of the window."""
    def run(*arguments):
        started = []

        def window(config, config_folder, **_kwargs):
            started.append((config, config_folder))
            raise SystemExit(0)
        monkeypatch.setattr(sys, 'argv', ['redvypr', *map(str, arguments)])
        monkeypatch.setattr(redvypr_main, 'redvyprMainWidget', window)
        monkeypatch.setattr(QtWidgets, 'QApplication', lambda _argv: app)
        with pytest.raises(SystemExit) as e:
            redvypr_main.redvypr_main()
        return started[0] if started else str(e.value.code) + capsys.readouterr().err
    return run


def modules(config):
    return [d.devicemodulename.split('.')[-1] for d in config.devices]


def test_command_line(start, tmp_path, start_folder):
    (tmp_path / 'start' / 'redvypr.yaml').write_text('devices:\n- devicemodulename: test_device\n')
    config, folder = start('--new_project', 'cruise')           # without the configuration that is here
    assert config.project.name == 'cruise' and modules(config) == ['sqlite_writer'] and folder == os.path.abspath('cruise')
    assert 'already' in start('--new_project', 'cruise')
    config, _folder = start('--new_project', 'b', '--library', 'folder', '--attachments', 'library', '--data', 'csv, raw')
    assert modules(config) == ['csv_writer', 'rawdata_writer'] and os.path.isdir('b/libraries/project/attachments')
    config, _folder = start('--new_project', 'c', '--data', 'none')
    assert modules(config) == []


def test_command_line_with_devices(start, tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(redvypr.Redvypr, 'start_device_thread', lambda self, device: started.append(device))
    config, _folder = start('--new_project', 'one', '-a', 'test_device,s', '-a', 'sqlite_writer', '-m', 'location:lab')
    assert modules(config) == ['test_device', 'sqlite_writer'] and config.devices[0].base_config.autostart
    assert 'lab' in open('one/redvypr.yaml').read()
    config, _folder = start('--new_project', 'two', '-c', 'one', '--data', 'sqlite,netcdf')
    assert modules(config) == ['test_device', 'sqlite_writer', 'netcdf_writer'] and config.project.name == 'two'
    assert config.devices[0].base_config.autostart and not started        # not while the project is made
    text = open(tmp_path / 'start' / 'two' / 'redvypr.yaml').read()
    assert '{project}/data/project.sqlite' in text and len(yaml.safe_load(text)['metadata_libraries']) == 2
    folder = str(tmp_path / 'start')
    start('--new_project', folder + '/three', '-c', folder + '/one', '--data', 'sqlite', '--events', 'library')
    text = open(tmp_path / 'start' / 'three' / 'redvypr.yaml').read()
    assert '{project}/data/data.sqlite' in text and len(yaml.safe_load(text)['metadata_libraries']) == 1


@pytest.mark.parametrize('arguments, text', [
    (['--data', 'sqlite'], 'only together with --new_project'),
    (['--new_project', 'x', '--data', 'sql'], 'sql is none of'),
    (['--new_project', 'x', '--data', 'csv', '--events', 'database'], 'need SQLite'),
    (['--new_project', 'x', '--library', 'flder'], 'no address'),
    (['--new_project', 'x', '--library_remote', 'https://server/a.git'], '--library git'),
    (['--new_project', 'x', '--attachments', 'library'], 'need a library'),
    (['--new_project', 'x', '--library', './missing/repository'], 'not created')])
def test_command_line_errors(start, arguments, text):
    assert text in start(*arguments) and not os.path.exists('x')
