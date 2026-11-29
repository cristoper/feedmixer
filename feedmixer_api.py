"""
FeedMixer is a WSGI micro web service which takes a list of feed URLs and
returns a new feed consisting of the most recent `n` entries from each given
feed.

Calling `wsgi_app()` returns a WSGI-compliant callable which can be hosted by
any WSGI server.

See `feedmixer.wsgi` for an example webservice which can be used as-is or copied
and modified.

Usage
-----

FeedMixer exposes three endpoints:

- /atom
- /rss
- /json

When sent a GET request they return an Atom, an RSS2, or a JSON feed,
respectively. The query string of the GET request can contain two fields:

f
    A url-encoded URL of a feed (any version of Atom or RSS). To include
    multiple feeds, simply include multiple `f` fields.

n
    The number of entries to keep from each field (pass 0 to keep all entries,
    which is the default if no `n` field is provided).

full
    If set, prefer the full entry `content`; otherwise prefer the shorter entry
    `summary`.

As an example, assuming an instance of the FeedMixer app is running on the localhost on port 8000, let's fetch the newest entry each from the following Atom and RSS feeds:

- https://catswhisker.xyz/shaarli/?do=atom
- https://hnrss.org/newest

The constructed URL to GET is:

``http://localhost:8000/atom?f=https://catswhisker.xyz/shaarli/?do=atom&f=https://hnrss.org/newest&n=1``

Entering it into a browser will return an Atom feed with two entries. To GET it
from a client programatically, remember to URL-encode the `f` fields::

>>> curl 'localhost:8000/atom?f=https%3A%2F%2Fcatswhisker.xyz%2Fshaarli%2F%3Fdo%3Datom&f=https%3A%2F%2Fhnrss.org%2Fnewest&n=1'


Interface
---------
"""

import json
import urllib
import urllib.parse
from typing import Any, List, NamedTuple, Optional

import falcon
import requests

from feedmixer import (
    DEFAULT_MAX_FEEDS,
    DEFAULT_MAX_ITEMS,
    DEFAULT_TIMEOUT,
    FeedMixer,
    ParserCache,
)


class CORSComponent:
    def process_response(
        self,
        req: falcon.Request,
        resp: falcon.Response,
        resource: Optional[object],
        req_succeeded: bool,
    ) -> None:
        resp.set_header("Access-Control-Allow-Origin", "*")


class ParsedQS(NamedTuple):
    f: List[str]
    n: int
    full: bool


def parse_qs(req: falcon.Request) -> ParsedQS:
    """
    Get `feeds` and `num_keep` from request query string.

    :param req: the Falcon request from which to parse the query string.
    """
    qs = falcon.uri.parse_query_string(req.query_string)
    # parse_query_string returns a str for single values and a list for
    # repeated parameters; normalize to a list:
    feeds_raw = qs.get("f", qs.get("F", []))
    feeds: List[str] = [feeds_raw] if isinstance(feeds_raw, str) else list(feeds_raw)

    n_raw = qs.get("n", qs.get("N", 0))
    n = n_raw if isinstance(n_raw, str) else str(n_raw)
    try:
        int_n = int(n)
    except ValueError as e:
        e.args = ("Could not parse the n parameter", *e.args)
        raise

    full_raw = qs.get("full", qs.get("FULL", False))
    return ParsedQS(feeds, int_n, bool(full_raw))


class MixedFeed:
    """
    Used to handle HTTP GET requests to all three endpoints: '/atom', '/rss',
    and '/json'

    Any errors that occur are returned in a custom HTTP header ('X-fm-errors')
    as a JSON hash.
    """

    def __init__(
        self,
        ftype: str = "atom",
        title: str = "FeedMixer feed",
        desc: str = "{type} feed created by FeedMixer.",
        sess: requests.Session = requests.Session(),
        timeout: int = DEFAULT_TIMEOUT,
        parser_cache: Optional[ParserCache] = None,
        max_feeds: int = DEFAULT_MAX_FEEDS,
        max_items: int = DEFAULT_MAX_ITEMS,
        sanitize_html: bool = True,
    ) -> None:
        """
        :param ftype: one of 'atom', 'rss', or 'json'
        :param title: the title of the generated feed
        :param desc: description of the generated feed (the '{type}' formatting
            parameter will be replaced by the value of `ftype`)
        :param sess: the requests.session object to use for making http GET requests.
        :param timeout: the timeout for http requests in seconds.
        :param parser_cache: A functools.lru_cache-wrapped feedparser.parse function for application-wide caching.
        :param max_feeds: the maximum number of feeds to fetch per request.
        :param max_items: the maximum number of entries to keep from each feed.
        :param sanitize_html: if True, sanitize entry HTML content to protect
            clients from untrusted feed content.
        """
        super().__init__()
        self.ftype = ftype
        self.title = title
        self.desc = desc.format(type=ftype)
        self.sess = sess
        self.timeout = timeout
        self.parser_cache = parser_cache
        self.max_feeds = max_feeds
        self.max_items = max_items
        self.sanitize_html = sanitize_html

    def on_get(self, req: falcon.Request, resp: falcon.Response) -> None:
        """
        Falcon GET handler.
        """
        feeds, n, full = parse_qs(req)

        # Let app know if no feeds were given
        if len(feeds) == 0:
            resp.append_header(
                "X-fm-errors", '"No feeds were provided in query string  parameters."'
            )

        summ = not full
        fm = FeedMixer(
            feeds=feeds,
            num_keep=n,
            prefer_summary=summ,
            title=self.title,
            desc=self.desc,
            link=req.uri,
            sess=self.sess,
            timeout=self.timeout,
            parser_cache=self.parser_cache,
            max_feeds=self.max_feeds,
            max_items=self.max_items,
            sanitize_html=self.sanitize_html,
        )

        # dynamically find and call appropriate method based on ftype:
        method_name = "{}_feed".format(self.ftype)
        method = getattr(fm, method_name)
        resp.text = method()

        if fm.error_urls:
            # There were errors; report them in the 'X-fm-errors' http header as
            # a url-encoded JSON hash
            error_dict = {}
            for url, e in fm.error_urls.items():
                err_str = str(e)
                if hasattr(e, "status"):
                    err_str += " ({})".format(e.status)
                error_dict[url] = err_str
            json_err = urllib.parse.quote(json.dumps(error_dict))
            resp.append_header("X-fm-errors", json_err)

        if self.ftype == "json":
            # special case content_type for JSON
            resp.content_type = "application/json"
        else:
            resp.content_type = "application/{}+xml".format(self.ftype)
        resp.status = falcon.HTTP_200


def wsgi_app(
    title: str = "FeedMixer feed",
    desc: str = "{type} feed created by FeedMixer.",
    sess: requests.Session = requests.Session(),
    allow_cors: bool = False,
    timeout: int = DEFAULT_TIMEOUT,
    parser_cache: Optional[ParserCache] = None,
    max_feeds: int = DEFAULT_MAX_FEEDS,
    max_items: int = DEFAULT_MAX_ITEMS,
    sanitize_html: bool = True,
) -> falcon.App:
    """
    Creates the Falcon api object (a WSGI-compliant callable)

    See `FeedMixer` docstring for parameter descriptions.
    """
    atom = MixedFeed(
        ftype="atom", title=title, desc=desc, sess=sess, timeout=timeout,
        parser_cache=parser_cache, max_feeds=max_feeds, max_items=max_items,
        sanitize_html=sanitize_html,
    )
    rss = MixedFeed(
        ftype="rss", title=title, desc=desc, sess=sess, timeout=timeout,
        parser_cache=parser_cache, max_feeds=max_feeds, max_items=max_items,
        sanitize_html=sanitize_html,
    )
    jsn = MixedFeed(
        ftype="json", title=title, desc=desc, sess=sess, timeout=timeout,
        parser_cache=parser_cache, max_feeds=max_feeds, max_items=max_items,
        sanitize_html=sanitize_html,
    )

    middleware = []
    if allow_cors:
        middleware.append(CORSComponent())

    api = falcon.App(middleware=middleware)
    api.add_route("/atom", atom)
    api.add_route("/rss", rss)
    api.add_route("/json", jsn)
    return api
