#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""A licence inferred from a licence file GitHub couldn't classify (#4053)."""

import pytest

from amagama.licences import Inferred, infer_licence

GPL2 = "\t\t    GNU GENERAL PUBLIC LICENSE\n\t\t       Version 2, June 1991\n\n"
GPL3 = ("                    GNU GENERAL PUBLIC LICENSE\n"
        "                       Version 3, 29 June 2007\n\n"
        " Copyright (C) 2007 Free Software Foundation, Inc. <https://fsf.org/>\n")
LGPL21 = "\t\t  GNU LESSER GENERAL PUBLIC LICENSE\n\t\t       Version 2.1, February 1999\n\n"
LGPL3 = "                   GNU LESSER GENERAL PUBLIC LICENSE\n" \
    "                       Version 3, 29 June 2007\n\n"
AGPL3 = "                    GNU AFFERO GENERAL PUBLIC LICENSE\n" \
    "                       Version 3, 19 November 2007\n\n"
# The GPL's appendix, whose example notice says "or later".
APPENDIX = ("            How to Apply These Terms to Your New Programs\n\n"
            "    This program is free software: you can redistribute it and/or modify\n"
            "    it under the terms of the GNU General Public License as published by\n"
            "    the Free Software Foundation, either version 3 of the License, or\n"
            "    (at your option) any later version.\n\n"
            "the library.  If this is what you want to do, use the GNU Lesser General\n"
            "Public License instead of this License.  But first, please read\n"
            "<https://www.gnu.org/licenses/why-not-lgpl.html>.\n")
MIT = ("Permission is hereby granted, free of charge, to any person obtaining a copy\n"
       "of this software and associated documentation files (the \"Software\"), to deal\n"
       "in the Software without restriction, including without limitation the rights\n"
       "to use, copy, modify, merge, publish, distribute, sublicense, and/or sell\n"
       "copies of the Software, and to permit persons to whom the Software is\n"
       "furnished to do so, subject to the following conditions:\n\n"
       "The above copyright notice and this permission notice shall be included in all\n"
       "copies or substantial portions of the Software.\n")
BSD = ("Redistribution and use in source and binary forms, with or without\n"
       "modification, are permitted provided that the following conditions are met:\n\n"
       "1. Redistributions of source code must retain the above copyright notice, this\n"
       "   list of conditions and the following disclaimer.\n\n"
       "2. Redistributions in binary form must reproduce the above copyright notice,\n"
       "   this list of conditions and the following disclaimer in the documentation\n"
       "   and/or other materials provided with the distribution.\n")
ENDORSE = ("\n3. Neither the name of the copyright holder nor the names of its\n"
           "   contributors may be used to endorse or promote products derived from\n"
           "   this software without specific prior written permission.\n")
ADVERTISING = ("\n3. All advertising materials mentioning features or use of this software\n"
               "   must display the following acknowledgement.\n")


@pytest.mark.parametrize("text, expected", [
    # The GNU licences by their title and dated version; -only unless the
    # file says "or later".
    (GPL3, "GPL-3.0-only"),
    (GPL2, "GPL-2.0-only"),
    (LGPL21, "LGPL-2.1-only"),
    (AGPL3, "AGPL-3.0-only"),
    ("GNU LIBRARY GENERAL PUBLIC LICENSE\n Version 2, June 1991\n", "LGPL-2.0-only"),
    # As markup, or commented.
    ("# GNU GENERAL PUBLIC LICENSE\n\n_Version 3, 29 June 2007_\n", "GPL-3.0-only"),
    # A GPL with an exception, as GitHub can't classify.
    ("In addition, as a special exception, the copyright holders give permission to\n"
     "link this program with the OpenSSL library.\n\n" + GPL2, "GPL-2.0-only"),
    # The project's own notice says which version, or "or later".
    ("This program is free software; you can redistribute it and/or modify it\n"
     "under the terms of the GNU General Public License version 3 as published\n"
     "by the Free Software Foundation.\n\n" + GPL3, "GPL-3.0-only"),
    ("Mixxx is free software; you can redistribute it and/or modify\n"
     "it under the terms of the GNU General Public License as published by\n"
     "the Free Software Foundation; either version 2 of the License, or\n"
     "(at your option) any later version.\n\n" + GPL2, "GPL-2.0-or-later"),
    # The appendix's example notice isn't the project's.
    (GPL3 + APPENDIX, "GPL-3.0-only"),
    (GPL3 + APPENDIX + "\nThis program is licensed GPLv3+ (see above)\n", "GPL-3.0-or-later"),
    (GPL3 + APPENDIX.split("the library.")[0], "GPL-3.0-only"),
    # The GPL's own "noncommercial distribution" isn't a non-commercial licence.
    (GPL2 + "(This alternative is allowed only for noncommercial distribution\n",
     "GPL-2.0-only"),
    # LGPL-3.0 is shipped with the GPL-3.0 it adds to.
    (LGPL3 + GPL3, "LGPL-3.0-only"),
    ("Mozilla Public License Version 2.0\n==================================\n", "MPL-2.0"),
    ("                                 Apache License\n"
     "                           Version 2.0, January 2004\n", "Apache-2.0"),
    ("Eclipse Public License - v 2.0\n", "EPL-2.0"),
    ("Boost Software License - Version 1.0 - August 17th, 2003\n", "BSL-1.0"),
    ("Copyright (c) 2020 Someone\n\n" + MIT, "MIT"),
    # A third party's MIT beside the project's is still MIT.
    (MIT + "\nlibfoo:\n" + MIT, "MIT"),
    (BSD, "BSD-2-Clause"),
    (BSD + ENDORSE, "BSD-3-Clause"),
    ("# " + BSD.replace("\n", "\n# "), "BSD-2-Clause"),
    ("Permission to use, copy, modify, and/or distribute this software for any\n"
     "purpose with or without fee is hereby granted, provided that the above\n"
     "copyright notice and this permission notice appear in all copies.\n", "ISC"),
    ("This is free and unencumbered software released into the public domain.\n",
     "Unlicense"),
])
def test_infer_licence(text, expected):
    found = infer_licence(text)
    assert found == expected
    assert isinstance(found, Inferred)


@pytest.mark.parametrize("text", [
    None, "",
    # Several licences.
    GPL2 + GPL3,
    GPL3 + MIT,
    LGPL21 + GPL2,
    BSD + "\nlibguess:\n" + BSD + ENDORSE,
    # Not the licence recognised: BSD-4-Clause, X11, the Commons Clause.
    BSD + ADVERTISING,
    MIT + "\nExcept as contained in this notice, the name of the X Consortium shall not\n",
    "\"Commons Clause\" License Condition v1.0\n\n"
    "                                 Apache License\n"
    "                           Version 2.0, January 2004\n",
    MIT + "\nArtwork: Creative Commons Attribution-NonCommercial 4.0\n",
    # GPL-3.0's preamble, not its title.
    "The GNU General Public License is a free, copyleft license for software.",
    # A permissive licence's text beside a GNU licence for the whole work or
    # a part (FontForge's, NetBird's, #4071).
    "FontForge is available as a whole under the terms of the GNU GPL, version\n"
    "3 or any later version. However, almost all of its parts are available\n"
    "under the revised BSD license.\n\n" + BSD + ENDORSE,
    "Those directories are licensed under the GNU Affero General Public License\n"
    "version 3.0 (AGPLv3).\n\n" + BSD + ENDORSE,
    MIT + "\nBundled: 7zip (LGPL)\n",
    MIT + "\nThe bundled parser is GPLv3.\n",
])
def test_infer_no_licence(text):
    assert infer_licence(text) is None

def test_infer_beside_general_public():
    """"The general public" names no licence: a permissive text beside it
    is still inferred (#4071)."""
    assert infer_licence(MIT + "\nMade freely available to the general public.\n") == "MIT"



@pytest.mark.parametrize("text, expected", [
    ("The qBittorrent source code is licensed under the GNU General Public License, "
     "version 2 or (at your option) any later version (GPLv2+).", "GPL-2.0-or-later"),
    ("This program is free software: you can redistribute it and/or modify\n"
     "it under the terms of the GNU General Public License as published by\n"
     "the Free Software Foundation, either version 3 of the License, or\n"
     "(at your option) any later version.\n\nYou should have received a copy of the\n"
     "GNU General Public License along with this program.", "GPL-3.0-or-later"),
    ("Licensed under the GNU GPL v3.", "GPL-3.0-only"),
    ("GNU Lesser General Public License v2.1 or later", "LGPL-2.1-or-later"),
    ("SPDX-License-Identifier: GPL-2.0-or-later\n", "GPL-2.0-or-later"),
    # An SPDX exception only adds a permission.
    ("SPDX-License-Identifier: GPL-2.0-or-later WITH Classpath-exception-2.0\n",
     "GPL-2.0-or-later"),
    ("SPDX-License-Identifier: GPL-2.0-only WITH Classpath-exception-2.0\n"
     "SPDX-License-Identifier: GPL-2.0-only\n", "GPL-2.0-only"),
    # Its words and its SPDX line agree.
    ("SPDX-License-Identifier: GPL-3.0-only\nLicensed under GPLv3.", "GPL-3.0-only"),
    ("Mozilla Public License 2.0", "MPL-2.0"),
    ("Licensed under the Apache License, Version 2.0 (the License).", "Apache-2.0"),
    ("MIT License\n\nCopyright (c) 2024 Someone", "MIT"),
    ("Licensed under the 3-clause BSD license.", "BSD-3-Clause"),
    # A choice for the whole work.
    ("Transmission can be redistributed and/or modified under the terms of\n"
     "the GNU GPLv2 (http://www.gnu.org/licenses/license-list.html#GPLv2),\n"
     "the GNU GPLv3 (http://www.gnu.org/licenses/license-list.html#GNUGPLv3),\n"
     "or any future license endorsed by Mnemosyne LLC.\n\n"
     "In addition, linking to and/or using OpenSSL is allowed.", "GPL-2.0-only OR GPL-3.0-only"),
    # An exception that only grants a permission leaves the licence named.
    ("Licensed under the GNU General Public License version 2.\n\nAs a special exception, the "
     "copyright holders give you permission to link this library with independent modules.",
     "GPL-2.0-only"),
    ("GPLv2+. In both cases, the following special exception is added:\n\nIn addition, as a "
     "special exception, the copyright holders give permission to link this program with "
     "OpenSSL. You must obey the GNU General Public License in all respects for all of the "
     "code used other than OpenSSL.", "GPL-2.0-or-later"),
    ("Licensed under the Apache License, Version 2.0 (the License); you may not use this file "
     "except in compliance with the License.", "Apache-2.0"),
    ("under the terms of the GNU General Public License as published by\n"
     "the Free Software Foundation, either version 2 or (at your option)\n"
     "version 3 of the License.", "GPL-2.0-only OR GPL-3.0-only"),
    ("Dual-licensed under MIT or Apache-2.0.", "MIT OR Apache-2.0"),
])
def test_notice(text, expected):
    """A licence file with no licence's text, only a notice naming one clearly."""
    assert infer_licence(text) == expected


@pytest.mark.parametrize("text", [
    # No version where versions matter.
    "Licensed under the GPL.",
    "BSD license",
    "See the GNU General Public License for more details.",
    "version 3 of the License, or (at your option) any later version.",
    # Different licences, not offered as a choice.
    "The source is GPLv2+. The binaries are GPLv3+.",
    "See COPYING.GPLv2 and COPYING.GPLv3.",
    "The code is GPLv3; the icons are CC-BY-SA 4.0.",
    "Licensed under GPLv3. Some plugins are distributed under the MIT License.",
    # A table of each part's licence, or a list (geany-plugins', #4071).
    "| Plugin | License |\n| ------ | ------- |\n| addons | GPL-2.0-or-later |\n"
    "| geanymacro | GPL-2.0-only |\n| markdown | GPL-2.0-or-later OR MIT |\n",
    "The plugins:\n- addons: GPLv2 or later\n- geanymacro: GPLv2\n",
    "The plugins:\n1. addons: GPLv2 or later\n2. geanymacro: GPLv2\n",
    "<table><tr><td>addons</td><td>GPLv2 or later</td></tr>"
    "<tr><td>geanymacro</td><td>GPLv2</td></tr></table>",
    "<ul><li>addons GPLv2 or later</li><li>geanymacro GPLv2</li></ul>",
    # An exception that isn't only a permission, or terms that restrict.
    "GPL-3.0-only with a special exception for the OpenSSL library.",
    "GPLv2.\n\nAs a special exception, you may link this program with OpenSSL, except that "
    "you must not distribute the result.",
    "Licensed under GPLv3. This software may not be used for commercial purposes.",
    # A permission, but parts licensed apart.
    "GPLv2+.\n\nIn addition, linking to OpenSSL is allowed.\n\n"
    "The icons are licensed under CC-BY-SA 4.0.",
    # SPDX lines that disagree, or with the words.
    "SPDX-License-Identifier: MIT\nSPDX-License-Identifier: GPL-2.0-only\n",
    "SPDX-License-Identifier: MIT\nLicensed under GPLv3.",
    "SPDX-License-Identifier: not-a-licence\n",
    "SPDX-License-Identifier: GPL-2.0-only WITH not-an-exception\n",
])
def test_notice_not_clear(text):
    assert infer_licence(text) is None
