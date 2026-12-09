package com.example.locallife.browsercommerce;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.time.Duration;
import java.nio.file.*;
import java.util.*;
import static org.mockito.Mockito.*;
import static org.assertj.core.api.Assertions.*;
import static com.example.locallife.browsercommerce.TransactionBackendClient.Failure;

public class LedgerMatrix {
    @org.junit.jupiter.api.Test void runMatrix() throws Exception {
        var rows=new ArrayList<ObjectNode>();
        for(String action:List.of("create_order","create_payment","create_refund"))
            for(String fault:List.of("before_commit_timeout","after_commit_lost","after_commit_unavailable","claim_without_commit","persistent_unavailable","definite_rejection"))
                rows.add(new LedgerMatrix().run(action,fault));
        Files.writeString(Path.of("ledger.json"),new com.fasterxml.jackson.databind.ObjectMapper().writerWithDefaultPrettyPrinter().writeValueAsString(rows));
    }
    final List<String> route=new ArrayList<>();
    final Map<String,JsonNode> receipts=new HashMap<>();
    int orders,inventory,payments,refunds,posts;
    boolean hit,online;
    long t;
    void inject(){ if(!hit){hit=true;t=System.nanoTime();} }
    ObjectNode run(String action,String fault) {
        var b=new GuideBoundaryTests();
        boolean order=action.equals("create_order"), refund=action.equals("create_refund");
        var f=b.f;
        String id;
        if(order){f.setup();id=f.preview();}else id=b.prepare(action);
        String key=order?id:refund?f.store.load(id).path("idempotencyKey").asText():"order-1";
        String read=order?"/api/orders/by-idempotency-key/"+id:b.lookup(action,id);
        String write=order?"/api/orders":"/api/payments/orders/order-1"+(refund?"/partial-refunds":"");
        orders=order?0:1;inventory=order?10:9;payments=refund?1:0;
        reset(f.backend);
        when(f.backend.request(anyString(),anyString(),anyString(),nullable(JsonNode.class),nullable(String.class),anyMap(),any(Duration.class))).thenAnswer(i->{
            String method=i.getArgument(0),path=i.getArgument(1),received=i.getArgument(4);
            route.add(method);
            if(method.equals("GET")){
                assertThat(path).isEqualTo(read);
                if(!online && fault.endsWith("unavailable")) throw new Failure(503,"offline",true);
                if(!receipts.containsKey(key))throw new Failure(404,"missing",false);
                return receipts.get(key);
            }
            assertThat(method).isEqualTo("POST");assertThat(path).isEqualTo(write);
            if(order||refund)assertThat(received).isEqualTo(key);else assertThat(received).isNull();
            posts++;
            if(fault.equals("definite_rejection")){inject();throw new Failure(409,"rejected",false);}
            if(fault.equals("before_commit_timeout")&&posts==1){inject();throw new Failure(503,"timeout",true);}
            if(fault.equals("persistent_unavailable")){inject();throw new Failure(503,"offline",true);}
            if(!receipts.containsKey(key)){
                if(order){orders++;inventory-=((JsonNode)i.getArgument(3)).path("quantity").asInt();}
                else if(refund)refunds++;else payments++;
                receipts.put(key,f.json.createObjectNode().put("id","fixture-receipt"));
            }
            if(fault.equals("after_commit_lost")&&posts==1||fault.equals("after_commit_unavailable")&&!online){
                inject();throw new Failure(503,"lost",true);}
            return receipts.get(key);
        });
        if(fault.equals("claim_without_commit")){
            var old=f.store.load(id);assertThat(f.store.claim(f.caller.scope(),old,old.deepCopy().put("state","executing"))).isTrue();inject();
        }
        var result=f.service.confirmBrowser(f.caller,id);
        boolean eligible=List.of("before_commit_timeout","after_commit_lost","after_commit_unavailable").contains(fault);
        int firstPosts=posts;
        if(result.path("pending").asBoolean()){
            assertThat(f.service.confirmBrowser(f.caller,id).path("pending").asBoolean()).isTrue();
            if(fault.equals("after_commit_unavailable")) online=true;
            result=f.service.reconcile(f.caller,id);
        }
        long elapsed=System.nanoTime()-t;
        assertThat(hit).isTrue();
        assertThat(posts).isEqualTo(firstPosts);
        assertThat(f.service.confirmBrowser(f.caller,id)).isEqualTo(result);
        assertThat(posts).isEqualTo(firstPosts);
        String state=f.store.load(id).path("state").asText();
        assertThat(state).isEqualTo(eligible?"succeeded":fault.equals("definite_rejection")?"rejected":fault.equals("claim_without_commit")?"executing":"unknown");
        assertThat(receipts).hasSize(eligible?1:0);
        if(eligible)assertThat(result.at("/outcome/result/id").asText()).isEqualTo("fixture-receipt");
        assertThat(orders).isEqualTo(!order||eligible?1:0);
        assertThat(inventory).isEqualTo(order?(eligible?8:10):9);
        assertThat(payments).isEqualTo(refund||!order&&eligible?1:0);
        assertThat(refunds).isEqualTo(refund&&eligible?1:0);
        var row=f.json.createObjectNode().put("action",action).put("fault",fault).put("hit",hit).put("eligible",eligible)
            .put("final",state).put("routes",String.join(",",route)).put("distinct_effects",receipts.size())
            .put("orders",orders).put("inventory",inventory).put("payment_records",payments).put("refund_records",refunds);
        if(eligible)row.put("recovery_ms",elapsed/1e6);
        return row;
    }
}
