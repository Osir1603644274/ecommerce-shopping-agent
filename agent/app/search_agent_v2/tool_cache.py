"""Bounded, process-local results for frozen scoring models.

Quotes, inventory, user state and decisions never enter this cache. Asset changes
require restarting the version-bound worker, just as its loaded models do.
"""
from collections import OrderedDict
from copy import deepcopy


class FrozenToolCache:
    def __init__(self, capacity=96):
        self.capacity=capacity
        self.entries=OrderedDict()

    def key(self, request):
        tool=request.get('tool')
        if tool not in ('colbert','ce'):return None
        return tool,request['query'],tuple((p['id'],p['title'],p['brand'],tuple(p['categories']))
                                         for p in request['products'])

    def get(self, request):
        key=self.key(request)
        if key not in self.entries:return None
        self.entries.move_to_end(key)
        return deepcopy(self.entries[key])

    def score_subset(self, request):
        key = self.key(request)
        if key is None or len(key) != 3:
            return [], {}
        missing = set(key[2])
        found, metadata = {}, {}
        for cached_key, result in reversed(self.entries.items()):
            if len(cached_key) != 3 or cached_key[:2] != key[:2]:
                continue
            scores = result.get("scores")
            if not isinstance(scores, list) or len(scores) != len(cached_key[2]):
                continue
            for item, score in zip(cached_key[2], scores):
                if item in missing:
                    if not found:
                        metadata = {name: value for name, value in result.items() if name != "scores"}
                    found[item] = score
                    missing.remove(item)
            if not missing:
                break
        return [found.get(item) for item in key[2]], deepcopy(metadata)

    def put(self, request, result):
        key=self.key(request)
        if key is None:return
        self.entries[key]=deepcopy(result)
        self.entries.move_to_end(key)
        while len(self.entries)>self.capacity:self.entries.popitem(last=False)
