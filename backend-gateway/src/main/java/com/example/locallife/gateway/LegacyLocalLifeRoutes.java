package com.example.locallife.gateway;

import org.springframework.context.annotation.*;
import org.springframework.cloud.gateway.route.RouteLocator;
import org.springframework.cloud.gateway.route.builder.RouteLocatorBuilder;

@Configuration
@Profile("legacy-local-life")
class LegacyLocalLifeRoutes {
    @Bean
    RouteLocator legacyLocalLife(RouteLocatorBuilder builder) {
        return builder.routes().route("legacy-local-life", route -> route
                .path("/api/shops/**", "/api/shop-types/**", "/api/reviews/**", "/api/recommendations/**")
                .uri("lb://commerce-catalog")).build();
    }
}
