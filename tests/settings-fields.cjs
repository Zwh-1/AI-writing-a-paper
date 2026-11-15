// Contract checks for inputs generated from service parameter definitions.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const Module = require('node:module');
const root = path.resolve(__dirname, '..');
const filename = path.join(root, 'frontend/src/settings/SettingsFields.tsx');
const frontendRequire = Module.createRequire(path.join(root, 'frontend/package.json'));
const ts = frontendRequire('typescript');
const { renderToStaticMarkup } = frontendRequire('react-dom/server');
const React = frontendRequire('react');
const compiled = ts.transpileModule(fs.readFileSync(filename, 'utf8'), { compilerOptions: { jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS } });
const loaded = new Module(filename, module);
loaded.filename = filename;
loaded.paths = Module._nodeModulePaths(path.dirname(filename));
loaded._compile(compiled.outputText, filename);
const { formDefault, TextFields, FriendlyData } = loaded.exports;
const schema = {
  type: 'object',
  required: ['target', 'enabled', 'mode', 'options'],
  properties: {
    target: { $ref: '#/$defs/target' },
    enabled: { type: ['boolean', 'null'] },
    mode: { type: 'string', enum: ['free_api', 'metered_api'] },
    options: { oneOf: [{ type: 'object', required: ['limit'], properties: { limit: { type: 'integer', minimum: 1 } } }, { type: 'string' }] },
    note: { type: 'string' },
  },
  $defs: { target: { type: 'object', required: ['type', 'id'], properties: { type: { const: 'asset' }, id: { type: 'string' } } } },
};
assert.deepEqual(formDefault(schema), { target: { type: 'asset', id: '' }, enabled: false, mode: 'free_api', options: { limit: 1 } });
const markup = renderToStaticMarkup(React.createElement(TextFields, { schema, value: JSON.stringify(formDefault(schema)), onChange() {} }));
assert.ok(markup.includes('type="checkbox"') && markup.includes('是否启用'));
assert.ok(markup.includes('asset') && markup.includes('免费接口') && markup.includes('数量上限'));
assert.ok(!markup.includes('$defs') && !markup.includes('$ref'));
const readable = renderToStaticMarkup(React.createElement(FriendlyData, { value: { available: false, message: '连接失败', items: [{ title: '测试资料', count: 0 }] } }));
assert.ok(readable.includes('是否可用') && readable.includes('连接失败') && readable.includes('测试资料'));
assert.ok(!readable.includes('<pre'));
console.log('Service forms preserve local references, constants, nullable booleans, enums and alternative inputs; results render as readable fields.');
