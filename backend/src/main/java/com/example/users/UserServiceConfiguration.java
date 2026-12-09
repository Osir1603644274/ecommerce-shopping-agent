package com.example.users;

import com.example.locallife.common.GlobalExceptionHandler;
import org.apache.ibatis.annotations.Mapper;
import org.mybatis.spring.annotation.MapperScan;
import org.springframework.boot.autoconfigure.EnableAutoConfiguration;
import org.springframework.context.annotation.ComponentScan;
import org.springframework.context.annotation.Configuration;
import org.springframework.context.annotation.Import;

/** The independently deployed user process only loads account and authentication components. */
@Configuration(proxyBeanMethods = false)
@EnableAutoConfiguration(excludeName = "org.apache.seata.spring.boot.autoconfigure.SeataHttpAutoConfiguration")
@ComponentScan("com.example.locallife.identity")
@MapperScan(basePackages = "com.example.locallife.identity", annotationClass = Mapper.class)
@Import(GlobalExceptionHandler.class)
public class UserServiceConfiguration { }
