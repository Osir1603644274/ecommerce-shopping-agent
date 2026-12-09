package com.example.payments;

import com.example.locallife.common.GlobalExceptionHandler;
import com.example.locallife.payment.*;
import org.apache.ibatis.annotations.Mapper;
import org.mybatis.spring.annotation.MapperScan;
import org.springframework.boot.autoconfigure.EnableAutoConfiguration;
import org.springframework.context.annotation.*;
import org.springframework.scheduling.annotation.EnableScheduling;

@Configuration(proxyBeanMethods=false)
@EnableAutoConfiguration(excludeName="org.apache.seata.spring.boot.autoconfigure.SeataHttpAutoConfiguration")
@EnableScheduling
@ComponentScan(basePackages="com.example.locallife.identity",useDefaultFilters=false,
        includeFilters=@ComponentScan.Filter(type=FilterType.REGEX,pattern=".*identity\\.(SecurityConfiguration|JwtConfiguration)"))
@MapperScan(basePackages="com.example.locallife.payment",annotationClass=Mapper.class)
@Import({PaymentOwnerConfiguration.class,PaymentController.class,PaymentCheckout.class,PaymentService.class,PaymentSignature.class,GlobalExceptionHandler.class})
public class PaymentConfiguration {}
