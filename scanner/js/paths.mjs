import { posix } from 'node:path';

export function validatePath(path) {
  if (typeof path !== 'string' || !path || path.includes('\\') || path.includes('\0') ||
      posix.isAbsolute(path) || /^[A-Za-z]:/.test(path) ||
      path.split('/').some(p => !p || p === '.' || p === '..')) {
    throw new Error(`Invalid repository path: ${JSON.stringify(path)}`);
  }
}

const MODULE_EXTENSIONS = ['.js', '.mjs', '.cjs', '.ts', '.tsx', '.vue', '.svelte'];
const MODULE_INDEXES = ['index.js', 'index.mjs', 'index.ts', 'index.tsx'];

export function resolveModulePath(filename, specifier, hasPath) {
  if (!specifier || !specifier.startsWith('.')) return null;
  const base = posix.normalize(posix.join(posix.dirname(filename), specifier));
  if (hasPath(base)) return base;
  for (const ext of MODULE_EXTENSIONS) {
    const candidate = `${base}${ext}`;
    if (hasPath(candidate)) return candidate;
  }
  for (const idx of MODULE_INDEXES) {
    const candidate = `${base}/${idx}`;
    if (hasPath(candidate)) return candidate;
  }
  if (/\.[mc]?js$/.test(base)) {
    const tsCandidate = base.replace(/\.[mc]?js$/, '.ts');
    if (hasPath(tsCandidate)) return tsCandidate;
    const tsxCandidate = base.replace(/\.[mc]?js$/, '.tsx');
    if (hasPath(tsxCandidate)) return tsxCandidate;
  }
  return null;
}
