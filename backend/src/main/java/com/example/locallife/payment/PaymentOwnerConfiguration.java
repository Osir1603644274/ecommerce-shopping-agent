package com.example.locallife.payment;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.*;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.boot.context.properties.EnableConfigurationProperties;

@Configuration
@ConditionalOnProperty(name="ordinary-payment.role",havingValue="payment")
@EnableConfigurationProperties(PaymentProperties.class)
@Import({PaymentEventStore.class, PaymentInternalController.class, PaymentPublisher.class})
public class PaymentOwnerConfiguration {
    @Bean PaymentOrders paymentOrders(@Value("${ordinary-payment.trade-urls}") String urls,
            @Value("${local-life.deployment.internal-token}") String token,PaymentEventStore events,PaymentMapper mapper) {
        return new RemotePaymentOrders(urls,token,events,mapper);
    }
    @Bean PaymentFacts paymentFacts(JdbcTemplate jdbc) { return new PaymentFacts.Storage(jdbc); }
}
