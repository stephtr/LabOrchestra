"""A package older than its server says so, with the command that updates it; equal, newer and development versions say nothing."""

import logging
import threading

import laborchestra._versions as versions
from laborchestra._versions import outdated_message, parse, pep440


def test_versions_sort_as_releases_do():
    assert parse("0.1.0a2") == parse("0.1.0-alpha.2") < parse("0.1.0b1") < parse("0.1.0rc1") < parse("0.1.0") < parse("0.1.3") < parse("0.2.0")
    assert parse("dev") is None and pep440("0.1.0-alpha.2") == "0.1.0a2"


def test_an_older_package_is_told_how_to_update():
    message = outdated_message("0.1.4", package="0.1.3")
    assert message and 'pip install -U "laborchestra==0.1.4"' in message
    assert outdated_message("0.1.0-alpha.2", package="0.1.0a1") is not None
    for server, package in [("0.1.3", "0.1.3"), ("0.1.3", "0.1.4"), ("0.1.0-alpha.2", "0.1.0a2"), ("dev", "0.1.3"), (None, "0.1.3")]:
        assert outdated_message(server, package=package) is None, (server, package)


def test_it_warns_only_when_pypi_has_the_servers_version(monkeypatch, caplog):
    asked = []
    for published in (False, True):
        monkeypatch.setattr(versions, "_warned", False)
        with caplog.at_level(logging.WARNING, logger="laborchestra"):
            caplog.clear()
            versions.warn_if_outdated("99.0.0", published=lambda v, p=published: asked.append(v) or p)
            for thread in threading.enumerate():
                if thread.name == "laborchestra-version-check":
                    thread.join(5)
            assert bool(caplog.records) == published
    assert asked == ["99.0.0", "99.0.0"]
