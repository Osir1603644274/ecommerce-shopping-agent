package com.example.locallife.integration;

import org.springframework.boot.autoconfigure.condition.ConditionalOnExpression;
import org.springframework.context.annotation.Configuration;
import org.springframework.kafka.annotation.EnableKafka;

/** Explicit compatibility reader during migration; never enabled by RocketMQ. */
@Configuration
@EnableKafka
@ConditionalOnExpression("'${local-life.messaging.transport:rocketmq}' == 'kafka'")
class LegacyKafkaListenersConfiguration { }
