package com.example.webbff;

import com.example.locallife.common.GlobalExceptionHandler;
import org.springframework.boot.autoconfigure.EnableAutoConfiguration;
import org.springframework.boot.autoconfigure.jdbc.DataSourceAutoConfiguration;
import org.springframework.context.annotation.ComponentScan;
import org.springframework.context.annotation.Configuration;
import org.springframework.context.annotation.FilterType;
import org.springframework.context.annotation.Import;

/** Web adapters and Redis-backed browser state. Business data belongs to downstream services. */
@Configuration(proxyBeanMethods = false)
@EnableAutoConfiguration(exclude = DataSourceAutoConfiguration.class,
        excludeName = "org.apache.seata.spring.boot.autoconfigure.SeataHttpAutoConfiguration")
@ComponentScan(basePackages = {"com.example.locallife.identity", "com.example.locallife.browsercommerce"},
        useDefaultFilters = false, includeFilters = @ComponentScan.Filter(type = FilterType.REGEX, pattern = {
            ".*\\.(BrowserSessionController|BrowserSessionInternalController|BrowserSessionService|BrowserSessionStore|BrowserSessionExceptionHandler)",
            ".*\\.(JwtConfiguration|SecurityConfiguration|UserServiceClient|AuthExceptionHandler)",
            ".*\\.(BrowserBusinessController|BrowserCheckoutController|BrowserTransactionController|BrowserTraceController|BrowserCallObservation)",
            ".*\\.(TransactionBackendClient|TransactionCommandService|TransactionCommandStore|TransactionCommandExceptionHandler)"
        }))
@Import(GlobalExceptionHandler.class)
public class WebBffConfiguration { }
