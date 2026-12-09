package com.example.locallife.catalogcontract;
import com.example.locallife.ordering.CommerceItemSnapshot;
import com.example.locallife.shop.ShopRepository;
import com.example.locallife.common.*;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.util.Map;
@org.springframework.stereotype.Component
@org.springframework.context.annotation.Profile("legacy-local-life")
class LegacyLocalDealCatalog {
    private final ShopRepository shops; private final ObjectMapper json;
    LegacyLocalDealCatalog(ShopRepository shops,ObjectMapper json){this.shops=shops;this.json=json;}
    CommerceItemSnapshot requireItem(Long id){
        var shop=shops.findById(id).orElseThrow(()->new ResourceNotFoundException("本地生活商品不存在"));
        if(shop.avgPrice()==null || shop.avgPrice()<0) throw new InvalidBusinessStateException("本地生活商品缺少有效价格");
        try {return new CommerceItemSnapshot("LOCAL_DEAL",id,shop.name()+" 到店消费",Math.multiplyExact(shop.avgPrice().longValue(),100L),"CNY",0,
            json.writeValueAsString(Map.of("type","local_deal","source",safe(shop.source()),"provenance",safe(shop.sourceEntityId()),"priceStatus","shop_avg_price","revision",safe(shop.localizationVersion()))));}
        catch(com.fasterxml.jackson.core.JsonProcessingException e){throw new IllegalStateException(e);}
    }
    private static String safe(String value){return value==null?"":value;}
}
