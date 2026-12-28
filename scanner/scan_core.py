"""dsh-xray core: static capability analysis for dsh plugins.

Input: a file map {relative_path: text} for one repository.
Output: a capability card (dict) — what the plugin declares vs what its code does.

This is transparency tooling, not a malice detector. Every flag carries evidence
(file:line) so authors and users can verify or dispute it.
"""
import json
import re

import analysis
from archive_input import CODE_EXT, DEV_DIR_RE, DEV_FILE_RE, VENDOR_DIR_RE

# Build output and vendored trees carry inlined dependencies. Flagging a plugin
# for eval() that its bundler pulled in from schemastery — an official dsh
# package — attributes someone else's code to its author. (Patterns live in
# archive_input.py so archive budgeting and static classification never drift.)

# Development tooling the published package does not contain never runs inside
# anyone's agent. Demoting it takes two independent proofs, because either one
# alone gets this wrong: a directory name alone would hide the `scripts/**/*.mjs`
# a plugin genuinely ships, and package membership alone would hide a TypeScript
# plugin whose `src/` is excluded from `files` in favour of the `lib/` it
# compiles into -- which the vendor rule above already declines to count.
# So a file is tooling only when it sits at a tooling root *and* an explicit
# `files` allowlist proves the package does not contain it.
TOOLING_ROOT_RE = re.compile(r"^(scripts?|tools?|tooling|benchmarks?|bench|ci|\.ci)/")
TOOLING_FILE_RE = re.compile(
    r"^(?:[\w.-]+\.config"
    r"|build|esbuild|rollup|vite|vitest|tsup|webpack|gulpfile|gruntfile)\.(?:m?[jt]s|cjs)$", re.I)

LINE_COMMENT_RE = re.compile(r"(?<![:\w])//[^\n]*")
BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)


def _blank_block_comment(match):
    newlines = match.group(0).count('\n')
    return ' ' + '\n' * newlines + ' ' if newlines else ' '


def strip_comments(text):
    """Blank out comments, preserving newlines so reported line numbers hold.

    A mention of child_process in a doc comment is not a call to it.
    """
    if '/*' in text:
        text = BLOCK_COMMENT_RE.sub(_blank_block_comment, text)
    if '//' in text:
        text = LINE_COMMENT_RE.sub(' ', text)
    return text

URL_RE = re.compile(r"https?://([a-zA-Z0-9][a-zA-Z0-9.-]*\.[a-zA-Z]{2,})")
INJECT_RE = re.compile(
    r"(?:(?:export\s+const\s+inject|['\"]?inject['\"]?)\s*[:=]"
    r"|\bctx\.inject\s*\()"
    r"\s*(\[[^\]]{0,400}\]|\{[^}]{0,400}\})",
    re.S,
)
INJECT_OBJ_SECTION_RE = re.compile(r"\b(?:required|optional)\s*:\s*(\[[^\]]{0,400}\])", re.S)
IDENT_QUOTED_RE = re.compile(r"['\"]([a-zA-Z][a-zA-Z0-9_-]{1,40})['\"]")
HOOK_RE = re.compile(r"ctx\.on\s*\(\s*['\"]([^'\"]+)['\"]")
ENV_RE = re.compile(
    r"process\.env(?:\.([A-Za-z_][A-Za-z_0-9]*)|\[\s*['\"]([A-Za-z_][A-Za-z_0-9]*)['\"]\s*\])"
)
APPLY_RE = re.compile(r"export\s+(?:function|const)\s+apply\b|\bapply\s*\(\s*ctx\b")

# Raw-field schema version. scan_files() stamps it after collection; the pipeline
# refuses to reuse a cached card collected under a different version, because
# fields added or split since then cannot be reconstructed without a rescan.
COLLECT_VERSION = 6

# A diagnostic may carry the literal `node:internal/child_process` in a string
# or regex without ever importing the module. Execution needs an import-shaped
# reference or a call; a bare mention is reported separately as `exec_ref`.
CP_IMPORT = (
    r"(?:\bfrom\s*['\"](?:node:)?child_process['\"]"
    r"|\b(?:import|require)\s*\(\s*['\"](?:node:)?child_process['\"]\s*\)"
    r"|\bimport\s*['\"](?:node:)?child_process['\"])"
)
CP_REF_RE = re.compile(r"child_process")

BEHAVIOR_RES = {
    'exec': re.compile(CP_IMPORT + r"|execSync|spawnSync|execFileSync|\bexecFile\s*\(|\bexeca\b|\bspawn\s*\(|\bBun\.spawn\s*\("),
    'eval': re.compile(r"\beval\s*\(|new\s+Function\s*\(|\b(?:runInNewContext|runInThisContext|compileFunction)\s*\("),
    'base64_decode': re.compile(r"\batob\s*\(|Buffer\.from\s*\([^)]{1,120}['\"]base64['\"]"),
    'net_server': re.compile(r"createServer\s*\(|\.listen\s*\(\s*\d"),
    'fs_write': re.compile(r"writeFileSync|writeFile\s*\(|appendFile|createWriteStream|\brmSync\b|\bunlinkSync\b"),
    'dyn_import': re.compile(r"(?<![.\w])import\s*\(\s*[^'\"\s)]"),
}
# Exact literal substrings required by every branch of each BEHAVIOR_RES regex.
# Python's re engine only uses its fast C prefix scan for patterns starting with
# a single literal; pre-checking these substrings skips non-matching files ~300x faster.
BEHAVIOR_HINTS = {
    'exec': ('child_process', 'exec', 'spawn'),
    'eval': ('eval', 'Function', 'runIn'),
    'base64_decode': ('atob', 'base64'),
    'net_server': ('createServer', '.listen'),
    'fs_write': ('writeFile', 'appendFile', 'createWriteStream', 'rmSync', 'unlinkSync'),
    'dyn_import': ('import',),
}
# Leading literal `import` enables C prefix scan even on files that have static imports.
_DYN_IMPORT_FAST_RE = re.compile(r"import\s*\(\s*[^'\"\s)]")


def _extract_injects(text):
    if 'inject' not in text:
        return []
    names = []
    for m in INJECT_RE.finditer(text):
        raw = m.group(1)
        if raw.startswith('{'):
            for section in INJECT_OBJ_SECTION_RE.finditer(raw):
                names.extend(IDENT_QUOTED_RE.findall(section.group(1)))
        else:
            names.extend(IDENT_QUOTED_RE.findall(raw))
    return names

TOKEN_ENV_RE = re.compile(r"KEY|TOKEN|SECRET|PASS|CRED|AUTH|COOKIE", re.I)
POWERFUL_SERVICES = {'subprocess', 'apiProxy', 'systemPrompt', 'sandbox', 'webServer', 'approval'}
POWERFUL_HOOKS = {'system-prompt/assemble', 'api/gate', 'tools/pre-execute', 'llm/request'}
BENIGN_DOMAINS = {
    'www.w3.org', 'schemas.xmlsoap.org', 'json-schema.org', 'registry.npmjs.org',
    'github.com', 'raw.githubusercontent.com', 'img.shields.io', 'shields.io',
    'example.com', 'example.org', 'localhost', 'nodejs.org', 'developer.mozilla.org',
}
BENIGN_ENV = {'NODE_ENV', 'HOME', 'PATH', 'TZ', 'USER', 'SHELL', 'TERM', 'CI', 'PWD', 'TMPDIR', 'LANG'}


def zone_of(path):
    if DEV_DIR_RE.search(path) or DEV_FILE_RE.search(path):
        return 'dev'
    if VENDOR_DIR_RE.search(path):
        return 'vendor'
    return 'src'



def tooling_candidates(files):
    roots = {path[:-len('package.json')].rstrip('/') for path in files
             if path.rsplit('/', 1)[-1] == 'package.json' and zone_of(path) != 'dev'}
    candidates = {}
    for path in files:
        if not path.endswith(CODE_EXT) or zone_of(path) != 'src':
            continue
        owner = max((root for root in roots if not root or path.startswith(root + '/')),
                    key=len, default=None)
        if owner is None:
            continue
        relative = path[len(owner) + 1:] if owner else path
        if TOOLING_ROOT_RE.match(relative) or TOOLING_FILE_RE.match(relative):
            candidates.setdefault(owner, []).append(path)
    return [{'root': root, 'paths': sorted(paths)} for root, paths in sorted(candidates.items())]


def zone_of_file(path, tooling):
    return 'tool' if path in tooling else zone_of(path)


def _line(text, pos):
    return text.count('\n', 0, pos) + 1


def scan_files(files, entries=None, notes=None):
    """files: {path: text}. Returns the capability card."""
    card = {
        'manifest': None, 'pkg_name': None, 'deps': [], 'install_scripts': {},
        'injects': set(), 'hooks': set(), 'tool_regs': 0,
        'domains': {}, 'env': {},
        'behaviors': {k: {'src': 0, 'dev': 0, 'vendor': 0, 'tool': 0, 'evidence': [],
                          'vendor_evidence': [], 'tool_evidence': []} for k in BEHAVIOR_RES},
        'has_apply': False, 'files_scanned': 0, 'has_skill_md': False,
        'has_bundle': False, 'has_client': False,
        'cp_refs': 0, 'cp_ref_evidence': [],
        'tool_env': {},
        # Capability surface found in code that does not reach a runtime --
        # test/example/docs trees, and tooling the package excludes. Tracked
        # apart from the runtime surface: it never classifies the repo or raises
        # the level, but hiding real code in a directory named examples/ must
        # stay visible on the card, so it is reported instead of skipped.
        'dev_injects': set(), 'dev_hooks': set(), 'dev_tool_regs': 0,
        'dev_has_apply': False, 'dev_manifests': [],
        'collect': COLLECT_VERSION,
        'tool_reg_evidence': [], 'dev_tool_reg_evidence': [],
    }
    parsed = analysis.analyze(files, tooling_candidates(files), entries,
                              [path for path in files if zone_of(path) == 'dev'])
    tooling = set(parsed['tooling'])
    diagnostics = [item for item in parsed['diagnostics']
                   if item.get('origin') != 'dev' and zone_of_file(item['path'], tooling) not in ('dev', 'tool')]
    card['tool_reg_analysis'] = {
        'status': 'partial' if diagnostics or notes else 'complete',
        'diagnostics': diagnostics, 'notes': notes or [],
    }
    for evidence in parsed['registrations']:
        zone = zone_of_file(evidence['path'], tooling)
        field = ('dev_tool_reg_evidence' if zone in ('dev', 'tool') or evidence.get('origin') == 'dev'
                 else 'tool_reg_evidence')
        card[field].append(evidence)
    card['tool_regs'] = len(card['tool_reg_evidence'])
    card['dev_tool_regs'] = len(card['dev_tool_reg_evidence'])

    # Shallowest paths first: in a monorepo the plugin's own root package.json
    # wins, so the reported manifest is deterministic rather than tar-order luck.
    for path, text in sorted(files.items(), key=lambda kv: (kv[0].count('/'), kv[0])):
        base = path.rsplit('/', 1)[-1]
        if base == 'package.json':
            try:
                data = json.loads(text)
            except json.JSONDecodeError as error:
                if zone_of(path) == 'dev':
                    continue
                raise ValueError(f'{path}: invalid package.json: {error}') from error
            if not isinstance(data, dict):
                if zone_of(path) == 'dev':
                    continue
                raise ValueError(f'{path}: package.json must contain an object')
            if zone_of(path) == 'dev':
                # A fixture or example manifest is evidence about development,
                # not the installable surface: it must not classify the repo,
                # feed deps, or flag install scripts. Recorded so the card can
                # still say "an installable-looking manifest sits in test/".
                m = next((data.get(k) for k in ('manifest', 'dsh')
                          if isinstance(data.get(k), dict)), None)
                if m is not None and len(card['dev_manifests']) < 5:
                    card['dev_manifests'].append(
                        {'path': path, 'bundle': isinstance(m.get('bundle'), dict)})
                continue
            if card['pkg_name'] is None:
                card['pkg_name'] = data.get('name')
            card['deps'].extend((data.get('dependencies') or {}).keys())
            card['deps'].extend((data.get('peerDependencies') or {}).keys())
            for k, v in (data.get('scripts') or {}).items():
                if k in ('preinstall', 'postinstall', 'install', 'prepare'):
                    card['install_scripts'][k] = str(v)[:200]
            for key in ('manifest', 'dsh'):
                m = data.get(key)
                if not isinstance(m, dict):
                    continue
                if card['manifest'] is None:
                    card['manifest'] = m
                if isinstance(m.get('bundle'), dict):
                    card['has_bundle'] = True
                if isinstance(m.get('client'), dict):
                    card['has_client'] = True
            continue
        if base.upper() == 'SKILL.MD':
            card['has_skill_md'] = True
        if not path.endswith(CODE_EXT):
            continue

        card['files_scanned'] += 1
        zone = zone_of_file(path, tooling)
        text = strip_comments(text)
        # Code that does not reach a user's runtime -- fixtures, examples, and
        # tooling the package excludes -- is recorded apart from the surface it
        # would otherwise claim.
        if zone in ('dev', 'tool'):
            if 'apply' in text and APPLY_RE.search(text):
                card['dev_has_apply'] = True
            if 'inject' in text:
                card['dev_injects'].update(_extract_injects(text))
            if 'ctx.on' in text:
                for m in HOOK_RE.finditer(text):
                    card['dev_hooks'].add(m.group(1))
        else:
            if 'apply' in text and APPLY_RE.search(text):
                card['has_apply'] = True
            if 'inject' in text:
                card['injects'].update(_extract_injects(text))
            if 'ctx.on' in text:
                for m in HOOK_RE.finditer(text):
                    card['hooks'].add(m.group(1))
        if zone == 'src' and 'child_process' in text:
            # Mentions of child_process that the exec pattern did not claim:
            # string constants, regexes over stack traces — or an indirect
            # `require(name)` where only the string sits in the file.
            spans = [m.span() for m in BEHAVIOR_RES['exec'].finditer(text)]
            for m in CP_REF_RE.finditer(text):
                if not any(s <= m.start() < e for s, e in spans):
                    card['cp_refs'] += 1
                    if len(card['cp_ref_evidence']) < 3:
                        card['cp_ref_evidence'].append(f"{path}:{_line(text, m.start())}")
        if zone == 'tool':
            # Domains and env reads here describe a developer's machine, not the
            # plugin's runtime. Credential-class names stay on the card anyway:
            # dropping them silently is exactly the kind of thing this project
            # exists to not do.
            if 'process.env' in text:
                for m in ENV_RE.finditer(text):
                    v = m.group(1) or m.group(2)
                    if v not in BENIGN_ENV:
                        card['tool_env'][v] = card['tool_env'].get(v, 0) + 1
        if zone not in ('dev', 'tool'):
            if 'http' in text:
                for m in URL_RE.finditer(text):
                    d = m.group(1).lower()
                    if d not in BENIGN_DOMAINS and not d.endswith(('.example', '.test', '.local', '.internal', '.invalid')):
                        card['domains'][d] = card['domains'].get(d, 0) + 1
            if 'process.env' in text:
                for m in ENV_RE.finditer(text):
                    v = m.group(1) or m.group(2)
                    if v not in BENIGN_ENV:
                        card['env'][v] = card['env'].get(v, 0) + 1
        for key, pat in BEHAVIOR_RES.items():
            if not any(hint in text for hint in BEHAVIOR_HINTS[key]):
                continue
            b = card['behaviors'][key]
            if key == 'dyn_import':
                for m in _DYN_IMPORT_FAST_RE.finditer(text):
                    pos = m.start()
                    if pos > 0 and (text[pos - 1] == '.' or text[pos - 1] == '_' or text[pos - 1].isalnum()):
                        continue
                    b[zone] += 1
                    if zone == 'src' and len(b['evidence']) < 5:
                        b['evidence'].append(f"{path}:{_line(text, pos)}")
                    elif zone == 'vendor' and len(b['vendor_evidence']) < 3:
                        b['vendor_evidence'].append(f"{path}:{_line(text, pos)}")
                    elif zone == 'tool' and len(b['tool_evidence']) < 3:
                        b['tool_evidence'].append(f"{path}:{_line(text, pos)}")
                continue
            for m in pat.finditer(text):
                b[zone] += 1
                if zone == 'src' and len(b['evidence']) < 5:
                    b['evidence'].append(f"{path}:{_line(text, m.start())}")
                elif zone == 'vendor' and len(b['vendor_evidence']) < 3:
                    b['vendor_evidence'].append(f"{path}:{_line(text, m.start())}")
                elif zone == 'tool' and len(b['tool_evidence']) < 3:
                    b['tool_evidence'].append(f"{path}:{_line(text, m.start())}")

    return finalize(card)


def classify(card):
    """How a repository actually connects to dsh.

    Carrying the `dsh-plugin` topic says nothing on its own — anyone can add a
    topic. What makes a repository installable via `dsh plugin add` is a
    `dsh.bundle` manifest; declaring only `dsh.client` does not.
    """
    if card.get('has_bundle'):
        return 'plugin'
    if card.get('has_client'):
        return 'client-only'
    if card.get('has_skill_md'):
        return 'skill'
    if any(str(d).startswith('@deepseek-ai/') or d == 'cordis' for d in (card.get('deps') or [])):
        return 'library'
    if card.get('has_apply') and (card.get('hooks') or card.get('tool_regs')):
        return 'code-only'
    return 'unrelated'


def finalize(card):
    """Derive type, flags and level from the collected raw fields.

    Idempotent over a JSON round-trip: the pipeline re-runs it on cached cards
    so a rule change reaches unchanged repositories on the next scan instead of
    being trapped inside the cache.
    """
    card['injects'] = sorted(card['injects'])
    card['hooks'] = sorted(card['hooks'])
    card['dev_injects'] = sorted(card.get('dev_injects', []))
    card['dev_hooks'] = sorted(card.get('dev_hooks', []))
    card['type'] = classify(card)

    flags = []

    def flag(fid, evidence):
        flags.append({'id': fid, 'evidence': evidence})

    manifest = card['manifest'] or {}
    if isinstance(manifest.get('bundle'), dict) and manifest['bundle'].get('patch'):
        flag('runtime_patch', str(manifest['bundle']['patch']))
    hard_install = {k: v for k, v in card['install_scripts'].items() if k != 'prepare'}
    if hard_install:
        flag('install_script', '; '.join(f"{k}: {v}" for k, v in hard_install.items())[:200])
    pw_srv = sorted(set(card['injects']) & POWERFUL_SERVICES)
    pw_hook = sorted(set(card['hooks']) & POWERFUL_HOOKS)
    if 'systemPrompt' in pw_srv or 'system-prompt/assemble' in pw_hook:
        flag('prompt_surface', ', '.join(pw_srv + pw_hook))
    if 'apiProxy' in pw_srv or 'api/gate' in pw_hook or 'llm/request' in pw_hook:
        flag('api_intercept', ', '.join(pw_srv + pw_hook))
    if 'subprocess' in pw_srv:
        flag('subprocess_service', 'inject: subprocess')
    if 'tools/pre-execute' in pw_hook:
        flag('tool_gate', 'hook: tools/pre-execute')
    for key in ('exec', 'eval', 'base64_decode', 'net_server'):
        b = card['behaviors'][key]
        if b['src']:
            flag(key, f"×{b['src']} in authored code, e.g. {', '.join(b['evidence'][:2])}")
            continue
        if b['vendor']:
            # Present, but in bundled output — reported without counting toward
            # the level, since it is not the author's code.
            flag(f'{key}_bundled',
                 f"×{b['vendor']} in build output only, e.g. {', '.join(b['vendor_evidence'][:2])}")
        if b.get('tool'):
            # Present, but in a file the package's own `files` allowlist keeps
            # out of the tarball — stated, and not counted, because installing
            # the plugin never puts it on disk.
            flag(f'{key}_tooling',
                 f"×{b['tool']} in development tooling the package does not ship, "
                 f"e.g. {', '.join(b.get('tool_evidence', [])[:2])}")
    if card.get('cp_refs') and not card['behaviors']['exec']['src']:
        # Transparency for what the tightened exec pattern no longer counts:
        # the string is in the file, the import is not. Not in the risky set.
        flag('exec_ref',
             f"mentions child_process ×{card['cp_refs']} without importing it, "
             f"e.g. {', '.join(card['cp_ref_evidence'][:2])}")
    token_env = sorted(v for v in card['env'] if TOKEN_ENV_RE.search(v))
    if token_env:
        flag('token_env', ', '.join(token_env[:6]))
    tool_token_env = sorted(v for v in (card.get('tool_env') or {})
                            if TOKEN_ENV_RE.search(v) and v not in card['env'])
    if tool_token_env:
        flag('token_env_tooling',
             'in development tooling the package does not ship: ' + ', '.join(tool_token_env[:6]))
    if card['type'] in ('code-only', 'library') and (card['injects'] or card['tool_regs']):
        flag('no_manifest', f"uses {len(card['injects'])} services, {card['tool_regs']} tool regs, no manifest")
    # Dev-zone findings never count toward the level, but they stay on the
    # card: a powerful service wired up only under examples/ is exactly the
    # kind of thing a reader should get to see and dispute.
    src_pw = set(pw_srv) | set(pw_hook)
    dev_pw = sorted(((set(card.get('dev_injects', [])) & POWERFUL_SERVICES)
                     | (set(card.get('dev_hooks', [])) & POWERFUL_HOOKS)) - src_pw)
    if dev_pw:
        flag('dev_surface', 'in code that does not ship: ' + ', '.join(dev_pw))
    fixture_bundles = [d['path'] for d in card.get('dev_manifests', []) if d.get('bundle')]
    if fixture_bundles and card['type'] != 'plugin':
        flag('dev_manifest',
             'installable-looking manifest in fixtures only: ' + ', '.join(fixture_bundles[:3]))

    ids = {f['id'] for f in flags}
    powerful = ids & {'runtime_patch', 'prompt_surface', 'api_intercept', 'subprocess_service'}
    risky = ids & {'exec', 'eval', 'base64_decode', 'token_env', 'install_script', 'net_server'}
    if powerful and risky:
        level = 3
    elif powerful or risky:
        level = 2
    elif card['tool_regs'] or card['injects'] or card['domains']:
        level = 1
    else:
        level = 0

    card['flags'] = flags
    card['level'] = level
    return card
