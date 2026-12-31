"""
Attachments of items (photos, test reports, data sheets), design note
doc/source/design_items.rst, section "Sensors, calibrations and the sensor manager".

The files are copied into an attachment folder::

    <attachments>/<itemtype>/<id>/<uuid>/<file name>

(default: the folder ``attachments`` next to the first item library, e.g. in
the inventory repository; configuration ``item_attachments_path``). The item
lists them in its field ``attachments`` (one entry per file: uuid, file name,
description, size, sha256, time added), so the list has a history like every
field. Images get a small thumbnail beside them (write_thumbnail()), for the preview and
for repositories where the originals are not loaded. Large JPEG photos can be shrunk while
being copied (shrink_photo()).
"""

import datetime
import hashlib
import mimetypes
import os
import shutil
import typing
import uuid as uuidlib

import pydantic

import redvypr.items as ritems

DEFAULT_FOLDER = 'attachments'
PHOTO_MAX_SIZE = 2000      # pixels, longer side of a shrunk photo
PHOTO_QUALITY = 85         # JPEG quality of a shrunk photo
THUMBNAIL_SIZE = 400       # pixels, longer side of a thumbnail
THUMBNAIL_NAME = 'thumbnail.jpg'


class AttachmentMetadata(pydantic.BaseModel):
    """One attached file of an item."""
    model_config = pydantic.ConfigDict(extra='allow')
    attachment_uuid: str = pydantic.Field(default_factory=lambda: str(uuidlib.uuid4()))
    file_name: str
    description: typing.Optional[str] = None
    mime_type: str = 'application/octet-stream'
    file_size_bytes: int = 0
    sha256: str = ''
    added: typing.Optional[str] = None

    @pydantic.field_validator('attachment_uuid', mode='before')
    @classmethod
    def _uuid_text(cls, v):
        return str(v)


def sha256_of(path) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(65536), b''):
            h.update(block)
    return h.hexdigest()


def attachments_of(item: ritems.Item) -> typing.List[AttachmentMetadata]:
    """The attachments of an item (field attachments; entries that are no attachments are skipped)."""
    out = []
    for a in getattr(item, 'attachments', None) or []:
        try:
            out.append(a if isinstance(a, AttachmentMetadata) else
                       AttachmentMetadata.model_validate(a.model_dump(mode='json') if hasattr(a, 'model_dump') else a))
        except (pydantic.ValidationError, TypeError):
            continue
    return out


def attachment_dir(base: str, item: ritems.Item, attachment_uuid: str) -> str:
    return os.path.join(base, item.itemtype, item.id, str(attachment_uuid))


def attachment_path(base: str, item: ritems.Item, att: AttachmentMetadata) -> str:
    return os.path.join(attachment_dir(base, item, att.attachment_uuid), att.file_name)


def _as_field(atts: typing.List[AttachmentMetadata]) -> list:
    return [a.model_dump(exclude_none=True) for a in atts]


def shrink_photo(source_path: str, target_path: str, max_size: int = PHOTO_MAX_SIZE,
                 quality: int = PHOTO_QUALITY) -> bool:
    """
    Writes a smaller copy of a JPEG photo whose longer side exceeds max_size pixels. The
    orientation of the camera is applied to the pixels; the EXIF data (time, GPS, camera)
    are not copied. Returns False and writes nothing for every other file.
    """
    from PyQt6 import QtCore, QtGui

    reader = QtGui.QImageReader(source_path)
    reader.setDecideFormatFromContent(True)
    if bytes(reader.format()) != b'jpeg':
        return False
    size = reader.size()
    if max(size.width(), size.height()) <= max_size:
        return False
    reader.setAutoTransform(True)
    image = reader.read()
    if image.isNull():
        return False
    image = image.scaled(max_size, max_size, QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                         QtCore.Qt.TransformationMode.SmoothTransformation)
    writer = QtGui.QImageWriter(target_path, b'jpeg')
    writer.setQuality(quality)
    if not writer.write(image):
        raise OSError(f'{target_path}: {writer.errorString()}')
    return True


def read_image(path: str, max_size: int):
    """
    The image of a file, at most max_size pixels on the longer side, turned as the camera
    was held; None if the file is no readable image (PDF and SVG are not read).
    """
    from PyQt6 import QtCore, QtGui

    reader = QtGui.QImageReader(path)
    reader.setDecideFormatFromContent(True)
    if bytes(reader.format()) in (b'', b'pdf', b'svg', b'svgz') or not reader.canRead():
        return None
    size = reader.size()
    if size.isValid() and max(size.width(), size.height()) > max_size:
        reader.setScaledSize(size.scaled(max_size, max_size, QtCore.Qt.AspectRatioMode.KeepAspectRatio))
    reader.setAutoTransform(True)
    image = reader.read()
    return None if image.isNull() else image


def thumbnail_path(base: str, item: ritems.Item, att: AttachmentMetadata) -> str:
    name = THUMBNAIL_NAME
    if att.file_name.lower() == name:       # the attached file has this name itself
        name = 'thumbnail_small.jpg'
    return os.path.join(attachment_dir(base, item, att.attachment_uuid), name)


def write_thumbnail(source_path: str, target_path: str) -> bool:
    """A small JPEG of an image file; False (nothing written) for other files."""
    image = read_image(source_path, THUMBNAIL_SIZE)
    return image is not None and image.save(target_path, 'JPEG', PHOTO_QUALITY)


def preview_image(base: str, item: ritems.Item, att: AttachmentMetadata):
    """The thumbnail of an attachment, else made from the file (not stored); None if no image."""
    for path in (thumbnail_path(base, item, att), attachment_path(base, item, att)):
        if os.path.isfile(path):
            image = read_image(path, THUMBNAIL_SIZE)
            if image is not None:
                return image
    return None


def add_attachment(redvypr_instance, item: ritems.Item, source_path: str, base: str,
                   description: typing.Optional[str] = None, valid_from=None,
                   shrink: bool = False) -> AttachmentMetadata:
    """
    Copies a file into the attachment folder and adds it to the field attachments of the item.
    shrink: large JPEG photos are stored smaller (shrink_photo()), the source stays as it is.
    """
    if not os.path.isfile(source_path):
        raise FileNotFoundError(source_path)
    now = datetime.datetime.now(datetime.timezone.utc)
    att = AttachmentMetadata(
        file_name=os.path.basename(source_path), description=description or None,
        mime_type=mimetypes.guess_type(source_path)[0] or 'application/octet-stream',
        added=now.isoformat())
    target = attachment_dir(base, item, att.attachment_uuid)
    os.makedirs(target, exist_ok=True)
    path = os.path.join(target, att.file_name)
    if not (shrink and shrink_photo(source_path, path)):
        shutil.copy2(source_path, path)
    write_thumbnail(path, thumbnail_path(base, item, att))
    att.file_size_bytes = os.path.getsize(path)     # of the stored file
    att.sha256 = sha256_of(path)
    atts = attachments_of(item) + [att]
    redvypr_instance.add_item(item, valid_from=valid_from or now, fields={'attachments': _as_field(atts)})
    return att


def copy_attachment_files(source: ritems.Item, target: ritems.Item, base: str,
                          target_base: typing.Optional[str] = None) -> list:
    """
    Copies the files of all attachments of source into the folders of target and returns the
    entries for its field attachments. target_base: the attachment folder of target, if it
    is another one. A missing file raises; nothing is left behind then.
    """
    atts = attachments_of(source)
    for att in atts:
        if not os.path.isfile(attachment_path(base, source, att)):
            raise FileNotFoundError(f'file of the attachment {att.file_name} is missing')
    created = []
    try:
        for att in atts:
            folder = attachment_dir(target_base or base, target, att.attachment_uuid)
            if not os.path.exists(folder):
                created.append(folder)
            shutil.copytree(attachment_dir(base, source, att.attachment_uuid), folder, dirs_exist_ok=True)
    except Exception:
        for folder in created:
            shutil.rmtree(folder, ignore_errors=True)
        raise
    return _as_field(atts)


def remove_attachment(redvypr_instance, item: ritems.Item, attachment_uuid: str, base: str,
                      delete_file: bool = True, valid_from=None) -> bool:
    """Removes an attachment from the field attachments of the item (and its file)."""
    atts = attachments_of(item)
    keep = [a for a in atts if a.attachment_uuid != str(attachment_uuid)]
    if len(keep) == len(atts):
        return False
    if delete_file:
        folder = attachment_dir(base, item, attachment_uuid)
        if os.path.isdir(folder):
            shutil.rmtree(folder)
    when = valid_from or datetime.datetime.now(datetime.timezone.utc)
    redvypr_instance.add_item(item, valid_from=when, fields={'attachments': _as_field(keep)})
    return True
