"""Contract tests for all 7 RSI v2 SourceCollector adapters and single-FD incremental reader."""

from __future__ import annotations

import builtins
import importlib.util
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from rsi_warehouse.collectors import (
    COLLECTOR_REGISTRY,
    EMPTY_SHA256,
    CindyCollectorAdapter,
    ClaudeCodeCollectorAdapter,
    CodexCollectorAdapter,
    CopilotCLICollectorAdapter,
    FalconJevCollector,
    InfoFlowCollectorAdapter,
    IngestWatermarkRecord,
    PiCollectorAdapter,
    SourceGenerationRecord,
    classify_privacy_scope,
    compute_jev_band,
    extract_skill_exposures_from_text,
    open_readonly_sqlite,
    read_incremental_file,
    sha256_bytes,
)

from rsi_warehouse.collectors.base import (
    QUARANTINE_SCOPE,
    build_generation_and_watermark,
    build_logical_pointer_uri,
    canonical_json_bytes,
    canonical_sqlite_json_bytes,
    encode_sqlite_typed_value,
    encode_tool_call_natural_id,
    extract_all_routing_session_ids,
    extract_row_explicit_scopes,
    inspect_codex_record_boundary,
    inspect_routing_session_ids,
    resolve_sqlite_row_artifact,
)

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "traces"


def _load_fixture_helper(filename: str):
    path = FIXTURES_DIR / filename
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestSingleFDIncrementalReader(unittest.TestCase):
    """Regression suite for Blueprint Section 4.1 single-FD atomic continuity."""

    def test_single_open_call_and_short_file_append(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "trace.jsonl"
            line1 = b'{"seq":1,"payload":"' + (b"a" * 900) + b'"}\n'
            log_path.write_bytes(line1)

            real_open = builtins.open
            open_calls: list[tuple[tuple, dict]] = []

            def counting_open(*args, **kwargs):
                open_calls.append((args, kwargs))
                return real_open(*args, **kwargs)

            with mock.patch("builtins.open", side_effect=counting_open):
                res1 = read_incremental_file(log_path)

            self.assertEqual(len(open_calls), 1, "read_incremental_file MUST call open() exactly once")
            self.assertEqual(res1.status, "ok")
            self.assertFalse(res1.rotated)
            self.assertEqual(res1.generation_token, "gen-1")
            self.assertEqual(res1.new_watermark_offset, len(line1))
            self.assertEqual(res1.first_line_sha256, sha256_bytes(line1))
            self.assertEqual(res1.new_consumed_prefix_sha256, sha256_bytes(line1))

            gen1 = SourceGenerationRecord(
                device_id="dev-primary",
                source_kind="pi_session",
                agent_host="pi",
                source_natural_key=log_path.name,
                first_line_sha256=res1.first_line_sha256,
                file_inode_token=res1.file_inode_token,
                generation_token=res1.generation_token,
                pointer_uri=log_path.as_posix(),
                last_known_size_bytes=res1.file_size_bytes,
                first_seen_utc_ms=1_700_000_000_000,
            )
            wm1 = IngestWatermarkRecord(
                device_id="dev-primary",
                source_kind="pi_session",
                source_natural_key=log_path.name,
                watermark_byte_offset=res1.new_watermark_offset,
                consumed_prefix_sha256=res1.new_consumed_prefix_sha256,
                file_mtime_epoch_ms=res1.file_mtime_epoch_ms,
                collection_status="ok",
                updated_at_utc_ms=1_700_000_000_000,
            )

            # Append another ~1KB (1KB -> 2KB): MUST remain same generation, zero false rotation.
            line2 = b'{"seq":2,"payload":"' + (b"b" * 950) + b'"}\n'
            with real_open(log_path, "ab") as fh:
                fh.write(line2)

            open_calls.clear()
            with mock.patch("builtins.open", side_effect=counting_open):
                res2 = read_incremental_file(log_path, gen1, wm1)

            self.assertEqual(len(open_calls), 1)
            self.assertEqual(res2.status, "ok")
            self.assertFalse(res2.rotated)
            self.assertEqual(res2.generation_token, "gen-1")
            self.assertEqual(res2.read_start_offset, len(line1))
            self.assertEqual(len(res2.chunks), 1)
            self.assertEqual(res2.chunks[0][2], line2)
            self.assertEqual(res2.new_consumed_prefix_sha256, sha256_bytes(line1 + line2))

    def test_zero_watermark_append_succeeds_without_rotation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "zero_wm.jsonl"
            line1 = b'{"seq":1}\n'
            log_path.write_bytes(line1)
            st = os.stat(log_path)

            gen0 = SourceGenerationRecord(
                device_id="dev-primary",
                source_kind="pi_session",
                agent_host="pi",
                source_natural_key=log_path.name,
                first_line_sha256=sha256_bytes(line1),
                file_inode_token=f"{st.st_dev}:{st.st_ino}",
                generation_token="gen-1",
                pointer_uri=log_path.as_posix(),
                last_known_size_bytes=len(line1),
                first_seen_utc_ms=1_700_000_000_000,
            )
            wm0 = IngestWatermarkRecord(
                device_id="dev-primary",
                source_kind="pi_session",
                source_natural_key=log_path.name,
                watermark_byte_offset=0,
                consumed_prefix_sha256=None,
                file_mtime_epoch_ms=int(st.st_mtime_ns // 1_000_000),
                collection_status="ok",
                updated_at_utc_ms=1_700_000_000_000,
            )

            line2 = b'{"seq":2}\n'
            with open(log_path, "ab") as fh:
                fh.write(line2)

            res = read_incremental_file(log_path, gen0, wm0)
            self.assertFalse(res.rotated)
            self.assertEqual(res.generation_token, "gen-1")
            self.assertEqual(res.read_start_offset, 0)
            self.assertEqual(len(res.chunks), 2)
            self.assertEqual(res.new_consumed_prefix_sha256, sha256_bytes(line1 + line2))

    def test_mid_file_rewrite_same_inode_same_first_line_triggers_rotation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "mid_rewrite.jsonl"
            line1 = b'{"seq":1,"head":"immutable-head"}\n'
            line2 = b'{"seq":2,"middle":"ORIGINAL_CONTENT"}\n'
            tail = b'{"seq":3,"tail":"' + (b"z" * 4500) + b'"}\n'
            log_path.write_bytes(line1 + line2 + tail)

            res1 = read_incremental_file(log_path)
            gen1 = SourceGenerationRecord(
                device_id="dev-primary",
                source_kind="pi_session",
                agent_host="pi",
                source_natural_key=log_path.name,
                first_line_sha256=res1.first_line_sha256,
                file_inode_token=res1.file_inode_token,
                generation_token=res1.generation_token,
                pointer_uri=log_path.as_posix(),
                last_known_size_bytes=res1.file_size_bytes,
                first_seen_utc_ms=1_700_000_000_000,
            )
            wm1 = IngestWatermarkRecord(
                device_id="dev-primary",
                source_kind="pi_session",
                source_natural_key=log_path.name,
                watermark_byte_offset=res1.new_watermark_offset,
                consumed_prefix_sha256=res1.new_consumed_prefix_sha256,
                file_mtime_epoch_ms=res1.file_mtime_epoch_ms,
                collection_status="ok",
                updated_at_utc_ms=1_700_000_000_000,
            )

            # Mutate middle line in-place (preserving inode, first line, tail 4KiB, and increasing size).
            mutated_line2 = b'{"seq":2,"middle":"MUTATED__CONTENT"}\n'
            extra = b'{"seq":4,"extra":"appended"}\n'
            with open(log_path, "r+b") as fh:
                fh.seek(len(line1))
                fh.write(mutated_line2)
                fh.seek(0, os.SEEK_END)
                fh.write(extra)

            res2 = read_incremental_file(log_path, gen1, wm1)
            self.assertTrue(res2.rotated)
            self.assertEqual(res2.rotation_reason, "prefix_sha256_mismatch")
            self.assertEqual(res2.generation_token, "gen-2")
            self.assertEqual(res2.read_start_offset, 0)
            self.assertEqual(len(res2.chunks), 4)

    def test_inode_rotation_and_truncation_trigger_new_generation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "rotate.jsonl"
            log_path.write_bytes(b'{"seq":1}\n{"seq":2}\n')
            res1 = read_incremental_file(log_path)
            gen1 = SourceGenerationRecord(
                device_id="dev-primary",
                source_kind="pi_session",
                agent_host="pi",
                source_natural_key=log_path.name,
                first_line_sha256=res1.first_line_sha256,
                file_inode_token=res1.file_inode_token,
                generation_token=res1.generation_token,
                pointer_uri=log_path.as_posix(),
                last_known_size_bytes=res1.file_size_bytes,
                first_seen_utc_ms=1_700_000_000_000,
            )
            wm1 = IngestWatermarkRecord(
                device_id="dev-primary",
                source_kind="pi_session",
                source_natural_key=log_path.name,
                watermark_byte_offset=res1.new_watermark_offset,
                consumed_prefix_sha256=res1.new_consumed_prefix_sha256,
                file_mtime_epoch_ms=res1.file_mtime_epoch_ms,
                collection_status="ok",
                updated_at_utc_ms=1_700_000_000_000,
            )

            # Atomic rename rotation -> new inode
            new_tmp = Path(tmp) / "rotate.jsonl.new"
            new_tmp.write_bytes(b'{"seq":1}\n{"seq":2}\n{"seq":3}\n')
            os.replace(new_tmp, log_path)

            res_rot = read_incremental_file(log_path, gen1, wm1)
            self.assertTrue(res_rot.rotated)
            self.assertEqual(res_rot.rotation_reason, "inode_changed")
            self.assertEqual(res_rot.generation_token, "gen-2")
            self.assertEqual(len(res_rot.chunks), 3)

            # Truncation on same inode
            gen2 = SourceGenerationRecord(
                device_id="dev-primary",
                source_kind="pi_session",
                agent_host="pi",
                source_natural_key=log_path.name,
                first_line_sha256=res_rot.first_line_sha256,
                file_inode_token=res_rot.file_inode_token,
                generation_token=res_rot.generation_token,
                pointer_uri=log_path.as_posix(),
                last_known_size_bytes=res_rot.file_size_bytes,
                first_seen_utc_ms=1_700_000_000_000,
            )
            wm2 = IngestWatermarkRecord(
                device_id="dev-primary",
                source_kind="pi_session",
                source_natural_key=log_path.name,
                watermark_byte_offset=res_rot.new_watermark_offset,
                consumed_prefix_sha256=res_rot.new_consumed_prefix_sha256,
                file_mtime_epoch_ms=res_rot.file_mtime_epoch_ms,
                collection_status="ok",
                updated_at_utc_ms=1_700_000_000_000,
            )
            with open(log_path, "r+b") as fh:
                fh.truncate(len(b'{"seq":1}\n'))

            res_trunc = read_incremental_file(log_path, gen2, wm2)
            self.assertTrue(res_trunc.rotated)
            self.assertEqual(res_trunc.rotation_reason, "size_shrunk")
            self.assertEqual(res_trunc.generation_token, "gen-3")
            self.assertEqual(len(res_trunc.chunks), 1)

    def test_partial_unterminated_jsonl_line_retained_until_newline(self) -> None:
        """P0: Unterminated EOF fragments never advance watermark or fingerprint."""
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "partial.jsonl"
            line1 = b'{"seq":1,"msg":"first-record"}\n'
            line2 = b'{"seq":2,"msg":"second-record"}\n'

            # Poll 1: only half of line1 without trailing newline -> 0 complete lines, watermark=0, no fingerprint
            log_path.write_bytes(line1[:12])
            res1 = read_incremental_file(log_path)
            self.assertEqual(res1.status, "empty")
            self.assertFalse(res1.rotated)
            self.assertEqual(res1.generation_token, "gen-1")
            self.assertEqual(res1.chunks, ())
            self.assertEqual(res1.new_watermark_offset, 0)
            self.assertEqual(res1.first_line_sha256, EMPTY_SHA256)
            self.assertIsNone(res1.new_consumed_prefix_sha256)

            gen1 = SourceGenerationRecord(
                device_id="dev-primary",
                source_kind="pi_session",
                agent_host="pi",
                source_natural_key="src-partial",
                first_line_sha256=res1.first_line_sha256,
                file_inode_token=res1.file_inode_token,
                generation_token=res1.generation_token,
                pointer_uri="rsi-source://dev-primary/pi_session/src-partial",
                last_known_size_bytes=res1.file_size_bytes,
                first_seen_utc_ms=1_700_000_000_000,
            )
            wm1 = IngestWatermarkRecord(
                device_id="dev-primary",
                source_kind="pi_session",
                source_natural_key="src-partial",
                watermark_byte_offset=res1.new_watermark_offset,
                consumed_prefix_sha256=res1.new_consumed_prefix_sha256,
                file_mtime_epoch_ms=res1.file_mtime_epoch_ms,
                collection_status="ok",
                updated_at_utc_ms=1_700_000_000_000,
            )

            # Poll 2: complete line1 + partial half of line2 without newline
            with open(log_path, "ab") as fh:
                fh.write(line1[12:] + line2[:10])
            res2 = read_incremental_file(log_path, gen1, wm1)
            self.assertFalse(res2.rotated)
            self.assertEqual(res2.generation_token, "gen-1")
            self.assertEqual(res2.first_line_sha256, sha256_bytes(line1))
            self.assertEqual(res2.new_watermark_offset, len(line1))
            self.assertEqual(res2.new_consumed_prefix_sha256, sha256_bytes(line1))
            self.assertEqual(res2.chunks, ((0, len(line1), line1),))

            gen2 = SourceGenerationRecord(
                device_id="dev-primary",
                source_kind="pi_session",
                agent_host="pi",
                source_natural_key="src-partial",
                first_line_sha256=res2.first_line_sha256,
                file_inode_token=res2.file_inode_token,
                generation_token=res2.generation_token,
                pointer_uri="rsi-source://dev-primary/pi_session/src-partial",
                last_known_size_bytes=res2.file_size_bytes,
                first_seen_utc_ms=1_700_000_000_000,
            )
            wm2 = IngestWatermarkRecord(
                device_id="dev-primary",
                source_kind="pi_session",
                source_natural_key="src-partial",
                watermark_byte_offset=res2.new_watermark_offset,
                consumed_prefix_sha256=res2.new_consumed_prefix_sha256,
                file_mtime_epoch_ms=res2.file_mtime_epoch_ms,
                collection_status="ok",
                updated_at_utc_ms=1_700_000_001_000,
            )

            # Poll 3: append rest of line2 + newline -> exact parity with one-shot read
            with open(log_path, "ab") as fh:
                fh.write(line2[10:])
            res3 = read_incremental_file(log_path, gen2, wm2)
            oneshot = read_incremental_file(log_path)

            self.assertFalse(res3.rotated)
            self.assertEqual(res3.generation_token, "gen-1")
            self.assertEqual(res3.chunks, ((len(line1), len(line1) + len(line2), line2),))
            self.assertEqual(res3.new_watermark_offset, oneshot.new_watermark_offset)
            self.assertEqual(res3.new_consumed_prefix_sha256, oneshot.new_consumed_prefix_sha256)
            self.assertEqual(res3.first_line_sha256, oneshot.first_line_sha256)

    def test_all_chunks_reread_detects_concurrent_in_place_rewrite_and_stays_coherent(self) -> None:
        """Pass 18 P1 #2: Concurrent in-place rewrite between pass 1 and pass 2 triggers coherent single-buffer reread."""
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "concurrent_rewrite.jsonl"
            line1 = b'{"seq": 1, "msg": "initial"}\n'
            line2 = b'{"seq": 2, "msg": "delta-append"}\n'
            log_path.write_bytes(line1)

            res1 = read_incremental_file(log_path, include_full_lines_on_delta=True)
            self.assertEqual(res1.status, "ok")
            self.assertEqual(res1.new_watermark_offset, len(line1))
            gen1 = SourceGenerationRecord(
                device_id="dev-primary",
                source_kind="pi_session",
                agent_host="pi",
                source_natural_key="src-concurrent",
                first_line_sha256=res1.first_line_sha256,
                file_inode_token=res1.file_inode_token,
                generation_token=res1.generation_token,
                pointer_uri="rsi-source://dev-primary/pi_session/src-concurrent",
                last_known_size_bytes=res1.file_size_bytes,
                first_seen_utc_ms=1_700_000_000_000,
            )
            wm1 = IngestWatermarkRecord(
                device_id="dev-primary",
                source_kind="pi_session",
                source_natural_key="src-concurrent",
                watermark_byte_offset=res1.new_watermark_offset,
                consumed_prefix_sha256=res1.new_consumed_prefix_sha256,
                file_mtime_epoch_ms=res1.file_mtime_epoch_ms,
                collection_status="ok",
                updated_at_utc_ms=1_700_000_001_000,
            )

            # Append line2 so Poll 2 enters the delta path (read_start_offset > 0)
            with open(log_path, "ab") as fh:
                fh.write(line2)

            # Simulate an in-place rewrite occurring right when Pass 2 calls seek(0)
            # to reread all_chunks (including an embedded '\r' inside a JSON string).
            rewritten_line1 = b'{"seq": 1, "msg": "rewritten\rin-place"}\n'
            rewritten_line2 = b'{"seq": 2, "msg": "new-tail"}\n'
            rewritten_trailing_partial = b'{"seq": 3, "partial": true'
            rewritten_disk = rewritten_line1 + rewritten_line2 + rewritten_trailing_partial
            expected_coherent = rewritten_line1 + rewritten_line2

            real_open = builtins.open
            open_calls = 0

            class _MutatingFDWrapper:
                def __init__(self, inner) -> None:
                    self._inner = inner
                    self._mutated = False

                def __enter__(self):
                    return self

                def __exit__(self, exc_type, exc, tb):
                    return self._inner.__exit__(exc_type, exc, tb)

                def fileno(self) -> int:
                    return self._inner.fileno()

                def readline(self, *args, **kwargs) -> bytes:
                    return self._inner.readline(*args, **kwargs)

                def read(self, *args, **kwargs) -> bytes:
                    return self._inner.read(*args, **kwargs)

                def seek(self, offset: int, whence: int = 0) -> int:
                    # Pass 1 never seeks to 0 on the same-generation append path
                    # (it streams from first_line_bytes through wm_offset and delta).
                    # Pass 2 seeks to 0 to reread all_chunks: rewrite file in-place now.
                    if offset == 0 and whence == 0 and not self._mutated:
                        self._mutated = True
                        with real_open(log_path, "wb") as mut_fh:
                            mut_fh.write(rewritten_disk)
                    return self._inner.seek(offset, whence)

            def _tracking_open(file, mode="r", *args, **kwargs):
                nonlocal open_calls
                fh = real_open(file, mode, *args, **kwargs)
                if Path(file) == log_path and mode == "rb":
                    open_calls += 1
                    return _MutatingFDWrapper(fh)
                return fh

            with mock.patch("builtins.open", side_effect=_tracking_open):
                res2 = read_incremental_file(
                    log_path, gen1, wm1, include_full_lines_on_delta=True
                )

            # Still strictly a SINGLE open() FD
            self.assertEqual(open_calls, 1)
            self.assertTrue(res2.rotated)
            self.assertEqual(res2.status, "rotated")
            self.assertEqual(res2.rotation_reason, "concurrent_in_place_rewrite")
            self.assertEqual(res2.generation_token, "gen-2")
            self.assertEqual(res2.read_start_offset, 0)

            # Facts (all_chunks & chunks) and watermark/prefix hash MUST come from exact same bytes
            all_bytes = b"".join(raw for _, _, raw in res2.all_chunks)
            self.assertEqual(all_bytes, expected_coherent)
            self.assertEqual(len(res2.all_chunks), 2)
            self.assertEqual(res2.all_chunks[0], (0, len(rewritten_line1), rewritten_line1))
            self.assertEqual(
                res2.all_chunks[1],
                (len(rewritten_line1), len(expected_coherent), rewritten_line2),
            )
            self.assertEqual(res2.chunks, res2.all_chunks)
            self.assertEqual(res2.raw_new_bytes, expected_coherent)
            self.assertEqual(res2.new_watermark_offset, len(expected_coherent))
            self.assertEqual(res2.new_consumed_prefix_sha256, sha256_bytes(expected_coherent))
            self.assertEqual(res2.first_line_sha256, sha256_bytes(rewritten_line1))

    def test_initial_full_read_coherent_on_in_place_rewrite_after_first_readline(self) -> None:
        """Pass 19 P1 #3: In-place rewrite after initial readline() before offset-0 full read stays coherent with zero false rotation."""
        with tempfile.TemporaryDirectory() as tmp:
            # (a) Initial poll (prev_generation=None): rewrite right after initial readline()
            log_path = Path(tmp) / "initial_rewrite.jsonl"
            orig_line1 = b'{"seq": 1, "msg": "original-first"}\n'
            orig_line2 = b'{"seq": 2, "msg": "original-second"}\n'
            log_path.write_bytes(orig_line1 + orig_line2)

            rewritten_line1 = b'{"seq": 1, "msg": "rewritten\rfirst"}\n'
            rewritten_line2 = b'{"seq": 2, "msg": "rewritten-second"}\n'
            rewritten_partial = b'{"seq": 3, "partial": true'
            rewritten_disk = rewritten_line1 + rewritten_line2 + rewritten_partial
            expected_coherent = rewritten_line1 + rewritten_line2

            real_open = builtins.open
            open_calls = 0

            class _RewriteAfterReadlineFD:
                def __init__(self, inner) -> None:
                    self._inner = inner
                    self._saw_readline = False
                    self._mutated = False

                def __enter__(self):
                    return self

                def __exit__(self, exc_type, exc, tb):
                    return self._inner.__exit__(exc_type, exc, tb)

                def fileno(self) -> int:
                    return self._inner.fileno()

                def readline(self, *args, **kwargs) -> bytes:
                    data = self._inner.readline(*args, **kwargs)
                    self._saw_readline = True
                    return data

                def read(self, *args, **kwargs) -> bytes:
                    return self._inner.read(*args, **kwargs)

                def seek(self, offset: int, whence: int = 0) -> int:
                    if self._saw_readline and offset == 0 and whence == 0 and not self._mutated:
                        self._mutated = True
                        with real_open(log_path, "wb") as mut_fh:
                            mut_fh.write(rewritten_disk)
                    return self._inner.seek(offset, whence)

            def _tracking_open(file, mode="r", *args, **kwargs):
                nonlocal open_calls
                fh = real_open(file, mode, *args, **kwargs)
                if Path(file) == log_path and mode == "rb":
                    open_calls += 1
                    return _RewriteAfterReadlineFD(fh)
                return fh

            with mock.patch("builtins.open", side_effect=_tracking_open):
                res1 = read_incremental_file(log_path, include_full_lines_on_delta=True)

            self.assertEqual(open_calls, 1)
            self.assertEqual(res1.status, "ok")
            self.assertFalse(res1.rotated)
            self.assertEqual(res1.generation_token, "gen-1")
            self.assertEqual(res1.first_line_sha256, sha256_bytes(rewritten_line1))
            self.assertEqual(res1.new_watermark_offset, len(expected_coherent))
            self.assertEqual(res1.new_consumed_prefix_sha256, sha256_bytes(expected_coherent))
            self.assertEqual(
                res1.chunks,
                (
                    (0, len(rewritten_line1), rewritten_line1),
                    (len(rewritten_line1), len(expected_coherent), rewritten_line2),
                ),
            )
            self.assertEqual(res1.all_chunks, res1.chunks)
            self.assertEqual(res1.raw_new_bytes, expected_coherent)

            # Subsequent unchanged poll MUST NOT falsely rotate!
            gen1 = SourceGenerationRecord(
                device_id="dev-primary",
                source_kind="pi_session",
                agent_host="pi",
                source_natural_key="src-init-rewrite",
                first_line_sha256=res1.first_line_sha256,
                file_inode_token=res1.file_inode_token,
                generation_token=res1.generation_token,
                pointer_uri="rsi-source://dev-primary/pi_session/src-init-rewrite",
                last_known_size_bytes=res1.file_size_bytes,
                first_seen_utc_ms=1_700_000_000_000,
            )
            wm1 = IngestWatermarkRecord(
                device_id="dev-primary",
                source_kind="pi_session",
                source_natural_key="src-init-rewrite",
                watermark_byte_offset=res1.new_watermark_offset,
                consumed_prefix_sha256=res1.new_consumed_prefix_sha256,
                file_mtime_epoch_ms=res1.file_mtime_epoch_ms,
                collection_status="ok",
                updated_at_utc_ms=1_700_000_001_000,
            )
            res2 = read_incremental_file(
                log_path, gen1, wm1, include_full_lines_on_delta=True
            )
            self.assertEqual(res2.status, "ok")
            self.assertFalse(res2.rotated)
            self.assertIsNone(res2.rotation_reason)
            self.assertEqual(res2.generation_token, "gen-1")
            self.assertEqual(res2.chunks, ())
            self.assertEqual(res2.first_line_sha256, res1.first_line_sha256)
            self.assertEqual(res2.new_watermark_offset, res1.new_watermark_offset)
            self.assertEqual(
                res2.new_consumed_prefix_sha256, res1.new_consumed_prefix_sha256
            )

            # (b) Provisional zero-watermark poll (prev_generation non-None, wm_offset == 0):
            #     rewrite after initial readline() sets rotated=True, rotation_reason='concurrent_in_place_rewrite',
            #     and keeps first_line_sha256/chunks/all_chunks/prefix hash coherent.
            prov_path = Path(tmp) / "prov_rewrite.jsonl"
            prov_path.write_bytes(orig_line1[:10])
            prov_res1 = read_incremental_file(prov_path)
            self.assertEqual(prov_res1.status, "empty")
            prov_gen1 = SourceGenerationRecord(
                device_id="dev-primary",
                source_kind="pi_session",
                agent_host="pi",
                source_natural_key="src-prov-rewrite",
                first_line_sha256=prov_res1.first_line_sha256,
                file_inode_token=prov_res1.file_inode_token,
                generation_token=prov_res1.generation_token,
                pointer_uri="rsi-source://dev-primary/pi_session/src-prov-rewrite",
                last_known_size_bytes=prov_res1.file_size_bytes,
                first_seen_utc_ms=1_700_000_000_000,
            )
            prov_wm1 = IngestWatermarkRecord(
                device_id="dev-primary",
                source_kind="pi_session",
                source_natural_key="src-prov-rewrite",
                watermark_byte_offset=0,
                consumed_prefix_sha256=None,
                file_mtime_epoch_ms=prov_res1.file_mtime_epoch_ms,
                collection_status="partial",
                updated_at_utc_ms=1_700_000_001_000,
            )
            prov_path.write_bytes(orig_line1 + orig_line2)

            prov_open_calls = 0

            class _ProvRewriteFD(_RewriteAfterReadlineFD):
                def seek(self, offset: int, whence: int = 0) -> int:
                    if self._saw_readline and offset == 0 and whence == 0 and not self._mutated:
                        self._mutated = True
                        with real_open(prov_path, "wb") as mut_fh:
                            mut_fh.write(rewritten_disk)
                    return self._inner.seek(offset, whence)

            def _prov_open(file, mode="r", *args, **kwargs):
                nonlocal prov_open_calls
                fh = real_open(file, mode, *args, **kwargs)
                if Path(file) == prov_path and mode == "rb":
                    prov_open_calls += 1
                    return _ProvRewriteFD(fh)
                return fh

            with mock.patch("builtins.open", side_effect=_prov_open):
                prov_res2 = read_incremental_file(
                    prov_path, prov_gen1, prov_wm1, include_full_lines_on_delta=True
                )

            self.assertEqual(prov_open_calls, 1)
            self.assertTrue(prov_res2.rotated)
            self.assertEqual(prov_res2.status, "rotated")
            self.assertEqual(prov_res2.rotation_reason, "concurrent_in_place_rewrite")
            self.assertEqual(prov_res2.generation_token, "gen-2")
            self.assertEqual(prov_res2.first_line_sha256, sha256_bytes(rewritten_line1))
            self.assertEqual(prov_res2.new_watermark_offset, len(expected_coherent))
            self.assertEqual(
                prov_res2.new_consumed_prefix_sha256, sha256_bytes(expected_coherent)
            )
            self.assertEqual(prov_res2.all_chunks, prov_res2.chunks)


class TestSharedHelpers(unittest.TestCase):
    def test_extract_skill_exposures_and_fail_closed_privacy(self) -> None:
        text = (
            "Read skills/alpha-skill/SKILL.md, "
            ".agents/skills/alpha-skill/references/guide.md, "
            "and run skills/beta-skill/scripts/verify.py"
        )
        exps = extract_skill_exposures_from_text(text)
        self.assertEqual(
            exps,
            [
                ("alpha-skill", "skill_md", "SKILL.md"),
                ("alpha-skill", "reference", "references/guide.md"),
                ("beta-skill", "script", "scripts/verify.py"),
            ],
        )

        # Untrusted self-declared public MUST fail closed to work_quarantine!
        self.assertEqual(
            classify_privacy_scope(privacy_tier="public", scope_id="global_public"),
            ("work", "work_quarantine"),
        )
        # Explicitly registered public repo/scope/channel -> public / global_public
        self.assertEqual(
            classify_privacy_scope(
                privacy_tier="public",
                scope_id="ignored",
                repo_id="oss-demo",
                trusted_public_repos=frozenset({"oss-demo"}),
            ),
            ("public", "global_public"),
        )
        self.assertEqual(
            classify_privacy_scope(
                privacy_tier="public",
                channel_name="daily_brief",
                trusted_public_channels=frozenset({"daily_brief"}),
            ),
            ("public", "global_public"),
        )
        # Unknown source fails closed to work_quarantine, NEVER public
        self.assertEqual(classify_privacy_scope(source_name="mystery-source"), ("work", "work_quarantine"))
        # Single repo never allows global_public
        self.assertEqual(
            classify_privacy_scope(privacy_tier="single_repo", scope_id="global_public"),
            ("single_repo", "repo_local"),
        )

    def test_readonly_sqlite_blocks_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ro_test.db"
            helper = _load_fixture_helper("cindy_sample.py")
            helper.build_cindy_sample_db(db_path)

            conn = open_readonly_sqlite(db_path)
            try:
                with self.assertRaises(sqlite3.OperationalError):
                    conn.execute("CREATE TABLE forbidden (id INT)")
            finally:
                conn.close()


class TestSevenCollectorAdapters(unittest.TestCase):
    """Contract tests for all 7 SourceCollector adapters + idempotent double-replay."""

    def test_registry_contains_all_seven_adapters(self) -> None:
        self.assertEqual(
            set(COLLECTOR_REGISTRY.keys()),
            {
                "pi_session",
                "cindy_session",
                "copilot_cli_session",
                "claude_code_session",
                "codex_session",
                "info_flow_event",
                "falcon_jev",
            },
        )

    def test_pi_collector_and_idempotent_second_run(self) -> None:
        adapter = PiCollectorAdapter()
        src = FIXTURES_DIR / "pi.jsonl"
        out1 = adapter.collect(src, device_id="dev-primary", now_utc_ms=1_775_800_000_000)

        self.assertEqual(out1.source_kind, "pi_session")
        self.assertEqual(out1.agent_host, "pi")
        self.assertEqual(len(out1.sessions), 2)
        by_id = {s.external_session_id: s for s in out1.sessions}
        self.assertEqual(by_id["sess-pi-001"].is_bare_chat, 0)
        self.assertEqual(by_id["sess-pi-001"].turn_count, 2)
        self.assertEqual(by_id["sess-pi-001"].total_input_tokens, 570)
        self.assertEqual(by_id["sess-pi-001"].total_output_tokens, 210)
        self.assertEqual(by_id["sess-pi-bare"].is_bare_chat, 1)

        # Tool events + retry loop detection on consecutive bash errors
        self.assertEqual(len(out1.tool_events), 4)
        retry_flags = {t.tool_call_natural_id: t.is_retry_loop for t in out1.tool_events}
        self.assertEqual(retry_flags["raw:4:work:15:work_quarantine:pi-c3"], 0)
        self.assertEqual(retry_flags["raw:4:work:15:work_quarantine:pi-c4"], 1)

        # Skill/reference/script path evidence is retained without session-wide error fan-out.
        kinds = {e.exposure_kind for e in out1.skill_exposures}
        self.assertEqual(kinds, {"skill_md", "reference", "script"})
        self.assertTrue(all(e.post_exposure_errors == 0 for e in out1.skill_exposures))

        # Byte-range pointer verification against source file
        raw = src.read_bytes()
        for ev in out1.tool_events:
            snippet = raw[ev.byte_offset_start : ev.byte_offset_end]
            self.assertEqual(sha256_bytes(snippet), ev.excerpt_sha256)

        # Second incremental run MUST produce 0 new records
        out2 = adapter.collect(
            src,
            device_id="dev-primary",
            prev_generation=out1.generation,
            prev_watermark=out1.watermark,
            now_utc_ms=1_775_800_001_000,
        )
        self.assertEqual(out2.sessions, ())
        self.assertEqual(out2.tool_events, ())
        self.assertEqual(out2.skill_exposures, ())
        self.assertFalse(out2.rotated)

    def test_cindy_sqlite_collector_readonly_and_idempotent(self) -> None:
        helper = _load_fixture_helper("cindy_sample.py")
        with tempfile.TemporaryDirectory() as tmp:
            db_path = helper.build_cindy_sample_db(Path(tmp) / "cindy_sample.db")
            adapter = CindyCollectorAdapter()
            out1 = adapter.collect(db_path, device_id="dev-primary", now_utc_ms=1_775_800_000_000)

            self.assertEqual(out1.source_kind, "cindy_session")
            self.assertEqual(out1.agent_host, "cindy")
            self.assertEqual(len(out1.sessions), 1)
            self.assertEqual(out1.sessions[0].privacy_tier, "single_repo")
            self.assertEqual(out1.sessions[0].scope_id, "repo_alpha")
            self.assertEqual(len(out1.tool_events), 2)
            self.assertEqual({e.exposure_kind for e in out1.skill_exposures}, {"skill_md", "script"})

            out2 = adapter.collect(
                db_path,
                device_id="dev-primary",
                prev_generation=out1.generation,
                prev_watermark=out1.watermark,
                now_utc_ms=1_775_800_001_000,
            )
            self.assertEqual(out2.sessions, ())
            self.assertEqual(out2.tool_events, ())
            self.assertEqual(out2.skill_exposures, ())

    def test_copilot_cli_collector_and_idempotent_second_run(self) -> None:
        adapter = CopilotCLICollectorAdapter()
        src = FIXTURES_DIR / "copilot_sample.jsonl"
        out1 = adapter.collect(src, device_id="dev-primary", now_utc_ms=1_775_800_000_000)

        self.assertEqual(out1.source_kind, "copilot_cli_session")
        self.assertEqual(out1.agent_host, "copilot_cli")
        self.assertEqual(len(out1.sessions), 1)
        self.assertEqual(out1.sessions[0].total_input_tokens, 600)
        self.assertEqual(out1.sessions[0].total_output_tokens, 150)
        self.assertEqual(len(out1.tool_events), 2)
        self.assertEqual(sum(t.is_error for t in out1.tool_events), 1)
        self.assertTrue(any(e.skill_slug == "copilot-demo" for e in out1.skill_exposures))

        out2 = adapter.collect(
            src,
            device_id="dev-primary",
            prev_generation=out1.generation,
            prev_watermark=out1.watermark,
            now_utc_ms=1_775_800_001_000,
        )
        self.assertEqual(out2.sessions, ())
        self.assertEqual(out2.tool_events, ())

    def test_claude_code_collector_and_idempotent_second_run(self) -> None:
        adapter = ClaudeCodeCollectorAdapter()
        src = FIXTURES_DIR / "claude.jsonl"
        out1 = adapter.collect(src, device_id="dev-primary", now_utc_ms=1_775_800_000_000)

        self.assertEqual(out1.source_kind, "claude_code_session")
        self.assertEqual(out1.agent_host, "claude_code")
        self.assertEqual(len(out1.sessions), 1)
        self.assertEqual(out1.sessions[0].total_input_tokens, 600)
        self.assertEqual(out1.sessions[0].total_output_tokens, 180)
        self.assertEqual(len(out1.tool_events), 2)
        err_by_id = {t.tool_call_natural_id: t.is_error for t in out1.tool_events}
        self.assertEqual(
            err_by_id,
            {
                "raw:4:work:15:work_quarantine:tu-1": 0,
                "raw:4:work:15:work_quarantine:tu-2": 1,
            },
        )
        self.assertEqual({e.exposure_kind for e in out1.skill_exposures}, {"skill_md", "reference"})

        out2 = adapter.collect(
            src,
            device_id="dev-primary",
            prev_generation=out1.generation,
            prev_watermark=out1.watermark,
            now_utc_ms=1_775_800_001_000,
        )
        self.assertEqual(out2.sessions, ())
        self.assertEqual(out2.tool_events, ())

    def test_claude_multi_tool_content_classifies_each_block_independently(self) -> None:
        with tempfile.TemporaryDirectory() as workdir:
            source = Path(workdir) / "claude_blocks.jsonl"
            row = {
                "type": "assistant",
                "sessionId": "claude-blocks",
                "timestamp": "2026-04-10T08:00:00Z",
                "privacy_tier": "work",
                "scope_id": "repo",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "bash-1",
                            "name": "Bash",
                            "input": {
                                "command": "python skills/demo-skill/scripts/check.py"
                            },
                        },
                        {
                            "type": "tool_use",
                            "id": "read-1",
                            "name": "Read",
                            "input": {
                                "file_path": "skills/demo-skill/references/guide.md"
                            },
                        },
                        {
                            "type": "tool_result",
                            "tool_use_id": "read-1",
                            "content": "See skills/mention-skill/SKILL.md",
                        },
                        {
                            "type": "text",
                            "text": "Also see skills/mention-skill/SKILL.md",
                        },
                    ],
                },
            }
            source.write_text(json.dumps(row) + "\n", encoding="utf-8")
            output = ClaudeCodeCollectorAdapter().collect(
                source, device_id="dev-primary", now_utc_ms=1_775_800_000_000
            )

        by_artifact = {
            (item.skill_slug, item.artifact_rel_path): item.exposure_evidence_kind
            for item in output.skill_exposures
        }
        self.assertEqual(
            by_artifact[("demo-skill", "scripts/check.py")],
            "script_execution",
        )
        self.assertEqual(
            by_artifact[("demo-skill", "references/guide.md")],
            "doc_read",
        )
        self.assertEqual(
            by_artifact[("mention-skill", "SKILL.md")],
            "text_mention",
        )

    def test_copilot_tool_lifecycle_binds_execution_exposures_and_sqlite_skill_calls(self) -> None:
        start = 1_775_800_000_000
        records = [
            {
                "type": "tool.execution_start",
                "timestamp_utc_ms": start,
                "privacy_tier": "work",
                "scope_id": "repo",
                "data": {
                    "sessionId": "copilot-spans",
                    "toolName": "bash",
                    "toolCallId": "both-args",
                    "arguments": {
                        "command": "python skills/demo-skill/scripts/check.py"
                    },
                },
            },
            {
                "type": "tool.execution_complete",
                "timestamp_utc_ms": start + 100,
                "privacy_tier": "work",
                "scope_id": "repo",
                "data": {
                    "sessionId": "copilot-spans",
                    "toolName": "bash",
                    "toolCallId": "both-args",
                    "arguments": {
                        "command": "python skills/demo-skill/scripts/check.py"
                    },
                    "success": False,
                    "exitCode": 2,
                },
            },
            {
                "type": "tool.execution_start",
                "timestamp_utc_ms": start + 1_000,
                "privacy_tier": "work",
                "scope_id": "repo",
                "data": {
                    "sessionId": "copilot-spans",
                    "toolName": "bash",
                    "toolCallId": "end-args",
                    "arguments": {},
                },
            },
            {
                "type": "tool.execution_complete",
                "timestamp_utc_ms": start + 1_200,
                "privacy_tier": "work",
                "scope_id": "repo",
                "data": {
                    "sessionId": "copilot-spans",
                    "toolName": "bash",
                    "toolCallId": "end-args",
                    "arguments": {
                        "command": "python skills/demo-skill/scripts/check.py"
                    },
                    "success": False,
                    "exitCode": 2,
                },
            },
        ]
        with tempfile.TemporaryDirectory() as workdir:
            source = Path(workdir) / "copilot_spans.jsonl"
            source.write_text(
                "".join(json.dumps(item) + "\n" for item in records),
                encoding="utf-8",
            )
            output = CopilotCLICollectorAdapter().collect(
                source, device_id="dev-primary", now_utc_ms=start + 2_000
            )
            db_path = Path(workdir) / "copilot_skill.sqlite"
            with sqlite3.connect(db_path) as conn:
                conn.executescript(
                    """
                    CREATE TABLE copilot_sessions (
                        session_id TEXT PRIMARY KEY,
                        privacy_tier TEXT,
                        scope_id TEXT,
                        started_at TEXT,
                        ended_at TEXT
                    );
                    CREATE TABLE copilot_tool_events (
                        call_id TEXT PRIMARY KEY,
                        session_id TEXT,
                        tool_name TEXT,
                        arguments_json TEXT,
                        is_error INTEGER,
                        exit_code INTEGER,
                        occurred_at TEXT
                    );
                    INSERT INTO copilot_sessions VALUES (
                        'copilot-skill', 'work', 'repo',
                        '2026-04-10T08:00:00Z', '2026-04-10T08:01:00Z'
                    );
                    INSERT INTO copilot_tool_events VALUES (
                        'skill-call', 'copilot-skill', 'skill',
                        '{"skill":"demo-skill"}', 0, 0,
                        '2026-04-10T08:00:30Z'
                    );
                    """
                )
            sqlite_output = CopilotCLICollectorAdapter().collect(
                db_path, device_id="dev-primary", now_utc_ms=start + 2_000
            )

        script_exposures = [
            item
            for item in output.skill_exposures
            if item.skill_slug == "demo-skill"
            and item.exposure_evidence_kind == "script_execution"
        ]
        self.assertEqual(len(script_exposures), 2)
        self.assertTrue(all(item.attributable_error_count == 1 for item in script_exposures))
        tool_by_id = {item.tool_call_natural_id: item for item in output.tool_events}
        self.assertTrue(
            all(item.tool_call_natural_id in tool_by_id for item in script_exposures)
        )
        self.assertTrue(
            all(
                item.execution_start_utc_ms <= item.occurred_at_utc_ms
                <= item.execution_end_utc_ms
                for item in script_exposures
            )
        )
        self.assertEqual(len(sqlite_output.skill_exposures), 1)
        self.assertEqual(
            sqlite_output.skill_exposures[0].exposure_evidence_kind,
            "skill_invocation",
        )

    def test_codex_collector_and_idempotent_second_run(self) -> None:
        adapter = CodexCollectorAdapter()
        src = FIXTURES_DIR / "codex.jsonl"
        out1 = adapter.collect(src, device_id="dev-primary", now_utc_ms=1_775_800_000_000)

        self.assertEqual(out1.source_kind, "codex_session")
        self.assertEqual(out1.agent_host, "codex")
        self.assertEqual(len(out1.sessions), 1)
        self.assertEqual(out1.sessions[0].external_session_id, "sess-codex-001")
        self.assertEqual(out1.sessions[0].reasoning_level, "high")
        self.assertEqual(out1.sessions[0].total_input_tokens, 720)
        self.assertEqual(len(out1.tool_events), 1)
        self.assertEqual(out1.tool_events[0].is_error, 0)
        self.assertEqual({e.exposure_kind for e in out1.skill_exposures}, {"skill_md", "script"})

        out2 = adapter.collect(
            src,
            device_id="dev-primary",
            prev_generation=out1.generation,
            prev_watermark=out1.watermark,
            now_utc_ms=1_775_800_001_000,
        )
        self.assertEqual(out2.sessions, ())
        self.assertEqual(out2.tool_events, ())

    def test_info_flow_collector_current_names_and_legacy_aliases(self) -> None:
        adapter = InfoFlowCollectorAdapter()
        src = FIXTURES_DIR / "info_flow_sample.jsonl"
        out1 = adapter.collect(src, device_id="dev-primary", now_utc_ms=1_775_800_000_000)

        self.assertEqual(out1.source_kind, "info_flow_event")
        self.assertIsNone(out1.agent_host)
        self.assertIsNone(out1.generation.agent_host)
        self.assertEqual(len(out1.info_flow_events), 5)

        by_id = {e.flow_event_natural_id: e for e in out1.info_flow_events}
        # Formal current names
        self.assertEqual(by_id["if-001"].channel_name, "email_digest")
        self.assertEqual(by_id["if-001"].source_alias, "email-digest")
        self.assertEqual(by_id["if-001"].anomaly_kind, "missed_reply")
        self.assertEqual(by_id["if-002"].channel_name, "daily_brief")
        self.assertEqual(by_id["if-002"].source_alias, "work-context")
        self.assertEqual(by_id["if-002"].anomaly_kind, "summary_mismatch")
        # Legacy alias compatibility + fail-closed work quarantine
        self.assertEqual(by_id["if-003"].channel_name, "email_digest")
        self.assertEqual(by_id["if-003"].source_alias, "wat-email")
        self.assertEqual(by_id["if-003"].anomaly_kind, "duplicate_push")
        self.assertEqual(by_id["if-003"].privacy_tier, "work")
        self.assertEqual(by_id["if-003"].scope_id, "work_quarantine")
        self.assertEqual(by_id["if-004"].channel_name, "teams")
        self.assertEqual(by_id["if-004"].source_alias, "wat-teams")
        self.assertEqual(by_id["if-004"].anomaly_kind, "ring5_escape")
        self.assertEqual(by_id["if-005"].channel_name, "daily_brief")
        self.assertEqual(by_id["if-005"].source_alias, "wat-context")

        # Idempotent second run
        out2 = adapter.collect(
            src,
            device_id="dev-primary",
            prev_generation=out1.generation,
            prev_watermark=out1.watermark,
            now_utc_ms=1_775_800_001_000,
        )
        self.assertEqual(out2.info_flow_events, ())

    def test_falcon_jev_collector_quarantines_unknown_source_and_never_forges_evidence_bundle(self) -> None:
        helper = _load_fixture_helper("falcon_sample.py")
        with tempfile.TemporaryDirectory() as tmp:
            db_path = helper.build_falcon_sample_db(Path(tmp) / "falcon.sqlite")
            adapter = FalconJevCollector(known_public_skills=frozenset({"public-demo-skill"}))
            out1 = adapter.collect(db_path, device_id="dev-primary", now_utc_ms=1_775_800_000_000)

            self.assertEqual(out1.source_kind, "falcon_jev")
            self.assertIsNone(out1.agent_host)
            self.assertIsNone(out1.generation.agent_host)
            self.assertEqual(out1.sessions, ())
            self.assertEqual(out1.tool_events, ())
            self.assertEqual(out1.skill_exposures, ())
            self.assertFalse(hasattr(out1, "evidence_bundles"))
            self.assertEqual(len(out1.jev_observations), 4)

            by_q = {o.question_id: o for o in out1.jev_observations}

            # Registered public skill -> public / global_public, high_confidence, confirmed
            self.assertEqual(by_q["src:q-001"].privacy_tier, "public")
            self.assertEqual(by_q["src:q-001"].scope_id, "global_public")
            self.assertEqual(by_q["src:q-001"].jev_band, "high_confidence")
            self.assertEqual(by_q["src:q-001"].owner_review_status, "confirmed")
            self.assertEqual(by_q["src:q-001"].owner_agreed, 1)

            # Unregistered source -> fail-closed work / work_quarantine (NEVER public!)
            self.assertEqual(by_q["src:q-002"].privacy_tier, "work")
            self.assertEqual(by_q["src:q-002"].scope_id, "work_quarantine")
            self.assertEqual(by_q["src:q-002"].jev_band, "grey_zone")
            self.assertEqual(by_q["src:q-002"].owner_review_status, "unreviewed")
            self.assertIsNone(by_q["src:q-002"].owner_agreed)

            # Low confidence + owner overridden
            self.assertEqual(by_q["src:q-003"].jev_band, "low_confidence")
            self.assertEqual(by_q["src:q-003"].owner_review_status, "overridden")
            self.assertEqual(by_q["src:q-003"].owner_override_label, "pass")
            self.assertEqual(by_q["src:q-003"].owner_agreed, 0)

            # High confidence score with margin < 0.25 -> grey_zone
            self.assertEqual(by_q["src:q-004"].jev_band, "grey_zone")

            # Injectable thresholds test
            self.assertEqual(compute_jev_band(0.82, 0.10, jev_min_margin=0.05), "high_confidence")

            # Idempotent second run -> 0 new observations
            out2 = adapter.collect(
                db_path,
                device_id="dev-primary",
                prev_generation=out1.generation,
                prev_watermark=out1.watermark,
                now_utc_ms=1_775_800_001_000,
            )
            self.assertEqual(out2.jev_observations, ())

    def test_opaque_logical_source_uris_never_embed_raw_basename_or_pii(self) -> None:
        """P0: source_natural_key & pointer_uri are opaque SHA-256 IDs with zero raw filename/PII."""
        with tempfile.TemporaryDirectory() as tmp:
            synthetic_uuid = "-".join(("123e4567", "e89b", "12d3", "a456", "426614174000"))
            pii_name = f"alice@example.com_{synthetic_uuid}.jsonl"
            dir_a = Path(tmp) / "a"
            dir_b = Path(tmp) / "b"
            dir_a.mkdir()
            dir_b.mkdir()
            p_a = dir_a / pii_name
            p_b = dir_b / pii_name
            sample = (FIXTURES_DIR / "pi.jsonl").read_bytes()
            p_a.write_bytes(sample)
            p_b.write_bytes(sample)

            adapter = PiCollectorAdapter()
            out_a = adapter.collect(p_a, device_id="dev-primary", now_utc_ms=1_775_800_000_000)
            out_b = adapter.collect(p_b, device_id="dev-primary", now_utc_ms=1_775_800_000_000)

            for out in (out_a, out_b):
                self.assertRegex(out.generation.source_natural_key, r"^src-[0-9a-f]{24}$")
                self.assertEqual(
                    out.generation.pointer_uri,
                    f"rsi-source://dev-primary/pi_session/{out.generation.source_natural_key}",
                )
                self.assertNotIn("alice@example.com", out.generation.pointer_uri)
                self.assertNotIn("123e4567", out.generation.pointer_uri)
                self.assertNotIn(pii_name, out.generation.pointer_uri)
                self.assertNotIn(tmp, out.generation.pointer_uri)

            # Collision resistance: same basename in different directories -> distinct logical IDs
            self.assertNotEqual(out_a.generation.source_natural_key, out_b.generation.source_natural_key)

            # Explicit logical_source_key override produces deterministic opaque key
            out_c1 = adapter.collect(p_a, device_id="dev-primary", logical_source_key="logical-slot-1")
            out_c2 = adapter.collect(p_b, device_id="dev-primary", logical_source_key="logical-slot-1")
            self.assertEqual(out_c1.generation.source_natural_key, out_c2.generation.source_natural_key)
            self.assertRegex(out_c1.generation.source_natural_key, r"^src-[0-9a-f]{24}$")

    def test_untrusted_self_declared_public_event_is_quarantined_fail_closed(self) -> None:
        """P0: Untrusted JSON claiming privacy_tier=public is quarantined unless explicitly registered."""
        # Default PiCollectorAdapter has no trusted_public_repos -> pi.jsonl's repo-demo MUST quarantine!
        src = FIXTURES_DIR / "pi.jsonl"
        untrusted_out = PiCollectorAdapter().collect(src, device_id="dev-primary", now_utc_ms=1_775_800_000_000)
        by_id = {s.external_session_id: s for s in untrusted_out.sessions}
        self.assertEqual(by_id["sess-pi-001"].privacy_tier, "work")
        self.assertEqual(by_id["sess-pi-001"].scope_id, "work_quarantine")
        for exp in untrusted_out.skill_exposures:
            self.assertEqual(exp.privacy_tier, "work")
            self.assertEqual(exp.scope_id, "work_quarantine")

        # Explicitly registering repo-demo allows public/global_public, while work stays work
        trusted_out = PiCollectorAdapter(trusted_public_repos=frozenset({"repo-demo"})).collect(
            src, device_id="dev-primary", now_utc_ms=1_775_800_000_000
        )
        t_by_id = {s.external_session_id: s for s in trusted_out.sessions}
        self.assertEqual(t_by_id["sess-pi-001"].privacy_tier, "public")
        self.assertEqual(t_by_id["sess-pi-001"].scope_id, "global_public")
        self.assertEqual(t_by_id["sess-pi-bare"].privacy_tier, "work")
        self.assertEqual(t_by_id["sess-pi-bare"].scope_id, "work_team_a")

        # InfoFlow untrusted public claim is also quarantined
        with tempfile.TemporaryDirectory() as tmp:
            if_path = Path(tmp) / "spoof_if.jsonl"
            if_path.write_text(
                json.dumps(
                    {
                        "event_id": "if-spoof",
                        "channel": "email-digest",
                        "anomaly_kind": "missed_reply",
                        "severity": "p1",
                        "privacy_tier": "public",
                        "scope_id": "global_public",
                        "occurred_at": "2026-04-10T07:00:00Z",
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            if_out = InfoFlowCollectorAdapter().collect(if_path, device_id="dev-primary")
            self.assertEqual(len(if_out.info_flow_events), 1)
            self.assertEqual(if_out.info_flow_events[0].privacy_tier, "work")
            self.assertEqual(if_out.info_flow_events[0].scope_id, "work_quarantine")

    def test_falcon_unregistered_source_id_cannot_spoof_public_inline_name(self) -> None:
        """P0: Falcon must strictly join requests.source_id -> sources.id and quarantine spoofing/conflicts."""
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "falcon_spoof.sqlite"
            conn = sqlite3.connect(db_path)
            try:
                conn.executescript(
                    """
                    CREATE TABLE sources (id TEXT PRIMARY KEY, name TEXT NOT NULL);
                    CREATE TABLE requests (
                        id TEXT PRIMARY KEY,
                        source_id TEXT,
                        source_name TEXT,
                        skill_slug TEXT,
                        latency_ms INTEGER DEFAULT 0,
                        created_at TEXT
                    );
                    CREATE TABLE questions (
                        id TEXT PRIMARY KEY,
                        request_id TEXT NOT NULL,
                        source_name TEXT,
                        skill_slug TEXT,
                        question_type TEXT NOT NULL,
                        fingerprint_key TEXT,
                        result_label TEXT,
                        confidence REAL,
                        margin REAL,
                        latency_ms INTEGER,
                        created_at TEXT
                    );
                    CREATE TABLE reviews (
                        id TEXT PRIMARY KEY,
                        question_id TEXT NOT NULL,
                        status TEXT NOT NULL,
                        override_label TEXT,
                        reviewed_at TEXT
                    );
                    """
                )
                conn.execute("INSERT INTO sources VALUES ('src-pub', 'public-demo-skill')")
                # 1) Unregistered source_id trying to spoof public inline source_name & skill_slug
                conn.execute(
                    "INSERT INTO requests VALUES ('req-spoof', 'src-missing', 'public-demo-skill', 'public-demo-skill', 100, '2026-04-10T08:00:00Z')"
                )
                conn.execute(
                    "INSERT INTO questions VALUES ('q-spoof', 'req-spoof', 'public-demo-skill', 'public-demo-skill', 'choice', 'fp-1', 'pass', 0.95, 0.50, 100, '2026-04-10T08:00:01Z')"
                )
                # 2) Registered public source_id, but conflicting inline skill_slug -> MUST quarantine!
                conn.execute(
                    "INSERT INTO requests VALUES ('req-conflict', 'src-pub', 'public-demo-skill', 'internal-secret-skill', 100, '2026-04-10T08:01:00Z')"
                )
                conn.execute(
                    "INSERT INTO questions VALUES ('q-conflict', 'req-conflict', NULL, 'internal-secret-skill', 'choice', 'fp-2', 'pass', 0.95, 0.50, 100, '2026-04-10T08:01:01Z')"
                )
                # 3) Clean registered public source_id with matching inline skill_slug -> allowed public
                conn.execute(
                    "INSERT INTO requests VALUES ('req-ok', 'src-pub', 'public-demo-skill', 'public-demo-skill', 100, '2026-04-10T08:02:00Z')"
                )
                conn.execute(
                    "INSERT INTO questions VALUES ('q-ok', 'req-ok', NULL, 'public-demo-skill', 'choice', 'fp-3', 'pass', 0.95, 0.50, 100, '2026-04-10T08:02:01Z')"
                )
                conn.commit()
            finally:
                conn.close()

            adapter = FalconJevCollector(known_public_skills=frozenset({"public-demo-skill"}))
            out = adapter.collect(db_path, device_id="dev-primary", now_utc_ms=1_775_800_000_000)
            by_q = {o.question_id: o for o in out.jev_observations}

            self.assertEqual(by_q["src:q-spoof"].source_name, "unknown_source")
            self.assertEqual(by_q["src:q-spoof"].privacy_tier, "work")
            self.assertEqual(by_q["src:q-spoof"].scope_id, "work_quarantine")

            self.assertEqual(by_q["src:q-conflict"].privacy_tier, "work")
            self.assertEqual(by_q["src:q-conflict"].scope_id, "work_quarantine")

            self.assertEqual(by_q["src:q-ok"].source_name, "public-demo-skill")
            self.assertEqual(by_q["src:q-ok"].privacy_tier, "public")
            self.assertEqual(by_q["src:q-ok"].scope_id, "global_public")

    def test_split_poll_vs_oneshot_exact_parity_codex_and_claude(self) -> None:
        """P1: Split-poll across Codex and Claude Code matches one-shot byte-for-byte."""
        fixed_now = 1_775_800_000_000

        # --- Codex: header + function_call in Poll 1, function_call_output + token_count in Poll 2 ---
        with tempfile.TemporaryDirectory() as tmp:
            codex_lines = (FIXTURES_DIR / "codex.jsonl").read_bytes().splitlines(keepends=True)
            self.assertGreaterEqual(len(codex_lines), 5)
            path = Path(tmp) / "codex_growing.jsonl"
            adapter = CodexCollectorAdapter()

            # Poll 1: lines 0..2 (session_meta, user_message, function_call)
            path.write_bytes(b"".join(codex_lines[:3]))
            p1 = adapter.collect(path, device_id="dev-primary", now_utc_ms=fixed_now)
            self.assertEqual(len(p1.sessions), 1)
            self.assertEqual(p1.sessions[0].external_session_id, "sess-codex-001")
            self.assertEqual(len(p1.tool_events), 1)
            self.assertIsNone(p1.tool_events[0].exit_code)

            # Poll 2: append lines 3..end (function_call_output, token_count) with single open() check
            with open(path, "ab") as fh:
                fh.write(b"".join(codex_lines[3:]))

            real_open = builtins.open
            open_calls: list[int] = []

            def counting_open(*args, **kwargs):
                open_calls.append(1)
                return real_open(*args, **kwargs)

            with mock.patch("builtins.open", side_effect=counting_open):
                p2 = adapter.collect(
                    path,
                    device_id="dev-primary",
                    prev_generation=p1.generation,
                    prev_watermark=p1.watermark,
                    now_utc_ms=fixed_now,
                )
            self.assertEqual(len(open_calls), 1, "Split-poll reconstruction MUST use a single open() FD")
            self.assertFalse(p2.rotated)

            oneshot = adapter.collect(path, device_id="dev-primary", now_utc_ms=fixed_now)
            self.assertEqual(p2.sessions, oneshot.sessions)
            self.assertEqual(p2.tool_events, oneshot.tool_events)
            self.assertEqual(p2.skill_exposures, oneshot.skill_exposures)
            self.assertEqual(p2.watermark.watermark_byte_offset, oneshot.watermark.watermark_byte_offset)
            self.assertEqual(p2.watermark.consumed_prefix_sha256, oneshot.watermark.consumed_prefix_sha256)

        # --- Claude Code: tool_use in Poll 1, tool_result in Poll 2 ---
        with tempfile.TemporaryDirectory() as tmp:
            claude_lines = (FIXTURES_DIR / "claude.jsonl").read_bytes().splitlines(keepends=True)
            self.assertEqual(len(claude_lines), 3)
            path = Path(tmp) / "claude_growing.jsonl"
            adapter_c = ClaudeCodeCollectorAdapter(trusted_public_repos=frozenset({"repo-demo"}))

            path.write_bytes(b"".join(claude_lines[:2]))
            c1 = adapter_c.collect(path, device_id="dev-primary", now_utc_ms=fixed_now)
            self.assertEqual(len(c1.tool_events), 2)
            self.assertEqual({t.is_error for t in c1.tool_events}, {0})

            with open(path, "ab") as fh:
                fh.write(claude_lines[2])
            c2 = adapter_c.collect(
                path,
                device_id="dev-primary",
                prev_generation=c1.generation,
                prev_watermark=c1.watermark,
                now_utc_ms=fixed_now,
            )
            self.assertFalse(c2.rotated)
            oneshot_c = adapter_c.collect(path, device_id="dev-primary", now_utc_ms=fixed_now)
            self.assertEqual(c2.sessions, oneshot_c.sessions)
            self.assertEqual(c2.tool_events, oneshot_c.tool_events)
            self.assertEqual(c2.skill_exposures, oneshot_c.skill_exposures)

    def test_cindy_sqlite_late_tool_and_session_update_reconciled(self) -> None:
        """P1: Late tool event + updated session fields on same inode are emitted on Poll 2."""
        helper = _load_fixture_helper("cindy_sample.py")
        with tempfile.TemporaryDirectory() as tmp:
            db_path = helper.build_cindy_sample_db(Path(tmp) / "cindy_late.db")
            adapter = CindyCollectorAdapter()

            out1 = adapter.collect(db_path, device_id="dev-primary", now_utc_ms=1_775_800_000_000)
            self.assertEqual(len(out1.sessions), 1)
            self.assertEqual(out1.sessions[0].turn_count, 4)
            self.assertEqual(len(out1.tool_events), 2)

            # Mutate existing DB in-place (same inode, first row id unchanged):
            # append late tool event to existing session + update session turn_count/tokens/ended_at.
            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    """
                    INSERT INTO tool_events VALUES (
                        'cindy-call-3', 'sess-cindy-001', 'bash',
                        '{"command": "python3 skills/cindy-demo/scripts/lint.py --retry"}',
                        1, 2, 55, '2026-04-10T03:06:00Z'
                    )
                    """
                )
                conn.execute(
                    """
                    UPDATE sessions
                    SET turn_count = 6, input_tokens = 1250, ended_at = '2026-04-10T03:07:00Z'
                    WHERE session_id = 'sess-cindy-001'
                    """
                )
                conn.commit()
            finally:
                conn.close()

            out2 = adapter.collect(
                db_path,
                device_id="dev-primary",
                prev_generation=out1.generation,
                prev_watermark=out1.watermark,
                now_utc_ms=1_775_800_005_000,
            )
            self.assertFalse(out2.rotated)
            self.assertEqual(len(out2.sessions), 1)
            self.assertEqual(out2.sessions[0].turn_count, 6)
            self.assertEqual(out2.sessions[0].total_input_tokens, 1250)
            self.assertEqual(len(out2.tool_events), 3)
            by_call = {t.tool_call_natural_id: t for t in out2.tool_events}
            self.assertIn("raw:6:sqlite:3:row:cindy_sqlite:tool_events:rowid:3", by_call)
            self.assertEqual(by_call["raw:6:sqlite:3:row:cindy_sqlite:tool_events:rowid:3"].is_retry_loop, 1)

            # Poll 3 with no further changes -> idempotent empty output
            out3 = adapter.collect(
                db_path,
                device_id="dev-primary",
                prev_generation=out2.generation,
                prev_watermark=out2.watermark,
                now_utc_ms=1_775_800_010_000,
            )
            self.assertEqual(out3.sessions, ())
            self.assertEqual(out3.tool_events, ())

    def test_copilot_sqlite_session_update_and_late_child_event_reconciled(self) -> None:
        """P1: Copilot CLI SQLite detects updated session rows and late child tool events."""
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "copilot_late.db"
            conn = sqlite3.connect(db_path)
            try:
                conn.executescript(
                    """
                    CREATE TABLE copilot_sessions (
                        session_id TEXT PRIMARY KEY,
                        repo_id TEXT,
                        privacy_tier TEXT,
                        scope_id TEXT,
                        model_id TEXT,
                        reasoning_level TEXT,
                        topic_cluster TEXT,
                        turn_count INTEGER,
                        prompt_tokens INTEGER,
                        completion_tokens INTEGER,
                        started_at TEXT,
                        ended_at TEXT
                    );
                    CREATE TABLE copilot_tool_events (
                        call_id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL,
                        tool_name TEXT NOT NULL,
                        arguments_json TEXT,
                        is_error INTEGER DEFAULT 0,
                        exit_code INTEGER,
                        duration_ms INTEGER,
                        occurred_at TEXT
                    );
                    """
                )
                conn.execute(
                    """
                    INSERT INTO copilot_sessions VALUES (
                        'cop-s1', 'repo-cli', 'single_repo', 'repo_cli',
                        'gpt-5', 'medium', 'cli', 2, 300, 100,
                        '2026-04-10T04:00:00Z', '2026-04-10T04:01:00Z'
                    )
                    """
                )
                conn.commit()
            finally:
                conn.close()

            adapter = CopilotCLICollectorAdapter()
            out1 = adapter.collect(db_path, device_id="dev-primary", now_utc_ms=1_775_800_000_000)
            self.assertEqual(len(out1.sessions), 1)
            self.assertEqual(out1.sessions[0].turn_count, 2)
            self.assertEqual(out1.sessions[0].is_bare_chat, 1)
            self.assertEqual(len(out1.tool_events), 0)

            # Add late child tool event + update session turn_count
            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    """
                    INSERT INTO copilot_tool_events VALUES (
                        'cop-t1', 'cop-s1', 'bash', '{"command": "python3 -m unittest"}',
                        0, 0, 42, '2026-04-10T04:02:00Z'
                    )
                    """
                )
                conn.execute(
                    "UPDATE copilot_sessions SET turn_count = 4, ended_at = '2026-04-10T04:03:00Z' WHERE session_id = 'cop-s1'"
                )
                conn.commit()
            finally:
                conn.close()

            out2 = adapter.collect(
                db_path,
                device_id="dev-primary",
                prev_generation=out1.generation,
                prev_watermark=out1.watermark,
                now_utc_ms=1_775_800_005_000,
            )
            self.assertFalse(out2.rotated)
            self.assertEqual(len(out2.sessions), 1)
            self.assertEqual(out2.sessions[0].turn_count, 4)
            self.assertEqual(out2.sessions[0].is_bare_chat, 0)
            self.assertEqual(len(out2.tool_events), 1)
            self.assertEqual(
                out2.tool_events[0].tool_call_natural_id,
                "raw:6:sqlite:3:row:copilot_sqlite:copilot_tool_events:rowid:1",
            )

            out3 = adapter.collect(
                db_path,
                device_id="dev-primary",
                prev_generation=out2.generation,
                prev_watermark=out2.watermark,
                now_utc_ms=1_775_800_010_000,
            )
            self.assertEqual(out3.sessions, ())
            self.assertEqual(out3.tool_events, ())

    def test_falcon_sqlite_late_review_and_review_update_reconciled(self) -> None:
        """P1: Late review added or updated for an already-ingested question is re-emitted on Poll 2/3."""
        helper = _load_fixture_helper("falcon_sample.py")
        with tempfile.TemporaryDirectory() as tmp:
            db_path = helper.build_falcon_sample_db(Path(tmp) / "falcon_late.sqlite")
            adapter = FalconJevCollector(known_public_skills=frozenset({"public-demo-skill"}))

            out1 = adapter.collect(db_path, device_id="dev-primary", now_utc_ms=1_775_800_000_000)
            by_q1 = {o.question_id: o for o in out1.jev_observations}
            self.assertEqual(by_q1["src:q-002"].owner_review_status, "unreviewed")
            self.assertIsNone(by_q1["src:q-002"].owner_agreed)

            # Insert late review on already-ingested q-002
            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    "INSERT INTO reviews VALUES ('rev-late', 'q-002', 'overridden', 'reject', '2026-04-10T09:00:00Z')"
                )
                conn.commit()
            finally:
                conn.close()

            out2 = adapter.collect(
                db_path,
                device_id="dev-primary",
                prev_generation=out1.generation,
                prev_watermark=out1.watermark,
                now_utc_ms=1_775_800_005_000,
            )
            self.assertFalse(out2.rotated)
            by_q2 = {o.question_id: o for o in out2.jev_observations}
            self.assertEqual(by_q2["src:q-002"].owner_review_status, "overridden")
            self.assertEqual(by_q2["src:q-002"].owner_override_label, "reject")
            self.assertEqual(by_q2["src:q-002"].owner_agreed, 0)
            self.assertIsNotNone(by_q2["src:q-002"].owner_reviewed_at_utc_ms)

            # Update existing review row in-place (same row count!) -> must still detect & re-emit
            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    "UPDATE reviews SET status = 'confirmed', override_label = NULL WHERE id = 'rev-late'"
                )
                conn.commit()
            finally:
                conn.close()

            out3 = adapter.collect(
                db_path,
                device_id="dev-primary",
                prev_generation=out2.generation,
                prev_watermark=out2.watermark,
                now_utc_ms=1_775_800_010_000,
            )
            self.assertFalse(out3.rotated)
            by_q3 = {o.question_id: o for o in out3.jev_observations}
            self.assertEqual(by_q3["src:q-002"].owner_review_status, "confirmed")
            self.assertIsNone(by_q3["src:q-002"].owner_override_label)
            self.assertEqual(by_q3["src:q-002"].owner_agreed, 1)

            # Poll 4 with no changes -> idempotent empty
            out4 = adapter.collect(
                db_path,
                device_id="dev-primary",
                prev_generation=out3.generation,
                prev_watermark=out3.watermark,
                now_utc_ms=1_775_800_015_000,
            )
            self.assertEqual(out4.jev_observations, ())

    def test_falcon_independent_inline_slug_conflict_and_strict_sources_id_join(self) -> None:
        """P0: Falcon validates request.skill_slug and question.skill_slug independently and joins ONLY sources.id."""
        with tempfile.TemporaryDirectory() as tmp:
            # 1) Conflicting request.skill_slug masked by matching question.skill_slug -> MUST quarantine!
            db_path = Path(tmp) / "falcon_indep.sqlite"
            conn = sqlite3.connect(db_path)
            try:
                conn.executescript(
                    """
                    CREATE TABLE sources (id TEXT, name TEXT);
                    CREATE TABLE requests (
                        id TEXT PRIMARY KEY,
                        source_id TEXT,
                        source_name TEXT,
                        skill_slug TEXT,
                        latency_ms INTEGER DEFAULT 0,
                        created_at TEXT
                    );
                    CREATE TABLE questions (
                        id TEXT PRIMARY KEY,
                        request_id TEXT NOT NULL,
                        source_name TEXT,
                        skill_slug TEXT,
                        question_type TEXT NOT NULL,
                        fingerprint_key TEXT,
                        result_label TEXT,
                        confidence REAL,
                        margin REAL,
                        latency_ms INTEGER,
                        created_at TEXT
                    );
                    CREATE TABLE reviews (
                        id TEXT PRIMARY KEY,
                        question_id TEXT NOT NULL,
                        status TEXT NOT NULL,
                        override_label TEXT,
                        reviewed_at TEXT
                    );
                    """
                )
                conn.execute("INSERT INTO sources VALUES ('src-pub', 'public-demo-skill')")
                # Duplicate conflicting sources.id rows -> MUST quarantine fail-closed!
                conn.execute("INSERT INTO sources VALUES ('src-dup', 'public-demo-skill')")
                conn.execute("INSERT INTO sources VALUES ('src-dup', 'other-skill')")

                # Request has conflicting skill_slug, while Question has matching public skill_slug
                conn.execute(
                    "INSERT INTO requests VALUES ('req-masked', 'src-pub', 'public-demo-skill', 'conflicting-req-skill', 50, '2026-04-10T08:00:00Z')"
                )
                conn.execute(
                    "INSERT INTO questions VALUES ('q-masked', 'req-masked', 'public-demo-skill', 'public-demo-skill', 'choice', 'fp-masked', 'pass', 0.95, 0.50, 50, '2026-04-10T08:00:01Z')"
                )
                # Duplicate sources.id lookup
                conn.execute(
                    "INSERT INTO requests VALUES ('req-dup', 'src-dup', 'public-demo-skill', 'public-demo-skill', 50, '2026-04-10T08:01:00Z')"
                )
                conn.execute(
                    "INSERT INTO questions VALUES ('q-dup', 'req-dup', 'public-demo-skill', 'public-demo-skill', 'choice', 'fp-dup', 'pass', 0.95, 0.50, 50, '2026-04-10T08:01:01Z')"
                )
                conn.commit()
            finally:
                conn.close()

            adapter = FalconJevCollector(known_public_skills=frozenset({"public-demo-skill"}))
            out = adapter.collect(db_path, device_id="dev-primary", now_utc_ms=1_775_800_000_000)
            by_q = {o.question_id: o for o in out.jev_observations}

            self.assertEqual(by_q["src:q-masked"].privacy_tier, "work")
            self.assertEqual(by_q["src:q-masked"].scope_id, "work_quarantine")
            self.assertEqual(by_q["src:q-dup"].source_name, "unknown_source")
            self.assertEqual(by_q["src:q-dup"].privacy_tier, "work")
            self.assertEqual(by_q["src:q-dup"].scope_id, "work_quarantine")

            # 2) sources table with `source_id` column ONLY (no matching `id`) -> MUST NOT fallback; quarantine!
            db_fallback = Path(tmp) / "falcon_source_id_only.sqlite"
            conn2 = sqlite3.connect(db_fallback)
            try:
                conn2.executescript(
                    """
                    CREATE TABLE sources (source_id TEXT PRIMARY KEY, name TEXT NOT NULL);
                    CREATE TABLE requests (
                        id TEXT PRIMARY KEY,
                        source_id TEXT,
                        skill_slug TEXT,
                        latency_ms INTEGER DEFAULT 0,
                        created_at TEXT
                    );
                    CREATE TABLE questions (
                        id TEXT PRIMARY KEY,
                        request_id TEXT NOT NULL,
                        skill_slug TEXT,
                        question_type TEXT NOT NULL,
                        fingerprint_key TEXT,
                        result_label TEXT,
                        confidence REAL,
                        margin REAL,
                        latency_ms INTEGER,
                        created_at TEXT
                    );
                    CREATE TABLE reviews (
                        id TEXT PRIMARY KEY,
                        question_id TEXT NOT NULL,
                        status TEXT NOT NULL,
                        override_label TEXT,
                        reviewed_at TEXT
                    );
                    """
                )
                conn2.execute("INSERT INTO sources VALUES ('src-pub', 'public-demo-skill')")
                conn2.execute(
                    "INSERT INTO requests VALUES ('req-1', 'src-pub', 'public-demo-skill', 50, '2026-04-10T08:00:00Z')"
                )
                conn2.execute(
                    "INSERT INTO questions VALUES ('q-1', 'req-1', 'public-demo-skill', 'choice', 'fp-1', 'pass', 0.95, 0.50, 50, '2026-04-10T08:00:01Z')"
                )
                conn2.commit()
            finally:
                conn2.close()

            out_fb = adapter.collect(db_fallback, device_id="dev-primary", now_utc_ms=1_775_800_000_000)
            self.assertEqual(len(out_fb.jev_observations), 1)
            obs = out_fb.jev_observations[0]
            self.assertEqual(obs.source_name, "unknown_source")
            self.assertEqual(obs.privacy_tier, "work")
            self.assertEqual(obs.scope_id, "work_quarantine")

    def test_invalid_device_id_rejected_before_pointer_uri(self) -> None:
        """P1: Strict device_id validation rejects traversal, encoding, whitespace, and empty strings."""
        invalid_ids = [
            "",
            "dev/../evil",
            "dev..evil",
            "dev%2fbad",
            "dev/bad",
            "dev\\bad",
            "dev bad",
            "dev-primary\n",
            "a" * 65,
        ]
        for bad_id in invalid_ids:
            with self.assertRaises(ValueError, msg=f"Expected ValueError for device_id={bad_id!r}"):
                build_logical_pointer_uri(bad_id, "pi_session", "src-0123456789abcdef01234567")

        # Valid device_id passes
        uri = build_logical_pointer_uri("dev-primary_01.local", "pi_session", "src-0123456789abcdef01234567")
        self.assertEqual(uri, "rsi-source://dev-primary_01.local/pi_session/src-0123456789abcdef01234567")

        # Also rejected inside build_generation_and_watermark & collector.collect
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "pi.jsonl"
            p.write_bytes((FIXTURES_DIR / "pi.jsonl").read_bytes())
            read_res = read_incremental_file(p)
            with self.assertRaises(ValueError):
                build_generation_and_watermark(
                    device_id="dev/../evil",
                    source_kind="pi_session",
                    agent_host="pi",
                    source_path=p,
                    read_result=read_res,
                    prev_generation=None,
                    now_utc_ms=1_775_800_000_000,
                )
            with self.assertRaises(ValueError):
                PiCollectorAdapter().collect(p, device_id="dev%2fbad", now_utc_ms=1_775_800_000_000)

    def test_provisional_partial_first_line_watermark_and_clean_completion(self) -> None:
        """P1: Partial first line marks provisional watermark and completes into gen-1 without false rotation."""
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "provisional.jsonl"
            line1 = b'{"session_id":"sess-p1","type":"message","role":"user","timestamp":"2026-04-10T08:00:00Z","content":"hi"}\n'

            # Poll 1: unterminated partial first line
            log_path.write_bytes(line1[:25])
            adapter = PiCollectorAdapter()
            out1 = adapter.collect(log_path, device_id="dev-primary", now_utc_ms=1_775_800_000_000)
            self.assertFalse(out1.rotated)
            self.assertEqual(out1.generation.generation_token, "gen-1")
            self.assertEqual(out1.generation.first_line_sha256, EMPTY_SHA256)
            self.assertEqual(out1.watermark.watermark_byte_offset, 0)
            self.assertEqual(out1.watermark.collection_status, "partial")
            self.assertEqual(out1.sessions, ())

            # Poll 2: complete first line -> cleanly completes into gen-1 without rotation
            with open(log_path, "ab") as fh:
                fh.write(line1[25:])
            out2 = adapter.collect(
                log_path,
                device_id="dev-primary",
                prev_generation=out1.generation,
                prev_watermark=out1.watermark,
                now_utc_ms=1_775_800_001_000,
            )
            self.assertFalse(out2.rotated)
            self.assertEqual(out2.generation.generation_token, "gen-1")
            self.assertEqual(out2.generation.first_line_sha256, sha256_bytes(line1))
            self.assertEqual(out2.watermark.watermark_byte_offset, len(line1))
            self.assertEqual(out2.watermark.collection_status, "ok")
            self.assertEqual(len(out2.sessions), 1)

    def test_interleaved_jsonl_sessions_byte_exact_excerpt_sha256(self) -> None:
        """P1: Interleaved JSONL sessions hash exact contiguous file_bytes[byte_start:byte_end]."""
        with tempfile.TemporaryDirectory() as tmp:
            # Pi interleaved sessions (A, B, A)
            pi_path = Path(tmp) / "pi_interleaved.jsonl"
            pi_lines = [
                json.dumps({"session_id": "s-A", "type": "message", "role": "user", "timestamp": "2026-04-10T08:00:00Z", "content": "a1"}),
                json.dumps({"session_id": "s-B", "type": "message", "role": "user", "timestamp": "2026-04-10T08:00:01Z", "content": "b1"}),
                json.dumps({"session_id": "s-A", "type": "message", "role": "assistant", "timestamp": "2026-04-10T08:00:02Z", "content": "a2"}),
            ]
            pi_bytes = ("\n".join(pi_lines) + "\n").encode("utf-8")
            pi_path.write_bytes(pi_bytes)

            for adapter in (
                PiCollectorAdapter(),
                ClaudeCodeCollectorAdapter(),
                CodexCollectorAdapter(),
                CopilotCLICollectorAdapter(),
                CindyCollectorAdapter(),
            ):
                out = adapter.collect(pi_path, device_id="dev-primary", now_utc_ms=1_775_800_000_000)
                self.assertEqual(len(out.sessions), 2, msg=f"Failed interleaved session count for {adapter.source_kind}")
                for s in out.sessions:
                    expected_sha = sha256_bytes(pi_bytes[s.byte_offset_start:s.byte_offset_end])
                    self.assertEqual(
                        s.excerpt_sha256,
                        expected_sha,
                        msg=f"Byte-exact slice mismatch for {adapter.source_kind} session {s.external_session_id}",
                    )

    def test_claude_and_codex_widened_tool_span_byte_exact_excerpt_sha256(self) -> None:
        """P1: Claude Code & Codex widened tool call+result spans hash exact file_bytes[start:end]."""
        # Claude Code
        claude_path = FIXTURES_DIR / "claude.jsonl"
        claude_bytes = claude_path.read_bytes()
        claude_out = ClaudeCodeCollectorAdapter().collect(
            claude_path, device_id="dev-primary", now_utc_ms=1_775_800_000_000
        )
        self.assertGreaterEqual(len(claude_out.tool_events), 1)
        widened_claude = [t for t in claude_out.tool_events if b"\n" in claude_bytes[t.byte_offset_start:t.byte_offset_end][:-1]]
        self.assertGreaterEqual(len(widened_claude), 1)
        for t in claude_out.tool_events:
            self.assertEqual(
                t.excerpt_sha256,
                sha256_bytes(claude_bytes[t.byte_offset_start:t.byte_offset_end]),
            )

        # Codex
        codex_path = FIXTURES_DIR / "codex.jsonl"
        codex_bytes = codex_path.read_bytes()
        codex_out = CodexCollectorAdapter().collect(
            codex_path, device_id="dev-primary", now_utc_ms=1_775_800_000_000
        )
        self.assertGreaterEqual(len(codex_out.tool_events), 1)
        widened_codex = [t for t in codex_out.tool_events if b"\n" in codex_bytes[t.byte_offset_start:t.byte_offset_end][:-1]]
        self.assertGreaterEqual(len(widened_codex), 1)
        for t in codex_out.tool_events:
            self.assertEqual(
                t.excerpt_sha256,
                sha256_bytes(codex_bytes[t.byte_offset_start:t.byte_offset_end]),
            )

    def test_cindy_and_copilot_sqlite_canonical_json_byte_offsets(self) -> None:
        """P1: Cindy & Copilot SQLite rows set byte_offset_start=0 and byte_offset_end=len(canonical_bytes)."""
        with tempfile.TemporaryDirectory() as tmp:
            # Cindy SQLite
            cindy_helper = _load_fixture_helper("cindy_sample.py")
            cindy_db = cindy_helper.build_cindy_sample_db(Path(tmp) / "cindy.sqlite")
            cindy_out = CindyCollectorAdapter().collect(
                cindy_db, device_id="dev-primary", now_utc_ms=1_775_800_000_000
            )
            self.assertGreaterEqual(len(cindy_out.sessions), 1)
            self.assertGreaterEqual(len(cindy_out.tool_events), 1)
            for rec in (*cindy_out.sessions, *cindy_out.tool_events, *cindy_out.skill_exposures):
                self.assertEqual(rec.byte_offset_start, 0)
                self.assertGreater(rec.byte_offset_end, 0)

            # Verify exact canonical JSON byte length & hash on first Cindy session row
            conn = open_readonly_sqlite(cindy_db)
            try:
                first_row = dict(
                    conn.execute("SELECT rowid AS _rowid, * FROM sessions ORDER BY rowid ASC LIMIT 1").fetchone()
                )
            finally:
                conn.close()
            expected_bytes = canonical_sqlite_json_bytes(first_row)
            self.assertEqual(cindy_out.sessions[0].byte_offset_end, len(expected_bytes))
            self.assertEqual(cindy_out.sessions[0].excerpt_sha256, sha256_bytes(expected_bytes))

            # Copilot SQLite
            copilot_db = Path(tmp) / "copilot.sqlite"
            cconn = sqlite3.connect(copilot_db)
            try:
                cconn.executescript(
                    """
                    CREATE TABLE copilot_sessions (
                        session_id TEXT PRIMARY KEY,
                        model_id TEXT,
                        turn_count INTEGER,
                        prompt_tokens INTEGER,
                        completion_tokens INTEGER,
                        started_at TEXT,
                        ended_at TEXT
                    );
                    CREATE TABLE copilot_tool_events (
                        call_id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL,
                        tool_name TEXT NOT NULL,
                        arguments_json TEXT,
                        exit_code INTEGER,
                        duration_ms INTEGER,
                        occurred_at TEXT
                    );
                    """
                )
                cconn.execute(
                    "INSERT INTO copilot_sessions VALUES ('cop-s1', 'gpt-5', 2, 100, 50, '2026-04-10T08:00:00Z', '2026-04-10T08:01:00Z')"
                )
                cconn.execute(
                    "INSERT INTO copilot_tool_events VALUES ('cop-t1', 'cop-s1', 'read', '{\"path\":\"skills/demo-skill/SKILL.md\"}', 0, 12, '2026-04-10T08:00:30Z')"
                )
                cconn.commit()
            finally:
                cconn.close()

            cop_out = CopilotCLICollectorAdapter().collect(
                copilot_db, device_id="dev-primary", now_utc_ms=1_775_800_000_000
            )
            self.assertEqual(len(cop_out.sessions), 1)
            self.assertEqual(len(cop_out.tool_events), 1)
            self.assertEqual(len(cop_out.skill_exposures), 1)
            for rec in (*cop_out.sessions, *cop_out.tool_events, *cop_out.skill_exposures):
                self.assertEqual(rec.byte_offset_start, 0)
                self.assertGreater(rec.byte_offset_end, 0)

            rconn = open_readonly_sqlite(copilot_db)
            try:
                cop_row = dict(
                    rconn.execute("SELECT rowid AS _rowid, * FROM copilot_sessions ORDER BY rowid ASC LIMIT 1").fetchone()
                )
                cop_tool_row = dict(
                    rconn.execute("SELECT rowid AS _rowid, * FROM copilot_tool_events ORDER BY rowid ASC LIMIT 1").fetchone()
                )
            finally:
                rconn.close()
            exp_sess_bytes = canonical_sqlite_json_bytes(cop_row)
            exp_tool_bytes = canonical_sqlite_json_bytes(cop_tool_row)
            self.assertEqual(cop_out.sessions[0].byte_offset_end, len(exp_sess_bytes))
            self.assertEqual(cop_out.sessions[0].excerpt_sha256, sha256_bytes(exp_sess_bytes))
            self.assertEqual(cop_out.tool_events[0].byte_offset_end, len(exp_tool_bytes))
            self.assertEqual(cop_out.tool_events[0].excerpt_sha256, sha256_bytes(exp_tool_bytes))
            self.assertEqual(cop_out.skill_exposures[0].byte_offset_end, len(exp_tool_bytes))
            self.assertEqual(cop_out.skill_exposures[0].excerpt_sha256, sha256_bytes(exp_tool_bytes))

    def test_scope_pure_byte_exact_slices_no_mixed_scope_bytes_enclosed(self) -> None:
        """P1: Public session & tool spans NEVER enclose intervening work-scope bytes."""
        fixed_now = 1_775_800_000_000
        trusted_repos = frozenset({"oss-pub"})

        with tempfile.TemporaryDirectory() as tmp:
            # 1) public A (line 1) -> work B (line 2) -> public A (line 3) across all 5 JSONL adapters
            mixed_path = Path(tmp) / "mixed_scopes.jsonl"
            line1 = (
                json.dumps(
                    {
                        "session_id": "sess-pub-A",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "message",
                        "role": "user",
                        "timestamp": "2026-04-10T08:00:00Z",
                        "content": "public-part-1",
                    }
                )
                + "\n"
            ).encode("utf-8")
            line2 = (
                json.dumps(
                    {
                        "session_id": "sess-work-B",
                        "repo_id": "corp-secret",
                        "privacy_tier": "work",
                        "scope_id": "work_secret",
                        "type": "message",
                        "role": "user",
                        "timestamp": "2026-04-10T08:00:01Z",
                        "content": "WORK_SECRET_PAYLOAD_DO_NOT_ENCLOSE",
                    }
                )
                + "\n"
            ).encode("utf-8")
            line3 = (
                json.dumps(
                    {
                        "session_id": "sess-pub-A",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "message",
                        "role": "assistant",
                        "timestamp": "2026-04-10T08:00:02Z",
                        "content": "public-part-2-longer-run-content",
                    }
                )
                + "\n"
            ).encode("utf-8")
            raw = line1 + line2 + line3
            mixed_path.write_bytes(raw)
            work_start = len(line1)
            work_end = len(line1) + len(line2)

            adapters = (
                PiCollectorAdapter(trusted_public_repos=trusted_repos),
                ClaudeCodeCollectorAdapter(trusted_public_repos=trusted_repos),
                CodexCollectorAdapter(trusted_public_repos=trusted_repos),
                CopilotCLICollectorAdapter(trusted_public_repos=trusted_repos),
                CindyCollectorAdapter(trusted_public_repos=trusted_repos),
            )
            for adapter in adapters:
                out = adapter.collect(mixed_path, device_id="dev-primary", now_utc_ms=fixed_now)
                by_id = {s.external_session_id: s for s in out.sessions}
                pub_s = by_id["sess-pub-A"]
                work_s = by_id["sess-work-B"]
                self.assertEqual(pub_s.privacy_tier, "public")
                self.assertEqual(pub_s.scope_id, "global_public")
                self.assertEqual(work_s.privacy_tier, "work")
                # ZERO bytes of work B fall inside public A's [byte_offset_start, byte_offset_end)
                overlaps_work = pub_s.byte_offset_start < work_end and pub_s.byte_offset_end > work_start
                self.assertFalse(
                    overlaps_work,
                    msg=f"{adapter.source_kind} public session span [{pub_s.byte_offset_start}:{pub_s.byte_offset_end}) enclosed work bytes [{work_start}:{work_end})",
                )
                self.assertNotIn(b"WORK_SECRET_PAYLOAD_DO_NOT_ENCLOSE", raw[pub_s.byte_offset_start:pub_s.byte_offset_end])
                # Byte-exact SHA-256 holds 100%
                for s in out.sessions:
                    self.assertEqual(
                        s.excerpt_sha256,
                        sha256_bytes(raw[s.byte_offset_start:s.byte_offset_end]),
                    )

            # 2) Claude Code: public tool_use -> work B -> public tool_result
            claude_mixed = Path(tmp) / "claude_mixed_tool.jsonl"
            c_line1 = (
                json.dumps(
                    {
                        "sessionId": "cl-pub",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "assistant",
                        "timestamp": "2026-04-10T08:00:00Z",
                        "message": {
                            "role": "assistant",
                            "content": [{"type": "tool_use", "id": "tu-mix", "name": "bash", "input": {"command": "echo hi"}}],
                        },
                    }
                )
                + "\n"
            ).encode("utf-8")
            c_line2 = (
                json.dumps(
                    {
                        "sessionId": "cl-work",
                        "repo_id": "corp-secret",
                        "privacy_tier": "work",
                        "type": "user",
                        "timestamp": "2026-04-10T08:00:01Z",
                        "message": {"role": "user", "content": "WORK_SECRET_CLAUDE_LINE"},
                    }
                )
                + "\n"
            ).encode("utf-8")
            c_line3 = (
                json.dumps(
                    {
                        "sessionId": "cl-pub",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "user",
                        "timestamp": "2026-04-10T08:00:02Z",
                        "message": {
                            "role": "user",
                            "content": [{"type": "tool_result", "tool_use_id": "tu-mix", "is_error": True, "content": "boom"}],
                        },
                    }
                )
                + "\n"
            ).encode("utf-8")
            c_raw = c_line1 + c_line2 + c_line3
            claude_mixed.write_bytes(c_raw)
            c_work_start, c_work_end = len(c_line1), len(c_line1) + len(c_line2)

            c_out = ClaudeCodeCollectorAdapter(trusted_public_repos=trusted_repos).collect(
                claude_mixed, device_id="dev-primary", now_utc_ms=fixed_now
            )
            self.assertEqual(len(c_out.tool_events), 1)
            c_tool = c_out.tool_events[0]
            self.assertEqual(c_tool.is_error, 1)
            self.assertEqual(c_tool.exit_code, 1)
            self.assertEqual(c_tool.byte_offset_start, 0)
            self.assertEqual(c_tool.byte_offset_end, len(c_line1))
            self.assertFalse(c_tool.byte_offset_start < c_work_end and c_tool.byte_offset_end > c_work_start)
            self.assertEqual(c_tool.excerpt_sha256, sha256_bytes(c_raw[c_tool.byte_offset_start:c_tool.byte_offset_end]))

            # 3) Codex: public function_call -> work B -> public function_call_output
            codex_mixed = Path(tmp) / "codex_mixed_tool.jsonl"
            x_line1 = (
                json.dumps(
                    {
                        "session_id": "cx-pub",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "response_item",
                        "timestamp": "2026-04-10T08:00:00Z",
                        "payload": {"type": "function_call", "call_id": "cx-mix", "name": "bash", "arguments": "{\"command\":\"ls\"}"},
                    }
                )
                + "\n"
            ).encode("utf-8")
            x_line2 = (
                json.dumps(
                    {
                        "session_id": "cx-work",
                        "repo_id": "corp-secret",
                        "privacy_tier": "work",
                        "type": "response_item",
                        "timestamp": "2026-04-10T08:00:01Z",
                        "payload": {"type": "user_message", "text": "WORK_SECRET_CODEX_LINE"},
                    }
                )
                + "\n"
            ).encode("utf-8")
            x_line3 = (
                json.dumps(
                    {
                        "session_id": "cx-pub",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "response_item",
                        "timestamp": "2026-04-10T08:00:02Z",
                        "payload": {"type": "function_call_output", "call_id": "cx-mix", "exit_code": 1, "output": "failed"},
                    }
                )
                + "\n"
            ).encode("utf-8")
            x_raw = x_line1 + x_line2 + x_line3
            codex_mixed.write_bytes(x_raw)
            x_work_start, x_work_end = len(x_line1), len(x_line1) + len(x_line2)

            x_out = CodexCollectorAdapter(trusted_public_repos=trusted_repos).collect(
                codex_mixed, device_id="dev-primary", now_utc_ms=fixed_now
            )
            self.assertEqual(len(x_out.tool_events), 1)
            x_tool = x_out.tool_events[0]
            self.assertEqual(x_tool.is_error, 1)
            self.assertEqual(x_tool.exit_code, 1)
            self.assertEqual(x_tool.byte_offset_start, 0)
            self.assertEqual(x_tool.byte_offset_end, len(x_line1))
            self.assertFalse(x_tool.byte_offset_start < x_work_end and x_tool.byte_offset_end > x_work_start)
            self.assertEqual(x_tool.excerpt_sha256, sha256_bytes(x_raw[x_tool.byte_offset_start:x_tool.byte_offset_end]))

    def test_claude_and_codex_pending_calls_keyed_by_session_id_and_call_id(self) -> None:
        """P1: Interleaved sessions reusing call_id='call-dup' never overwrite or steal results."""
        fixed_now = 1_775_800_000_000
        with tempfile.TemporaryDirectory() as tmp:
            # Claude Code: sess-1 (call-dup -> ok exit 0) interleaved with sess-2 (call-dup -> err exit 1)
            claude_path = Path(tmp) / "claude_dup_call.jsonl"
            claude_lines = [
                json.dumps({
                    "sessionId": "sess-1",
                    "type": "assistant",
                    "timestamp": "2026-04-10T08:00:00Z",
                    "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "call-dup", "name": "bash", "input": {"command": "true"}}]},
                }),
                json.dumps({
                    "sessionId": "sess-2",
                    "type": "assistant",
                    "timestamp": "2026-04-10T08:00:01Z",
                    "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "call-dup", "name": "bash", "input": {"command": "false"}}]},
                }),
                json.dumps({
                    "sessionId": "sess-2",
                    "type": "user",
                    "timestamp": "2026-04-10T08:00:02Z",
                    "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call-dup", "is_error": True, "content": "err"}]},
                }),
                json.dumps({
                    "sessionId": "sess-1",
                    "type": "user",
                    "timestamp": "2026-04-10T08:00:03Z",
                    "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call-dup", "is_error": False, "content": "ok"}]},
                }),
            ]
            claude_path.write_bytes(("\n".join(claude_lines) + "\n").encode("utf-8"))

            c_out = ClaudeCodeCollectorAdapter().collect(claude_path, device_id="dev-primary", now_utc_ms=fixed_now)
            self.assertEqual(len(c_out.tool_events), 2)
            c_by_sess = {t.external_session_id: t for t in c_out.tool_events}
            self.assertEqual(c_by_sess["sess-1"].is_error, 0)
            self.assertEqual(c_by_sess["sess-1"].exit_code, 0)
            self.assertEqual(c_by_sess["sess-2"].is_error, 1)
            self.assertEqual(c_by_sess["sess-2"].exit_code, 1)

            # Codex: sess-1 (call-dup -> exit 0) interleaved with sess-2 (call-dup -> exit 1)
            codex_path = Path(tmp) / "codex_dup_call.jsonl"
            codex_lines = [
                json.dumps({
                    "session_id": "sess-1",
                    "type": "response_item",
                    "timestamp": "2026-04-10T08:00:00Z",
                    "payload": {"type": "function_call", "call_id": "call-dup", "name": "bash", "arguments": "{\"command\":\"true\"}"},
                }),
                json.dumps({
                    "session_id": "sess-2",
                    "type": "response_item",
                    "timestamp": "2026-04-10T08:00:01Z",
                    "payload": {"type": "function_call", "call_id": "call-dup", "name": "bash", "arguments": "{\"command\":\"false\"}"},
                }),
                json.dumps({
                    "session_id": "sess-2",
                    "type": "response_item",
                    "timestamp": "2026-04-10T08:00:02Z",
                    "payload": {"type": "function_call_output", "call_id": "call-dup", "exit_code": 1, "output": "failed"},
                }),
                json.dumps({
                    "session_id": "sess-1",
                    "type": "response_item",
                    "timestamp": "2026-04-10T08:00:03Z",
                    "payload": {"type": "function_call_output", "call_id": "call-dup", "exit_code": 0, "output": "ok"},
                }),
            ]
            codex_path.write_bytes(("\n".join(codex_lines) + "\n").encode("utf-8"))

            x_out = CodexCollectorAdapter().collect(codex_path, device_id="dev-primary", now_utc_ms=fixed_now)
            self.assertEqual(len(x_out.tool_events), 2)
            x_by_sess = {t.external_session_id: t for t in x_out.tool_events}
            self.assertEqual(x_by_sess["sess-1"].is_error, 0)
            self.assertEqual(x_by_sess["sess-1"].exit_code, 0)
            self.assertEqual(x_by_sess["sess-2"].is_error, 1)
            self.assertEqual(x_by_sess["sess-2"].exit_code, 1)

    def test_rotation_to_partial_first_line_clears_generation_id_and_finalizes_cleanly(self) -> None:
        """P1: Populated -> rotate to partial first line clears generation_id & marks partial; completion finalizes gen-2."""
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "rot_partial.jsonl"
            adapter = PiCollectorAdapter()

            # Poll 1: populated file (simulate persisted DB generation_id = 42)
            line_gen1 = b'{"session_id":"sess-g1","type":"message","role":"user","timestamp":"2026-04-10T08:00:00Z","content":"gen1"}\n'
            log_path.write_bytes(line_gen1)
            out1 = adapter.collect(log_path, device_id="dev-primary", now_utc_ms=1_775_800_000_000)
            self.assertEqual(out1.generation.generation_token, "gen-1")
            persisted_gen1 = SourceGenerationRecord(
                device_id=out1.generation.device_id,
                source_kind=out1.generation.source_kind,
                agent_host=out1.generation.agent_host,
                source_natural_key=out1.generation.source_natural_key,
                first_line_sha256=out1.generation.first_line_sha256,
                file_inode_token=out1.generation.file_inode_token,
                generation_token=out1.generation.generation_token,
                pointer_uri=out1.generation.pointer_uri,
                last_known_size_bytes=out1.generation.last_known_size_bytes,
                first_seen_utc_ms=out1.generation.first_seen_utc_ms,
                retention_status=out1.generation.retention_status,
                generation_id=42,
            )
            persisted_wm1 = IngestWatermarkRecord(
                device_id=out1.watermark.device_id,
                source_kind=out1.watermark.source_kind,
                source_natural_key=out1.watermark.source_natural_key,
                watermark_byte_offset=out1.watermark.watermark_byte_offset,
                consumed_prefix_sha256=out1.watermark.consumed_prefix_sha256,
                file_mtime_epoch_ms=out1.watermark.file_mtime_epoch_ms,
                collection_status=out1.watermark.collection_status,
                updated_at_utc_ms=out1.watermark.updated_at_utc_ms,
                current_generation_id=42,
            )

            # Poll 2: rotate (atomic replace) to a partial unterminated first line
            line_gen2 = b'{"session_id":"sess-g2","type":"message","role":"user","timestamp":"2026-04-10T09:00:00Z","content":"gen2"}\n'
            tmp_rot = Path(tmp) / "rot_partial.jsonl.new"
            tmp_rot.write_bytes(line_gen2[:28])
            os.replace(tmp_rot, log_path)

            out2 = adapter.collect(
                log_path,
                device_id="dev-primary",
                prev_generation=persisted_gen1,
                prev_watermark=persisted_wm1,
                now_utc_ms=1_775_800_005_000,
            )
            self.assertTrue(out2.rotated)
            self.assertIsNone(out2.generation.generation_id)
            self.assertIsNone(out2.watermark.current_generation_id)
            self.assertEqual(out2.generation.generation_token, "gen-2")
            self.assertEqual(out2.generation.first_line_sha256, EMPTY_SHA256)
            self.assertEqual(out2.watermark.watermark_byte_offset, 0)
            self.assertEqual(out2.watermark.collection_status, "partial")
            self.assertEqual(out2.sessions, ())

            # Poll 3: append rest of line_gen2 to complete the first line
            with open(log_path, "ab") as fh:
                fh.write(line_gen2[28:])

            out3 = adapter.collect(
                log_path,
                device_id="dev-primary",
                prev_generation=out2.generation,
                prev_watermark=out2.watermark,
                now_utc_ms=1_775_800_010_000,
            )
            self.assertFalse(out3.rotated)
            self.assertIsNone(out3.generation.generation_id)
            self.assertIsNone(out3.watermark.current_generation_id)
            self.assertEqual(out3.generation.generation_token, "gen-2")
            self.assertEqual(out3.generation.first_line_sha256, sha256_bytes(line_gen2))
            self.assertEqual(out3.watermark.watermark_byte_offset, len(line_gen2))
            self.assertEqual(out3.watermark.collection_status, "ok")
            self.assertEqual(len(out3.sessions), 1)
            self.assertEqual(out3.sessions[0].external_session_id, "sess-g2")

    def test_falcon_duplicate_request_id_whitespace_key_and_falsey_slug_quarantined(self) -> None:
        """P1: Falcon enforces exact SQLite key equality, duplicate requests.id quarantine, and falsey non-None slug validation."""
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "falcon_strict_keys.sqlite"
            conn = sqlite3.connect(db_path)
            try:
                conn.executescript(
                    """
                    CREATE TABLE sources (id TEXT, name TEXT);
                    CREATE TABLE requests (
                        id TEXT,
                        source_id TEXT,
                        source_name TEXT,
                        skill_slug ANY,
                        latency_ms INTEGER DEFAULT 0,
                        created_at TEXT
                    );
                    CREATE TABLE questions (
                        id TEXT PRIMARY KEY,
                        request_id TEXT NOT NULL,
                        source_name TEXT,
                        skill_slug ANY,
                        question_type TEXT NOT NULL,
                        fingerprint_key TEXT,
                        result_label TEXT,
                        confidence REAL,
                        margin REAL,
                        latency_ms INTEGER,
                        created_at TEXT
                    );
                    CREATE TABLE reviews (
                        id TEXT PRIMARY KEY,
                        question_id TEXT NOT NULL,
                        status TEXT NOT NULL,
                        override_label TEXT,
                        reviewed_at TEXT
                    );
                    """
                )
                conn.execute("INSERT INTO sources VALUES ('src-1', 'public-demo-skill')")
                conn.execute("INSERT INTO sources VALUES ('src-work', 'internal-work-skill')")

                # (a) Duplicate requests.id: work row followed by public row -> MUST quarantine (never last-row-wins!)
                conn.execute(
                    "INSERT INTO requests VALUES ('req-dup', 'src-work', 'internal-work-skill', 'internal-work-skill', 10, '2026-04-10T08:00:00Z')"
                )
                conn.execute(
                    "INSERT INTO requests VALUES ('req-dup', 'src-1', 'public-demo-skill', 'public-demo-skill', 10, '2026-04-10T08:00:01Z')"
                )
                conn.execute(
                    "INSERT INTO questions VALUES ('q-dup-req', 'req-dup', NULL, NULL, 'choice', 'fp-dup', 'pass', 0.95, 0.50, 10, '2026-04-10T08:00:02Z')"
                )

                # (b) Whitespace-padded source_id (' src-1 ' vs 'src-1') -> distinct SQLite key -> MUST quarantine!
                conn.execute(
                    "INSERT INTO requests VALUES ('req-ws', ' src-1 ', NULL, NULL, 10, '2026-04-10T08:01:00Z')"
                )
                conn.execute(
                    "INSERT INTO questions VALUES ('q-ws', 'req-ws', NULL, NULL, 'choice', 'fp-ws', 'pass', 0.95, 0.50, 10, '2026-04-10T08:01:01Z')"
                )

                # (c) Numeric 0 inline skill_slug -> '0' != 'public-demo-skill' -> MUST quarantine!
                conn.execute(
                    "INSERT INTO requests VALUES ('req-zero', 'src-1', NULL, 0, 10, '2026-04-10T08:02:00Z')"
                )
                conn.execute(
                    "INSERT INTO questions VALUES ('q-zero', 'req-zero', NULL, NULL, 'choice', 'fp-zero', 'pass', 0.95, 0.50, 10, '2026-04-10T08:02:01Z')"
                )

                # Control: exact clean match -> allowed public
                conn.execute(
                    "INSERT INTO requests VALUES ('req-clean', 'src-1', NULL, 'public-demo-skill', 10, '2026-04-10T08:03:00Z')"
                )
                conn.execute(
                    "INSERT INTO questions VALUES ('q-clean', 'req-clean', NULL, '', 'choice', 'fp-clean', 'pass', 0.95, 0.50, 10, '2026-04-10T08:03:01Z')"
                )
                conn.commit()
            finally:
                conn.close()

            adapter = FalconJevCollector(known_public_skills=frozenset({"public-demo-skill"}))
            out = adapter.collect(db_path, device_id="dev-primary", now_utc_ms=1_775_800_000_000)
            by_q = {o.question_id: o for o in out.jev_observations}

            self.assertEqual(by_q["src:q-dup-req"].privacy_tier, "work")
            self.assertEqual(by_q["src:q-dup-req"].scope_id, "work_quarantine")
            self.assertEqual(by_q["src:q-dup-req"].source_name, "unknown_source")
            self.assertTrue(by_q["src:q-dup-req"].jev_request_id.startswith("quar:"))

            self.assertEqual(by_q["src:q-ws"].privacy_tier, "work")
            self.assertEqual(by_q["src:q-ws"].scope_id, "work_quarantine")
            self.assertEqual(by_q["src:q-ws"].source_name, "unknown_source")

            self.assertEqual(by_q["src:q-zero"].privacy_tier, "work")
            self.assertEqual(by_q["src:q-zero"].scope_id, "work_quarantine")

            self.assertEqual(by_q["src:q-clean"].privacy_tier, "public")
            self.assertEqual(by_q["src:q-clean"].scope_id, "global_public")
            self.assertEqual(by_q["src:q-clean"].source_name, "public-demo-skill")

    def test_conflicting_session_scopes_quarantined_both_directions_and_no_cross_scope_pairing(self) -> None:
        """P0: Per-record scope retention quarantines conflicting sessions (public->work & work->public) and rejects cross-scope tool pairing."""
        fixed_now = 1_775_800_000_000
        trusted_repos = frozenset({"oss-pub"})

        with tempfile.TemporaryDirectory() as tmp:
            # 1) public -> work on same session_id, interleaved with a pure public session
            pw_path = Path(tmp) / "conflict_pw.jsonl"
            pw_l1 = (
                json.dumps(
                    {
                        "session_id": "sess-other-pub",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "message",
                        "role": "user",
                        "timestamp": "2026-04-10T08:00:00Z",
                        "content": "pure-public-before",
                    }
                )
                + "\n"
            ).encode("utf-8")
            pw_l2 = (
                json.dumps(
                    {
                        "session_id": "sess-conflict-pw",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "message",
                        "role": "user",
                        "timestamp": "2026-04-10T08:00:01Z",
                        "content": "Read skills/demo-pub/SKILL.md in public first",
                    }
                )
                + "\n"
            ).encode("utf-8")
            pw_l3 = (
                json.dumps(
                    {
                        "session_id": "sess-other-pub",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "message",
                        "role": "assistant",
                        "timestamp": "2026-04-10T08:00:02Z",
                        "content": "pure-public-after-longer-text",
                    }
                )
                + "\n"
            ).encode("utf-8")
            pw_l4 = (
                json.dumps(
                    {
                        "session_id": "sess-conflict-pw",
                        "repo_id": "corp-secret",
                        "privacy_tier": "work",
                        "scope_id": "work_secret",
                        "type": "message",
                        "role": "assistant",
                        "timestamp": "2026-04-10T08:00:03Z",
                        "content": "Read skills/demo-work/SKILL.md WORK_CONFLICT_SECRET",
                    }
                )
                + "\n"
            ).encode("utf-8")
            pw_raw = pw_l1 + pw_l2 + pw_l3 + pw_l4
            pw_path.write_bytes(pw_raw)
            l2_start, l2_end = len(pw_l1), len(pw_l1) + len(pw_l2)
            l4_start, l4_end = len(pw_l1) + len(pw_l2) + len(pw_l3), len(pw_raw)

            # 2) work -> public on same session_id
            wp_path = Path(tmp) / "conflict_wp.jsonl"
            wp_l1 = (
                json.dumps(
                    {
                        "session_id": "sess-conflict-wp",
                        "repo_id": "corp-secret",
                        "privacy_tier": "work",
                        "scope_id": "work_team_a",
                        "type": "message",
                        "role": "user",
                        "timestamp": "2026-04-10T08:01:00Z",
                        "content": "Read skills/demo-work/SKILL.md in work first",
                    }
                )
                + "\n"
            ).encode("utf-8")
            wp_l2 = (
                json.dumps(
                    {
                        "session_id": "sess-conflict-wp",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "message",
                        "role": "assistant",
                        "timestamp": "2026-04-10T08:01:01Z",
                        "content": "Read skills/demo-pub/SKILL.md later claims public",
                    }
                )
                + "\n"
            ).encode("utf-8")
            wp_raw = wp_l1 + wp_l2
            wp_path.write_bytes(wp_raw)

            adapters = (
                PiCollectorAdapter(trusted_public_repos=trusted_repos),
                ClaudeCodeCollectorAdapter(trusted_public_repos=trusted_repos),
                CodexCollectorAdapter(trusted_public_repos=trusted_repos),
                CindyCollectorAdapter(trusted_public_repos=trusted_repos),
                CopilotCLICollectorAdapter(trusted_public_repos=trusted_repos),
            )

            for adapter in adapters:
                out_pw = adapter.collect(pw_path, device_id="dev-primary", now_utc_ms=fixed_now)
                by_id_pw = {s.external_session_id: s for s in out_pw.sessions}
                conflict_s = by_id_pw["sess-conflict-pw"]
                other_pub = by_id_pw["sess-other-pub"]

                self.assertEqual(conflict_s.privacy_tier, "work", msg=adapter.source_kind)
                self.assertEqual(conflict_s.scope_id, "work_quarantine", msg=adapter.source_kind)
                # ALL exposures of conflicting session (including earlier public line) MUST be quarantined!
                conflict_exps = [e for e in out_pw.skill_exposures if e.external_session_id == "sess-conflict-pw"]
                self.assertGreaterEqual(len(conflict_exps), 2, msg=adapter.source_kind)
                for exp in conflict_exps:
                    self.assertEqual(exp.privacy_tier, "work", msg=adapter.source_kind)
                    self.assertEqual(exp.scope_id, "work_quarantine", msg=adapter.source_kind)

                # Pure public session MUST NOT span over quarantined session's line 2 or line 4
                self.assertEqual(other_pub.privacy_tier, "public", msg=adapter.source_kind)
                self.assertEqual(other_pub.scope_id, "global_public", msg=adapter.source_kind)
                self.assertFalse(
                    other_pub.byte_offset_start < l2_end and other_pub.byte_offset_end > l2_start,
                    msg=f"{adapter.source_kind}: public session enclosed quarantined line 2",
                )
                self.assertFalse(
                    other_pub.byte_offset_start < l4_end and other_pub.byte_offset_end > l4_start,
                    msg=f"{adapter.source_kind}: public session enclosed work line 4",
                )
                for s in out_pw.sessions:
                    self.assertEqual(
                        s.excerpt_sha256,
                        sha256_bytes(pw_raw[s.byte_offset_start : s.byte_offset_end]),
                    )

                out_wp = adapter.collect(wp_path, device_id="dev-primary", now_utc_ms=fixed_now)
                by_id_wp = {s.external_session_id: s for s in out_wp.sessions}
                wp_s = by_id_wp["sess-conflict-wp"]
                self.assertEqual(wp_s.privacy_tier, "work", msg=adapter.source_kind)
                self.assertEqual(wp_s.scope_id, "work_quarantine", msg=adapter.source_kind)
                wp_exps = [e for e in out_wp.skill_exposures if e.external_session_id == "sess-conflict-wp"]
                self.assertGreaterEqual(len(wp_exps), 2, msg=adapter.source_kind)
                for exp in wp_exps:
                    self.assertEqual(exp.privacy_tier, "work", msg=adapter.source_kind)
                    self.assertEqual(exp.scope_id, "work_quarantine", msg=adapter.source_kind)

            # 3) Claude Code: cross-scope tool_use -> tool_result pairing MUST be rejected (both directions)
            for label, first_scope_fields, second_scope_fields in (
                (
                    "pub_to_work",
                    {"repo_id": "oss-pub", "privacy_tier": "public"},
                    {"repo_id": "corp-secret", "privacy_tier": "work"},
                ),
                (
                    "work_to_pub",
                    {"repo_id": "corp-secret", "privacy_tier": "work"},
                    {"repo_id": "oss-pub", "privacy_tier": "public"},
                ),
            ):
                cl_path = Path(tmp) / f"claude_cross_{label}.jsonl"
                cl_l1 = (
                    json.dumps(
                        {
                            "sessionId": f"cl-{label}",
                            **first_scope_fields,
                            "type": "assistant",
                            "timestamp": "2026-04-10T08:00:00Z",
                            "message": {
                                "role": "assistant",
                                "content": [
                                    {"type": "tool_use", "id": "tu-x", "name": "bash", "input": {"command": "echo hi"}}
                                ],
                            },
                        }
                    )
                    + "\n"
                ).encode("utf-8")
                cl_l2 = (
                    json.dumps(
                        {
                            "sessionId": f"cl-{label}",
                            **second_scope_fields,
                            "type": "user",
                            "timestamp": "2026-04-10T08:00:05Z",
                            "message": {
                                "role": "user",
                                "content": [
                                    {"type": "tool_result", "tool_use_id": "tu-x", "is_error": True, "content": "boom"}
                                ],
                            },
                        }
                    )
                    + "\n"
                ).encode("utf-8")
                cl_path.write_bytes(cl_l1 + cl_l2)

                cl_out = ClaudeCodeCollectorAdapter(trusted_public_repos=trusted_repos).collect(
                    cl_path, device_id="dev-primary", now_utc_ms=fixed_now
                )
                self.assertEqual(cl_out.sessions[0].privacy_tier, "work")
                self.assertEqual(cl_out.sessions[0].scope_id, "work_quarantine")
                self.assertEqual(len(cl_out.tool_events), 1)
                ev = cl_out.tool_events[0]
                # Cross-scope pairing rejected: unpaired tool_use keeps single-line span and no error/duration from line 2
                self.assertEqual(ev.is_error, 0, msg=label)
                self.assertIsNone(ev.exit_code, msg=label)
                self.assertIsNone(ev.duration_ms, msg=label)
                self.assertEqual(ev.byte_offset_start, 0, msg=label)
                self.assertEqual(ev.byte_offset_end, len(cl_l1), msg=label)
                self.assertEqual(ev.excerpt_sha256, sha256_bytes(cl_l1), msg=label)

            # 4) Codex: cross-scope function_call -> function_call_output pairing MUST be rejected (both directions)
            for label, first_scope_fields, second_scope_fields in (
                (
                    "pub_to_work",
                    {"repo_id": "oss-pub", "privacy_tier": "public"},
                    {"repo_id": "corp-secret", "privacy_tier": "work"},
                ),
                (
                    "work_to_pub",
                    {"repo_id": "corp-secret", "privacy_tier": "work"},
                    {"repo_id": "oss-pub", "privacy_tier": "public"},
                ),
            ):
                cx_path = Path(tmp) / f"codex_cross_{label}.jsonl"
                cx_l1 = (
                    json.dumps(
                        {
                            "session_id": f"cx-{label}",
                            **first_scope_fields,
                            "type": "response_item",
                            "timestamp": "2026-04-10T08:00:00Z",
                            "payload": {
                                "type": "function_call",
                                "call_id": "fc-x",
                                "name": "bash",
                                "arguments": "{\"command\":\"ls\"}",
                            },
                        }
                    )
                    + "\n"
                ).encode("utf-8")
                cx_l2 = (
                    json.dumps(
                        {
                            "session_id": f"cx-{label}",
                            **second_scope_fields,
                            "type": "response_item",
                            "timestamp": "2026-04-10T08:00:05Z",
                            "payload": {
                                "type": "function_call_output",
                                "call_id": "fc-x",
                                "exit_code": 1,
                                "output": "failed",
                            },
                        }
                    )
                    + "\n"
                ).encode("utf-8")
                cx_path.write_bytes(cx_l1 + cx_l2)

                cx_out = CodexCollectorAdapter(trusted_public_repos=trusted_repos).collect(
                    cx_path, device_id="dev-primary", now_utc_ms=fixed_now
                )
                self.assertEqual(cx_out.sessions[0].privacy_tier, "work")
                self.assertEqual(cx_out.sessions[0].scope_id, "work_quarantine")
                self.assertEqual(len(cx_out.tool_events), 1)
                ev = cx_out.tool_events[0]
                self.assertEqual(ev.is_error, 0, msg=label)
                self.assertIsNone(ev.exit_code, msg=label)
                self.assertIsNone(ev.duration_ms, msg=label)
                self.assertEqual(ev.byte_offset_start, 0, msg=label)
                self.assertEqual(ev.byte_offset_end, len(cx_l1), msg=label)
                self.assertEqual(ev.excerpt_sha256, sha256_bytes(cx_l1), msg=label)

    def test_falcon_strict_real_key_join_blocks_synthetic_fallback_collision(self) -> None:
        """P0: Orphan questions with empty/NULL request_id NEVER join real request 'req-7' via synthetic fallback."""
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "falcon_orphan_collision.sqlite"
            conn = sqlite3.connect(db_path)
            try:
                conn.executescript(
                    """
                    CREATE TABLE sources (id TEXT, name TEXT);
                    CREATE TABLE requests (
                        id TEXT,
                        source_id TEXT,
                        skill_slug TEXT,
                        latency_ms INTEGER DEFAULT 0,
                        created_at TEXT
                    );
                    CREATE TABLE questions (
                        id TEXT,
                        request_id TEXT,
                        question_type TEXT NOT NULL,
                        fingerprint_key TEXT,
                        result_label TEXT,
                        confidence REAL,
                        margin REAL,
                        latency_ms INTEGER,
                        created_at TEXT
                    );
                    CREATE TABLE reviews (
                        id TEXT,
                        question_id TEXT,
                        status TEXT NOT NULL,
                        override_label TEXT,
                        reviewed_at TEXT
                    );
                    """
                )
                conn.execute("INSERT INTO sources VALUES ('src-pub', 'public-demo-skill')")
                # Real public request with id = 'req-7', plus invalid empty-id and NULL-id requests
                conn.execute(
                    "INSERT INTO requests VALUES ('req-7', 'src-pub', 'public-demo-skill', 10, '2026-04-10T08:00:00Z')"
                )
                conn.execute(
                    "INSERT INTO requests VALUES ('', 'src-pub', 'public-demo-skill', 10, '2026-04-10T08:00:01Z')"
                )
                conn.execute(
                    "INSERT INTO requests VALUES (NULL, 'src-pub', 'public-demo-skill', 10, '2026-04-10T08:00:02Z')"
                )

                # Insert 6 filler questions (rowids 1..6), then rowid 7 with request_id='', rowid 8 with request_id=NULL
                for idx in range(1, 7):
                    conn.execute(
                        "INSERT INTO questions VALUES (?, 'req-7', 'choice', ?, 'pass', 0.92, 0.45, 10, '2026-04-10T08:00:03Z')",
                        (f"q-real-{idx}", f"fp-{idx}"),
                    )
                conn.execute(
                    "INSERT INTO questions VALUES ('q-orphan-empty', '', 'choice', 'fp-7', 'pass', 0.92, 0.45, 10, '2026-04-10T08:00:07Z')"
                )
                conn.execute(
                    "INSERT INTO questions VALUES ('q-orphan-null', NULL, 'choice', 'fp-8', 'pass', 0.92, 0.45, 10, '2026-04-10T08:00:08Z')"
                )
                conn.commit()
            finally:
                conn.close()

            adapter = FalconJevCollector(known_public_skills=frozenset({"public-demo-skill"}))
            out = adapter.collect(db_path, device_id="dev-primary", now_utc_ms=1_775_800_000_000)
            by_q = {o.question_id: o for o in out.jev_observations}

            # Real question properly joins 'req-7' as public
            self.assertEqual(by_q["src:q-real-1"].privacy_tier, "public")
            self.assertEqual(by_q["src:q-real-1"].scope_id, "global_public")
            self.assertEqual(by_q["src:q-real-1"].jev_request_id, "src:req-7")

            # Row 7 orphan with request_id='' MUST NOT join 'req-7' and MUST quarantine!
            q7 = by_q["src:q-orphan-empty"]
            self.assertEqual(q7.privacy_tier, "work")
            self.assertEqual(q7.scope_id, "work_quarantine")
            self.assertEqual(q7.source_name, "unknown_source")
            self.assertTrue(q7.jev_request_id.startswith("orphan:7:"))
            self.assertNotEqual(q7.jev_request_id, "src:req-7")

            # Row 8 orphan with request_id=NULL MUST NOT join any request and MUST quarantine!
            q8 = by_q["src:q-orphan-null"]
            self.assertEqual(q8.privacy_tier, "work")
            self.assertEqual(q8.scope_id, "work_quarantine")
            self.assertEqual(q8.source_name, "unknown_source")
            self.assertTrue(q8.jev_request_id.startswith("orphan:8:"))
            self.assertNotEqual(q8.jev_request_id, "src:req-8")

    def test_falcon_snapshot_with_reviews_and_zero_questions_obeys_watermark_invariant(self) -> None:
        """P1: Falcon DB with reviews and 0 questions obeys schema.sql watermark CHECK and stays idempotent."""
        from rsi_warehouse.warehouse import RSIWarehouse

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "falcon_reviews_no_questions.sqlite"
            conn = sqlite3.connect(db_path)
            try:
                conn.executescript(
                    """
                    CREATE TABLE sources (id TEXT PRIMARY KEY, name TEXT NOT NULL);
                    CREATE TABLE requests (id TEXT PRIMARY KEY, source_id TEXT NOT NULL, created_at TEXT);
                    CREATE TABLE questions (
                        id TEXT PRIMARY KEY,
                        request_id TEXT NOT NULL,
                        question_type TEXT NOT NULL,
                        created_at TEXT
                    );
                    CREATE TABLE reviews (
                        id TEXT PRIMARY KEY,
                        question_id TEXT NOT NULL,
                        status TEXT NOT NULL,
                        override_label TEXT,
                        reviewed_at TEXT
                    );
                    """
                )
                conn.execute("INSERT INTO sources VALUES ('src-pub', 'public-demo-skill')")
                conn.execute("INSERT INTO requests VALUES ('req-1', 'src-pub', '2026-04-10T08:00:00Z')")
                conn.execute(
                    "INSERT INTO reviews VALUES ('rev-1', 'q-future-1', 'confirmed', NULL, '2026-04-10T08:01:00Z')"
                )
                conn.execute(
                    "INSERT INTO reviews VALUES ('rev-2', 'q-future-2', 'dismissed', NULL, '2026-04-10T08:02:00Z')"
                )
                conn.commit()
            finally:
                conn.close()

            adapter = FalconJevCollector(known_public_skills=frozenset({"public-demo-skill"}))
            out1 = adapter.collect(db_path, device_id="dev-primary", now_utc_ms=1_775_800_000_000)

            self.assertEqual(out1.jev_observations, ())
            wm = out1.watermark
            self.assertTrue(
                wm.watermark_byte_offset == 0 or wm.consumed_prefix_sha256 is not None,
                msg="Watermark violated schema.sql:404 (watermark_byte_offset = 0 OR consumed_prefix_sha256 IS NOT NULL)",
            )
            self.assertGreater(wm.watermark_byte_offset, 0)
            self.assertIsNotNone(wm.consumed_prefix_sha256)
            assert wm.consumed_prefix_sha256 is not None
            self.assertEqual(len(wm.consumed_prefix_sha256), 64)
            int(wm.consumed_prefix_sha256, 16)  # Valid hex

            # Verify direct ingestion through RSIWarehouse passes real SQLite schema CHECK constraints
            wh_path = Path(tmp) / "warehouse.sqlite"
            wh = RSIWarehouse(wh_path)
            try:
                wh.ingest(out1)
            finally:
                wh.close()

            # Poll 2 on unchanged DB MUST be 100% idempotent
            out2 = adapter.collect(
                db_path,
                device_id="dev-primary",
                prev_generation=out1.generation,
                prev_watermark=out1.watermark,
                now_utc_ms=1_775_800_001_000,
            )
            self.assertEqual(out2.jev_observations, ())
            self.assertFalse(out2.rotated)
            self.assertEqual(out2.watermark.consumed_prefix_sha256, out1.watermark.consumed_prefix_sha256)

    def test_cindy_and_copilot_sqlite_per_row_scope_conflict_quarantine(self) -> None:
        """P0: Cindy & Copilot SQLite inspect every session & tool row scope and quarantine conflicts."""
        trusted_repos = frozenset({"oss-pub"})
        fixed_now = 1_775_800_000_000

        with tempfile.TemporaryDirectory() as tmp:
            # --- 1) Cindy SQLite ---
            cindy_db = Path(tmp) / "cindy_scope_conflicts.sqlite"
            cconn = sqlite3.connect(cindy_db)
            try:
                cconn.executescript(
                    """
                    CREATE TABLE sessions (
                        session_id TEXT NOT NULL,
                        repo_id TEXT,
                        privacy_tier TEXT,
                        scope_id TEXT,
                        model_id TEXT,
                        provider_family TEXT,
                        started_at TEXT,
                        ended_at TEXT
                    );
                    CREATE TABLE tool_events (
                        call_id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL,
                        tool_name TEXT NOT NULL,
                        arguments_json TEXT,
                        privacy_tier TEXT,
                        scope_id TEXT,
                        repo_id TEXT,
                        exit_code INTEGER,
                        duration_ms INTEGER,
                        occurred_at TEXT
                    );
                    """
                )
                # (a) Clean trusted-public session whose child tool row is explicitly marked 'work'
                cconn.execute(
                    "INSERT INTO sessions VALUES ('c-sess-tool-conflict', 'oss-pub', 'public', 'global_public', 'm1', 'p1', '2026-04-10T08:00:00Z', '2026-04-10T08:01:00Z')"
                )
                cconn.execute(
                    """INSERT INTO tool_events VALUES (
                        'c-t1', 'c-sess-tool-conflict', 'read',
                        '{"path": ".agents/skills/demo-skill/SKILL.md"}',
                        'work', 'work_secret', NULL, 0, 10, '2026-04-10T08:00:10Z'
                    )"""
                )
                # (a2) Trusted-public session whose tool row carries work scope inside arguments JSON
                cconn.execute(
                    "INSERT INTO sessions VALUES ('c-sess-arg-conflict', 'oss-pub', 'public', 'global_public', 'm1', 'p1', '2026-04-10T08:00:00Z', '2026-04-10T08:01:00Z')"
                )
                cconn.execute(
                    """INSERT INTO tool_events VALUES (
                        'c-t2', 'c-sess-arg-conflict', 'read',
                        '{"path": ".agents/skills/demo-skill/SKILL.md", "privacy_tier": "work"}',
                        NULL, NULL, NULL, 0, 10, '2026-04-10T08:00:15Z'
                    )"""
                )
                # (b1) Duplicate session rows: work then public
                cconn.execute(
                    "INSERT INTO sessions VALUES ('c-dup-w2p', NULL, 'work', 'work_quarantine', 'm1', 'p1', '2026-04-10T08:02:00Z', '2026-04-10T08:02:30Z')"
                )
                cconn.execute(
                    "INSERT INTO sessions VALUES ('c-dup-w2p', 'oss-pub', 'public', 'global_public', 'm1', 'p1', '2026-04-10T08:02:00Z', '2026-04-10T08:03:00Z')"
                )
                # (b2) Duplicate session rows: public then work
                cconn.execute(
                    "INSERT INTO sessions VALUES ('c-dup-p2w', 'oss-pub', 'public', 'global_public', 'm1', 'p1', '2026-04-10T08:04:00Z', '2026-04-10T08:04:30Z')"
                )
                cconn.execute(
                    "INSERT INTO sessions VALUES ('c-dup-p2w', NULL, 'work', 'work_quarantine', 'm1', 'p1', '2026-04-10T08:04:00Z', '2026-04-10T08:05:00Z')"
                )
                # Control: genuinely pure trusted-public session with scopeless tool row stays public
                cconn.execute(
                    "INSERT INTO sessions VALUES ('c-pure-pub', 'oss-pub', 'public', 'global_public', 'm1', 'p1', '2026-04-10T08:06:00Z', '2026-04-10T08:07:00Z')"
                )
                cconn.execute(
                    """INSERT INTO tool_events VALUES (
                        'c-t-pub', 'c-pure-pub', 'read',
                        '{"path": ".agents/skills/demo-skill/SKILL.md"}',
                        NULL, NULL, NULL, 0, 5, '2026-04-10T08:06:10Z'
                    )"""
                )
                cconn.commit()
            finally:
                cconn.close()

            c_out = CindyCollectorAdapter(trusted_public_repos=trusted_repos).collect(
                cindy_db, device_id="dev-primary", now_utc_ms=fixed_now
            )
            for s in c_out.sessions:
                if s.external_session_id == "c-pure-pub":
                    self.assertEqual((s.privacy_tier, s.scope_id), ("public", "global_public"))
                else:
                    self.assertEqual(
                        (s.privacy_tier, s.scope_id),
                        ("work", "work_quarantine"),
                        msg=f"Cindy SQLite session {s.external_session_id} must be quarantined",
                    )
            for exp in c_out.skill_exposures:
                if exp.external_session_id == "c-pure-pub":
                    self.assertEqual((exp.privacy_tier, exp.scope_id), ("public", "global_public"))
                else:
                    self.assertEqual(
                        (exp.privacy_tier, exp.scope_id),
                        ("work", "work_quarantine"),
                        msg=f"Cindy SQLite exposure in {exp.external_session_id} must be quarantined",
                    )
            self.assertGreaterEqual(
                len([e for e in c_out.skill_exposures if e.external_session_id == "c-sess-tool-conflict"]),
                1,
            )

            # --- 2) Copilot SQLite ---
            copilot_db = Path(tmp) / "copilot_scope_conflicts.sqlite"
            pconn = sqlite3.connect(copilot_db)
            try:
                pconn.executescript(
                    """
                    CREATE TABLE copilot_sessions (
                        session_id TEXT NOT NULL,
                        repo_id TEXT,
                        privacy_tier TEXT,
                        scope_id TEXT,
                        model_id TEXT,
                        started_at TEXT,
                        ended_at TEXT
                    );
                    CREATE TABLE copilot_tool_events (
                        call_id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL,
                        tool_name TEXT NOT NULL,
                        arguments_json TEXT,
                        privacy_tier TEXT,
                        scope_id TEXT,
                        repo_id TEXT,
                        exit_code INTEGER,
                        duration_ms INTEGER,
                        occurred_at TEXT
                    );
                    """
                )
                # (a) Trusted-public session with work-marked tool row referencing a skill
                pconn.execute(
                    "INSERT INTO copilot_sessions VALUES ('cop-tool-conflict', 'oss-pub', 'public', 'global_public', 'gpt-5', '2026-04-10T08:00:00Z', '2026-04-10T08:01:00Z')"
                )
                pconn.execute(
                    """INSERT INTO copilot_tool_events VALUES (
                        'cop-t1', 'cop-tool-conflict', 'read',
                        '{"path": ".agents/skills/demo-skill/SKILL.md"}',
                        'work', 'work_corp', NULL, 0, 10, '2026-04-10T08:00:10Z'
                    )"""
                )
                # (b1) Duplicate session rows: work then public
                pconn.execute(
                    "INSERT INTO copilot_sessions VALUES ('cop-dup-w2p', NULL, 'work', 'work_quarantine', 'gpt-5', '2026-04-10T08:02:00Z', '2026-04-10T08:02:30Z')"
                )
                pconn.execute(
                    "INSERT INTO copilot_sessions VALUES ('cop-dup-w2p', 'oss-pub', 'public', 'global_public', 'gpt-5', '2026-04-10T08:02:00Z', '2026-04-10T08:03:00Z')"
                )
                # (b2) Duplicate session rows: public then work
                pconn.execute(
                    "INSERT INTO copilot_sessions VALUES ('cop-dup-p2w', 'oss-pub', 'public', 'global_public', 'gpt-5', '2026-04-10T08:04:00Z', '2026-04-10T08:04:30Z')"
                )
                pconn.execute(
                    "INSERT INTO copilot_sessions VALUES ('cop-dup-p2w', NULL, 'work', 'work_quarantine', 'gpt-5', '2026-04-10T08:04:00Z', '2026-04-10T08:05:00Z')"
                )
                # Control: pure trusted-public session
                pconn.execute(
                    "INSERT INTO copilot_sessions VALUES ('cop-pure-pub', 'oss-pub', 'public', 'global_public', 'gpt-5', '2026-04-10T08:06:00Z', '2026-04-10T08:07:00Z')"
                )
                pconn.execute(
                    """INSERT INTO copilot_tool_events VALUES (
                        'cop-t-pub', 'cop-pure-pub', 'read',
                        '{"path": ".agents/skills/demo-skill/SKILL.md"}',
                        NULL, NULL, NULL, 0, 5, '2026-04-10T08:06:10Z'
                    )"""
                )
                pconn.commit()
            finally:
                pconn.close()

            p_out = CopilotCLICollectorAdapter(trusted_public_repos=trusted_repos).collect(
                copilot_db, device_id="dev-primary", now_utc_ms=fixed_now
            )
            for s in p_out.sessions:
                if s.external_session_id == "cop-pure-pub":
                    self.assertEqual((s.privacy_tier, s.scope_id), ("public", "global_public"))
                else:
                    self.assertEqual(
                        (s.privacy_tier, s.scope_id),
                        ("work", "work_quarantine"),
                        msg=f"Copilot SQLite session {s.external_session_id} must be quarantined",
                    )
            for exp in p_out.skill_exposures:
                if exp.external_session_id == "cop-pure-pub":
                    self.assertEqual((exp.privacy_tier, exp.scope_id), ("public", "global_public"))
                else:
                    self.assertEqual(
                        (exp.privacy_tier, exp.scope_id),
                        ("work", "work_quarantine"),
                        msg=f"Copilot SQLite exposure in {exp.external_session_id} must be quarantined",
                    )
            self.assertGreaterEqual(
                len([e for e in p_out.skill_exposures if e.external_session_id == "cop-tool-conflict"]),
                1,
            )

    def test_pi_and_copilot_jsonl_never_merge_cross_scope_tool_calls_and_results(self) -> None:
        """P1: Pi & Copilot JSONL give cross-scope call+result sharing call_id='c1' distinct natural IDs."""
        trusted_repos = frozenset({"oss-pub"})
        fixed_now = 1_775_800_000_000

        with tempfile.TemporaryDirectory() as tmp:
            # Pi JSONL: public tool_call + work tool_result sharing tool_call_id='c1'
            pi_path = Path(tmp) / "pi_cross_scope.jsonl"
            pi_lines = [
                json.dumps(
                    {
                        "session_id": "pi-s1",
                        "type": "tool_call",
                        "tool_call_id": "c1",
                        "tool_name": "bash",
                        "arguments": {"command": "echo hi"},
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "timestamp": "2026-04-10T08:00:00Z",
                    }
                ),
                json.dumps(
                    {
                        "session_id": "pi-s1",
                        "type": "tool_result",
                        "tool_call_id": "c1",
                        "tool_name": "bash",
                        "exit_code": 1,
                        "is_error": True,
                        "privacy_tier": "work",
                        "timestamp": "2026-04-10T08:00:05Z",
                    }
                ),
            ]
            pi_path.write_text("\n".join(pi_lines) + "\n", encoding="utf-8")
            pi_out = PiCollectorAdapter(trusted_public_repos=trusted_repos).collect(
                pi_path, device_id="dev-primary", now_utc_ms=fixed_now
            )
            self.assertEqual(len(pi_out.tool_events), 2)
            pi_ids = [t.tool_call_natural_id for t in pi_out.tool_events]
            self.assertEqual(len(set(pi_ids)), 2, msg=f"Pi cross-scope IDs collided: {pi_ids}")
            self.assertIn("raw:6:public:13:global_public:c1", pi_ids)
            self.assertTrue(any(tid.startswith("xscope:") for tid in pi_ids))
            self.assertEqual((pi_out.sessions[0].privacy_tier, pi_out.sessions[0].scope_id), ("work", "work_quarantine"))

            # Copilot JSONL: public tool.execution_start + work tool.execution_complete sharing toolCallId='c1'
            cop_path = Path(tmp) / "copilot_cross_scope.jsonl"
            cop_lines = [
                json.dumps(
                    {
                        "sessionId": "cop-s1",
                        "type": "tool.execution_start",
                        "timestamp": "2026-04-10T08:00:00Z",
                        "data": {
                            "toolCallId": "c1",
                            "toolName": "bash",
                            "arguments": {"command": "echo hi"},
                            "repoId": "oss-pub",
                            "privacyTier": "public",
                        },
                    }
                ),
                json.dumps(
                    {
                        "sessionId": "cop-s1",
                        "type": "tool.execution_complete",
                        "timestamp": "2026-04-10T08:00:05Z",
                        "data": {
                            "toolCallId": "c1",
                            "toolName": "bash",
                            "success": False,
                            "exitCode": 1,
                            "privacyTier": "work",
                        },
                    }
                ),
            ]
            cop_path.write_text("\n".join(cop_lines) + "\n", encoding="utf-8")
            cop_out = CopilotCLICollectorAdapter(trusted_public_repos=trusted_repos).collect(
                cop_path, device_id="dev-primary", now_utc_ms=fixed_now
            )
            self.assertEqual(len(cop_out.tool_events), 2)
            cop_ids = [t.tool_call_natural_id for t in cop_out.tool_events]
            self.assertEqual(len(set(cop_ids)), 2, msg=f"Copilot cross-scope IDs collided: {cop_ids}")
            self.assertIn("raw:6:public:13:global_public:c1", cop_ids)
            self.assertTrue(any(tid.startswith("xscope:") for tid in cop_ids))
            self.assertEqual((cop_out.sessions[0].privacy_tier, cop_out.sessions[0].scope_id), ("work", "work_quarantine"))

    def test_retired_generation_forces_new_generation_after_restart_even_on_identical_prefix(self) -> None:
        """P1: Retired prior generation ('rotated'/'purged') always forces gen-2 & generation_id=None after restart."""
        fixed_now = 1_775_800_000_000
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "pi_retired.jsonl"
            line1 = json.dumps(
                {
                    "session_id": "s-retire",
                    "role": "user",
                    "content": "hello",
                    "timestamp": "2026-04-10T08:00:00Z",
                }
            ) + "\n"
            log_path.write_text(line1, encoding="utf-8")

            adapter = PiCollectorAdapter()
            out1 = adapter.collect(log_path, device_id="dev-primary", now_utc_ms=fixed_now)
            self.assertEqual(out1.generation.generation_token, "gen-1")
            self.assertFalse(out1.rotated)

            # Simulate warehouse persistence + truncation to empty retiring gen-1 ('rotated')
            log_path.write_text("", encoding="utf-8")
            retired_gen = SourceGenerationRecord(
                device_id=out1.generation.device_id,
                source_kind=out1.generation.source_kind,
                agent_host=out1.generation.agent_host,
                source_natural_key=out1.generation.source_natural_key,
                first_line_sha256=out1.generation.first_line_sha256,
                file_inode_token=out1.generation.file_inode_token,
                generation_token=out1.generation.generation_token,
                pointer_uri=out1.generation.pointer_uri,
                last_known_size_bytes=out1.generation.last_known_size_bytes,
                first_seen_utc_ms=out1.generation.first_seen_utc_ms,
                retention_status="rotated",
                generation_id=42,
            )

            # Simulate restart: restore identical prefix on the SAME inode and append line 2
            line2 = json.dumps(
                {
                    "session_id": "s-retire",
                    "role": "assistant",
                    "content": "world",
                    "timestamp": "2026-04-10T08:00:05Z",
                }
            ) + "\n"
            with open(log_path, "wb") as fh:
                fh.write((line1 + line2).encode("utf-8"))

            out2 = adapter.collect(
                log_path,
                device_id="dev-primary",
                prev_generation=retired_gen,
                prev_watermark=out1.watermark,
                now_utc_ms=fixed_now + 5_000,
            )
            self.assertTrue(out2.rotated)
            self.assertEqual(out2.rotation_reason, "prior_generation_retired")
            self.assertEqual(out2.generation.generation_token, "gen-2")
            self.assertIsNone(out2.generation.generation_id)
            self.assertIsNone(out2.watermark.current_generation_id)
            self.assertEqual(out2.watermark.collection_status, "rotated")
            self.assertEqual(out2.sessions[0].turn_count, 2)

    def test_falcon_disjoint_orphan_namespace_and_review_deletion_monotonic_rotation(self) -> None:
        """P1: Falcon orphan namespace never collides with real 'orphan-req-7'/'orphan-q-7' & review deletion rotates cleanly."""
        from rsi_warehouse.warehouse import RSIWarehouse

        fixed_now = 1_775_800_000_000
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "falcon_orphan_and_delete.sqlite"
            conn = sqlite3.connect(db_path)
            try:
                conn.executescript(
                    """
                    CREATE TABLE sources (id TEXT PRIMARY KEY, name TEXT NOT NULL);
                    CREATE TABLE requests (id TEXT PRIMARY KEY, source_id TEXT NOT NULL, created_at TEXT);
                    CREATE TABLE questions (
                        id TEXT,
                        request_id TEXT,
                        question_type TEXT NOT NULL,
                        result_label TEXT,
                        confidence REAL,
                        margin REAL,
                        created_at TEXT
                    );
                    CREATE TABLE reviews (
                        id TEXT PRIMARY KEY,
                        question_id TEXT NOT NULL,
                        status TEXT NOT NULL,
                        override_label TEXT,
                        reviewed_at TEXT
                    );
                    """
                )
                conn.execute("INSERT INTO sources VALUES ('src-pub', 'public-demo-skill')")
                # Real public request literally named 'orphan-req-7' and real question 'orphan-q-7'
                conn.execute("INSERT INTO requests VALUES ('orphan-req-7', 'src-pub', '2026-04-10T08:00:00Z')")
                conn.execute(
                    "INSERT INTO questions (rowid, id, request_id, question_type, result_label, confidence, margin, created_at) "
                    "VALUES (1, 'orphan-q-7', 'orphan-req-7', 'choice', 'A', 0.90, 0.50, '2026-04-10T08:00:01Z')"
                )
                # Actual orphan at rowid 7 with NULL id and NULL request_id
                conn.execute(
                    "INSERT INTO questions (rowid, id, request_id, question_type, result_label, confidence, margin, created_at) "
                    "VALUES (7, NULL, NULL, 'choice', 'B', 0.85, 0.40, '2026-04-10T08:00:07Z')"
                )
                # Adversarial real row attempting to spoof the reserved '__rsi_orphan__:' prefix
                conn.execute(
                    "INSERT INTO requests VALUES ('__rsi_orphan__:req:7:spoof', 'src-pub', '2026-04-10T08:00:08Z')"
                )
                conn.execute(
                    "INSERT INTO questions (rowid, id, request_id, question_type, result_label, confidence, margin, created_at) "
                    "VALUES (8, '__rsi_orphan__:q:7:spoof', '__rsi_orphan__:req:7:spoof', 'choice', 'C', 0.92, 0.55, '2026-04-10T08:00:09Z')"
                )
                # Two reviews so we can delete the highest-rowid review on Poll 2
                conn.execute(
                    "INSERT INTO reviews (rowid, id, question_id, status, override_label, reviewed_at) "
                    "VALUES (1, 'rev-1', 'orphan-q-7', 'confirmed', NULL, '2026-04-10T08:01:00Z')"
                )
                conn.execute(
                    "INSERT INTO reviews (rowid, id, question_id, status, override_label, reviewed_at) "
                    "VALUES (2, 'rev-2', 'other-q', 'dismissed', NULL, '2026-04-10T08:02:00Z')"
                )
                conn.commit()
            finally:
                conn.close()

            adapter = FalconJevCollector(known_public_skills=frozenset({"public-demo-skill"}))
            out1 = adapter.collect(db_path, device_id="dev-primary", now_utc_ms=fixed_now)
            self.assertEqual(len(out1.jev_observations), 3)

            # Verify zero key collision on (device_id, jev_request_id, question_id)
            keys = [(o.device_id, o.jev_request_id, o.question_id) for o in out1.jev_observations]
            self.assertEqual(len(set(keys)), 3)

            real_obs = [o for o in out1.jev_observations if o.question_id == "src:orphan-q-7"]
            self.assertEqual(len(real_obs), 1)
            self.assertEqual(real_obs[0].jev_request_id, "src:orphan-req-7")
            self.assertEqual((real_obs[0].privacy_tier, real_obs[0].scope_id), ("public", "global_public"))

            orphan_obs = [o for o in out1.jev_observations if o.question_id.startswith("orphan:7:")]
            self.assertEqual(len(orphan_obs), 1)
            self.assertTrue(orphan_obs[0].jev_request_id.startswith("orphan:7:"))
            self.assertEqual((orphan_obs[0].privacy_tier, orphan_obs[0].scope_id), ("work", "work_quarantine"))

            spoof_obs = [o for o in out1.jev_observations if o.question_id.startswith("quar:8:")]
            self.assertEqual(len(spoof_obs), 1)
            self.assertTrue(spoof_obs[0].jev_request_id.startswith("quar:8:"))
            self.assertEqual((spoof_obs[0].privacy_tier, spoof_obs[0].scope_id), ("work", "work_quarantine"))

            # Persist Poll 1 in real RSIWarehouse
            wh_path = Path(tmp) / "warehouse.sqlite"
            wh = RSIWarehouse(wh_path)
            try:
                wh.ingest(out1)
                ro1 = open_readonly_sqlite(wh_path)
                try:
                    gen_row_1 = ro1.execute(
                        "SELECT generation_id FROM ods_source_generation WHERE source_natural_key = ? ORDER BY generation_id DESC LIMIT 1",
                        (out1.generation.source_natural_key,),
                    ).fetchone()
                finally:
                    ro1.close()
                self.assertIsNotNone(gen_row_1)
                gen_id_1 = int(gen_row_1[0])
                persisted_gen = SourceGenerationRecord(
                    device_id=out1.generation.device_id,
                    source_kind=out1.generation.source_kind,
                    agent_host=out1.generation.agent_host,
                    source_natural_key=out1.generation.source_natural_key,
                    first_line_sha256=out1.generation.first_line_sha256,
                    file_inode_token=out1.generation.file_inode_token,
                    generation_token=out1.generation.generation_token,
                    pointer_uri=out1.generation.pointer_uri,
                    last_known_size_bytes=out1.generation.last_known_size_bytes,
                    first_seen_utc_ms=out1.generation.first_seen_utc_ms,
                    retention_status="available",
                    generation_id=gen_id_1,
                )

                # Poll 2: delete the highest-rowid review (rowid 2 -> cursor drops from 10 to 9)
                conn2 = sqlite3.connect(db_path)
                try:
                    conn2.execute("DELETE FROM reviews WHERE id = 'rev-2'")
                    conn2.commit()
                finally:
                    conn2.close()

                out2 = adapter.collect(
                    db_path,
                    device_id="dev-primary",
                    prev_generation=persisted_gen,
                    prev_watermark=out1.watermark,
                    now_utc_ms=fixed_now + 10_000,
                )
                self.assertTrue(out2.rotated)
                self.assertEqual(out2.rotation_reason, "cursor_regressed")
                self.assertEqual(out2.generation.generation_token, "gen-2")
                self.assertIsNone(out2.generation.generation_id)
                self.assertIsNone(out2.watermark.current_generation_id)
                self.assertEqual(out2.watermark.collection_status, "rotated")
                self.assertLess(out2.watermark.watermark_byte_offset, out1.watermark.watermark_byte_offset)

                # Must ingest cleanly into RSIWarehouse without monotonic offset failure
                wh.ingest(out2)
                ro2 = open_readonly_sqlite(wh_path)
                try:
                    gen_row_2 = ro2.execute(
                        "SELECT generation_id, generation_token FROM ods_source_generation WHERE source_natural_key = ? ORDER BY generation_id DESC LIMIT 1",
                        (out2.generation.source_natural_key,),
                    ).fetchone()
                finally:
                    ro2.close()
                self.assertIsNotNone(gen_row_2)
                self.assertNotEqual(int(gen_row_2[0]), gen_id_1)
                self.assertEqual(str(gen_row_2[1]), "gen-2")
            finally:
                wh.close()

    def test_sqlite_scope_alias_disagreement_and_json_blob_quarantined(self) -> None:
        """P1: SQLite scope alias disagreement & JSON BLOB (valid work / undecodable / malformed) quarantine fail-closed."""
        trusted_repos = frozenset({"oss-pub"})
        trusted_scopes = frozenset({"global_public"})
        fixed_now = 1_775_800_000_000

        with tempfile.TemporaryDirectory() as tmp:
            # --- 1) Cindy SQLite ---
            cindy_db = Path(tmp) / "cindy_alias_blob.sqlite"
            conn = sqlite3.connect(cindy_db)
            try:
                conn.executescript(
                    """
                    CREATE TABLE sessions (
                        session_id TEXT NOT NULL,
                        repo_id TEXT,
                        privacy_tier TEXT,
                        scope_id TEXT,
                        model_id TEXT,
                        started_at TEXT,
                        ended_at TEXT
                    );
                    CREATE TABLE tool_events (
                        session_id TEXT NOT NULL,
                        call_id TEXT,
                        tool_name TEXT,
                        arguments_json BLOB,
                        is_error INTEGER DEFAULT 0,
                        occurred_at TEXT
                    );
                    """
                )
                # (a) Public session with tool payload having conflicting aliases privacy_tier="public" AND privacyTier="work"
                conn.execute(
                    "INSERT INTO sessions VALUES ('c-alias', 'oss-pub', 'public', 'global_public', 'm1', '2026-04-10T08:00:00Z', '2026-04-10T08:01:00Z')"
                )
                conn.execute(
                    "INSERT INTO tool_events VALUES ('c-alias', 't-alias', 'read', ?, 0, '2026-04-10T08:00:10Z')",
                    (json.dumps({"privacy_tier": "public", "privacyTier": "work", "scope_id": "global_public"}),),
                )
                # (b) Public session with UTF-8 JSON BLOB declaring work
                conn.execute(
                    "INSERT INTO sessions VALUES ('c-blob-work', 'oss-pub', 'public', 'global_public', 'm1', '2026-04-10T08:02:00Z', '2026-04-10T08:03:00Z')"
                )
                conn.execute(
                    "INSERT INTO tool_events VALUES ('c-blob-work', 't-blob-work', 'read', ?, 0, '2026-04-10T08:02:10Z')",
                    (sqlite3.Binary(b'{"privacy_tier": "work", "scope_id": "work_internal"}'),),
                )
                # (c) Public session with undecodable binary BLOB -> fail-closed quarantine
                conn.execute(
                    "INSERT INTO sessions VALUES ('c-blob-bad', 'oss-pub', 'public', 'global_public', 'm1', '2026-04-10T08:04:00Z', '2026-04-10T08:05:00Z')"
                )
                conn.execute(
                    "INSERT INTO tool_events VALUES ('c-blob-bad', 't-blob-bad', 'read', ?, 0, '2026-04-10T08:04:10Z')",
                    (sqlite3.Binary(b"\xff\xfe\x00not-utf8"),),
                )
                # (d) Public session with malformed JSON string -> fail-closed quarantine
                conn.execute(
                    "INSERT INTO sessions VALUES ('c-str-bad', 'oss-pub', 'public', 'global_public', 'm1', '2026-04-10T08:06:00Z', '2026-04-10T08:07:00Z')"
                )
                conn.execute(
                    "INSERT INTO tool_events VALUES ('c-str-bad', 't-str-bad', 'read', ?, 0, '2026-04-10T08:06:10Z')",
                    ("{malformed-json",),
                )
                # (e) Clean public session with valid UTF-8 JSON BLOB (no work scope) -> stays public
                conn.execute(
                    "INSERT INTO sessions VALUES ('c-clean', 'oss-pub', 'public', 'global_public', 'm1', '2026-04-10T08:08:00Z', '2026-04-10T08:09:00Z')"
                )
                conn.execute(
                    "INSERT INTO tool_events VALUES ('c-clean', 't-clean', 'read', ?, 0, '2026-04-10T08:08:10Z')",
                    (sqlite3.Binary(b'{"path": "README.md"}'),),
                )
                conn.commit()
            finally:
                conn.close()

            cindy_out = CindyCollectorAdapter(
                trusted_public_repos=trusted_repos,
                trusted_public_scopes=trusted_scopes,
            ).collect(cindy_db, device_id="dev-primary", now_utc_ms=fixed_now)
            c_by_id = {s.external_session_id: (s.privacy_tier, s.scope_id) for s in cindy_out.sessions}
            self.assertEqual(c_by_id["c-alias"], ("work", "work_quarantine"))
            self.assertEqual(c_by_id["c-blob-work"], ("work", "work_quarantine"))
            self.assertEqual(c_by_id["c-blob-bad"], ("work", "work_quarantine"))
            self.assertEqual(c_by_id["c-str-bad"], ("work", "work_quarantine"))
            self.assertEqual(c_by_id["c-clean"], ("public", "global_public"))

            # --- 2) Copilot CLI SQLite ---
            cop_db = Path(tmp) / "copilot_alias_blob.sqlite"
            conn2 = sqlite3.connect(cop_db)
            try:
                conn2.executescript(
                    """
                    CREATE TABLE copilot_sessions (
                        session_id TEXT NOT NULL,
                        repo_id TEXT,
                        privacy_tier TEXT,
                        scope_id TEXT,
                        model_id TEXT,
                        started_at TEXT,
                        ended_at TEXT
                    );
                    CREATE TABLE copilot_tool_events (
                        session_id TEXT NOT NULL,
                        call_id TEXT,
                        tool_name TEXT,
                        arguments_json BLOB,
                        is_error INTEGER DEFAULT 0,
                        occurred_at TEXT
                    );
                    """
                )
                conn2.execute(
                    "INSERT INTO copilot_sessions VALUES ('cop-alias', 'oss-pub', 'public', 'global_public', 'gpt-5', '2026-04-10T08:00:00Z', '2026-04-10T08:01:00Z')"
                )
                conn2.execute(
                    "INSERT INTO copilot_tool_events VALUES ('cop-alias', 'ct-1', 'read', ?, 0, '2026-04-10T08:00:10Z')",
                    (json.dumps({"privacy_tier": "public", "privacyTier": "work", "scope_id": "global_public"}),),
                )
                conn2.execute(
                    "INSERT INTO copilot_sessions VALUES ('cop-blob', 'oss-pub', 'public', 'global_public', 'gpt-5', '2026-04-10T08:02:00Z', '2026-04-10T08:03:00Z')"
                )
                conn2.execute(
                    "INSERT INTO copilot_tool_events VALUES ('cop-blob', 'ct-2', 'read', ?, 0, '2026-04-10T08:02:10Z')",
                    (sqlite3.Binary(b'{"data": {"privacyTier": "work"}}'),),
                )
                conn2.commit()
            finally:
                conn2.close()

            cop_out = CopilotCLICollectorAdapter(
                trusted_public_repos=trusted_repos,
                trusted_public_scopes=trusted_scopes,
            ).collect(cop_db, device_id="dev-primary", now_utc_ms=fixed_now)
            cop_by_id = {s.external_session_id: (s.privacy_tier, s.scope_id) for s in cop_out.sessions}
            self.assertEqual(cop_by_id["cop-alias"], ("work", "work_quarantine"))
            self.assertEqual(cop_by_id["cop-blob"], ("work", "work_quarantine"))

    def test_disjoint_tool_call_natural_id_namespace_zero_collision(self) -> None:
        """P1: Raw tool call IDs literally named 'c1:cross-scope:2' or 'xscope:...' never collide with cross-scope IDs."""
        trusted_repos = frozenset({"oss-pub"})
        fixed_now = 1_775_800_000_000

        with tempfile.TemporaryDirectory() as tmp:
            # 1) Pi JSONL
            pi_path = Path(tmp) / "pi_collision.jsonl"
            pi_lines = [
                json.dumps(
                    {
                        "session_id": "pi-col",
                        "type": "tool_call",
                        "tool_call_id": "c1",
                        "tool_name": "bash",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "timestamp": "2026-04-10T08:00:00Z",
                    }
                ),
                json.dumps(
                    {
                        "session_id": "pi-col",
                        "type": "tool_result",
                        "tool_call_id": "c1",
                        "tool_name": "bash",
                        "is_error": True,
                        "privacy_tier": "work",
                        "timestamp": "2026-04-10T08:00:01Z",
                    }
                ),
                json.dumps(
                    {
                        "session_id": "pi-col",
                        "type": "tool_call",
                        "tool_call_id": "c1:cross-scope:2",
                        "tool_name": "read",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "timestamp": "2026-04-10T08:00:02Z",
                    }
                ),
                json.dumps(
                    {
                        "session_id": "pi-col",
                        "type": "tool_call",
                        "tool_call_id": "xscope:1:work:work_quarantine:c1",
                        "tool_name": "read",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "timestamp": "2026-04-10T08:00:03Z",
                    }
                ),
            ]
            pi_path.write_text("\n".join(pi_lines) + "\n", encoding="utf-8")
            pi_out = PiCollectorAdapter(trusted_public_repos=trusted_repos).collect(
                pi_path, device_id="dev-primary", now_utc_ms=fixed_now
            )
            pi_ids = [t.tool_call_natural_id for t in pi_out.tool_events]
            self.assertEqual(len(pi_ids), 4)
            self.assertEqual(len(set(pi_ids)), 4, msg=f"Pi IDs collided: {pi_ids}")
            self.assertIn("raw:6:public:13:global_public:c1", pi_ids)
            self.assertIn("xscope:1:4:work:15:work_quarantine:c1", pi_ids)
            self.assertIn("raw:6:public:13:global_public:c1:cross-scope:2", pi_ids)
            self.assertIn("raw:6:public:13:global_public:xscope:1:work:work_quarantine:c1", pi_ids)

            # 2) Copilot CLI JSONL
            cop_path = Path(tmp) / "cop_collision.jsonl"
            cop_lines = [
                json.dumps(
                    {
                        "sessionId": "cop-col",
                        "type": "tool.execution_start",
                        "timestamp": "2026-04-10T08:00:00Z",
                        "data": {"toolCallId": "c1", "toolName": "bash", "repoId": "oss-pub", "privacyTier": "public"},
                    }
                ),
                json.dumps(
                    {
                        "sessionId": "cop-col",
                        "type": "tool.execution_complete",
                        "timestamp": "2026-04-10T08:00:01Z",
                        "data": {"toolCallId": "c1", "toolName": "bash", "success": False, "privacyTier": "work"},
                    }
                ),
                json.dumps(
                    {
                        "sessionId": "cop-col",
                        "type": "tool.execution_start",
                        "timestamp": "2026-04-10T08:00:02Z",
                        "data": {
                            "toolCallId": "c1:cross-scope:2",
                            "toolName": "view",
                            "repoId": "oss-pub",
                            "privacyTier": "public",
                        },
                    }
                ),
            ]
            cop_path.write_text("\n".join(cop_lines) + "\n", encoding="utf-8")
            cop_out = CopilotCLICollectorAdapter(trusted_public_repos=trusted_repos).collect(
                cop_path, device_id="dev-primary", now_utc_ms=fixed_now
            )
            cop_ids = [t.tool_call_natural_id for t in cop_out.tool_events]
            self.assertEqual(len(cop_ids), 3)
            self.assertEqual(len(set(cop_ids)), 3, msg=f"Copilot IDs collided: {cop_ids}")
            self.assertIn("raw:6:public:13:global_public:c1:cross-scope:2", cop_ids)
            self.assertIn("xscope:1:4:work:15:work_quarantine:c1", cop_ids)

            # 3) Cindy JSONL
            cindy_path = Path(tmp) / "cindy_collision.jsonl"
            cindy_lines = [
                json.dumps(
                    {
                        "session_id": "cindy-col",
                        "tool_name": "bash",
                        "call_id": "c1",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "timestamp": "2026-04-10T08:00:00Z",
                    }
                ),
                json.dumps(
                    {
                        "session_id": "cindy-col",
                        "tool_name": "bash",
                        "call_id": "c1",
                        "is_error": True,
                        "privacy_tier": "work",
                        "timestamp": "2026-04-10T08:00:01Z",
                    }
                ),
                json.dumps(
                    {
                        "session_id": "cindy-col",
                        "tool_name": "read",
                        "call_id": "c1:cross-scope:2",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "timestamp": "2026-04-10T08:00:02Z",
                    }
                ),
            ]
            cindy_path.write_text("\n".join(cindy_lines) + "\n", encoding="utf-8")
            cindy_out = CindyCollectorAdapter(trusted_public_repos=trusted_repos).collect(
                cindy_path, device_id="dev-primary", now_utc_ms=fixed_now
            )
            cindy_ids = [t.tool_call_natural_id for t in cindy_out.tool_events]
            self.assertEqual(len(cindy_ids), 3)
            self.assertEqual(len(set(cindy_ids)), 3, msg=f"Cindy IDs collided: {cindy_ids}")
            self.assertIn("raw:6:public:13:global_public:c1:cross-scope:2", cindy_ids)
            self.assertIn("xscope:1:4:work:15:work_quarantine:c1", cindy_ids)

    def test_falcon_mutually_disjoint_src_orphan_quar_namespaces_zero_collision(self) -> None:
        """P1: Literal 'reserved-q:...' and 'orphan-q-7' coexist with actual orphan & quarantined rows with ZERO collision."""
        fixed_now = 1_775_800_000_000
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "falcon_disjoint_3way.sqlite"
            conn = sqlite3.connect(db_path)
            try:
                conn.executescript(
                    """
                    CREATE TABLE sources (id TEXT PRIMARY KEY, name TEXT NOT NULL);
                    CREATE TABLE requests (id TEXT, source_id TEXT NOT NULL, created_at TEXT);
                    CREATE TABLE questions (
                        id TEXT,
                        request_id TEXT,
                        question_type TEXT NOT NULL,
                        result_label TEXT,
                        confidence REAL,
                        margin REAL,
                        created_at TEXT
                    );
                    CREATE TABLE reviews (
                        id TEXT PRIMARY KEY,
                        question_id TEXT NOT NULL,
                        status TEXT NOT NULL,
                        override_label TEXT,
                        reviewed_at TEXT
                    );
                    """
                )
                conn.execute("INSERT INTO sources VALUES ('src-pub', 'public-demo-skill')")
                # 1) Literal 'reserved-q:deadbeef' / 'reserved-req:deadbeef'
                conn.execute("INSERT INTO requests VALUES ('reserved-req:deadbeef', 'src-pub', '2026-04-10T08:00:00Z')")
                conn.execute(
                    "INSERT INTO questions (rowid, id, request_id, question_type, result_label, confidence, margin, created_at) "
                    "VALUES (1, 'reserved-q:deadbeef', 'reserved-req:deadbeef', 'choice', 'A', 0.90, 0.50, '2026-04-10T08:00:01Z')"
                )
                # 2) Literal 'orphan-q-7' / 'orphan-req-7'
                conn.execute("INSERT INTO requests VALUES ('orphan-req-7', 'src-pub', '2026-04-10T08:00:02Z')")
                conn.execute(
                    "INSERT INTO questions (rowid, id, request_id, question_type, result_label, confidence, margin, created_at) "
                    "VALUES (2, 'orphan-q-7', 'orphan-req-7', 'choice', 'B', 0.90, 0.50, '2026-04-10T08:00:03Z')"
                )
                # 3) Actual orphan row (NULL id & NULL request_id)
                conn.execute(
                    "INSERT INTO questions (rowid, id, request_id, question_type, result_label, confidence, margin, created_at) "
                    "VALUES (7, NULL, NULL, 'choice', 'C', 0.85, 0.40, '2026-04-10T08:00:04Z')"
                )
                # 4) Quarantined duplicate request_id row
                conn.execute("INSERT INTO requests VALUES ('dup-req', 'src-pub', '2026-04-10T08:00:05Z')")
                conn.execute("INSERT INTO requests VALUES ('dup-req', 'src-other', '2026-04-10T08:00:06Z')")
                conn.execute(
                    "INSERT INTO questions (rowid, id, request_id, question_type, result_label, confidence, margin, created_at) "
                    "VALUES (8, 'q-dup', 'dup-req', 'choice', 'D', 0.85, 0.40, '2026-04-10T08:00:07Z')"
                )
                # 5) Quarantined reserved '__rsi_orphan__:' spoof row
                conn.execute(
                    "INSERT INTO requests VALUES ('__rsi_orphan__:req:7:spoof', 'src-pub', '2026-04-10T08:00:08Z')"
                )
                conn.execute(
                    "INSERT INTO questions (rowid, id, request_id, question_type, result_label, confidence, margin, created_at) "
                    "VALUES (9, '__rsi_orphan__:q:7:spoof', '__rsi_orphan__:req:7:spoof', 'choice', 'E', 0.91, 0.50, '2026-04-10T08:00:09Z')"
                )
                conn.commit()
            finally:
                conn.close()

            adapter = FalconJevCollector(known_public_skills=frozenset({"public-demo-skill"}))
            out = adapter.collect(db_path, device_id="dev-primary", now_utc_ms=fixed_now)
            self.assertEqual(len(out.jev_observations), 5)

            keys = [(o.device_id, o.jev_request_id, o.question_id) for o in out.jev_observations]
            self.assertEqual(len(set(keys)), 5, msg=f"Key collision detected: {keys}")

            by_q = {o.question_id: o for o in out.jev_observations}
            self.assertIn("src:reserved-q:deadbeef", by_q)
            self.assertEqual(by_q["src:reserved-q:deadbeef"].jev_request_id, "src:reserved-req:deadbeef")
            self.assertEqual(by_q["src:reserved-q:deadbeef"].privacy_tier, "public")

            self.assertIn("src:orphan-q-7", by_q)
            self.assertEqual(by_q["src:orphan-q-7"].jev_request_id, "src:orphan-req-7")
            self.assertEqual(by_q["src:orphan-q-7"].privacy_tier, "public")

            self.assertIn("src:q-dup", by_q)
            self.assertTrue(by_q["src:q-dup"].jev_request_id.startswith("quar:8:"))
            self.assertEqual(by_q["src:q-dup"].privacy_tier, "work")

            orphan_rows = [o for o in out.jev_observations if o.question_id.startswith("orphan:7:")]
            self.assertEqual(len(orphan_rows), 1)
            self.assertTrue(orphan_rows[0].jev_request_id.startswith("orphan:7:"))
            self.assertEqual(orphan_rows[0].privacy_tier, "work")

            quar_rows = [o for o in out.jev_observations if o.question_id.startswith("quar:9:")]
            self.assertEqual(len(quar_rows), 1)
            self.assertTrue(quar_rows[0].jev_request_id.startswith("quar:9:"))
            self.assertEqual(quar_rows[0].privacy_tier, "work")

    def test_retired_source_missing_preserves_retention_status_without_reviving(self) -> None:
        """P1: Missing retired source preserves prior retention_status ('rotated') and never revives to 'available'."""
        fixed_now = 1_775_800_000_000
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "pi_retired_missing.jsonl"
            log_path.write_text(
                json.dumps(
                    {
                        "session_id": "s-ret",
                        "type": "message",
                        "role": "user",
                        "content": "hello",
                        "timestamp": "2026-04-10T08:00:00Z",
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            adapter = PiCollectorAdapter()
            out1 = adapter.collect(log_path, device_id="dev-primary", now_utc_ms=fixed_now)

            # Simulate warehouse retiring gen-1 to 'rotated' with persisted generation_id=42
            retired_gen = SourceGenerationRecord(
                device_id=out1.generation.device_id,
                source_kind=out1.generation.source_kind,
                agent_host=out1.generation.agent_host,
                source_natural_key=out1.generation.source_natural_key,
                first_line_sha256=out1.generation.first_line_sha256,
                file_inode_token=out1.generation.file_inode_token,
                generation_token=out1.generation.generation_token,
                pointer_uri=out1.generation.pointer_uri,
                last_known_size_bytes=out1.generation.last_known_size_bytes,
                first_seen_utc_ms=out1.generation.first_seen_utc_ms,
                retention_status="rotated",
                generation_id=42,
            )

            # Remove the file so the next poll observes 'missing'
            log_path.unlink()
            out2 = adapter.collect(
                log_path,
                device_id="dev-primary",
                prev_generation=retired_gen,
                prev_watermark=out1.watermark,
                now_utc_ms=fixed_now + 5_000,
            )
            self.assertEqual(out2.generation.retention_status, "rotated")
            self.assertNotEqual(out2.generation.retention_status, "available")
            self.assertEqual(out2.generation.generation_id, 42)
            self.assertEqual(out2.generation.generation_token, "gen-1")
            self.assertEqual(out2.watermark.collection_status, "missing")
            self.assertEqual(out2.watermark.current_generation_id, 42)
            self.assertFalse(out2.rotated)

            # Brand-new missing source with no prior generation -> retention_status='missing'
            never_seen = Path(tmp) / "never_existed.jsonl"
            out_new = adapter.collect(never_seen, device_id="dev-primary", now_utc_ms=fixed_now + 6_000)
            self.assertEqual(out_new.generation.retention_status, "missing")
            self.assertIsNone(out_new.generation.generation_id)
            self.assertEqual(out_new.generation.generation_token, "gen-1")
            self.assertEqual(out_new.watermark.collection_status, "missing")

            # SQLite collector (Falcon) missing retired source also preserves 'rotated'
            missing_db = Path(tmp) / "falcon_retired_missing.sqlite"
            falcon_retired_gen = SourceGenerationRecord(
                device_id="dev-primary",
                source_kind="falcon_jev",
                agent_host=None,
                source_natural_key="src-000000000000000000000000",
                first_line_sha256="a" * 64,
                file_inode_token="1:2",
                generation_token="gen-3",
                pointer_uri="rsi-source://dev-primary/falcon_jev/src-000000000000000000000000",
                last_known_size_bytes=4096,
                first_seen_utc_ms=fixed_now,
                retention_status="rotated",
                generation_id=77,
            )
            f_out = FalconJevCollector().collect(
                missing_db,
                device_id="dev-primary",
                prev_generation=falcon_retired_gen,
                now_utc_ms=fixed_now + 7_000,
            )
            self.assertEqual(f_out.generation.retention_status, "rotated")
            self.assertEqual(f_out.generation.generation_id, 77)
            self.assertEqual(f_out.generation.generation_token, "gen-3")
            self.assertEqual(f_out.watermark.collection_status, "missing")

    def test_sqlite_json_array_blob_and_duplicate_json_key_quarantined(self) -> None:
        """Pass 7 P1 #1: BLOB JSON array [{"privacy_tier":"work"}], duplicate JSON keys, and primitive JSON shapes quarantine fail-closed."""
        fixed_now = 1_775_800_000_000
        trusted_repos = frozenset({"oss-pub"})

        # Direct helper check: duplicate JSON keys in raw object MUST NOT collapse
        dup_scopes = extract_row_explicit_scopes(
            {"arguments_json": '{"privacy_tier": "public", "repo_id": "oss-pub", "privacy_tier": "work"}'},
            trusted_public_repos=trusted_repos,
            always_classify_top_level=False,
        )
        self.assertIn(("public", "global_public"), dup_scopes)
        self.assertIn(("work", "work_quarantine"), dup_scopes)

        # Direct helper check: JSON array BLOB containing work-scoped dict
        arr_scopes = extract_row_explicit_scopes(
            {"arguments_json": b'[{"privacy_tier": "work"}]'},
            trusted_public_repos=trusted_repos,
            always_classify_top_level=False,
        )
        self.assertEqual(arr_scopes, {("work", "work_quarantine")})

        # Direct helper check: unsupported non-dict/non-list top-level JSON primitive -> quarantine
        prim_scopes = extract_row_explicit_scopes(
            {"arguments_json": b'"not-an-object"'},
            trusted_public_repos=trusted_repos,
            always_classify_top_level=False,
        )
        self.assertEqual(prim_scopes, {("work", "work_quarantine")})

        # End-to-end Cindy SQLite check with (a) BLOB JSON array and (b) duplicate JSON key
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cindy_json_array_dup.sqlite"
            conn = sqlite3.connect(db_path)
            try:
                conn.executescript(
                    """
                    CREATE TABLE sessions (
                        session_id TEXT PRIMARY KEY,
                        repo_id TEXT,
                        privacy_tier TEXT,
                        scope_id TEXT,
                        model_id TEXT,
                        started_at TEXT
                    );
                    CREATE TABLE tool_events (
                        call_id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL,
                        tool_name TEXT NOT NULL,
                        arguments_json BLOB,
                        occurred_at TEXT
                    );
                    """
                )
                # Session A: public session with BLOB JSON array containing work scope
                conn.execute(
                    "INSERT INTO sessions VALUES ('s-arr', 'oss-pub', 'public', 'global_public', 'm1', '2026-04-10T08:00:00Z')"
                )
                conn.execute(
                    "INSERT INTO tool_events VALUES ('t-arr', 's-arr', 'bash', ?, '2026-04-10T08:00:01Z')",
                    (b'[{"privacy_tier": "work"}]',),
                )
                # Session B: public session with duplicate JSON key {"privacy_tier":"public","privacy_tier":"work"}
                conn.execute(
                    "INSERT INTO sessions VALUES ('s-dup', 'oss-pub', 'public', 'global_public', 'm1', '2026-04-10T08:01:00Z')"
                )
                conn.execute(
                    "INSERT INTO tool_events VALUES ('t-dup', 's-dup', 'bash', ?, '2026-04-10T08:01:01Z')",
                    (b'{"privacy_tier": "public", "repo_id": "oss-pub", "privacy_tier": "work"}',),
                )
                # Session C: public session with non-dict/non-list primitive JSON in container column
                conn.execute(
                    "INSERT INTO sessions VALUES ('s-prim', 'oss-pub', 'public', 'global_public', 'm1', '2026-04-10T08:02:00Z')"
                )
                conn.execute(
                    "INSERT INTO tool_events VALUES ('t-prim', 's-prim', 'bash', ?, '2026-04-10T08:02:01Z')",
                    (b"12345",),
                )
                conn.commit()
            finally:
                conn.close()

            out = CindyCollectorAdapter(trusted_public_repos=trusted_repos).collect(
                db_path, device_id="dev-primary", now_utc_ms=fixed_now
            )
            by_sid = {s.external_session_id: (s.privacy_tier, s.scope_id) for s in out.sessions}
            self.assertEqual(by_sid["s-arr"], ("work", "work_quarantine"))
            self.assertEqual(by_sid["s-dup"], ("work", "work_quarantine"))
            self.assertEqual(by_sid["s-prim"], ("work", "work_quarantine"))

    def test_copilot_jsonl_top_level_vs_data_privacy_conflict_quarantined(self) -> None:
        """Pass 7 P1 #2: Copilot JSONL trusted event with top-level privacy_tier='public' AND data.privacyTier='work' quarantines."""
        fixed_now = 1_775_800_000_000
        trusted_repos = frozenset({"oss-pub"})
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "copilot_conflict.jsonl"
            line = json.dumps(
                {
                    "type": "session.start",
                    "sessionId": "cop-conflict-1",
                    "timestamp": "2026-04-10T08:00:00Z",
                    "privacy_tier": "public",
                    "repo_id": "oss-pub",
                    "data": {
                        "privacyTier": "work",
                        "model": "gpt-5",
                        "content": "Read skills/demo-skill/SKILL.md",
                    },
                }
            )
            log_path.write_text(line + "\n", encoding="utf-8")

            out = CopilotCLICollectorAdapter(trusted_public_repos=trusted_repos).collect(
                log_path, device_id="dev-primary", now_utc_ms=fixed_now
            )
            self.assertEqual(len(out.sessions), 1)
            self.assertEqual(
                (out.sessions[0].privacy_tier, out.sessions[0].scope_id),
                ("work", "work_quarantine"),
            )
            self.assertEqual(len(out.skill_exposures), 1)
            self.assertEqual(
                (out.skill_exposures[0].privacy_tier, out.skill_exposures[0].scope_id),
                ("work", "work_quarantine"),
            )

    def test_sqlite_collectors_handle_permission_denied_and_operational_error_cleanly(self) -> None:
        """Pass 7 P1 #3: Cindy, Copilot, and Falcon SQLite collectors return status-only permission_denied preserving prev_generation."""
        fixed_now = 1_775_800_000_000
        with tempfile.TemporaryDirectory() as tmp:
            cases = [
                (
                    "cindy",
                    CindyCollectorAdapter(),
                    Path(tmp) / "cindy_perm.sqlite",
                    "rsi_warehouse.collectors.cindy.open_readonly_sqlite",
                    "cindy_session",
                    "cindy",
                ),
                (
                    "copilot",
                    CopilotCLICollectorAdapter(),
                    Path(tmp) / "copilot_perm.sqlite",
                    "rsi_warehouse.collectors.copilot_cli.open_readonly_sqlite",
                    "copilot_cli_session",
                    "copilot_cli",
                ),
                (
                    "falcon",
                    FalconJevCollector(),
                    Path(tmp) / "falcon_perm.sqlite",
                    "rsi_warehouse.collectors.falcon_jev.open_readonly_sqlite",
                    "falcon_jev",
                    None,
                ),
            ]

            for label, adapter, db_path, patch_target, source_kind, agent_host in cases:
                db_path.write_bytes(b"placeholder-sqlite-bytes")
                prev_gen = SourceGenerationRecord(
                    device_id="dev-primary",
                    source_kind=source_kind,
                    agent_host=agent_host,
                    source_natural_key="src-111111111111111111111111",
                    first_line_sha256="b" * 64,
                    file_inode_token="9:99",
                    generation_token="gen-4",
                    pointer_uri=f"rsi-source://dev-primary/{source_kind}/src-111111111111111111111111",
                    last_known_size_bytes=8192,
                    first_seen_utc_ms=fixed_now - 50_000,
                    retention_status="rotated",
                    generation_id=88,
                )
                prev_wm = IngestWatermarkRecord(
                    device_id="dev-primary",
                    source_kind=source_kind,
                    source_natural_key="src-111111111111111111111111",
                    watermark_byte_offset=12,
                    consumed_prefix_sha256="c" * 64,
                    file_mtime_epoch_ms=fixed_now - 10_000,
                    collection_status="ok",
                    updated_at_utc_ms=fixed_now - 10_000,
                    current_generation_id=88,
                )

                # 1) sqlite3.OperationalError("unable to open database file") on existing file
                with mock.patch(
                    patch_target,
                    side_effect=sqlite3.OperationalError("unable to open database file"),
                ):
                    out_op = adapter.collect(
                        db_path,
                        device_id="dev-primary",
                        prev_generation=prev_gen,
                        prev_watermark=prev_wm,
                        now_utc_ms=fixed_now,
                    )
                self.assertEqual(out_op.watermark.collection_status, "permission_denied", msg=label)
                self.assertEqual(out_op.generation.retention_status, "rotated", msg=label)
                self.assertEqual(out_op.generation.generation_id, 88, msg=label)
                self.assertEqual(out_op.generation.generation_token, "gen-4", msg=label)
                self.assertEqual(out_op.generation.first_seen_utc_ms, fixed_now - 50_000, msg=label)
                self.assertEqual(out_op.generation.last_known_size_bytes, 8192, msg=label)
                self.assertEqual(out_op.sessions, (), msg=label)
                self.assertEqual(out_op.jev_observations, (), msg=label)

                # 2) PermissionError on open
                with mock.patch(patch_target, side_effect=PermissionError("access denied")):
                    out_perm = adapter.collect(
                        db_path,
                        device_id="dev-primary",
                        prev_generation=prev_gen,
                        prev_watermark=prev_wm,
                        now_utc_ms=fixed_now + 1_000,
                    )
                self.assertEqual(out_perm.watermark.collection_status, "permission_denied", msg=label)
                self.assertEqual(out_perm.generation.retention_status, "rotated", msg=label)
                self.assertEqual(out_perm.generation.generation_id, 88, msg=label)

    def test_injective_length_prefixed_tool_call_id_and_sqlite_generated_fallback_disjoint(self) -> None:
        """Pass 7 P1 #4: Length-prefixed tool_call_natural_id is 100% injective and SQLite literal vs generated IDs never collide."""
        id_a = encode_tool_call_natural_id("b", ("work", "team:a"))
        id_b = encode_tool_call_natural_id("a:b", ("work", "team"))
        self.assertNotEqual(id_a, id_b)
        self.assertEqual(id_a, "raw:4:work:6:team:a:b")
        self.assertEqual(id_b, "raw:4:work:4:team:a:b")

        gen_id = encode_tool_call_natural_id("cindy-tool-1", ("work", "work_quarantine"), is_generated=True)
        raw_id = encode_tool_call_natural_id("cindy-tool-1", ("work", "work_quarantine"), is_generated=False)
        self.assertNotEqual(gen_id, raw_id)
        self.assertTrue(gen_id.startswith("gen:"))
        self.assertTrue(raw_id.startswith("raw:"))

        # SQLite Cindy: rowid 1 has NULL call_id (generated fallback 'cindy-tool-1'),
        # rowid 2 has literal call_id = 'cindy-tool-1' -> ZERO collision!
        fixed_now = 1_775_800_000_000
        with tempfile.TemporaryDirectory() as tmp:
            cindy_db = Path(tmp) / "cindy_gen_vs_raw.sqlite"
            conn = sqlite3.connect(cindy_db)
            try:
                conn.executescript(
                    """
                    CREATE TABLE sessions (
                        session_id TEXT PRIMARY KEY,
                        privacy_tier TEXT,
                        scope_id TEXT,
                        started_at TEXT
                    );
                    CREATE TABLE tool_events (
                        call_id TEXT,
                        session_id TEXT NOT NULL,
                        tool_name TEXT NOT NULL,
                        arguments_json TEXT,
                        occurred_at TEXT
                    );
                    """
                )
                conn.execute("INSERT INTO sessions VALUES ('s1', 'work', 'work_quarantine', '2026-04-10T08:00:00Z')")
                conn.execute(
                    "INSERT INTO tool_events (rowid, call_id, session_id, tool_name, arguments_json, occurred_at) "
                    "VALUES (1, NULL, 's1', 'bash', '{}', '2026-04-10T08:00:01Z')"
                )
                conn.execute(
                    "INSERT INTO tool_events (rowid, call_id, session_id, tool_name, arguments_json, occurred_at) "
                    "VALUES (2, 'cindy-tool-1', 's1', 'bash', '{}', '2026-04-10T08:00:02Z')"
                )
                conn.commit()
            finally:
                conn.close()

            out = CindyCollectorAdapter().collect(cindy_db, device_id="dev-primary", now_utc_ms=fixed_now)
            ids = [t.tool_call_natural_id for t in out.tool_events]
            self.assertEqual(len(ids), 2)
            self.assertEqual(len(set(ids)), 2, msg=f"SQLite literal vs generated IDs collided: {ids}")
            self.assertIn("raw:6:sqlite:3:row:cindy_sqlite:tool_events:rowid:1", ids)
            self.assertIn("raw:6:sqlite:3:row:cindy_sqlite:tool_events:rowid:2", ids)

            # SQLite Copilot: rowid 1 has NULL call_id (generated fallback 'copilot-tool-1'),
            # rowid 2 has literal call_id = 'copilot-tool-1' -> ZERO collision!
            cop_db = Path(tmp) / "copilot_gen_vs_raw.sqlite"
            cconn = sqlite3.connect(cop_db)
            try:
                cconn.executescript(
                    """
                    CREATE TABLE copilot_sessions (
                        session_id TEXT PRIMARY KEY,
                        privacy_tier TEXT,
                        scope_id TEXT,
                        started_at TEXT
                    );
                    CREATE TABLE copilot_tool_events (
                        call_id TEXT,
                        session_id TEXT NOT NULL,
                        tool_name TEXT NOT NULL,
                        arguments_json TEXT,
                        occurred_at TEXT
                    );
                    """
                )
                cconn.execute(
                    "INSERT INTO copilot_sessions VALUES ('cs1', 'work', 'work_quarantine', '2026-04-10T08:00:00Z')"
                )
                cconn.execute(
                    "INSERT INTO copilot_tool_events (rowid, call_id, session_id, tool_name, arguments_json, occurred_at) "
                    "VALUES (1, NULL, 'cs1', 'read', '{}', '2026-04-10T08:00:01Z')"
                )
                cconn.execute(
                    "INSERT INTO copilot_tool_events (rowid, call_id, session_id, tool_name, arguments_json, occurred_at) "
                    "VALUES (2, 'copilot-tool-1', 'cs1', 'read', '{}', '2026-04-10T08:00:02Z')"
                )
                cconn.commit()
            finally:
                cconn.close()

            cop_out = CopilotCLICollectorAdapter().collect(cop_db, device_id="dev-primary", now_utc_ms=fixed_now)
            cop_ids = [t.tool_call_natural_id for t in cop_out.tool_events]
            self.assertEqual(len(cop_ids), 2)
            self.assertEqual(len(set(cop_ids)), 2, msg=f"Copilot SQLite IDs collided: {cop_ids}")
            self.assertIn("raw:6:sqlite:3:row:copilot_sqlite:copilot_tool_events:rowid:1", cop_ids)
            self.assertIn("raw:6:sqlite:3:row:copilot_sqlite:copilot_tool_events:rowid:2", cop_ids)

    def test_falcon_real_question_id_stays_stable_when_request_turns_ambiguous(self) -> None:
        """Pass 7 P1 #5: Real questions.id='q-1' retains question_id=='src:q-1' before and after request becomes ambiguous."""
        fixed_now = 1_775_800_000_000
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "falcon_stable_qid.sqlite"
            conn = sqlite3.connect(db_path)
            try:
                conn.executescript(
                    """
                    CREATE TABLE sources (id TEXT PRIMARY KEY, name TEXT NOT NULL);
                    CREATE TABLE requests (id TEXT, source_id TEXT NOT NULL, created_at TEXT);
                    CREATE TABLE questions (
                        id TEXT,
                        request_id TEXT,
                        question_type TEXT NOT NULL,
                        result_label TEXT,
                        confidence REAL,
                        margin REAL,
                        created_at TEXT
                    );
                    CREATE TABLE reviews (
                        id TEXT PRIMARY KEY,
                        question_id TEXT NOT NULL,
                        status TEXT NOT NULL,
                        override_label TEXT,
                        reviewed_at TEXT
                    );
                    """
                )
                conn.execute("INSERT INTO sources VALUES ('src-pub', 'public-demo-skill')")
                conn.execute("INSERT INTO sources VALUES ('src-priv', 'internal-private-skill')")
                conn.execute("INSERT INTO requests VALUES ('req-1', 'src-pub', '2026-04-10T08:00:00Z')")
                conn.execute(
                    "INSERT INTO questions (rowid, id, request_id, question_type, result_label, confidence, margin, created_at) "
                    "VALUES (1, 'q-1', 'req-1', 'choice', 'A', 0.92, 0.55, '2026-04-10T08:00:01Z')"
                )
                conn.commit()
            finally:
                conn.close()

            adapter = FalconJevCollector(known_public_skills=frozenset({"public-demo-skill"}))

            # Poll 1: clean public observation
            out1 = adapter.collect(db_path, device_id="dev-primary", now_utc_ms=fixed_now)
            self.assertEqual(len(out1.jev_observations), 1)
            obs1 = out1.jev_observations[0]
            self.assertEqual(obs1.question_id, "src:q-1")
            self.assertEqual(obs1.jev_request_id, "src:req-1")
            self.assertEqual((obs1.privacy_tier, obs1.scope_id), ("public", "global_public"))

            # Insert duplicate requests.id='req-1' -> request becomes ambiguous!
            conn = sqlite3.connect(db_path)
            try:
                conn.execute("INSERT INTO requests VALUES ('req-1', 'src-priv', '2026-04-10T08:00:05Z')")
                conn.commit()
            finally:
                conn.close()

            # Poll 2: question_id MUST remain stable 'src:q-1' while jev_request_id moves to 'quar:...'
            out2 = adapter.collect(
                db_path,
                device_id="dev-primary",
                prev_generation=out1.generation,
                prev_watermark=out1.watermark,
                now_utc_ms=fixed_now + 5_000,
            )
            self.assertEqual(len(out2.jev_observations), 1)
            obs2 = out2.jev_observations[0]
            self.assertEqual(obs2.question_id, "src:q-1")
            self.assertTrue(obs2.jev_request_id.startswith("quar:1:"))
            self.assertEqual((obs2.privacy_tier, obs2.scope_id), ("work", "work_quarantine"))

            # Duplicate questions.id itself -> both move to 'quar:...' and quarantine without collision
            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    "INSERT INTO questions (rowid, id, request_id, question_type, result_label, confidence, margin, created_at) "
                    "VALUES (2, 'q-1', 'req-1', 'choice', 'B', 0.90, 0.50, '2026-04-10T08:00:10Z')"
                )
                conn.commit()
            finally:
                conn.close()

            out3 = adapter.collect(
                db_path,
                device_id="dev-primary",
                prev_generation=out2.generation,
                prev_watermark=out2.watermark,
                now_utc_ms=fixed_now + 10_000,
            )
            self.assertEqual(len(out3.jev_observations), 2)
            qids = [o.question_id for o in out3.jev_observations]
            self.assertEqual(len(set(qids)), 2)
            self.assertTrue(all(qid.startswith("quar:") for qid in qids))
            self.assertTrue(all((o.privacy_tier, o.scope_id) == ("work", "work_quarantine") for o in out3.jev_observations))

    def test_sqlite_canonical_row_artifact_uri_and_byte_exact_resolver_helper(self) -> None:
        """Pass 7 P1 #6: Cindy & Copilot SQLite emit sqlite-row URI and resolve_sqlite_row_artifact matches byte offsets & SHA-256."""
        fixed_now = 1_775_800_000_000
        with tempfile.TemporaryDirectory() as tmp:
            # 1) Cindy SQLite
            cindy_helper = _load_fixture_helper("cindy_sample.py")
            cindy_db = cindy_helper.build_cindy_sample_db(Path(tmp) / "cindy_art.sqlite")
            cindy_out = CindyCollectorAdapter().collect(
                cindy_db, device_id="dev-primary", now_utc_ms=fixed_now
            )
            self.assertRegex(
                cindy_out.generation.pointer_uri,
                r"^rsi-source://dev-primary/cindy_session/sqlite-row-[0-9a-f]{24}$",
            )
            c_sess = cindy_out.sessions[0]
            c_sess_bytes = resolve_sqlite_row_artifact(
                cindy_db, "sessions", "session_id", c_sess.external_session_id
            )
            self.assertEqual(
                len(c_sess_bytes[c_sess.byte_offset_start : c_sess.byte_offset_end]),
                c_sess.byte_offset_end,
            )
            self.assertEqual(
                sha256_bytes(c_sess_bytes[c_sess.byte_offset_start : c_sess.byte_offset_end]),
                c_sess.excerpt_sha256,
            )

            c_tool = cindy_out.tool_events[0]
            c_tool_rowid = int(c_tool.tool_call_natural_id.rsplit(":", 1)[-1])
            c_tool_bytes = resolve_sqlite_row_artifact(
                cindy_db, "tool_events", "call_id", None, rowid=c_tool_rowid
            )
            self.assertEqual(len(c_tool_bytes), c_tool.byte_offset_end)
            self.assertEqual(
                sha256_bytes(c_tool_bytes[c_tool.byte_offset_start : c_tool.byte_offset_end]),
                c_tool.excerpt_sha256,
            )

            # 2) Copilot SQLite
            cop_db = Path(tmp) / "copilot_art.sqlite"
            cconn = sqlite3.connect(cop_db)
            try:
                cconn.executescript(
                    """
                    CREATE TABLE copilot_sessions (
                        session_id TEXT PRIMARY KEY,
                        model_id TEXT,
                        turn_count INTEGER,
                        prompt_tokens INTEGER,
                        completion_tokens INTEGER,
                        started_at TEXT,
                        ended_at TEXT
                    );
                    CREATE TABLE copilot_tool_events (
                        call_id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL,
                        tool_name TEXT NOT NULL,
                        arguments_json TEXT,
                        exit_code INTEGER,
                        duration_ms INTEGER,
                        occurred_at TEXT
                    );
                    """
                )
                cconn.execute(
                    "INSERT INTO copilot_sessions VALUES ('cop-art-1', 'gpt-5', 2, 100, 50, '2026-04-10T08:00:00Z', '2026-04-10T08:01:00Z')"
                )
                cconn.execute(
                    "INSERT INTO copilot_tool_events VALUES ('cop-call-art-1', 'cop-art-1', 'read', '{\"path\":\"skills/demo-skill/SKILL.md\"}', 0, 12, '2026-04-10T08:00:30Z')"
                )
                cconn.commit()
            finally:
                cconn.close()

            cop_out = CopilotCLICollectorAdapter().collect(
                cop_db, device_id="dev-primary", now_utc_ms=fixed_now
            )
            self.assertRegex(
                cop_out.generation.pointer_uri,
                r"^rsi-source://dev-primary/copilot_cli_session/sqlite-row-[0-9a-f]{24}$",
            )
            cop_sess = cop_out.sessions[0]
            cop_sess_bytes = resolve_sqlite_row_artifact(
                cop_db, "copilot_sessions", "session_id", cop_sess.external_session_id
            )
            self.assertEqual(len(cop_sess_bytes), cop_sess.byte_offset_end)
            self.assertEqual(
                sha256_bytes(cop_sess_bytes[cop_sess.byte_offset_start : cop_sess.byte_offset_end]),
                cop_sess.excerpt_sha256,
            )

            cop_tool = cop_out.tool_events[0]
            cop_tool_bytes = resolve_sqlite_row_artifact(
                cop_db, "copilot_tool_events", "call_id", "cop-call-art-1"
            )
            self.assertEqual(len(cop_tool_bytes), cop_tool.byte_offset_end)
            self.assertEqual(
                sha256_bytes(cop_tool_bytes[cop_tool.byte_offset_start : cop_tool.byte_offset_end]),
                cop_tool.excerpt_sha256,
            )

    def test_falcon_duplicate_question_id_carries_source_question_key(self) -> None:
        """Pass 8 P1 #1: Duplicate questions.id='q-1' emits quar:... question_id AND source_question_key=='src:q-1'."""
        fixed_now = 1_775_800_000_000
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "falcon_dup_q.sqlite"
            conn = sqlite3.connect(db)
            try:
                conn.executescript(
                    """
                    CREATE TABLE sources (id TEXT, name TEXT);
                    CREATE TABLE requests (id TEXT, source_id TEXT, created_at TEXT);
                    CREATE TABLE questions (
                        id TEXT,
                        request_id TEXT,
                        question_type TEXT,
                        result_label TEXT,
                        confidence REAL,
                        margin REAL,
                        created_at TEXT
                    );
                    CREATE TABLE reviews (question_id TEXT, status TEXT, override_label TEXT, reviewed_at TEXT);
                    """
                )
                conn.execute("INSERT INTO sources VALUES ('s-pub', 'pub-skill')")
                conn.execute("INSERT INTO requests VALUES ('req-1', 's-pub', '2026-04-10T08:00:00Z')")
                # Duplicate questions.id = 'q-1'
                conn.execute(
                    "INSERT INTO questions VALUES ('q-1', 'req-1', 'choice', 'yes', 0.9, 0.5, '2026-04-10T08:00:01Z')"
                )
                conn.execute(
                    "INSERT INTO questions VALUES ('q-1', 'req-1', 'choice', 'no', 0.85, 0.4, '2026-04-10T08:00:02Z')"
                )
                # Unique real question_id -> normal src:q-ok
                conn.execute(
                    "INSERT INTO questions VALUES ('q-ok', 'req-1', 'choice', 'yes', 0.9, 0.5, '2026-04-10T08:00:03Z')"
                )
                # Empty / NULL question_id -> orphan with source_question_key=None
                conn.execute(
                    "INSERT INTO questions VALUES (NULL, 'req-1', 'choice', 'yes', 0.9, 0.5, '2026-04-10T08:00:04Z')"
                )
                # Reserved internal prefix -> quar with source_question_key=None
                conn.execute(
                    "INSERT INTO questions VALUES ('__rsi_orphan__:spoof', 'req-1', 'choice', 'yes', 0.9, 0.5, '2026-04-10T08:00:05Z')"
                )
                conn.commit()
            finally:
                conn.close()

            collector = FalconJevCollector(known_public_skills=frozenset({"pub-skill"}))
            out = collector.collect(db, device_id="dev-primary", now_utc_ms=fixed_now)
            self.assertEqual(len(out.jev_observations), 5)

            dup_obs = [o for o in out.jev_observations if o.source_question_key == "src:q-1"]
            self.assertEqual(len(dup_obs), 2)
            self.assertEqual(len({o.question_id for o in dup_obs}), 2)
            for o in dup_obs:
                self.assertTrue(o.question_id.startswith("quar:"))
                self.assertEqual(o.source_question_key, "src:q-1")
                self.assertEqual((o.privacy_tier, o.scope_id), ("work", "work_quarantine"))

            ok_obs = [o for o in out.jev_observations if o.question_id == "src:q-ok"]
            self.assertEqual(len(ok_obs), 1)
            self.assertEqual(ok_obs[0].source_question_key, "src:q-ok")
            self.assertEqual((ok_obs[0].privacy_tier, ok_obs[0].scope_id), ("public", "global_public"))

            null_key_obs = [o for o in out.jev_observations if o.source_question_key is None]
            self.assertEqual(len(null_key_obs), 2)
            self.assertEqual(
                sorted(o.question_id.split(":", 1)[0] for o in null_key_obs),
                ["orphan", "quar"],
            )

    def test_claude_and_codex_namespace_aware_pending_call_keys(self) -> None:
        """Pass 8 P1 #2a: Literal call ID matching generated fallback string never overwrites generated pending call."""
        fixed_now = 1_775_800_000_000
        trusted_repos = frozenset({"oss-pub"})
        with tempfile.TemporaryDirectory() as tmp:
            # 1) Claude Code: line 1 has missing id -> generated fallback `claude-call-0-1`.
            #    line 2 has literal id == `claude-call-0-1`, followed by tool_result for `claude-call-0-1`.
            claude_path = Path(tmp) / "claude_ns.jsonl"
            c_line1 = (
                json.dumps(
                    {
                        "sessionId": "cl-ns-1",
                        "timestamp": "2026-04-10T08:00:00Z",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "assistant",
                        "message": {
                            "role": "assistant",
                            "model": "claude-sonnet",
                            "content": [
                                {"type": "tool_use", "name": "read", "input": {"path": "a.py"}}
                            ],
                        },
                    }
                )
                + "\n"
            )
            c_line2 = (
                json.dumps(
                    {
                        "sessionId": "cl-ns-1",
                        "timestamp": "2026-04-10T08:00:01Z",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "assistant",
                        "message": {
                            "role": "assistant",
                            "model": "claude-sonnet",
                            "content": [
                                {
                                    "type": "tool_use",
                                    "id": "claude-call-0-1",
                                    "name": "bash",
                                    "input": {"command": "pytest"},
                                }
                            ],
                        },
                    }
                )
                + "\n"
            )
            c_line3 = (
                json.dumps(
                    {
                        "sessionId": "cl-ns-1",
                        "timestamp": "2026-04-10T08:00:02Z",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "user",
                        "message": {
                            "role": "user",
                            "content": [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": "claude-call-0-1",
                                    "is_error": True,
                                    "content": "failed",
                                }
                            ],
                        },
                    }
                )
                + "\n"
            )
            claude_path.write_text(c_line1 + c_line2 + c_line3, encoding="utf-8")

            c_out = ClaudeCodeCollectorAdapter(trusted_public_repos=trusted_repos).collect(
                claude_path, device_id="dev-primary", now_utc_ms=fixed_now
            )
            self.assertEqual(len(c_out.tool_events), 2)
            c_by_prefix = {
                ev.tool_call_natural_id.split(":", 1)[0]: ev for ev in c_out.tool_events
            }
            self.assertIn("gen", c_by_prefix)
            self.assertIn("raw", c_by_prefix)
            self.assertEqual(c_by_prefix["gen"].tool_name, "read")
            self.assertEqual(c_by_prefix["gen"].is_error, 0)
            self.assertEqual(c_by_prefix["raw"].tool_name, "bash")
            self.assertEqual(c_by_prefix["raw"].is_error, 1)

            # 2) Codex: line 1 has missing call_id -> generated fallback `codex-call-0-1`.
            #    line 2 has literal call_id == `codex-call-0-1`, followed by function_call_output.
            codex_path = Path(tmp) / "codex_ns.jsonl"
            x_line1 = (
                json.dumps(
                    {
                        "session_id": "cx-ns-1",
                        "timestamp": "2026-04-10T08:00:00Z",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "response_item",
                        "payload": {
                            "type": "function_call",
                            "name": "read",
                            "arguments": "{\"path\":\"a.py\"}",
                        },
                    }
                )
                + "\n"
            )
            x_line2 = (
                json.dumps(
                    {
                        "session_id": "cx-ns-1",
                        "timestamp": "2026-04-10T08:00:01Z",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "response_item",
                        "payload": {
                            "type": "function_call",
                            "call_id": "codex-call-0-1",
                            "name": "shell",
                            "arguments": "{\"command\":\"pytest\"}",
                        },
                    }
                )
                + "\n"
            )
            x_line3 = (
                json.dumps(
                    {
                        "session_id": "cx-ns-1",
                        "timestamp": "2026-04-10T08:00:02Z",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "response_item",
                        "payload": {
                            "type": "function_call_output",
                            "call_id": "codex-call-0-1",
                            "exit_code": 1,
                            "output": "exit code: 1",
                        },
                    }
                )
                + "\n"
            )
            codex_path.write_text(x_line1 + x_line2 + x_line3, encoding="utf-8")

            x_out = CodexCollectorAdapter(trusted_public_repos=trusted_repos).collect(
                codex_path, device_id="dev-primary", now_utc_ms=fixed_now
            )
            self.assertEqual(len(x_out.tool_events), 2)
            x_by_prefix = {
                ev.tool_call_natural_id.split(":", 1)[0]: ev for ev in x_out.tool_events
            }
            self.assertIn("gen", x_by_prefix)
            self.assertIn("raw", x_by_prefix)
            self.assertEqual(x_by_prefix["gen"].tool_name, "read")
            self.assertEqual(x_by_prefix["gen"].is_error, 0)
            self.assertEqual(x_by_prefix["raw"].tool_name, "shell")
            self.assertEqual(x_by_prefix["raw"].is_error, 1)

    def test_cindy_and_copilot_sqlite_conflicting_scope_tool_rows_distinct_natural_ids(self) -> None:
        """Pass 8 P1 #2b: Cindy & Copilot SQLite tool rows sharing call_id='c1' under conflicting scopes keep distinct natural IDs."""
        fixed_now = 1_775_800_000_000
        trusted_repos = frozenset({"oss-pub"})
        with tempfile.TemporaryDirectory() as tmp:
            # 1) Cindy SQLite
            cindy_db = Path(tmp) / "cindy_xscope_tools.sqlite"
            conn = sqlite3.connect(cindy_db)
            try:
                conn.executescript(
                    """
                    CREATE TABLE sessions (
                        session_id TEXT,
                        repo_id TEXT,
                        privacy_tier TEXT,
                        started_at TEXT,
                        ended_at TEXT
                    );
                    CREATE TABLE tool_events (
                        call_id TEXT,
                        session_id TEXT,
                        tool_name TEXT,
                        arguments_json TEXT,
                        privacy_tier TEXT,
                        repo_id TEXT,
                        exit_code INTEGER,
                        occurred_at TEXT
                    );
                    """
                )
                conn.execute(
                    "INSERT INTO sessions VALUES ('s-xscope', 'oss-pub', 'public', '2026-04-10T08:00:00Z', '2026-04-10T08:01:00Z')"
                )
                conn.execute(
                    "INSERT INTO tool_events VALUES ('c1', 's-xscope', 'read', '{}', 'public', 'oss-pub', 0, '2026-04-10T08:00:10Z')"
                )
                conn.execute(
                    "INSERT INTO tool_events VALUES ('c1', 's-xscope', 'bash', '{}', 'work', 'corp-priv', 1, '2026-04-10T08:00:20Z')"
                )
                conn.commit()
            finally:
                conn.close()

            c_out = CindyCollectorAdapter(trusted_public_repos=trusted_repos).collect(
                cindy_db, device_id="dev-primary", now_utc_ms=fixed_now
            )
            self.assertEqual((c_out.sessions[0].privacy_tier, c_out.sessions[0].scope_id), ("work", "work_quarantine"))
            self.assertEqual(len(c_out.tool_events), 2)
            c_ids = [ev.tool_call_natural_id for ev in c_out.tool_events]
            self.assertEqual(len(set(c_ids)), 2)
            self.assertEqual(
                c_ids,
                [
                    "raw:6:sqlite:3:row:cindy_sqlite:tool_events:rowid:1",
                    "raw:6:sqlite:3:row:cindy_sqlite:tool_events:rowid:2",
                ],
            )

            # 2) Copilot SQLite
            cop_db = Path(tmp) / "copilot_xscope_tools.sqlite"
            cconn = sqlite3.connect(cop_db)
            try:
                cconn.executescript(
                    """
                    CREATE TABLE copilot_sessions (
                        session_id TEXT,
                        repo_id TEXT,
                        privacy_tier TEXT,
                        started_at TEXT,
                        ended_at TEXT
                    );
                    CREATE TABLE copilot_tool_events (
                        call_id TEXT,
                        session_id TEXT,
                        tool_name TEXT,
                        arguments_json TEXT,
                        privacy_tier TEXT,
                        repo_id TEXT,
                        exit_code INTEGER,
                        occurred_at TEXT
                    );
                    """
                )
                cconn.execute(
                    "INSERT INTO copilot_sessions VALUES ('cop-xscope', 'oss-pub', 'public', '2026-04-10T08:00:00Z', '2026-04-10T08:01:00Z')"
                )
                cconn.execute(
                    "INSERT INTO copilot_tool_events VALUES ('c1', 'cop-xscope', 'read', '{}', 'public', 'oss-pub', 0, '2026-04-10T08:00:10Z')"
                )
                cconn.execute(
                    "INSERT INTO copilot_tool_events VALUES ('c1', 'cop-xscope', 'bash', '{}', 'work', 'corp-priv', 1, '2026-04-10T08:00:20Z')"
                )
                cconn.commit()
            finally:
                cconn.close()

            cop_out = CopilotCLICollectorAdapter(trusted_public_repos=trusted_repos).collect(
                cop_db, device_id="dev-primary", now_utc_ms=fixed_now
            )
            self.assertEqual((cop_out.sessions[0].privacy_tier, cop_out.sessions[0].scope_id), ("work", "work_quarantine"))
            self.assertEqual(len(cop_out.tool_events), 2)
            cop_ids = [ev.tool_call_natural_id for ev in cop_out.tool_events]
            self.assertEqual(len(set(cop_ids)), 2)
            self.assertEqual(
                cop_ids,
                [
                    "raw:6:sqlite:3:row:copilot_sqlite:copilot_tool_events:rowid:1",
                    "raw:6:sqlite:3:row:copilot_sqlite:copilot_tool_events:rowid:2",
                ],
            )

    def test_sqlite_row_artifact_resolver_duplicate_session_id_and_hash_verification(self) -> None:
        """Pass 8 P1 #3: resolve_sqlite_row_artifact resolves exact duplicate session_id row by expected_sha256/rowid and raises ValueError on mismatch."""
        fixed_now = 1_775_800_000_000
        with tempfile.TemporaryDirectory() as tmp:
            # 1) Cindy SQLite with duplicate session_id rows
            cindy_db = Path(tmp) / "cindy_dup_sess.sqlite"
            conn = sqlite3.connect(cindy_db)
            try:
                conn.executescript(
                    """
                    CREATE TABLE sessions (
                        session_id TEXT,
                        model_id TEXT,
                        turn_count INTEGER,
                        started_at TEXT,
                        ended_at TEXT
                    );
                    """
                )
                conn.execute(
                    "INSERT INTO sessions VALUES ('dup-s1', 'model-v1', 1, '2026-04-10T08:00:00Z', '2026-04-10T08:01:00Z')"
                )
                conn.execute(
                    "INSERT INTO sessions VALUES ('dup-s1', 'model-v2', 5, '2026-04-10T08:00:00Z', '2026-04-10T08:05:00Z')"
                )
                conn.commit()
            finally:
                conn.close()

            c_out = CindyCollectorAdapter().collect(
                cindy_db, device_id="dev-primary", now_utc_ms=fixed_now
            )
            self.assertEqual(len(c_out.sessions), 2)
            first_sess, winning_sess = c_out.sessions[0], c_out.sessions[1]
            self.assertNotEqual(first_sess.excerpt_sha256, winning_sess.excerpt_sha256)

            # Without expected_sha256 -> ORDER BY rowid DESC returns winning (last) row
            default_bytes = resolve_sqlite_row_artifact(cindy_db, "sessions", "session_id", "dup-s1")
            self.assertEqual(sha256_bytes(default_bytes), winning_sess.excerpt_sha256)
            self.assertEqual(len(default_bytes), winning_sess.byte_offset_end)
            self.assertEqual(json.loads(default_bytes.decode("utf-8"))["v"]["_rowid"], {"t": "int", "v": 2})

            # With expected_sha256 -> resolves exact matching row (both row 1 and row 2)
            resolved_win = resolve_sqlite_row_artifact(
                cindy_db, "sessions", "session_id", "dup-s1", expected_sha256=winning_sess.excerpt_sha256
            )
            self.assertEqual(sha256_bytes(resolved_win), winning_sess.excerpt_sha256)

            resolved_first = resolve_sqlite_row_artifact(
                cindy_db, "sessions", "session_id", "dup-s1", expected_sha256=first_sess.excerpt_sha256
            )
            self.assertEqual(sha256_bytes(resolved_first), first_sess.excerpt_sha256)
            self.assertEqual(json.loads(resolved_first.decode("utf-8"))["v"]["_rowid"], {"t": "int", "v": 1})

            # Direct rowid lookup
            direct_row1 = resolve_sqlite_row_artifact(
                cindy_db, "sessions", "session_id", "dup-s1", rowid=1, expected_sha256=first_sess.excerpt_sha256
            )
            self.assertEqual(direct_row1, resolved_first)

            # Mismatched expected_sha256 raises ValueError (both with and without rowid)
            with self.assertRaises(ValueError):
                resolve_sqlite_row_artifact(
                    cindy_db, "sessions", "session_id", "dup-s1", expected_sha256="0" * 64
                )
            with self.assertRaises(ValueError):
                resolve_sqlite_row_artifact(
                    cindy_db, "sessions", "session_id", "dup-s1", rowid=1, expected_sha256=winning_sess.excerpt_sha256
                )

            # 2) Copilot SQLite with duplicate session_id rows
            cop_db = Path(tmp) / "copilot_dup_sess.sqlite"
            cconn = sqlite3.connect(cop_db)
            try:
                cconn.executescript(
                    """
                    CREATE TABLE copilot_sessions (
                        session_id TEXT,
                        model_id TEXT,
                        turn_count INTEGER,
                        started_at TEXT,
                        ended_at TEXT
                    );
                    """
                )
                cconn.execute(
                    "INSERT INTO copilot_sessions VALUES ('cop-dup-1', 'gpt-4', 1, '2026-04-10T08:00:00Z', '2026-04-10T08:01:00Z')"
                )
                cconn.execute(
                    "INSERT INTO copilot_sessions VALUES ('cop-dup-1', 'gpt-5', 7, '2026-04-10T08:00:00Z', '2026-04-10T08:07:00Z')"
                )
                cconn.commit()
            finally:
                cconn.close()

            cop_out = CopilotCLICollectorAdapter().collect(
                cop_db, device_id="dev-primary", now_utc_ms=fixed_now
            )
            self.assertEqual(len(cop_out.sessions), 2)
            cop_win = cop_out.sessions[1]
            cop_resolved = resolve_sqlite_row_artifact(
                cop_db,
                "copilot_sessions",
                "session_id",
                "cop-dup-1",
                expected_sha256=cop_win.excerpt_sha256,
            )
            self.assertEqual(sha256_bytes(cop_resolved), cop_win.excerpt_sha256)
            self.assertEqual(len(cop_resolved), cop_win.byte_offset_end)
            self.assertEqual(json.loads(cop_resolved.decode("utf-8"))["v"]["_rowid"], {"t": "int", "v": 2})
            with self.assertRaises(ValueError):
                resolve_sqlite_row_artifact(
                    cop_db,
                    "copilot_sessions",
                    "session_id",
                    "cop-dup-1",
                    expected_sha256="f" * 64,
                )

    def test_sqlite_deeply_nested_json_blob_no_recursion_error_quarantined(self) -> None:
        """Pass 8 P1 #4: Deeply nested 1200-level JSON BLOB never raises RecursionError and quarantines fail-closed."""
        fixed_now = 1_775_800_000_000
        trusted_repos = frozenset({"oss-pub"})
        deep_blob = b"[" * 1200 + b"]" * 1200
        with tempfile.TemporaryDirectory() as tmp:
            # 1) Cindy SQLite
            cindy_db = Path(tmp) / "cindy_deep_blob.sqlite"
            conn = sqlite3.connect(cindy_db)
            try:
                conn.executescript(
                    """
                    CREATE TABLE sessions (
                        session_id TEXT,
                        repo_id TEXT,
                        privacy_tier TEXT,
                        started_at TEXT,
                        ended_at TEXT
                    );
                    CREATE TABLE tool_events (
                        call_id TEXT,
                        session_id TEXT,
                        tool_name TEXT,
                        arguments_json BLOB,
                        exit_code INTEGER,
                        occurred_at TEXT
                    );
                    """
                )
                conn.execute(
                    "INSERT INTO sessions VALUES ('s-deep', 'oss-pub', 'public', '2026-04-10T08:00:00Z', '2026-04-10T08:01:00Z')"
                )
                conn.execute(
                    "INSERT INTO tool_events VALUES ('t-deep', 's-deep', 'bash', ?, 0, '2026-04-10T08:00:30Z')",
                    (deep_blob,),
                )
                conn.commit()
            finally:
                conn.close()

            c_out = CindyCollectorAdapter(trusted_public_repos=trusted_repos).collect(
                cindy_db, device_id="dev-primary", now_utc_ms=fixed_now
            )
            self.assertEqual(len(c_out.sessions), 1)
            self.assertEqual((c_out.sessions[0].privacy_tier, c_out.sessions[0].scope_id), ("work", "work_quarantine"))

            # 2) Copilot SQLite
            cop_db = Path(tmp) / "copilot_deep_blob.sqlite"
            cconn = sqlite3.connect(cop_db)
            try:
                cconn.executescript(
                    """
                    CREATE TABLE copilot_sessions (
                        session_id TEXT,
                        repo_id TEXT,
                        privacy_tier TEXT,
                        started_at TEXT,
                        ended_at TEXT
                    );
                    CREATE TABLE copilot_tool_events (
                        call_id TEXT,
                        session_id TEXT,
                        tool_name TEXT,
                        arguments_json BLOB,
                        exit_code INTEGER,
                        occurred_at TEXT
                    );
                    """
                )
                cconn.execute(
                    "INSERT INTO copilot_sessions VALUES ('cop-deep', 'oss-pub', 'public', '2026-04-10T08:00:00Z', '2026-04-10T08:01:00Z')"
                )
                cconn.execute(
                    "INSERT INTO copilot_tool_events VALUES ('ct-deep', 'cop-deep', 'bash', ?, 0, '2026-04-10T08:00:30Z')",
                    (deep_blob,),
                )
                cconn.commit()
            finally:
                cconn.close()

            cop_out = CopilotCLICollectorAdapter(trusted_public_repos=trusted_repos).collect(
                cop_db, device_id="dev-primary", now_utc_ms=fixed_now
            )
            self.assertEqual(len(cop_out.sessions), 1)
            self.assertEqual((cop_out.sessions[0].privacy_tier, cop_out.sessions[0].scope_id), ("work", "work_quarantine"))

    def test_sqlite_lossless_typed_encoding_blob_vs_text_mutation_detected(self) -> None:
        """Pass 9 P1 #1: Mutating BLOB X'6162' to TEXT \"b'ab'\" changes snapshot digest, artifact hash, and fails old_hash resolution."""
        # Direct unit checks on encode_sqlite_typed_value storage class separation
        self.assertEqual(encode_sqlite_typed_value(None), {"t": "null"})
        self.assertEqual(encode_sqlite_typed_value(True), {"t": "bool", "v": True})
        self.assertEqual(encode_sqlite_typed_value(1), {"t": "int", "v": 1})
        self.assertEqual(encode_sqlite_typed_value(1.5), {"t": "float", "v": "1.5"})
        self.assertEqual(encode_sqlite_typed_value("b'ab'"), {"t": "text", "v": "b'ab'"})
        self.assertEqual(encode_sqlite_typed_value(b"ab"), {"t": "blob", "hex": "6162"})
        self.assertNotEqual(
            canonical_sqlite_json_bytes({"col": b"ab"}),
            canonical_sqlite_json_bytes({"col": "b'ab'"}),
        )

        fixed_now = 1_775_800_000_000
        with tempfile.TemporaryDirectory() as tmp:
            # 1) Cindy SQLite: mutate tool_events.arguments_json at rowid=1 from BLOB X'6162' to TEXT "b'ab'"
            cindy_db = Path(tmp) / "cindy_blob_vs_text.sqlite"
            conn = sqlite3.connect(cindy_db)
            try:
                conn.executescript(
                    """
                    CREATE TABLE sessions (
                        session_id TEXT PRIMARY KEY,
                        topic_cluster BLOB,
                        started_at TEXT,
                        ended_at TEXT
                    );
                    CREATE TABLE tool_events (
                        call_id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL,
                        tool_name TEXT NOT NULL,
                        arguments_json BLOB,
                        occurred_at TEXT
                    );
                    """
                )
                conn.execute(
                    "INSERT INTO sessions VALUES ('s-bt', X'6162', '2026-04-10T08:00:00Z', '2026-04-10T08:01:00Z')"
                )
                conn.execute(
                    "INSERT INTO tool_events VALUES ('t-bt', 's-bt', 'bash', X'6162', '2026-04-10T08:00:30Z')"
                )
                conn.commit()
            finally:
                conn.close()

            c_adapter = CindyCollectorAdapter()
            c_out1 = c_adapter.collect(cindy_db, device_id="dev-primary", now_utc_ms=fixed_now)
            self.assertEqual(len(c_out1.tool_events), 1)
            old_snap = c_out1.watermark.consumed_prefix_sha256
            old_tool_hash = c_out1.tool_events[0].excerpt_sha256
            old_sess_hash = c_out1.sessions[0].excerpt_sha256

            # Mutate BLOB X'6162' -> TEXT "b'ab'" at the exact same rowid=1
            conn = sqlite3.connect(cindy_db)
            try:
                conn.execute("UPDATE sessions SET topic_cluster = ? WHERE rowid = 1", ("b'ab'",))
                conn.execute("UPDATE tool_events SET arguments_json = ? WHERE rowid = 1", ("b'ab'",))
                conn.commit()
            finally:
                conn.close()

            c_out2 = c_adapter.collect(
                cindy_db,
                device_id="dev-primary",
                prev_generation=c_out1.generation,
                prev_watermark=c_out1.watermark,
                now_utc_ms=fixed_now + 1000,
            )
            # (a) Snapshot digest changed -> Poll 2 re-emits updated rows
            self.assertNotEqual(c_out2.watermark.consumed_prefix_sha256, old_snap)
            self.assertEqual(len(c_out2.sessions), 1)
            self.assertEqual(len(c_out2.tool_events), 1)
            # (b) Artifact excerpt_sha256 changed
            new_sess_hash = c_out2.sessions[0].excerpt_sha256
            new_tool_hash = c_out2.tool_events[0].excerpt_sha256
            self.assertNotEqual(new_sess_hash, old_sess_hash)
            self.assertNotEqual(new_tool_hash, old_tool_hash)
            # (c) resolve_sqlite_row_artifact rejects old_hash and accepts new_hash
            with self.assertRaises(ValueError):
                resolve_sqlite_row_artifact(
                    cindy_db, "tool_events", "call_id", "t-bt", rowid=1, expected_sha256=old_tool_hash
                )
            resolved = resolve_sqlite_row_artifact(
                cindy_db, "tool_events", "call_id", "t-bt", rowid=1, expected_sha256=new_tool_hash
            )
            self.assertEqual(sha256_bytes(resolved), new_tool_hash)
            self.assertEqual(len(resolved), c_out2.tool_events[0].byte_offset_end)

            # 2) Copilot SQLite: same BLOB X'6162' -> TEXT "b'ab'" mutation at rowid=1
            cop_db = Path(tmp) / "copilot_blob_vs_text.sqlite"
            cconn = sqlite3.connect(cop_db)
            try:
                cconn.executescript(
                    """
                    CREATE TABLE copilot_sessions (
                        session_id TEXT PRIMARY KEY,
                        started_at TEXT,
                        ended_at TEXT
                    );
                    CREATE TABLE copilot_tool_events (
                        call_id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL,
                        tool_name TEXT NOT NULL,
                        arguments_json BLOB,
                        occurred_at TEXT
                    );
                    """
                )
                cconn.execute(
                    "INSERT INTO copilot_sessions VALUES ('cop-bt', '2026-04-10T08:00:00Z', '2026-04-10T08:01:00Z')"
                )
                cconn.execute(
                    "INSERT INTO copilot_tool_events VALUES ('ct-bt', 'cop-bt', 'bash', X'6162', '2026-04-10T08:00:30Z')"
                )
                cconn.commit()
            finally:
                cconn.close()

            cop_adapter = CopilotCLICollectorAdapter()
            cop_out1 = cop_adapter.collect(cop_db, device_id="dev-primary", now_utc_ms=fixed_now)
            cop_old_snap = cop_out1.watermark.consumed_prefix_sha256
            cop_old_hash = cop_out1.tool_events[0].excerpt_sha256

            cconn = sqlite3.connect(cop_db)
            try:
                cconn.execute("UPDATE copilot_tool_events SET arguments_json = ? WHERE rowid = 1", ("b'ab'",))
                cconn.commit()
            finally:
                cconn.close()

            cop_out2 = cop_adapter.collect(
                cop_db,
                device_id="dev-primary",
                prev_generation=cop_out1.generation,
                prev_watermark=cop_out1.watermark,
                now_utc_ms=fixed_now + 1000,
            )
            self.assertNotEqual(cop_out2.watermark.consumed_prefix_sha256, cop_old_snap)
            self.assertEqual(len(cop_out2.tool_events), 1)
            cop_new_hash = cop_out2.tool_events[0].excerpt_sha256
            self.assertNotEqual(cop_new_hash, cop_old_hash)
            with self.assertRaises(ValueError):
                resolve_sqlite_row_artifact(
                    cop_db, "copilot_tool_events", "call_id", "ct-bt", rowid=1, expected_sha256=cop_old_hash
                )
            cop_resolved = resolve_sqlite_row_artifact(
                cop_db, "copilot_tool_events", "call_id", "ct-bt", rowid=1, expected_sha256=cop_new_hash
            )
            self.assertEqual(sha256_bytes(cop_resolved), cop_new_hash)
            self.assertEqual(len(cop_resolved), cop_out2.tool_events[0].byte_offset_end)

    def test_claude_and_codex_scope_aware_pending_call_keys_same_id_before_results(self) -> None:
        """Pass 9 P1 #2: Two calls sharing call_id='c-dup' under different scopes before either result arrives pair cleanly."""
        fixed_now = 1_775_800_000_000
        trusted_repos = frozenset({"oss-pub"})
        with tempfile.TemporaryDirectory() as tmp:
            # 1) Claude Code: public call c-dup -> work call c-dup -> public result c-dup -> work result c-dup
            cl_path = Path(tmp) / "claude_scope_pending.jsonl"
            cl_lines = [
                json.dumps(
                    {
                        "sessionId": "cl-dup-sess",
                        "privacy_tier": "public",
                        "repo_id": "oss-pub",
                        "type": "assistant",
                        "timestamp": "2026-04-10T08:00:00Z",
                        "message": {
                            "role": "assistant",
                            "content": [
                                {"type": "tool_use", "id": "c-dup", "name": "bash", "input": {"command": "echo pub"}}
                            ],
                        },
                    }
                ),
                json.dumps(
                    {
                        "sessionId": "cl-dup-sess",
                        "privacy_tier": "work",
                        "scope_id": "work_team_a",
                        "type": "assistant",
                        "timestamp": "2026-04-10T08:00:02Z",
                        "message": {
                            "role": "assistant",
                            "content": [
                                {"type": "tool_use", "id": "c-dup", "name": "read", "input": {"path": "a.txt"}}
                            ],
                        },
                    }
                ),
                json.dumps(
                    {
                        "sessionId": "cl-dup-sess",
                        "privacy_tier": "public",
                        "repo_id": "oss-pub",
                        "type": "user",
                        "timestamp": "2026-04-10T08:00:05Z",
                        "message": {
                            "role": "user",
                            "content": [
                                {"type": "tool_result", "tool_use_id": "c-dup", "is_error": False, "content": "ok"}
                            ],
                        },
                    }
                ),
                json.dumps(
                    {
                        "sessionId": "cl-dup-sess",
                        "privacy_tier": "work",
                        "scope_id": "work_team_a",
                        "type": "user",
                        "timestamp": "2026-04-10T08:00:09Z",
                        "message": {
                            "role": "user",
                            "content": [
                                {"type": "tool_result", "tool_use_id": "c-dup", "is_error": True, "content": "fail"}
                            ],
                        },
                    }
                ),
            ]
            cl_path.write_bytes(("\n".join(cl_lines) + "\n").encode("utf-8"))

            cl_out = ClaudeCodeCollectorAdapter(trusted_public_repos=trusted_repos).collect(
                cl_path, device_id="dev-primary", now_utc_ms=fixed_now
            )
            self.assertEqual(len(cl_out.tool_events), 2)
            cl_by_name = {ev.tool_name: ev for ev in cl_out.tool_events}
            self.assertEqual(set(cl_by_name.keys()), {"bash", "read"})
            self.assertNotEqual(cl_by_name["bash"].tool_call_natural_id, cl_by_name["read"].tool_call_natural_id)
            # Public bash call (t=0s) paired with public result (t=5s, ok)
            self.assertEqual(cl_by_name["bash"].is_error, 0)
            self.assertEqual(cl_by_name["bash"].exit_code, 0)
            self.assertEqual(cl_by_name["bash"].duration_ms, 5000)
            # Work read call (t=2s) paired with work result (t=9s, error)
            self.assertEqual(cl_by_name["read"].is_error, 1)
            self.assertEqual(cl_by_name["read"].exit_code, 1)
            self.assertEqual(cl_by_name["read"].duration_ms, 7000)

            # 2) Codex: public call c-dup -> work call c-dup -> public output c-dup -> work output c-dup
            cx_path = Path(tmp) / "codex_scope_pending.jsonl"
            cx_lines = [
                json.dumps(
                    {
                        "session_id": "cx-dup-sess",
                        "privacy_tier": "public",
                        "repo_id": "oss-pub",
                        "type": "response_item",
                        "timestamp": "2026-04-10T08:00:00Z",
                        "payload": {
                            "type": "function_call",
                            "call_id": "c-dup",
                            "name": "bash",
                            "arguments": "{\"command\":\"echo pub\"}",
                        },
                    }
                ),
                json.dumps(
                    {
                        "session_id": "cx-dup-sess",
                        "privacy_tier": "work",
                        "scope_id": "work_team_a",
                        "type": "response_item",
                        "timestamp": "2026-04-10T08:00:02Z",
                        "payload": {
                            "type": "function_call",
                            "call_id": "c-dup",
                            "name": "read",
                            "arguments": "{\"path\":\"a.txt\"}",
                        },
                    }
                ),
                json.dumps(
                    {
                        "session_id": "cx-dup-sess",
                        "privacy_tier": "public",
                        "repo_id": "oss-pub",
                        "type": "response_item",
                        "timestamp": "2026-04-10T08:00:05Z",
                        "payload": {
                            "type": "function_call_output",
                            "call_id": "c-dup",
                            "exit_code": 0,
                            "output": "ok",
                        },
                    }
                ),
                json.dumps(
                    {
                        "session_id": "cx-dup-sess",
                        "privacy_tier": "work",
                        "scope_id": "work_team_a",
                        "type": "response_item",
                        "timestamp": "2026-04-10T08:00:09Z",
                        "payload": {
                            "type": "function_call_output",
                            "call_id": "c-dup",
                            "exit_code": 2,
                            "output": "fail",
                        },
                    }
                ),
            ]
            cx_path.write_bytes(("\n".join(cx_lines) + "\n").encode("utf-8"))

            cx_out = CodexCollectorAdapter(trusted_public_repos=trusted_repos).collect(
                cx_path, device_id="dev-primary", now_utc_ms=fixed_now
            )
            self.assertEqual(len(cx_out.tool_events), 2)
            cx_by_name = {ev.tool_name: ev for ev in cx_out.tool_events}
            self.assertEqual(set(cx_by_name.keys()), {"bash", "read"})
            self.assertNotEqual(cx_by_name["bash"].tool_call_natural_id, cx_by_name["read"].tool_call_natural_id)
            self.assertEqual(cx_by_name["bash"].is_error, 0)
            self.assertEqual(cx_by_name["bash"].exit_code, 0)
            self.assertEqual(cx_by_name["bash"].duration_ms, 5000)
            self.assertEqual(cx_by_name["read"].is_error, 1)
            self.assertEqual(cx_by_name["read"].exit_code, 2)
            self.assertEqual(cx_by_name["read"].duration_ms, 7000)

    def test_cindy_and_copilot_sqlite_stable_physical_rowid_across_quarantine_replay(self) -> None:
        """Pass 9 P1 #3: Poll 1 -> Poll 2 quarantine replay keeps identical tool_call_natural_id for row 1 and yields exact count==2 in RSIWarehouse."""
        from rsi_warehouse.warehouse import RSIWarehouse

        fixed_now = 1_775_800_000_000
        trusted_repos = frozenset({"oss-pub"})
        with tempfile.TemporaryDirectory() as tmp:
            # 1) Cindy SQLite: Poll 1 has 1 public tool row (rowid=1), Poll 2 appends conflicting work row (rowid=2)
            cindy_db = Path(tmp) / "cindy_replay_quar.sqlite"
            conn = sqlite3.connect(cindy_db)
            try:
                conn.executescript(
                    """
                    CREATE TABLE sessions (
                        session_id TEXT PRIMARY KEY,
                        repo_id TEXT,
                        privacy_tier TEXT,
                        started_at TEXT,
                        ended_at TEXT
                    );
                    CREATE TABLE tool_events (
                        call_id TEXT,
                        session_id TEXT NOT NULL,
                        tool_name TEXT NOT NULL,
                        arguments_json TEXT,
                        privacy_tier TEXT,
                        repo_id TEXT,
                        exit_code INTEGER,
                        occurred_at TEXT
                    );
                    """
                )
                conn.execute(
                    "INSERT INTO sessions VALUES ('s-replay', 'oss-pub', 'public', '2026-04-10T08:00:00Z', '2026-04-10T08:01:00Z')"
                )
                conn.execute(
                    "INSERT INTO tool_events VALUES ('c1', 's-replay', 'read', '{}', 'public', 'oss-pub', 0, '2026-04-10T08:00:10Z')"
                )
                conn.commit()
            finally:
                conn.close()

            c_adapter = CindyCollectorAdapter(trusted_public_repos=trusted_repos)
            c_out1 = c_adapter.collect(cindy_db, device_id="dev-primary", now_utc_ms=fixed_now)
            self.assertEqual((c_out1.sessions[0].privacy_tier, c_out1.sessions[0].scope_id), ("public", "global_public"))
            self.assertEqual(len(c_out1.tool_events), 1)
            row1_id_poll1 = c_out1.tool_events[0].tool_call_natural_id
            self.assertEqual(row1_id_poll1, "raw:6:sqlite:3:row:cindy_sqlite:tool_events:rowid:1")

            wh_cindy = RSIWarehouse(Path(tmp) / "wh_cindy.sqlite")
            try:
                wh_cindy.ingest(c_out1)

                # Append conflicting work tool row at rowid=2 with same raw call_id='c1' -> triggers quarantine
                conn = sqlite3.connect(cindy_db)
                try:
                    conn.execute(
                        "INSERT INTO tool_events VALUES ('c1', 's-replay', 'bash', '{}', 'work', 'corp-priv', 1, '2026-04-10T08:00:20Z')"
                    )
                    conn.commit()
                finally:
                    conn.close()

                c_out2 = c_adapter.collect(
                    cindy_db,
                    device_id="dev-primary",
                    prev_generation=c_out1.generation,
                    prev_watermark=c_out1.watermark,
                    now_utc_ms=fixed_now + 1000,
                )
                self.assertEqual((c_out2.sessions[0].privacy_tier, c_out2.sessions[0].scope_id), ("work", "work_quarantine"))
                self.assertEqual(len(c_out2.tool_events), 2)
                # Row 1 keeps EXACT SAME tool_call_natural_id across quarantine replay!
                self.assertEqual(c_out2.tool_events[0].tool_call_natural_id, row1_id_poll1)
                self.assertEqual(
                    c_out2.tool_events[1].tool_call_natural_id,
                    "raw:6:sqlite:3:row:cindy_sqlite:tool_events:rowid:2",
                )

                wh_cindy.ingest(c_out2)
                c_count = wh_cindy.store._conn.execute("SELECT COUNT(*) FROM fact_tool_event").fetchone()[0]
                self.assertEqual(c_count, 2)
            finally:
                wh_cindy.close()

            # 2) Copilot SQLite: Poll 1 has 1 public tool row (rowid=1), Poll 2 appends conflicting work row (rowid=2)
            cop_db = Path(tmp) / "copilot_replay_quar.sqlite"
            cconn = sqlite3.connect(cop_db)
            try:
                cconn.executescript(
                    """
                    CREATE TABLE copilot_sessions (
                        session_id TEXT PRIMARY KEY,
                        repo_id TEXT,
                        privacy_tier TEXT,
                        started_at TEXT,
                        ended_at TEXT
                    );
                    CREATE TABLE copilot_tool_events (
                        call_id TEXT,
                        session_id TEXT NOT NULL,
                        tool_name TEXT NOT NULL,
                        arguments_json TEXT,
                        privacy_tier TEXT,
                        repo_id TEXT,
                        exit_code INTEGER,
                        occurred_at TEXT
                    );
                    """
                )
                cconn.execute(
                    "INSERT INTO copilot_sessions VALUES ('cop-replay', 'oss-pub', 'public', '2026-04-10T08:00:00Z', '2026-04-10T08:01:00Z')"
                )
                cconn.execute(
                    "INSERT INTO copilot_tool_events VALUES ('c1', 'cop-replay', 'read', '{}', 'public', 'oss-pub', 0, '2026-04-10T08:00:10Z')"
                )
                cconn.commit()
            finally:
                cconn.close()

            cop_adapter = CopilotCLICollectorAdapter(trusted_public_repos=trusted_repos)
            cop_out1 = cop_adapter.collect(cop_db, device_id="dev-primary", now_utc_ms=fixed_now)
            self.assertEqual((cop_out1.sessions[0].privacy_tier, cop_out1.sessions[0].scope_id), ("public", "global_public"))
            self.assertEqual(len(cop_out1.tool_events), 1)
            cop_row1_id_poll1 = cop_out1.tool_events[0].tool_call_natural_id
            self.assertEqual(cop_row1_id_poll1, "raw:6:sqlite:3:row:copilot_sqlite:copilot_tool_events:rowid:1")

            wh_cop = RSIWarehouse(Path(tmp) / "wh_cop.sqlite")
            try:
                wh_cop.ingest(cop_out1)

                cconn = sqlite3.connect(cop_db)
                try:
                    cconn.execute(
                        "INSERT INTO copilot_tool_events VALUES ('c1', 'cop-replay', 'bash', '{}', 'work', 'corp-priv', 1, '2026-04-10T08:00:20Z')"
                    )
                    cconn.commit()
                finally:
                    cconn.close()

                cop_out2 = cop_adapter.collect(
                    cop_db,
                    device_id="dev-primary",
                    prev_generation=cop_out1.generation,
                    prev_watermark=cop_out1.watermark,
                    now_utc_ms=fixed_now + 1000,
                )
                self.assertEqual((cop_out2.sessions[0].privacy_tier, cop_out2.sessions[0].scope_id), ("work", "work_quarantine"))
                self.assertEqual(len(cop_out2.tool_events), 2)
                self.assertEqual(cop_out2.tool_events[0].tool_call_natural_id, cop_row1_id_poll1)
                self.assertEqual(
                    cop_out2.tool_events[1].tool_call_natural_id,
                    "raw:6:sqlite:3:row:copilot_sqlite:copilot_tool_events:rowid:2",
                )

                wh_cop.ingest(cop_out2)
                cop_count = wh_cop.store._conn.execute("SELECT COUNT(*) FROM fact_tool_event").fetchone()[0]
                self.assertEqual(cop_count, 2)
            finally:
                wh_cop.close()

    def test_sqlite_tool_row_key_stable_when_null_call_id_filled_across_quarantine_replay(self) -> None:
        """Pass 10 P1: SQLite tool row key depends only on physical table+rowid; filling call_id from NULL -> 'call-filled' on Poll 2 keeps identical key and exact COUNT(*) == 2."""
        from rsi_warehouse.warehouse import RSIWarehouse

        fixed_now = 1_775_800_000_000
        trusted_repos = {"oss-pub"}
        with tempfile.TemporaryDirectory() as tmp:
            # 1) Cindy SQLite: Poll 1 has rowid=1 with call_id=NULL;
            # Poll 2 updates rowid=1 call_id='call-filled' and inserts conflicting work rowid=2 (quarantine replay).
            cindy_db = Path(tmp) / "cindy_null_to_filled.sqlite"
            conn = sqlite3.connect(cindy_db)
            try:
                conn.executescript(
                    """
                    CREATE TABLE sessions (
                        session_id TEXT PRIMARY KEY,
                        repo_id TEXT,
                        privacy_tier TEXT,
                        started_at TEXT,
                        ended_at TEXT
                    );
                    CREATE TABLE tool_events (
                        call_id TEXT,
                        session_id TEXT NOT NULL,
                        tool_name TEXT NOT NULL,
                        arguments_json TEXT,
                        privacy_tier TEXT,
                        repo_id TEXT,
                        exit_code INTEGER,
                        occurred_at TEXT
                    );
                    """
                )
                conn.execute(
                    "INSERT INTO sessions VALUES ('s-p10', 'oss-pub', 'public', '2026-04-10T08:00:00Z', '2026-04-10T08:01:00Z')"
                )
                conn.execute(
                    "INSERT INTO tool_events VALUES (NULL, 's-p10', 'read', '{}', 'public', 'oss-pub', 0, '2026-04-10T08:00:10Z')"
                )
                conn.commit()
            finally:
                conn.close()

            c_adapter = CindyCollectorAdapter(trusted_public_repos=trusted_repos)
            c_out1 = c_adapter.collect(cindy_db, device_id="dev-primary", now_utc_ms=fixed_now)
            self.assertEqual((c_out1.sessions[0].privacy_tier, c_out1.sessions[0].scope_id), ("public", "global_public"))
            self.assertEqual(len(c_out1.tool_events), 1)
            c_row1_id_poll1 = c_out1.tool_events[0].tool_call_natural_id
            self.assertEqual(c_row1_id_poll1, "raw:6:sqlite:3:row:cindy_sqlite:tool_events:rowid:1")

            wh_cindy = RSIWarehouse(Path(tmp) / "wh_cindy_p10.sqlite")
            try:
                wh_cindy.ingest(c_out1)

                conn = sqlite3.connect(cindy_db)
                try:
                    conn.execute("UPDATE tool_events SET call_id = 'call-filled' WHERE rowid = 1")
                    conn.execute(
                        "INSERT INTO tool_events VALUES ('call-filled', 's-p10', 'bash', '{}', 'work', 'corp-priv', 1, '2026-04-10T08:00:20Z')"
                    )
                    conn.commit()
                finally:
                    conn.close()

                c_out2 = c_adapter.collect(
                    cindy_db,
                    device_id="dev-primary",
                    prev_generation=c_out1.generation,
                    prev_watermark=c_out1.watermark,
                    now_utc_ms=fixed_now + 1000,
                )
                self.assertEqual((c_out2.sessions[0].privacy_tier, c_out2.sessions[0].scope_id), ("work", "work_quarantine"))
                self.assertEqual(len(c_out2.tool_events), 2)
                self.assertEqual(c_out2.tool_events[0].tool_call_natural_id, c_row1_id_poll1)
                self.assertEqual(
                    c_out2.tool_events[1].tool_call_natural_id,
                    "raw:6:sqlite:3:row:cindy_sqlite:tool_events:rowid:2",
                )
                # Source call_id change is still reflected in excerpt_sha256 (canonical row artifact JSON).
                self.assertNotEqual(c_out2.tool_events[0].excerpt_sha256, c_out1.tool_events[0].excerpt_sha256)

                wh_cindy.ingest(c_out2)
                c_count = wh_cindy.store._conn.execute("SELECT COUNT(*) FROM fact_tool_event").fetchone()[0]
                self.assertEqual(c_count, 2)
            finally:
                wh_cindy.close()

            # 2) Copilot SQLite: Poll 1 has rowid=1 with call_id=NULL;
            # Poll 2 updates rowid=1 call_id='call-filled' and inserts conflicting work rowid=2 (quarantine replay).
            cop_db = Path(tmp) / "copilot_null_to_filled.sqlite"
            cconn = sqlite3.connect(cop_db)
            try:
                cconn.executescript(
                    """
                    CREATE TABLE copilot_sessions (
                        session_id TEXT PRIMARY KEY,
                        repo_id TEXT,
                        privacy_tier TEXT,
                        started_at TEXT,
                        ended_at TEXT
                    );
                    CREATE TABLE copilot_tool_events (
                        call_id TEXT,
                        session_id TEXT NOT NULL,
                        tool_name TEXT NOT NULL,
                        arguments_json TEXT,
                        privacy_tier TEXT,
                        repo_id TEXT,
                        exit_code INTEGER,
                        occurred_at TEXT
                    );
                    """
                )
                cconn.execute(
                    "INSERT INTO copilot_sessions VALUES ('cop-p10', 'oss-pub', 'public', '2026-04-10T08:00:00Z', '2026-04-10T08:01:00Z')"
                )
                cconn.execute(
                    "INSERT INTO copilot_tool_events VALUES (NULL, 'cop-p10', 'read', '{}', 'public', 'oss-pub', 0, '2026-04-10T08:00:10Z')"
                )
                cconn.commit()
            finally:
                cconn.close()

            cop_adapter = CopilotCLICollectorAdapter(trusted_public_repos=trusted_repos)
            cop_out1 = cop_adapter.collect(cop_db, device_id="dev-primary", now_utc_ms=fixed_now)
            self.assertEqual((cop_out1.sessions[0].privacy_tier, cop_out1.sessions[0].scope_id), ("public", "global_public"))
            self.assertEqual(len(cop_out1.tool_events), 1)
            cop_row1_id_poll1 = cop_out1.tool_events[0].tool_call_natural_id
            self.assertEqual(cop_row1_id_poll1, "raw:6:sqlite:3:row:copilot_sqlite:copilot_tool_events:rowid:1")

            wh_cop = RSIWarehouse(Path(tmp) / "wh_cop_p10.sqlite")
            try:
                wh_cop.ingest(cop_out1)

                cconn = sqlite3.connect(cop_db)
                try:
                    cconn.execute("UPDATE copilot_tool_events SET call_id = 'call-filled' WHERE rowid = 1")
                    cconn.execute(
                        "INSERT INTO copilot_tool_events VALUES ('call-filled', 'cop-p10', 'bash', '{}', 'work', 'corp-priv', 1, '2026-04-10T08:00:20Z')"
                    )
                    cconn.commit()
                finally:
                    cconn.close()

                cop_out2 = cop_adapter.collect(
                    cop_db,
                    device_id="dev-primary",
                    prev_generation=cop_out1.generation,
                    prev_watermark=cop_out1.watermark,
                    now_utc_ms=fixed_now + 1000,
                )
                self.assertEqual((cop_out2.sessions[0].privacy_tier, cop_out2.sessions[0].scope_id), ("work", "work_quarantine"))
                self.assertEqual(len(cop_out2.tool_events), 2)
                self.assertEqual(cop_out2.tool_events[0].tool_call_natural_id, cop_row1_id_poll1)
                self.assertEqual(
                    cop_out2.tool_events[1].tool_call_natural_id,
                    "raw:6:sqlite:3:row:copilot_sqlite:copilot_tool_events:rowid:2",
                )
                self.assertNotEqual(cop_out2.tool_events[0].excerpt_sha256, cop_out1.tool_events[0].excerpt_sha256)

                wh_cop.ingest(cop_out2)
                cop_count = wh_cop.store._conn.execute("SELECT COUNT(*) FROM fact_tool_event").fetchone()[0]
                self.assertEqual(cop_count, 2)
            finally:
                wh_cop.close()

    def test_copilot_sqlite_fallback_to_preferred_tool_table_replay(self) -> None:
        """Pass 11 P1: Copilot SQLite tool row key and snapshot hash use resolved child_table so switching tool_events -> copilot_tool_events never collides or skips."""
        from rsi_warehouse.warehouse import RSIWarehouse

        fixed_now = 1_775_800_000_000
        trusted_repos = {"oss-pub"}
        with tempfile.TemporaryDirectory() as tmp:
            cop_db = Path(tmp) / "copilot_table_switch.sqlite"
            conn = sqlite3.connect(cop_db)
            try:
                conn.executescript(
                    """
                    CREATE TABLE copilot_sessions (
                        session_id TEXT PRIMARY KEY,
                        repo_id TEXT,
                        privacy_tier TEXT,
                        started_at TEXT,
                        ended_at TEXT
                    );
                    CREATE TABLE tool_events (
                        call_id TEXT,
                        session_id TEXT NOT NULL,
                        tool_name TEXT NOT NULL,
                        arguments_json TEXT,
                        exit_code INTEGER,
                        occurred_at TEXT
                    );
                    """
                )
                conn.execute(
                    "INSERT INTO copilot_sessions VALUES ('cop-p11', 'oss-pub', 'public', '2026-04-10T08:00:00Z', '2026-04-10T08:01:00Z')"
                )
                conn.execute(
                    """INSERT INTO tool_events VALUES (
                        'call-1',
                        'cop-p11',
                        'read',
                        '{"path": ".agents/skills/code-review/SKILL.md"}',
                        0,
                        '2026-04-10T08:00:10Z'
                    )"""
                )
                conn.commit()
            finally:
                conn.close()

            adapter = CopilotCLICollectorAdapter(trusted_public_repos=trusted_repos)
            out1 = adapter.collect(cop_db, device_id="dev-primary", now_utc_ms=fixed_now)
            self.assertEqual(len(out1.tool_events), 1)
            poll1_call_id = out1.tool_events[0].tool_call_natural_id
            self.assertEqual(
                poll1_call_id,
                "raw:6:sqlite:3:row:copilot_sqlite:tool_events:rowid:1",
            )
            self.assertEqual(out1.tool_events[0].tool_name, "read")
            self.assertEqual(len(out1.skill_exposures), 1)
            poll1_exp_id = out1.skill_exposures[0].exposure_natural_id
            self.assertEqual(out1.skill_exposures[0].skill_slug, "code-review")
            self.assertIn("copilot_sqlite:tool_events:rowid:1:", poll1_exp_id)
            self.assertIsNotNone(out1.watermark.consumed_prefix_sha256)

            wh = RSIWarehouse(Path(tmp) / "wh_cop_p11.sqlite")
            try:
                wh.ingest(out1)

                # Poll 2: add preferred table copilot_tool_events with rowid 1 (tool_name='edit') for same session and same skill
                conn = sqlite3.connect(cop_db)
                try:
                    conn.executescript(
                        """
                        CREATE TABLE copilot_tool_events (
                            call_id TEXT,
                            session_id TEXT NOT NULL,
                            tool_name TEXT NOT NULL,
                            arguments_json TEXT,
                            exit_code INTEGER,
                            occurred_at TEXT
                        );
                        """
                    )
                    conn.execute(
                        """INSERT INTO copilot_tool_events VALUES (
                            'call-1',
                            'cop-p11',
                            'edit',
                            '{"path": ".agents/skills/code-review/SKILL.md"}',
                            0,
                            '2026-04-10T08:00:20Z'
                        )"""
                    )
                    conn.commit()
                finally:
                    conn.close()

                out2 = adapter.collect(
                    cop_db,
                    device_id="dev-primary",
                    prev_generation=out1.generation,
                    prev_watermark=out1.watermark,
                    now_utc_ms=fixed_now + 1000,
                )
                self.assertNotEqual(
                    out2.watermark.consumed_prefix_sha256,
                    out1.watermark.consumed_prefix_sha256,
                )
                self.assertEqual(len(out2.tool_events), 1)
                poll2_call_id = out2.tool_events[0].tool_call_natural_id
                self.assertEqual(
                    poll2_call_id,
                    "raw:6:sqlite:3:row:copilot_sqlite:copilot_tool_events:rowid:1",
                )
                self.assertNotEqual(poll2_call_id, poll1_call_id)
                self.assertEqual(out2.tool_events[0].tool_name, "edit")
                self.assertEqual(len(out2.skill_exposures), 1)
                poll2_exp_id = out2.skill_exposures[0].exposure_natural_id
                self.assertEqual(out2.skill_exposures[0].skill_slug, "code-review")
                self.assertIn("copilot_sqlite:copilot_tool_events:rowid:1:", poll2_exp_id)
                self.assertNotEqual(poll2_exp_id, poll1_exp_id)

                wh.ingest(out2)
                rows = [
                    (r["tool_call_natural_id"], r["tool_name"])
                    for r in wh.store._conn.execute(
                        "SELECT tool_call_natural_id, tool_name FROM fact_tool_event ORDER BY tool_name ASC"
                    ).fetchall()
                ]
                self.assertEqual(len(rows), 2)
                self.assertEqual(
                    rows,
                    [
                        ("raw:6:sqlite:3:row:copilot_sqlite:copilot_tool_events:rowid:1", "edit"),
                        ("raw:6:sqlite:3:row:copilot_sqlite:tool_events:rowid:1", "read"),
                    ],
                )
                exp_rows = [
                    (r["exposure_natural_id"], r["skill_slug"])
                    for r in wh.store._conn.execute(
                        "SELECT exposure_natural_id, skill_slug FROM fact_skill_exposure ORDER BY exposure_natural_id ASC"
                    ).fetchall()
                ]
                self.assertEqual(len(exp_rows), 2)
                self.assertEqual({r[1] for r in exp_rows}, {"code-review"})
                self.assertEqual({r[0] for r in exp_rows}, {poll1_exp_id, poll2_exp_id})
            finally:
                wh.close()

            # Verify identical row contents across fallback -> preferred table still change snapshot hash
            ident_db = Path(tmp) / "copilot_table_switch_identical.sqlite"
            iconn = sqlite3.connect(ident_db)
            try:
                iconn.executescript(
                    """
                    CREATE TABLE copilot_sessions (
                        session_id TEXT PRIMARY KEY,
                        repo_id TEXT,
                        privacy_tier TEXT,
                        started_at TEXT,
                        ended_at TEXT
                    );
                    CREATE TABLE tool_events (
                        call_id TEXT,
                        session_id TEXT NOT NULL,
                        tool_name TEXT NOT NULL,
                        arguments_json TEXT,
                        exit_code INTEGER,
                        occurred_at TEXT
                    );
                    """
                )
                iconn.execute(
                    "INSERT INTO copilot_sessions VALUES ('cop-ident', 'oss-pub', 'public', '2026-04-10T08:00:00Z', '2026-04-10T08:01:00Z')"
                )
                iconn.execute(
                    "INSERT INTO tool_events VALUES ('call-1', 'cop-ident', 'read', '{}', 0, '2026-04-10T08:00:10Z')"
                )
                iconn.commit()
            finally:
                iconn.close()

            ident_out1 = adapter.collect(ident_db, device_id="dev-primary", now_utc_ms=fixed_now)
            iconn = sqlite3.connect(ident_db)
            try:
                iconn.executescript(
                    """
                    CREATE TABLE copilot_tool_events AS SELECT * FROM tool_events;
                    """
                )
                iconn.commit()
            finally:
                iconn.close()

            ident_out2 = adapter.collect(
                ident_db,
                device_id="dev-primary",
                prev_generation=ident_out1.generation,
                prev_watermark=ident_out1.watermark,
                now_utc_ms=fixed_now + 1000,
            )
            self.assertNotEqual(
                ident_out2.watermark.consumed_prefix_sha256,
                ident_out1.watermark.consumed_prefix_sha256,
            )
            self.assertEqual(len(ident_out2.tool_events), 1)
            self.assertEqual(
                ident_out2.tool_events[0].tool_call_natural_id,
                "raw:6:sqlite:3:row:copilot_sqlite:copilot_tool_events:rowid:1",
            )

    def test_interleaved_same_scope_sessions_split_byte_spans_at_session_boundary(self) -> None:
        """Pass 12 P1: Interleaved same-scope public A -> public B -> public A splits byte spans at session boundaries."""
        from rsi_warehouse.collectors.base import resolve_scope_pure_span, span_is_scope_pure

        fixed_now = 1_775_800_000_000
        trusted_repos = frozenset({"oss-pub"})

        # Backwards-compatibility check: 3-tuple line_scopes still works when target_session_id is omitted.
        compat_bytes = b"aaaa\nbbbb\ncccc\n"
        compat_scopes = [
            (0, 5, ("public", "global_public")),
            (5, 10, ("public", "global_public")),
            (10, 15, ("public", "global_public")),
        ]
        self.assertTrue(span_is_scope_pure(0, 15, ("public", "global_public"), compat_scopes))
        self.assertEqual(
            resolve_scope_pure_span(
                session_spans=[(0, 5), (10, 15)],
                target_scope=("public", "global_public"),
                line_scopes=compat_scopes,
                file_bytes=compat_bytes,
            ),
            (0, 15, sha256_bytes(compat_bytes)),
        )

        with tempfile.TemporaryDirectory() as tmp:
            # 1) public A (line 1) -> public B (line 2) -> public A (line 3) across all 5 JSONL adapters
            interleaved_path = Path(tmp) / "interleaved_same_scope.jsonl"
            line1 = (
                json.dumps(
                    {
                        "session_id": "sess-pub-A",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "message",
                        "role": "user",
                        "timestamp": "2026-04-10T08:00:00Z",
                        "content": "session-a-part-1",
                    }
                )
                + "\n"
            ).encode("utf-8")
            line2 = (
                json.dumps(
                    {
                        "session_id": "sess-pub-B",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "message",
                        "role": "user",
                        "timestamp": "2026-04-10T08:00:01Z",
                        "content": "SESSION_B_PAYLOAD_DO_NOT_ENCLOSE",
                    }
                )
                + "\n"
            ).encode("utf-8")
            line3 = (
                json.dumps(
                    {
                        "session_id": "sess-pub-A",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "message",
                        "role": "assistant",
                        "timestamp": "2026-04-10T08:00:02Z",
                        "content": "session-a-part-2-longer-run-content",
                    }
                )
                + "\n"
            ).encode("utf-8")
            raw = line1 + line2 + line3
            interleaved_path.write_bytes(raw)
            b_start = len(line1)
            b_end = len(line1) + len(line2)

            adapters = (
                PiCollectorAdapter(trusted_public_repos=trusted_repos),
                ClaudeCodeCollectorAdapter(trusted_public_repos=trusted_repos),
                CodexCollectorAdapter(trusted_public_repos=trusted_repos),
                CopilotCLICollectorAdapter(trusted_public_repos=trusted_repos),
                CindyCollectorAdapter(trusted_public_repos=trusted_repos),
            )
            for adapter in adapters:
                out = adapter.collect(interleaved_path, device_id="dev-primary", now_utc_ms=fixed_now)
                by_id = {s.external_session_id: s for s in out.sessions}
                pub_a = by_id["sess-pub-A"]
                pub_b = by_id["sess-pub-B"]
                self.assertEqual(pub_a.privacy_tier, "public")
                self.assertEqual(pub_b.privacy_tier, "public")
                # ZERO bytes of public B fall inside public A's [byte_offset_start, byte_offset_end)
                overlaps_b = pub_a.byte_offset_start < b_end and pub_a.byte_offset_end > b_start
                self.assertFalse(
                    overlaps_b,
                    msg=f"{adapter.source_kind} session A span [{pub_a.byte_offset_start}:{pub_a.byte_offset_end}) enclosed session B bytes [{b_start}:{b_end})",
                )
                self.assertNotIn(
                    b"SESSION_B_PAYLOAD_DO_NOT_ENCLOSE",
                    raw[pub_a.byte_offset_start:pub_a.byte_offset_end],
                )
                # Longest pure single-session run for A is line 3
                self.assertEqual(pub_a.byte_offset_start, b_end)
                self.assertEqual(pub_a.byte_offset_end, len(raw))
                # Pass 13 P1: A was split by B -> span_truncated == 1; B was contiguous -> span_truncated == 0
                self.assertEqual(
                    pub_a.span_truncated,
                    1,
                    msg=f"{adapter.source_kind} interleaved session A must have span_truncated == 1",
                )
                self.assertEqual(
                    pub_b.span_truncated,
                    0,
                    msg=f"{adapter.source_kind} contiguous session B must have span_truncated == 0",
                )
                # Byte-exact SHA-256 holds 100%
                for s in out.sessions:
                    self.assertEqual(
                        s.excerpt_sha256,
                        sha256_bytes(raw[s.byte_offset_start:s.byte_offset_end]),
                    )

            # End-to-end RSIWarehouse + export_evidence_draft verification for span_truncated
            from rsi_warehouse.models import SessionKey
            from rsi_warehouse.warehouse import RSIWarehouse

            wh_path = Path(tmp) / "wh_interleaved_truncated.sqlite"
            wh = RSIWarehouse(wh_path)
            try:
                pi_out = PiCollectorAdapter(trusted_public_repos=trusted_repos).collect(
                    interleaved_path, device_id="dev-primary", now_utc_ms=fixed_now
                )
                wh.ingest(pi_out)
                draft_a = wh.export_evidence_draft(
                    session_ref=SessionKey("dev-primary", "pi", "sess-pub-A"),
                    eval_kind="candidate_admission",
                    user_intent="Verify interleaved session truncation",
                )
                draft_b = wh.export_evidence_draft(
                    session_ref=SessionKey("dev-primary", "pi", "sess-pub-B"),
                    eval_kind="candidate_admission",
                    user_intent="Verify contiguous session non-truncation",
                )
                self.assertIn("truncated_interleaved_session_span", draft_a.missing_artifacts)
                self.assertNotIn("truncated_interleaved_session_span", draft_b.missing_artifacts)
            finally:
                wh.close()

            # 2) Claude Code: public A tool_use -> intervening public B -> public A tool_result
            claude_path = Path(tmp) / "claude_same_scope_interleaved_tool.jsonl"
            c_line1 = (
                json.dumps(
                    {
                        "sessionId": "claude-A",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "assistant",
                        "timestamp": "2026-04-10T08:00:00Z",
                        "message": {
                            "role": "assistant",
                            "content": [
                                {"type": "tool_use", "id": "tu-1", "name": "bash", "input": {"command": "echo hi"}}
                            ],
                        },
                    }
                )
                + "\n"
            ).encode("utf-8")
            c_line2 = (
                json.dumps(
                    {
                        "sessionId": "claude-B",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "user",
                        "timestamp": "2026-04-10T08:00:01Z",
                        "message": {"role": "user", "content": "SESSION_B_PAYLOAD_DO_NOT_ENCLOSE"},
                    }
                )
                + "\n"
            ).encode("utf-8")
            c_line3 = (
                json.dumps(
                    {
                        "sessionId": "claude-A",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "user",
                        "timestamp": "2026-04-10T08:00:02Z",
                        "message": {
                            "role": "user",
                            "content": [
                                {"type": "tool_result", "tool_use_id": "tu-1", "is_error": False, "content": "ok"}
                            ],
                        },
                    }
                )
                + "\n"
            ).encode("utf-8")
            c_raw = c_line1 + c_line2 + c_line3
            claude_path.write_bytes(c_raw)
            cb_start = len(c_line1)
            cb_end = len(c_line1) + len(c_line2)

            c_out = ClaudeCodeCollectorAdapter(trusted_public_repos=trusted_repos).collect(
                claude_path, device_id="dev-primary", now_utc_ms=fixed_now
            )
            self.assertEqual(len(c_out.tool_events), 1)
            c_tool = c_out.tool_events[0]
            self.assertEqual(c_tool.external_session_id, "claude-A")
            self.assertFalse(c_tool.byte_offset_start < cb_end and c_tool.byte_offset_end > cb_start)
            self.assertNotIn(
                b"SESSION_B_PAYLOAD_DO_NOT_ENCLOSE",
                c_raw[c_tool.byte_offset_start:c_tool.byte_offset_end],
            )
            self.assertEqual(
                c_tool.excerpt_sha256,
                sha256_bytes(c_raw[c_tool.byte_offset_start:c_tool.byte_offset_end]),
            )

            # 3) Codex: public A function_call -> intervening public B -> public A function_call_output
            codex_path = Path(tmp) / "codex_same_scope_interleaved_tool.jsonl"
            x_line1 = (
                json.dumps(
                    {
                        "session_id": "codex-A",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "response_item",
                        "timestamp": "2026-04-10T08:00:00Z",
                        "payload": {
                            "type": "function_call",
                            "call_id": "cx-1",
                            "name": "exec_command",
                            "arguments": "{\"cmd\": \"echo hi\"}",
                        },
                    }
                )
                + "\n"
            ).encode("utf-8")
            x_line2 = (
                json.dumps(
                    {
                        "session_id": "codex-B",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "response_item",
                        "timestamp": "2026-04-10T08:00:01Z",
                        "payload": {"type": "user_message", "text": "SESSION_B_PAYLOAD_DO_NOT_ENCLOSE"},
                    }
                )
                + "\n"
            ).encode("utf-8")
            x_line3 = (
                json.dumps(
                    {
                        "session_id": "codex-A",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "type": "response_item",
                        "timestamp": "2026-04-10T08:00:02Z",
                        "payload": {
                            "type": "function_call_output",
                            "call_id": "cx-1",
                            "exit_code": 0,
                            "output": "ok",
                        },
                    }
                )
                + "\n"
            ).encode("utf-8")
            x_raw = x_line1 + x_line2 + x_line3
            codex_path.write_bytes(x_raw)
            xb_start = len(x_line1)
            xb_end = len(x_line1) + len(x_line2)

            x_out = CodexCollectorAdapter(trusted_public_repos=trusted_repos).collect(
                codex_path, device_id="dev-primary", now_utc_ms=fixed_now
            )
            self.assertEqual(len(x_out.tool_events), 1)
            x_tool = x_out.tool_events[0]
            self.assertEqual(x_tool.external_session_id, "codex-A")
            self.assertFalse(x_tool.byte_offset_start < xb_end and x_tool.byte_offset_end > xb_start)
            self.assertNotIn(
                b"SESSION_B_PAYLOAD_DO_NOT_ENCLOSE",
                x_raw[x_tool.byte_offset_start:x_tool.byte_offset_end],
            )
            self.assertEqual(
                x_tool.excerpt_sha256,
                sha256_bytes(x_raw[x_tool.byte_offset_start:x_tool.byte_offset_end]),
            )

    def test_codex_claude_all_privacy_declarations_and_reserved_work_quarantine(self) -> None:
        """Pass 13 P1: Codex & Claude inspect ALL privacy declarations (aliases/nested/duplicate keys) and enforce reserved work_quarantine."""
        from rsi_warehouse.collectors.base import resolve_scope_pure_span_with_truncation

        fixed_now = 1_775_800_000_000
        trusted_repos = frozenset({"oss-pub"})

        # (c) Reserved work_quarantine invariant in classify_privacy_scope
        self.assertEqual(
            classify_privacy_scope(privacy_tier="single_repo", scope_id="work_quarantine"),
            ("work", "work_quarantine"),
        )
        self.assertEqual(
            classify_privacy_scope(
                privacy_tier="public",
                scope_id="work_quarantine",
                repo_id="oss-pub",
                trusted_public_repos=trusted_repos,
                trusted_public_scopes=frozenset({"work_quarantine"}),
            ),
            ("work", "work_quarantine"),
        )

        # Direct helper check: resolve_scope_pure_span_with_truncation
        sample_bytes = b"aaa\nbbb\nccc\n"
        sample_scopes = [
            (0, 4, ("public", "global_public"), "s-a"),
            (4, 8, ("public", "global_public"), "s-b"),
            (8, 12, ("public", "global_public"), "s-a"),
        ]
        _, _, _, trunc_a = resolve_scope_pure_span_with_truncation(
            session_spans=[(0, 4), (8, 12)],
            target_scope=("public", "global_public"),
            line_scopes=sample_scopes,
            file_bytes=sample_bytes,
            target_session_id="s-a",
        )
        _, _, _, trunc_b = resolve_scope_pure_span_with_truncation(
            session_spans=[(4, 8)],
            target_scope=("public", "global_public"),
            line_scopes=sample_scopes,
            file_bytes=sample_bytes,
            target_session_id="s-b",
        )
        self.assertTrue(trunc_a)
        self.assertFalse(trunc_b)

        with tempfile.TemporaryDirectory() as tmp:
            # (a) Codex: top-level privacy_tier='public' (trusted repo) + payload.privacy_tier='work' -> quarantined
            codex_path = Path(tmp) / "codex_privacy_conflict.jsonl"
            codex_line = json.dumps(
                {
                    "type": "session_meta",
                    "session_id": "codex-conflict-1",
                    "timestamp": "2026-04-10T08:00:00Z",
                    "privacy_tier": "public",
                    "repo_id": "oss-pub",
                    "payload": {
                        "id": "codex-conflict-1",
                        "privacy_tier": "work",
                        "model": "gpt-5",
                        "text": "Read skills/demo-skill/SKILL.md",
                    },
                }
            )
            codex_dup_line = (
                '{"type":"turn","session_id":"codex-dup-key","timestamp":"2026-04-10T08:01:00Z",'
                '"repo_id":"oss-pub","privacy_tier":"public","privacy_tier":"work"}'
            )
            codex_path.write_text(codex_line + "\n" + codex_dup_line + "\n", encoding="utf-8")

            codex_out = CodexCollectorAdapter(trusted_public_repos=trusted_repos).collect(
                codex_path, device_id="dev-primary", now_utc_ms=fixed_now
            )
            codex_by_id = {s.external_session_id: (s.privacy_tier, s.scope_id) for s in codex_out.sessions}
            self.assertEqual(codex_by_id["codex-conflict-1"], ("work", "work_quarantine"))
            self.assertEqual(codex_by_id["codex-dup-key"], ("work", "work_quarantine"))
            self.assertEqual(len(codex_out.skill_exposures), 1)
            self.assertEqual(
                (codex_out.skill_exposures[0].privacy_tier, codex_out.skill_exposures[0].scope_id),
                ("work", "work_quarantine"),
            )

            # (b) Claude Code: privacy_tier='public' AND privacyTier='work' -> quarantined
            claude_path = Path(tmp) / "claude_privacy_conflict.jsonl"
            claude_alias_line = json.dumps(
                {
                    "sessionId": "claude-alias-conflict",
                    "type": "assistant",
                    "timestamp": "2026-04-10T08:00:00Z",
                    "repo_id": "oss-pub",
                    "privacy_tier": "public",
                    "privacyTier": "work",
                    "message": {
                        "role": "assistant",
                        "model": "claude-opus-4-6",
                        "content": "Read skills/demo-skill/SKILL.md",
                    },
                }
            )
            claude_nested_line = json.dumps(
                {
                    "sessionId": "claude-nested-conflict",
                    "type": "assistant",
                    "timestamp": "2026-04-10T08:01:00Z",
                    "repo_id": "oss-pub",
                    "privacy_tier": "public",
                    "metadata": {"privacyTier": "work"},
                    "message": {"role": "assistant", "content": "ok"},
                }
            )
            claude_path.write_text(
                claude_alias_line + "\n" + claude_nested_line + "\n", encoding="utf-8"
            )

            claude_out = ClaudeCodeCollectorAdapter(trusted_public_repos=trusted_repos).collect(
                claude_path, device_id="dev-primary", now_utc_ms=fixed_now
            )
            claude_by_id = {s.external_session_id: (s.privacy_tier, s.scope_id) for s in claude_out.sessions}
            self.assertEqual(claude_by_id["claude-alias-conflict"], ("work", "work_quarantine"))
            self.assertEqual(claude_by_id["claude-nested-conflict"], ("work", "work_quarantine"))
            self.assertEqual(len(claude_out.skill_exposures), 1)
            self.assertEqual(
                (claude_out.skill_exposures[0].privacy_tier, claude_out.skill_exposures[0].scope_id),
                ("work", "work_quarantine"),
            )

    def test_claude_code_message_nested_work_scope_quarantined(self) -> None:
        """Pass 14 P1: Claude Code trusted-public row with work declaration inside top-level message is quarantined."""
        fixed_now = 1_775_800_000_000
        trusted_repos = frozenset({"oss-pub"})

        with tempfile.TemporaryDirectory() as tmp:
            claude_path = Path(tmp) / "claude_message_scope_conflict.jsonl"
            lines = [
                # (a) Conflicting work declaration directly inside top-level `message`
                json.dumps(
                    {
                        "sessionId": "claude-msg-work",
                        "type": "assistant",
                        "timestamp": "2026-04-10T08:00:00Z",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "message": {
                            "role": "assistant",
                            "model": "claude-opus-4-6",
                            "privacy_tier": "work",
                            "content": "Read skills/demo-skill/SKILL.md",
                        },
                    }
                ),
                # (b) Conflicting work declaration inside JSON-encoded message.content tool_use input
                json.dumps(
                    {
                        "sessionId": "claude-msg-nested-json",
                        "type": "assistant",
                        "timestamp": "2026-04-10T08:01:00Z",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "message": {
                            "role": "assistant",
                            "model": "claude-opus-4-6",
                            "content": [
                                {
                                    "type": "tool_use",
                                    "id": "tu-nested-1",
                                    "name": "bash",
                                    "input": '{"privacy_tier": "work", "command": "echo hi"}',
                                }
                            ],
                        },
                    }
                ),
                # (c) Clean trusted-public row with plain-text message content starting with '[' stays public
                json.dumps(
                    {
                        "sessionId": "claude-msg-clean-pub",
                        "type": "assistant",
                        "timestamp": "2026-04-10T08:02:00Z",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "message": {
                            "role": "assistant",
                            "model": "claude-opus-4-6",
                            "content": "[Note] clean public output",
                        },
                    }
                ),
            ]
            claude_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

            out = ClaudeCodeCollectorAdapter(trusted_public_repos=trusted_repos).collect(
                claude_path, device_id="dev-primary", now_utc_ms=fixed_now
            )
            by_id = {s.external_session_id: (s.privacy_tier, s.scope_id) for s in out.sessions}
            self.assertEqual(by_id["claude-msg-work"], ("work", "work_quarantine"))
            self.assertEqual(by_id["claude-msg-nested-json"], ("work", "work_quarantine"))
            self.assertEqual(by_id["claude-msg-clean-pub"], ("public", "global_public"))
            self.assertEqual(len(out.skill_exposures), 1)
            self.assertEqual(
                (out.skill_exposures[0].privacy_tier, out.skill_exposures[0].scope_id),
                ("work", "work_quarantine"),
            )

    def test_codex_payload_json_encoded_arguments_work_scope_quarantined(self) -> None:
        """Pass 14 P1: Codex trusted-public row with work declaration inside JSON-encoded payload.arguments is quarantined."""
        fixed_now = 1_775_800_000_000
        trusted_repos = frozenset({"oss-pub"})

        with tempfile.TemporaryDirectory() as tmp:
            codex_path = Path(tmp) / "codex_payload_arguments_conflict.jsonl"
            lines = [
                # (a) Trusted-public session with conflicting work declaration in JSON-encoded payload.arguments
                json.dumps(
                    {
                        "type": "response_item",
                        "session_id": "codex-args-work",
                        "timestamp": "2026-04-10T08:00:00Z",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "payload": {
                            "type": "function_call",
                            "call_id": "call-work-1",
                            "name": "bash",
                            "arguments": '{"privacy_tier": "work", "command": "echo hi"}',
                        },
                    }
                ),
                # (b) Duplicate keys inside JSON-encoded payload.arguments -> quarantined fail-closed
                json.dumps(
                    {
                        "type": "response_item",
                        "session_id": "codex-args-dup",
                        "timestamp": "2026-04-10T08:01:00Z",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "payload": {
                            "type": "function_call",
                            "call_id": "call-dup-1",
                            "name": "bash",
                            "arguments": '{"privacy_tier": "public", "repo_id": "oss-pub", "privacy_tier": "work"}',
                        },
                    }
                ),
                # (c) Corrupted JSON-encoded payload.arguments -> quarantined fail-closed
                json.dumps(
                    {
                        "type": "response_item",
                        "session_id": "codex-args-corrupt",
                        "timestamp": "2026-04-10T08:02:00Z",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "payload": {
                            "type": "function_call",
                            "call_id": "call-corrupt-1",
                            "name": "bash",
                            "arguments": "{malformed-json",
                        },
                    }
                ),
                # (d) Clean trusted-public row with benign JSON-encoded payload.arguments stays public
                json.dumps(
                    {
                        "type": "response_item",
                        "session_id": "codex-args-clean",
                        "timestamp": "2026-04-10T08:03:00Z",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "payload": {
                            "type": "function_call",
                            "call_id": "call-clean-1",
                            "name": "bash",
                            "arguments": '{"command": "echo ok"}',
                        },
                    }
                ),
            ]
            codex_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

            out = CodexCollectorAdapter(trusted_public_repos=trusted_repos).collect(
                codex_path, device_id="dev-primary", now_utc_ms=fixed_now
            )
            by_id = {s.external_session_id: (s.privacy_tier, s.scope_id) for s in out.sessions}
            self.assertEqual(by_id["codex-args-work"], ("work", "work_quarantine"))
            self.assertEqual(by_id["codex-args-dup"], ("work", "work_quarantine"))
            self.assertEqual(by_id["codex-args-corrupt"], ("work", "work_quarantine"))
            self.assertEqual(by_id["codex-args-clean"], ("public", "global_public"))

            tc_by_sid = {tc.external_session_id: tc.tool_call_natural_id for tc in out.tool_events}
            self.assertIn(":4:work:15:work_quarantine:", tc_by_sid["codex-args-work"])
            self.assertIn(":4:work:15:work_quarantine:", tc_by_sid["codex-args-dup"])
            self.assertIn(":4:work:15:work_quarantine:", tc_by_sid["codex-args-corrupt"])
            self.assertIn(":6:public:13:global_public:", tc_by_sid["codex-args-clean"])

    def test_pi_and_cindy_jsonl_nested_work_and_duplicate_keys_quarantined(self) -> None:
        """Pass 15 P1 #1: Pi & Cindy JSONL route raw lines through extract_row_explicit_scopes and quarantine nested work / duplicate keys."""
        fixed_now = 1_775_800_000_000
        trusted_repos = frozenset({"oss-pub"})
        trusted_scopes = frozenset({"global_public"})

        with tempfile.TemporaryDirectory() as tmp:
            # 1) Pi JSONL
            pi_path = Path(tmp) / "pi_nested_and_dup.jsonl"
            pi_lines = [
                # (a) Trusted-public record with conflicting work declaration inside nested tool arguments
                json.dumps(
                    {
                        "session_id": "pi-nested-work",
                        "type": "tool_call",
                        "tool_call_id": "pi-tc-1",
                        "tool_name": "bash",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "scope_id": "global_public",
                        "timestamp": "2026-04-10T08:00:00Z",
                        "arguments": {
                            "command": "cat .agents/skills/demo-skill/SKILL.md",
                            "privacy_tier": "work",
                        },
                    }
                ),
                # (b) Trusted-public record with duplicate top-level keys (first work, last public)
                (
                    '{"session_id": "pi-dup-keys", "type": "tool_call", "tool_call_id": "pi-tc-2", '
                    '"tool_name": "read", "repo_id": "oss-pub", "privacy_tier": "work", '
                    '"privacy_tier": "public", "scope_id": "global_public", '
                    '"timestamp": "2026-04-10T08:01:00Z", "arguments": {"path": "README.md"}}'
                ),
                # (c) Multi-line session: line 1 clean public, line 2 nested JSON-encoded work declaration
                json.dumps(
                    {
                        "session_id": "pi-retro-quarantine",
                        "type": "message",
                        "role": "assistant",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "scope_id": "global_public",
                        "timestamp": "2026-04-10T08:02:00Z",
                        "content": "Read .agents/skills/demo-skill/SKILL.md",
                    }
                ),
                json.dumps(
                    {
                        "session_id": "pi-retro-quarantine",
                        "type": "tool_call",
                        "tool_call_id": "pi-tc-3",
                        "tool_name": "bash",
                        "timestamp": "2026-04-10T08:02:05Z",
                        "arguments": '{"privacy_tier": "work", "command": "echo hi"}',
                    }
                ),
                # (d) Clean trusted-public record stays public
                json.dumps(
                    {
                        "session_id": "pi-clean-pub",
                        "type": "tool_call",
                        "tool_call_id": "pi-tc-4",
                        "tool_name": "read",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "scope_id": "global_public",
                        "timestamp": "2026-04-10T08:03:00Z",
                        "arguments": {"path": "README.md"},
                    }
                ),
            ]
            pi_path.write_text("\n".join(pi_lines) + "\n", encoding="utf-8")

            pi_out = PiCollectorAdapter(
                trusted_public_repos=trusted_repos,
                trusted_public_scopes=trusted_scopes,
            ).collect(pi_path, device_id="dev-primary", now_utc_ms=fixed_now)
            pi_by_id = {s.external_session_id: (s.privacy_tier, s.scope_id) for s in pi_out.sessions}
            self.assertEqual(pi_by_id["pi-nested-work"], QUARANTINE_SCOPE)
            self.assertEqual(pi_by_id["pi-dup-keys"], QUARANTINE_SCOPE)
            self.assertEqual(pi_by_id["pi-retro-quarantine"], QUARANTINE_SCOPE)
            self.assertEqual(pi_by_id["pi-clean-pub"], ("public", "global_public"))

            pi_tc_by_sid = {tc.external_session_id: tc.tool_call_natural_id for tc in pi_out.tool_events}
            self.assertIn(":4:work:15:work_quarantine:", pi_tc_by_sid["pi-nested-work"])
            self.assertIn(":4:work:15:work_quarantine:", pi_tc_by_sid["pi-dup-keys"])
            self.assertIn(":4:work:15:work_quarantine:", pi_tc_by_sid["pi-retro-quarantine"])
            self.assertIn(":6:public:13:global_public:", pi_tc_by_sid["pi-clean-pub"])
            for exp in pi_out.skill_exposures:
                self.assertEqual((exp.privacy_tier, exp.scope_id), QUARANTINE_SCOPE)

            # 2) Cindy JSONL
            cindy_path = Path(tmp) / "cindy_nested_and_dup.jsonl"
            cindy_lines = [
                # (a) Trusted-public record with conflicting work declaration inside nested tool arguments
                json.dumps(
                    {
                        "session_id": "cindy-nested-work",
                        "event": "tool",
                        "call_id": "cy-tc-1",
                        "tool_name": "bash",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "scope_id": "global_public",
                        "timestamp": "2026-04-10T08:00:00Z",
                        "arguments": {
                            "command": "cat .agents/skills/demo-skill/SKILL.md",
                            "privacy_tier": "work",
                        },
                    }
                ),
                # (b) Trusted-public record with duplicate top-level keys (first work, last public)
                (
                    '{"session_id": "cindy-dup-keys", "event": "tool", "call_id": "cy-tc-2", '
                    '"tool_name": "read", "repo_id": "oss-pub", "privacy_tier": "work", '
                    '"privacy_tier": "public", "scope_id": "global_public", '
                    '"timestamp": "2026-04-10T08:01:00Z", "arguments": {"path": "README.md"}}'
                ),
                # (c) Multi-line session: line 1 clean public, line 2 nested JSON-encoded work declaration
                json.dumps(
                    {
                        "session_id": "cindy-retro-quarantine",
                        "event": "message",
                        "role": "assistant",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "scope_id": "global_public",
                        "timestamp": "2026-04-10T08:02:00Z",
                        "content": "Read .agents/skills/demo-skill/SKILL.md",
                    }
                ),
                json.dumps(
                    {
                        "session_id": "cindy-retro-quarantine",
                        "event": "tool",
                        "call_id": "cy-tc-3",
                        "tool_name": "bash",
                        "timestamp": "2026-04-10T08:02:05Z",
                        "arguments": '{"privacy_tier": "work", "command": "echo hi"}',
                    }
                ),
                # (d) Clean trusted-public record stays public
                json.dumps(
                    {
                        "session_id": "cindy-clean-pub",
                        "event": "tool",
                        "call_id": "cy-tc-4",
                        "tool_name": "read",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "scope_id": "global_public",
                        "timestamp": "2026-04-10T08:03:00Z",
                        "arguments": {"path": "README.md"},
                    }
                ),
            ]
            cindy_path.write_text("\n".join(cindy_lines) + "\n", encoding="utf-8")

            cindy_out = CindyCollectorAdapter(
                trusted_public_repos=trusted_repos,
                trusted_public_scopes=trusted_scopes,
            ).collect(cindy_path, device_id="dev-primary", now_utc_ms=fixed_now)
            cindy_by_id = {s.external_session_id: (s.privacy_tier, s.scope_id) for s in cindy_out.sessions}
            self.assertEqual(cindy_by_id["cindy-nested-work"], QUARANTINE_SCOPE)
            self.assertEqual(cindy_by_id["cindy-dup-keys"], QUARANTINE_SCOPE)
            self.assertEqual(cindy_by_id["cindy-retro-quarantine"], QUARANTINE_SCOPE)
            self.assertEqual(cindy_by_id["cindy-clean-pub"], ("public", "global_public"))

            cindy_tc_by_sid = {tc.external_session_id: tc.tool_call_natural_id for tc in cindy_out.tool_events}
            self.assertIn(":4:work:15:work_quarantine:", cindy_tc_by_sid["cindy-nested-work"])
            self.assertIn(":4:work:15:work_quarantine:", cindy_tc_by_sid["cindy-dup-keys"])
            self.assertIn(":4:work:15:work_quarantine:", cindy_tc_by_sid["cindy-retro-quarantine"])
            self.assertIn(":6:public:13:global_public:", cindy_tc_by_sid["cindy-clean-pub"])
            for exp in cindy_out.skill_exposures:
                self.assertEqual((exp.privacy_tier, exp.scope_id), QUARANTINE_SCOPE)

    def test_extract_row_explicit_scopes_dedup_stress_and_combination_budget(self) -> None:
        """Pass 15 P1 #2: Deduplicate alias values before Cartesian product and fail-closed in O(1) when combinations > 64."""
        trusted_repos = frozenset({"oss-pub"})
        trusted_scopes = frozenset({"global_public"})

        # (a) ~35 KB JSON record with 500 identical occurrences of each of the 3 scope fields
        entries: list[str] = []
        for _ in range(500):
            entries.append('"privacy_tier":"public"')
            entries.append('"scope_id":"global_public"')
            entries.append('"repo_id":"oss-pub"')
        stress_raw = "{" + ",".join(entries) + "}"
        self.assertGreaterEqual(len(stress_raw), 30_000)

        t0 = time.perf_counter()
        stress_scopes = extract_row_explicit_scopes(
            {},
            raw_json=stress_raw,
            trusted_public_repos=trusted_repos,
            trusted_public_scopes=trusted_scopes,
        )
        stress_elapsed = time.perf_counter() - t0
        self.assertLess(stress_elapsed, 0.2, msg=f"Deduplication stress took {stress_elapsed:.3f}s (>= 0.2s)")
        self.assertEqual(stress_scopes, {("public", "global_public")})

        # (b) >64 distinct combinations (5 * 5 * 3 = 75 > 64) -> immediate {QUARANTINE_SCOPE} fail-closed
        budget_entries: list[str] = []
        for i in range(5):
            budget_entries.append(f'"privacy_tier":"tier_{i}"')
        for i in range(5):
            budget_entries.append(f'"scope_id":"scope_{i}"')
        for i in range(3):
            budget_entries.append(f'"repo_id":"repo_{i}"')
        budget_raw = "{" + ",".join(budget_entries) + "}"

        t1 = time.perf_counter()
        budget_scopes = extract_row_explicit_scopes(
            {},
            raw_json=budget_raw,
            trusted_public_repos=trusted_repos,
            trusted_public_scopes=trusted_scopes,
        )
        budget_elapsed = time.perf_counter() - t1
        self.assertLess(budget_elapsed, 0.2)
        self.assertEqual(budget_scopes, {QUARANTINE_SCOPE})

        # (c) >64 distinct combinations inside a nested object also short-circuits to exact {QUARANTINE_SCOPE}
        nested_budget_raw = (
            '{"privacy_tier":"public","scope_id":"global_public","repo_id":"oss-pub",'
            '"arguments":' + budget_raw + "}"
        )
        nested_budget_scopes = extract_row_explicit_scopes(
            {},
            raw_json=nested_budget_raw,
            trusted_public_repos=trusted_repos,
            trusted_public_scopes=trusted_scopes,
        )
        self.assertEqual(nested_budget_scopes, {QUARANTINE_SCOPE})

    def test_extract_all_routing_session_ids_duplicates_aliases_nested_and_malformed(self) -> None:
        """Pass 16 P1: extract_all_routing_session_ids preserves duplicate keys, aliases, nested containers, and handles malformed/deep JSON."""
        # Duplicate keys in encounter order
        self.assertEqual(
            extract_all_routing_session_ids(
                '{"session_id": "work-s1", "session_id": "pub-s1", "type": "message"}'
            ),
            ("work-s1", "pub-s1"),
        )
        # Identical duplicates deduplicated to single ID
        self.assertEqual(
            extract_all_routing_session_ids(
                '{"session_id": "pub-s1", "session_id": "pub-s1"}'
            ),
            ("pub-s1",),
        )
        # All routing aliases in encounter order
        self.assertEqual(
            extract_all_routing_session_ids(
                '{"session_id": "s1", "sessionId": "s2", "session": "s3", '
                '"conversation_id": "s4", "conversationId": "s5", '
                '"thread_id": "s6", "threadId": "s7"}'
            ),
            ("s1", "s2", "s3", "s4", "s5", "s6", "s7"),
        )
        # Non-string or empty/whitespace routing values are ignored
        self.assertEqual(
            extract_all_routing_session_ids(
                '{"session": {"nested": "ignored"}, "session_id": "   ", "sessionId": "pub-s1"}'
            ),
            ("pub-s1",),
        )
        # Nested container keys when specified
        self.assertEqual(
            extract_all_routing_session_ids(
                '{"session_id": "work-s1", "data": {"sessionId": "pub-s1"}}',
                include_nested_keys=("data",),
            ),
            ("work-s1", "pub-s1"),
        )
        # Bytes input supported
        self.assertEqual(
            extract_all_routing_session_ids(
                b'{"session_id": "work-s1", "payload": {"session_id": "pub-s1"}}',
                include_nested_keys=("payload",),
            ),
            ("work-s1", "pub-s1"),
        )
        # Malformed JSON, non-object JSON, and deeply nested RecursionError fail cleanly to ()
        self.assertEqual(extract_all_routing_session_ids("{bad json"), ())
        self.assertEqual(extract_all_routing_session_ids('["not", "an", "object"]'), ())
        deep_json = ("[" * 1500) + ("]" * 1500)
        self.assertEqual(extract_all_routing_session_ids(deep_json), ())

    def test_all_five_jsonl_collectors_quarantine_duplicate_and_alias_routing_session_ids(self) -> None:
        """Pass 16 P1: All 5 JSONL collectors quarantine conflicting duplicate/alias session routing IDs and protect public spans."""
        fixed_now = 1_775_800_000_000
        trusted_repos = frozenset({"oss-pub"})
        trusted_scopes = frozenset({"global_public"})

        collector_specs = [
            (
                "pi",
                lambda: PiCollectorAdapter(
                    trusted_public_repos=trusted_repos,
                    trusted_public_scopes=trusted_scopes,
                ),
                lambda sid, pub, content: json.dumps(
                    {
                        "session_id": sid,
                        "type": "message",
                        "role": "assistant",
                        "timestamp": "2026-04-10T08:00:00Z",
                        "content": content,
                        **(
                            {
                                "repo_id": "oss-pub",
                                "privacy_tier": "public",
                                "scope_id": "global_public",
                            }
                            if pub
                            else {}
                        ),
                    }
                ),
                '{"session_id": "work-s1", "session_id": "pub-s1", "type": "message", '
                '"role": "user", "timestamp": "2026-04-10T08:01:00Z", "content": "conflicting dup"}',
                '{"session_id": "work-s1", "sessionId": "pub-s1", "type": "message", '
                '"role": "user", "timestamp": "2026-04-10T08:01:00Z", "content": "conflicting alias"}',
            ),
            (
                "cindy",
                lambda: CindyCollectorAdapter(
                    trusted_public_repos=trusted_repos,
                    trusted_public_scopes=trusted_scopes,
                ),
                lambda sid, pub, content: json.dumps(
                    {
                        "session_id": sid,
                        "event": "message",
                        "role": "assistant",
                        "timestamp": "2026-04-10T08:00:00Z",
                        "content": content,
                        **(
                            {
                                "repo_id": "oss-pub",
                                "privacy_tier": "public",
                                "scope_id": "global_public",
                            }
                            if pub
                            else {}
                        ),
                    }
                ),
                '{"session_id": "work-s1", "session_id": "pub-s1", "event": "message", '
                '"role": "user", "timestamp": "2026-04-10T08:01:00Z", "content": "conflicting dup"}',
                '{"session_id": "work-s1", "sessionId": "pub-s1", "event": "message", '
                '"role": "user", "timestamp": "2026-04-10T08:01:00Z", "content": "conflicting alias"}',
            ),
            (
                "claude_code",
                lambda: ClaudeCodeCollectorAdapter(
                    trusted_public_repos=trusted_repos,
                    trusted_public_scopes=trusted_scopes,
                ),
                lambda sid, pub, content: json.dumps(
                    {
                        "sessionId": sid,
                        "type": "assistant",
                        "timestamp": "2026-04-10T08:00:00Z",
                        "message": {"role": "assistant", "content": content},
                        **(
                            {
                                "repo_id": "oss-pub",
                                "privacy_tier": "public",
                                "scope_id": "global_public",
                            }
                            if pub
                            else {}
                        ),
                    }
                ),
                '{"session_id": "work-s1", "session_id": "pub-s1", "type": "user", '
                '"timestamp": "2026-04-10T08:01:00Z", "message": {"role": "user", "content": "conflicting dup"}}',
                '{"session_id": "work-s1", "sessionId": "pub-s1", "type": "user", '
                '"timestamp": "2026-04-10T08:01:00Z", "message": {"role": "user", "content": "conflicting alias"}}',
            ),
            (
                "codex",
                lambda: CodexCollectorAdapter(
                    trusted_public_repos=trusted_repos,
                    trusted_public_scopes=trusted_scopes,
                ),
                lambda sid, pub, content: json.dumps(
                    {
                        "session_id": sid,
                        "type": "response_item",
                        "timestamp": "2026-04-10T08:00:00Z",
                        "payload": {"type": "message", "text": content},
                        **(
                            {
                                "repo_id": "oss-pub",
                                "privacy_tier": "public",
                                "scope_id": "global_public",
                            }
                            if pub
                            else {}
                        ),
                    }
                ),
                '{"session_id": "work-s1", "session_id": "pub-s1", "type": "response_item", '
                '"timestamp": "2026-04-10T08:01:00Z", "payload": {"type": "message", "text": "conflicting dup"}}',
                '{"session_id": "work-s1", "sessionId": "pub-s1", "type": "response_item", '
                '"timestamp": "2026-04-10T08:01:00Z", "payload": {"type": "message", "text": "conflicting alias"}}',
            ),
            (
                "copilot_cli",
                lambda: CopilotCLICollectorAdapter(
                    trusted_public_repos=trusted_repos,
                    trusted_public_scopes=trusted_scopes,
                ),
                lambda sid, pub, content: json.dumps(
                    {
                        "sessionId": sid,
                        "type": "assistant.message",
                        "timestamp": "2026-04-10T08:00:00Z",
                        "data": {"content": content},
                        **(
                            {
                                "repo_id": "oss-pub",
                                "privacy_tier": "public",
                                "scope_id": "global_public",
                            }
                            if pub
                            else {}
                        ),
                    }
                ),
                '{"session_id": "work-s1", "session_id": "pub-s1", "type": "user.message", '
                '"timestamp": "2026-04-10T08:01:00Z", "data": {"content": "conflicting dup"}}',
                '{"session_id": "work-s1", "sessionId": "pub-s1", "type": "user.message", '
                '"timestamp": "2026-04-10T08:01:00Z", "data": {"content": "conflicting alias"}}',
            ),
        ]

        with tempfile.TemporaryDirectory() as tmp:
            for name, make_adapter, make_line, dup_conflict_line, alias_conflict_line in collector_specs:
                with self.subTest(collector=name, mode="duplicate_session_id"):
                    # (a) Pure 2-line attack: trusted-public pub-s1 + duplicate-key continuation omitting scope fields
                    p1 = Path(tmp) / f"{name}_dup_only.jsonl"
                    line0 = make_line("pub-s1", True, "Read .agents/skills/demo-skill/SKILL.md") + "\n"
                    line1 = dup_conflict_line + "\n"
                    p1.write_text(line0 + line1, encoding="utf-8")
                    conflict_start = len(line0.encode("utf-8"))
                    conflict_end = conflict_start + len(line1.encode("utf-8"))

                    out1 = make_adapter().collect(p1, device_id="dev-primary", now_utc_ms=fixed_now)
                    by_id1 = {s.external_session_id: s for s in out1.sessions}
                    self.assertIn("pub-s1", by_id1)
                    self.assertIn("work-s1", by_id1)
                    self.assertEqual((by_id1["pub-s1"].privacy_tier, by_id1["pub-s1"].scope_id), QUARANTINE_SCOPE)
                    self.assertEqual((by_id1["work-s1"].privacy_tier, by_id1["work-s1"].scope_id), QUARANTINE_SCOPE)
                    # Zero public sessions exist
                    self.assertEqual([s for s in out1.sessions if s.privacy_tier == "public"], [])
                    # All prior skill exposures are retroactively quarantined
                    self.assertGreaterEqual(len(out1.skill_exposures), 1)
                    for exp in out1.skill_exposures:
                        self.assertEqual((exp.privacy_tier, exp.scope_id), QUARANTINE_SCOPE)

                    # (b) Interleaved unrelated public session pub-other must NEVER span over conflicting bytes
                    p2 = Path(tmp) / f"{name}_dup_interleaved.jsonl"
                    l0 = make_line("pub-other", True, "before conflict") + "\n"
                    l1 = make_line("pub-s1", True, "Read .agents/skills/demo-skill/SKILL.md") + "\n"
                    l2 = dup_conflict_line + "\n"
                    l3 = make_line("pub-other", True, "after conflict") + "\n"
                    p2.write_text(l0 + l1 + l2 + l3, encoding="utf-8")
                    c_start = len((l0 + l1).encode("utf-8"))
                    c_end = c_start + len(l2.encode("utf-8"))

                    out2 = make_adapter().collect(p2, device_id="dev-primary", now_utc_ms=fixed_now)
                    by_id2 = {s.external_session_id: s for s in out2.sessions}
                    self.assertEqual((by_id2["pub-s1"].privacy_tier, by_id2["pub-s1"].scope_id), QUARANTINE_SCOPE)
                    self.assertEqual((by_id2["work-s1"].privacy_tier, by_id2["work-s1"].scope_id), QUARANTINE_SCOPE)
                    for s in out2.sessions:
                        if s.privacy_tier == "public":
                            self.assertTrue(
                                s.byte_offset_end <= c_start or s.byte_offset_start >= c_end,
                                msg=f"{name}: public session {s.external_session_id} span "
                                f"[{s.byte_offset_start}, {s.byte_offset_end}) overlapped conflict [{c_start}, {c_end})",
                            )

                with self.subTest(collector=name, mode="alias_disagreement"):
                    # Trusted-public pub-s1 + alias-disagreeing continuation (session_id vs sessionId)
                    # + subsequent trusted-public line for work-s1 (must stay quarantined!)
                    p3 = Path(tmp) / f"{name}_alias_conflict.jsonl"
                    a0 = make_line("pub-s1", True, "Read .agents/skills/demo-skill/SKILL.md") + "\n"
                    a1 = alias_conflict_line + "\n"
                    a2 = make_line("work-s1", True, "later work-s1 claiming public") + "\n"
                    p3.write_text(a0 + a1 + a2, encoding="utf-8")

                    out3 = make_adapter().collect(p3, device_id="dev-primary", now_utc_ms=fixed_now)
                    by_id3 = {s.external_session_id: s for s in out3.sessions}
                    self.assertIn("pub-s1", by_id3)
                    self.assertIn("work-s1", by_id3)
                    self.assertEqual((by_id3["pub-s1"].privacy_tier, by_id3["pub-s1"].scope_id), QUARANTINE_SCOPE)
                    self.assertEqual((by_id3["work-s1"].privacy_tier, by_id3["work-s1"].scope_id), QUARANTINE_SCOPE)
                    self.assertEqual([s for s in out3.sessions if s.privacy_tier == "public"], [])
                    self.assertGreaterEqual(len(out3.skill_exposures), 1)
                    for exp in out3.skill_exposures:
                        self.assertEqual((exp.privacy_tier, exp.scope_id), QUARANTINE_SCOPE)

    def test_codex_session_meta_duplicate_payload_id_and_unstripped_routing_id_conflicts(self) -> None:
        """Pass 17 P1: Duplicate Codex session_meta payload.id and whitespace-distinct routing IDs ('A ' vs 'A') are quarantined fail-closed."""
        # 1) Direct helper verification
        self.assertEqual(
            extract_all_routing_session_ids(
                '{"type":"session_meta","payload":{"id":"work-s1","id":"pub-s1"}}',
                include_nested_keys=("payload",),
                include_meta_payload_id=True,
            ),
            ("work-s1", "pub-s1"),
        )
        # Non-session_meta payload.id is NOT treated as a session routing ID
        self.assertEqual(
            extract_all_routing_session_ids(
                '{"type":"response_item","payload":{"id":"call-1","session_id":"pub-s1"}}',
                include_nested_keys=("payload",),
                include_meta_payload_id=True,
            ),
            ("pub-s1",),
        )
        # Exact unstripped string identity preserved: "A " != "A"
        self.assertEqual(
            extract_all_routing_session_ids('{"session_id": "A ", "sessionId": "A"}'),
            ("A ", "A"),
        )

        fixed_now = 1_775_800_000_000
        trusted_repos = frozenset({"oss-pub"})
        trusted_scopes = frozenset({"global_public"})

        with tempfile.TemporaryDirectory() as tmp:
            # 2) Codex session_meta line with duplicate payload.id keys
            codex_path = Path(tmp) / "codex_meta_dup_id.jsonl"
            l0 = (
                json.dumps(
                    {
                        "session_id": "pub-other",
                        "type": "response_item",
                        "timestamp": "2026-04-10T08:00:00Z",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "scope_id": "global_public",
                        "payload": {"type": "message", "text": "unrelated public before"},
                    }
                )
                + "\n"
            )
            l1 = (
                json.dumps(
                    {
                        "session_id": "pub-s1",
                        "type": "response_item",
                        "timestamp": "2026-04-10T08:00:10Z",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "scope_id": "global_public",
                        "payload": {
                            "type": "message",
                            "text": "Read .agents/skills/demo-skill/SKILL.md",
                        },
                    }
                )
                + "\n"
            )
            l2 = (
                '{"type":"session_meta","timestamp":"2026-04-10T08:01:00Z",'
                '"payload":{"id":"work-s1","id":"pub-s1"}}\n'
            )
            l3 = (
                json.dumps(
                    {
                        "session_id": "work-s1",
                        "type": "response_item",
                        "timestamp": "2026-04-10T08:01:10Z",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "scope_id": "global_public",
                        "payload": {"type": "message", "text": "later work-s1 claiming public"},
                    }
                )
                + "\n"
            )
            l4 = (
                json.dumps(
                    {
                        "session_id": "pub-other",
                        "type": "response_item",
                        "timestamp": "2026-04-10T08:02:00Z",
                        "repo_id": "oss-pub",
                        "privacy_tier": "public",
                        "scope_id": "global_public",
                        "payload": {"type": "message", "text": "unrelated public after"},
                    }
                )
                + "\n"
            )
            codex_path.write_text(l0 + l1 + l2 + l3 + l4, encoding="utf-8")
            conflict_start = len((l0 + l1).encode("utf-8"))
            conflict_end = conflict_start + len(l2.encode("utf-8"))

            codex_out = CodexCollectorAdapter(
                trusted_public_repos=trusted_repos,
                trusted_public_scopes=trusted_scopes,
            ).collect(codex_path, device_id="dev-primary", now_utc_ms=fixed_now)
            codex_by_id = {s.external_session_id: s for s in codex_out.sessions}
            self.assertIn("work-s1", codex_by_id)
            self.assertIn("pub-s1", codex_by_id)
            self.assertEqual(
                (codex_by_id["work-s1"].privacy_tier, codex_by_id["work-s1"].scope_id),
                QUARANTINE_SCOPE,
            )
            self.assertEqual(
                (codex_by_id["pub-s1"].privacy_tier, codex_by_id["pub-s1"].scope_id),
                QUARANTINE_SCOPE,
            )
            # Prior exposure on pub-s1 is retroactively quarantined
            self.assertGreaterEqual(len(codex_out.skill_exposures), 1)
            for exp in codex_out.skill_exposures:
                self.assertEqual((exp.privacy_tier, exp.scope_id), QUARANTINE_SCOPE)
            # Unrelated public session must never span over the conflicting session_meta line
            for s in codex_out.sessions:
                if s.privacy_tier == "public":
                    self.assertTrue(
                        s.byte_offset_end <= conflict_start or s.byte_offset_start >= conflict_end,
                        msg=f"codex public session {s.external_session_id} overlapped conflicting session_meta line",
                    )

            # 3) Whitespace-distinct routing IDs ("A " vs "A") across all 5 JSONL collectors
            ws_specs = [
                (
                    "claude_code",
                    lambda: ClaudeCodeCollectorAdapter(
                        trusted_public_repos=trusted_repos,
                        trusted_public_scopes=trusted_scopes,
                    ),
                    lambda sid, content: json.dumps(
                        {
                            "sessionId": sid,
                            "type": "assistant",
                            "timestamp": "2026-04-10T08:00:00Z",
                            "repo_id": "oss-pub",
                            "privacy_tier": "public",
                            "scope_id": "global_public",
                            "message": {"role": "assistant", "content": content},
                        }
                    ),
                    '{"session_id": "A ", "sessionId": "A", "type": "user", '
                    '"timestamp": "2026-04-10T08:01:00Z", '
                    '"message": {"role": "user", "content": "whitespace conflict"}}',
                ),
                (
                    "pi",
                    lambda: PiCollectorAdapter(
                        trusted_public_repos=trusted_repos,
                        trusted_public_scopes=trusted_scopes,
                    ),
                    lambda sid, content: json.dumps(
                        {
                            "session_id": sid,
                            "type": "message",
                            "role": "assistant",
                            "timestamp": "2026-04-10T08:00:00Z",
                            "repo_id": "oss-pub",
                            "privacy_tier": "public",
                            "scope_id": "global_public",
                            "content": content,
                        }
                    ),
                    '{"session_id": "A ", "sessionId": "A", "type": "message", '
                    '"role": "user", "timestamp": "2026-04-10T08:01:00Z", '
                    '"content": "whitespace conflict"}',
                ),
                (
                    "codex",
                    lambda: CodexCollectorAdapter(
                        trusted_public_repos=trusted_repos,
                        trusted_public_scopes=trusted_scopes,
                    ),
                    lambda sid, content: json.dumps(
                        {
                            "session_id": sid,
                            "type": "response_item",
                            "timestamp": "2026-04-10T08:00:00Z",
                            "repo_id": "oss-pub",
                            "privacy_tier": "public",
                            "scope_id": "global_public",
                            "payload": {"type": "message", "text": content},
                        }
                    ),
                    '{"session_id": "A ", "sessionId": "A", "type": "response_item", '
                    '"timestamp": "2026-04-10T08:01:00Z", '
                    '"payload": {"type": "message", "text": "whitespace conflict"}}',
                ),
                (
                    "cindy",
                    lambda: CindyCollectorAdapter(
                        trusted_public_repos=trusted_repos,
                        trusted_public_scopes=trusted_scopes,
                    ),
                    lambda sid, content: json.dumps(
                        {
                            "session_id": sid,
                            "event": "message",
                            "role": "assistant",
                            "timestamp": "2026-04-10T08:00:00Z",
                            "repo_id": "oss-pub",
                            "privacy_tier": "public",
                            "scope_id": "global_public",
                            "content": content,
                        }
                    ),
                    '{"session_id": "A ", "sessionId": "A", "event": "message", '
                    '"role": "user", "timestamp": "2026-04-10T08:01:00Z", '
                    '"content": "whitespace conflict"}',
                ),
                (
                    "copilot_cli",
                    lambda: CopilotCLICollectorAdapter(
                        trusted_public_repos=trusted_repos,
                        trusted_public_scopes=trusted_scopes,
                    ),
                    lambda sid, content: json.dumps(
                        {
                            "sessionId": sid,
                            "type": "assistant.message",
                            "timestamp": "2026-04-10T08:00:00Z",
                            "repo_id": "oss-pub",
                            "privacy_tier": "public",
                            "scope_id": "global_public",
                            "data": {"content": content},
                        }
                    ),
                    '{"session_id": "A ", "sessionId": "A", "type": "user.message", '
                    '"timestamp": "2026-04-10T08:01:00Z", '
                    '"data": {"content": "whitespace conflict"}}',
                ),
            ]

            for name, make_adapter, make_pub_line, conflict_line in ws_specs:
                with self.subTest(collector=name):
                    p = Path(tmp) / f"{name}_ws_routing_conflict.jsonl"
                    w0 = make_pub_line("A ", "Read .agents/skills/demo-skill/SKILL.md") + "\n"
                    w1 = make_pub_line("A", "Read .agents/skills/demo-skill/SKILL.md") + "\n"
                    w2 = conflict_line + "\n"
                    w3 = make_pub_line("A ", "later trailing-space line") + "\n"
                    p.write_text(w0 + w1 + w2 + w3, encoding="utf-8")

                    out = make_adapter().collect(p, device_id="dev-primary", now_utc_ms=fixed_now)
                    by_id = {s.external_session_id: s for s in out.sessions}
                    self.assertIn("A ", by_id)
                    self.assertIn("A", by_id)
                    self.assertEqual(
                        (by_id["A "].privacy_tier, by_id["A "].scope_id),
                        QUARANTINE_SCOPE,
                    )
                    self.assertEqual(
                        (by_id["A"].privacy_tier, by_id["A"].scope_id),
                        QUARANTINE_SCOPE,
                    )
                    self.assertEqual([s for s in out.sessions if s.privacy_tier == "public"], [])
                    self.assertGreaterEqual(len(out.skill_exposures), 2)
                    for exp in out.skill_exposures:
                        self.assertEqual((exp.privacy_tier, exp.scope_id), QUARANTINE_SCOPE)

    def test_codex_malformed_duplicate_session_meta_and_all_jsonl_malformed_routing_quarantined(self) -> None:
        """Pass 18 P1 #1: Duplicate-preserving routing selection + malformed routing quarantine across all 5 JSONL collectors."""
        # 1) Direct unit checks on inspect_routing_session_ids
        self.assertEqual(
            inspect_routing_session_ids(
                '{"type":"session_meta","payload":{"id":"work-s","id":""}}',
                include_nested_keys=("payload",),
                include_meta_payload_id=True,
            ),
            (("work-s",), True),
        )
        self.assertEqual(
            inspect_routing_session_ids(
                '{"type":"session_meta","payload":{"id":""}}',
                include_nested_keys=("payload",),
                include_meta_payload_id=True,
            ),
            ((), True),
        )
        self.assertEqual(
            inspect_routing_session_ids(
                '{"type":"session_meta","payload":{"id":null}}',
                include_nested_keys=("payload",),
                include_meta_payload_id=True,
            ),
            ((), True),
        )
        self.assertEqual(
            inspect_routing_session_ids('{"session_id":"pub-s1","sessionId":null}'),
            (("pub-s1",), True),
        )
        self.assertEqual(
            inspect_routing_session_ids('{"session_id":"pub-s1","sessionId":123}'),
            (("pub-s1",), True),
        )
        self.assertEqual(
            inspect_routing_session_ids('{"session_id":"pub-s1"}'),
            (("pub-s1",), False),
        )
        self.assertEqual(inspect_routing_session_ids("{bad json"), ((), True))
        self.assertEqual(
            inspect_routing_session_ids(("[" * 1500) + ("]" * 1500)),
            ((), True),
        )

        fixed_now = 1_775_800_000_000
        trusted_repos = frozenset({"oss-pub"})
        trusted_scopes = frozenset({"global_public"})

        with tempfile.TemporaryDirectory() as tmp:
            # 2) Reviewer's EXACT Codex scenario:
            #    active public session "pub-s1", followed by
            #    {"type":"session_meta","payload":{"id":"work-s","id":""}},
            #    followed by unlabelled work message & function_call.
            codex_path = Path(tmp) / "codex_malformed_meta_dup.jsonl"
            l0 = (
                '{"type":"session_meta","timestamp":"2026-04-10T08:00:00Z",'
                '"payload":{"id":"pub-s1","model":"gpt-5.4"},'
                '"repo_id":"oss-pub","privacy_tier":"public","scope_id":"global_public"}\n'
            )
            l1 = (
                '{"type":"response_item","timestamp":"2026-04-10T08:00:30Z",'
                '"payload":{"type":"message","text":"public hello"},'
                '"repo_id":"oss-pub","privacy_tier":"public","scope_id":"global_public"}\n'
            )
            l2 = (
                '{"type":"session_meta","timestamp":"2026-04-10T08:01:00Z",'
                '"payload":{"id":"work-s","id":""}}\n'
            )
            l3 = (
                '{"type":"response_item","timestamp":"2026-04-10T08:01:30Z",'
                '"payload":{"type":"message","text":"confidential work payload"}}\n'
            )
            l4 = (
                '{"type":"response_item","timestamp":"2026-04-10T08:02:00Z",'
                '"payload":{"type":"function_call","name":"bash","call_id":"c-work",'
                '"arguments":"{\\"cmd\\":\\"echo secret\\"}"}}\n'
            )
            codex_raw = (l0 + l1 + l2 + l3 + l4).encode("utf-8")
            codex_path.write_bytes(codex_raw)
            l2_start = len((l0 + l1).encode("utf-8"))

            codex_adapter = CodexCollectorAdapter(
                trusted_public_repos=trusted_repos,
                trusted_public_scopes=trusted_scopes,
            )
            codex_out = codex_adapter.collect(
                codex_path, device_id="dev-primary", now_utc_ms=fixed_now
            )
            codex_by_id = {s.external_session_id: s for s in codex_out.sessions}
            self.assertIn("pub-s1", codex_by_id)
            self.assertIn("work-s", codex_by_id)

            pub_sess = codex_by_id["pub-s1"]
            work_sess = codex_by_id["work-s"]
            self.assertEqual((pub_sess.privacy_tier, pub_sess.scope_id), ("public", "global_public"))
            self.assertEqual(pub_sess.turn_count, 1)
            # ZERO work bytes may enter pub-s1's span
            self.assertLessEqual(pub_sess.byte_offset_end, l2_start)
            pub_slice = codex_raw[pub_sess.byte_offset_start : pub_sess.byte_offset_end]
            self.assertNotIn(b"work-s", pub_slice)
            self.assertNotIn(b"confidential work payload", pub_slice)
            self.assertNotIn(b"c-work", pub_slice)

            # work-s is quarantined and owns the subsequent unlabelled work message + tool call
            self.assertEqual((work_sess.privacy_tier, work_sess.scope_id), QUARANTINE_SCOPE)
            self.assertEqual(work_sess.turn_count, 1)
            self.assertEqual(len(codex_out.tool_events), 1)
            self.assertEqual(codex_out.tool_events[0].external_session_id, "work-s")
            self.assertGreaterEqual(codex_out.tool_events[0].byte_offset_start, l2_start)

            # 3) Codex session_meta with ONLY an empty id ("") after pub-s1 -> switches to
            #    quarantined session ID so subsequent unlabelled work NEVER inherits pub-s1
            codex_empty_path = Path(tmp) / "codex_empty_meta_id.jsonl"
            e2 = '{"type":"session_meta","timestamp":"2026-04-10T08:01:00Z","payload":{"id":""}}\n'
            codex_empty_raw = (l0 + l1 + e2 + l3).encode("utf-8")
            codex_empty_path.write_bytes(codex_empty_raw)
            codex_empty_out = codex_adapter.collect(
                codex_empty_path, device_id="dev-primary", now_utc_ms=fixed_now
            )
            empty_by_id = {s.external_session_id: s for s in codex_empty_out.sessions}
            self.assertIn("pub-s1", empty_by_id)
            self.assertEqual(empty_by_id["pub-s1"].turn_count, 1)
            self.assertLessEqual(empty_by_id["pub-s1"].byte_offset_end, l2_start)
            quar_sessions = [
                s for s in codex_empty_out.sessions if s.external_session_id != "pub-s1"
            ]
            self.assertEqual(len(quar_sessions), 1)
            self.assertEqual(
                (quar_sessions[0].privacy_tier, quar_sessions[0].scope_id),
                QUARANTINE_SCOPE,
            )
            self.assertEqual(quar_sessions[0].turn_count, 1)

            # 4) All other 4 JSONL collectors (claude_code, pi, cindy, copilot_cli) drive
            #    BOTH routing selection and quarantine from inspect_routing_session_ids
            other_specs = [
                (
                    "claude_code",
                    lambda: ClaudeCodeCollectorAdapter(
                        trusted_public_repos=trusted_repos,
                        trusted_public_scopes=trusted_scopes,
                    ),
                    '{"sessionId":"work-s","sessionId":"","type":"assistant",'
                    '"timestamp":"2026-04-10T08:01:00Z","repo_id":"oss-pub",'
                    '"privacy_tier":"public","scope_id":"global_public",'
                    '"message":{"role":"assistant","content":"work leak"}}',
                ),
                (
                    "pi",
                    lambda: PiCollectorAdapter(
                        trusted_public_repos=trusted_repos,
                        trusted_public_scopes=trusted_scopes,
                    ),
                    '{"session_id":"work-s","session_id":"","type":"message",'
                    '"timestamp":"2026-04-10T08:01:00Z","repo_id":"oss-pub",'
                    '"privacy_tier":"public","scope_id":"global_public",'
                    '"content":"work leak"}',
                ),
                (
                    "cindy",
                    lambda: CindyCollectorAdapter(
                        trusted_public_repos=trusted_repos,
                        trusted_public_scopes=trusted_scopes,
                    ),
                    '{"session_id":"work-s","session_id":"","event":"message",'
                    '"role":"assistant","timestamp":"2026-04-10T08:01:00Z",'
                    '"repo_id":"oss-pub","privacy_tier":"public","scope_id":"global_public",'
                    '"content":"work leak"}',
                ),
                (
                    "copilot_cli",
                    lambda: CopilotCLICollectorAdapter(
                        trusted_public_repos=trusted_repos,
                        trusted_public_scopes=trusted_scopes,
                    ),
                    '{"sessionId":"work-s","sessionId":"","type":"assistant.message",'
                    '"timestamp":"2026-04-10T08:01:00Z","repo_id":"oss-pub",'
                    '"privacy_tier":"public","scope_id":"global_public",'
                    '"data":{"content":"work leak"}}',
                ),
            ]
            for name, make_adapter, malformed_line in other_specs:
                with self.subTest(collector=name):
                    p = Path(tmp) / f"{name}_malformed_dup_route.jsonl"
                    p.write_text(malformed_line + "\n", encoding="utf-8")
                    out = make_adapter().collect(p, device_id="dev-primary", now_utc_ms=fixed_now)
                    by_id = {s.external_session_id: s for s in out.sessions}
                    # Routed to "work-s" (from duplicate-preserving parse, NOT default_session_id)
                    self.assertEqual(list(by_id.keys()), ["work-s"])
                    self.assertEqual(
                        (by_id["work-s"].privacy_tier, by_id["work-s"].scope_id),
                        QUARANTINE_SCOPE,
                    )

    def test_codex_duplicate_preserving_session_meta_boundary_detection(self) -> None:
        """Pass 19 P1 #1: Codex session_meta with empty payload or duplicate type/payload.id never leaks subsequent work into active public session."""
        # Direct helper checks
        self.assertEqual(
            inspect_codex_record_boundary('{"type":"session_meta","payload":{}}'),
            (True, False, (), False),
        )
        self.assertEqual(
            inspect_codex_record_boundary(
                '{"type":"session_meta","type":"response_item","payload":{"id":"work-s1","id":"work-s2"}}'
            ),
            (True, True, ("work-s1", "work-s2"), False),
        )
        self.assertEqual(
            inspect_codex_record_boundary(
                '{"type":"session_meta","payload":{"id":"pub-s1"}}'
            ),
            (True, False, ("pub-s1",), False),
        )
        self.assertEqual(
            inspect_codex_record_boundary(
                '{"type":"response_item","payload":{"type":"message","text":"hi"}}'
            ),
            (False, False, (), False),
        )

        fixed_now = 1_775_800_000_000
        trusted_repos = frozenset({"oss-pub"})
        trusted_scopes = frozenset({"global_public"})
        adapter = CodexCollectorAdapter(
            trusted_public_repos=trusted_repos,
            trusted_public_scopes=trusted_scopes,
        )

        l0 = (
            '{"type":"session_meta","timestamp":"2026-04-10T08:00:00Z",'
            '"payload":{"id":"pub-s1","model":"gpt-5.4"},'
            '"repo_id":"oss-pub","privacy_tier":"public","scope_id":"global_public"}\n'
        )
        l1 = (
            '{"type":"response_item","timestamp":"2026-04-10T08:00:30Z",'
            '"payload":{"type":"message","text":"public hello"},'
            '"repo_id":"oss-pub","privacy_tier":"public","scope_id":"global_public"}\n'
        )
        l3 = (
            '{"type":"response_item","timestamp":"2026-04-10T08:01:30Z",'
            '"payload":{"type":"message","text":"unlabelled work secret"}}\n'
        )
        l2_start = len((l0 + l1).encode("utf-8"))

        with tempfile.TemporaryDirectory() as tmp:
            # (a) Active public session "pub-s1" -> {"type":"session_meta","payload":{}} -> unlabelled work message
            path_a = Path(tmp) / "codex_empty_payload_meta.jsonl"
            l2_a = '{"type":"session_meta","timestamp":"2026-04-10T08:01:00Z","payload":{}}\n'
            raw_a = (l0 + l1 + l2_a + l3).encode("utf-8")
            path_a.write_bytes(raw_a)

            out_a = adapter.collect(path_a, device_id="dev-primary", now_utc_ms=fixed_now)
            by_id_a = {s.external_session_id: s for s in out_a.sessions}
            self.assertIn("pub-s1", by_id_a)
            pub_a = by_id_a["pub-s1"]
            self.assertEqual((pub_a.privacy_tier, pub_a.scope_id), ("public", "global_public"))
            self.assertEqual(pub_a.turn_count, 1)
            self.assertLessEqual(pub_a.byte_offset_end, l2_start)
            pub_a_slice = raw_a[pub_a.byte_offset_start : pub_a.byte_offset_end]
            self.assertNotIn(b"unlabelled work secret", pub_a_slice)

            quar_a = [s for s in out_a.sessions if s.external_session_id != "pub-s1"]
            self.assertEqual(len(quar_a), 1)
            self.assertEqual((quar_a[0].privacy_tier, quar_a[0].scope_id), QUARANTINE_SCOPE)
            self.assertEqual(quar_a[0].turn_count, 1)

            # (b) Active public session "pub-s1" ->
            #     {"type":"session_meta","type":"response_item","payload":{"id":"work-s1","id":"work-s2"}} ->
            #     unlabelled work message
            path_b = Path(tmp) / "codex_dup_type_and_payload_id.jsonl"
            l2_b = (
                '{"type":"session_meta","type":"response_item",'
                '"timestamp":"2026-04-10T08:01:00Z",'
                '"payload":{"id":"work-s1","id":"work-s2"}}\n'
            )
            raw_b = (l0 + l1 + l2_b + l3).encode("utf-8")
            path_b.write_bytes(raw_b)

            out_b = adapter.collect(path_b, device_id="dev-primary", now_utc_ms=fixed_now)
            by_id_b = {s.external_session_id: s for s in out_b.sessions}
            self.assertIn("pub-s1", by_id_b)
            self.assertIn("work-s1", by_id_b)
            self.assertIn("work-s2", by_id_b)

            pub_b = by_id_b["pub-s1"]
            self.assertEqual((pub_b.privacy_tier, pub_b.scope_id), ("public", "global_public"))
            self.assertEqual(pub_b.turn_count, 1)
            self.assertLessEqual(pub_b.byte_offset_end, l2_start)
            pub_b_slice = raw_b[pub_b.byte_offset_start : pub_b.byte_offset_end]
            self.assertNotIn(b"work-s1", pub_b_slice)
            self.assertNotIn(b"work-s2", pub_b_slice)
            self.assertNotIn(b"unlabelled work secret", pub_b_slice)

            self.assertEqual((by_id_b["work-s1"].privacy_tier, by_id_b["work-s1"].scope_id), QUARANTINE_SCOPE)
            self.assertEqual((by_id_b["work-s2"].privacy_tier, by_id_b["work-s2"].scope_id), QUARANTINE_SCOPE)
            self.assertEqual(by_id_b["work-s1"].turn_count, 1)

    def test_info_flow_duplicate_key_preserving_scope_and_channel_inspection(self) -> None:
        """Pass 19 P1 #2: InfoFlow inspects duplicate privacy_tier and duplicate/conflicting channel keys fail-closed."""
        fixed_now = 1_775_800_000_000
        # Register both "other" (normalized enum for "info_flow") and "email_digest" as trusted public channels
        adapter = InfoFlowCollectorAdapter(
            trusted_public_channels=frozenset({"other", "email_digest"}),
            trusted_public_scopes=frozenset({"global_public"}),
        )

        lines = [
            # Control: clean record on registered public channel -> ("public", "global_public")
            '{"event_id":"if-clean-pub","channel":"info_flow","privacy_tier":"public",'
            '"anomaly_kind":"missed_reply","severity":"p2","occurred_at":"2026-04-10T07:00:00Z"}',
            # Reviewer exact case: duplicate privacy_tier ("work" then "public") on registered public channel -> QUARANTINE_SCOPE
            '{"event_id":"if-dup-pt","channel":"info_flow","privacy_tier":"work","privacy_tier":"public",'
            '"anomaly_kind":"missed_reply","severity":"p2","occurred_at":"2026-04-10T07:01:00Z"}',
            # Duplicate channel key -> QUARANTINE_SCOPE
            '{"event_id":"if-dup-ch","channel":"email-digest","channel":"teams","privacy_tier":"public",'
            '"anomaly_kind":"missed_reply","severity":"p2","occurred_at":"2026-04-10T07:02:00Z"}',
            # Conflicting channel alias keys (channel vs channelName) -> QUARANTINE_SCOPE
            '{"event_id":"if-alias-ch","channel":"email-digest","channelName":"teams","privacy_tier":"public",'
            '"anomaly_kind":"missed_reply","severity":"p2","occurred_at":"2026-04-10T07:03:00Z"}',
            # Conflicting channel_name vs source -> QUARANTINE_SCOPE
            '{"event_id":"if-src-ch","channel_name":"email_digest","source":"wat-teams","privacy_tier":"public",'
            '"anomaly_kind":"missed_reply","severity":"p2","occurred_at":"2026-04-10T07:04:00Z"}',
        ]

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "info_flow_dup_keys.jsonl"
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")

            out = adapter.collect(p, device_id="dev-primary", now_utc_ms=fixed_now)
            by_id = {ev.flow_event_natural_id: ev for ev in out.info_flow_events}
            self.assertEqual(len(by_id), 5)

            self.assertEqual(
                (by_id["if-clean-pub"].privacy_tier, by_id["if-clean-pub"].scope_id),
                ("public", "global_public"),
            )
            for quar_id in ("if-dup-pt", "if-dup-ch", "if-alias-ch", "if-src-ch"):
                self.assertEqual(
                    (by_id[quar_id].privacy_tier, by_id[quar_id].scope_id),
                    QUARANTINE_SCOPE,
                    msg=f"Expected {quar_id} to be quarantined fail-closed",
                )


class TestEscalatedCindyCollection(unittest.TestCase):
    def test_sqlite_session_aliases_message_turn_counts_and_tool_aliases(self) -> None:
        for child_table in ("messages", "turns"):
            with self.subTest(table=child_table), tempfile.TemporaryDirectory() as raw:
                path = Path(raw) / "cindy-main.db"
                with sqlite3.connect(path) as conn:
                    conn.execute("CREATE TABLE session_records (conversation_id TEXT, created_at TEXT, model TEXT, provider TEXT)")
                    conn.execute("INSERT INTO session_records VALUES ('session-alias','2026-12-13T01:00:00Z','model-alias','provider-alias')")
                    conn.execute(f"CREATE TABLE {child_table} (session_uuid TEXT, role TEXT)")
                    conn.executemany(f"INSERT INTO {child_table} VALUES ('session-alias',?)", [("user",), ("assistant",)])
                adapter = CindyCollectorAdapter()
                first = adapter.collect(path, device_id="test-device", now_utc_ms=1_800_000_000_000)
                self.assertEqual(len(first.sessions), 1)
                session = first.sessions[0]
                self.assertEqual(session.external_session_id, "session-alias")
                self.assertEqual(session.turn_count, 2)
                self.assertEqual((session.model_id, session.provider_family), ("model-alias", "provider-alias"))
                self.assertEqual(session.event_date_cst, "2026-12-13")
                self.assertEqual(len(first.tool_events), 0)
                with sqlite3.connect(path) as conn:
                    conn.execute("CREATE TABLE tool_calls (conversation_id TEXT, ts TEXT, name TEXT, exit_code INTEGER)")
                    conn.execute("INSERT INTO tool_calls VALUES ('session-alias','2026-12-14T01:00:00Z','shell-alias',1)")
                    conn.execute(f"INSERT INTO {child_table} VALUES ('session-alias','user')")
                second = adapter.collect(
                    path, device_id="test-device", prev_generation=first.generation,
                    prev_watermark=first.watermark, now_utc_ms=1_800_000_001_000,
                )
                self.assertEqual(second.sessions[0].turn_count, 3)
                self.assertEqual(second.tool_events[0].tool_name, "shell-alias")
                self.assertEqual(second.tool_events[0].event_date_cst, "2026-12-14")
                self.assertEqual(second.tool_events[0].is_error, 1)
                self.assertEqual((second.sessions[0].privacy_tier, second.sessions[0].scope_id), QUARANTINE_SCOPE)
                repeat = adapter.collect(
                    path, device_id="test-device", prev_generation=second.generation,
                    prev_watermark=second.watermark, now_utc_ms=1_800_000_002_000,
                )
                self.assertEqual(repeat.sessions, ())

    def test_safe_nested_jsonl_is_incremental_and_excluded_trees_are_pruned(self) -> None:
        from rsi_evolution.runner import _resolve_source_files

        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            safe = root / "safe" / "session.jsonl"
            safe.parent.mkdir()
            safe.write_text(
                '{"type":"message","session_id":"nested-session","role":"user",'
                '"content":"sanitized request","timestamp":"2026-12-13T01:00:00Z"}\n',
                encoding="utf-8",
            )
            for name in ("pi-agent-home", "Falcon", "backups", "backup-old", ".bak-copy"):
                directory = root / name
                directory.mkdir()
                (directory / "excluded.jsonl").write_text("{}\n", encoding="utf-8")
            (root / "linked-tree").symlink_to(safe.parent, target_is_directory=True)
            (root / "linked.jsonl").symlink_to(safe)
            original_scandir = os.scandir
            visited: list[Path] = []

            def tracked_scandir(path):
                visited.append(Path(path))
                return original_scandir(path)

            with mock.patch("os.scandir", side_effect=tracked_scandir), mock.patch.object(
                Path, "rglob", side_effect=AssertionError("unpruned traversal"),
            ):
                files = _resolve_source_files("cindy_session", [str(root)], (), 20)
            self.assertEqual(files, [safe.resolve()])
            self.assertEqual(set(visited), {root, safe.parent})
            adapter = CindyCollectorAdapter()
            first = adapter.collect(safe, device_id="test-device", now_utc_ms=1_800_000_000_000)
            with safe.open("a", encoding="utf-8") as stream:
                stream.write(
                    '{"type":"message","session_id":"nested-session","role":"assistant",'
                    '"content":"sanitized result","timestamp":"2026-12-13T01:01:00Z"}\n'
                )
            second = adapter.collect(
                safe, device_id="test-device", prev_generation=first.generation,
                prev_watermark=first.watermark, now_utc_ms=1_800_000_001_000,
            )
            self.assertFalse(second.rotated)
            self.assertGreater(second.watermark.watermark_byte_offset, first.watermark.watermark_byte_offset)
            self.assertEqual(second.sessions[0].turn_count, 2)
            self.assertEqual(adapter.collect(
                safe, device_id="test-device", prev_generation=second.generation,
                prev_watermark=second.watermark, now_utc_ms=1_800_000_002_000,
            ).sessions, ())


if __name__ == "__main__":
    unittest.main()
