(function () {
  class DuplicateKeyError extends Error {
    constructor(offset) { super("Repeated JSON field"); this.offset = offset; }
  }
  class UnicodeError extends Error {}
  // In Unicode mode a valid pair is one astral code point, not a surrogate.
  const unpaired = /[\uD800-\uDFFF]/u;

  function parseUniqueJson(text, onNumber, requireUnicode = false) {
    if (requireUnicode && unpaired.test(text)) throw new UnicodeError();
    const value = JSON.parse(text);
    // With syntax already checked, only a field name can be followed by ':'.
    // Scan complete tokens; never search for keys or numbers inside strings.
    const tokens = /("(?:\\.|[^"\\])*")([ \t\r\n]*:)?|(-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?)|([{}])/g;
    const objects = [];
    let match;
    while ((match = tokens.exec(text)) !== null) {
      if (match[4] === "{") objects.push(new Set());
      else if (match[4] === "}") objects.pop();
      else if (match[3] !== undefined) onNumber(match[3]);
      else if (match[2] || (requireUnicode && match[1].includes("\\u"))) {
        const string = JSON.parse(match[1]);
        if (requireUnicode && unpaired.test(string)) throw new UnicodeError();
        if (match[2]) {
          const keys = objects[objects.length - 1];
          if (keys.has(string)) throw new DuplicateKeyError(match.index);
          keys.add(string);
        }
      }
    }
    return value;
  }
  class DraftPrecisionError extends Error {
    constructor() { super("A JSON number cannot be represented without changing its value or type."); }
  }
  // Compare decimal values without converting their significant digits to a
  // Number. Also retain the JSON spelling's integer/float distinction, which
  // affects consumers such as Python's JSON decoder.
  function jsonNumberSignature(token) {
    const match = /^(-?)(0|[1-9]\d*)(?:\.(\d+))?(?:[eE]([+-]?\d+))?$/.exec(token);
    if (!match) return null;
    const fraction = match[3] || "";
    const digits = (match[2] + fraction).replace(/^0+/, "");
    const isFloat = /[.eE]/.test(token);
    if (!digits) return (isFloat ? "f:" : "i:") + "0";
    const exponent = Number(match[4] || "0");
    if (!Number.isSafeInteger(exponent)) return null;
    let end = digits.length;
    while (digits[end - 1] === "0") end -= 1;
    const trimmed = digits.slice(0, end);
    const scale = exponent - fraction.length + digits.length - end;
    if (!Number.isSafeInteger(scale)) return null;
    return (isFloat ? "f:" : "i:") + match[1] + trimmed + "e" + scale;
  }

  function parseDraftJson(text) {
    let precisionLost = false;
    const parsed = parseUniqueJson(text, function (token) {
      const value = Number(token);
      const signature = jsonNumberSignature(token);
      if (!Number.isFinite(value) || signature === null || signature !== jsonNumberSignature(JSON.stringify(value))) {
        precisionLost = true;
      }
    }, true);
    if (precisionLost) throw new DraftPrecisionError();
    return parsed;
  }

  window.skill2workflowEditorJson = {parseUniqueJson, parseDraftJson, DraftPrecisionError, DuplicateKeyError, UnicodeError};
})();
