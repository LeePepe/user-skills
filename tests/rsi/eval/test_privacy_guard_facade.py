from __future__ import annotations

import hashlib
import unittest

from rsi_control import privacy_guard as canonical
from rsi_eval import privacy_guard as facade
from rsi_eval.models import EvidenceBundle

_TRACE = b'{"event":"read","status":"ok"}\n'
_SHA = hashlib.sha256(_TRACE).hexdigest()


def _pointer() -> dict:
    return {
        "kind": "raw_pointer",
        "refId": "ptr-001",
        "sourceGenerationId": "gen-001",
        "contentSha256": _SHA,
        "pointerUri": "rsi-source://dev-001/gen-001/trace.jsonl",
        "byteStart": 0,
        "byteEnd": len(_TRACE),
    }


def _draft() -> dict:
    dossier = {
        "schemaVersion": "rsi-spec/v1",
        "dossierId": "dossier-001",
        "sessionKey": {
            "deviceId": "dev-001",
            "agentHost": "pi",
            "externalSessionId": "session-001",
        },
        "privacyTier": "public",
        "scopeId": "global_public",
        "userIntent": "Validate a clean skill edit",
        "toolSummary": {"totalCalls": 1, "errorCalls": 0},
        "skillExposures": [{"skillSlug": "demo-skill", "exposureCount": 1}],
        "rawPointers": [_pointer()],
        "zeroPiiVerified": False,
    }
    return {
        "schemaVersion": "rsi-spec/v1",
        "draftId": "draft-001",
        "evalKind": "skill_edit_review",
        "deviceId": "dev-001",
        "privacyTier": "public",
        "scopeId": "global_public",
        "sourceObservationIds": ["obs-001"],
        "dossier": dossier,
        "userIntent": "Validate a clean skill edit",
        "toolEvents": [{"sequence": 0, "toolName": "read", "status": "ok"}],
        "skillVersions": [{"skillSlug": "demo-skill", "contentSha256": "b" * 64}],
        "artifacts": {"diff": "--- a\n+++ b\n", "verifyOutput": "OK\n", "rawPointers": [_pointer()]},
        "zeroPiiVerified": False,
        "scorable": False,
        "missingArtifacts": [],
        "assembledAtUtcMs": 1_760_000_000_000,
    }


class PrivacyGuardFacadeTests(unittest.TestCase):
    def test_facade_reexports_canonical_objects(self) -> None:
        self.assertIs(facade.PrivacyGuard, canonical.PrivacyGuard)
        self.assertIs(facade.PromotionProof, canonical.PromotionProof)
        self.assertIs(facade.EvidenceResolver, canonical.EvidenceResolver)
        self.assertIs(facade.InMemoryEvidenceResolver, canonical.InMemoryEvidenceResolver)
        self.assertIs(facade.ResolvedEvidenceSlice, canonical.ResolvedEvidenceSlice)
        self.assertIs(facade.PrivacyAuditResult, canonical.PrivacyAuditResult)
        self.assertIs(facade.PrivacyViolation, canonical.PrivacyViolationError)

    def test_only_guard_promotion_mints_verified_bundle_and_rejects_spoof(self) -> None:
        spoof = _draft()
        spoof["zeroPiiVerified"] = True
        with self.assertRaises((canonical.PrivacyViolationError, canonical.DraftPromotionError)):
            facade.PrivacyGuard().promote_draft(spoof)

        resolver = facade.InMemoryEvidenceResolver()
        resolver.register("ptr-001", _TRACE, device_id="dev-001", privacy_tier="public", scope_id="global_public")
        bundle = facade.PrivacyGuard().promote_draft(_draft(), evidence_resolver=resolver)
        self.assertIs(type(bundle), EvidenceBundle)
        self.assertTrue(bundle.zero_pii_verified)
        self.assertTrue(bundle.scorable)


if __name__ == "__main__":
    unittest.main()
