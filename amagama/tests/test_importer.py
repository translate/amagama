#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""Regression test for the importer() fingerprint (#3964).

The importer fingerprint must include all modules that can affect how
imported data is stored. This test verifies the actual importer()
function includes the root-level modules that affect stored data:
plurals.py, normalise.py, mojibake.py, licences.py.
(pruning.py is excluded as it only affects lookup filtering.)

Uses a temporary directory with monkeypatched __file__ to avoid
modifying actual source files. All file operations use binary I/O
to avoid line-ending normalization that would affect the fingerprint.
"""

import os
import shutil


from amagama.updater import pipeline


def test_importer_returns_valid_fingerprint():
    """The importer() function returns a valid SHA-256 hex digest."""
    fingerprint = pipeline.importer()

    assert isinstance(fingerprint, str)
    assert len(fingerprint) == 64
    assert all(c in "0123456789abcdef" for c in fingerprint)


def test_importer_is_deterministic():
    """The importer() function returns the same fingerprint on repeated calls."""
    first = pipeline.importer()
    second = pipeline.importer()
    assert first == second


def _setup_temp_source_tree(tmp_path, monkeypatch):
    """Create a temporary copy of the source tree and monkeypatch pipeline.__file__.

    Returns the path to the temporary amagama root directory.
    """
    # Find the real amagama root
    test_dir = os.path.dirname(os.path.abspath(__file__))
    real_amagama_root = os.path.dirname(test_dir)

    # Create temporary amagama root
    temp_amagama_root = tmp_path / "amagama"
    temp_amagama_root.mkdir()

    # Copy root-level .py files that importer() reads
    # normalise.py affects stored data; pruning.py only affects lookup filtering
    root_py_files = [
        "tmdb.py", "unit_checks.py", "poparser_compat.py",
        "plurals.py", "normalise.py", "mojibake.py", "licences.py",
    ]
    for name in root_py_files:
        src = os.path.join(real_amagama_root, name)
        dst = temp_amagama_root / name
        shutil.copy2(src, dst)

    # Copy updater/ directory
    real_updater = os.path.join(real_amagama_root, "updater")
    temp_updater = temp_amagama_root / "updater"
    shutil.copytree(real_updater, temp_updater)

    # Copy vendored/ directory
    real_vendored = os.path.join(real_amagama_root, "vendored")
    temp_vendored = temp_amagama_root / "vendored"
    shutil.copytree(real_vendored, temp_vendored)

    # Create the pipeline.py that importer() will find via __file__
    temp_pipeline = temp_updater / "pipeline.py"
    temp_pipeline.touch()  # Just needs to exist for path computation

    # Monkeypatch pipeline.__file__ so importer() uses our temp tree
    monkeypatch.setattr(pipeline, "__file__", str(temp_pipeline))

    return temp_amagama_root


def _modify_and_restore(module_path, comment, original_fingerprint):
    """Modify a file in binary mode, check fingerprint changes, then restore.

    Args:
        module_path: Path to the module file
        comment: Comment bytes to append
        original_fingerprint: Expected original fingerprint value
    """
    original_bytes = module_path.read_bytes()

    try:
        # Modify by appending comment in binary mode
        module_path.write_bytes(original_bytes + comment)

        changed = pipeline.importer()
        assert changed != original_fingerprint, (
            f"Fingerprint should change when {module_path.name} is modified"
        )

    finally:
        # Restore original bytes exactly
        module_path.write_bytes(original_bytes)

        restored = pipeline.importer()
        assert restored == original_fingerprint, (
            f"Fingerprint should match original after restoring {module_path.name}"
        )


def test_importer_includes_four_new_root_modules(tmp_path, monkeypatch):
    """The importer fingerprint changes when any of the four new root-level
    modules changes: plurals.py, normalise.py, mojibake.py, licences.py.

    This verifies the fix for issue #3964 where these modules were missing
    from the fingerprint. (pruning.py is excluded as it only affects
    lookup filtering, not what gets stored.)
    """
    temp_amagama_root = _setup_temp_source_tree(tmp_path, monkeypatch)

    original = pipeline.importer()

    # The four modules that should affect the fingerprint
    modules = [
        "plurals.py",
        "normalise.py",
        "mojibake.py",
        "licences.py",
    ]

    for module_name in modules:
        module_path = temp_amagama_root / module_name
        comment = f"\n# test for importer fingerprint: {module_name}\n".encode("utf-8")

        _modify_and_restore(module_path, comment, original)


def test_importer_includes_existing_root_modules(tmp_path, monkeypatch):
    """The importer fingerprint still changes when the originally-included
    root-level modules change: tmdb.py, unit_checks.py, poparser_compat.py.
    """
    temp_amagama_root = _setup_temp_source_tree(tmp_path, monkeypatch)

    original = pipeline.importer()

    existing_modules = [
        "tmdb.py",
        "unit_checks.py",
        "poparser_compat.py",
    ]

    for module_name in existing_modules:
        module_path = temp_amagama_root / module_name
        comment = f"\n# test for importer fingerprint: {module_name}\n".encode("utf-8")

        _modify_and_restore(module_path, comment, original)


def test_importer_includes_updater_modules(tmp_path, monkeypatch):
    """The importer fingerprint changes when updater/ modules change."""
    temp_amagama_root = _setup_temp_source_tree(tmp_path, monkeypatch)

    original = pipeline.importer()

    # Test a few representative updater modules
    updater_modules = [
        "updater/sources.py",
        "updater/formats.py",
        "updater/pipeline.py",
    ]

    for module_name in updater_modules:
        module_path = temp_amagama_root / module_name
        comment = f"\n# test for importer fingerprint: {module_name}\n".encode("utf-8")

        _modify_and_restore(module_path, comment, original)


def test_importer_includes_vendored_modules(tmp_path, monkeypatch):
    """The importer fingerprint changes when vendored/ modules change."""
    temp_amagama_root = _setup_temp_source_tree(tmp_path, monkeypatch)

    original = pipeline.importer()

    module_path = temp_amagama_root / "vendored" / "abstraction.py"
    comment = b"\n# test for importer fingerprint: vendored/abstraction.py\n"

    _modify_and_restore(module_path, comment, original)


def test_all_four_new_modules_exist():
    """Verify the four new modules exist in the codebase."""
    test_dir = os.path.dirname(os.path.abspath(__file__))
    amagama_root = os.path.dirname(test_dir)

    required_modules = [
        "plurals.py",
        "normalise.py",
        "mojibake.py",
        "licences.py",
    ]

    for module in required_modules:
        path = os.path.join(amagama_root, module)
        assert os.path.exists(path), f"Required module {module} does not exist at {path}"
        assert os.path.getsize(path) > 0, f"Required module {module} is empty"
