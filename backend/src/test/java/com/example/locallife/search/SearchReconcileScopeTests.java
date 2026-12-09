package com.example.locallife.search;
import com.example.locallife.product.ProductRepository;
import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import org.junit.jupiter.api.Test;
import java.util.List;
import static org.mockito.Mockito.*;

class SearchReconcileScopeTests {
    @Test void scopedDeploymentDoesNotScanWholeTradingCatalog() {
        var products=mock(ProductRepository.class);
        var gateway=mock(ElasticsearchGateway.class);
        var properties=new SearchProperties(true,null,null,null,null,0,null,null,100);
        var target=new SearchIndexReconciler(gateway,products,properties,new SimpleMeterRegistry());
        target.setReconcileCatalogVersion("frozen");
        when(products.findPublishedByIdAfter("frozen",0,100)).thenReturn(List.of());
        target.reconcile();
        verify(products).findPublishedByIdAfter("frozen",0,100);
        verify(products,never()).findByIdAfter(anyLong(),anyInt());
        verify(gateway).ensureProductIndex();
        verify(gateway,never()).ensureShopIndex();
        verify(gateway,never()).indexShops(anyList());
    }
}
