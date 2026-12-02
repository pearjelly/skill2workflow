# Installed editor: HTTP draft acceptance

**Passed on 2026-11-27.** Chrome's original connection became available.
The editor served by a fresh local wheel was exercised through the actual
canvas, inspector, keyboard and native discard confirmation. No independent
browser fallback, external connector, or runtime service was needed.

## Reproduce with the shipped HTTP Connector example

For a repeatable check using the shipped Sales Follow-Up example and actual
downloads, see the [real-browser HTTP draft check](../../../CONTRIBUTING.md#real-browser-http-draft-check).
The following manual path additionally covers draft discard and reload.

1. Start the installed `skill2workflow ui` on loopback. In the editor, load
   **HTTP Connector** and select **Call HTTP endpoint**. With the original
   configured request, no missing-request notice is shown.
2. Clear **URL**. Without saving, blurring or validating, the warning appears
   and the field is marked invalid. Press Enter on **Find missing HTTP request**:
   focus moves to the URL. Fill `https://example.invalid/read#review section`;
   the warning changes to an advisory that no URL is missing, and the locate
   button disappears. Clear it again: the warning and button return.
3. Enter `{` in **Body JSON**, then enter
   `https://example.invalid/pending#draft only` in **URL**. The notice reports
   the pending invalid edits. Under **Review complete connector configuration**,
   the last applied URL still ends in `#review section` and the body is still
   the original object. Select **Review request** and then the HTTP node again:
   the unapplied URL and incomplete JSON both return. Clearing this pending
   URL restores the missing warning even before the JSON is fixed.
4. Choose **Load Example** again and explicitly confirm discarding this test
   draft. The example opens with no selection, stale notice or locate button.
   **Validate DSL** returns **Workflow valid**. No save, publish or execution
   is needed for this check.

## What was observed

| Chrome viewport | Page width | Notice content / available width |
| --- | ---: | ---: |
| 1280 × 800 | 1280 px | 305 / 305 px |
| 640 × 800 | 640 px | 606 / 606 px |
| 390 × 844 | 390 px | 356 / 356 px |

The warning wrapped at all three widths. Its computed font stack began with
local Avenir Next and Avenir, and all four border widths were 1 px. These are
viewport reflow observations, not a browser zoom test. The tab reported no
console warnings or errors. Observed resources were limited to loopback UI
files, examples and the explicit DSL validation; no request to a draft target
was observed. The viewport override was reset, the tab closed and preview stopped.

The tested wheel had SHA-256
`c30c9335bb68bc753adc34afa3de01ca85dce4ba4ce59094071baf768fdbbcf4`.
Its five editor/control presentation assets matched source byte-for-byte.
The installed HTTP navigation/node-note tests passed (23), as did the related
Python presentation, preflight, visualization, example and mapping tests (43).
The module tests separately compare source DSL and exports: real browser
observations of the advisory alone would not prove that contract.

On 2026-11-21 the connection was unavailable, so module results and missing
temporary screenshots were not used to claim a browser pass. The direct
observations above close that handoff; they are not a new release or CI result.
