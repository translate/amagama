#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""How far a long fetch step has got, for the journal (#4133).

The fetch journal has one line per block when it ends; a step that runs for
tens of minutes (a release's language packs, a big checkout's compression)
looked the same as a stuck run. A step counts its items through Progress,
which says how far it has got at most every INTERVAL seconds: a step quicker
than that says nothing.
"""

import time

# Seconds between two lines of one step.
INTERVAL = 300


def say(message):
    """A line in the journal, as fetch_sources reports its blocks."""
    print(message, flush=True)


class Progress(object):
    """Counts a step's items, saying "label: done of total what" when
    INTERVAL seconds have passed since it started or last said so."""

    def __init__(self, label, total, what):
        self.label, self.total, self.what = label, total, what
        self.next = time.monotonic() + INTERVAL

    def __call__(self, done):
        now = time.monotonic()
        if now >= self.next and done < self.total:
            say("%s: %d of %d %s" % (self.label, done, self.total, self.what))
            self.next = now + INTERVAL
