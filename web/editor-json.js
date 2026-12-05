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
  window.skill2workflowEditorJson = {parseUniqueJson, DuplicateKeyError, UnicodeError};
})();
