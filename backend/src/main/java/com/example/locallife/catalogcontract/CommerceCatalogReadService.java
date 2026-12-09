package com.example.locallife.catalogcontract;

import com.example.locallife.common.InvalidBusinessStateException;
import com.example.locallife.common.ResourceNotFoundException;
import com.example.locallife.ordering.CommerceItemSnapshot;
import com.example.locallife.product.Product;
import com.example.locallife.product.ProductRepository;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.stereotype.Service;

import java.util.Map;

@Service
public class CommerceCatalogReadService {
    private final ProductRepository products;
    private final org.springframework.beans.factory.ObjectProvider<LegacyLocalDealCatalog> legacy;
    private final ObjectMapper json;
    private com.example.locallife.support.SaleSpecificationRegistry supportSpecifications;

    @org.springframework.beans.factory.annotation.Autowired
    public void setSupportSpecifications(com.example.locallife.support.SaleSpecificationRegistry registry) {
        this.supportSpecifications=registry;
    }

    public CommerceCatalogReadService(ProductRepository products, ObjectMapper json,
            org.springframework.beans.factory.ObjectProvider<LegacyLocalDealCatalog> legacy) {
        this.products=products; this.json=json; this.legacy=legacy;
    }

    public CommerceItemSnapshot requireItem(String rawItemType, Long itemId) {
        String itemType = rawItemType == null ? "" : rawItemType.strip().toUpperCase();
        if ("PRODUCT".equals(itemType)) {
            return product(itemId);
        }
        if ("LOCAL_DEAL".equals(itemType)) {
            var adapter=legacy.getIfAvailable();
            if(adapter!=null) return adapter.requireItem(itemId);
            throw new InvalidBusinessStateException("当前电商入口仅支持 PRODUCT 新建订单");
        }
        throw new InvalidBusinessStateException("仅支持 PRODUCT 或 LOCAL_DEAL");
    }

    private CommerceItemSnapshot product(Long itemId) {
        Product product = products.findById(itemId)
                .orElseThrow(() -> new ResourceNotFoundException("商品不存在"));
        if (!"ACTIVE".equals(product.lifecycleStatus())) {
            throw new InvalidBusinessStateException("商品已退出在售目录，不能创建新订单");
        }
        if (product.priceMinor() == null || product.priceMinor() <= 0) {
            throw new InvalidBusinessStateException("商品缺少有效售价，不能创建订单");
        }
        long version = product.entityVersion() == null ? 0 : product.entityVersion();
        return new CommerceItemSnapshot(
                "PRODUCT", product.id(), product.title(), product.priceMinor(),
                product.currency(), version,
                productEvidence(product, "local_simulated")
        );
    }

    private String productEvidence(Product product,String priceKind) {
        String result=evidence("product",product.source(),product.provenanceUrl(),priceKind,product.datasetRevision());
        return supportSpecifications==null?result:supportSpecifications.enrich(product.id(),result);
    }

    private String evidence(
            String type,
            String source,
            String provenance,
            String priceKind,
            String revision
    ) {
        try {
            return json.writeValueAsString(Map.of(
                    "type", safe(type),
                    "source", safe(source),
                    "provenance", safe(provenance),
                    "priceKind", safe(priceKind),
                    "revision", safe(revision)
            ));
        } catch (JsonProcessingException exception) {
            throw new IllegalStateException("订单证据快照序列化失败", exception);
        }
    }

    private static String safe(String value) {
        return value == null ? "" : value;
    }
}
