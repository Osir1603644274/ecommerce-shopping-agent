package com.example.locallife.browsercommerce;

import com.example.locallife.identity.BrowserSessionService;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.servlet.*;
import jakarta.servlet.http.*;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.stereotype.Component;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.filter.OncePerRequestFilter;
import org.springframework.web.util.ContentCachingResponseWrapper;
import org.springframework.web.server.ResponseStatusException;
import org.springframework.http.HttpStatus;
import java.io.IOException;
import java.net.URI;
import java.net.http.*;
import java.time.Duration;
import java.time.Instant;
import java.util.*;

/** Opt-in diagnostics; ownership, expiry and bounded recording are enforced in Java. */
@Component
@org.springframework.boot.autoconfigure.condition.ConditionalOnExpression("${local-life.browser.enabled:false} or ${local-life.browser.command-observation:false}")
@Order(Ordered.HIGHEST_PRECEDENCE+30)
public class BrowserCallObservation extends OncePerRequestFilter {
    private record Collection(String observerKey,List<Map<String,Object>> calls) {}
    private static final ThreadLocal<Collection> current=new ThreadLocal<>();
    private final BrowserSessionService sessions;
    private final StringRedisTemplate redis;
    private final ObjectMapper json;
    private final String observerKey;
    private final Map<String,String> instances;
    private final HttpClient client=HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(1)).build();
    public BrowserCallObservation(@org.springframework.lang.Nullable BrowserSessionService sessions,StringRedisTemplate redis,ObjectMapper json,
        @Value("${local-life.observer.key:}")String key,
        @Value("${LOCAL_LIFE_BROWSER_OBSERVER_INSTANCES:{}}")String instances) throws IOException {
        this.sessions=sessions;this.redis=redis;this.json=json;this.observerKey=key;
        this.instances=json.readValue(instances,json.getTypeFactory().constructMapType(Map.class,String.class,String.class));
    }
    public static Map<String,String> headers(){
        var c=current.get(); return c==null?Map.of():Map.of("X-Backend-Observer-Key",c.observerKey());
    }
    public static void record(String method,String path,HttpResponse<String> response,long startedNanos){
        var c=current.get(); if(c==null||c.calls().size()>=30)return;
        var item=new LinkedHashMap<String,Object>();
        item.put("method",method);item.put("path",path.split("\\?")[0].replaceAll("/[0-9a-fA-F-]{8,}(?=/|$)|/\\d+(?=/|$)","/:id"));
        item.put("status",response==null?0:response.statusCode());
        item.put("durationMs",(System.nanoTime()-startedNanos)/1_000_000.0);
        item.put("finishedAt",Instant.now().toString());
        var trace=response==null?"":response.headers().firstValue("X-Java-Trace-Id").orElse("");
        item.put("traceId",trace.matches("[0-9a-f-]{36}")?trace:null);
        item.put("serviceInstance",response==null?"":response.headers().firstValue("X-Service-Instance").orElse(""));
        c.calls().add(item);
    }
    @Override protected void doFilterInternal(HttpServletRequest request,HttpServletResponse response,FilterChain chain)throws ServletException,IOException {
        if(request.getRequestURI().startsWith("/api/browser/"))response.setHeader("Cache-Control","no-store");
        if(request.getRequestURI().startsWith("/api/transaction-commands/") && observerKey.length()>=32
            && java.security.MessageDigest.isEqual(observerKey.getBytes(java.nio.charset.StandardCharsets.UTF_8),
                Optional.ofNullable(request.getHeader("X-Backend-Observer-Key")).orElse("").getBytes(java.nio.charset.StandardCharsets.UTF_8))) {
            // This header is server-to-server only. It carries bounded trace references, never credentials.
            var c=new Collection(observerKey,new ArrayList<>());var buffered=new ContentCachingResponseWrapper(response);
            current.set(c);
            try{chain.doFilter(request,buffered);}finally{
                current.remove();
                try{buffered.setHeader("X-Java-Calls",Base64.getUrlEncoder().withoutPadding().encodeToString(
                    json.writeValueAsBytes(c.calls().stream().limit(10).toList())));}
                catch(Exception ignored){}
                finally{buffered.copyBodyToResponse();}
            }
            return;
        }
        if(sessions==null||!request.getRequestURI().startsWith("/api/browser/")||request.getRequestURI().contains("/backend-traces/")
            ||!"1".equals(request.getHeader("X-Backend-Observe"))||observerKey.length()<32){chain.doFilter(request,response);return;}
        BrowserSessionService.Session owner;
        try {owner=sessions.require(request);}catch(RuntimeException ex){chain.doFilter(request,response);return;}
        var ticket="j-"+UUID.randomUUID();var c=new Collection(observerKey,new ArrayList<>());
        var buffered=new ContentCachingResponseWrapper(response);
        current.set(c);buffered.setHeader("X-Backend-Trace-Ticket",ticket);
        try{chain.doFilter(request,buffered);}finally{
            current.remove();
            try{redis.opsForValue().set("browser:trace:"+ticket,json.writeValueAsString(Map.of("owner",owner.sessionBinding(),"calls",c.calls())),Duration.ofMinutes(15));}
            catch(Exception ignored){/* diagnostics cannot turn a committed transaction into an error */}
            finally{buffered.copyBodyToResponse();}
        }
    }
    public JsonNode read(String ticket,HttpServletRequest request) {
        var session=sessions.require(request);
        if(!ticket.matches("j-[0-9a-f-]{36}"))throw new ResponseStatusException(HttpStatus.NOT_FOUND);
        try{
            String raw=redis.opsForValue().get("browser:trace:"+ticket);
            if(raw==null)throw new ResponseStatusException(HttpStatus.NOT_FOUND);
            var value=json.readTree(raw);
            if(!session.sessionBinding().equals(value.path("owner").asText()))throw new ResponseStatusException(HttpStatus.NOT_FOUND);
            long deadline=System.nanoTime()+Duration.ofSeconds(4).toNanos();
            for(var call:value.path("calls")){
                var row=(com.fasterxml.jackson.databind.node.ObjectNode)call;row.putNull("detail");
                String instance=call.path("serviceInstance").asText(),trace=call.path("traceId").asText();
                long remaining=deadline-System.nanoTime();
                if(remaining<=0||!instances.containsKey(instance)||!trace.matches("[0-9a-f-]{36}"))continue;
                java.util.concurrent.CompletableFuture<HttpResponse<String>> pending=null;
                try{
                    long budget=Math.min(remaining,Duration.ofSeconds(1).toNanos());
                    pending=client.sendAsync(HttpRequest.newBuilder(URI.create(instances.get(instance)+"/api/diagnostics/backend-traces/"+trace))
                        .timeout(Duration.ofNanos(budget)).header("X-Backend-Observer-Key",observerKey).GET().build(),HttpResponse.BodyHandlers.ofString());
                    var res=pending.get(budget,java.util.concurrent.TimeUnit.NANOSECONDS);
                    if(res.statusCode()==200)row.set("detail",BrowserBusinessController.browserIds(json.readTree(res.body()).path("data")));
                }catch(Exception ignored){/* retain timing when a JVM trace expired */}
                finally{if(pending!=null&&!pending.isDone())pending.cancel(true);}
            }
            var out=json.createObjectNode();out.set("calls",value.path("calls"));
            out.put("scope","Java 浏览器边界记录最多 30 次同步业务调用；不含异步消费者。记录保留 15 分钟，按登录会话隔离。");return out;
        }catch(IOException e){throw new ResponseStatusException(HttpStatus.NOT_FOUND);}
    }
}
