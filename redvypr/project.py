"""
Projects: a folder with a configuration and everything that belongs to it.

    2027-02_Baltic/
      redvypr.yaml      the configuration, its entry "project" makes the folder a project
      libraries/        metadata libraries, cruise.yaml is for the stations and events
      data/             databases and files of the writers
      maps/             background maps

A path within the folder is saved as "{project}/data/ctd.sqlite", all others as absolute ones, so the folder can
be moved or copied. While a project is open its folder is the working directory of redvypr: a relative path starts
there, also in devices which know nothing about projects.

A field of a device with json_schema_extra={PROJECT_FOLDER: 'data'} is a path (folder or file) that lies in this
folder of a project, as long as the user does not choose another one. {PROJECT_FILE: 'maps'} is for files the device
reads (a path or a list of paths): they are shown in the window "Files", see redvypr.project_files.
"""
import logging
import os
import sys
import typing

import pydantic
import yaml

logger = logging.getLogger('redvypr.project')

CONFIG = 'redvypr.yaml'
LIBRARIES, DATA, MAPS = 'libraries', 'data', 'maps'
FOLDERS = (LIBRARIES, DATA, MAPS)
CRUISE = f'{LIBRARIES}/cruise.yaml'             # library of a new project
CRUISE_TYPES = ('station', 'event')
PLACEHOLDER = '{project}'
PROJECT_FOLDER = 'project_folder'
PROJECT_FILE = 'project_file'


class ProjectConfig(pydantic.BaseModel):
    name: str = pydantic.Field(default='', description='Name of the project')
    # where it was opened, not saved
    folder: str = pydantic.Field(default='', exclude=True)
    file: str = pydantic.Field(default='', exclude=True)


# --- paths ---
def inside(path: str, folder: str) -> typing.Optional[str]:
    """The path relative to the folder with '/', None if it is not in it (or not absolute)."""
    if not folder or not os.path.isabs(path):
        return None
    try:
        relative = os.path.relpath(path, folder)
    except ValueError:                  # another drive
        return None
    relative = relative.replace(os.sep, '/')
    return None if relative == '..' or relative.startswith('../') else relative


def _strings(data, function):
    """A copy of a dumped configuration, function applied to all texts (not to keys)."""
    if type(data) is str:
        return function(data)
    if type(data) is dict:
        return {k: _strings(v, function) for k, v in data.items()}
    if type(data) in (list, tuple):
        return type(data)(_strings(v, function) for v in data)
    return data


def _without_metadata(config: dict, function) -> dict:
    return {k: v if k == 'metadata' else _strings(v, function) for k, v in config.items()}


def to_placeholders(config: dict, folder: str) -> dict:
    """The configuration with {project}/... for the paths within the folder."""
    def convert(text):
        relative = inside(text, folder)
        return text if relative is None else PLACEHOLDER if relative == '.' else f'{PLACEHOLDER}/{relative}'
    return _without_metadata(config, convert)


def from_placeholders(config: dict, folder: str) -> dict:
    """The configuration with absolute paths instead of {project}/..."""
    def convert(text):
        if text == PLACEHOLDER or text.startswith((PLACEHOLDER + '/', PLACEHOLDER + '\\')):
            return os.path.normpath(os.path.join(folder, text[len(PLACEHOLDER) + 1:].replace('\\', '/')))
        return text
    return _without_metadata(config, convert)


def to_absolute(config: dict, folder: str) -> dict:
    """The configuration with absolute paths for the relative ones of existing files, folder: where they start."""
    def convert(text):
        if not text or len(text) > 500 or '\n' in text or '\0' in text or os.path.isabs(text):
            return text
        path = os.path.join(folder, text)
        if os.path.isfile(path) or (('/' in text or os.sep in text) and text.strip('./\\') and os.path.isdir(path)):
            return os.path.normpath(path)
        return text
    return _without_metadata(config, convert)


def marked_fields(model, mark):
    """(model, name of the field, its folder in a project, default) of the marked fields, also of inner models."""
    if isinstance(model, pydantic.BaseModel):
        for name, field in type(model).model_fields.items():
            extra = field.json_schema_extra if isinstance(field.json_schema_extra, dict) else {}
            if extra.get(mark):
                yield model, name, extra[mark], field.default
            else:
                yield from marked_fields(getattr(model, name, None), mark)
    elif isinstance(model, (list, tuple)):
        for entry in model:
            yield from marked_fields(entry, mark)
    elif isinstance(model, dict):
        for entry in model.values():
            yield from marked_fields(entry, mark)


def use_project_folders(custom_config, folder: str):
    """Where the user chose no other folder the marked paths of a device go into the folders of the project."""
    for model, name, subfolder, default in marked_fields(custom_config, PROJECT_FOLDER):
        value = getattr(model, name)
        if value == default and isinstance(value, str) and not os.path.isabs(value):
            setattr(model, name, os.path.normpath(os.path.join(folder, subfolder, value)))


def for_new_project(custom_config, old_folder: typing.Optional[str], new_folder: str):
    """A copy of the configuration of a device for a new project: what it writes goes there, not into the old one."""
    if not isinstance(custom_config, pydantic.BaseModel):
        return custom_config
    custom_config = custom_config.model_copy(deep=True)
    use_project_folders(custom_config, new_folder)
    for model, name, _subfolder, _default in marked_fields(custom_config, PROJECT_FOLDER):
        value = getattr(model, name)
        relative = inside(value, old_folder) if old_folder and isinstance(value, str) else None
        if relative is not None:
            setattr(model, name, os.path.normpath(os.path.join(new_folder, relative)))
        elif isinstance(value, str) and value and not os.path.isabs(value):
            setattr(model, name, os.path.abspath(value))
    return custom_config


# --- files ---
def config_file(path) -> str:
    """The configuration of a path: a folder means the one in it."""
    path = os.path.abspath(str(path))
    return os.path.join(path, CONFIG) if os.path.isdir(path) else path


def is_project(path) -> bool:
    """True if the file (or the folder) is the configuration of a project."""
    try:
        with open(config_file(path)) as f:
            # only the top level is of interest, the devices can have any python objects
            root = yaml.compose(f, Loader=yaml.SafeLoader)
        return isinstance(root, yaml.MappingNode) and any(
            key.value == 'project' and isinstance(value, yaml.MappingNode) for key, value in root.value)
    except (OSError, ValueError, yaml.YAMLError):
        return False


def read(config: dict, file: str) -> dict:
    """The content of a configuration file; the one of a project gets its folder and absolute paths."""
    if not isinstance(config, dict) or not isinstance(config.get('project'), dict):
        return config
    file = os.path.abspath(file)
    folder = os.path.dirname(file)
    config = from_placeholders(config, folder)
    config['project'] = {**config['project'], 'folder': folder, 'file': file}
    return config


def to_save(config: dict, project: typing.Optional[ProjectConfig], file: str) -> dict:
    """
    A dumped configuration as it is written into file. One saved outside of the folder of its project is an ordinary
    configuration with absolute paths.
    """
    if project is None:
        return config
    if inside(os.path.dirname(os.path.abspath(file)), project.folder) == '.':
        return to_placeholders(config, project.folder)
    return to_absolute({**config, 'project': None}, project.folder)


def create_folders(folder: str):
    """The folders of a new project. FileExistsError if there is a configuration already."""
    if os.path.exists(os.path.join(folder, CONFIG)):
        raise FileExistsError(f'{folder} has a {CONFIG} already')
    for name in FOLDERS:
        os.makedirs(os.path.join(folder, name), exist_ok=True)


def enter(project: ProjectConfig):
    """Makes the folder of the project the working directory."""
    os.makedirs(os.path.join(project.folder, DATA), exist_ok=True)
    sys.path[:] = [os.path.abspath(p) for p in sys.path]      # '' is the working directory until now
    os.chdir(project.folder)
    logger.info(f'Project {project.name}: {project.folder}')


def start_command(file: str, hostname: typing.Optional[str] = None) -> typing.Tuple[list, dict]:
    """(arguments, environment) of a new redvypr with this configuration."""
    environment = dict(os.environ)
    if getattr(sys, 'frozen', False):
        command = [sys.executable]
    else:
        command = [sys.executable, '-m', 'redvypr.redvypr_main']
        package = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        environment['PYTHONPATH'] = os.pathsep.join(p for p in (package, environment.get('PYTHONPATH')) if p)
    return command + ['-c', file] + (['-hn', hostname] if hostname else []), environment
