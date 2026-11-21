"""Storage accounting keeps one metadata lookup per existing regular file."""

from collections import Counter
import os
from pathlib import Path

import pytest

from services import preservation as p


@pytest.mark.parametrize("file_count", [10, 1000])
def test_store_scan_reads_each_file_metadata_once(tmp_path, monkeypatch, file_count):
    directories = [tmp_path / "versions" / str(index) for index in range(5)]
    for directory in directories:
        directory.mkdir(parents=True)
    sizes = {}
    for index in range(file_count):
        path = directories[index % len(directories)] / f"object-{index}.bin"
        data = b"x" * (index % 31 + 1)
        path.write_bytes(data)
        sizes[str(path)] = len(data)

    metadata_calls, directory_scans = Counter(), Counter()
    original_stat, original_scandir = Path.stat, os.scandir

    class EntryProbe:
        def __init__(self, entry):
            self.entry = entry

        def __getattr__(self, name):
            return getattr(self.entry, name)

        def stat(self, *args, **kwargs):
            if self.entry.path in sizes:
                metadata_calls[self.entry.path] += 1
            return self.entry.stat(*args, **kwargs)

    class ScandirProbe:
        def __init__(self, path):
            directory_scans[os.fspath(path)] += 1
            self.entries = original_scandir(path)

        def __enter__(self):
            self.entries.__enter__()
            return self

        def __exit__(self, *args):
            return self.entries.__exit__(*args)

        def __iter__(self):
            return self

        def __next__(self):
            return EntryProbe(next(self.entries))

    def path_stat(path, *args, **kwargs):
        # Count Path-based lookups too, so reverting to is_file() + stat()
        # fails the same cost contract instead of escaping instrumentation.
        if str(path) in sizes:
            metadata_calls[str(path)] += 1
        return original_stat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", ScandirProbe)
        patch.setattr(Path, "stat", path_stat)
        used = p._store_bytes(tmp_path)

    assert used == sum(sizes.values())
    assert metadata_calls == Counter({path: 1 for path in sizes})
    assert directory_scans == Counter({
        str(path): 1 for path in [tmp_path, tmp_path / "versions", *directories]
    })
