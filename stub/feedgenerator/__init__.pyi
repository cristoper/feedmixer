"""Minimal type stubs for the untyped `feedgenerator` package."""

from typing import Any, Dict, List, Optional, Union


class Enclosure:
    def __init__(self, url: str, length: Union[str, int], mime_type: str) -> None: ...

    url: str
    length: Union[str, int]
    mime_type: str


class SyndicationFeed:
    def __init__(
        self,
        title: str,
        link: str,
        description: str,
        language: Optional[str] = None,
        author_email: Optional[str] = None,
        author_name: Optional[str] = None,
        author_link: Optional[str] = None,
        **kwargs: Any,
    ) -> None: ...

    feed: Dict[str, Any]
    items: List[Dict[str, Any]]

    def add_item(self, **kwargs: Any) -> None: ...

    def write(self, outfile: Any, encoding: str) -> None: ...

    def writeString(self, encoding: str) -> str: ...


class RssFeed(SyndicationFeed): ...


class Rss201rev2Feed(RssFeed): ...


class Atom1Feed(SyndicationFeed): ...
