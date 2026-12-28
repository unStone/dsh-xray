import { parseSource, traverse } from './source-parser.mjs';
import { resolveModulePath } from './paths.mjs';

const CODE_FILE_RE = /\.(ts|tsx|js|mjs|cjs|vue|svelte)$/;
const ENTRY_OR_REG_NAMES = new Set(['apply', 'register']);
const FACTORY_SEED_NAMES = new Set(['defineTool', 'registerTool']);
const SEED_APPLY_REG = 1;
const SEED_FACTORY = 2;
const SEED_HINT_RE = /apply|register|defineTool|registerTool|\\/;
const SKIP_AST_KEYS = new Set([
  'type', 'loc', 'start', 'end', 'extra',
  'leadingComments', 'trailingComments', 'innerComments', 'tokens', 'comments',
]);

function property(path) {
  if (!path?.node) return null;
  if (!path.node.computed && path.node.property?.type === 'Identifier') return path.node.property.name;
  return path.node.property?.type === 'StringLiteral' ? path.node.property.value : null;
}

function objectKey(node) {
  if (node.computed) return node.key.type === 'StringLiteral' ? node.key.value : null;
  return node.key.name ?? node.key.value;
}

function projection(pattern, name, keys = []) {
  if (pattern.isIdentifier({ name })) return keys;
  if (pattern.isAssignmentPattern()) return projection(pattern.get('left'), name, keys);
  if (pattern.isObjectPattern()) {
    for (const entry of pattern.get('properties')) {
      if (!entry.isObjectProperty()) continue;
      const key = objectKey(entry.node);
      const result = projection(entry.get('value'), name, [...keys, key]);
      if (result) return result;
    }
  }
  return null;
}

function emptyModel(filename) {
  return { filename, exports: new Map(), exportAll: [], entries: [], calls: [] };
}

function topLevelRelativeImports(asts) {
  const imports = [];
  for (const ast of asts) {
    const body = ast?.program?.body;
    if (!Array.isArray(body)) continue;
    for (const stmt of body) {
      if ((stmt.type === 'ImportDeclaration' ||
           stmt.type === 'ExportNamedDeclaration' ||
           stmt.type === 'ExportAllDeclaration') &&
          stmt.source?.type === 'StringLiteral' &&
          stmt.source.value.startsWith('.')) {
        imports.push(stmt.source.value);
      }
    }
  }
  return imports;
}

function classifySeedInAst(asts) {
  let mask = 0;
  const stack = [];
  for (const ast of asts) if (ast?.program) stack.push(ast.program);
  while (stack.length > 0) {
    const node = stack.pop();
    if (!node || typeof node !== 'object') continue;
    if (node.type === 'Identifier') {
      if (ENTRY_OR_REG_NAMES.has(node.name)) mask |= SEED_APPLY_REG;
      else if (FACTORY_SEED_NAMES.has(node.name)) mask |= SEED_FACTORY;
      if (mask === (SEED_APPLY_REG | SEED_FACTORY)) return mask;
      continue;
    }
    if (node.type === 'StringLiteral') {
      if (ENTRY_OR_REG_NAMES.has(node.value)) mask |= SEED_APPLY_REG;
      else if (FACTORY_SEED_NAMES.has(node.value)) mask |= SEED_FACTORY;
      if (mask === (SEED_APPLY_REG | SEED_FACTORY)) return mask;
      continue;
    }
    for (const key in node) {
      if (SKIP_AST_KEYS.has(key)) continue;
      const child = node[key];
      if (!child || typeof child !== 'object') continue;
      if (Array.isArray(child)) {
        for (let i = 0; i < child.length; i++) {
          const item = child[i];
          if (item && typeof item === 'object' && typeof item.type === 'string') stack.push(item);
        }
      } else if (typeof child.type === 'string') {
        stack.push(child);
      }
    }
  }
  return mask;
}

function compileAsts(filename, asts, graph) {
  const model = emptyModel(filename);
  const bindingIds = new WeakMap();
  const functionIds = new WeakMap();

  function fn(path) {
    if (!path?.node) return null;
    if (functionIds.has(path.node)) return functionIds.get(path.node);
    const id = graph.functions.length;
    const record = { params: [], name: path.node.id?.name ?? null };
    graph.functions.push(record);
    functionIds.set(path.node, id);
    record.params = path.get('params').map(pattern);
    return id;
  }

  function binding(path) {
    const value = path.scope.getBinding(path.node.name);
    if (!value) return null;
    if (bindingIds.has(value)) return bindingIds.get(value);
    const id = graph.bindings.length;
    const record = { constant: value.constant, init: null, violations: [], imported: null };
    graph.bindings.push(record);
    bindingIds.set(value, id);
    record.violations = value.constantViolations.map(p => ({ position: p.node.start, fn: fn(p.getFunctionParent()) }));
    if (value.path.isFunction()) record.init = { type: 'function', id: fn(value.path) };
    if (value.path.isVariableDeclarator()) {
      record.init = expression(value.path.get('init'));
      const keys = projection(value.path.get('id'), path.node.name);
      if (keys) for (const key of keys) record.init = { type: 'member', object: record.init, key };
      else record.init = { type: 'unknown-projection', object: record.init };
    }
    if (value.path.isImportSpecifier() || value.path.isImportDefaultSpecifier() || value.path.isImportNamespaceSpecifier()) {
      record.imported = { owner: filename, source: value.path.parentPath.node.source.value,
        name: value.path.isImportDefaultSpecifier() ? 'default'
          : value.path.node.imported?.name ?? value.path.node.imported?.value,
        namespace: value.path.isImportNamespaceSpecifier() };
    }
    return id;
  }

  function pattern(path) {
    if (path.isAssignmentPattern()) return pattern(path.get('left'));
    if (path.isIdentifier()) return { type: 'binding', id: binding(path) };
    if (path.isObjectPattern()) return { type: 'object', properties: path.get('properties')
      .filter(p => p.isObjectProperty()).map(p => ({ key: objectKey(p.node), value: pattern(p.get('value')) })) };
    return null;
  }

  function expression(path) {
    if (!path?.node) return null;
    if (['TSAsExpression', 'TSTypeAssertion', 'TSNonNullExpression', 'ParenthesizedExpression', 'TypeCastExpression'].includes(path.node.type)) {
      return expression(path.get('expression'));
    }
    if (path.isIdentifier()) return { type: 'identifier', id: binding(path), name: path.node.name,
      position: path.node.start, fn: fn(path.getFunctionParent()) };
    if (path.isFunction()) return { type: 'function', id: fn(path) };
    if (path.isStringLiteral()) return { type: 'string', value: path.node.value };
    if (path.isMemberExpression() || path.isOptionalMemberExpression()) return {
      type: 'member', object: expression(path.get('object')), key: property(path) };
    if (path.isCallExpression() || path.isOptionalCallExpression()) {
      const callee = path.get('callee');
      // Only these call results can carry a service in the supported analysis.
      if (!['get', 'bind'].includes(property(callee))) return null;
      return { type: 'call', callee: expression(callee), args: path.get('arguments').map(expression) };
    }
    if (path.isLogicalExpression() || path.isConditionalExpression()) return { type: 'choice',
      left: expression(path.get(path.isLogicalExpression() ? 'left' : 'consequent')),
      right: expression(path.get(path.isLogicalExpression() ? 'right' : 'alternate')) };
    return null;
  }

  for (const ast of asts) traverse(ast, {
    Function(path) {
      if ((path.node.id?.name === 'apply' ||
          (path.parentPath.isVariableDeclarator() && path.parentPath.node.id.name === 'apply')) && !path.getFunctionParent()) {
        model.entries.push({ type: 'function', id: fn(path) });
        return;
      }
      if (path.parentPath.isAssignmentExpression()) {
        const left = path.parentPath.get('left');
        const receiver = left.get('object');
        if (property(left) === 'apply' && receiver?.node) {
          const exported = receiver.isIdentifier({ name: 'exports' }) && !receiver.scope.getBinding('exports');
          const moduleExported = property(receiver) === 'exports' && receiver.get('object').isIdentifier({ name: 'module' }) &&
            !receiver.scope.getBinding('module');
          if (exported || moduleExported) model.entries.push({ type: 'function', id: fn(path) });
        }
      }
    },
    'CallExpression|OptionalCallExpression'(path) {
      const raw = path.get('callee');
      if ((raw.isMemberExpression() || raw.isOptionalMemberExpression()) && !['register', 'inject'].includes(property(raw))) {
        const object = raw.get('object');
        const imported = object.isIdentifier() && object.scope.getBinding(object.node.name);
        if (!imported?.path?.isImportNamespaceSpecifier()) return;
      }
      const callee = expression(raw);
      if (!callee) return;
      const args = path.get('arguments').map(expression);
      if (callee.type === 'identifier' && callee.id == null &&
          args.every(arg => !arg || ['string', 'function'].includes(arg.type))) return;
      model.calls.push({ callee, args,
        point: { path: filename, line: path.node.loc.start.line, column: path.node.loc.start.column } });
    },
    ExportNamedDeclaration(path) {
      if (path.node.source) {
        const source = path.node.source.value;
        for (const specifier of path.get('specifiers')) {
          if (specifier.isExportSpecifier()) {
            const exported = specifier.node.exported.name ?? specifier.node.exported.value;
            const local = specifier.node.local.name ?? specifier.node.local.value;
            model.exports.set(exported, { type: 'reexport', owner: filename, source, name: local });
          } else if (specifier.isExportNamespaceSpecifier()) {
            const exported = specifier.node.exported.name ?? specifier.node.exported.value;
            model.exports.set(exported, { type: 'reexport-namespace', owner: filename, source });
          }
        }
        return;
      }
      const declaration = path.get('declaration');
      if (declaration.isFunctionDeclaration()) model.exports.set(declaration.node.id.name, expression(declaration));
      if (declaration.isVariableDeclaration()) for (const entry of declaration.get('declarations')) {
        const value = expression(entry.get('init'));
        if (value && entry.get('id').isIdentifier()) model.exports.set(entry.node.id.name, value);
      }
      for (const specifier of path.get('specifiers')) {
        if (specifier.isExportSpecifier()) model.exports.set(specifier.node.exported.name ?? specifier.node.exported.value, expression(specifier.get('local')));
      }
    },
    ExportAllDeclaration(path) {
      if (path.node.source?.type === 'StringLiteral') {
        model.exportAll.push(path.node.source.value);
      }
    },
    ExportDefaultDeclaration(path) {
      const value = path.get('declaration');
      model.exports.set('default', expression(value));
      if (value.isFunction() && value.node.id?.name === 'apply') model.entries.push(expression(value));
      if (value.isObjectExpression()) for (const entry of value.get('properties')) {
        if (entry.node.key && objectKey(entry.node) === 'apply') {
          model.entries.push(expression(entry.isObjectMethod() ? entry : entry.get('value')));
        }
      }
    },
  });
  const exported = model.exports.get('apply');
  if (exported) model.entries.push(exported);
  return model;
}

export function sourceModel(files) {
  const graph = { modules: new Map(), bindings: [], functions: [], diagnostics: [] };
  const codeEntries = Object.entries(files)
    .filter(([path]) => CODE_FILE_RE.test(path))
    .sort(([a], [b]) => a.localeCompare(b));
  const codePaths = new Set(codeEntries.map(([path]) => path));
  const hasCodePath = candidate => codePaths.has(candidate);
  const pending = new Map();
  const reverseImporters = new Map();
  const forwardQueue = [];
  const factoryReverseQueue = [];
  const factoryVisited = new Set();

  // Pass 1: parse every code file so syntax diagnostics remain 100% complete,
  // record the relative import graph (forward and reverse), and run
  // @babel/traverse immediately on seed files containing apply, register,
  // defineTool, or registerTool identifiers/literals.
  for (const [filename, source] of codeEntries) {
    let asts;
    try {
      asts = parseSource(source, filename);
    } catch (error) {
      graph.diagnostics.push({ path: filename, line: error.loc?.line ?? 1,
        column: error.loc?.column ?? 0, reason: `Cannot parse source: ${error.message}` });
      graph.modules.set(filename, emptyModel(filename));
      continue;
    }
    const imports = topLevelRelativeImports(asts);
    for (const specifier of imports) {
      const target = resolveModulePath(filename, specifier, hasCodePath);
      if (!target) continue;
      let importers = reverseImporters.get(target);
      if (!importers) {
        importers = new Set();
        reverseImporters.set(target, importers);
      }
      importers.add(filename);
    }
    const seedMask = SEED_HINT_RE.test(source) ? classifySeedInAst(asts) : 0;
    if (seedMask !== 0) {
      graph.modules.set(filename, compileAsts(filename, asts, graph));
      // No Babel objects escape compileAsts(). Drop traversal caches before the next file.
      traverse.cache.clear();
      for (const specifier of imports) forwardQueue.push([filename, specifier]);
      if ((seedMask & SEED_FACTORY) !== 0) {
        factoryVisited.add(filename);
        factoryReverseQueue.push(filename);
      }
    } else {
      pending.set(filename, { source, imports });
    }
    if (globalThis.gc && process.memoryUsage().heapUsed > 256 * 1024 * 1024) globalThis.gc();
  }

  // Pass 2: traverse non-seed files reachable either:
  // - forward via relative imports/re-exports from any seed file, or
  // - backward via importers of a factory-seed module (catches aliased barrel
  //   re-exports of defineTool/registerTool across arbitrary hop counts).
  function compilePending(target) {
    const entry = pending.get(target);
    if (!entry) return;
    pending.delete(target);
    const asts = parseSource(entry.source, target);
    graph.modules.set(target, compileAsts(target, asts, graph));
    traverse.cache.clear();
    for (const next of entry.imports) forwardQueue.push([target, next]);
    if (globalThis.gc && process.memoryUsage().heapUsed > 256 * 1024 * 1024) globalThis.gc();
  }

  while (forwardQueue.length > 0 || factoryReverseQueue.length > 0) {
    while (forwardQueue.length > 0) {
      const [owner, specifier] = forwardQueue.pop();
      const target = resolveModulePath(owner, specifier, hasCodePath);
      if (target && pending.has(target)) compilePending(target);
    }
    while (factoryReverseQueue.length > 0) {
      const sourceMod = factoryReverseQueue.pop();
      const importers = reverseImporters.get(sourceMod);
      if (!importers) continue;
      for (const importer of importers) {
        if (factoryVisited.has(importer)) continue;
        factoryVisited.add(importer);
        if (pending.has(importer)) compilePending(importer);
        factoryReverseQueue.push(importer);
      }
    }
  }

  for (const filename of pending.keys()) {
    graph.modules.set(filename, emptyModel(filename));
  }
  return graph;
}
