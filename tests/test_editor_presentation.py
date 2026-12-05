import re
from pathlib import Path
from unittest import TestCase


ROOT = Path(__file__).resolve().parents[1]


class EditorPresentationTests(TestCase):
    def test_editor_and_control_share_local_ui_fonts_without_web_font_requests(self):
        families = []
        for filename in ('styles.css', 'control.css'):
            css = (ROOT / 'web' / filename).read_text(encoding='utf-8')
            body = re.search(r'(?s)(?:\A|\})\s*body\s*\{([^}]+)\}', css).group(1)
            family = re.search(r'font-family:\s*([^;]+);', body).group(1)
            families.append(' '.join(family.split()))
            with self.subTest(filename=filename):
                self.assertTrue(family.startswith('"Avenir Next",'))
                self.assertNotRegex(css, r'(?i)@import|@font-face|fonts\.googleapis')
                self.assertIn('ui-monospace', css)
        self.assertEqual(families[0], families[1])

    def test_validation_notices_use_even_fine_borders_and_readable_status_colors(self):
        css = (ROOT / 'web' / 'styles.css').read_text(encoding='utf-8')
        notice = re.search(r'(?s)\.validation-panel li\s*\{([^}]+)\}', css).group(1)
        self.assertIn('border: 1px solid', notice)
        self.assertNotIn('border-left', notice)
        self.assertIn('line-height: 1.5;', notice)

        def luminance(value):
            channels = [int(value[index:index + 2], 16) / 255 for index in (0, 2, 4)]
            linear = [channel / 12.92 if channel <= 0.04045 else
                      ((channel + 0.055) / 1.055) ** 2.4 for channel in channels]
            return sum(channel * weight for channel, weight in zip(linear, (0.2126, 0.7152, 0.0722)))

        for selector in (r'li', r'li\.ok', r'li\.error'):
            block = re.search(r'(?s)\.validation-panel ' + selector + r'\s*\{([^}]+)\}', css).group(1)
            foreground = re.search(r'(?<!-)color:\s*([^;]+);', block).group(1)
            if foreground.startswith('var('):
                token = foreground[4:-1]
                foreground = re.search(re.escape(token) + r':\s*(#[0-9a-f]{6});', css).group(1)
            background = re.search(r'background:\s*#([0-9a-f]{6});', block).group(1)
            colors = (luminance(foreground.lstrip('#')), luminance(background))
            with self.subTest(selector=selector):
                self.assertGreaterEqual((max(colors) + 0.05) / (min(colors) + 0.05), 4.5)
