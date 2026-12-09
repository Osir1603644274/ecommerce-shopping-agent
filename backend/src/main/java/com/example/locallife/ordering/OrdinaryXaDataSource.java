package com.example.locallife.ordering;

import com.zaxxer.hikari.HikariDataSource;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.boot.autoconfigure.jdbc.DataSourceProperties;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.context.annotation.*;
import javax.sql.DataSource;

@Configuration(proxyBeanMethods=false)
@ConditionalOnProperty(name="seata.enabled",havingValue="true")
@EnableConfigurationProperties(DataSourceProperties.class)
public class OrdinaryXaDataSource {
    @Bean(destroyMethod="close")
    @ConfigurationProperties("spring.datasource.hikari")
    public HikariDataSource ordinaryXaPool(DataSourceProperties properties){
        return properties.initializeDataSourceBuilder().type(HikariDataSource.class).build();
    }
    // A prepared branch may be holding the stock lock while every business connection waits for it.
    @Bean(destroyMethod = "close")
    public HikariDataSource phaseTwoPool(@Qualifier("ordinaryXaPool") HikariDataSource businessPool) {
        HikariDataSource phaseTwo = new HikariDataSource();
        businessPool.copyStateTo(phaseTwo);
        phaseTwo.setPoolName("ordinary-xa-phase-two");
        phaseTwo.setMinimumIdle(0);
        phaseTwo.setMaximumPoolSize(2);
        return phaseTwo;
    }

    @Bean(destroyMethod = "")
    @Primary
    public DataSource dataSource(@Qualifier("ordinaryXaPool") HikariDataSource businessPool,
                                 @Qualifier("phaseTwoPool") HikariDataSource phaseTwoPool) {
        return new MysqlNativeXaDataSourceProxy(businessPool, phaseTwoPool);
    }
}
