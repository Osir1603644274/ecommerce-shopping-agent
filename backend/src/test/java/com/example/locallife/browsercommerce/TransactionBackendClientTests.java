package com.example.locallife.browsercommerce;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.junit.jupiter.api.Test;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.Map;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicInteger;
import static org.assertj.core.api.Assertions.*;

class TransactionBackendClientTests {
    @ParameterizedTest @ValueSource(booleans={true,false})
    void fullBodyAndHeaderDelaysRespectCallerDeadline(boolean slowBody) throws Exception {
        var server=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);
        var pool=Executors.newCachedThreadPool();server.setExecutor(pool);
        server.createContext("/api/test",exchange->{
            byte[] body="{\"success\":true,\"data\":{\"id\":\"ok\"}}".getBytes(StandardCharsets.UTF_8);
            try{
                if(slowBody){exchange.sendResponseHeaders(200,body.length);exchange.getResponseBody().write(body,0,1);exchange.getResponseBody().flush();}
                Thread.sleep(1600);
                if(!slowBody)exchange.sendResponseHeaders(200,body.length);
                exchange.getResponseBody().write(body,slowBody?1:0,body.length-(slowBody?1:0));
            }catch(Exception ignored){}finally{exchange.close();}
        });server.start();
        try{
            var client=new TransactionBackendClient(new ObjectMapper(),"http://127.0.0.1:"+server.getAddress().getPort());
            long started=System.nanoTime();
            assertThatThrownBy(()->client.request("POST","/api/test","test",null,"same-key",Map.of(),Duration.ofMillis(150)))
                    .isInstanceOfSatisfying(TransactionBackendClient.Failure.class,e->assertThat(e.uncertain).isTrue());
            long ms=(System.nanoTime()-started)/1_000_000;
            assertThat(ms).as("deadline must include response body").isLessThan(900);
        }finally{server.stop(0);pool.shutdownNow();}
    }
    @Test void plainTextBusinessRejectionIsStillDefinitive() throws Exception {
        var server=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);
        server.createContext("/api/test",exchange->{byte[] body="conflict".getBytes(StandardCharsets.UTF_8);exchange.sendResponseHeaders(409,body.length);exchange.getResponseBody().write(body);exchange.close();});server.start();
        try{
            var client=new TransactionBackendClient(new ObjectMapper(),"http://127.0.0.1:"+server.getAddress().getPort());
            assertThatThrownBy(()->client.request("POST","/api/test","test",null,"same-key",Map.of(),Duration.ofSeconds(2)))
                    .isInstanceOfSatisfying(TransactionBackendClient.Failure.class,e->{assertThat(e.status).isEqualTo(409);assertThat(e.uncertain).isFalse();});
        }finally{server.stop(0);}
    }
    @Test void twoSlowBodyOrderAttemptsShareTenSecondDeadline() throws Exception {
        var server=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);var pool=Executors.newCachedThreadPool();server.setExecutor(pool);var count=new AtomicInteger();
        server.createContext("/api/orders",exchange->{count.incrementAndGet();byte[] body="{\"success\":true,\"data\":{}}".getBytes(StandardCharsets.UTF_8);
            try{exchange.sendResponseHeaders(200,body.length);exchange.getResponseBody().write(body,0,1);exchange.getResponseBody().flush();Thread.sleep(12000);exchange.getResponseBody().write(body,1,body.length-1);}catch(Exception ignored){}finally{exchange.close();}});server.start();
        try{
            var json=new ObjectMapper();var client=new TransactionBackendClient(json,"http://127.0.0.1:"+server.getAddress().getPort());
            var service=new TransactionCommandService(null,client,json);var command=json.createObjectNode().put("action","create_order").put("idempotencyKey","same-original-key");command.set("payload",json.createObjectNode().put("itemId",42).put("quantity",1));
            long started=System.nanoTime();
            assertThatThrownBy(()->service.executeWithRecovery(new TransactionCommandService.Caller("u","s","test",Map.of()),command)).isInstanceOfSatisfying(TransactionBackendClient.Failure.class,e->assertThat(e.uncertain).isTrue());
            long elapsed=(System.nanoTime()-started)/1_000_000;
            assertThat(elapsed).isBetween(9500L,10600L);assertThat(count).hasValue(2);
        }finally{server.stop(0);pool.shutdownNow();}
    }
    @ParameterizedTest @ValueSource(strings={"12","86400","86401","bogus","Wed, 21 Oct 2037 07:28:00 GMT"})
    void onlyValidatedRateLimitRetryHeaderIsForwarded(String header) throws Exception {
        var server=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);
        server.createContext("/api/test",exchange->{byte[] body="{\"message\":\"rate limited\"}".getBytes(StandardCharsets.UTF_8);exchange.getResponseHeaders().set("Retry-After",header);exchange.sendResponseHeaders(429,body.length);exchange.getResponseBody().write(body);exchange.close();});server.start();
        try{
            var client=new TransactionBackendClient(new ObjectMapper(),"http://127.0.0.1:"+server.getAddress().getPort());
            assertThatThrownBy(()->client.request("GET","/api/test","test",null,null,Map.of(),Duration.ofSeconds(2)))
                    .isInstanceOfSatisfying(TransactionBackendClient.Failure.class,e->{
                        assertThat(e.status).isEqualTo(429);assertThat(e.uncertain).isFalse();
                        boolean valid=header.equals("12")||header.equals("86400")||header.startsWith("Wed");
                        assertThat(e.retryAfter!=null).isEqualTo(valid);
                        var response=new TransactionCommandExceptionHandler().handle(e);
                        assertThat(response.getHeaders().containsKey("Retry-After")).isEqualTo(valid);
                    });
        }finally{server.stop(0);}
    }
}
