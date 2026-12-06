#!/usr/bin/env python3
import importlib.util
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch


ROOT = Path(__file__).resolve().parents[3]
CLIENT_PATH = ROOT / "skills" / "team-lead" / "scripts" / "jev_client.py"


def load_client():
    spec = importlib.util.spec_from_file_location("jev_client_tk1", CLIENT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class JevProtocolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = load_client()

    def test_decisions_payload_converts_native_question_types(self):
        c = self.client
        payload = c._build_decisions_payload("gpt-6-luna-decisions", {"消息": "✓"}, {
            "is_valid": {"type": "noul", "instructions": "Is it valid?", "criteria": {"yes": "valid"}},
            "route": {"type": "choice", "instructions": "Choose", "criteria": {"a": "A", "b": "B"}},
            "score": {"type": "score", "instructions": "Rate", "criteria": ["low", "high"]},
        })
        self.assertEqual(payload["input"], json.dumps({"消息": "✓"}, ensure_ascii=False))
        self.assertEqual([q["type"] for q in payload["questions"]], ["predicate", "choice", "score"])
        self.assertIn(json.dumps({"yes": "valid"}, ensure_ascii=False), payload["questions"][0]["instructions"])
        self.assertEqual(payload["questions"][1]["choices"][0], {"value": "a", "description": "A"})
        self.assertEqual(payload["questions"][2]["levels"][1], {"label": "high", "description": "high"})
        self.assertIsNone(c._build_decisions_payload("m", "state", {"x": {"type": "text"}}))

    def test_decisions_answers_normalize_to_legacy_shape(self):
        c = self.client
        result = c._normalize_decisions_response({
            "model": "gpt-6-luna-decisions", "usage": {"total": 3}, "answers": [
                {"name": "route", "type": "choice", "choice": "a", "confidence": .9,
                 "probabilities": [{"value": "a", "probability": .9}, {"value": "b", "probability": .1}]},
                {"name": "valid", "type": "predicate", "probability": .8},
                {"name": "score", "type": "score", "score": "high"},
            ]
        }, {"route": {}, "valid": {}, "score": {}}, c.DEFAULT_JEV_MODEL)
        self.assertEqual(result["answers"]["route"]["choice"], "a")
        self.assertEqual(result["answers"]["route"]["probabilities"]["b"], .1)
        self.assertEqual(result["answers"]["valid"], {"type": "noul", "noul": .8})
        self.assertEqual(result["answers"]["score"]["score"], "high")
        self.assertIsNone(c._normalize_decisions_response({"answers": [{"name": "x", "type": "refusal"}]}, {"x": {}}, "m"))
        self.assertEqual(c._probabilities([{"label": "high", "probability": 0.9}]), {"high": 0.9})
        self.assertIsNone(c._normalize_decisions_response({"answers": [{"name": "x", "type": "noul", "probabilities": [{"probability": 0.9}]}]}, {"x": {}}, "m"))
        self.assertIsNone(c._normalize_decisions_response({"answers": [{"name": "x", "type": "noul", "noul": 0.9}]}, {"x": {}, "missing": {}}, "m"))

    def test_primary_failure_falls_back_to_first_systemone_model(self):
        c = self.client
        primary_error = c.urllib.error.HTTPError("http://127.0.0.1:7024/v1/decisions", 500, "failed", {}, None)
        fallback = MagicMock()
        fallback.__enter__.return_value.read.return_value = b'{"model":"microsoft-decision-1-1","answers":{"x":{"type":"noul","noul":0.9}}}'
        with patch.object(c, "_unittest_active", return_value=False), patch.object(c, "_resolve_auth_token", return_value=("token", None)), patch.dict(c.os.environ, {"RAVEN_BASE_URL": "http://127.0.0.1:7024", "FALCON_BASE_URL": "http://127.0.0.1:19823"}, clear=False), patch.object(c.urllib.request, "urlopen", side_effect=[primary_error, fallback]) as opener:
            result = c.jev_decide("state", {"x": {"type": "noul"}})
        self.assertEqual(result["model"], "microsoft-decision-1-1")
        self.assertEqual(opener.call_args_list[0].args[0].full_url, "http://127.0.0.1:7024/v1/decisions")
        self.assertEqual(json.loads(opener.call_args_list[0].args[0].data.decode("utf-8"))["model"], c.DEFAULT_JEV_MODEL)
        self.assertEqual(opener.call_args_list[1].args[0].full_url, "http://127.0.0.1:19823/v1/systemone")
        self.assertEqual(json.loads(opener.call_args_list[1].args[0].data.decode("utf-8"))["model"], "microsoft-decision-1-1")

    def test_full_systemone_fallback_chain_and_wire_models(self):
        c = self.client
        errors = [
            c.urllib.error.HTTPError("http://127.0.0.1:7024/v1/decisions", 500, "failed", {}, None),
            c.urllib.error.HTTPError("http://127.0.0.1:19823/v1/systemone", 500, "failed", {}, None),
            c.urllib.error.HTTPError("http://127.0.0.1:7024/v1/systemone", 500, "failed", {}, None),
        ]
        fallback = MagicMock()
        fallback.__enter__.return_value.read.return_value = b'{"model":"microsoft-decision-1","answers":{"x":{"type":"noul","noul":0.9}}}'
        with patch.object(c, "_unittest_active", return_value=False), patch.object(c, "_resolve_auth_token", return_value=("token", None)), patch.dict(c.os.environ, {"RAVEN_BASE_URL": "http://127.0.0.1:7024", "FALCON_BASE_URL": "http://127.0.0.1:19823"}, clear=False), patch.object(c.urllib.request, "urlopen", side_effect=[*errors, fallback]) as opener:
            result = c.jev_decide("state", {"x": {"type": "noul"}})
        self.assertEqual(result["model"], "microsoft-decision-1")
        self.assertEqual(
            [json.loads(call.args[0].data.decode("utf-8"))["model"] for call in opener.call_args_list],
            [c.DEFAULT_JEV_MODEL, "microsoft-decision-1-1", "microsoft-decision-1-1", "microsoft-decision-1"],
        )

    def test_semantic_and_malformed_decisions_fail_open_to_systemone(self):
        c = self.client
        first_responses = [
            {"error": {"message": "denied"}},
            {"answers": [{"name": "x", "type": "refusal"}]},
            {"answers": [{"name": "x", "type": "noul", "noul": 0.9, "probabilities": [{"probability": 0.9}]}]},
            {"answers": [{"name": "x", "type": "noul", "noul": 0.9}]},
        ]
        for index, first in enumerate(first_responses):
            with self.subTest(case=index):
                primary = MagicMock()
                primary.__enter__.return_value.read.return_value = json.dumps(first).encode("utf-8")
                fallback = MagicMock()
                fallback.__enter__.return_value.read.return_value = b'{"model":"microsoft-decision-1-1","answers":{"x":{"type":"noul","noul":0.9}}}'
                questions = {"x": {"type": "noul"}, "missing": {"type": "noul"}} if index == 3 else {"x": {"type": "noul"}}
                with patch.object(c, "_unittest_active", return_value=False), patch.object(c, "_resolve_auth_token", return_value=("token", None)), patch.object(c.urllib.request, "urlopen", side_effect=[primary, fallback]) as opener:
                    result = c.jev_decide("state", questions)
                self.assertEqual(result["model"], "microsoft-decision-1-1")
                self.assertEqual(json.loads(opener.call_args_list[0].args[0].data.decode("utf-8"))["model"], c.DEFAULT_JEV_MODEL)
                self.assertEqual(json.loads(opener.call_args_list[1].args[0].data.decode("utf-8"))["model"], "microsoft-decision-1-1")

    def test_mixed_deterministic_choice_uses_decisions_and_merges_local_answers(self):
        c = self.client
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"model":"gpt-6-luna-decisions","answers":{"is_valid":{"type":"predicate","probability":0.8}}}'
        with patch.object(c, "_unittest_active", return_value=False), patch.object(c, "_resolve_auth_token", return_value=("token", None)), patch.object(c.urllib.request, "urlopen", return_value=response) as opener:
            result = c.jev_decide("state", {"fixed": {"type": "choice", "criteria": {"only": "Only"}}, "is_valid": {"type": "noul"}})
        self.assertEqual(len(opener.call_args_list), 1)
        payload = json.loads(opener.call_args.args[0].data.decode("utf-8"))
        self.assertEqual(payload["model"], c.DEFAULT_JEV_MODEL)
        self.assertEqual([question["name"] for question in payload["questions"]], ["is_valid"])
        self.assertEqual(result["answers"]["fixed"]["choice"], "only")
        self.assertEqual(result["answers"]["is_valid"]["noul"], 0.8)

    def test_source_key_is_preserved_in_systemone_payload(self):
        c = self.client
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"model":"microsoft-decision-1-1","answers":{"x":{"type":"noul","noul":0.8}}}'
        with patch.object(c, "_unittest_active", return_value=False), patch.object(c, "_resolve_auth_token", return_value=("token", None)), patch.object(c.urllib.request, "urlopen", return_value=response) as opener:
            result = c.jev_decide("state", {"x": {"type": "noul"}}, source_key="source-123", falcon_only=True)
        self.assertEqual(result["model"], "microsoft-decision-1-1")
        payload = json.loads(opener.call_args.args[0].data.decode("utf-8"))
        self.assertEqual(payload["model"], "microsoft-decision-1-1")
        self.assertEqual(payload["source_key"], "source-123")

    def test_normalized_decisions_response_remains_compatible_with_orthogonal_tags(self):
        c = self.client
        normalized = c._normalize_decisions_response(
            {"model": c.DEFAULT_JEV_MODEL, "answers": [{"name": "valid", "type": "predicate", "probability": 0.9}]},
            {"valid": {"type": "noul"}},
            c.DEFAULT_JEV_MODEL,
        )
        tags = c.extract_orthogonal_tags(normalized, agent_role="writer")
        self.assertEqual(tags["agent_role"], "writer")
        self.assertEqual(tags["tags"], ["valid:yes"])
        self.assertFalse(tags["needs_fallback"])

    def test_redirect_through_jev_decide_fails_open_to_systemone(self):
        c = self.client
        def RedirectThenSystemOne_post(handler):
            length = int(handler.headers.get("Content-Length") or 0)
            if length:
                handler.rfile.read(length)
            if handler.path == "/v1/decisions":
                handler.send_response(302)
                handler.send_header("Location", "http://127.0.0.1:9/redirected")
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return
            body = b'{"model":"microsoft-decision-1-1","answers":{"x":{"type":"noul","noul":0.9}}}'
            handler.send_response(200)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            handler.wfile.write(body)

        class RedirectThenSystemOne(BaseHTTPRequestHandler):
            do_POST = RedirectThenSystemOne_post
            def log_message(self, *_):
                pass
        server = HTTPServer(("127.0.0.1", 0), RedirectThenSystemOne)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{server.server_port}"
        try:
            with patch.object(c, "_unittest_active", return_value=False), patch.object(c, "_resolve_auth_token", return_value=("token", None)), patch.dict(c.os.environ, {"RAVEN_BASE_URL": base_url, "FALCON_BASE_URL": base_url}, clear=False):
                result = c.jev_decide("state", {"x": {"type": "noul"}})
            self.assertEqual(result["model"], "microsoft-decision-1-1")
        finally:
            server.shutdown()
            thread.join(timeout=2)
            server.server_close()

    def test_loopback_guard_and_timeout(self):
        c = self.client
        self.assertTrue(c._valid_loopback_url("http://127.0.0.1:7024/v1/decisions"))
        self.assertTrue(c._valid_loopback_url("http://[::1]:7024/v1/decisions"))
        self.assertTrue(c._valid_loopback_url("http://localhost:7024/v1/decisions"))
        self.assertFalse(c._valid_loopback_url("http://example.org/v1/decisions"))
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"answers":[{"name":"x","type":"predicate","probability":0.8}]}'
        with patch.object(c, "_unittest_active", return_value=False), patch.object(c, "_resolve_auth_token", return_value=("token", None)), patch.object(c.urllib.request, "urlopen", return_value=response) as opener, patch.dict(c.os.environ, {"RAVEN_BASE_URL": "http://127.0.0.1:7024"}, clear=False):
            c.jev_decide("state", {"x": {"type": "noul"}}, timeout_sec=1.5)
        self.assertEqual(opener.call_args.kwargs["timeout"], 1.5)
        self.assertEqual(json.loads(opener.call_args.args[0].data.decode("utf-8"))["model"], c.DEFAULT_JEV_MODEL)

    def test_real_redirect_is_rejected(self):
        class Redirect(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:9/redirected")
                self.send_header("Content-Length", "0")
                self.end_headers()
            def log_message(self, *_):
                pass
        server = HTTPServer(("127.0.0.1", 0), Redirect)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            request = self.client.urllib.request.Request(f"http://127.0.0.1:{server.server_port}/v1/decisions", data=b"{}", method="POST")
            with self.assertRaises(self.client.urllib.error.HTTPError) as ctx:
                self.client._open_no_redirect(request, 1.5)
            ctx.exception.close()
        finally:
            server.shutdown()
            thread.join(timeout=2)
            server.server_close()


if __name__ == "__main__":
    unittest.main()
