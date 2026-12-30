import pathlib
import unittest

import render_docs
import render_pages

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / 'docs'


class SiteRenderTests(unittest.TestCase):
    def test_plugin_page_renders_layered_summary_before_collapsible_evidence(self):
        sample = {
            'repo': 'PC2005-cloud/dsh-pet',
            'stars': 7486,
            'description': 'DSH desktop pet',
            'type': 'plugin',
            'level': 3,
            'files_scanned': 42,
            'tool_regs': 2,
            'injects': ['credentials', 'webServer'],
            'hooks': ['api/gate'],
            'domains': ['example.com'],
            'env': ['DEEPSEEK_API_KEY'],
            'flags': [
                {'id': 'runtime_patch', 'evidence': './cordis.patch.yml:1'},
                {'id': 'token_env', 'evidence': 'src/auth.ts:28'},
            ],
        }
        rendered = render_pages.page(sample)
        self.assertIn('rel="icon"', rendered)
        self.assertIn('class="signal-badge tier-high"', rendered)
        self.assertNotIn('background:#dc2626', rendered)
        summary_pos = rendered.index('class="plain-grid"')
        evidence_pos = rendered.index('<details class="evidence-fold"')
        self.assertLess(summary_pos, evidence_pos)
        self.assertIn('class="flag-id"', rendered)
        self.assertIn('runtime_patch', rendered)
        self.assertIn('copyBadgeBtn', rendered)

    def test_low_risk_plugin_page_shows_reassuring_plain_summary(self):
        sample = {
            'repo': 'titanwings/distilly',
            'stars': 27505,
            'description': 'Distill thinking into skills',
            'type': 'skill',
            'level': 0,
            'files_scanned': 18,
            'tool_regs': 0,
            'flags': [],
        }
        rendered = render_pages.page(sample)
        self.assertIn('class="signal-badge tier-ok"', rendered)
        self.assertIn('No sensitive behavior detected', rendered)

    def test_docs_shell_includes_favicon_and_reading_layout(self):
        rendered = render_docs.shell('report', 'Ecosystem Report', 'desc', '<p>Body</p>', 0)
        self.assertIn('rel="icon"', rendered)
        self.assertIn('class="md"', rendered)
        self.assertNotIn('--chip-bg', rendered)

    def test_stylesheet_guard_removes_code_break_all_and_defines_signal_tokens(self):
        css = (DOCS / 'style.css').read_text(encoding='utf-8')
        self.assertNotIn('word-break: break-all', css)
        for token in ('--bg', '--text', '--action', '--accent', '--ok', '--warn', '--high'):
            self.assertIn(token, css)


if __name__ == '__main__':
    unittest.main()
