package com.example.locallife.product;

import com.example.locallife.common.ApiResponse;
import jakarta.validation.Valid;
import jakarta.validation.constraints.NotEmpty;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Pattern;
import jakarta.validation.constraints.Size;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.*;
import java.util.*;

/** Public read-only resolution. A document is not authorization to create an order. */
@RestController
public class ProductSourceResolutionController {
    private final JdbcTemplate jdbc;
    private static final String SELECT = "SELECT p.id,p.source,p.source_item_id,i.raw_sha,"
        +"p.price_minor,p.currency,p.lifecycle_status "
        +"FROM product p JOIN external_catalog_identity i ON i.product_id=p.id ";
    private ProductOfferController offers;
    private ProductSourceCache cache;
    @org.springframework.beans.factory.annotation.Autowired(required=false)
    public void setOffers(ProductOfferController offers){this.offers=offers;}
    @org.springframework.beans.factory.annotation.Autowired(required=false)
    public void setCache(ProductSourceCache cache){this.cache=cache;}
    public ProductSourceResolutionController(JdbcTemplate jdbc) { this.jdbc=jdbc; }

    @org.springframework.beans.factory.annotation.Autowired(required=false)
    private BrowseQuoteCache browseCache;

    @PostMapping("/api/products/resolve-sources")
    public ApiResponse<List<Resolved>> resolve(@Valid @RequestBody Request request) {
        var identities=request.identities().stream().distinct().toList();
        boolean includeOffers = Boolean.TRUE.equals(request.includeOffers());
        boolean nativeKeys = Boolean.TRUE.equals(request.nativeKeys());
        if (nativeKeys && identities.stream().anyMatch(i -> !"kuaisearch".equals(i.source())))
            throw new org.springframework.web.server.ResponseStatusException(
                org.springframework.http.HttpStatus.BAD_REQUEST, "原生商品编号仅适用于 KuaiSearch");
        if (Boolean.TRUE.equals(request.displayOnly())) {
            if (!includeOffers || browseCache == null || (!nativeKeys && cache == null))
                throw new org.springframework.web.server.ResponseStatusException(
                    org.springframework.http.HttpStatus.SERVICE_UNAVAILABLE, "展示报价缓存不可用");
            var rows = nativeKeys
                ? browseCache.lookup(identities, this::nativeIds,
                    ids -> resolveNative(ids, true, System.currentTimeMillis()), true)
                : browseCache.lookup(identities, cache::getIds, this::loadBrowseOffers, false);
            return ApiResponse.ok(rows);
        }
        return ApiResponse.ok(nativeKeys ? resolveNative(identities, includeOffers, null)
                                        : resolveCurrent(identities, includeOffers, null));
    }

    private Map<Identity,Long> nativeIds(List<Identity> identities) {
        var ids = new LinkedHashMap<Identity,Long>();
        identities.forEach(i -> ids.put(i, Long.parseLong(i.sourceItemId())));
        return ids;
    }

    private List<Resolved> resolveNative(List<Identity> identities, boolean includeOffers, Long quotedAt) {
        var ids = nativeIds(identities);
        String sql = SELECT + "WHERE p.id IN (" + String.join(",", Collections.nCopies(ids.size(), "?"))
            + ") AND p.lifecycle_status='ACTIVE'";
        var verified = new HashMap<Identity,SourceRow>();
        for (var row : query(sql, new ArrayList<Object>(ids.values()))) {
            if (Objects.equals(ids.get(row.identity()), row.basis().id())) verified.put(row.identity(), row);
        }
        return quote(identities, verified, includeOffers, quotedAt);
    }

    private List<Resolved> loadBrowseOffers(List<Identity> identities) {
        return resolveCurrent(identities, true, System.currentTimeMillis());
    }

    private List<Resolved> resolveCurrent(List<Identity> identities, boolean includeOffers, Long quotedAt) {
        var resolved=new LinkedHashMap<Identity,SourceRow>();
        var hints=cache==null?Map.<Identity,Long>of():cache.getIds(identities);
        if(!hints.isEmpty()) {
            var ids=hints.values().stream().distinct().toList();
            String sql=SELECT+"WHERE p.id IN ("+String.join(",",Collections.nCopies(ids.size(),"?"))
                +") AND p.lifecycle_status='ACTIVE'";
            for(var row:query(sql,new ArrayList<Object>(ids))) {
                // Redis and L1 contain location hints, never proof of identity or permission to purchase.
                if(Objects.equals(hints.get(row.identity()),row.basis().id())) resolved.put(row.identity(),row);
            }
            cache.evict(hints.keySet().stream().filter(identity->!resolved.containsKey(identity)).toList());
        }
        var missing=identities.stream().filter(identity->!resolved.containsKey(identity)).toList();
        if(!missing.isEmpty()) {
            var parameters=new ArrayList<Object>();
            var clauses=new ArrayList<String>();
            for(Identity identity:missing) {
                clauses.add("(p.source=? AND p.source_item_id=? AND i.raw_sha=?)");
                parameters.add(identity.source());parameters.add(identity.sourceItemId());
                parameters.add(HexFormat.of().parseHex(identity.rawSha256()));
            }
            var fresh=new LinkedHashMap<Identity,Long>();
            for(var row:query(SELECT+"WHERE ("+String.join(" OR ",clauses)+") AND p.lifecycle_status='ACTIVE'",parameters)) {
                resolved.put(row.identity(),row);
                fresh.put(row.identity(),row.basis().id());
            }
            if(cache!=null)cache.putIds(fresh);
        }
        return quote(identities, resolved, includeOffers, quotedAt);
    }

    private List<Resolved> quote(List<Identity> identities, Map<Identity,SourceRow> resolved,
                                 boolean includeOffers, Long quotedAt) {
        var rows=identities.stream().map(resolved::get).filter(Objects::nonNull).toList();
        Map<Long,ProductOfferController.View> quotes=includeOffers && offers!=null
            ?offers.batchResolved(rows.stream().map(SourceRow::basis).toList()):Map.of();
        return rows.stream().map(row -> new Resolved(Long.toString(row.basis().id()),
            row.identity().source(), row.identity().sourceItemId(), row.identity().rawSha256(),
            quotes.get(row.basis().id()), quotedAt)).toList();
    }
    private List<SourceRow> query(String sql,List<Object> parameters) {
        var event=com.example.locallife.diagnostics.BackendTrace.start("sql","批量核验来源、在售状态与价格");
        try { var rows=jdbc.query(sql,statement->{
            for(int i=0;i<parameters.size();i++) statement.setObject(i+1,parameters.get(i));
            CatalogReadBudget.apply(statement);
        },(rs,n)->new SourceRow(new Identity(rs.getString("source"),rs.getString("source_item_id"),
            HexFormat.of().formatHex(rs.getBytes("raw_sha"))),new ProductOfferController.Basis(rs.getLong("id"),
            rs.getObject("price_minor",Long.class),rs.getString("currency"),rs.getString("lifecycle_status"))));
            com.example.locallife.diagnostics.BackendTrace.finish(event,"returned",rows.size());
            return rows;
        } catch (RuntimeException ex) {
            com.example.locallife.diagnostics.BackendTrace.finish(event,"failed",null); throw ex;
        }
    }
    private record SourceRow(Identity identity,ProductOfferController.Basis basis) { }
    public record Identity(
        @NotNull @Pattern(regexp="kuaisearch|multicpr") String source,
        @NotNull @Pattern(regexp="[1-9][0-9]{0,11}") String sourceItemId,
        @NotNull @Pattern(regexp="[a-f0-9]{64}") String rawSha256) { }
    public record Request(@NotEmpty @Size(max=20) List<@NotNull @Valid Identity> identities,Boolean includeOffers,Boolean displayOnly,Boolean nativeKeys) {
        public Request(List<Identity> identities,Boolean includeOffers,Boolean displayOnly){this(identities,includeOffers,displayOnly,false);}
        public Request(List<Identity> identities,Boolean includeOffers){this(identities,includeOffers,false);}
        public Request(List<Identity> identities){this(identities,false);}
    }
    public record Resolved(String productId,String source,String sourceItemId,String rawSha256,ProductOfferController.View offer,Long quotedAtMs) {
        public Resolved(String productId,String source,String sourceItemId,String rawSha256,ProductOfferController.View offer){this(productId,source,sourceItemId,rawSha256,offer,null);}
        public Resolved(String productId,String source,String sourceItemId,String rawSha256){this(productId,source,sourceItemId,rawSha256,null);}
    }
}
