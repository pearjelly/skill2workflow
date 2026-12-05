// Load the shipped peer asset in the same realm as the editor under test.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const peer = process.env.S2W_EDITOR_MODULE || process.env.S2W_INPUT_REVIEW_MODULE || path.join(__dirname, '../web/app.js');
const script = new vm.Script(fs.readFileSync(path.join(path.dirname(peer), 'editor-json.js'), 'utf8'));
module.exports = context => script.runInContext(context);
