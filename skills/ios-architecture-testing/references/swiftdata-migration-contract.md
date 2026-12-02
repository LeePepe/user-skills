# SwiftData Persistence & Schema Migration Contract (`TK21` / Card 11)

Canonical L1 persistence & schema evolution drawer for [`SKILL.md`](../SKILL.md) and [`architecture-data-testing-cards.md`](architecture-data-testing-cards.md). Validated deterministically via `scripts/audit_arch_testing.py check-swiftdata-contract --strict`.

---

## 1. Store-Preserving Ownership & Controlled Retry State Machine (`K10, K12, K34–K35`, `AT-004`, `SDC-001/002`)

Persistence longevity requires explicit ownership across **store/container, context, task, and UI**—and an ironclad rule that **migration or open failures never destroy user data**:

| Layer | Mandatory Owner | Cancel / Failure Preservation | Controlled Retry & Recovery Transition |
|---|---|---|---|
| **Store / `ModelContainer`** | App/Persistence Coordinator singleton or actor | Catch initialization/migration errors (`AT-004`); **retain the existing on-disk SQLite store untouched** | Offer read-only safe mode, diagnostics export, or controlled retry after schema/space fix |
| **`ModelContext` / Data Ops** | Dedicated `@ModelActor` or main-actor view context | Roll back uncommitted `ModelContext` changes on cancellation or save error; never swallow with `try?` | Re-fetch clean state from preserved store before re-attempting transaction |
| **Executing `Task`** | Owning repository/model (see `ios-concurrency-swiftui`) | Check cooperative cancellation before/after batch fetches or saves | Spawn fresh retry task only from explicit user action or bounded backoff |
| **UI State** | Root / feature error presentation state | Transition `loading -> migrationFailed(preservedStore: true, reason)` with actionable message | Transition `retrying -> ready` and reload `@Query` / view state upon recovery |

- **Strict Anti-Destruction Ban (`AT-004`, `SDC-002`)**: Never use `try! ModelContainer(...)`, and **strictly forbid** `deleteStore`, `destroyPersistentStore`, or `try? FileManager.default.removeItem(at: storeURL)` as an automatic production "recovery" path. Deleting a user's database hides migration bugs via permanent data loss.

## 2. Pre-Change Schema & Relationship Inventory (`K1–K5, K14–K23, K31`, `AT-003`, `SDC-003`)

Complete this modeling checklist **before** writing `SchemaMigrationPlan` stages or binding SwiftUI Views:
1. **Field Optionality, Type & Uniqueness (`K15/K16`)**: Record every added/modified/renamed attribute's old type, new type, explicit `Optional` vs non-optional nullability, default/backfill value, and `@Attribute(.unique)` collision semantics (including CloudKit uniqueness constraints where applicable).
2. **Relationships, Delete Rules & Cycles (`K2/K3/K18`, `AT-003`)**: Declare explicit `@Relationship(deleteRule: .cascade | .nullify | .deny, inverse:)` on every relation; audit object graphs for ownership cycles that deadlock deletion or cascade unexpectedly.
3. **Composition Over `@Model` Inheritance (`K4, K20–K23`)**: Default to value/entity composition (`strategy: "composition"`). Use `@Model` class inheritance **only** when the base class carries stable shared query semantics, explicit polymorphic fetch behavior, and a documented migration plan across schema versions.

## 3. Every-Historical-Version Fixture & Post-Migration Read + Write-Save Proof (`K24–K30, K32–K33`, `SDC-004/005`)

Testing only a clean in-memory container or only `V1 -> V2` leaves intermediate upgrade paths broken:
- **Complete Version Chain (`SDC-005`)**: Declare ordered `schema_versions` (e.g., `["V1", "V2", "V3"]`). **Every** consecutive historical transition (`V1 -> V2`, `V2 -> V3`, ...) must retain an immutable on-disk SQLite/store fixture (`fixture_path` + `fixture_sha256`) and a named migration regression test. Mutable test runs must copy the golden fixture into a scratch directory before opening.
- **Post-Migration Read AND Write-Save Dual Verification (`K25/K26`, `SDC-004`)**: Migration completion alone is insufficient. Every transition test must assert:
  1. **Post-migration Read (`post_migration_read_verified: true`)**: Fetch migrated historical records, verifying attribute backfills, `@Attribute(.unique)` deduplication, relationship graph integrity, and `nil` boundaries.
  2. **Post-migration Write + Save (`post_migration_write_save_verified: true`)**: Insert, mutate, and delete records under the new schema, call `context.save()`, reopen the container, and verify durable persistence and `deleteRule` behavior.

## 4. Source Lineage, 3-Stage Gate & Current SDK Authority (`K36–K44`, `SDC-006/007/008`)

- **Provenance & Non-Official Boundary (`K36–K39`)**: Synthesized from local skill notes (`claude-code-apple-skills/skills/macos/swiftdata-architecture/SKILL.md`, `skills/swiftdata/inheritance/SKILL.md`, `skills/generators/persistence-setup/SKILL.md`). This drawer is **secondary engineering guidance, NOT official Apple API documentation**.
- **3-Stage Lifecycle & Current SDK Grounding (`K40–K44`)**: Enforce across `planning` (inventory + version chain), `review` (diff + `AT-003`/`AT-004` scan), and `release` (all historical fixtures green with read+write proof). Ground SwiftData macro, `VersionedSchema`, and `MigrationStage` behavior in **current Apple SDK documentation** (`sdk_version`, `sdk_doc_ref`) and real `xcode-cli` test execution (`build_test_evidence`).

## Minimal `check-swiftdata-contract` Manifest Schema

```json
{
  "stage": "release",
  "store_recovery": {"store_owner": "PersistenceController", "preserves_old_store_on_failure": true, "visible_error_state": "StoreRecoveryBanner", "retry_state_machine": ["idle", "failed_preserved", "retrying", "ready"], "forbids_delete_store_recovery": true},
  "pre_change_inventory": {
    "fields": [{"name": "Note.slug", "optionality": "non-optional with V2 backfill", "uniqueness": "@Attribute(.unique)"}],
    "relationships": [{"name": "Folder.notes", "delete_rule": ".cascade", "cycle_checked": true}],
    "inheritance_or_composition": {"strategy": "composition", "rationale": "independent query lifecycles"}
  },
  "schema_versions": ["V1", "V2", "V3"],
  "transitions": [
    {"from": "V1", "to": "V2", "fixture_path": "Fixtures/v1.store", "fixture_sha256": "sha256:v1", "test_name": "testMigrateV1ToV2ReadWrite", "post_migration_read_verified": true, "post_migration_write_save_verified": true, "relationship_and_nil_verified": true},
    {"from": "V2", "to": "V3", "fixture_path": "Fixtures/v2.store", "fixture_sha256": "sha256:v2", "test_name": "testMigrateV2ToV3ReadWrite", "post_migration_read_verified": true, "post_migration_write_save_verified": true, "relationship_and_nil_verified": true}
  ],
  "authority": {"non_official_source_acknowledged": true, "sdk_version": "iOS 18.2 / macOS 15.2 SDK", "sdk_doc_ref": "Apple SwiftData SchemaMigrationPlan docs", "build_test_evidence": "swift test --filter MigrationTests exit=0"}
}
```
