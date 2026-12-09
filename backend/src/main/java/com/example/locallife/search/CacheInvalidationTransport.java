package com.example.locallife.search;

interface CacheInvalidationTransport {
    void publish(String id,String invalidation);
}
