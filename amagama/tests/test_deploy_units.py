#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""amaGama's systemd units: sandboxed (#4086, the web app's #4098)."""

import os

import pytest

DEPLOY = os.path.join(os.path.dirname(__file__), os.pardir, os.pardir, "deploy")
UPDATER_UNITS = ["amagama-fetch", "amagama-update", "amagama-drop-old", "amagama-stats"]


def settings(name):
    """A unit's [Service] settings, each key's values in order."""
    found, section = {}, None
    with open(os.path.join(DEPLOY, name + ".service")) as f:
        text = f.read().replace("\\\n", " ")
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line
        elif section == "[Service]" and "=" in line and not line.startswith("#"):
            key, _, value = line.partition("=")
            found.setdefault(key, []).append(value)
    return found


@pytest.mark.parametrize("name", UPDATER_UNITS)
def test_updater_unit_sandboxed(name):
    unit = settings(name)
    yes = ["NoNewPrivileges", "ProtectHome", "PrivateTmp", "PrivateDevices",
           "ProtectKernelTunables", "ProtectKernelModules", "ProtectKernelLogs",
           "ProtectControlGroups", "ProtectClock", "ProtectHostname", "RestrictNamespaces",
           "RestrictRealtime", "RestrictSUIDSGID", "LockPersonality"]
    assert {key: unit.get(key) for key in yes} == {key: ["yes"] for key in yes}
    assert unit["ProtectSystem"] == ["strict"]
    assert unit["CapabilityBoundingSet"] == [""]
    # Only the cache is written, which holds the lock, the repositories and
    # the statistics the web app reads.
    assert unit["ReadWritePaths"] == ["/srv/amagama/cache"]
    assert unit["RuntimeDirectory"] == [name]
    assert "HOME=/run/%s" % name in unit["Environment"]
    assert unit["RestrictAddressFamilies"] == ["AF_UNIX AF_INET AF_INET6"]
    assert all(command.lstrip("-@:!").startswith("/srv/amagama/venv/bin/amagama-manage")
               or command.startswith("/usr/bin/flock") for command in unit["ExecStart"])


def test_web_unit_sandboxed():
    """The web app writes no file but its socket and an upload's temporary
    copy, so nothing is writable but its runtime directory and /tmp."""
    unit = settings("amagama.uwsgi")
    for key in ("NoNewPrivileges", "ProtectHome", "PrivateTmp", "PrivateDevices",
                "ProtectKernelTunables", "ProtectKernelModules", "ProtectKernelLogs",
                "ProtectControlGroups", "ProtectClock", "ProtectHostname", "RestrictNamespaces",
                "RestrictRealtime", "RestrictSUIDSGID", "LockPersonality"):
        assert unit.get(key) == ["yes"], key
    assert unit["ProtectSystem"] == ["strict"]
    assert unit["CapabilityBoundingSet"] == [""]
    assert "ReadWritePaths" not in unit
    assert unit["RuntimeDirectory"] == ["amagama"]
    assert unit["User"] == ["www-data"]
    assert unit["RestrictAddressFamilies"] == ["AF_UNIX AF_INET AF_INET6"]
