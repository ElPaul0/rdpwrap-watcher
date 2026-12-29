"""Checks for ini matching, merging, and manual-file names."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from rdpwrap_watcher.scheduler import _write_runner
from rdpwrap_watcher.watcher import (
    MARK_FAIL,
    MARK_OK,
    candidate_bytes,
    decode_ini,
    failed_pr_sha,
    has_section,
    ini_supports,
    is_marked,
    list_pending_ini,
    mark_manual_file,
    merge_sections,
    pr_trace_name,
    remember_failed_pr,
    should_notify_unsupported,
    _unsupported_message,
)

VERSION = "10.0.26100.9818"

BASE = """[Main]
Updated=2026-10-07

[PatchCodes]
nop=90

[10.0.19041.1]
SingleUserPatch.x64=1

[10.0.19041.1-SLInit]
bServerSku=1
"""

PARTIAL = f"""[{VERSION}]
SingleUserPatch.x64=1

[{VERSION}-SLInit]
bInitialized=1
"""

FULL = BASE + "\n" + PARTIAL


class IniMatchTests(unittest.TestCase):
    def test_both_sections_required(self) -> None:
        self.assertTrue(ini_supports(FULL, VERSION))
        self.assertFalse(ini_supports(BASE, VERSION))
        self.assertFalse(ini_supports(f"[{VERSION}]\nSingleUserPatch.x64=1\n", VERSION))

    def test_comment_is_not_a_section(self) -> None:
        text = BASE + f"\n; [{VERSION}]\n"
        self.assertFalse(has_section(text, VERSION))

    def test_partial_is_merged_onto_seba(self) -> None:
        merged = merge_sections(BASE, PARTIAL, VERSION)
        self.assertIsNotNone(merged)
        assert merged is not None
        self.assertTrue(ini_supports(merged, VERSION))
        self.assertTrue(has_section(merged, "PatchCodes"))
        self.assertIn("bServerSku=1", merged)

    def test_full_file_is_kept_as_bytes(self) -> None:
        raw = FULL.encode("utf-8")
        self.assertEqual(candidate_bytes(BASE.encode("utf-8"), raw, VERSION), raw)

    def test_partial_file_is_merged(self) -> None:
        payload = candidate_bytes(BASE.encode("cp1252"), PARTIAL.encode("utf-8"), VERSION)
        self.assertIsNotNone(payload)
        assert payload is not None
        text = decode_ini(payload)
        self.assertTrue(ini_supports(text, VERSION))
        self.assertTrue(has_section(text, "Main"))

    def test_partial_is_ignored_when_base_already_has_the_version(self) -> None:
        self.assertIsNone(candidate_bytes(FULL.encode("utf-8"), PARTIAL.encode("utf-8"), VERSION))


class ManualFileTests(unittest.TestCase):
    def test_marked_files_are_skipped_and_renamed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            pending = folder / "found.ini"
            pending.write_text(FULL, encoding="utf-8")
            (folder / f"{MARK_OK}old.ini").write_text("x", encoding="utf-8")
            (folder / "notes.txt").write_text("x", encoding="utf-8")

            self.assertEqual([path.name for path in list_pending_ini(folder)], ["found.ini"])
            self.assertTrue(is_marked(f"{MARK_FAIL}found.ini"))

            renamed = mark_manual_file(pending, MARK_OK)
            self.assertEqual(renamed.name, f"{MARK_OK}found.ini")
            self.assertEqual(list_pending_ini(folder), [])

    def test_runner_keeps_scheduled_default_and_adds_help_and_notify(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            script = _write_runner(Path(tmp)).read_text(encoding="utf-8")
        self.assertIn("run --scheduled", script)
        self.assertIn('if /I "%~1"=="-h" goto :help', script)
        self.assertIn('if /I "%~1"=="notify" goto :notify', script)
        self.assertIn("run-watcher.bat notify [message]", script)

    def test_scheduled_notification_is_sent_once_per_version(self) -> None:
        self.assertTrue(should_notify_unsupported(False, VERSION, VERSION))
        self.assertTrue(should_notify_unsupported(True, None, VERSION))
        self.assertFalse(should_notify_unsupported(True, VERSION, VERSION))
        self.assertTrue(should_notify_unsupported(True, "10.0.26100.1", VERSION))


class PullRequestTraceTests(unittest.TestCase):
    def test_failed_pr_is_remembered_by_head_sha(self) -> None:
        state: dict = {}
        remember_failed_pr(state, 729, "abc123", "port closed")
        self.assertEqual(failed_pr_sha(state, 729), "abc123")
        self.assertIsNone(failed_pr_sha(state, 716))

    def test_pr_trace_uses_stable_file_name(self) -> None:
        self.assertEqual(pr_trace_name(729), "PR-729.ini")

    def test_unsupported_message_lists_tested_prs(self) -> None:
        message = _unsupported_message(
            "version missing",
            "- PR #729: Add version",
            [],
            None,
            ["- PR #729: failed, previous ini restored ((échec) PR-729.ini)"],
        )
        self.assertIn("Pull requests tested:", message)
        self.assertIn("PR #729: failed", message)


if __name__ == "__main__":
    unittest.main()
