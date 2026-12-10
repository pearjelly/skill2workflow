// Run the shipped transport against a loopback preview advertising the installed helper.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const transport = fs.readFileSync(process.env.S2W_EDITOR_TRANSPORT || path.join(__dirname, '../web/editor-helper.js'), 'utf8');
module.exports = function loadEditorHelper(context) {
  const request = context.fetch;
  context.window.location = new URL('http://127.0.0.1/web/');
  context.fetch = (url, options) => {
    if (options?.method === 'HEAD' && url === '/web/index.html') {
      return {status: 200, headers: new Headers({'X-Skill2workflow-Editor-Helpers': 'local-v1'})};
    }
    return request(url, options);
  };
  vm.runInContext(transport, context);
};
