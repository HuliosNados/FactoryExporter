"""Theme-only tests: contrast of enabled action states and shared QSS roles."""
import unittest
from factory_desktop.ui.theme import palette, stylesheet


def luminance(hex_color):
    c = [int(hex_color[i:i+2], 16) / 255 for i in (1, 3, 5)]
    c = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in c]
    return sum(x * y for x, y in zip(c, (0.2126, 0.7152, 0.0722)))


def contrast(a, b):
    low, high = sorted((luminance(a), luminance(b)))
    return (high + 0.05) / (low + 0.05)


class PrimaryButtonContrastTests(unittest.TestCase):
    def test_enabled_action_states_meet_4_5_to_1(self):
        for theme in ('light', 'dark'):
            p = palette(theme)
            for state in ('primary_bg', 'primary_hover', 'primary_pressed'):
                with self.subTest(theme=theme, state=state):
                    self.assertGreaterEqual(contrast(p[state], p['primary_fg']), 4.5)

    def test_light_actions_use_white_text_without_recoloring_other_accents(self):
        p = palette('light')
        self.assertEqual(p['primary_fg'], '#FFFFFF')
        self.assertEqual(p['accent'], '#068d85')
        self.assertEqual(p['kit_icon'], '#007d75')
        self.assertEqual(palette('dark')['primary_bg'], '#007A73')
        self.assertEqual(palette('dark')['primary_fg'], '#FFFFFF')

    def test_all_primary_button_roles_receive_each_state(self):
        for theme in ('light', 'dark'):
            p = palette(theme)
            qss = stylesheet(theme)
            for selector in ('QPushButton#primaryButton', 'QPushButton#primary',
                             'QToolButton#primaryButton', 'QToolButton#primary'):
                for state, key in (('', 'primary_bg'), (':hover', 'primary_hover'),
                                   (':pressed', 'primary_pressed'), (':checked', 'primary_pressed')):
                    rules = [line for line in qss.splitlines()
                             if '{' in line and selector + state in line.split('{')[0].strip().split(',')]
                    self.assertTrue(any('background:' + p[key] in rule and 'color:' + p['primary_fg'] in rule for rule in rules), (theme, selector, state))
                self.assertIn(selector + ':disabled', qss)
                self.assertIn(selector + ':focus', qss)

    def test_active_transfer_step_uses_primary_action_contrast_pair(self):
        for theme in ('light', 'dark'):
            p = palette(theme)
            qss = stylesheet(theme)
            rules = [line for line in qss.splitlines()
                     if 'QLabel#transferStep[state="active"]' in line]
            self.assertTrue(
                any('background:' + p['primary_bg'] in rule and 'color:' + p['primary_fg'] in rule for rule in rules),
                (theme, rules),
            )
