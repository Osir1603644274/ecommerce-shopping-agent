package com.example.locallife.product;

import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import com.example.locallife.inventory.*;
import java.util.*;
import static org.mockito.Mockito.*;
import static org.assertj.core.api.Assertions.*;

class ProductBatchOfferTests {
    @Test void boundedBatchUsesOneInventoryReadAndPreservesPriceAndAvailability() {
        var jdbc=new JdbcTemplate(new DriverManagerDataSource("jdbc:h2:mem:"+UUID.randomUUID()+";DB_CLOSE_DELAY=-1","sa",""));
        jdbc.execute("CREATE TABLE external_catalog_identity(product_id BIGINT PRIMARY KEY)");
        jdbc.execute("INSERT INTO external_catalog_identity VALUES(1)");
        var products=mock(ProductRepository.class);var inventory=mock(InventoryReadPort.class);
        var a=product(1L,1500L,"ACTIVE");var b=product(2L,2400L,"ACTIVE");var c=product(3L,null,"ACTIVE");
        var ids=List.of(1L,2L,3L);
        when(products.findByIds(ids)).thenReturn(List.of(a,b,c));
        when(inventory.stocks("PRODUCT",ids)).thenReturn(List.of(new InventoryStock(11L,"PRODUCT",1L,5,5,0,0,1L),new InventoryStock(12L,"PRODUCT",2L,5,0,0,5,2L)));
        var controller=new ProductOfferController(products,jdbc);controller.setRemoteInventory(inventory);
        var rows=controller.batch(ids);
        assertThat(rows.get(1L).priceMinor()).isEqualTo(1500);assertThat(rows.get(1L).canPurchase()).isTrue();
        assertThat(rows.get(1L).externalCatalogEligible()).isTrue();
        assertThat(rows.get(2L).priceMinor()).isEqualTo(2400);assertThat(rows.get(2L).canPurchase()).isFalse();
        assertThat(rows.get(3L).priceMinor()).isNull();assertThat(rows.get(3L).available()).isNull();
        verify(inventory,times(1)).stocks("PRODUCT",ids);verifyNoMoreInteractions(inventory);
        assertThatThrownBy(()->controller.batch(Collections.nCopies(21,1L))).isInstanceOf(IllegalArgumentException.class);
    }
    private Product product(long id,Long price,String status) {
        var p=mock(Product.class);when(p.id()).thenReturn(id);
        when(p.priceMinor()).thenReturn(price);when(p.currency()).thenReturn("CNY");when(p.lifecycleStatus()).thenReturn(status);return p;
    }
}
