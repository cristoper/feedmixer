import functools
import ipaddress
import os
import socket
import unittest
from unittest import mock
from unittest.mock import MagicMock, call

import feedparser
import requests
from requests.exceptions import RequestException

import feedmixer
from feedmixer import DEFAULT_TIMEOUT, FeedMixer, ParseError

ATOM_PATH = "test/test_atom.xml"
RSS_PATH = "test/test_rss2.xml"

OK = 200

# Stub feed URLs: public IP literals so the SSRF guard's validation passes
# without needing DNS lookups (getaddrinfo on IP literals works offline).
ATOM_URL = "http://93.184.216.34/atom"
RSS_URL = "http://93.184.216.34/rss"
FETCH_ERROR_URL = "http://93.184.216.34/fetcherror"
PARSE_ERROR_URL = "http://93.184.216.34/parseerror"
RFC822_RSS_URL = "http://93.184.216.34/rfc822_rss"

with open(ATOM_PATH, "r") as f:
    TEST_ATOM = "".join(f.readlines())

with open(RSS_PATH, "r") as f:
    TEST_RSS = "".join(f.readlines())


TEST_RSS_RFC822 = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">
<channel>
  <link>https://example.org</link>
  <description>desc</description>
  <atom:link href="https://example.org" rel="self" type="application/rss+xml"></atom:link>
<title>Test RFC822 Feed</title>
<item>
  <title>Middle Entry</title>
  <link>http://example.com/middle</link>
  <guid>http://example.com/middle</guid>
  <pubDate>Wed, 02 Oct 2002 09:00:00 EST</pubDate>
  <description>Middle</description>
</item>
<item>
  <title>Newest Entry</title>
  <link>http://example.com/newest</link>
  <guid>http://example.com/newest</guid>
  <pubDate>Wed, 02 Oct 2002 15:00:00 GMT</pubDate>
  <description>Newest</description>
</item>
<item>
  <title>Oldest Entry</title>
  <link>http://example.com/oldest</link>
  <guid>http://example.com/oldest</guid>
  <pubDate>Wed, 02 Oct 2002 11:00:00 GMT</pubDate>
  <description>Oldest</description>
</item>
</channel>
</rss>
"""


def build_response(status=OK, etag="etag", modified="modified", max_age=None):
    """Make a requests.Response object suitable for testing.
    Args:
        status: HTTP status
        exp-time: cache expire time (set to future for fresh cache, past for
            stale cache (defaults to stale))
        etag: etag cache-control header
        modified: last-modified cache-control header
    Returns:
        A Response instance populated according to the arguments.
    """
    headers = {
        "last-modified": modified,
        "etag": etag,
        "Cache-Control": "max-age={}".format(max_age),
    }
    test_response = requests.Response()
    test_response.status_code = status
    test_response.headers = headers
    return test_response


def ok_response(text):
    """Build a real 200 OK requests.Response with the given body text."""
    resp = requests.Response()
    resp.status_code = OK
    resp.headers = {}
    resp._content = text.encode("utf-8")
    return resp


def build_stub_session():
    def mock_fetch(url, **kwargs):
        """Mimics the session.get() method"""
        if url == ATOM_URL:
            return ok_response(TEST_ATOM)
        elif url == FETCH_ERROR_URL:
            raise RequestException("fetch error")
        elif url == PARSE_ERROR_URL:
            raise ParseError("parse error")
        elif url == RSS_URL:
            return ok_response(TEST_RSS)
        elif url == RFC822_RSS_URL:
            return ok_response(TEST_RSS_RFC822)
        else:
            return ok_response(url)

    stub_session = MagicMock(spec=requests.session())
    stub_session.get = MagicMock(side_effect=mock_fetch)
    return stub_session


class TestMixedEntries(unittest.TestCase):
    def test_empty(self):
        """
        Test with an empty `feeds` list.
        """
        mc = build_stub_session()
        fm = FeedMixer(feeds=[], sess=mc)
        me = fm.mixed_entries
        mc.assert_not_called()
        self.assertEqual(me, [])

    def test_single_good(self):
        """
        Test with a single good URL.
        """
        mc = build_stub_session()
        fm = FeedMixer(feeds=[ATOM_URL], num_keep=2, sess=mc)
        me = fm.mixed_entries
        mc.get.assert_called_once_with(
            ATOM_URL, timeout=DEFAULT_TIMEOUT, allow_redirects=False
        )
        self.assertEqual(len(me), 2)

    def test_memoized(self):
        """
        Test that calls to the parser are memoized
        """
        mc = build_stub_session()
        test_parser_cache = functools.lru_cache(maxsize=128)(feedparser.parse)

        # Call 1: This should be a miss for cache_parser
        fm = FeedMixer(feeds=[ATOM_URL], num_keep=2, sess=mc, parser_cache=test_parser_cache)
        _ = fm.mixed_entries # This triggers __fetch_entries and calls cache_parser
        hits, misses, _, _ = test_parser_cache.cache_info()
        self.assertEqual(hits, 0)
        self.assertEqual(misses, 1)

        # Call 2: This should be a hit for cache_parser
        fm = FeedMixer(feeds=[ATOM_URL], num_keep=2, sess=mc, parser_cache=test_parser_cache)
        _ = fm.mixed_entries # This triggers __fetch_entries again, which calls cache_parser with the same input
        hits, misses, _, _ = test_parser_cache.cache_info()
        self.assertEqual(hits, 1)
        self.assertEqual(misses, 1)

    def test_multi_good(self):
        """
        Test with multiple good URLs.
        """
        mc = build_stub_session()
        fm = FeedMixer(feeds=[ATOM_URL, RSS_URL, ATOM_URL], num_keep=2, sess=mc)
        fm.cache_parser.cache_clear() # Clear any existing cache for this test

        me = fm.mixed_entries
        mc.get.assert_has_calls(
            [
                call(ATOM_URL, timeout=DEFAULT_TIMEOUT, allow_redirects=False),
                call(RSS_URL, timeout=DEFAULT_TIMEOUT, allow_redirects=False),
                call(ATOM_URL, timeout=DEFAULT_TIMEOUT, allow_redirects=False),
            ],
            any_order=True,
        )
        self.assertEqual(len(me), 6)

    def test_single_exception(self):
        """
        Test with a single URL which throws an exception.
        """
        mc = build_stub_session()
        fm = FeedMixer(feeds=[FETCH_ERROR_URL], num_keep=2, sess=mc)
        me = fm.mixed_entries
        self.assertEqual(len(me), 0)
        self.assertIsInstance(fm.error_urls[FETCH_ERROR_URL], RequestException)

    def test_multi_exception(self):
        """
        Test with several URLs which all throw exceptions.
        """
        mc = build_stub_session()
        fm = FeedMixer(feeds=[FETCH_ERROR_URL, PARSE_ERROR_URL], num_keep=2, sess=mc)
        me = fm.mixed_entries
        self.assertEqual(len(me), 0)
        self.assertIsInstance(fm.error_urls[FETCH_ERROR_URL], RequestException)
        self.assertIsInstance(fm.error_urls[PARSE_ERROR_URL], ParseError)

    def test_multi_mixed(self):
        """
        Test with several URLs, some of which succeed and some of which throw
        exceptions.
        """
        mc = build_stub_session()
        fm = FeedMixer(
            feeds=[FETCH_ERROR_URL, ATOM_URL, RSS_URL, PARSE_ERROR_URL],
            num_keep=2,
            sess=mc,
        )
        me = fm.mixed_entries
        mc.get.assert_has_calls(
            [
                call(FETCH_ERROR_URL, timeout=DEFAULT_TIMEOUT, allow_redirects=False),
                call(ATOM_URL, timeout=DEFAULT_TIMEOUT, allow_redirects=False),
                call(RSS_URL, timeout=DEFAULT_TIMEOUT, allow_redirects=False),
                call(PARSE_ERROR_URL, timeout=DEFAULT_TIMEOUT, allow_redirects=False),
            ],
            any_order=True,
        )
        self.assertEqual(len(me), 4)
        self.assertEqual(len(fm.error_urls.keys()), 2)
        self.assertIsInstance(fm.error_urls[FETCH_ERROR_URL], RequestException)
        self.assertIsInstance(fm.error_urls[PARSE_ERROR_URL], ParseError)

    def test_keep_all_neg(self):
        """
        Setting num_keep to -1 should keep all the entries.
        """
        mc = build_stub_session()
        fm = FeedMixer(feeds=[ATOM_URL], num_keep=-1, sess=mc)
        me = fm.mixed_entries
        self.assertEqual(len(me), 12)

    def test_keep_all_zero(self):
        """
        Setting num_keep to 0 should also keep all the entries.
        """
        mc = build_stub_session()
        fm = FeedMixer(feeds=[ATOM_URL], num_keep=0, sess=mc)
        me = fm.mixed_entries
        self.assertEqual(len(me), 12)

    def test_adds_feed_author(self):
        """
        Test that a feed missing the `author_detail` attribute on its entries
        has it added.
        """
        # Ensure that any future changes to the test file at ATOM_PATH don't
        # include <author> for each entry (which would render this test useless)
        feed = feedparser.parse(TEST_ATOM)
        first = feed["entries"][0]
        if hasattr(first, "author_detail"):
            del first["author_detail"]
        first_entry = feed["entries"][0]
        self.assertNotIn("author_detail", first_entry)
        self.assertNotIn("author_name", first_entry)

        # Now simulate fetching URL, after which the entry should have an
        # `author_name` attribute
        mc = build_stub_session()
        fm = FeedMixer(feeds=[ATOM_URL], num_keep=1, sess=mc)
        me = fm.mixed_entries
        mc.get.assert_called_once_with(
            ATOM_URL, timeout=DEFAULT_TIMEOUT, allow_redirects=False
        )
        self.assertIn("author_name", me[0])

    def test_max_feeds_limit(self):
        """
        More feeds than max_feeds are truncated (and only max_feeds are
        fetched).
        """
        mc = build_stub_session()
        feeds = [ATOM_URL, RSS_URL] * 3  # 6 feeds
        fm = FeedMixer(feeds=feeds, num_keep=1, sess=mc, max_feeds=2)
        self.assertEqual(len(fm.feeds), 2)
        me = fm.mixed_entries
        self.assertEqual(mc.get.call_count, 2)
        self.assertEqual(len(me), 2)

    def test_max_feeds_default(self):
        """
        The default max_feeds is 100.
        """
        mc = build_stub_session()
        fm = FeedMixer(feeds=[ATOM_URL] * 150, sess=mc)
        self.assertEqual(len(fm.feeds), 100)

    def test_max_items_caps_keep_all(self):
        """
        num_keep=0 ("keep all") is capped at max_items.
        """
        mc = build_stub_session()
        fm = FeedMixer(feeds=[ATOM_URL], num_keep=0, sess=mc, max_items=2)
        me = fm.mixed_entries
        self.assertEqual(len(me), 2)

    def test_max_items_caps_explicit_num_keep(self):
        """
        An explicit num_keep greater than max_items is also capped.
        """
        mc = build_stub_session()
        fm = FeedMixer(
            feeds=[ATOM_URL], num_keep=50, sess=mc, max_items=3
        )
        me = fm.mixed_entries
        self.assertEqual(len(me), 3)

    def test_num_keep_below_max_items(self):
        """
        A num_keep below max_items is honored as-is.
        """
        mc = build_stub_session()
        fm = FeedMixer(feeds=[ATOM_URL], num_keep=2, sess=mc, max_items=100)
        me = fm.mixed_entries
        self.assertEqual(len(me), 2)

    def test_sort_rfc822_dates(self):
        """
        Test that entries with RFC 822 dates are sorted correctly.
        """
        mc = build_stub_session()
        fm = FeedMixer(feeds=[RFC822_RSS_URL], num_keep=3, sess=mc)
        me = fm.mixed_entries
        self.assertEqual(len(me), 3)
        self.assertEqual(me[0]["title"], "Newest Entry")
        self.assertEqual(me[1]["title"], "Middle Entry")
        self.assertEqual(me[2]["title"], "Oldest Entry")


class TestFeed(unittest.TestCase):
    def test_set_feed(self):
        """
        Test that setting the feed property clears existing mixed_entries.
        """
        # First fetch some entries
        mc = build_stub_session()
        fm = FeedMixer(feeds=[ATOM_URL, RSS_URL], num_keep=1, sess=mc)
        self.assertEqual(len(fm.mixed_entries), 2)

        # Now clear feeds and assert that mixed_entries is also cleared
        fm.feeds = []
        self.assertEqual(len(fm.mixed_entries), 0)

    def test_set_num_keep(self):
        """
        Test that setting the num_keep property re-fetches the feeds.
        """
        # First fetch some entries
        mc = build_stub_session()
        fm = FeedMixer(feeds=[ATOM_URL, RSS_URL], num_keep=2, sess=mc)
        self.assertEqual(len(fm.mixed_entries), 4)

        # Now clear feeds and assert that mixed_entries is also cleared
        fm.num_keep = 1
        self.assertEqual(len(fm.mixed_entries), 2)


class TestAtomFeed(unittest.TestCase):
    def test_atom_feed(self):
        """
        Test serialization as Atom.
        """
        # NOTE: expected does not contain entire text because the RSS entry has no
        # pubdate so the UPDATED tag is given the current date; instead of the
        # complication of inserting that into expected, we just test up to that
        # point.
        expected = """<?xml version="1.0" encoding="utf-8"?>\n<feed xmlns="http://www.w3.org/2005/Atom"><title>Title</title><link href="" rel="alternate"/><id/><updated>2017-02-15T07:00:00Z</updated><entry><title>A Look At Bernie Sanders\' Electoral Socialism</title><link href="http://americancynic.net/log/2016/2/27/a_look_at_bernie_sanders_electoral_socialism/" rel="alternate"/><published>2016-02-27T22:33:51Z</published><updated>2017-02-15T07:00:00Z</updated><author><name>A. Cynic</name><uri>http://americancynic.net</uri></author><id>tag:americancynic.net,2016-02-27:/log/2016/2/27/a_look_at_bernie_sanders_electoral_socialism/</id><summary type="html">On the difference between democratic socialism and social democracy, the future of capitalism, and the socialist response to the Bernie Sanders presidential campaign.</summary></entry><entry><title>Uber finds one allegedly stolen Waymo file on an employee’s personal device</title><link href="https://techcrunch.com/2017/04/05/uber-finds-one-allegedly-stolen-waymo-file-on-an-employees-personal-device/" rel="alternate"/><updated>"""
        mc = build_stub_session()
        fm = FeedMixer(feeds=[ATOM_URL, RSS_URL], num_keep=1, sess=mc)
        af = fm.atom_feed()
        self.maxDiff = None
        self.assertIn(expected, af)

    def test_atom_prefer_summary(self):
        """
        Test that passing prefer_summary=True will return the short 'summary'
        """
        expected = """On the difference between democratic socialism and social democracy, the future of capitalism, and the socialist response to the Bernie Sanders presidential campaign."""
        mc = build_stub_session()
        fm = FeedMixer(feeds=[ATOM_URL], num_keep=1, sess=mc, prefer_summary=True)
        me = fm.mixed_entries[0]
        self.assertEqual(me.get("description"), expected)

    def test_atom_prefer_content(self):
        """
        Test that passing prefer_summary=False will ask the parser for the full
        entry content.
        """
        mc = build_stub_session()
        fm = FeedMixer(feeds=[ATOM_URL], num_keep=1, sess=mc, prefer_summary=False)
        me = fm.mixed_entries[0]
        self.assertTrue(len(me.get("description")) > 1000)


class TestRSSFeed(unittest.TestCase):
    def test_rss_feed(self):
        """
        Test serialization as RSS.
        """
        expected = """<?xml version="1.0" encoding="utf-8"?>\n<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom"><channel><title>Title</title><link/><description/><lastBuildDate>Wed, 15 Feb 2017 07:00:00 -0000</lastBuildDate><item><title>A Look At Bernie Sanders\' Electoral Socialism</title><link>http://americancynic.net/log/2016/2/27/a_look_at_bernie_sanders_electoral_socialism/</link><description>On the difference between democratic socialism and social democracy, the future of capitalism, and the socialist response to the Bernie Sanders presidential campaign.</description><dc:creator xmlns:dc="http://purl.org/dc/elements/1.1/">A. Cynic</dc:creator><pubDate>Sat, 27 Feb 2016 22:33:51 -0000</pubDate><guid isPermaLink="false">tag:americancynic.net,2016-02-27:/log/2016/2/27/a_look_at_bernie_sanders_electoral_socialism/</guid></item><item><title>Uber finds one allegedly stolen Waymo file on an employee’s personal device</title><link>https://techcrunch.com/2017/04/05/uber-finds-one-allegedly-stolen-waymo-file-on-an-employees-personal-device/</link><description>&lt;p&gt;Article URL: &lt;a href="https://techcrunch.com/2017/04/05/uber-finds-one-allegedly-stolen-waymo-file-on-an-employees-personal-device/" rel="noopener noreferrer"&gt;https://techcrunch.com/2017/04/05/uber-finds-one-allegedly-stolen-waymo-file-on-an-employees-personal-device/&lt;/a&gt;&lt;/p&gt;&lt;p&gt;Comments URL: &lt;a href="https://news.ycombinator.com/item?id=14044517" rel="noopener noreferrer"&gt;https://news.ycombinator.com/item?id=14044517&lt;/a&gt;&lt;/p&gt;&lt;p&gt;Points: 336&lt;/p&gt;&lt;p&gt;# Comments: 206&lt;/p&gt;</description><dc:creator xmlns:dc="http://purl.org/dc/elements/1.1/">folz</dc:creator><comments>https://news.ycombinator.com/item?id=14044517</comments><guid>https://news.ycombinator.com/item?id=14044517</guid><enclosure length="501" type="image/jpeg" url="image.jpg"/></item></channel></rss>"""
        mc = build_stub_session()
        fm = FeedMixer(feeds=[ATOM_URL, RSS_URL], num_keep=1, sess=mc)
        rf = fm.rss_feed()
        self.maxDiff = None
        self.assertEqual(expected, rf)


class TestJSONFeed(unittest.TestCase):
    def test_json_feed(self):
        """
        Test serialization as JSON.
        """
        expected = """{"version": "https://jsonfeed.org/version/1.1", "title": "Title", "home_page_url": "", "description": "", "items": [{"title": "A Look At Bernie Sanders\' Electoral Socialism", "content_html": "On the difference between democratic socialism and social democracy, the future of capitalism, and the socialist response to the Bernie Sanders presidential campaign.", "url": "http://americancynic.net/log/2016/2/27/a_look_at_bernie_sanders_electoral_socialism/", "id": "tag:americancynic.net,2016-02-27:/log/2016/2/27/a_look_at_bernie_sanders_electoral_socialism/", "authors": [{"url": "http://americancynic.net", "name": "A. Cynic"}], "date_published": "2016-02-27T22:33:51Z", "date_modified": "2017-02-15T07:00:00Z", "_original_feed": {"feed_title": "\\u24b6merican Cynic", "feed_url": "http://americancynic.net/"}}, {"title": "Uber finds one allegedly stolen Waymo file on an employee\\u2019s personal device", "content_html": "<p>Article URL: <a href=\\"https://techcrunch.com/2017/04/05/uber-finds-one-allegedly-stolen-waymo-file-on-an-employees-personal-device/\\" rel=\\"noopener noreferrer\\">https://techcrunch.com/2017/04/05/uber-finds-one-allegedly-stolen-waymo-file-on-an-employees-personal-device/</a></p><p>Comments URL: <a href=\\"https://news.ycombinator.com/item?id=14044517\\" rel=\\"noopener noreferrer\\">https://news.ycombinator.com/item?id=14044517</a></p><p>Points: 336</p><p># Comments: 206</p>", "url": "https://techcrunch.com/2017/04/05/uber-finds-one-allegedly-stolen-waymo-file-on-an-employees-personal-device/", "id": "https://news.ycombinator.com/item?id=14044517", "authors": [{"name": "folz"}], "attachments": [{"url": "image.jpg", "size_in_bytes": "501", "mime_type": "image/jpeg"}], "_original_feed": {"feed_title": "Hacker News: Newest", "feed_url": "https://news.ycombinator.com/newest"}}]}"""
        mc = build_stub_session()
        fm = FeedMixer(feeds=[ATOM_URL, RSS_URL], num_keep=1, sess=mc)
        jf = fm.json_feed()
        self.maxDiff = None
        self.assertEqual(expected, jf)


class TestSSRFValidation(unittest.TestCase):
    """
    Test the SSRF guard: only http(s) URLs that resolve to public IP
    addresses may be fetched.

    These tests are designed to work offline: IP literals are validated
    directly (getaddrinfo on a literal needs no DNS), and hostname
    resolution is mocked where needed.
    """

    def setUp(self):
        # Ensure an ambient FM_ALLOW_PRIVATE_IPS in the developer's
        # environment can't affect the tests:
        self._env = mock.patch.dict(os.environ, {"FM_ALLOW_PRIVATE_IPS": ""})
        self._env.start()

    def tearDown(self):
        self._env.stop()

    def test_ip_is_blocked(self):
        """
        Non-public IP addresses must be blocked.
        """
        blocked = [
            "127.0.0.1",  # loopback
            "10.0.0.1",  # RFC 1918
            "172.16.0.1",  # RFC 1918
            "192.168.1.1",  # RFC 1918
            "169.254.169.254",  # link-local (cloud instance metadata)
            "100.64.0.1",  # carrier-grade NAT
            "224.0.0.1",  # multicast
            "255.255.255.255",  # broadcast/reserved
            "0.0.0.0",  # unspecified
            "::1",  # IPv6 loopback
            "fc00::1",  # IPv6 unique-local
            "fe80::1",  # IPv6 link-local
            "::ffff:127.0.0.1",  # IPv4-mapped IPv6 loopback
        ]
        for s in blocked:
            with self.subTest(ip=s):
                self.assertTrue(
                    feedmixer._ip_is_blocked(ipaddress.ip_address(s)), msg=s
                )

    def test_ip_is_allowed(self):
        """
        Public IP addresses must be allowed.
        """
        allowed = ["93.184.216.34", "8.8.8.8", "2606:4700:4700::1111"]
        for s in allowed:
            with self.subTest(ip=s):
                self.assertFalse(
                    feedmixer._ip_is_blocked(ipaddress.ip_address(s)), msg=s
                )

    def test_validate_url_blocks_bad_scheme(self):
        for url in [
            "file:///etc/passwd",
            "ftp://example.com/x",
            "gopher://example.com/x",
            "not a url",
            "",
        ]:
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    feedmixer._validate_url(url)

    def test_validate_url_blocks_private_hosts(self):
        for url in [
            "http://127.0.0.1/feed",
            "http://localhost/feed",
            "http://169.254.169.254/latest/meta-data/",
            "http://[::1]/feed",
            "http://192.168.0.1/feed",
        ]:
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    feedmixer._validate_url(url)

    def test_validate_url_blocks_bad_port(self):
        with self.assertRaises(ValueError):
            feedmixer._validate_url("http://93.184.216.34:99999/feed")

    def test_validate_url_allows_public_ip(self):
        # IP literal: no DNS lookup required, safe to run offline.
        feedmixer._validate_url("http://93.184.216.34/feed")

    def test_validate_url_allows_public_host(self):
        # Simulate DNS resolving a hostname to a public address so the
        # test stays offline.
        infos = socket.getaddrinfo("93.184.216.34", 80, proto=socket.IPPROTO_TCP)
        with mock.patch.object(
            feedmixer.socket, "getaddrinfo", return_value=infos
        ):
            feedmixer._validate_url("http://example.com/feed")

    def test_validate_url_allows_private_when_flagged(self):
        """
        Passing allow_private=True permits hosts that resolve to private
        addresses.
        """
        feedmixer._validate_url("http://127.0.0.1/feed", allow_private=True)
        feedmixer._validate_url(
            "http://169.254.169.254/latest/meta-data/", allow_private=True
        )

    def test_scheme_still_restricted_when_flagged(self):
        """
        allow_private=True only lifts the private-address restriction; the
        http/https scheme restriction still applies.
        """
        with self.assertRaises(ValueError):
            feedmixer._validate_url("file:///etc/passwd", allow_private=True)

    def test_allow_private_ips_truthiness(self):
        """
        Test parsing of the FM_ALLOW_PRIVATE_IPS environment variable.
        """
        for value in ["1", "true", "TRUE", "Yes", " yes "]:
            with self.subTest(value=value):
                with mock.patch.dict(
                    os.environ, {"FM_ALLOW_PRIVATE_IPS": value}
                ):
                    self.assertTrue(feedmixer.allow_private_ips())
        for value in ["0", "false", "no", "", "2", "on"]:
            with self.subTest(value=value):
                with mock.patch.dict(
                    os.environ, {"FM_ALLOW_PRIVATE_IPS": value}
                ):
                    self.assertFalse(feedmixer.allow_private_ips())
        env = {
            k: v
            for k, v in os.environ.items()
            if k != "FM_ALLOW_PRIVATE_IPS"
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertFalse(feedmixer.allow_private_ips())

    def test_allowed_ports_default_is_all(self):
        """
        With no FM_ALLOWED_PORTS set, all ports are allowed (backwards
        compatibility).
        """
        with mock.patch.dict(os.environ, {"FM_ALLOWED_PORTS": ""}):
            self.assertIsNone(feedmixer.allowed_ports())
        env = {
            k: v for k, v in os.environ.items() if k != "FM_ALLOWED_PORTS"
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertIsNone(feedmixer.allowed_ports())
        # Non-standard port passes when unrestricted:
        feedmixer._validate_url("http://93.184.216.34:8080/feed")

    def test_allowed_ports_parsing(self):
        with mock.patch.dict(os.environ, {"FM_ALLOWED_PORTS": "80, 443"}):
            self.assertEqual(
                feedmixer.allowed_ports(), frozenset({80, 443})
            )
        for bad in ["abc", "0", "70000", "-1"]:
            with self.subTest(value=bad):
                with mock.patch.dict(
                    os.environ, {"FM_ALLOWED_PORTS": bad}
                ):
                    with self.assertRaises(ValueError):
                        feedmixer.allowed_ports()

    def test_validate_url_blocks_disallowed_port(self):
        with mock.patch.dict(os.environ, {"FM_ALLOWED_PORTS": "80,443"}):
            feedmixer._validate_url("http://93.184.216.34/feed")
            feedmixer._validate_url("https://93.184.216.34/feed")
            for url in [
                "http://93.184.216.34:8080/feed",
                "http://93.184.216.34:22/feed",
                "https://93.184.216.34:8443/feed",
            ]:
                with self.subTest(url=url):
                    with self.assertRaises(ValueError):
                        feedmixer._validate_url(url)

    def test_validate_url_port_check_applies_to_excluded_hosts(self):
        """
        The port restriction also applies to hosts exempted from the
        private-address guard.
        """
        with mock.patch.dict(
            os.environ,
            {"FM_ALLOWED_PORTS": "80,443", "FM_ALLOW_PRIVATE_HOSTS": "haven"},
        ):
            feedmixer._validate_url("http://haven/feed")
            with self.assertRaises(ValueError):
                feedmixer._validate_url("http://haven:6379/feed")

    def test_fetch_blocks_disallowed_port_redirect(self):
        """
        A redirect to a disallowed port is blocked when FM_ALLOWED_PORTS is set.
        """
        sess = MagicMock(spec=requests.Session())
        sess.get.side_effect = [
            self._make_redirect("http://93.184.216.34:8080/feed"),
        ]
        fm = FeedMixer(feeds=[ATOM_URL], sess=sess)
        with mock.patch.dict(os.environ, {"FM_ALLOWED_PORTS": "80,443"}):
            with self.assertRaises(ValueError):
                fm._fetch_validated(ATOM_URL)
        self.assertEqual(sess.get.call_count, 1)

    def test_allow_private_hosts_parsing(self):
        """
        Test parsing of the FM_ALLOW_PRIVATE_HOSTS environment variable:
        comma-separated, case-insensitive, whitespace tolerated.
        """
        with mock.patch.dict(
            os.environ,
            {"FM_ALLOW_PRIVATE_HOSTS": "Haven.Internal, feeds.example.org "},
        ):
            self.assertEqual(
                feedmixer.allow_private_hosts(),
                frozenset({"haven.internal", "feeds.example.org"}),
            )
        with mock.patch.dict(os.environ, {"FM_ALLOW_PRIVATE_HOSTS": ""}):
            self.assertEqual(feedmixer.allow_private_hosts(), frozenset())
        env = {
            k: v for k, v in os.environ.items() if k != "FM_ALLOW_PRIVATE_HOSTS"
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(feedmixer.allow_private_hosts(), frozenset())

    def test_host_excluded_from_ssrf_guard_matching(self):
        excluded = frozenset({"haven.internal", "*.example.org", "192.168.1.5"})
        allowed = [
            "haven.internal",
            "HAVEN.INTERNAL",
            "example.org",  # wildcard also matches the bare domain
            "a.example.org",
            "192.168.1.5",
        ]
        for host in allowed:
            with self.subTest(host=host):
                self.assertTrue(
                    feedmixer._host_excluded_from_ssrf_guard(host, excluded),
                    msg=host,
                )
        blocked = [
            "nothaven.internal",
            "example.org.evil.tld",  # suffix, not subdomain
            "sub.example.org.evil.tld",
            "evil-example.org",
            "192.168.1.6",
            "example.com",
        ]
        for host in blocked:
            with self.subTest(host=host):
                self.assertFalse(
                    feedmixer._host_excluded_from_ssrf_guard(host, excluded),
                    msg=host,
                )

    def test_validate_url_allows_excluded_host_on_private_ip(self):
        """
        A host listed in FM_ALLOW_PRIVATE_HOSTS may resolve to a private
        address, while other hosts still blocked.
        """
        # IP literal in the allow list: no DNS lookup needed.
        with mock.patch.dict(
            os.environ, {"FM_ALLOW_PRIVATE_HOSTS": "192.168.1.5"}
        ):
            feedmixer._validate_url("http://192.168.1.5/feed")
        # Hostname resolving to a private address via /etc/hosts-style entry.
        private_infos = socket.getaddrinfo(
            "127.0.0.1", 80, proto=socket.IPPROTO_TCP
        )
        with mock.patch.dict(
            os.environ, {"FM_ALLOW_PRIVATE_HOSTS": "myhaven.homenet"}
        ):
            with mock.patch.object(
                feedmixer.socket, "getaddrinfo", return_value=private_infos
            ):
                feedmixer._validate_url("http://myhaven.homenet/feed")
        # Not listed: still blocked.
        with mock.patch.dict(
            os.environ, {"FM_ALLOW_PRIVATE_HOSTS": "myhaven.homenet"}
        ):
            with self.assertRaises(ValueError):
                feedmixer._validate_url("http://otherhost.homenet/feed")

    def test_excluded_host_scheme_still_restricted(self):
        """
        The http/https scheme restriction applies even to excluded hosts.
        """
        with mock.patch.dict(
            os.environ, {"FM_ALLOW_PRIVATE_HOSTS": "haven.internal"}
        ):
            with self.assertRaises(ValueError):
                feedmixer._validate_url("file:///etc/passwd")

    def test_fetch_honors_private_hosts_env(self):
        """
        A redirect to a private address of an excluded host is followed;
        a redirect to a private address of a non-excluded host is blocked.
        """
        sess = MagicMock(spec=requests.Session())
        sess.get.side_effect = [
            self._make_redirect("http://192.168.1.5/secret"),
            ok_response("<rss/>"),
        ]
        fm = FeedMixer(feeds=[ATOM_URL], sess=sess)
        with mock.patch.dict(
            os.environ, {"FM_ALLOW_PRIVATE_HOSTS": "192.168.1.5"}
        ):
            fm._fetch_validated(ATOM_URL)
        self.assertEqual(sess.get.call_count, 2)
        self.assertEqual(
            sess.get.call_args_list[1][0][0], "http://192.168.1.5/secret"
        )

        sess2 = MagicMock(spec=requests.Session())
        sess2.get.side_effect = [
            self._make_redirect("http://192.168.1.5/secret"),
        ]
        fm2 = FeedMixer(feeds=[ATOM_URL], sess=sess2)
        with mock.patch.dict(os.environ, {"FM_ALLOW_PRIVATE_HOSTS": ""}):
            with self.assertRaises(ValueError):
                fm2._fetch_validated(ATOM_URL)

    def test_fetch_honors_private_ips_env(self):
        """
        With FM_ALLOW_PRIVATE_IPS set, a redirect to a private address is
        followed instead of blocked (this exercises the envar-to-flag
        wiring in _fetch_validated).
        """
        sess = MagicMock(spec=requests.Session())
        sess.get.side_effect = [
            self._make_redirect("http://127.0.0.1/secret"),
            ok_response("<rss/>"),
        ]
        fm = FeedMixer(feeds=[ATOM_URL], sess=sess)
        with mock.patch.dict(os.environ, {"FM_ALLOW_PRIVATE_IPS": "1"}):
            fm._fetch_validated(ATOM_URL)
        self.assertEqual(sess.get.call_count, 2)
        self.assertEqual(
            sess.get.call_args_list[1][0][0], "http://127.0.0.1/secret"
        )

    def _make_redirect(self, location):
        resp = requests.Response()
        resp.status_code = 302
        # update() keeps headers as a CaseInsensitiveDict, which is what
        # makes Response.is_redirect work (plain dict assignment doesn't):
        resp.headers.update({"Location": location})
        return resp

    def test_redirect_to_private_is_blocked(self):
        """
        A redirect to a private address must be blocked, even if the
        initial URL is public.
        """
        sess = MagicMock(spec=requests.Session())
        sess.get.return_value = self._make_redirect("http://127.0.0.1/secret")
        fm = FeedMixer(feeds=[ATOM_URL], sess=sess)
        with self.assertRaises(ValueError):
            fm._fetch_validated(ATOM_URL)
        # Only the initial (public) URL should have been fetched.
        self.assertEqual(sess.get.call_count, 1)

    def test_redirect_to_public_is_followed(self):
        sess = MagicMock(spec=requests.Session())
        redirect = self._make_redirect("/elsewhere")
        final = ok_response("<rss/>")
        sess.get.side_effect = [redirect, final]
        fm = FeedMixer(feeds=[ATOM_URL], sess=sess)
        resp = fm._fetch_validated(ATOM_URL)
        self.assertIs(resp, final)
        self.assertEqual(sess.get.call_count, 2)
        self.assertEqual(
            sess.get.call_args_list[1][0][0], "http://93.184.216.34/elsewhere"
        )

    def test_too_many_redirects(self):
        sess = MagicMock(spec=requests.Session())
        sess.get.return_value = self._make_redirect("/next")
        fm = FeedMixer(feeds=[ATOM_URL], sess=sess)
        with self.assertRaises(requests.TooManyRedirects):
            fm._fetch_validated(ATOM_URL)
        self.assertEqual(
            sess.get.call_count, feedmixer.MAX_REDIRECTS + 1
        )


class TestHTMLSanitization(unittest.TestCase):
    """
    Test that untrusted entry HTML is sanitized to prevent XSS, and that the
    behavior can be disabled.
    """

    def test_sanitized_by_default(self):
        entries = [{
            "title": "t",
            "link": "http://93.184.216.34/a",
            "id": "1",
            "feed_link": "http://93.184.216.34/feed",
            "feed_title": "F",
            "published_parsed": (2020, 1, 1, 0, 0, 0),
            "summary": (
                "<p>hi</p>"
                "<script>alert(1)</script>"
                "<img src=x onerror=alert(2)>"
                '<a href="javascript:alert(3)">xss</a>'
            ),
        }]
        meta = FeedMixer.extract_meta(entries)
        desc = meta[0]["description"]
        self.assertNotIn("<script>", desc)
        self.assertNotIn("alert(1)", desc)
        self.assertNotIn("onerror", desc)
        self.assertNotIn("javascript:", desc)
        # Legitimate content survives
        self.assertIn("<p>hi</p>", desc)

    def test_sanitization_can_be_disabled(self):
        entries = [{
            "title": "t",
            "link": "http://93.184.216.34/a",
            "id": "1",
            "feed_link": "http://93.184.216.34/feed",
            "feed_title": "F",
            "published_parsed": (2020, 1, 1, 0, 0, 0),
            "summary": "<script>alert(1)</script>ok",
        }]
        # Default: sanitized
        self.assertNotIn("<script>", FeedMixer.extract_meta(entries)[0]["description"])
        # Disabled: served as-is
        raw = FeedMixer.extract_meta(entries, sanitize_html=False)[0]["description"]
        self.assertIn("<script>", raw)

    def test_env_var_disables_sanitization(self):
        self.assertTrue(feedmixer.sanitize_html_enabled())
        with mock.patch.dict(os.environ, {"FM_SANITIZE_HTML": "0"}):
            self.assertFalse(feedmixer.sanitize_html_enabled())
        with mock.patch.dict(os.environ, {"FM_SANITIZE_HTML": "false"}):
            self.assertFalse(feedmixer.sanitize_html_enabled())
        with mock.patch.dict(os.environ, {"FM_SANITIZE_HTML": ""}):
            self.assertTrue(feedmixer.sanitize_html_enabled())
        with mock.patch.dict(os.environ, {"FM_SANITIZE_HTML": "1"}):
            self.assertTrue(feedmixer.sanitize_html_enabled())
