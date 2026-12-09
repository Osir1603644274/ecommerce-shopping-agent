package com.example.locallife.payment;

import org.springframework.boot.context.properties.ConfigurationProperties;

import java.time.Duration;

@ConfigurationProperties("local-life.payment")
public record PaymentProperties(
        String callbackSecret,
        Duration callbackTolerance,
        boolean simulatorEnabled,
        String channelUrl,
        String channelToken
) {
    public PaymentProperties {
        callbackTolerance = callbackTolerance == null ? Duration.ofMinutes(5) : callbackTolerance;
        if (channelUrl != null && !channelUrl.isBlank() && (channelToken == null || channelToken.isBlank()))
            throw new IllegalArgumentException("An independent payment channel requires a credential");
    }
    boolean externalChannel() { return channelUrl != null && !channelUrl.isBlank(); }
}
