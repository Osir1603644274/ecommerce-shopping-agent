package com.example.locallife.product;

import com.example.locallife.common.ApiResponse;
import com.example.locallife.common.ResourceNotFoundException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.*;
import java.util.*;

@RestController
public class ProductOfferController {
    private final ProductRepository products;
    private final JdbcTemplate jdbc;
    private com.example.locallife.inventory.InventoryReadPort remoteInventory;
    @org.springframework.beans.factory.annotation.Autowired(required=false)
    public void setRemoteInventory(com.example.locallife.inventory.InventoryReadPort client){this.remoteInventory=client;}
    public ProductOfferController(ProductRepository products,JdbcTemplate jdbc) {
        this.products=products;this.jdbc=jdbc;
    }
    @GetMapping("/api/products/{id}/offer")
    public ApiResponse<View> get(@PathVariable long id) {
        var p=products.findById(id).orElseThrow(()->new ResourceNotFoundException("商品不存在"));
        Long price=p.priceMinor();
        Stock stock;
        if(remoteInventory==null)stock=CatalogReadBudget.query(jdbc,"SELECT s.available_quantity,i.product_id AS imported_id FROM inventory_stock s LEFT JOIN external_catalog_identity i ON i.product_id=s.item_id WHERE s.item_type='PRODUCT' AND s.item_id=?",
            (rs,n)->new Stock(rs.getInt("available_quantity"),rs.getObject("imported_id")!=null),id).stream().findFirst().orElse(null);
        else {
            var rows=remoteInventory.stocks("PRODUCT",java.util.List.of(id));
            boolean imported=!CatalogReadBudget.query(jdbc,"SELECT product_id FROM external_catalog_identity WHERE product_id=?",(rs,n)->rs.getLong(1),id).isEmpty();
            stock=rows.isEmpty()?null:new Stock(rows.get(0).availableQuantity(),imported);
        }
        Integer available=stock==null?null:stock.available();
        boolean active="ACTIVE".equals(p.lifecycleStatus());
        return ApiResponse.ok(new View(price,p.currency(),"local_simulated",available,
            active && price!=null && price>0 && available!=null && available>0,p.lifecycleStatus(),stock!=null && stock.imported()));
    }
    /** One current inventory read per bounded source batch; never a cached checkout quote. */
    public Map<Long,View> batch(List<Long> ids) {
        if(ids.isEmpty())return Map.of();
        if(ids.size()>20)throw new IllegalArgumentException("offer batch exceeds source resolution bound");
        var unique=ids.stream().distinct().toList();
        return batchResolved(products.findByIds(unique).stream().map(p->new Basis(p.id(),
            p.priceMinor(),p.currency(),p.lifecycleStatus())).toList());
    }
    /** Fresh source-resolution SQL already supplied these fields; do not reload full product rows. */
    Map<Long,View> batchResolved(List<Basis> resolved) {
        if(resolved.isEmpty())return Map.of();
        if(resolved.size()>20)throw new IllegalArgumentException("offer batch exceeds source resolution bound");
        var unique=resolved.stream().map(Basis::id).distinct().toList();
        String placeholders=String.join(",",Collections.nCopies(unique.size(),"?"));
        Map<Long,Stock> stock=new HashMap<>();
        var stockEvent=com.example.locallife.diagnostics.BackendTrace.start("inventory","批量核验可售库存");
        try { if(remoteInventory==null) {
            var rows=CatalogReadBudget.query(jdbc,"SELECT s.item_id,s.available_quantity,i.product_id AS imported_id FROM inventory_stock s LEFT JOIN external_catalog_identity i ON i.product_id=s.item_id WHERE s.item_type='PRODUCT' AND s.item_id IN ("+placeholders+")",
                (rs,n)->Map.entry(rs.getLong("item_id"),new Stock(rs.getInt("available_quantity"),rs.getObject("imported_id")!=null)),unique.toArray());
            rows.forEach(row->stock.put(row.getKey(),row.getValue()));
        } else {
            var imported=new HashSet<>(CatalogReadBudget.query(jdbc,"SELECT product_id FROM external_catalog_identity WHERE product_id IN ("+placeholders+")",(rs,n)->rs.getLong(1),unique.toArray()));
            remoteInventory.stocks("PRODUCT",unique).forEach(row->stock.put(row.itemId(),new Stock(row.availableQuantity(),imported.contains(row.itemId()))));
        }
        com.example.locallife.diagnostics.BackendTrace.finish(stockEvent,"returned",stock.size());
        } catch (RuntimeException ex) {
            com.example.locallife.diagnostics.BackendTrace.finish(stockEvent,"failed",null); throw ex;
        }
        Map<Long,View> result=new LinkedHashMap<>();
        for(var p:resolved) {
            Long price=p.priceMinor();
            var s=stock.get(p.id());Integer available=s==null?null:s.available();
            result.put(p.id(),new View(price,p.currency(),"local_simulated",available,
                "ACTIVE".equals(p.lifecycleStatus()) && price!=null && price>0 && available!=null && available>0,
                p.lifecycleStatus(),s!=null && s.imported()));
        }
        return result;
    }
    record Basis(long id, Long priceMinor, String currency, String lifecycleStatus) { }
    private record Stock(Integer available,boolean imported) { }
    public record View(Long priceMinor,String currency,String kind,Integer available,boolean canPurchase,String lifecycleStatus,boolean externalCatalogEligible) {
        public View(Long priceMinor,String currency,String kind,Integer available,boolean canPurchase,String lifecycleStatus) {
            this(priceMinor,currency,kind,available,canPurchase,lifecycleStatus,false);
        }
    }
}
