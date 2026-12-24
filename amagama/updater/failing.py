#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""Fixes proposed for blocks whose fetches keep failing (#4228).

Each failing git block's repository is read again. Its files may be back;
a block a generator wrote may have moved, which its configuration, read
again, says; or its project removed the files, and the block can be kept
by hand, pinned to the last commit with them. What isn't fixed this way is
said, for a person to decide.
"""

import collections
import os
import tempfile
import time
import tomllib

from amagama.updater import discovery, generate, status, transifex
from amagama.updater.fetchers import COMMIT_SHA, FetchError, run_tool
from amagama.updater.generate import NOT_FOUND, normal_url
from amagama.updater.sources import sparse_patterns

# What a block read again may change: what it reads, not its name, licence
# or weight.
READS = ("files", "exclude", "sparse", "format", "template", "languages")

# How many of the commits that deleted a block's files are looked at.
DELETIONS = 5

# kind: "there" (its files are back: nothing to change), "moved" (settings
# are the block read again), "pin" (settings pin it to a commit), or None
# (nothing to propose). notes say why.
Proposal = collections.namedtuple("Proposal", "name kind notes settings")


def reader(generator):
    """A generated file's per-repository reader, from its generator command
    (commands.generator_of()): f(repositories, prefix, names=) giving
    (blocks, skipped), as its generator reads each repository; None for a
    generator that doesn't read repositories one by one (weblate_sources)."""
    if not generator:
        return None
    if generator[0] == "discover_sources" and generator[1:] and \
            generator[1] in discovery.SIGNALS:
        return discovery.SIGNALS[generator[1]]["blocks"]
    if generator[0] == "transifex_sources":
        return transifex.blocks
    return None


def last_commit_with(url, ref, masks, template=None, names=(), patterns=None):
    """The last commit of url's ref (None: its default branch) with a
    translation masks match (and template, if given), when its tip has
    none: the parent of a commit that deleted the files. None if there's
    none, or the repository or ref isn't there; FetchError if it couldn't
    be read. patterns are the paths to look for deletions in (git globs);
    the masks' by default."""
    patterns = patterns or sparse_patterns(masks, template)
    with tempfile.TemporaryDirectory() as tmp:
        directory = os.path.join(tmp, "repo")
        args = ["clone", "--quiet", "--filter=blob:none", "--no-checkout"]
        if ref:
            args += ["--branch", ref]
        try:
            run_tool("git", *(args + [url, directory]))
        except FetchError as e:
            if NOT_FOUND.search(str(e)):
                return None
            raise

        def git(*args):
            return run_tool("git", "-C", directory, *args, trusted=directory)
        # -m: a merge that deleted them too; each is checked below.
        deleted = git("log", "-m", "--no-renames", "--diff-filter=D", "--format=%H",
                      "-n", str(DELETIONS), "HEAD", "--",
                      *[":(glob)" + pattern for pattern in patterns]).split()
        for commit in deleted:
            paths = git("ls-tree", "-r", "--name-only", commit + "^").splitlines()
            if generate.matching(masks, paths, template, names=names):
                return git("rev-parse", commit + "^").strip()
    return None


def _reads(settings):
    return {key: settings[key] for key in READS if key in settings}


def propose(block, written, tree=generate.tree, reread=None, history=last_commit_with):
    """The Proposal for a failing git block, its settings as written
    (generate.written()). reread(block) gives the blocks its repository's
    configuration gives now, or None if its file has no reader."""
    settings = block.fetcher.settings
    url = block.mirror or settings["url"]
    try:
        problems = status.tree_problems(block, tree)
    except FetchError as e:
        return Proposal(block.name, None, ["repository not read: %s" % e], None)
    if not problems:
        return Proposal(block.name, "there", [], None)
    notes = list(problems)
    found = reread(block) if reread else None
    if found is not None:
        same = [other for other in found
                if normal_url(other.get("url") or "") == normal_url(settings["url"])]
        # A languages entry added by hand is kept, as a regeneration keeps it.
        same = generate.with_added_languages([dict(other, name=block.name) for other in same],
                                             {block.name: written})
        if len(same) == 1 and _reads(same[0]) != _reads(written):
            moved = {key: value for key, value in written.items() if key not in READS}
            moved.update(_reads(same[0]))
            # In the order a generator writes them.
            moved = {key: moved[key] for key in sorted(
                moved, key=lambda key: (list(same[0]) + list(written)).index(key))}
            return Proposal(block.name, "moved", notes + [
                "its configuration, read again, reads %s" % ", ".join(same[0]["files"])], moved)
        notes.append("its configuration, read again, gives %s" % (
            "no block for it" if not same else "the same block" if len(same) == 1
            else "%d blocks for it" % len(same)))
    # No translation left at the tip, the repository and ref there: removed?
    # Only a template gone, its translations kept, isn't (it may have moved).
    gone = [problem for problem in problems if problem.endswith(" matches nothing")]
    if COMMIT_SHA.match(settings.get("ref") or ""):
        # Already pinned: nothing is removed from a commit since.
        notes.append("pinned to a commit already")
    elif not problems[0].startswith("repository or ref") and \
            len(gone) == len(block.selection.mask_texts):
        try:
            commit = history(url, settings.get("ref"), block.selection.mask_texts,
                             block.template, block.languages, settings.get("sparse"))
        except FetchError as e:
            notes.append("history not read: %s" % e)
            commit = None
        if commit:
            return Proposal(block.name, "pin",
                            notes + ["its files were removed: the last commit with them is %s"
                                     % commit], dict(written, ref=commit))
        if commit is None and not notes[-1].startswith("history not read"):
            notes.append("no commit in its history removed them")
    return Proposal(block.name, None, notes, None)


def propose_all(blocks, names, readers=None, tree=generate.tree, history=last_commit_with,
                pause=1):
    """Proposals for the git blocks among loaded blocks named in names, in
    that order; readers maps a block's path to its reread(block). A name
    that isn't a git block gets a Proposal saying so."""
    by_name = {block.name: block for block in blocks}
    readers = readers or {}
    proposals = []
    for name in names:
        block = by_name.get(name)
        if block is None or block.source != "git":
            proposals.append(Proposal(name, None, [
                "not a git block" if block else "no block of that name"], None))
            continue
        if proposals:
            time.sleep(pause)
        written = _written(block)
        proposals.append(propose(block, written, tree, readers.get(block.path), history))
    return proposals


def _written(block):
    """block's settings as its file writes them, without the file's defaults."""
    with open(block.path, "rb") as f:
        entries = tomllib.load(f).get("block", [])
    return next(entry for entry in entries if entry.get("name") == block.name)


def _defaults(path):
    with open(path, "rb") as f:
        return tomllib.load(f).get("defaults", {})


def _span(lines, name):
    """(start, end) of the lines of the [[block]] named name, without the
    comments and blank lines after it, which belong to what follows."""
    starts = [index for index, line in enumerate(lines) if line.startswith("[")]
    for position, start in enumerate(starts):
        end = starts[position + 1] if position + 1 < len(starts) else len(lines)
        if lines[start] == "[[block]]" and 'name = "%s"' % name in lines[start + 1:end]:
            while end > start + 1 and (not lines[end - 1].strip()
                                       or lines[end - 1].startswith("#")):
                end -= 1
            return start, end
    raise ValueError("no block %s in the file" % name)


def _block_lines(settings, defaults):
    text = generate.toml([{key: value for key, value in settings.items()
                           if defaults.get(key) != value}], "")
    return text.strip("\n").splitlines()


def _replace(path, name, settings):
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    start, end = _span(lines, name)
    lines[start:end] = _block_lines(settings, _defaults(path)) if settings is not None else []
    # A block taken out leaves one blank line where it was, not two.
    while start < len(lines) and not lines[start].strip() and (
            start == 0 or not lines[start - 1].strip()):
        del lines[start]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines).rstrip("\n") + "\n")


PINNED = """\
# Kept by hand, pinned to the last commit with their files: their projects
# removed them (fix_failing, #4228).
"""


def apply(proposals, blocks, sources_path, generated):
    """Makes the moved and pin proposals' changes: a moved block is written
    again in its file; a pinned one gets its ref there, or, from a generated
    file (generated(path) says), is moved to sources_path with its file's
    defaults but its tags. The changed files' paths."""
    by_name = {block.name: block for block in blocks}
    changed = set()
    for proposal in proposals:
        if proposal.kind not in ("moved", "pin"):
            continue
        block = by_name[proposal.name]
        if proposal.kind == "moved" or not generated(block.path):
            _replace(block.path, block.name, proposal.settings)
            changed.add(block.path)
            continue
        # Its file's defaults, but not its tags: kept by hand, it's of the
        # hand-made tier, as the sources file's own default tags say.
        settings = {key: value for key, value in dict(_defaults(block.path),
                                                       **proposal.settings).items()
                    if key != "tags"}
        settings = {key: settings[key] for key in ["name"] + [key for key in settings
                                                              if key != "name"]}
        _replace(block.path, block.name, None)
        with open(sources_path, encoding="utf-8") as f:
            text = f.read().rstrip("\n")
        if PINNED not in text + "\n":
            text += "\n\n" + PINNED.rstrip("\n")
        text += "\n" + "\n".join(_block_lines(settings, _defaults(sources_path))) + "\n"
        with open(sources_path, "w", encoding="utf-8") as f:
            f.write(text)
        changed |= {block.path, sources_path}
    return sorted(changed)


KINDS = {"there": "its files are there now", "moved": "moved: written again from its configuration",
         "pin": "pinned to the last commit with its files", None: "nothing proposed"}


def report(proposals):
    """Markdown of the proposals, a line per block."""
    lines = ["Blocks failing to fetch, read again (#4228):", ""]
    lines += ["- `%s`: %s" % (proposal.name, "; ".join([KINDS[proposal.kind]] + proposal.notes))
              for proposal in proposals]
    return "\n".join(lines) + "\n"
