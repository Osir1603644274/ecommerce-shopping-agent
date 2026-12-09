package com.example.locallife.product;

import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import java.util.Optional;
import java.util.UUID;
import static org.mockito.Mockito.*;
import static org.assertj.core.api.Assertions.*;

class ProductOfferAbsenceTests {
    @Test void missingPriceCannotBePurchased() { check(null,false); }
    @Test void zeroPriceCannotBePurchased() { check(0L,false); }
    @Test void negativePriceCannotBePurchased() { check(-1L,false); }
    @Test void positiveProductPriceIsTheOnlyQuote() { check(1500L,true); }
    private void check(Long price,boolean available) {
        var products=mock(ProductRepository.class);var product=mock(Product.class);
        when(products.findById(7L)).thenReturn(Optional.of(product));
        when(product.priceMinor()).thenReturn(price);
        when(product.lifecycleStatus()).thenReturn("ACTIVE");when(product.currency()).thenReturn("CNY");
        var jdbc=new JdbcTemplate(new DriverManagerDataSource("jdbc:h2:mem:"+UUID.randomUUID()+";DB_CLOSE_DELAY=-1","sa",""));
        jdbc.execute("CREATE TABLE inventory_stock(item_type VARCHAR(32),item_id BIGINT,available_quantity INT)");
        jdbc.execute("CREATE TABLE external_catalog_identity(product_id BIGINT)");
        jdbc.execute("INSERT INTO inventory_stock VALUES('PRODUCT',7,10)");
        var result=new ProductOfferController(products,jdbc).get(7).data();
        assertThat(result.priceMinor()).isEqualTo(price);assertThat(result.canPurchase()).isEqualTo(available);
        assertThat(result.externalCatalogEligible()).isFalse();
    }
}
