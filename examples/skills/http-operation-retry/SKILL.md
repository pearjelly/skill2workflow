---
name: http-operation-retry
description: Approve a retriable POST to a provider that deduplicates operations by a caller-issued body field.
---

# Submit a provider-deduplicated operation

This example needs a provider that treats the non-secret body field
`operation_id` as a key. It must atomically record the key and the effect,
return the prior result for the same key and payload, and refuse the same key
with a different payload. A provider that merely echoes the field is not
suitable. Neither the runtime nor the trigger idempotency key enforces this
provider contract. Replace the reserved endpoint and origin only after review.

Use the same opaque ID for retries of one logical operation, a new ID for
each new operation, and a provider retention window covering possible retries.
The approval covers the initial POST **and one retry**; there is no second gate
between attempts. Leave retries disabled for an unverified provider.

<!-- skill2workflow: input_schema {"type":"object","properties":{"operation_id":{"type":"string","minLength":1,"maxLength":64},"title":{"type":"string","minLength":1,"maxLength":120}},"required":["operation_id","title"],"additionalProperties":false} -->

## Steps

1. Review the operation and its one retry <!-- skill2workflow: human_gate -->
2. Submit operation <!-- skill2workflow: http {"request":{"method":"POST","url":"https://example.invalid/operations","allowed_origins":["https://example.invalid"],"input_mapping":[{"from":"/input/operation_id","to":"/body/operation_id"},{"from":"/input/title","to":"/body/title"}]},"retry":{"max_attempts":1,"backoff_ms":25}} -->
