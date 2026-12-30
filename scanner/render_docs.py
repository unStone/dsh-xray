#!/usr/bin/env python3
"""Pre-render the markdown docs into standalone HTML pages.

Each document gets a clean 720px reading layout matching the Plain Check design
system, with English prose baked into HTML for crawlers and client-side locale
swapping for Chinese/other locales.
"""
import html
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / 'docs'
SITE = 'https://unstone.github.io/dsh-xray'
FAVICON = ("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E"
           "%3Crect width='32' height='32' rx='7' fill='%23141414'/%3E"
           "%3Ccircle cx='16' cy='16' r='6' fill='none' stroke='%23ffffff' stroke-width='2.5'/%3E"
           "%3Ccircle cx='16' cy='16' r='2' fill='%23ffffff'/%3E%3C/svg%3E")

# slug -> (source stem, output path, meta description)
PAGES = {
    'report': (
        'report/2026-08', 'report.html',
        'A capability survey of the DeepSeek Harness plugin ecosystem: what shipped plugins can touch and why there is no permission model yet.'),
    'plugins': (
        'guide/how-dsh-plugins-work', 'guide/plugins.html',
        'How dsh plugins work: the context object, injected services, waterfall hooks, the append-only session log, and why plugin installation has no permission model.'),
    'changelog': (
        'guide/changelog', 'guide/changelog.html',
        'What changed in dsh-xray and why — method and product changes. Scan results refresh daily on their own.'),
}


def esc(s):
    return html.escape(s, quote=False)


def inline(s):
    s = esc(s)
    s = re.sub(r'`([^`]+)`', r'<code>\1</code>', s)
    s = re.sub(r'\*\*([^*]+)\*\*', r'<strong>\1</strong>', s)
    s = re.sub(r'(^|[^*])\*([^*]+)\*', r'\1<em>\2</em>', s)
    s = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', r'<a href="\2">\1</a>', s)
    return s


def md_to_html(src):
    """Small markdown subset: headings, tables, fences, lists, quotes, rules."""
    src = re.sub(r'<!--.*?-->', '', src, flags=re.S)
    blocks = []

    def stash(m):
        blocks.append(f'<pre><code>{esc(m.group(2).rstrip())}</code></pre>')
        return f'\x00{len(blocks) - 1}\x00'

    src = re.sub(r'```(\w*)\n(.*?)```', stash, src, flags=re.S)

    out, lines, i = [], src.split('\n'), 0
    while i < len(lines):
        ln = lines[i]
        if re.fullmatch(r'\x00\d+\x00', ln.strip()):
            out.append(ln.strip())
        elif not ln.strip():
            pass
        elif re.fullmatch(r'-{3,}', ln.strip()):
            out.append('<hr>')
        elif (m := re.match(r'(#{1,4})\s+(.*)', ln)):
            lvl = len(m.group(1))
            out.append(f'<h{lvl}>{inline(m.group(2))}</h{lvl}>')
        elif ln.startswith('> '):
            buf = []
            while i < len(lines) and lines[i].startswith('> '):
                buf.append(lines[i][2:])
                i += 1
            i -= 1
            out.append(f'<blockquote><p>{inline(" ".join(buf))}</p></blockquote>')
        elif ln.strip().startswith('|'):
            rows = []
            while i < len(lines) and lines[i].strip().startswith('|'):
                rows.append(lines[i].strip())
                i += 1
            i -= 1
            body = ''
            for idx, r in enumerate(rows):
                if re.fullmatch(r'\|[\s:|-]+\|', r):
                    continue
                tag = 'th' if idx == 0 else 'td'
                cells = [c.strip() for c in r.strip('|').split('|')]
                body += '<tr>' + ''.join(f'<{tag}>{inline(c)}</{tag}>' for c in cells) + '</tr>'
            out.append(f'<div class="table-wrap"><table>{body}</table></div>')
        elif re.match(r'[-*]\s+', ln):
            items = []
            while i < len(lines) and re.match(r'[-*]\s+', lines[i]):
                items.append(re.sub(r'^[-*]\s+', '', lines[i]))
                i += 1
            i -= 1
            out.append('<ul>' + ''.join(f'<li>{inline(t)}</li>' for t in items) + '</ul>')
        else:
            out.append(f'<p>{inline(ln)}</p>')
        i += 1

    body = '\n'.join(out)
    return re.sub(r'\x00(\d+)\x00', lambda m: blocks[int(m.group(1))], body)


def shell(slug, title, desc, body, depth):
    up = '../' * depth
    home = up or './'
    cur = lambda s: ' aria-current="page"' if s == slug else ''
    canonical = f'{SITE}/{PAGES[slug][1]}'
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)} · dsh-xray</title>
<meta name="description" content="{html.escape(desc, quote=True)}">
<link rel="canonical" href="{canonical}">
<link rel="icon" type="image/svg+xml" href="{FAVICON}">
<link rel="alternate" hreflang="en" href="{canonical}?lang=en">
<link rel="alternate" hreflang="zh" href="{canonical}?lang=zh">
<link rel="alternate" hreflang="x-default" href="{canonical}">
<meta property="og:type" content="article">
<meta property="og:title" content="{html.escape(title, quote=True)}">
<meta property="og:description" content="{html.escape(desc, quote=True)}">
<meta property="og:url" content="{canonical}">
<meta property="og:image" content="{SITE}/og.png">
<meta name="twitter:card" content="summary_large_image">
<link rel="alternate" type="application/atom+xml" href="{SITE}/feed.xml" title="dsh-xray">
<link rel="stylesheet" href="{up}style.css">
</head>
<body>
<div class="wrap reading">
<nav class="nav">
  <a class="brand" href="{home}">dsh-xray</a>
  <div class="links">
    <a href="{home}" data-i18n="nav.home">Check</a>
    <a href="{up}registry.html" data-i18n="nav.registry">All plugins</a>
    <a href="{up}levels.html" data-i18n="nav.levels">Levels</a>
    <a href="{up}report.html"{cur('report')} data-i18n="nav.report">Report</a>
    <a href="https://github.com/unStone/dsh-xray" data-i18n="nav.github">GitHub</a>
  </div>
  <div class="lang-switch" id="langSwitch"></div>
</nav>
<article class="md" id="md">
{body}
</article>
<footer>
  <span><span data-i18n="foot.oss"></span> <a href="https://github.com/unStone/dsh-xray/issues" data-i18n="foot.issue"></a></span>
  <div class="foot-links">
    <a href="{up}guide/plugins.html"{cur('plugins')} data-i18n="nav.guide">How it works</a>
    <a href="{up}guide/changelog.html"{cur('changelog')} data-i18n="nav.changelog">Changelog</a>
  </div>
</footer>
</div>

<script src="{up}i18n.js"></script>
<script src="{up}mdview.js"></script>
<script>
xray.applyStatic();
xray.mountSwitcher(document.getElementById('langSwitch'));
mdview.swapLocale('{up}', '{PAGES[slug][0]}');
</script>
</body>
</html>
"""


def write_if_changed(path, text):
    data = text.encode('utf-8')
    try:
        if path.read_bytes() == data:
            return False
    except FileNotFoundError:
        pass
    path.write_bytes(data)
    return True


def main():
    for slug, (stem, out_rel, desc) in PAGES.items():
        src = DOCS / f'{stem}.md'
        if not src.exists():
            continue
        text = src.read_text()
        title = re.search(r'^#\s+(.*)', text, re.M).group(1)
        body = md_to_html(text)
        out = DOCS / out_rel
        out.parent.mkdir(parents=True, exist_ok=True)
        changed = write_if_changed(out, shell(slug, title, desc, body, out_rel.count('/')))
        print(f'{out_rel}  ({len(body)} bytes of prose, {"updated" if changed else "unchanged"})',
              flush=True)


if __name__ == '__main__':
    main()
