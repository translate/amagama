#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.

"""Read a Qt TS plural with no forms as untranslated, where Translate
Toolkit's reader can't; applied only while it needs it.

A numerus message's target is a multistring of its numerusform elements,
and with none (an empty or missing translation element) multistring([])
raises ValueError: its target, istranslated() and isfuzzy() fail, and so
did whatever read the file (#3815, #4244).
"""

from translate.misc.multistring import multistring
from translate.storage import ts2

_NO_FORMS = ('<TS version="2.1" language="af"><context><name>c</name>'
             '<message numerus="yes"><source>%n file(s)</source><translation/></message>'
             '<message numerus="yes"><source>%n dir(s)</source></message>'
             '</context></TS>')


def _reads_no_forms():
    try:
        for unit in ts2.tsfile.parsestring(_NO_FORMS.encode()).units:
            unit.target
    except ValueError:
        return False
    return True


def _patch(unit_class):
    target = unit_class.target

    def compat_target(self):
        if self.hasplural():
            node = self.xmlelement.find(self.namespaced("translation"))
            if node is None or node.find(self.namespaced("numerusform")) is None:
                return multistring("")
        return target.fget(self)

    unit_class.target = property(compat_target, target.fset, target.fdel, target.__doc__)


if not _reads_no_forms():
    _patch(ts2.tsunit)
