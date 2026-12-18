#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""How far a long fetch step has got (#4133)."""

import zipfile

from amagama.tests.test_updater import block, run, site  # noqa: F401 (fixtures)
from amagama.updater import progress


def test_progress(monkeypatch):
    """A line at most every INTERVAL seconds, none for a quick step, none
    for the last item."""
    now, said = [0.0], []
    monkeypatch.setattr(progress.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(progress, "say", said.append)
    counted = progress.Progress("kde", 5, "files compressed")
    counted(0)
    now[0] = progress.INTERVAL - 1
    counted(1)
    assert said == []
    now[0] = progress.INTERVAL
    counted(2)
    counted(3)
    now[0] = 2 * progress.INTERVAL
    counted(4)
    # Due again, but the last item says nothing: the block's own line follows.
    now[0] = 3 * progress.INTERVAL
    counted(5)
    assert said == ["kde: 2 of 5 files compressed", "kde: 4 of 5 files compressed"]


def test_block_progress(run, site, monkeypatch):  # noqa: F811
    """A block's per-language downloads and compression say how far they
    have got, named by the block."""
    monkeypatch.setattr(progress, "INTERVAL", 0)
    root, url = site
    (root / "TM").mkdir()
    for lang in ("af", "zu", "xh"):
        with zipfile.ZipFile(str(root / "TM" / ("%s.zip" % lang)), "w") as archive:
            archive.writestr("%s.tmx" % lang, "<tmx/>")
    result = run(block("tm", "tarballs", url=url + "/TM/{name}.zip",
                       names={"af": "af", "zu": "zu", "xh": "xh"}, files=["**/*.tmx"],
                       max_age_days=0, pause=0))
    assert result.exit_code == 0, result.output
    assert "tm: 1 of 3 languages fetched" in result.output
    assert "tm: 1 of 3 files compressed" in result.output
