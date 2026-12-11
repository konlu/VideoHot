import time
import unittest
from urllib.parse import quote

import douyin_browser


class DouyinBrowserHelperTests(unittest.TestCase):
    def test_parse_cookie_header_strips_prefix_newlines_and_deduplicates(self):
        raw = 'Cookie: sessionid=old; ttwid=abc\r\n; sessionid=new; UIFID=u123'
        parsed = douyin_browser.parse_cookie_header(raw)
        by_name = {c['name']: c for c in parsed}
        self.assertEqual(set(by_name), {'sessionid', 'ttwid', 'UIFID'})
        self.assertEqual(by_name['sessionid']['value'], 'new')
        self.assertEqual(by_name['ttwid']['domain'], '.douyin.com')
        self.assertEqual(by_name['UIFID']['path'], '/')

    def test_inspect_cookie_meta_detects_expired_and_active_sid_guard(self):
        now = int(time.time())
        expired_guard = quote(f'hash|{now - 7200}|3600|Expired', safe='')
        active_guard = quote(f'hash|{now - 60}|3600|Active', safe='')

        meta_expired = douyin_browser.inspect_cookie_meta(f'sessionid=abc; sid_guard={expired_guard}')
        self.assertTrue(meta_expired['has_session'])
        self.assertTrue(meta_expired['sid_guard_expired'])

        meta_active = douyin_browser.inspect_cookie_meta(f'sessionid=abc; sid_guard={active_guard}')
        self.assertTrue(meta_active['has_session'])
        self.assertFalse(meta_active['sid_guard_expired'])

        meta_guest = douyin_browser.inspect_cookie_meta('ttwid=only_guest')
        self.assertFalse(meta_guest['has_session'])


if __name__ == '__main__':
    unittest.main()
