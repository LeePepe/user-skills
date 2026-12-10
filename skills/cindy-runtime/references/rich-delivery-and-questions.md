# Rich delivery and questions

## Capability gate

Before using advanced rich answers, call `get_capabilities({key: "rich-answers"})`. If the capability is absent, use a plain text fallback rather than guessing unsupported operations.

## Responsive UI

`cindy-ui` output must remain usable at 320px. Prefer responsive layout primitives and semantic tokens; do not introduce arbitrary colors. Keep content readable without requiring horizontal scrolling.

## Questions

Use `ask_user_question_async` for questions that should not block the current turn. Use `manage_user_questions` to inspect, update, or close outstanding questions. Do not emulate asynchronous questions with a local wait loop.

## Documents and media

Use `cindy_docs` for document delivery and `inspect_pdf` when PDF structure or page content must be checked. Use `media.import_image` for image input rather than embedding opaque paths. Preserve the source and delivery identifiers in receipts.

## Validation

```bash
python3 skills/cindy-runtime/scripts/cindy_runtime_advisor.py recommend --scenario rich_delivery --json
```
