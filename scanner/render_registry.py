import hashlib
import json
import os
import pathlib

DOCS = pathlib.Path(__file__).resolve().parent.parent / 'docs'
START = '<!--REGISTRY_BOOTSTRAP_START-->'
END = '<!--REGISTRY_BOOTSTRAP_END-->'
STYLE_START = '<!--REGISTRY_STYLE_START-->'
STYLE_END = '<!--REGISTRY_STYLE_END-->'
HOME_START = '<!--HOME_BOOTSTRAP_START-->'
HOME_END = '<!--HOME_BOOTSTRAP_END-->'
HOME_STYLE_START = '<!--HOME_STYLE_START-->'
HOME_STYLE_END = '<!--HOME_STYLE_END-->'
HOME_STAT_START = '<!--HOME_STAT_START-->'
HOME_STAT_END = '<!--HOME_STAT_END-->'
PAGE_SIZE = 50
INDEX_SHARD_SIZE = 5000
DESC_LIMIT = 160

FEATURED_REPOS = (
    'PC2005-cloud/dsh-pet',
    'MeteorNOX/DeepSeek-Balance-Whale-Widget',
    'titanwings/distilly',
    'lingfengQAQ/webnovel-writer',
    'tw93/Mole',
)


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def safe_inline_json(value):
    return encoded(value).replace('<', '\\u003c').replace('\u2028', '\\u2028').replace('\u2029', '\\u2029')


def bucket(repo):
    return f'{hashlib.sha256(repo.encode()).digest()[0] % 64:02x}'


def assets(manifest):
    if not manifest:
        return set()
    return {manifest['index'], *manifest['details'].values(), *manifest.get('indexes', [])} | {
        manifest[field] for field in ('app', 'home', 'i18n', 'style') if manifest.get(field)}


def write_bytes_if_changed(path, content):
    try:
        if path.read_bytes() == content:
            return False
    except FileNotFoundError:
        pass
    path.write_bytes(content)
    return True


def write_text_if_changed(path, text):
    return write_bytes_if_changed(path, text.encode('utf-8'))


def compact_row(entry):
    desc = entry.get('description') or ''
    if len(desc) > DESC_LIMIT:
        desc = desc[:DESC_LIMIT - 1].rstrip() + '…'
    return [
        entry['repo'],
        entry.get('stars') or 0,
        desc,
        entry.get('type') or '',
        entry.get('level'),
        entry.get('injects') or [],
        entry.get('flags') or [],
    ]


def replace_block(text, start_marker, end_marker, inner, label):
    if (text.count(start_marker) != 1 or text.count(end_marker) != 1
            or text.index(start_marker) >= text.index(end_marker)):
        raise ValueError(f'{label} requires exactly one ordered marker pair ({start_marker})')
    before, rest = text.split(start_marker)
    _, after = rest.split(end_marker)
    return f'{before}{start_marker}{inner}{end_marker}{after}'


def build_slices(index, page_size=PAGE_SIZE):
    """Build deduplicated compact row pool and top-N slice indices for 0ms filtering."""
    pool = []
    pos_by_repo = {}

    def intern(entry):
        repo = entry['repo']
        idx = pos_by_repo.get(repo)
        if idx is None:
            idx = len(pool)
            pos_by_repo[repo] = idx
            pool.append(compact_row(entry))
        return idx

    predicates = {
        'all': lambda p: True,
        'low': lambda p: p['level'] in (0, 1),
        '0': lambda p: p['level'] == 0,
        '1': lambda p: p['level'] == 1,
        '2': lambda p: p['level'] == 2,
        '3': lambda p: p['level'] == 3,
        'plugin': lambda p: p.get('type') == 'plugin',
        'plugin:low': lambda p: p.get('type') == 'plugin' and p['level'] in (0, 1),
        'plugin:0': lambda p: p.get('type') == 'plugin' and p['level'] == 0,
        'plugin:1': lambda p: p.get('type') == 'plugin' and p['level'] == 1,
        'plugin:2': lambda p: p.get('type') == 'plugin' and p['level'] == 2,
        'plugin:3': lambda p: p.get('type') == 'plugin' and p['level'] == 3,
    }
    slices = {k: [] for k in predicates}
    counts = {k: 0 for k in predicates}
    for entry in index:
        for key, pred in predicates.items():
            if pred(entry):
                counts[key] += 1
                if len(slices[key]) < page_size:
                    slices[key].append(intern(entry))
    return pool, slices, counts


def pick_home_featured(index):
    by_repo = {row['repo']: row for row in index}
    picked = []
    seen = set()
    for repo in FEATURED_REPOS:
        row = by_repo.get(repo)
        if row and repo not in seen:
            picked.append(compact_row(row))
            seen.add(repo)
    # Fill to 5 rows with a balanced mix of high, warn, and low if curated repos are absent.
    for pred in (
        lambda p: p['level'] == 3,
        lambda p: p['level'] == 2,
        lambda p: p['level'] in (0, 1),
        lambda p: True,
    ):
        for row in index:
            if len(picked) >= 5:
                break
            if row['repo'] not in seen and pred(row):
                picked.append(compact_row(row))
                seen.add(row['repo'])
    return picked[:5]


def build(docs=DOCS):
    data = json.loads((docs / 'data.json').read_text())
    plugins = data['plugins']
    if data['total'] != len(plugins):
        raise ValueError(f"Snapshot total {data['total']} does not match {len(plugins)} cards")
    repo_names = {p['repo'] for p in plugins}
    if len(repo_names) != len(plugins):
        raise ValueError('Snapshot contains duplicate repository names')
    page = (docs / 'registry.html').read_text()
    if page.count(START) != 1 or page.count(END) != 1 or page.index(START) >= page.index(END):
        raise ValueError('registry.html requires exactly one ordered bootstrap marker pair')
    if page.count(STYLE_START) != 1 or page.count(STYLE_END) != 1 or page.index(STYLE_START) >= page.index(STYLE_END):
        raise ValueError('registry.html requires exactly one ordered stylesheet marker pair')

    stats = {k: data[k] for k in ('generated_at', 'total', 'scanned', 'discovered')}
    level_counts = {str(level): 0 for level in range(4)}
    for p in plugins:
        key = str(p['level'])
        if key in level_counts:
            level_counts[key] += 1
    stats['levels'] = level_counts

    index = [{k: p.get(k) for k in ('repo', 'stars', 'description', 'type', 'level', 'injects')}
             | {'flags': [f['id'] for f in p.get('flags', [])]} for p in plugins]
    compact_index = [compact_row(row) for row in index]

    shards = {f'{i:02x}': {} for i in range(64)}
    for p in plugins:
        shards[bucket(p['repo'])][p['repo']] = p

    previous_file = docs / 'registry-manifest.json'
    old = json.loads(previous_file.read_text()) if previous_file.exists() else {}
    output = docs / 'registry'
    output.mkdir(exist_ok=True)

    def write_content(stem, content, extension):
        digest = hashlib.sha256(content).hexdigest()[:20]
        path = f'registry/{stem}-{digest}.{extension}'
        write_bytes_if_changed(docs / path, content)
        return path

    def write_asset(stem, value):
        return write_content(stem, encoded(value).encode(), 'json')

    manifest = {
        'version': 1,
        'shard_format': 2,
        **stats,
        'index': write_asset('index', index),
        'indexes': [
            write_asset(f'search-{i // INDEX_SHARD_SIZE:03}',
                        {'v': 2, 'rows': compact_index[i:i + INDEX_SHARD_SIZE]})
            for i in range(0, len(compact_index), INDEX_SHARD_SIZE)
        ],
        'app': write_content('app', (docs / 'registry.js').read_bytes(), 'js'),
        'i18n': write_content('i18n', (docs / 'i18n.js').read_bytes(), 'js'),
        'style': write_content('style', (docs / 'style.css').read_bytes(), 'css'),
        'details': {key: write_asset(f'detail-{key}', value) for key, value in shards.items()},
    }
    home_js = docs / 'home.js'
    if home_js.exists():
        manifest['home'] = write_content('home', home_js.read_bytes(), 'js')

    # Repeated builds keep the same previous generation, rather than expiring it.
    previous = old.get('previous') if old.get('current') == manifest else old.get('current')
    if previous and any(row['repo'] not in repo_names
                        for row in json.loads((docs / previous['index']).read_text())):
        # An old search index would continue advertising removed card URLs.
        previous = None

    pool, slices, counts = build_slices(index, PAGE_SIZE)
    bootstrap = safe_inline_json({
        **manifest,
        'page_size': PAGE_SIZE,
        'initial': index[:PAGE_SIZE],
        'pool': pool,
        'slices': slices,
        'counts': counts,
    })
    script = (f'\n<script src="{manifest["i18n"]}"></script>\n'
              f'<script type="application/json" id="registryBootstrap">{bootstrap}</script>\n'
              f'<script src="{manifest["app"]}"></script>\n')
    page = replace_block(page, STYLE_START, STYLE_END,
                         f'\n<link rel="stylesheet" href="{manifest["style"]}">\n', 'registry.html')
    page = replace_block(page, START, END, script, 'registry.html')
    write_text_if_changed(docs / 'registry.html', page)

    # Stamp homepage SSR stats & lightweight instant search bootstrap when markers exist.
    home_path = docs / 'index.html'
    if home_path.exists():
        home_html = home_path.read_text()
        if HOME_START in home_html and HOME_END in home_html:
            if HOME_STYLE_START in home_html and HOME_STYLE_END in home_html:
                home_html = replace_block(
                    home_html, HOME_STYLE_START, HOME_STYLE_END,
                    f'\n<link rel="stylesheet" href="{manifest["style"]}">\n', 'index.html')
            if HOME_STAT_START in home_html and HOME_STAT_END in home_html:
                ssr_stat = f'{stats["scanned"]:,} plugins scanned · refreshed daily'
                home_html = replace_block(home_html, HOME_STAT_START, HOME_STAT_END, ssr_stat, 'index.html')
            low_tab = [compact_row(r) for r in index if r['level'] in (0, 1)][:6]
            high_tab = [compact_row(r) for r in index if r['level'] == 3][:6]
            home_boot = safe_inline_json({
                'version': 1,
                'shard_format': 2,
                **stats,
                'counts': counts,
                'indexes': manifest['indexes'],
                'details': manifest['details'],
                'featured': pick_home_featured(index),
                'tabs': {'low': low_tab, 'high': high_tab},
            })
            home_script_src = manifest.get('home', 'home.js')
            home_block = (f'\n<script src="{manifest["i18n"]}"></script>\n'
                          f'<script type="application/json" id="homeBootstrap">{home_boot}</script>\n'
                          f'<script src="{home_script_src}"></script>\n')
            home_html = replace_block(home_html, HOME_START, HOME_END, home_block, 'index.html')
            write_text_if_changed(home_path, home_html)

    write_text_if_changed(docs / 'stats.json', encoded(stats))
    write_text_if_changed(previous_file, encoded({'current': manifest, 'previous': previous}))
    keep = assets(manifest) | assets(previous)
    with os.scandir(output) as entries:
        for entry in entries:
            name = entry.name
            managed = (name.endswith('.json')
                       or (name.startswith('app-') and name.endswith('.js'))
                       or (name.startswith('home-') and name.endswith('.js'))
                       or (name.startswith('i18n-') and name.endswith('.js'))
                       or (name.startswith('style-') and name.endswith('.css')))
            if managed and f'registry/{name}' not in keep:
                os.unlink(entry.path)
    print(f'Registry: {len(index)} entries, {len(manifest["indexes"])} search shards, '
          f'{len(pool)} pooled preload rows, 64 detail shards', flush=True)
    return manifest


if __name__ == '__main__':
    build()
