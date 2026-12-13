"""CI Gate G-05: Canonical Zero-PII whole-release-set gate via PrivacyGuard (RG-01)."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from rsi_control.privacy_guard import PrivacyGuard, decode_auditable_slice_candidates


REPO_ROOT = Path(__file__).resolve().parents[3]

SCAN_TARGETS: tuple[str, ...] = (
    "packages/rsi",
    "rsi",
    "docs/rsi",
    "scorers",
    "benchmarks",
    "CONTEXT.md",
    "docs/adr",
    "tests/rsi",
)

EXCLUDED_REL_PATHS: frozenset[str] = frozenset(
    {
        "skills/codebase-design/references/eval-cases.json",
    }
)

EXEMPT_BINARY_REL_PATHS: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ReleasePiiViolation:
    """Zero-PII-safe violation record carrying ONLY opaque file_sha256 prefix and channel:category."""

    file_sha256: str
    category: str

    def format_safe(self) -> str:
        return f"file_sha256:{self.file_sha256[:12]} {self.category}"


def _extract_category(violation_tag: str) -> str:
    """Strip any matched payload suffix (e.g. email domain) so ONLY channel:category is reported."""
    parts = violation_tag.split(":")
    return ":".join(parts[:2]) if len(parts) >= 2 else violation_tag


def audit_file_with_privacy_guard(
    path: Path,
    *,
    rel_path: str,
    guard: PrivacyGuard | None = None,
) -> list[ReleasePiiViolation]:
    """Audit rel_path independently, symlink target without dereferencing, and UTF-16/UTF-8 text contents.

    Returns opaque redacted (file_sha256, channel:category) violations without leaking
    raw filenames, relative paths, symlink targets, or matched PII substrings.
    """
    if rel_path in EXCLUDED_REL_PATHS:
        return []

    active_guard = guard or PrivacyGuard()
    categories: set[str] = set()

    # 1. Audit relative file path / filename independently BEFORE checking symlink or binary content
    path_result = active_guard.audit_payload(rel_path)
    if not path_result.ok:
        for tag in path_result.violations:
            categories.add(_extract_category(tag))

    # 2. If entry is a symlink (live OR dangling), NEVER dereference it — audit os.readlink() target
    if os.path.islink(path):
        link_target = os.readlink(path)
        target_bytes = link_target.encode("utf-8", errors="surrogateescape")
        file_sha256 = hashlib.sha256(
            rel_path.encode("utf-8") + b"\x00symlink\x00" + target_bytes
        ).hexdigest()
        safe_target_text = target_bytes.decode("utf-8", errors="replace")
        link_result = active_guard.audit_payload(safe_target_text)
        if not link_result.ok:
            for tag in link_result.violations:
                categories.add(_extract_category(tag))
        return [ReleasePiiViolation(file_sha256=file_sha256, category=cat) for cat in sorted(categories)]

    # 3. Regular file: decode all plausible UTF-8 (including NUL-padded/split-multibyte) and UTF-16 LE/BE candidates
    raw = path.read_bytes()
    file_sha256 = hashlib.sha256(rel_path.encode("utf-8") + b"\x00" + raw).hexdigest()
    candidates = decode_auditable_slice_candidates(raw)
    if len(raw) > 0 and not candidates:
        if rel_path not in EXEMPT_BINARY_REL_PATHS:
            categories.add("content:unauditable_content")
    else:
        for candidate_text in candidates:
            content_result = active_guard.audit_payload(candidate_text)
            if not content_result.ok:
                for tag in content_result.violations:
                    categories.add(_extract_category(tag))

    return [ReleasePiiViolation(file_sha256=file_sha256, category=cat) for cat in sorted(categories)]


def _iter_git_release_files(
    repo_root: Path = REPO_ROOT,
    targets: tuple[str, ...] = SCAN_TARGETS,
) -> list[tuple[str, Path]]:
    """Enumerate ALL tracked + untracked non-ignored release-set files regardless of extension."""
    tracked_raw = subprocess.run(
        ["git", "-C", str(repo_root), "ls-files", "-z", "--", *targets],
        check=True,
        capture_output=True,
    ).stdout
    untracked_raw = subprocess.run(
        ["git", "-C", str(repo_root), "ls-files", "--others", "--exclude-standard", "-z", "--", *targets],
        check=True,
        capture_output=True,
    ).stdout

    rel_paths = sorted(
        {
            entry
            for raw_chunk in (tracked_raw, untracked_raw)
            for entry in raw_chunk.decode("utf-8").split("\0")
            if entry
        }
    )

    files: list[tuple[str, Path]] = []
    for rel in rel_paths:
        if rel in EXCLUDED_REL_PATHS:
            continue
        full_path = repo_root / rel
        if not os.path.islink(full_path) and not full_path.is_file():
            continue
        files.append((rel, full_path))
    return files


def audit_release_set(
    repo_root: Path = REPO_ROOT,
    *,
    targets: tuple[str, ...] = SCAN_TARGETS,
) -> list[ReleasePiiViolation]:
    """Audit all tracked + untracked non-ignored release-set files using canonical PrivacyGuard."""
    guard = PrivacyGuard()
    violations: list[ReleasePiiViolation] = []
    for rel, path in _iter_git_release_files(repo_root, targets=targets):
        violations.extend(audit_file_with_privacy_guard(path, rel_path=rel, guard=guard))
    return violations


class TestG05ZeroPiiReleaseSet(unittest.TestCase):
    def test_release_set_contains_zero_pii(self) -> None:
        files = _iter_git_release_files(REPO_ROOT, targets=SCAN_TARGETS)
        self.assertTrue(files, "Expected tracked/untracked release-set files to audit for Zero-PII")
        # Confirm .jsonl fixtures are actually covered by the release-set enumeration
        self.assertTrue(
            any(rel.endswith(".jsonl") for rel, _ in files),
            "Expected .jsonl trace fixtures to be included in G-05 scan",
        )

        violations = audit_release_set(REPO_ROOT, targets=SCAN_TARGETS)
        self.assertEqual(
            violations,
            [],
            "\n".join(v.format_safe() for v in violations),
        )

    def test_g05_audit_helper_fails_closed_on_synthetic_pii_and_hides_paths_and_substrings(self) -> None:
        synthetic_mac = "/Us" + "ers/synthetic_alice/secrets.txt"
        synthetic_email = "alice@" + "corp.invalid"
        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "leak.jsonl"
            sample.write_text(
                f'{{"path": "{synthetic_mac}", "contact": "{synthetic_email}"}}\n',
                encoding="utf-8",
            )
            violations = audit_file_with_privacy_guard(sample, rel_path="tmp/leak.jsonl")
            self.assertTrue(violations, "G-05 audit helper must detect synthetic PII")
            categories = {v.category for v in violations}
            self.assertTrue(any("home_path_mac" in c for c in categories), f"Unexpected categories: {categories}")
            self.assertTrue(any("email_domain" in c for c in categories), f"Unexpected categories: {categories}")

            # Verify formatted output NEVER leaks raw relative paths or matched PII substrings
            rendered = "\n".join(v.format_safe() for v in violations)
            self.assertIn("file_sha256:", rendered)
            self.assertNotIn("tmp/leak.jsonl", rendered)
            self.assertNotIn("synthetic_alice", rendered)
            self.assertNotIn("corp.invalid", rendered)

    def test_g05_rejects_identifying_filename_without_leaking_filename_and_scans_extensionless_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            repo_dir.mkdir()
            subprocess.run(["git", "init", str(repo_dir)], check=True, capture_output=True, text=True)

            # (a) Clean content but identifying filename MUST fail G-05 without leaking the filename
            pii_filename = "report_" + "alice@" + "contoso.com" + ".txt"
            identifying_file = repo_dir / pii_filename
            identifying_file.write_text("Clean summary with zero PII in content.\n", encoding="utf-8")

            fn_violations = audit_release_set(repo_dir, targets=(pii_filename,))
            self.assertTrue(fn_violations, "G-05 must fail on identifying filename even when content is clean")
            self.assertTrue(any("email_domain" in v.category for v in fn_violations))
            fn_rendered = "\n".join(v.format_safe() for v in fn_violations)
            self.assertIn("file_sha256:", fn_rendered)
            self.assertNotIn(pii_filename, fn_rendered)
            self.assertNotIn("alice", fn_rendered)
            self.assertNotIn("contoso", fn_rendered)

            # (b) Extensionless text file (README_NOTES) containing PII MUST be scanned and fail G-05
            extless_file = repo_dir / "README_NOTES"
            extless_file.write_text("Notes from /us" + "ers/bob/private_notes\n", encoding="utf-8")

            extless_violations = audit_release_set(repo_dir, targets=("README_NOTES",))
            self.assertTrue(extless_violations, "G-05 must scan extensionless text files")
            self.assertTrue(any("home_path_mac" in v.category for v in extless_violations))
            extless_rendered = "\n".join(v.format_safe() for v in extless_violations)
            self.assertIn("file_sha256:", extless_rendered)
            self.assertNotIn("README_NOTES", extless_rendered)
            self.assertNotIn("bob", extless_rendered)

    def test_g05_catches_dangling_symlink_target_utf16_text_and_repeated_slashes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            repo_dir.mkdir()
            subprocess.run(["git", "init", str(repo_dir)], check=True, capture_output=True, text=True)

            # (a) Dangling symlink pointing to a synthetic home-path target MUST fail G-05 without leaking target
            dangling_target = "/Us" + "ers/synthetic-user/secret"
            symlink_path = repo_dir / "dangling_link"
            os.symlink(dangling_target, symlink_path)

            link_violations = audit_release_set(repo_dir, targets=("dangling_link",))
            self.assertTrue(link_violations, "G-05 must audit dangling symlink target without dereferencing")
            self.assertTrue(any("home_path_mac" in v.category for v in link_violations))
            link_rendered = "\n".join(v.format_safe() for v in link_violations)
            self.assertIn("file_sha256:", link_rendered)
            self.assertNotIn("dangling_link", link_rendered)
            self.assertNotIn("synthetic-user", link_rendered)
            self.assertNotIn("secret", link_rendered)

            # (b) UTF-16 (BOM and BOM-less LE) files containing synthetic PII MUST be decoded and fail G-05
            utf16_payload = "Leak: /Us" + "ers/synthetic-user/utf16_secret.txt\n"
            utf16_bom_file = repo_dir / "notes_utf16_bom.txt"
            utf16_bom_file.write_bytes(utf16_payload.encode("utf-16"))
            utf16_bom_violations = audit_release_set(repo_dir, targets=("notes_utf16_bom.txt",))
            self.assertTrue(utf16_bom_violations, "G-05 must decode and audit UTF-16 BOM files")
            self.assertTrue(any("home_path_mac" in v.category for v in utf16_bom_violations))
            self.assertNotIn("synthetic-user", "\n".join(v.format_safe() for v in utf16_bom_violations))

            utf16_le_file = repo_dir / "notes_utf16_le.txt"
            utf16_le_file.write_bytes(utf16_payload.encode("utf-16-le"))
            utf16_le_violations = audit_release_set(repo_dir, targets=("notes_utf16_le.txt",))
            self.assertTrue(utf16_le_violations, "G-05 must decode and audit BOM-less UTF-16-LE files")
            self.assertTrue(any("home_path_mac" in v.category for v in utf16_le_violations))

            # (c) Repeated path separators MUST fail G-05
            dup_slash_file = repo_dir / "dup_slash.txt"
            dup_slash_file.write_text("path=/Us" + "ers//synthetic-user/file\n", encoding="utf-8")
            dup_violations = audit_release_set(repo_dir, targets=("dup_slash.txt",))
            self.assertTrue(dup_violations, "G-05 must catch repeated path separators")
            self.assertTrue(any("home_path_mac" in v.category for v in dup_violations))

    def test_g05_catches_nul_padded_utf8_and_tied_nul_lane_utf16(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            repo_dir.mkdir()
            subprocess.run(["git", "init", str(repo_dir)], check=True, capture_output=True, text=True)

            # (a) UTF-8 file containing synthetic PII followed by trailing NUL bytes (\x00\x00) MUST fail G-05
            nul_padded_utf8 = repo_dir / "nul_padded.txt"
            nul_padded_utf8.write_bytes(
                ("Leak: /Us" + "ers/synthetic-user/nul_padded.txt").encode("utf-8") + b"\x00\x00"
            )
            nul_utf8_violations = audit_release_set(repo_dir, targets=("nul_padded.txt",))
            self.assertTrue(nul_utf8_violations, "G-05 must audit NUL-padded UTF-8 files")
            self.assertTrue(any("home_path_mac" in v.category for v in nul_utf8_violations))
            self.assertNotIn("synthetic-user", "\n".join(v.format_safe() for v in nul_utf8_violations))

            # (b) BOM-less UTF-16 file with TIED even/odd NUL-lane counts containing synthetic PII MUST fail G-05
            # Craft a BOM-less UTF-16-LE payload where even_nuls == odd_nuls:
            # Each ASCII char in UTF-16-LE has 1 NUL in odd lane; each U+0100 char (0x00, 0x01) has 1 NUL in even lane!
            pii_ascii = "/Us" + "ers/synthetic-user/tied_utf16.txt"
            le_bytes = (pii_ascii + ("\u0100" * len(pii_ascii))).encode("utf-16-le")
            self.assertEqual(len(le_bytes) % 2, 0)
            self.assertEqual(
                le_bytes[0::2].count(0),
                le_bytes[1::2].count(0),
                "Fixture must have exactly tied even/odd NUL-lane counts",
            )
            tied_utf16_file = repo_dir / "tied_utf16.bin"
            tied_utf16_file.write_bytes(le_bytes)
            tied_violations = audit_release_set(repo_dir, targets=("tied_utf16.bin",))
            self.assertTrue(tied_violations, "G-05 must audit BOM-less UTF-16 with tied NUL-lane counts")
            self.assertTrue(any("home_path_mac" in v.category for v in tied_violations))
            self.assertNotIn("synthetic-user", "\n".join(v.format_safe() for v in tied_violations))

            # (c) NUL byte splitting a 2-byte UTF-8 sequence (b"\xc3\x00\xa9") before a Mac home path,
            #     padded to even length so raw UTF-8 fails while UTF-16 decodes as unrelated text ->
            #     G-05 must still catch it fail-closed via decode_auditable_slice_candidates!
            mac_home = "/Us" + "ers/synthetic-user/split_utf8.txt"
            split_utf8_bytes = b"\xc3\x00\xa9 " + mac_home.encode("utf-8")
            if len(split_utf8_bytes) % 2 != 0:
                split_utf8_bytes += b" "
            self.assertEqual(len(split_utf8_bytes) % 2, 0)
            with self.assertRaises(UnicodeDecodeError):
                split_utf8_bytes.decode("utf-8")
            split_utf8_file = repo_dir / "split_utf8.bin"
            split_utf8_file.write_bytes(split_utf8_bytes)
            split_violations = audit_release_set(repo_dir, targets=("split_utf8.bin",))
            self.assertTrue(split_violations, "G-05 must catch split-multibyte UTF-8 with NUL byte")
            self.assertTrue(any("home_path_mac" in v.category for v in split_violations))
            self.assertNotIn("synthetic-user", "\n".join(v.format_safe() for v in split_violations))

    def test_g05_fails_closed_on_unauditable_non_utf8_latin1_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_dir = Path(tmp) / "repo"
            repo_dir.mkdir()
            subprocess.run(["git", "init", str(repo_dir)], check=True, capture_output=True, text=True)

            # Latin-1 Python file containing non-UTF-8 byte 0xe9 + an ASCII Mac home path ->
            # yields zero decoding candidates and MUST fail closed with content:unauditable_content
            latin1_rel = "legacy_latin1_module.py"
            latin1_bytes = (
                b"# -*- coding: latin-1 -*-\n"
                b"# caf\xe9\n"
                b"HOME_PATH = '/Us" + b"ers/synthetic-user/latin1_secret.py'\n"
            )
            self.assertEqual(decode_auditable_slice_candidates(latin1_bytes), [])
            (repo_dir / latin1_rel).write_bytes(latin1_bytes)

            violations = audit_release_set(repo_dir, targets=(latin1_rel,))
            self.assertTrue(violations, "G-05 must fail closed on non-empty unauditable files")
            categories = {v.category for v in violations}
            self.assertIn("content:unauditable_content", categories)

            rendered = "\n".join(v.format_safe() for v in violations)
            self.assertIn("file_sha256:", rendered)
            self.assertIn("content:unauditable_content", rendered)
            self.assertNotIn(latin1_rel, rendered)
            self.assertNotIn("synthetic-user", rendered)
            self.assertNotIn("latin1_secret", rendered)


if __name__ == "__main__":
    unittest.main()
