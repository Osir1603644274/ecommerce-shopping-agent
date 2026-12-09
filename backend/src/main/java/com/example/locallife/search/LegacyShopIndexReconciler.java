package com.example.locallife.search;
import com.example.locallife.shop.ShopRepository;
@org.springframework.stereotype.Component
@org.springframework.context.annotation.Profile("legacy-local-life")
@org.springframework.boot.autoconfigure.condition.ConditionalOnProperty(prefix="local-life.search",name="enabled",havingValue="true")
class LegacyShopIndexReconciler {
    private final ShopRepository shops;private final ElasticsearchGateway gateway;
    LegacyShopIndexReconciler(ShopRepository shops,ElasticsearchGateway gateway){this.shops=shops;this.gateway=gateway;}
    @org.springframework.scheduling.annotation.Scheduled(initialDelayString="${local-life.search.initial-reconcile-delay:PT10S}",fixedDelayString="${local-life.search.reconcile-delay:PT5M}")
    void reconcile(){gateway.ensureShopIndex();gateway.indexShops(shops.findAll());}
}
