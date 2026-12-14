"""Dashboard snapshots only: synthetic files, no registration process."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import webui


class RegistrationPanelTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.config = root / '.env'
        self.log = root / 'autoreg.log'
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch.object(webui, 'DATA', root))
        self.enterContext(patch.dict(webui.SCRIPTS, autoreg=root / 'autoreg.py'))
        self.enterContext(patch.object(webui, 'LOGS', {'autoreg': self.log}))
        self.enterContext(patch.object(webui, 'discover', return_value={'autoreg': None, 'pool': None}))
        self.panel = webui.Panel()

    def snapshot(self):
        self.panel.refresh_local()
        return self.panel.state()['aff']

    def test_first_nonempty_value_and_live_refresh_without_loading_other_settings(self):
        self.config.write_text('# AFF_CODE=COMMENT\nOTHER=private-example\nAFF_CODE=\n'
                               ' AFF_CODE = "DEMO_12"\nAFF_CODE=LATER\n', encoding='utf-8')
        self.assertEqual(self.snapshot(), {'code': 'DEMO_12', 'source': 'file'})
        self.assertNotIn('private-example', str(self.panel.state()))
        self.assertNotIn('OTHER', os.environ)
        self.assertNotIn('AFF_CODE', os.environ)
        self.config.write_text("AFF_CODE='NEW-45'\n", encoding='utf-8')
        self.assertEqual(self.snapshot(), {'code': 'NEW-45', 'source': 'file'})
        self.config.unlink()
        self.assertEqual(self.snapshot()['source'], 'default')

    def test_environment_wins_even_when_empty(self):
        self.config.write_text('AFF_CODE=FILE\n', encoding='utf-8')
        for value in ('ENV', ''):
            os.environ['AFF_CODE'] = value
            self.assertEqual(self.snapshot(), {'code': value, 'source': 'environment'})

    def test_local_default_is_used_only_if_no_nonempty_setting(self):
        self.config.write_text('AFF_CODE=\n', encoding='utf-8')
        with patch('autoreg.registration_info.DEFAULT_AFF', 'DEMO_DEFAULT'):
            self.assertEqual(self.snapshot(), {'code': 'DEMO_DEFAULT', 'source': 'default'})

    def test_bad_config_does_not_leak_values_or_keep_old_code(self):
        self.config.write_text('AFF_CODE=DEMO\n', encoding='utf-8')
        self.assertEqual(self.snapshot()['code'], 'DEMO')
        for invalid in ('bad value', 'sk-synthetic-example', 'X' * 200):
            self.config.write_text(f'AFF_CODE={invalid}\n', encoding='utf-8')
            self.assertEqual(self.snapshot(), {'code': None, 'source': 'file'})
        self.config.write_bytes(b'AFF_CODE=\xff\n')
        self.assertEqual(self.snapshot(), {'code': None, 'source': 'unavailable'})

    def test_only_safe_key_labels_reach_dashboard_including_old_log_lines(self):
        issued = '[2] OK key_status=ISSUED key=••••…7F3A'
        self.log.write_text('[1] OK old@example.invalid key=legacy-prefix… grp=1\n'
                            f'{issued}\n[3] OK key=MISSING(403)\n'
                            '[4] FAIL demo@example.invalid :: synthetic-private-detail\n'
                            'count=1 proxy=http://demo:password@example.invalid aff=OLDVALUE\n',
                            encoding='utf-8')
        self.panel.refresh_local()
        shown = self.panel.logs['autoreg']
        self.assertIn(issued, shown)
        self.assertIn('MISSING', shown)
        self.assertIn('[4] FAIL', shown)
        for hidden in ('legacy-prefix', 'example.invalid', 'password', 'OLDVALUE', 'synthetic-private-detail'):
            self.assertNotIn(hidden, shown)

    def test_multiline_error_and_partial_first_line_cannot_disclose_a_key(self):
        self.log.write_text('[1] OK key=' + 'x' * 66000 + 'cut-off-secret\n'
                            '[2] FAIL :: error\n  api_key=private-detail\n'
                            '[3] OK key_status=ISSUED key=••••…F123 grp=3 bal=0.25 checkin=200\n'
                            'done 2/3\n', encoding='utf-8')
        self.panel.refresh_local()
        shown = self.panel.logs['autoreg']
        self.assertNotIn('cut-off-secret', shown)
        self.assertNotIn('private-detail', shown)
        self.assertIn('key=••••…F123 grp=3 bal=0.25 checkin=200', shown)
        self.assertIn('done 2/3', shown)

    def test_first_whole_line_at_log_window_boundary_is_kept(self):
        first = b'[1] OK key=MISSING\n'
        self.log.write_bytes(b'previous line\n' + first + b'x' * (65536 - len(first)))
        self.assertEqual(webui.tail(self.log, registration=True).splitlines()[0],
                         '[1] OK key=MISSING')
