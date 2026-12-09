package com.example.locallife;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.cloud.openfeign.EnableFeignClients;
import org.springframework.scheduling.annotation.EnableScheduling;

@SpringBootApplication(excludeName="org.apache.seata.spring.boot.autoconfigure.SeataHttpAutoConfiguration")
@EnableScheduling
@EnableFeignClients
public class LocalLifeApplication {

    public static void main(String[] args) {
        if ("web-bff".equals(System.getenv("SERVICE_ROLE"))) {
            var app = new SpringApplication(com.example.webbff.WebBffConfiguration.class);
            app.setAdditionalProfiles("web-bff");
            app.run(args);
            return;
        }
        if ("payment".equals(System.getenv("SERVICE_ROLE"))) {
            var app = new SpringApplication(com.example.payments.PaymentConfiguration.class);
            app.setAdditionalProfiles("payment-service");
            app.run(args);
            return;
        }
        if ("user".equals(System.getenv("SERVICE_ROLE"))) {
            var app = new SpringApplication(com.example.users.UserServiceConfiguration.class);
            app.setAdditionalProfiles("user-service");
            app.run(args);
            return;
        }
        SpringApplication.run(LocalLifeApplication.class, args);
    }
}
