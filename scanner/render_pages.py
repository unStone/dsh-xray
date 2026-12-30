#!/usr/bin/env python3
"""Generate one crawlable HTML page per plugin, plus sitemap.xml and robots.txt.

Pages follow the layered detail layout (l-detail-layered): plain-language
capability summary at the top, followed by collapsible file:line source code
evidence for engineers and one-click badge copy.
"""
import datetime
import html
import json
import os
import pathlib
import subprocess

import aliases

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / 'docs'
OUT = DOCS / 'p'
SITE = 'https://unstone.github.io/dsh-xray'
FAVICON = ("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E"
           "%3Crect width='32' height='32' rx='7' fill='%23141414'/%3E"
           "%3Ccircle cx='16' cy='16' r='6' fill='none' stroke='%23ffffff' stroke-width='2.5'/%3E"
           "%3Ccircle cx='16' cy='16' r='2' fill='%23ffffff'/%3E%3C/svg%3E")

FLAG_TEXT = {
    'runtime_patch': ('Patches core runtime', 'Modifies DeepSeek Harness runtime files when loaded.'),
    'prompt_surface': ('Rewrites system prompt', 'Can alter instructions sent to the model.'),
    'api_intercept': ('Intercepts API traffic', 'Sits between you and model API requests.'),
    'subprocess_service': ('Spawns subprocesses', 'Can launch background commands or processes.'),
    'tool_gate': ('Controls tool execution', 'Can intercept or gate other agent tools.'),
    'exec': ('Runs system commands', 'Executes shell or system commands from shipped code.'),
    'eval': ('Runs dynamic code', 'Uses eval or new Function in shipped code.'),
    'base64_decode': ('Decodes base64 payloads', 'Decodes base64 strings in shipped code.'),
    'net_server': ('Starts a network server', 'Opens a local HTTP or network listener.'),
    'token_env': ('Reads credentials', 'Reads API keys, tokens, or password-class env vars.'),
    'install_script': ('Runs install script', 'Executes code automatically during installation.'),
    'no_manifest': ('Missing manifest', 'Ships no dsh plugin manifest.'),
    'exec_ref': ('Mentions child_process', 'References child_process without importing it.'),
    'dev_surface': ('Test/example surface only', 'Powerful capability appears only in test or example files.'),
    'dev_manifest': ('Fixture manifest only', 'Installable-looking manifest exists only in test fixtures.'),
    'exec_bundled': ('Runs commands (build output)', 'Command execution appears inside bundled build files.'),
    'eval_bundled': ('Dynamic code (build output)', 'eval appears inside bundled build files.'),
    'base64_decode_bundled': ('Base64 decode (build output)', 'Base64 decoding appears inside bundled build files.'),
    'net_server_bundled': ('Network server (build output)', 'Network listener appears inside bundled build files.'),
    'exec_tooling': ('Dev script commands', 'Command execution appears only in unshipped dev scripts.'),
    'eval_tooling': ('Dev script eval', 'eval appears only in unshipped dev scripts.'),
    'base64_decode_tooling': ('Dev script base64', 'Base64 decoding appears only in unshipped dev scripts.'),
    'net_server_tooling': ('Dev script server', 'Network server appears only in unshipped dev scripts.'),
    'token_env_tooling': ('Dev script credentials', 'Credential env reads appear only in unshipped dev scripts.'),
}
LEVEL_DESC = {
    3: 'powerful capability combined with sensitive behavior',
    2: 'one powerful capability or sensitive behavior',
    1: 'ordinary capability surface',
    0: 'no notable capability surface',
}

TYPE_TEXT = {
    'plugin': 'Installable plugin — declares a dsh.bundle manifest',
    'client-only': 'Not installable — declares only dsh.client, which dsh plugin add cannot install',
    'skill': 'A skill, not an installable plugin — ships SKILL.md with no plugin manifest',
    'library': 'Not a plugin — depends on dsh packages but declares no plugin manifest',
    'code-only': 'Not installable — has plugin code but no manifest to install it by',
    'unrelated': 'No dsh integration found — carries the dsh-plugin topic without connecting to dsh',
}


def esc(s):
    if not s:
        return ''
    return html.escape(str(s), quote=True)


def write_if_changed(path, text):
    data = text.encode('utf-8')
    try:
        if path.read_bytes() == data:
            return False
    except FileNotFoundError:
        pass
    path.write_bytes(data)
    return True


def star_bucket(n):
    """Display stars coarsely so daily star drift does not churn 40k pages."""
    if n >= 10000:
        return f'{n // 1000}k+'
    if n >= 1000:
        return f'{n / 1000:.1f}k'
    for edge in (500, 100, 50, 10, 5, 1):
        if n >= edge:
            return f'{edge}+'
    return '0'


def tier_meta(lvl):
    if lvl < 0:
        return ('tier-unk', 'unk', 'Unscanned')
    if lvl >= 3:
        return ('tier-high', 'high', f'High permission (C{lvl})')
    if lvl == 2:
        return ('tier-warn', 'warn', f'Notice (C{lvl})')
    return ('tier-ok', 'ok', f'Low permission (C{lvl})')


def page(p):
    repo = p['repo']
    slug = repo.replace('/', '__')
    lvl = p['level']
    flags = p.get('flags') or []
    name = repo.split('/')[-1]
    tier_cls, dot_cls, tier_label = tier_meta(lvl)

    if lvl < 0:
        summary = f'{repo} has not been scanned yet.'
    else:
        bits = [FLAG_TEXT.get(f['id'], (f['id'], ''))[0].lower() for f in flags[:4]]
        summary = (f'{repo} is a DeepSeek Harness plugin rated C{lvl} — {LEVEL_DESC[lvl]}. '
                   + (f'Detected behaviors: {", ".join(bits)}.' if bits else
                      f'Scanning {p.get("files_scanned", 0)} code files found no runtime patch, '
                      'no prompt or API interception, no subprocess use, no credential reads, '
                      'and no install-time scripts.'))

    # Layer 1: plain-language capability summary cards
    if lvl < 0:
        plain_section = '<div class="plain-ok">Pending scan — check back after the next daily refresh.</div>'
    elif flags:
        cards = []
        seen_titles = set()
        for f in flags:
            title, detail_desc = FLAG_TEXT.get(f['id'], (f['id'], ''))
            if title in seen_titles:
                continue
            seen_titles.add(title)
            cards.append(
                f'<div class="plain-item"><strong>{esc(title)}</strong>'
                f'<span>{esc(detail_desc or f.get("evidence") or "")}</span></div>'
            )
            if len(cards) >= 6:
                break
        plain_section = (
            '<h2 class="detail-sec-title">What this plugin can do</h2>'
            f'<div class="plain-grid">{"".join(cards)}</div>'
        )
    else:
        plain_section = (
            '<h2 class="detail-sec-title">What this plugin can do</h2>'
            '<div class="plain-ok">No sensitive behavior detected in shipped code — '
            'does not patch the runtime, run system commands, or read credentials.</div>'
        )

    # Layer 2: collapsible source-code evidence for engineers
    rows = ''.join(
        f'<tr><td>{esc(FLAG_TEXT.get(f["id"], (f["id"],))[0])}</td>'
        f'<td><code class="flag-id">{esc(f["id"])}</code></td>'
        f'<td class="ev-path">{esc(f.get("evidence"))}</td></tr>'
        for f in flags)
    flags_table = (
        '<div class="table-wrap"><table class="ev-table">'
        '<thead><tr><th>Behavior</th><th>Flag</th><th>File : Line</th></tr></thead>'
        f'<tbody>{rows}</tbody></table></div>'
    ) if rows else '<p class="lede">No capability flags triggered.</p>'

    analysis = p.get('tool_reg_analysis') or {}
    tool_count = p.get('tool_regs', 0)
    tools = ''
    if lvl >= 0:
        text = (f'{tool_count} confirmed tool registration(s); static analysis is incomplete.'
                if analysis.get('status') == 'partial'
                else f'{tool_count} static tool registration(s) across {p.get("files_scanned", 0)} code files.')
        tools = f'<p class="lede">{esc(text)}</p>'
        findings = (p.get('tool_reg_evidence') or []) + (analysis.get('diagnostics') or [])
        if findings:
            tools += '<ul class="lede">' + ''.join(
                f'<li><code>{esc(e["path"])}:{e["line"]}</code> {esc(e["reason"])}</li>'
                for e in findings) + '</ul>'
        tools += ''.join(f'<p class="lede">{esc(note)}</p>' for note in analysis.get('notes') or [])

    def kv_block(items, title):
        if not items:
            return ''
        return (f'<div class="kv-group"><div class="kv-label">{title} ({len(items)})</div>'
                f'<div class="kv">{"".join(f"<span>{esc(i)}</span>" for i in items)}</div></div>')

    extras = (
        kv_block(p.get('injects') or [], 'Injected services')
        + kv_block(p.get('hooks') or [], 'Hooks')
        + kv_block(p.get('domains') or [], 'Outbound domains')
        + kv_block(p.get('env') or [], 'Environment variables')
    )
    freshness = ('<p class="lede">Refresh pending; showing the previous scan.</p>'
                 if p.get('refresh_status') == 'deferred' else '')

    badge_endpoint = f'https://img.shields.io/endpoint?url={SITE}/badge/{slug}.json'
    badge_md = f'[![dsh-xray]({badge_endpoint})]({SITE}/registry.html#{slug})'
    evidence_open = ' open' if flags else ''
    evidence_summary = f'Source code evidence ({len(flags)} finding(s))' if flags else 'Source code evidence (0 findings)'

    jsonld = json.dumps({
        '@context': 'https://schema.org',
        '@type': 'SoftwareApplication',
        'name': name,
        'identifier': repo,
        'applicationCategory': 'DeveloperApplication',
        'operatingSystem': 'Any',
        'description': summary,
        'codeRepository': f'https://github.com/{repo}',
        'url': f'{SITE}/p/{slug}.html',
    }, ensure_ascii=False)

    lvl_badge = ('unscanned' if lvl < 0 else f'C{lvl}')
    type_line = TYPE_TEXT.get(p.get('type'), '')

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(repo)} — capability card ({lvl_badge}) · dsh-xray</title>
<meta name="description" content="{esc(summary[:300])}">
<link rel="canonical" href="{SITE}/p/{slug}.html">
<link rel="icon" type="image/svg+xml" href="{FAVICON}">
<meta property="og:type" content="article">
<meta property="og:title" content="{esc(repo)} — dsh plugin capability card">
<meta property="og:description" content="{esc(summary[:300])}">
<meta property="og:url" content="{SITE}/p/{slug}.html">
<meta property="og:image" content="{SITE}/og.png">
<meta name="twitter:card" content="summary_large_image">
<link rel="stylesheet" href="../style.css">
<script type="application/ld+json">{jsonld}</script>
</head>
<body>
<div class="wrap narrow">
<nav class="nav">
  <a class="brand" href="../">dsh-xray</a>
  <div class="links">
    <a href="../">Check</a>
    <a href="../registry.html">All plugins</a>
    <a href="../levels.html">Levels</a>
    <a href="../report.html">Report</a>
    <a href="https://github.com/unStone/dsh-xray">GitHub</a>
  </div>
</nav>
<main>
  <div class="crumb"><a href="../">← Back to check</a> &nbsp;/&nbsp; {esc(repo)}</div>
  <div class="detail-page-head">
    <div>
      <h1>{esc(repo)}</h1>
      <p class="sub">{esc(p.get('description') or '')}</p>
      <p class="lede">★ {star_bucket(p.get('stars', 0))} ·
         <a href="https://github.com/{esc(repo)}" rel="nofollow ugc">GitHub source</a>
         · <a href="../registry.html#{esc(slug)}">Open in registry</a></p>
    </div>
    <span class="signal-badge {tier_cls}"><span class="dot {dot_cls}"></span>{esc(tier_label)}</span>
  </div>
  {freshness}
  {f'<p class="lede">{esc(type_line)}</p>' if type_line else ''}
  {plain_section}
  <details class="evidence-fold"{evidence_open}>
    <summary>{esc(evidence_summary)}</summary>
    {flags_table}
    {tools}
    {extras}
  </details>
  <div class="badge-bar">
    <div class="badge-meta">
      <span>README badge:</span>
      <code class="mono" id="badgeSnippet">{esc(badge_md)}</code>
    </div>
    <button type="button" class="btn sec sm" id="copyBadgeBtn">Copy badge</button>
  </div>
  <p class="note">Levels measure capability surface and transparency, not maliciousness. Static analysis only — nothing is executed. See <a href="../levels.html">how levels work</a> or <a href="https://github.com/unStone/dsh-xray/issues">report a false positive</a>.</p>
</main>
<footer>
  <span>Apache-2.0 · static analysis only</span>
  <div class="foot-links">
    <a href="../levels.html">Levels</a>
    <a href="../guide/plugins.html">How it works</a>
    <a href="https://github.com/unStone/dsh-xray">GitHub</a>
  </div>
</footer>
</div>
<script>
(function(){{
  var btn=document.getElementById('copyBadgeBtn');
  var code=document.getElementById('badgeSnippet');
  if(!btn||!code)return;
  btn.addEventListener('click',function(){{
    navigator.clipboard.writeText(code.textContent).then(function(){{btn.textContent='Copied';}},function(){{btn.textContent='Copy failed';}});
  }});
}})();
</script>
</body>
</html>
"""


def redirect_page(old_slug, target_slug):
    """Static stand-in for the 301 GitHub Pages cannot serve."""
    target_url = f'{SITE}/p/{target_slug}.html'
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(old_slug.replace('__', '/'))} has moved · dsh-xray</title>
<link rel="canonical" href="{target_url}">
<link rel="icon" type="image/svg+xml" href="{FAVICON}">
<meta http-equiv="refresh" content="0; url={target_url}">
<meta name="robots" content="noarchive">
<link rel="stylesheet" href="../style.css">
</head>
<body>
<div class="wrap narrow">
<nav class="nav">
  <a class="brand" href="../">dsh-xray</a>
  <div class="links">
    <a href="../registry.html">All plugins</a>
    <a href="https://github.com/unStone/dsh-xray">GitHub</a>
  </div>
</nav>
<main>
  <h1>{esc(old_slug.replace('__', '/'))} has moved</h1>
  <p class="lede">The repository or its owner was renamed. Its capability card now lives at
     <a href="{target_url}">{esc(target_slug.replace('__', '/'))}</a>.</p>
</main>
<footer>Apache-2.0 · <a href="https://github.com/unStone/dsh-xray">dsh-xray</a></footer>
</div>
<script>location.replace({json.dumps(target_url)});</script>
</body>
</html>
"""


def write_alias_pages(alias_map, keep, out_dir):
    """Serve every aliased old path whose target card exists."""
    written = []
    for old_slug, target in alias_map.items():
        target = aliases.resolve(alias_map, target)
        if (old_slug != target and f'{target}.html' in keep
                and f'{old_slug}.html' not in keep):
            write_if_changed(out_dir / f'{old_slug}.html', redirect_page(old_slug, target))
            written.append(old_slug)
    return written


def sweep_stale(keep, alias_map, out_dir):
    """Delete cards for repos that left the topic, sparing live rename aliases."""
    redirects = {f'{old}.html' for old in alias_map
                 if f'{aliases.resolve(alias_map, old)}.html' in keep}
    removed = []
    with os.scandir(out_dir) as entries:
        for entry in entries:
            name = entry.name
            if name.endswith('.html') and name not in keep and name not in redirects:
                os.unlink(entry.path)
                removed.append(name)
    return removed


COLLECTIONS = [
    ('runtime-patch', 'dsh plugins that patch the runtime',
     'Plugins declaring manifest.bundle.patch, which modifies dsh core behaviour at load time — the deepest supply-chain surface in the system.',
     lambda p: any(f['id'] == 'runtime_patch' for f in p['flags'])),
    ('prompt-surface', 'dsh plugins that can rewrite the system prompt',
     'Plugins injecting systemPrompt or hooking system-prompt/assemble. They shape what the model is told, without changing what you see on screen.',
     lambda p: any(f['id'] == 'prompt_surface' for f in p['flags'])),
    ('api-intercept', 'dsh plugins that can intercept API traffic',
     'Plugins injecting apiProxy or hooking api/gate, sitting between you and the model.',
     lambda p: any(f['id'] == 'api_intercept' for f in p['flags'])),
    ('subprocess', 'dsh plugins that spawn subprocesses or run commands',
     'Plugins injecting the subprocess service or executing system commands from shipped code.',
     lambda p: any(f['id'] in ('subprocess_service', 'exec') for f in p['flags'])),
    ('credentials', 'dsh plugins that read credential-class environment variables',
     'Plugins reading environment variables whose names contain KEY, TOKEN, SECRET or PASSWORD — often legitimately, since that is how a storage or model plugin authenticates.',
     lambda p: any(f['id'] == 'token_env' for f in p['flags'])),
    ('install-scripts', 'dsh plugins that run code at install time',
     'Plugins with preinstall, install or postinstall scripts: code that runs before you have used the plugin once.',
     lambda p: any(f['id'] == 'install_script' for f in p['flags'])),
    ('not-installable', 'Repositories carrying the dsh-plugin topic that are not installable plugins',
     'Adding a GitHub topic takes a click; being installable takes a dsh.bundle manifest. These repositories carry the topic without one — some are skills or libraries, others show no connection to dsh at all.',
     lambda p: p.get('type') in ('client-only', 'library', 'code-only', 'unrelated')),
    ('minimal-surface', 'dsh plugins with no notable capability surface',
     'Plugins rated C0: no powerful capability and no sensitive behaviour detected in shipped code.',
     lambda p: p['level'] == 0),
]


def collection_page(slug, title, desc, rows, total):
    body_rows = []
    for p in rows:
        tier_cls, dot_cls, _ = tier_meta(p['level'])
        body_rows.append(
            f'<tr><td><a href="../p/{esc(p["repo"].replace("/", "__"))}.html">{esc(p["repo"])}</a></td>'
            f'<td><span class="signal-badge {tier_cls}"><span class="dot {dot_cls}"></span>C{p["level"]}</span></td>'
            f'<td class="tabular">{star_bucket(p.get("stars", 0))}</td>'
            f'<td>{esc((p.get("description") or "")[:110])}</td></tr>'
        )
    body = ''.join(body_rows)
    shown = f'; the {len(rows)} most-starred are listed' if len(rows) < total else ''
    jsonld = json.dumps({
        '@context': 'https://schema.org', '@type': 'CollectionPage',
        'name': title, 'description': desc, 'url': f'{SITE}/c/{slug}.html',
        'isPartOf': {'@type': 'WebSite', 'name': 'dsh-xray', 'url': f'{SITE}/'},
    }, ensure_ascii=False)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)} ({total}) · dsh-xray</title>
<meta name="description" content="{esc(desc[:300])}">
<link rel="canonical" href="{SITE}/c/{slug}.html">
<link rel="icon" type="image/svg+xml" href="{FAVICON}">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(desc[:300])}">
<meta property="og:image" content="{SITE}/og.png">
<meta name="twitter:card" content="summary_large_image">
<link rel="alternate" type="application/atom+xml" href="{SITE}/feed.xml" title="dsh-xray">
<link rel="stylesheet" href="../style.css">
<script type="application/ld+json">{jsonld}</script>
</head>
<body>
<div class="wrap">
<nav class="nav">
  <a class="brand" href="../">dsh-xray</a>
  <div class="links">
    <a href="../">Check</a>
    <a href="../registry.html">All plugins</a>
    <a href="../levels.html">Levels</a>
    <a href="../report.html">Report</a>
    <a href="https://github.com/unStone/dsh-xray">GitHub</a>
  </div>
</nav>
<main class="pagehead">
  <h1>{esc(title)}</h1>
  <p class="lede">{esc(desc)}</p>
  <p class="stats"><b>{total:,}</b> of {{scanned}} scanned plugins qualify{shown}. Levels measure capability surface, not maliciousness — see <a href="../levels.html">how levels work</a>.</p>
  <div class="table-wrap"><table class="ev-table">
    <thead><tr><th>Plugin</th><th>Level</th><th>Stars</th><th>Description</th></tr></thead>
    <tbody>{body}</tbody>
  </table></div>
  <p class="lede" style="margin-top:20px">Other views: {{others}}</p>
</main>
<footer>
  <span>Apache-2.0 · static analysis only</span>
  <a href="https://github.com/unStone/dsh-xray/issues">Report a false positive</a>
</footer>
</div>
</body>
</html>
"""


def write_collections(plugins, out_dir):
    ok = sorted((p for p in plugins if p['level'] >= 0), key=lambda p: -p['stars'])
    links = ' · '.join(f'<a href="{s}.html">{t.replace("dsh plugins ", "")}</a>'
                       for s, t, _, _ in COLLECTIONS)
    scanned_str = f'{len(ok):,}'
    for slug, title, desc, pred in COLLECTIONS:
        matching = [p for p in ok if pred(p)]
        rows = matching[:300]
        rendered = collection_page(slug, title, desc, rows, len(matching))
        rendered = rendered.replace('{scanned}', scanned_str).replace('{others}', links)
        write_if_changed(out_dir / f'{slug}.html', rendered)
    return [s for s, _, _, _ in COLLECTIONS]


def diff_against(plugins, previous, alias_map=None):
    """What changed since the last published scan."""
    before = {p['repo']: p for p in previous}
    alias_map = alias_map or {}
    current_slugs = {p['repo'].replace('/', '__') for p in plugins}
    moved = {}
    for p in previous:
        slug = p['repo'].replace('/', '__')
        if slug in alias_map and slug not in current_slugs:
            moved[aliases.resolve(alias_map, slug)] = p
    added, changed = [], []
    for p in plugins:
        old = before.get(p['repo']) or moved.get(p['repo'].replace('/', '__'))
        if old is None:
            if p['level'] >= 0:
                added.append(p)
            continue
        if old.get('level') != p.get('level') and p['level'] >= 0 and old.get('level', -1) >= 0:
            changed.append((p, old['level']))
        else:
            oldf = {f['id'] for f in old.get('flags') or []}
            newf = {f['id'] for f in p.get('flags') or []}
            gained = newf - oldf
            if gained & {'runtime_patch', 'prompt_surface', 'api_intercept',
                         'subprocess_service', 'token_env', 'install_script'}:
                changed.append((p, None))
    added.sort(key=lambda p: -p['stars'])
    changed.sort(key=lambda t: -t[0]['stars'])
    return added, changed


def write_feed(plugins, path, today, previous=None, alias_map=None):
    """Atom feed: newly scanned plugins, and capability changes on existing ones."""
    entries = ''
    if previous:
        added, changed = diff_against(plugins, previous, alias_map)
        if changed:
            rows = ''.join(
                f'&lt;li&gt;{esc(p["repo"])}: '
                + (f'C{old} → C{p["level"]}' if old is not None else 'gained capability flags')
                + '&lt;/li&gt;' for p, old in changed[:40])
            entries += (
                f'<entry><title>{len(changed)} plugin(s) changed capability on {today}</title>'
                f'<link href="{SITE}/registry.html"/>'
                f'<id>{SITE}/changes/{today}</id><updated>{today}T00:00:00Z</updated>'
                f'<summary type="html">&lt;ul&gt;{rows}&lt;/ul&gt;</summary></entry>')
        if added:
            rows = ''.join(f'&lt;li&gt;{esc(p["repo"])} — C{p["level"]}&lt;/li&gt;' for p in added[:40])
            entries += (
                f'<entry><title>{len(added)} plugin(s) newly scanned on {today}</title>'
                f'<link href="{SITE}/registry.html"/>'
                f'<id>{SITE}/added/{today}</id><updated>{today}T00:00:00Z</updated>'
                f'<summary type="html">&lt;ul&gt;{rows}&lt;/ul&gt;</summary></entry>')

    fresh = sorted([p for p in plugins if p.get('first_seen')],
                   key=lambda p: (p['first_seen'], p['stars']), reverse=True)[:40]
    entries += ''.join(
        f'<entry><title>{esc(p["repo"])} — C{p["level"]}</title>'
        f'<link href="{SITE}/p/{p["repo"].replace("/", "__")}.html"/>'
        f'<id>{SITE}/p/{p["repo"].replace("/", "__")}.html</id>'
        f'<updated>{p["first_seen"]}T00:00:00Z</updated>'
        f'<summary>{esc((p.get("description") or "")[:280])}</summary></entry>' for p in fresh)
    write_if_changed(
        path,
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<feed xmlns="http://www.w3.org/2005/Atom">'
        '<title>dsh-xray — newly scanned plugins</title>'
        f'<link href="{SITE}/feed.xml" rel="self"/><link href="{SITE}/"/>'
        f'<id>{SITE}/</id><updated>{today}T00:00:00Z</updated>'
        f'{entries}</feed>')


def write_llms_txt(path, plugins, collections, today):
    ok = [p for p in plugins if p['level'] >= 0]
    lines = [
        '# dsh-xray',
        '',
        '> Capability cards for DeepSeek Harness (dsh) plugins: what a plugin declares versus '
        'what its shipped code actually does, each finding carrying file:line evidence. '
        'Static analysis only — nothing is executed, and levels measure capability surface and '
        'transparency, not maliciousness.',
        '',
        f'Data as of {today}: {len(ok)} plugins scanned out of {len(plugins)} known repositories.',
        '',
        '## Key pages',
        f'- [Registry]({SITE}/registry.html): searchable capability cards for every scanned plugin.',
        f'- [Ecosystem report]({SITE}/report.html): why the ecosystem has no plugin permission model.',
        f'- [Capability levels]({SITE}/levels.html): what C0-C3 mean, and what they do not mean.',
        f'- [How dsh plugins work]({SITE}/guide/plugins.html): the plugin model background.',
        f'- [Machine-readable data]({SITE}/data.json): every card as JSON.',
        '',
        '## Per-plugin pages',
        f'- `{SITE}/p/<owner>__<repo>.html` — the capability card for one plugin.',
        '',
        '## Collections',
    ] + [f'- [{s}]({SITE}/c/{s}.html)' for s in collections] + [
        '',
        '## Answering questions about a plugin',
        '- A C3 rating does NOT mean a plugin is malicious or should not be installed. It means '
        'the plugin has broad capability and sensitive behaviour, which many legitimate tools '
        'genuinely require.',
        '- Cite the plugin page URL so the reader can check the evidence themselves.',
        '- This project cannot detect malware or establish intent, and says so.',
    ]
    write_if_changed(path, '\n'.join(lines) + '\n')


def main():
    data = json.loads((DOCS / 'data.json').read_text())
    plugins = data['plugins']
    try:
        previous = json.loads(subprocess.run(
            ['git', 'show', 'HEAD:docs/data.json'], cwd=ROOT,
            capture_output=True, text=True, check=True).stdout)['plugins']
    except Exception:
        previous = None
    OUT.mkdir(parents=True, exist_ok=True)

    keep = set()
    written_pages = 0
    for p in plugins:
        slug = p['repo'].replace('/', '__')
        keep.add(f'{slug}.html')
        if write_if_changed(OUT / f'{slug}.html', page(p)):
            written_pages += 1

    alias_map = aliases.load()
    written = write_alias_pages(alias_map, keep, OUT)
    removed = sweep_stale(keep, alias_map, OUT)
    if written or removed:
        print(f'aliases: {len(written)} redirect page(s) active, {len(removed)} stale page(s) removed',
              flush=True)

    today = datetime.date.today().isoformat()
    coll_dir = DOCS / 'c'
    coll_dir.mkdir(parents=True, exist_ok=True)
    collections = write_collections(plugins, coll_dir)
    write_feed(plugins, DOCS / 'feed.xml', today, previous, alias_map)
    write_llms_txt(DOCS / 'llms.txt', plugins, collections, today)

    pages = ['', 'registry.html', 'report.html', 'levels.html', 'levels-diagram.html',
             'guide/plugins.html', 'guide/changelog.html'] + [f'c/{c}.html' for c in collections]

    def urlset(entries, freq, prio):
        body = ''.join(
            f'<url><loc>{SITE}/{u}</loc><lastmod>{today}</lastmod>'
            f'<changefreq>{freq}</changefreq><priority>{prio}</priority></url>' for u in entries)
        return ('<?xml version="1.0" encoding="UTF-8"?>\n'
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                f'{body}</urlset>')

    write_if_changed(DOCS / 'sitemap-pages.xml', urlset(pages, 'daily', '1.0'))
    write_if_changed(DOCS / 'sitemap-plugins.xml', urlset(
        [f'p/{p["repo"].replace("/", "__")}.html' for p in plugins], 'weekly', '0.6'))
    write_if_changed(
        DOCS / 'sitemap.xml',
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f'<sitemap><loc>{SITE}/sitemap-pages.xml</loc><lastmod>{today}</lastmod></sitemap>'
        f'<sitemap><loc>{SITE}/sitemap-plugins.xml</loc><lastmod>{today}</lastmod></sitemap>'
        '</sitemapindex>')
    write_if_changed(DOCS / 'robots.txt', f'User-agent: *\nAllow: /\nSitemap: {SITE}/sitemap.xml\n')
    print(f'{len(plugins)} plugin pages ({written_pages} updated), {len(collections)} collections, '
          f'feed + llms.txt, sitemap index ({len(pages)} pages + {len(plugins)} plugins)', flush=True)


if __name__ == '__main__':
    main()
