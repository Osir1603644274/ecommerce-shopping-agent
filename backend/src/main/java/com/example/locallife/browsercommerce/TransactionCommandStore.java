package com.example.locallife.browsercommerce;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.stereotype.Component;
import java.time.Duration;
import java.util.List;

/** Immutable command + durable execution claim; expiry never grants another execution. */
@Component
public class TransactionCommandStore {
    private final StringRedisTemplate redis; private final ObjectMapper json;
    public TransactionCommandStore(StringRedisTemplate redis,ObjectMapper json){this.redis=redis;this.json=json;}
    public ObjectNode load(String id){return parse(redis.opsForValue().get(key(id)));}
    public ObjectNode current(String ownerScope){String id=redis.opsForValue().get(index(ownerScope));return id==null?null:load(id);}
    public boolean create(String ownerScope,ObjectNode value){
        String raw=value.toString(), id=value.path("id").asText();
        // Serialize preview replacement with the current pointer. A confirmed command cannot be replaced.
        String script="local old=redis.call('get',KEYS[1]); if old then local raw=redis.call('get',ARGV[1]..old); if raw then local v=cjson.decode(raw); if v.state=='executing' or v.state=='unknown' then return 0 end end end; redis.call('set',KEYS[2],ARGV[3],'EX',604800);redis.call('set',KEYS[1],ARGV[2],'EX',604800);return 1";
        return Long.valueOf(1).equals(redis.execute(new DefaultRedisScript<>(script,Long.class),List.of(index(ownerScope),key(id)),PREFIX,id,raw));
    }
    public boolean compareAndSet(ObjectNode old,ObjectNode next){
        String script="if redis.call('get',KEYS[1])~=ARGV[1] then return 0 end;redis.call('set',KEYS[1],ARGV[2],'EX',604800);return 1";
        return Long.valueOf(1).equals(redis.execute(new DefaultRedisScript<>(script,Long.class),List.of(key(old.path("id").asText())),old.toString(),next.toString()));
    }
    public boolean claim(String ownerScope,ObjectNode old,ObjectNode next){
        // Preview replacement/dismiss and execution claim use the SAME Redis atomic boundary.
        String script="if redis.call('get',KEYS[1])~=ARGV[1] or redis.call('get',KEYS[2])~=ARGV[2] then return 0 end;redis.call('set',KEYS[2],ARGV[3],'EX',604800);return 1";
        String id=old.path("id").asText();
        return Long.valueOf(1).equals(redis.execute(new DefaultRedisScript<>(script,Long.class),List.of(index(ownerScope),key(id)),id,old.toString(),next.toString()));
    }
    public boolean dismiss(String ownerScope){
        String script="local id=redis.call('get',KEYS[1]);if not id then return 1 end;local raw=redis.call('get',ARGV[1]..id);if raw then local v=cjson.decode(raw);if v.state=='executing' or v.state=='unknown' then return 0 end end;redis.call('del',KEYS[1]);return 1";
        return Long.valueOf(1).equals(redis.execute(new DefaultRedisScript<>(script,Long.class),List.of(index(ownerScope)),PREFIX));
    }
    /** Used only by an offline migration that has verified the legacy command digest. */
    static final String PREFIX="commerce:java:command:";
    static String key(String id){return PREFIX+id;}
    static String index(String scope){return "commerce:java:current:"+scope;}
    private ObjectNode parse(String value){if(value==null)return null;try{return (ObjectNode)json.readTree(value);}catch(Exception e){throw new IllegalStateException("Invalid persisted transaction command",e);}}
}
