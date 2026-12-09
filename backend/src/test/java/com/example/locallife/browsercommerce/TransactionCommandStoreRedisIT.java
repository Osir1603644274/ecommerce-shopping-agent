package com.example.locallife.browsercommerce;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.springframework.data.redis.connection.lettuce.LettuceConnectionFactory;
import org.springframework.data.redis.core.StringRedisTemplate;
import java.util.*;
import java.util.concurrent.*;
import static org.assertj.core.api.Assertions.*;

/** Two separate clients prove the Redis Lua claim, not an in-memory Java lock. */
class TransactionCommandStoreRedisIT {
    @Test void durableClaimSurvivesNewClientAndInterlocksWithDismissAndPreview() throws Exception {
        var first=new LettuceConnectionFactory("127.0.0.1",6379);first.setDatabase(13);first.afterPropertiesSet();first.start();
        var second=new LettuceConnectionFactory("127.0.0.1",6379);second.setDatabase(13);second.afterPropertiesSet();second.start();
        var a=new StringRedisTemplate(first);var b=new StringRedisTemplate(second);String tag="test-"+UUID.randomUUID(),id="cfm-"+tag,id2="cfm-2-"+tag;
        var json=new ObjectMapper();var storeA=new TransactionCommandStore(a,json);var storeB=new TransactionCommandStore(b,json);
        var pool=Executors.newFixedThreadPool(2);
        try{
            var command=json.createObjectNode().put("id",id).put("state","awaiting");var next=command.deepCopy().put("state","executing");
            assertThat(storeA.create(tag,command)).isTrue();
            CountDownLatch start=new CountDownLatch(1);
            var f1=pool.submit(()->{start.await();return storeA.claim(tag,command,next);});var f2=pool.submit(()->{start.await();return storeB.claim(tag,command,next);});start.countDown();
            assertThat(List.of(f1.get(3,TimeUnit.SECONDS),f2.get(3,TimeUnit.SECONDS))).containsExactlyInAnyOrder(true,false);
            assertThat(storeB.load(id).path("state").asText()).isEqualTo("executing");
            assertThat(storeB.dismiss(tag)).isFalse();assertThat(storeB.create(tag,json.createObjectNode().put("id",id2).put("state","awaiting"))).isFalse();
            var done=next.deepCopy().put("state","succeeded");assertThat(storeB.compareAndSet(next,done)).isTrue();
            assertThat(storeB.dismiss(tag)).isTrue();assertThat(storeA.load(id).path("state").asText()).isEqualTo("succeeded");
            assertThat(storeA.current(tag)).isNull();
            assertThat(storeA.create(tag,command)).isTrue();assertThat(storeB.create(tag,json.createObjectNode().put("id",id2).put("state","awaiting"))).isTrue();
            assertThat(storeA.claim(tag,command,next)).isFalse();
            assertThat(storeB.dismiss(tag)).isTrue();assertThat(storeB.claim(tag,command,next)).isFalse();
        }finally{pool.shutdownNow();a.delete(List.of(TransactionCommandStore.key(id),TransactionCommandStore.key(id2),TransactionCommandStore.index(tag)));first.destroy();second.destroy();}
    }
}

