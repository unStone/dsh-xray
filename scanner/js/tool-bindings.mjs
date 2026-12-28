import { resolveModulePath } from './paths.mjs';

export const CONTEXT = 1;
export const TOOLS = 2;
export const REGISTER = 4;
export const FACTORY = 8;
export const UNKNOWN = 16;

const FACTORY_PACKAGE_RE = /^(@deepseek-ai\/|@dsh\/|cordis$)/;
const FACTORY_NAMES = new Set(['defineTool', 'registerTool']);

function isFactoryImport(source, name) {
  return FACTORY_PACKAGE_RE.test(source) && FACTORY_NAMES.has(name);
}

export class Bindings {
  constructor(graph) {
    this.graph = graph;
    this.roles = new Map();
    this.changed = false;
    this._moduleCache = new Map();
    this._targetCache = new Map();
    this._constRoleCache = new Map();
    this._hasModule = candidate => this.graph.modules.has(candidate);
  }

  moduleFor(filename, specifier) {
    if (!specifier || !specifier.startsWith('.')) return null;
    const key = `${filename}\0${specifier}`;
    if (this._moduleCache.has(key)) return this._moduleCache.get(key);
    const resolved = resolveModulePath(filename, specifier, this._hasModule);
    const mod = resolved ? this.graph.modules.get(resolved) : null;
    this._moduleCache.set(key, mod);
    return mod;
  }

  resolveExport(mod, name, visited = new Set()) {
    if (!mod || !name) return null;
    const key = `${mod.filename}\0${name}`;
    if (visited.has(key)) return null;
    visited.add(key);
    if (mod.exports.has(name)) return mod.exports.get(name);
    if (name !== 'default' && mod.exportAll?.length) {
      for (const specifier of mod.exportAll) {
        const next = this.moduleFor(mod.filename, specifier);
        const found = this.resolveExport(next, name, visited);
        if (found) return found;
      }
    }
    return null;
  }

  bind(pattern, role) {
    if (!pattern) return;
    if (pattern.type === 'binding' && pattern.id != null) {
      const value = role || (this.roles.has(pattern.id) ? UNKNOWN : 0);
      const merged = (this.roles.get(pattern.id) ?? 0) | value;
      if (merged && merged !== this.roles.get(pattern.id)) {
        this.roles.set(pattern.id, merged);
        this._constRoleCache.clear();
        this.changed = true;
      }
    }
    if (pattern.type === 'object') for (const entry of pattern.properties) {
      const value = entry.key === 'tools' && role === CONTEXT ? TOOLS
        : entry.key === 'register' && role === TOOLS ? REGISTER
          : entry.key == null && [CONTEXT, TOOLS].includes(role) ? UNKNOWN : 0;
      this.bind(entry.value, value);
    }
  }

  role(value, seen = new Set(), position = value?.position) {
    const state = { localMemos: new Map(), cycleHit: false, touchedViolation: false };
    return this._role(value, seen, position, state);
  }

  _role(value, seen, position, state) {
    if (!value) return 0;
    const pos = position ?? value.position;
    if (value.type === 'reexport') {
      if (isFactoryImport(value.source, value.name)) return FACTORY;
      const key = `reexport:${value.owner}\0${value.source}\0${value.name}`;
      if (seen.has(key)) {
        state.cycleHit = true;
        return 0;
      }
      const mod = this.moduleFor(value.owner, value.source);
      if (!mod) return 0;
      seen.add(key);
      try {
        return this._role(this.resolveExport(mod, value.name), seen, pos, state);
      } finally {
        seen.delete(key);
      }
    }
    if (value.type === 'identifier') {
      if (value.id == null) return 0;
      if (seen.has(value.id)) {
        state.cycleHit = true;
        return 0;
      }
      if (this._constRoleCache.has(value.id)) return this._constRoleCache.get(value.id);
      const binding = this.graph.bindings[value.id];
      const hasViolations = binding.violations.length > 0;
      let localMemo = state.localMemos.get(pos);
      if (!localMemo) {
        localMemo = new Map();
        state.localMemos.set(pos, localMemo);
      }
      const memoKey = hasViolations ? `${value.id}:${value.fn}` : value.id;
      if (localMemo.has(memoKey)) return localMemo.get(memoKey);

      if (hasViolations) {
        state.touchedViolation = true;
        if (binding.violations.some(v => v.position <= pos || v.fn !== value.fn)) {
          localMemo.set(memoKey, UNKNOWN);
          return UNKNOWN;
        }
      }
      const assigned = this.roles.get(value.id);
      if (assigned) {
        const res = [CONTEXT, TOOLS, REGISTER, FACTORY].includes(assigned) ? assigned : UNKNOWN;
        localMemo.set(memoKey, res);
        if (!hasViolations) this._constRoleCache.set(value.id, res);
        return res;
      }
      if (binding.imported) {
        if (isFactoryImport(binding.imported.source, binding.imported.name)) {
          localMemo.set(memoKey, FACTORY);
          if (!hasViolations) this._constRoleCache.set(value.id, FACTORY);
          return FACTORY;
        }
        if (!binding.imported.namespace && binding.imported.source.startsWith('.')) {
          const mod = this.moduleFor(binding.imported.owner, binding.imported.source);
          const exported = this.resolveExport(mod, binding.imported.name);
          if (exported) {
            seen.add(value.id);
            const prevCycle = state.cycleHit;
            const prevViolation = state.touchedViolation;
            state.cycleHit = false;
            state.touchedViolation = false;
            let raw;
            try {
              raw = this._role(exported, seen, pos, state);
            } finally {
              seen.delete(value.id);
            }
            const res = raw === FACTORY ? FACTORY : 0;
            const subCycle = state.cycleHit;
            const subViolation = state.touchedViolation || hasViolations;
            state.cycleHit = prevCycle || subCycle;
            state.touchedViolation = prevViolation || subViolation;
            if (!subCycle) {
              localMemo.set(memoKey, res);
              if (!subViolation) this._constRoleCache.set(value.id, res);
            }
            return res;
          }
        }
      }

      seen.add(value.id);
      const prevCycle = state.cycleHit;
      const prevViolation = state.touchedViolation;
      state.cycleHit = false;
      state.touchedViolation = false;
      let res;
      try {
        res = this._role(binding.init, seen, pos, state);
      } finally {
        seen.delete(value.id);
      }
      const subCycle = state.cycleHit;
      const subViolation = state.touchedViolation || hasViolations;
      state.cycleHit = prevCycle || subCycle;
      state.touchedViolation = prevViolation || subViolation;
      if (!subCycle) {
        localMemo.set(memoKey, res);
        if (!subViolation) this._constRoleCache.set(value.id, res);
      }
      return res;
    }
    if (value.type === 'member') {
      if (value.object?.type === 'identifier' && value.object.id != null && value.key) {
        const binding = this.graph.bindings[value.object.id];
        if (binding.imported?.namespace && binding.imported.source.startsWith('.')) {
          const mod = this.moduleFor(binding.imported.owner, binding.imported.source);
          const exported = this.resolveExport(mod, value.key);
          if (exported && this._role(exported, seen, pos, state) === FACTORY) return FACTORY;
        }
      }
      const parent = this._role(value.object, seen, pos, state);
      if (parent === UNKNOWN || (parent === CONTEXT && !value.key)) return UNKNOWN;
      if (parent === CONTEXT && value.key === 'tools') return TOOLS;
      if (parent === TOOLS && value.key === 'register') return REGISTER;
    }
    if (value.type === 'unknown-projection') return this._role(value.object, seen, pos, state) ? UNKNOWN : 0;
    if (value.type === 'call') {
      const callee = value.callee;
      if (callee?.type === 'member' && callee.key === 'get' && this._role(callee.object, seen, pos, state) === CONTEXT) {
        if (value.args[0]?.type === 'string' && value.args[0].value === 'tools') return TOOLS;
        if (value.args[0]?.type !== 'string') return UNKNOWN;
      }
      if (callee?.type === 'member' && callee.key === 'bind' &&
          this._role(callee.object, seen, pos, state) === REGISTER &&
          this._role(value.args[0], seen, pos, state) === TOOLS) return REGISTER;
    }
    if (value.type === 'choice') {
      const left = this._role(value.left, seen, pos, state);
      const right = this._role(value.right, seen, pos, state);
      return left === right ? left : left || right ? UNKNOWN : 0;
    }
    return 0;
  }

  importedTarget(owner, source, name, seen, state) {
    const mod = this.moduleFor(owner, source);
    return this._target(this.resolveExport(mod, name), seen, state);
  }

  target(value, seen = new Set()) {
    return this._target(value, seen, { cycleHit: false });
  }

  _target(value, seen, state) {
    if (!value) return null;
    if (value.type === 'function') return value.id;
    if (value.type === 'reexport') {
      const key = `reexport:${value.owner}\0${value.source}\0${value.name}`;
      if (seen.has(key)) {
        state.cycleHit = true;
        return null;
      }
      seen.add(key);
      try {
        return this.importedTarget(value.owner, value.source, value.name, seen, state);
      } finally {
        seen.delete(key);
      }
    }
    if (value.type === 'identifier') {
      if (value.id == null) return null;
      if (this._targetCache.has(value.id)) return this._targetCache.get(value.id);
      if (seen.has(value.id)) {
        state.cycleHit = true;
        return null;
      }
      const binding = this.graph.bindings[value.id];
      if (!binding.constant) {
        this._targetCache.set(value.id, null);
        return null;
      }
      seen.add(value.id);
      const prevCycle = state.cycleHit;
      state.cycleHit = false;
      let res;
      try {
        if (binding.imported && !binding.imported.namespace) {
          res = this.importedTarget(binding.imported.owner, binding.imported.source, binding.imported.name, seen, state);
        } else {
          res = this._target(binding.init, seen, state);
        }
      } finally {
        seen.delete(value.id);
      }
      const subCycle = state.cycleHit;
      state.cycleHit = prevCycle || subCycle;
      if (!subCycle) this._targetCache.set(value.id, res);
      return res;
    }
    if (value.type === 'member' && value.object?.type === 'identifier' && value.object.id != null) {
      const binding = this.graph.bindings[value.object.id];
      if (binding.imported?.namespace) {
        return this.importedTarget(binding.imported.owner, binding.imported.source, value.key, seen, state);
      }
      if (binding.imported && !binding.imported.namespace) {
        const mod = this.moduleFor(binding.imported.owner, binding.imported.source);
        const exported = this.resolveExport(mod, binding.imported.name);
        if (exported?.type === 'reexport-namespace') {
          return this.importedTarget(exported.owner, exported.source, value.key, seen, state);
        }
      }
    }
    return null;
  }
}
