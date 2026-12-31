// Only the disposable Node build stage uses this CLI. Never edit application node_modules.
const fs = require('node:fs')
const assert = require('node:assert/strict')
const { createRequire } = require('node:module')

const root = '/usr/local/lib/node_modules/npm'
assert.equal(process.cwd(), root)
const fromNpm = createRequire(root + '/package.json')
const pkg = fromNpm('./package.json')
assert.equal(pkg.version, '12.2.3')
const write = (path, data) => fs.writeFileSync(path, JSON.stringify(data, null, 2) + '\n')

// Project scaffolding is unused here and is the only caller of the unpatched prompt library.
for (const name of ['init-package-json', 'promzard']) {
  fs.rmSync('node_modules/' + name, { recursive: true })
}
delete pkg.dependencies['init-package-json']
pkg.bundleDependencies = pkg.bundleDependencies.filter(name => name !== 'init-package-json')
fs.writeFileSync('lib/commands/init.js', 'throw new Error("Project initialization disabled in build image")\n')

for (const name of ['glob', 'minimatch', '@isaacs/nonrecursive-glob-match', 'path-scurry', 'postcss-selector-parser', 'tar']) {
  const target = 'node_modules/' + name
  fs.rmSync(target, { recursive: true, force: true })
  fs.cpSync('/updates/' + name, target, { recursive: true })
  const manifest = fromNpm('./' + target + '/package.json')
  assert.equal(manifest.name, name)
  if (name in pkg.dependencies) pkg.dependencies[name] = manifest.version
  if (name === 'glob') {
    // The raw export resolves the maintained minimatch instead of a bundled copy.
    manifest.exports['.'] = manifest.exports['./raw']
    for (const key of ['main', 'module']) manifest[key] = manifest[key].replace('index.min.js', 'index.js')
    for (const dir of ['commonjs', 'esm']) {
      for (const file of ['index.min.js', 'index.min.js.map']) fs.unlinkSync(target + '/dist/' + dir + '/' + file)
    }
    write(target + '/package.json', manifest)
  }
}
write('package.json', pkg)
for (const name of ['glob', 'minimatch', 'path-scurry', 'postcss-selector-parser', 'tar']) fromNpm(name)
