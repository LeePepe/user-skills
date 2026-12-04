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

    def test_cross_app_connectivity_is_shared_mechanism_not_repo_policy(self):
        for text in (
            "WatchConnectivity .unreachable vs disconnected state machine across two apps",
            "两个 App 的 WatchConnectivity .unreachable 被误判断连",
            "Apple framework connectivity pitfall shared across >=2 apps",
        ):
            with self.subTest(text=text):
                cause, tier, _ = sink._deterministic_heuristic(text)
                self.assertEqual(tier, "tier_3_qa_or_shared")
                target, _ = sink._recommend_target_and_reason(cause, tier, text)
                self.assertIn("shared-swift-kits", target)
                self.assertIn("apple-qa-explorer", target)
        self.assertEqual(sink._deterministic_heuristic("Watch 心率 .unreachable 被误判为未连接")[1], "tier_1_repo_test")
        self.assertEqual(sink._deterministic_heuristic("两个 App 各自的单仓业务状态机规则")[1], "tier_1_repo_test")

    def test_shared_framework_scope_overrides_isolated_jev_tier(self):
        class Jev:
            @staticmethod
            def jev_decide(**kwargs):
                criteria = kwargs["questions"]["sink_tier_valid"]["criteria"]
                self.assertEqual(set(criteria), {"true", "false"})
                self.assertIn("tier_3_qa_or_shared", criteria["true"])
                return {"root_cause": "domain_state_edge", "root_cause_valid": 0.95,
                        "sink_tier": "tier_1_repo_test", "sink_tier_valid": 0.95}

            @staticmethod
            def normalize_score(value):
                return None

        with patch.object(sink, "_load_jev_client", return_value=Jev):
            result = sink.triage_anomaly_sink("WatchConnectivity .unreachable state machine across two apps")
        self.assertEqual(result["sink_tier"], "tier_3_qa_or_shared")
        self.assertEqual(result["jev_source"], "deterministic_shared_first")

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
