from feedgenerator import SyndicationFeed
from typing import Any, Dict


class JSONFeed(SyndicationFeed):
    def add_root_elements(self, handler: Any = None) -> Dict[str, Any]: ...

    def add_item_elements(self, item: Dict[str, Any], handler: Any = None) -> Dict[str, Any]: ...
