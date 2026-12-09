package com.example.locallife.ordering;

import com.example.locallife.catalogcontract.CommerceCatalogReadService;
import com.example.locallife.review.ReviewVectorSyncClient;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.context.ApplicationContext;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.transaction.annotation.Transactional;
import java.time.LocalDateTime;
import java.util.UUID;
import static org.assertj.core.api.Assertions.*;

@SpringBootTest(properties="local-life.order.expiry-enabled=false")
@Transactional
class CommerceIsolationTests {
    @Autowired ApplicationContext context;
    @Autowired CommerceCatalogReadService catalog;
    @Autowired OrderMapper mapper;
    @Autowired OrderService orders;
    @Autowired com.example.locallife.inventory.InventoryService inventory;
    @Autowired JdbcTemplate jdbc;
    @MockitoBean ReviewVectorSyncClient reviews;

    @Test void defaultRuntimeDoesNotLoadLegacyCapabilities() {
        for(String bean : new String[]{"shopController","shopTypeController","shopService","shopCache","shopGeoCache",
                "reviewController","reviewService","shopRecommendationController","shopRecommendationService","legacyLocalDealCatalog"})
            assertThat(context.containsBean(bean)).as(bean).isFalse();
        assertThatThrownBy(()->catalog.requireItem("LOCAL_DEAL",1L)).hasMessageContaining("仅支持 PRODUCT");
    }

    @Test void historicalLocalDealSnapshotRemainsReadableAndCancellable() {
        String id=UUID.randomUUID().toString(), user=UUID.randomUUID().toString();
        jdbc.update("INSERT INTO user_account(id,username,password_hash,enabled,token_version) VALUES(?,?,'unused',TRUE,0)",user,user);
        mapper.insertOrder(new CustomerOrder(id,"L"+id.substring(0,20),user,"old-key","legacy-hash","PENDING_PAYMENT",100L,0L,100L,"CNY",null,
                LocalDateTime.now().plusMinutes(15),null,null,null,0L,null,null));
        mapper.insertItem(new OrderItem(null,id,"LOCAL_DEAL",1L,"历史到店消费快照",100L,1,100L,"{}"));
        inventory.createStock("LOCAL_DEAL",1L,5);
        inventory.reserve(id,"LOCAL_DEAL",1L,1,LocalDateTime.now().plusMinutes(15));
        assertThat(orders.get(id,user,false).items().get(0).titleSnapshot()).isEqualTo("历史到店消费快照");
        assertThat(orders.getByIdempotencyKey("old-key",user).id()).isEqualTo(id);
        assertThat(orders.cancel(id,user,false).status()).isEqualTo("CANCELLED");
    }
}

