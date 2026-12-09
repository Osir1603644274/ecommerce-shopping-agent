package com.example.locallife.browsercommerce;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;
import java.net.URI;
import java.net.http.*;
import java.time.Duration;
import java.util.Map;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;

/** Calls the existing authorities; it does not implement their business rules. */
@Component
public class TransactionBackendClient {
    private final String baseUrl;
    private final ObjectMapper json;
    private final HttpClient client = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(2)).build();
    public TransactionBackendClient(ObjectMapper json,
            @Value("${LOCAL_LIFE_BROWSER_BACKEND_URL:http://shop-gateway:8080}") String baseUrl) {
        this.json=json; this.baseUrl=baseUrl.replaceAll("/+$", "");
    }
    public JsonNode request(String method,String path,String token,JsonNode body,String key,
                            Map<String,String> headers,Duration timeout) {
        if (!path.startsWith("/api/") || path.contains("..") || path.contains("\\") || timeout.isNegative() || timeout.isZero())
            throw new Failure(500,"Invalid authority request",true);
        long started=System.nanoTime();
        CompletableFuture<HttpResponse<String>> future=null;
        HttpResponse<String> response=null;
        try {
            var b=HttpRequest.newBuilder(URI.create(baseUrl+path)).timeout(timeout)
                    .header("Accept","application/json").header("Authorization","Bearer "+token);
            if(key!=null)b.header("Idempotency-Key",key);
            for(var h:headers.entrySet()) if(h.getKey().equalsIgnoreCase("X-Backend-Observer-Key") || h.getKey().equalsIgnoreCase("X-Request-Id"))
                b.header(h.getKey(),h.getValue());
            BrowserCallObservation.headers().forEach(b::setHeader);
            var publisher=body==null ? HttpRequest.BodyPublishers.noBody() : HttpRequest.BodyPublishers.ofString(json.writeValueAsString(body));
            if(body!=null)b.header("Content-Type","application/json");
            future=client.sendAsync(b.method(method,publisher).build(),HttpResponse.BodyHandlers.ofString());
            // HttpRequest.timeout alone can end at headers; this deadline includes the complete body.
            long remaining=timeout.toNanos()-(System.nanoTime()-started);
            if(remaining<=0)throw new java.util.concurrent.TimeoutException("authority deadline");
            response=future.get(remaining,TimeUnit.NANOSECONDS);
            JsonNode root;
            try { root=json.readTree(response.body()); }
            catch(Exception ignored) { root=json.createObjectNode(); }
            if(root==null)root=json.createObjectNode();
            if(response.statusCode()>=400)throw new Failure(response.statusCode(),
                    root.path("message").asText("业务服务拒绝请求"),response.statusCode()>=500,
                    response.statusCode()==429?retryAfter(response.headers().firstValue("Retry-After").orElse(null)):null);
            if(!root.path("success").asBoolean(false) || !root.has("data"))throw new Failure(502,"业务服务返回无效契约",true);
            return root.get("data");
        } catch(Failure e){throw e;}
        catch(InterruptedException e){Thread.currentThread().interrupt();throw new Failure(503,"业务请求已中断，结果待确认",true);}
        catch(Exception e){throw new Failure(503,"业务服务暂时不可用，结果待确认",true);}
        finally {
            if(future!=null&&!future.isDone())future.cancel(true);
            try{BrowserCallObservation.record(method,path,response,started);}catch(RuntimeException ignored){/* diagnostics never fail business */}
        }
    }
    public static class Failure extends RuntimeException {
        public final int status; public final boolean uncertain; public final String retryAfter;
        public Failure(int status,String message,boolean uncertain){this(status,message,uncertain,null);}
        public Failure(int status,String message,boolean uncertain,String retryAfter){super(message);this.status=status;this.uncertain=uncertain;this.retryAfter=retryAfter;}
    }
    private static String retryAfter(String value){
        if(value==null||value.length()>128)return null;
        if(value.matches("[0-9]{1,5}"))return Integer.parseInt(value)<=86400?value:null;
        try{return java.time.ZonedDateTime.parse(value,java.time.format.DateTimeFormatter.RFC_1123_DATE_TIME).format(java.time.format.DateTimeFormatter.RFC_1123_DATE_TIME);}
        catch(java.time.format.DateTimeParseException ignored){return null;}
    }
}
