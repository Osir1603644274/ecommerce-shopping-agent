package com.example.inventoryservice;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;

@SpringBootApplication(excludeName="org.apache.seata.spring.boot.autoconfigure.SeataHttpAutoConfiguration")
public class InventoryApplication {
    public static void main(String[] args) { SpringApplication.run(InventoryApplication.class,args); }
}
