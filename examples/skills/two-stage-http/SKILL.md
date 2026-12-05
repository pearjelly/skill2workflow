---
name: two-stage-http
description: Review each of two HTTP actions separately before they are sent.
---

# Two-stage HTTP action

Illustration only: replace the reserved endpoints and allowed origins with a
reviewed API before use. Both POST requests can have external effects. Supply
a non-secret `case_id` as trigger input; configure credentials separately if
the chosen service requires them. Approval and trigger replay protection do
not guarantee exactly-once external effects. This example adds no retries.

<!-- skill2workflow: input_schema {"type":"object","properties":{"case_id":{"type":"string","minLength":1,"maxLength":64}},"required":["case_id"],"additionalProperties":false} -->

## Steps

1. Review the first action <!-- skill2workflow: human_gate -->
2. Submit the first action <!-- skill2workflow: http {"request":{"method":"POST","url":"https://example.invalid/prepare","allowed_origins":["https://example.invalid"],"body":{"stage":"prepare"},"input_mapping":[{"from":"/input/case_id","to":"/body/case_id"}]}} -->
3. Review the second action <!-- skill2workflow: human_gate -->
4. Submit the second action <!-- skill2workflow: http {"request":{"method":"POST","url":"https://example.invalid/commit","allowed_origins":["https://example.invalid"],"body":{"stage":"commit"},"input_mapping":[{"from":"/input/case_id","to":"/body/case_id"}]}} -->
