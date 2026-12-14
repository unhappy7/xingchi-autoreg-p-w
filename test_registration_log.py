import unittest

from autoreg.registration_info import error_label, key_label


class RegistrationLogTest(unittest.TestCase):
    def test_issued_only_shows_suffix(self):
        self.assertEqual(key_label('synthetic_test_key-7F3A'), 'key_status=ISSUED key=••••…7F3A')

    def test_short_or_malformed_is_fully_hidden(self):
        for value in ('A', 'test', 'x' * 14, 'synthetic\nvalue-7F3A', ' ' * 16, 1234, {}):
            self.assertEqual(key_label(value), 'key_status=INVALID key=••••')

    def test_missing(self):
        for value in (None, ''):
            self.assertEqual(key_label(value), 'key=MISSING')

    def test_error_drops_message(self):
        error = RuntimeError('synthetic password=example token=dummy')
        self.assertEqual(error_label(error), 'registration failed')
        self.assertEqual(error_label(TimeoutError('dummy')), 'registration timeout')
