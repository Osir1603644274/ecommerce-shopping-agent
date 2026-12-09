package com.example.locallife.product;

import com.example.locallife.common.ApiResponse;
import org.springframework.jdbc.core.namedparam.MapSqlParameterSource;
import org.springframework.jdbc.core.namedparam.NamedParameterJdbcTemplate;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.server.ResponseStatusException;

import java.util.ArrayList;
import java.util.List;

import static org.springframework.http.HttpStatus.BAD_REQUEST;

/** Read the same price column that backs commerce offers. Limit only after applying the scope. */
@RestController
public class GuideCatalogController {
    private static final int LIMIT = 160;
    private final NamedParameterJdbcTemplate jdbc;

    public GuideCatalogController(NamedParameterJdbcTemplate jdbc) {
        this.jdbc = jdbc;
    }

    @GetMapping("/api/products/guide-candidates")
    public ApiResponse<List<String>> candidates(
            @RequestParam(required = false) List<String> brands,
            @RequestParam(required = false) List<String> excludedBrands,
            @RequestParam(required = false) List<String> level1,
            @RequestParam(required = false) List<String> level2,
            @RequestParam(required = false) List<String> level3,
            @RequestParam(required = false) Long minPrice,
            @RequestParam(required = false) Long maxPrice,
            @RequestParam(required = false) List<Long> documentIds) {
        var params = new MapSqlParameterSource();
        var filters = new ArrayList<String>();
        addNames(filters, params, "brand IN", "brands", brands);
        addNames(filters, params, "brand NOT IN", "excludedBrands", excludedBrands);
        var categories = new ArrayList<String>();
        addNames(categories, params, "category_l1 IN", "level1", level1);
        addNames(categories, params, "category_l2 IN", "level2", level2);
        addNames(categories, params, "category_l3 IN", "level3", level3);
        if (!categories.isEmpty()) filters.add("(" + String.join(" OR ", categories) + ")");
        if (minPrice != null) {
            filters.add("price_minor >= :minPrice");
            params.addValue("minPrice", minPrice);
        }
        if (maxPrice != null) {
            filters.add("price_minor <= :maxPrice");
            params.addValue("maxPrice", maxPrice);
        }
        if (filters.isEmpty() || (documentIds != null && (documentIds.isEmpty() || documentIds.size() > 256))) {
            throw new ResponseStatusException(BAD_REQUEST, "Invalid catalog scope");
        }
        if (documentIds != null) {
            filters.add("id IN (:ids)");
            params.addValue("ids", documentIds);
        }
        var sql = "SELECT /*+ MAX_EXECUTION_TIME(3500) */ source_item_id FROM product WHERE "
                + String.join(" AND ", filters)
                + " AND source='kuaisearch' AND lifecycle_status='ACTIVE' AND currency='CNY'";
        return ApiResponse.ok(jdbc.queryForList(sql + " LIMIT " + LIMIT, params, String.class));
    }

    private static void addNames(List<String> clauses, MapSqlParameterSource params,
                                 String predicate, String key, List<String> values) {
        if (values == null || values.isEmpty()) return;
        if (values.size() > 128 || values.stream().anyMatch(v -> v.isBlank() || v.length() > 128)) {
            throw new ResponseStatusException(BAD_REQUEST, "Invalid catalog field");
        }
        clauses.add(predicate + " (:" + key + ")");
        params.addValue(key, values);
    }
}
