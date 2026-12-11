"""Tests for ``update.py``.

Every test stubs the PyPI JSON endpoint (see ``conftest.PYPI_FIXTURE``), so
the suite is offline and does not change meaning when upstream releases.
"""

from __future__ import annotations

import json
import urllib.error
from typing import Never

import karva

import update
from tests.conftest import (
    PYPI_FIXTURE,
    PYPROJECT_TEMPLATE,
    README_TEMPLATE,
    CaptureFixture,
    Mirror,
)


def test_bumps_pyproject(*, mirror: Mirror) -> None:
    """Both the version and the dependency pin move to the latest release."""
    pyproject = mirror.pyproject
    assert mirror.sync(["update.py"], data=PYPI_FIXTURE) == 0
    text = pyproject.read_text()
    assert 'version = "2026.8.27.post2"' in text
    assert '"strict-kwargs==2026.8.27.post2"' in text


def test_bumps_readme_rev(*, mirror: Mirror) -> None:
    """Regression test for #6: the README example rev syncs with pyproject.

    This is the bug that left the documented ``rev:`` three months stale.
    """
    readme = mirror.readme
    assert mirror.sync(["update.py"], data=PYPI_FIXTURE) == 0
    assert "rev: 2026.8.27.post2  # pin to the latest release tag" in readme.read_text()
    assert "2026.8.16" not in readme.read_text()


def test_reports_changed(
    *,
    mirror: Mirror,
    capsys: CaptureFixture,
) -> None:
    """A bump prints ``changed=`` -- the string mirror.yml gates publishing on."""
    assert mirror.sync(["update.py"], data=PYPI_FIXTURE) == 0
    assert capsys.readouterr().out.strip() == "changed=2026.8.27.post2"


def test_reports_unchanged_when_in_sync(
    *,
    mirror: Mirror,
    capsys: CaptureFixture,
) -> None:
    """A second run is a no-op, so the workflow does not re-tag."""
    mirror.sync(["update.py"], data=PYPI_FIXTURE)
    capsys.readouterr()
    assert mirror.sync(["update.py"], data=PYPI_FIXTURE) == 0
    assert capsys.readouterr().out.strip() == "unchanged=2026.8.27.post2"


def test_explicit_version(*, mirror: Mirror) -> None:
    """An explicit argument pins that version rather than the latest."""
    pyproject = mirror.pyproject
    readme = mirror.readme
    assert mirror.sync(["update.py", "2026.8.24"], data=PYPI_FIXTURE) == 0
    assert 'version = "2026.8.24"' in pyproject.read_text()
    assert "rev: 2026.8.24" in readme.read_text()


def test_explicit_version_accepts_upstream_tag_form(*, mirror: Mirror) -> None:
    """``-post.N`` (upstream's git tag form) normalises to PyPI's ``.postN``."""
    pyproject = mirror.pyproject
    assert mirror.sync(["update.py", "2026.8.27-post.2"], data=PYPI_FIXTURE) == 0
    assert 'version = "2026.8.27.post2"' in pyproject.read_text()


def test_unknown_version_is_rejected(
    *,
    mirror: Mirror,
    capsys: CaptureFixture,
) -> None:
    """A version that is not on PyPI fails before anything is written."""
    pyproject = mirror.pyproject
    assert mirror.sync(["update.py", "1999.1.1"], data=PYPI_FIXTURE) == 1
    assert "is not on PyPI" in capsys.readouterr().err
    assert 'version = "2026.8.16"' in pyproject.read_text()


def test_refuses_explicitly_named_yanked_release(
    *,
    mirror: Mirror,
    capsys: CaptureFixture,
) -> None:
    """A yanked version is refused, with the reason PyPI gave."""
    pyproject = mirror.pyproject
    data = {
        "info": PYPI_FIXTURE["info"],
        "releases": {
            **PYPI_FIXTURE["releases"],
            "2026.9.1": [{"yanked": True, "yanked_reason": "broken wheel"}],
        },
    }
    assert mirror.sync(["update.py", "2026.9.1"], data=data) == 1
    error = capsys.readouterr().err
    assert "is yanked on PyPI" in error
    assert "broken wheel" in error
    assert 'version = "2026.8.16"' in pyproject.read_text()


def test_skips_yanked_latest_release(
    *,
    mirror: Mirror,
    capsys: CaptureFixture,
) -> None:
    """``info.version`` naming a yanked release falls back to the newest good one."""
    pyproject = mirror.pyproject
    data = {
        "info": {"version": "2026.9.1"},
        "releases": {
            **PYPI_FIXTURE["releases"],
            "2026.9.1": [{"yanked": True, "yanked_reason": "broken wheel"}],
        },
    }
    assert mirror.sync(["update.py"], data=data) == 0
    assert 'version = "2026.8.27.post2"' in pyproject.read_text()
    assert "skipping yanked release 2026.9.1" in capsys.readouterr().err


def test_release_with_no_files_is_skipped(
    *,
    mirror: Mirror,
) -> None:
    """A registered version with no uploaded files cannot be installed."""
    pyproject = mirror.pyproject
    data = {
        "info": {"version": "2026.9.1"},
        "releases": {**PYPI_FIXTURE["releases"], "2026.9.1": []},
    }
    assert mirror.sync(["update.py"], data=data) == 0
    assert 'version = "2026.8.27.post2"' in pyproject.read_text()


@karva.tags.parametrize(
    arg_names=("versions", "expected"),
    arg_values=[
        (["2026.8.16", "2026.12.1"], "2026.12.1"),
        (["2026.8.27", "2026.8.27.post2"], "2026.8.27.post2"),
        (["2026.8.27.post2", "2026.8.27.post10"], "2026.8.27.post10"),
        (["2025.12.31", "2026.1.1"], "2026.1.1"),
    ],
)
def test_version_ordering(*, versions: list[str], expected: str) -> None:
    """Calver is ordered numerically, not lexically.

    A string sort would put ``2026.12.1`` before ``2026.8.16`` and
    ``post10`` before ``post2``.
    """
    assert max(versions, key=update._version_key) == expected


def test_unparseable_version_is_skipped() -> None:
    """A version outside the documented calver scheme is not ranked."""
    with karva.raises(expected_exception=ValueError, match="unrecognised"):
        update._version_key("1.0.0rc1")


def test_verify_catches_version_line_that_stopped_matching(
    *,
    mirror: Mirror,
    capsys: CaptureFixture,
) -> None:
    """Regression test for #12.

    A reformatted ``version`` line makes the substitution a no-op. Without
    verification the script would report success having bumped nothing.
    """
    pyproject = mirror.pyproject
    pyproject.write_text(
        data=PYPROJECT_TEMPLATE.format(version="2026.8.16").replace(
            'version = "2026.8.16"',
            'version="2026.8.16"',
            count=1,
        ),
    )

    with karva.raises(expected_exception=SystemExit) as excinfo:
        mirror.sync(["update.py"], data=PYPI_FIXTURE)
    assert "sync did not apply cleanly" in str(object=excinfo.value)
    assert "expected '2026.8.27.post2'" in str(object=excinfo.value)


def test_verify_catches_dependency_pin_drift(*, mirror: Mirror) -> None:
    """A bumped version with an unbumped pin would ship a mismatched wheel."""
    pyproject = mirror.pyproject
    pyproject.write_text(
        data=PYPROJECT_TEMPLATE.format(version="2026.8.16").replace(
            '"strict-kwargs==2026.8.16"',
            '"strict-kwargs>=2026.8.16"',
            count=1,
        ),
    )

    with karva.raises(expected_exception=SystemExit) as excinfo:
        mirror.sync(["update.py"], data=PYPI_FIXTURE)
    assert "dependency pins" in str(object=excinfo.value)


def test_verify_catches_missing_readme_rev(*, mirror: Mirror) -> None:
    """A README whose example config lost its ``rev:`` line fails the run."""
    readme = mirror.readme
    readme.write_text(data="# strict-kwargs-pre-commit\n\nNo example here.\n")

    with karva.raises(expected_exception=SystemExit) as excinfo:
        mirror.sync(["update.py"], data=PYPI_FIXTURE)
    assert "no example config with a 'rev:' line" in str(object=excinfo.value)


def test_failed_verification_writes_nothing(*, mirror: Mirror) -> None:
    """A rejected sync leaves every file exactly as it was.

    Verification runs on the candidate strings, so a half-applied bump is
    never left on disk for the workflow to commit.
    """
    pyproject = mirror.pyproject
    readme = mirror.readme
    broken = PYPROJECT_TEMPLATE.format(version="2026.8.16").replace(
        'version = "2026.8.16"',
        'version="2026.8.16"',
        count=1,
    )
    pyproject.write_text(data=broken)
    readme_before = readme.read_text()

    with karva.raises(expected_exception=SystemExit):
        mirror.sync(["update.py"], data=PYPI_FIXTURE)

    assert pyproject.read_text() == broken
    assert readme.read_text() == readme_before
    assert "2026.8.16" in readme_before


def test_written_pyproject_is_still_valid_toml(*, mirror: Mirror) -> None:
    """The rewrite must not corrupt the file it edits with a regex."""
    pyproject = mirror.pyproject
    assert mirror.sync(["update.py"], data=PYPI_FIXTURE) == 0
    parsed = update.tomllib.loads(pyproject.read_text())
    assert parsed["project"]["version"] == "2026.8.27.post2"
    assert parsed["project"]["dependencies"] == ["strict-kwargs==2026.8.27.post2"]


def test_fetch_retries_transient_failures(
    *,
    capsys: CaptureFixture,
) -> None:
    """Regression test for #18: a blip retries instead of failing the cron."""
    attempts = []

    def flaky(*args: object, **kwargs: object) -> Never:
        attempts.append(1)
        if len(attempts) < 3:
            raise urllib.error.URLError(reason="connection reset")
        raise AssertionError("should not be reached in this test")

    slept: list[float] = []

    with karva.raises(expected_exception=AssertionError, match="should not be reached"):
        update._pypi(
            attempts=update.FETCH_ATTEMPTS, sleep=slept.append, open_response=flaky
        )

    assert len(attempts) == 3
    assert slept == [1, 2], "backoff should double between attempts"
    assert "retrying in 1s" in capsys.readouterr().err


def test_fetch_gives_up_after_the_last_attempt() -> None:
    """Persistent failure still raises rather than looping forever."""

    def always_fails(*args: object, **kwargs: object) -> Never:
        raise urllib.error.URLError(reason="down")

    with karva.raises(expected_exception=urllib.error.URLError):
        update._pypi(attempts=2, sleep=lambda _, /: None, open_response=always_fails)


def test_fetch_retries_malformed_json() -> None:
    """A truncated response is transient too, not a crash."""
    calls = []

    def bad_json(*args: object, **kwargs: object) -> Never:
        calls.append(1)
        raise json.JSONDecodeError(msg="truncated", doc="", pos=0)

    with karva.raises(expected_exception=json.JSONDecodeError):
        update._pypi(attempts=2, sleep=lambda _, /: None, open_response=bad_json)
    assert len(calls) == 2


@karva.tags.parametrize(
    arg_names="payload",
    arg_values=[
        [],
        {
            "info": {"version": "2026.8.27.post2"},
            "releases": {
                "2026.8.27.post2": [{"yanked": "no"}],
            },
        },
    ],
)
def test_main_rejects_unexpected_pypi_json(*, payload: object, mirror: Mirror) -> None:
    """The CLI rejects valid JSON which does not match PyPI's schema."""
    with karva.raises(
        expected_exception=ValueError,
        match="unexpected project response",
    ):
        mirror.sync(["update.py"], data=payload)


def test_rewrites_every_readme_rev(*, mirror: Mirror) -> None:
    """The README carries more than one example config; all of them sync.

    Rewriting only the first would leave the later examples pinning a stale
    version -- the same bug as #5, just further down the page.
    """
    readme = mirror.readme
    readme.write_text(
        data=README_TEMPLATE.format(version="2026.8.16")
        + "\n"
        + README_TEMPLATE.format(version="2026.8.16")
    )

    assert mirror.sync(["update.py"], data=PYPI_FIXTURE) == 0
    text = readme.read_text()
    assert text.count("rev: 2026.8.27.post2") == 2
    assert "2026.8.16" not in text


def test_verify_catches_a_stale_second_rev() -> None:
    """A candidate with one stale rev fails verification."""
    target = "2026.8.27.post2"
    with karva.raises(expected_exception=SystemExit) as excinfo:
        update._verify(
            target=target,
            pyproject=PYPROJECT_TEMPLATE.format(version=target),
            readme=README_TEMPLATE.format(version=target) + "\n    rev: 1999.1.1\n",
        )
    assert "still pin ['1999.1.1']" in str(object=excinfo.value)


def test_mirror_revision_rev_is_left_alone(*, mirror: Mirror) -> None:
    """A `-mirror.N` rev is newer than the bare version, so syncing keeps it.

    Rewriting it to the bare version would point the README back at an older
    tag -- the one without the mirror-only fix.
    """
    pyproject = mirror.pyproject
    readme = mirror.readme
    pyproject.write_text(data=PYPROJECT_TEMPLATE.format(version="2026.8.27.post2"))
    readme.write_text(data=README_TEMPLATE.format(version="2026.8.27.post2-mirror.1"))

    assert mirror.sync(["update.py"], data=PYPI_FIXTURE) == 0
    assert "rev: 2026.8.27.post2-mirror.1" in readme.read_text()


def test_mirror_revision_reports_unchanged(
    *, mirror: Mirror, capsys: CaptureFixture
) -> None:
    """The daily cron must stay quiet after a mirror-only re-release.

    Without this the sync would report `changed=` every single day and try to
    re-tag a version that is already published.
    """
    pyproject = mirror.pyproject
    readme = mirror.readme
    pyproject.write_text(data=PYPROJECT_TEMPLATE.format(version="2026.8.27.post2"))
    readme.write_text(data=README_TEMPLATE.format(version="2026.8.27.post2-mirror.1"))

    assert mirror.sync(["update.py"], data=PYPI_FIXTURE) == 0
    assert capsys.readouterr().out.strip() == "unchanged=2026.8.27.post2"


def test_mirror_revision_of_an_older_version_is_replaced(
    *,
    mirror: Mirror,
) -> None:
    """A mirror revision of a *superseded* version is still stale."""
    readme = mirror.readme
    readme.write_text(data=README_TEMPLATE.format(version="2026.8.16-mirror.1"))

    assert mirror.sync(["update.py"], data=PYPI_FIXTURE) == 0
    assert "rev: 2026.8.27.post2" in readme.read_text()
    assert "mirror.1" not in readme.read_text()


def test_verify_rejects_an_unrelated_mirror_revision() -> None:
    """`-mirror.N` is not a wildcard: it must still name the target version.

    Takes no fixture: `_verify` is pure, so the candidate contents are passed
    directly rather than staged on disk.
    """
    with karva.raises(expected_exception=SystemExit) as excinfo:
        update._verify(
            target="2026.8.27.post2",
            pyproject=PYPROJECT_TEMPLATE.format(version="2026.8.27.post2"),
            readme=README_TEMPLATE.format(version="1999.1.1-mirror.1"),
        )
    assert "still pin ['1999.1.1-mirror.1']" in str(object=excinfo.value)
