from contextlib import contextmanager
from dataclasses import dataclass
import os
import tarfile
import tempfile
from typing import BinaryIO, Callable
import zipfile


DATA_EXTENSIONS = (".csv", ".parquet", ".xlsx")
ARCHIVE_EXTENSIONS = (".zip", ".tar.gz", ".tgz")


@dataclass(frozen=True)
class SourceFile:
    name: str
    stream: BinaryIO
    total_input_bytes: int
    progress: Callable[[], float]
    archived: bool = False

    @property
    def extension(self):
        return os.path.splitext(self.name)[1].lower()


def _is_data_file(name, extensions=DATA_EXTENSIONS):
    normalized = name.replace("\\", "/")
    base = normalized.rsplit("/", 1)[-1]
    return (
        base.lower().endswith(extensions)
        and not base.startswith(".")
        and "__MACOSX" not in normalized.split("/")
    )


def _folder_csv_paths(source_path, cancelled):
    for dirpath, dirnames, filenames in os.walk(source_path):
        if cancelled():
            return
        dirnames.sort()
        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            if _is_data_file(path, (".csv",)):
                yield path


def iter_sources(source_path, cancel_event=None, *, measure_progress=True):
    """Open one input at a time. The stream stays open until iteration advances."""
    cancelled = cancel_event.is_set if cancel_event is not None else lambda: False
    source_path = os.fspath(source_path)
    lower = source_path.lower()

    if os.path.isdir(source_path):
        paths = _folder_csv_paths(source_path, cancelled)
        if measure_progress:
            files = [(path, os.path.getsize(path)) for path in paths]
            total = sum(size for _, size in files)
        else:
            files = ((path, 0) for path in paths)
            total = 0
        completed = 0
        for path, size in files:
            if cancelled():
                return
            with open(path, "rb") as stream:
                yield SourceFile(
                    os.path.relpath(path, source_path), stream, total,
                    lambda: _percentage(completed + stream.tell(), total),
                )
            completed += size
        return

    if not lower.endswith((*DATA_EXTENSIONS, *ARCHIVE_EXTENSIONS)):
        raise ValueError("Select a CSV, Parquet, XLSX, ZIP, or TAR.GZ file.")

    total = os.path.getsize(source_path)
    with open(source_path, "rb") as raw:
        if lower.endswith(".zip"):
            with zipfile.ZipFile(raw) as archive:
                entries = (entry for entry in archive.infolist()
                           if not entry.is_dir() and _is_data_file(entry.filename))
                payload_size = 0
                if measure_progress:
                    entries = list(entries)
                    payload_size = sum(entry.file_size for entry in entries)
                completed = 0
                for entry in entries:
                    if cancelled():
                        return
                    with archive.open(entry) as stream:
                        yield SourceFile(
                            entry.filename, stream, total,
                            lambda: _percentage(completed + stream.tell(), payload_size),
                            archived=True,
                        )
                    completed += entry.file_size

        elif lower.endswith((".tar.gz", ".tgz")):
            with tarfile.open(fileobj=raw, mode="r|gz") as archive:
                for entry in archive:
                    if cancelled():
                        return
                    if entry.isfile() and _is_data_file(entry.name):
                        with archive.extractfile(entry) as stream:
                            yield SourceFile(
                                entry.name, stream, total,
                                lambda: _percentage(raw.tell(), total), archived=True,
                            )
                    archive.members.clear()

        elif not cancelled():
            yield SourceFile(os.path.basename(source_path), raw, total, lambda: _percentage(raw.tell(), total))


def _percentage(done, total):
    return min(99.9, 100 * done / max(total, 1))


@contextmanager
def seekable_input(source, cancel_event=None):
    """Stage archive members that require random access, using disk for larger inputs."""
    if not source.archived:
        yield source.stream
        return
    with tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024) as spool:
        while cancel_event is None or not cancel_event.is_set():
            block = source.stream.read(1024 * 1024)
            if not block:
                break
            spool.write(block)
        spool.seek(0)
        yield spool
