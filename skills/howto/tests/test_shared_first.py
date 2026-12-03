"""Shared-first diagnosis needs multi-repo scope, a shared asset, and actual drift."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import howto_map_sink as sink


class SharedFirstTests(unittest.TestCase):
    def test_drift_routes_to_shared_ci_even_when_jev_disagrees(self):
        class Jev:
            @staticmethod
            def jev_decide(**kwargs):
                return {"root_cause": "spec_gap", "root_cause_valid": 0.1,
                        "sink_tier": "tier_0_none", "sink_tier_valid": 0.1}

            @staticmethod
            def normalize_score(value):
                return None

        with patch.object(sink, "_load_jev_client", return_value=Jev):
            for text in (
                "VitalStride、Financial 和 shared-* 多个仓库缺失或漂移 scripts/verify 提交检查脚本",
                "VitalStride 和 Financial 缺少 .githooks/pre-push",
                "2 个仓库 missing repo-contract.json",
                "multiple repositories have drifted shared components",
            ):
                with self.subTest(text=text):
                    result = sink.triage_anomaly_sink(text, mock_jev_json={})
                    self.assertEqual(result["root_cause"], "cross_repo_shared_drift")
                    self.assertEqual(result["sink_tier"], "tier_3_qa_or_shared")
                    for field in ("recommended_target", "proposal_card_markdown"):
                        for token in ("shared-ci", "repo_gate_auditor.py sync-all", "严禁逐仓复制粘贴修补"):
                            self.assertIn(token, result[field])
                    self.assertEqual(len(result["proposal_card_markdown"].splitlines()), 3)

    def test_business_data_missing_or_healthy_gates_do_not_become_shared_drift(self):
        for text in (
            "VitalStride 和 Financial 多个仓库缺失业务记录",
            "多个仓库 scripts/verify 已通过全部检查",
            "单仓 scripts/verify missing",
            "跨 App 通用组件 >=2 个 App 重复机制",
        ):
            with self.subTest(text=text):
                self.assertNotEqual(sink._deterministic_heuristic(text)[0], "cross_repo_shared_drift")


if __name__ == "__main__":
    unittest.main()
