package com.example.locallife.identity;

import com.example.locallife.ordering.OrderService;
import com.example.locallife.payment.PaymentService;
import com.example.users.UserServiceConfiguration;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.context.ApplicationContext;

import static org.assertj.core.api.Assertions.assertThat;

@SpringBootTest(classes = UserServiceConfiguration.class)
class UserServiceBoundaryTests {
    @Autowired ApplicationContext context;

    @Test
    void ownsAccountEndpointsWithoutLoadingTradeOrPayment() {
        assertThat(context.getBeansOfType(AuthController.class)).hasSize(1);
        assertThat(context.getBeansOfType(IdentityController.class)).hasSize(1);
        assertThat(context.getBeansOfType(OrderService.class)).isEmpty();
        assertThat(context.getBeansOfType(PaymentService.class)).isEmpty();
    }
}
