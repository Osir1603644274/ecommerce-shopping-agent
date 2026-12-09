package com.example.locallife.inventory.remote;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.Test;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.time.LocalDateTime;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;
import static org.assertj.core.api.Assertions.*;

class RemoteInventoryClientReceiptTests {
    @Test void lostPostReplyReadsReceiptUsingTheSameCommandIdentity() throws Exception {
        var json=new ObjectMapper().findAndRegisterModules();
        var command=new StockCommand("flash-reserve:owned-request","owned-request","RESERVE",
                List.of(new StockCommand.Item("PRODUCT",1L,1)),LocalDateTime.of(2026,11,13,12,0));
        var applied=new AtomicInteger();var lookups=new AtomicInteger();
        var server=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);
        server.createContext("/internal/inventory/commands",exchange->{
            exchange.getRequestBody().readAllBytes();
            if(exchange.getRequestMethod().equals("POST")) {
                applied.compareAndSet(0,1); // Durable side effect exists, response transport is lost.
                exchange.close();return;
            }
            lookups.incrementAndGet();
            assertThat(exchange.getRequestURI().getPath()).endsWith("/"+command.commandId());
            var receipt=json.createObjectNode().put("commandId",command.commandId()).put("orderId",command.orderId())
                    .put("requestHash",command.hash()).put("status","APPLIED");
            byte[] body=json.writeValueAsBytes(receipt);
            exchange.sendResponseHeaders(200,body.length);exchange.getResponseBody().write(body);exchange.close();
        });
        server.start();
        try {
            var client=new RemoteInventoryClient(json,"http://127.0.0.1:"+server.getAddress().getPort(),"x".repeat(32));
            assertThat(client.apply(command).path("status").asText()).isEqualTo("APPLIED");
            assertThat(applied.get()).isEqualTo(1);assertThat(lookups.get()).isEqualTo(1);
        } finally {server.stop(0);}
    }

    @Test void mismatchedReceiptCannotConfirmAnotherOrdersStock() throws Exception {
        var server=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);
        server.createContext("/internal/inventory/commands",exchange->{
            exchange.getRequestBody().readAllBytes();
            byte[] body="{\"commandId\":\"another-command\",\"orderId\":\"another-order\",\"status\":\"APPLIED\"}".getBytes(StandardCharsets.UTF_8);
            exchange.sendResponseHeaders(200,body.length);exchange.getResponseBody().write(body);exchange.close();
        });
        server.start();
        try {
            var client=new RemoteInventoryClient(new ObjectMapper(),"http://127.0.0.1:"+server.getAddress().getPort(),"x".repeat(32));
            var command=new StockCommand("flash-confirm:owned-request","owned-request","CONFIRM",List.of(),null);
            assertThatThrownBy(()->client.apply(command)).isInstanceOf(IllegalStateException.class).hasMessage("invalid_inventory_receipt");
        } finally {server.stop(0);}
    }
}
