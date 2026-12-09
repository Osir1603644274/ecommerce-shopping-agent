package com.example.locallife.ordering;

import org.junit.jupiter.api.Test;
import org.springframework.mock.web.*;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.datatype.jsr310.JavaTimeModule;
import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import java.util.concurrent.*;
import static org.assertj.core.api.Assertions.*;

class TradeAdmissionFilterTests {
    @Test void overloadIsRejectedBeforeBusinessAndCapacityReturnsAfterFailure() throws Exception {
        var registry=new SimpleMeterRegistry();var filter=new TradeAdmissionFilter(1,new ObjectMapper().registerModule(new JavaTimeModule()),registry);
        var entered=new CountDownLatch(1);var release=new CountDownLatch(1);
        var pool=Executors.newSingleThreadExecutor();
        try {
            var first=pool.submit(()->{
                try{filter.doFilter(new MockHttpServletRequest("POST","/api/orders"),new MockHttpServletResponse(),(req,res)->{
                    entered.countDown();try{release.await(5,TimeUnit.SECONDS);}catch(InterruptedException e){Thread.currentThread().interrupt();}
                    throw new jakarta.servlet.ServletException("business failed");
                });}catch(Exception ignored){}
            });
            assertThat(entered.await(3,TimeUnit.SECONDS)).isTrue();
            var response=new MockHttpServletResponse();
            filter.doFilter(new MockHttpServletRequest("POST","/api/payments/orders/test"),response,(req,res)->{throw new AssertionError("overload entered business");});
            assertThat(response.getStatus()).isEqualTo(503);assertThat(response.getHeader("Retry-After")).isEqualTo("1");
            assertThat(registry.counter("local.life.trade.admission.rejections").count()).isEqualTo(1);
            release.countDown();first.get(5,TimeUnit.SECONDS);
            var next=new MockHttpServletResponse();filter.doFilter(new MockHttpServletRequest("POST","/api/orders"),next,(req,res)->((jakarta.servlet.http.HttpServletResponse)res).setStatus(201));
            assertThat(next.getStatus()).isEqualTo(201);
        } finally {release.countDown();pool.shutdownNow();}
    }
}
