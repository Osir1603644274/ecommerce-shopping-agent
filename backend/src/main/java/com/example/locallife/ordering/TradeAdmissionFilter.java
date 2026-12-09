package com.example.locallife.ordering;

import com.example.locallife.common.ApiResponse;
import com.fasterxml.jackson.databind.ObjectMapper;
import io.micrometer.core.instrument.Counter;
import io.micrometer.core.instrument.MeterRegistry;
import jakarta.servlet.*;
import jakarta.servlet.http.*;
import java.io.IOException;
import java.util.concurrent.Semaphore;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

/** Leave JDBC capacity for reads/recovery instead of queuing every write into Hikari. */
@Component
@Order(Ordered.LOWEST_PRECEDENCE-10)
@ConditionalOnProperty(name="local-life.deployment.role",havingValue="trade")
public class TradeAdmissionFilter extends OncePerRequestFilter {
    private final Semaphore permits;
    private final ObjectMapper json;
    private final Counter rejected;
    public TradeAdmissionFilter(@Value("${local-life.trade.max-concurrent-writes:2}") int limit,
                                ObjectMapper json,MeterRegistry registry) {
        if(limit<1 || limit>64)throw new IllegalArgumentException("invalid trade write capacity");
        permits=new Semaphore(limit);this.json=json;
        rejected=Counter.builder("local.life.trade.admission.rejections").register(registry);
    }
    @Override protected boolean shouldNotFilter(HttpServletRequest request) {
        if(!"POST".equals(request.getMethod()))return true;
        String path=request.getRequestURI();
        return !(path.equals("/api/orders") || path.startsWith("/api/orders/") && !path.equals("/api/orders/preview")
            || path.startsWith("/api/payments/") || path.startsWith("/api/after-sales/"));
    }
    @Override protected void doFilterInternal(HttpServletRequest request,HttpServletResponse response,FilterChain chain)
            throws ServletException,IOException {
        if(!permits.tryAcquire()) {
            rejected.increment();response.setStatus(503);response.setHeader("Retry-After","1");
            response.setContentType("application/json");response.setCharacterEncoding("UTF-8");
            json.writeValue(response.getWriter(),ApiResponse.fail("交易服务繁忙，请使用原幂等键稍后回查或重试"));
            return;
        }
        try{chain.doFilter(request,response);}finally{permits.release();}
    }
}
