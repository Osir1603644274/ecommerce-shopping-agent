package com.example.locallife.integration;

import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.context.annotation.Configuration;
import org.springframework.kafka.annotation.EnableKafka;

@Configuration
@EnableConfigurationProperties(MessagingProperties.class)
class MessagingConfiguration {
}
