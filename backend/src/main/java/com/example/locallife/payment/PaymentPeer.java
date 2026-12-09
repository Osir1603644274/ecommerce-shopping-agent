package com.example.locallife.payment;

import com.example.locallife.common.*;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.client.SimpleClientHttpRequestFactory;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.HttpStatusCodeException;
import java.util.function.Supplier;

public class PaymentPeer {
    final RestClient http;
    public PaymentPeer(String url,String token) {
        if(token == null || token.length()<32) throw new IllegalStateException("Internal service token required");
        var factory=new SimpleClientHttpRequestFactory();
        factory.setConnectTimeout(1500);
        factory.setReadTimeout(3500);
        http=RestClient.builder().baseUrl(url).requestFactory(factory)
                .defaultHeader("X-Internal-Service-Token",token).build();
    }
    static <T> T call(Supplier<T> operation) {
        try { return operation.get(); }
        catch(HttpStatusCodeException e) {
            switch(e.getStatusCode().value()) {
                case 403 -> throw new ForbiddenOperationException("无权访问该记录");
                case 404 -> throw new ResourceNotFoundException("记录不存在");
                case 409 -> throw new BusinessConflictException("订单状态冲突");
                case 422 -> throw new InvalidBusinessStateException("订单当前不允许此操作");
                default -> throw e;
            }
        }
    }
}
