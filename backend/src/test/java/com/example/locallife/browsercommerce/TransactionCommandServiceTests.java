package com.example.locallife.browsercommerce;

import com.fasterxml.jackson.databind.*;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.*;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import java.time.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicInteger;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.Mockito.*;
import static org.mockito.ArgumentMatchers.*;
import static com.example.locallife.browsercommerce.TransactionBackendClient.Failure;

class TransactionCommandServiceTests {
    ObjectMapper json=new ObjectMapper(); MemoryStore store; TransactionBackendClient backend; TransactionCommandService service;
    TransactionCommandService.Caller caller=new TransactionCommandService.Caller("user-1","scope-1","secret-token",Map.of());
    List<Call> calls=Collections.synchronizedList(new ArrayList<>()); Queue<Object> responses=new ConcurrentLinkedQueue<>();
    record Call(String method,String path,JsonNode body,String key,Duration timeout){}
    @BeforeEach void setup(){
        store=new MemoryStore();backend=mock(TransactionBackendClient.class);service=new TransactionCommandService(store,backend,json);
        when(backend.request(anyString(),anyString(),anyString(),nullable(JsonNode.class),nullable(String.class),anyMap(),any(Duration.class)))
                .thenAnswer(inv->{calls.add(new Call(inv.getArgument(0),inv.getArgument(1),inv.getArgument(3)==null?null:((JsonNode)inv.getArgument(3)).deepCopy(),inv.getArgument(4),inv.getArgument(6)));
                    Object next=responses.remove();if(next instanceof RuntimeException e)throw e;return next;});
    }
    JsonNode n(String s){try{return json.readTree(s);}catch(Exception e){throw new RuntimeException(e);}}
    String preview(){responses.add(n("{\"itemType\":\"PRODUCT\",\"itemId\":42,\"quantity\":2,\"unitPriceMinor\":100,\"payableMinor\":180}"));
        var out=service.preview(caller,"create_order",n("{\"productId\":42,\"quantity\":2,\"userCouponId\":\"coupon-1\"}"));calls.clear();return out.path("proposal").path("confirmationId").asText();}
    JsonNode order(){return n("{\"id\":\"order-1\",\"status\":\"PENDING_PAYMENT\"}");}
    void legacy(String id,String state){
        var command=store.values.get(id);command.put("idempotencyKey","java-legacy-original-key").put("state",state);
        if(state.equals("succeeded")){var receipt=json.createObjectNode().put("confirmationId",id);receipt.set("result",order());command.set("outcome",receipt);}
        command.put("digest",TransactionCommandService.commandDigest(command));
    }
    @Test void newOrderStoresOnlyConfirmationIdAndUsesItForCreateAndLookup(){
        String id=preview();assertThat(id).matches("cfm-[0-9a-f]{32}");assertThat(store.load(id).has("idempotencyKey")).isFalse();
        responses.add(new Failure(503,"lost",true));responses.add(new Failure(503,"lost again",true));
        assertThat(service.confirmBrowser(caller,id).path("pending").asBoolean()).isTrue();
        responses.add(order());assertThat(service.reconcile(caller,id).path("outcome").path("result").path("id").asText()).isEqualTo("order-1");
        assertThat(calls.stream().map(Call::method)).containsExactly("POST","POST","GET");
        assertThat(calls.subList(0,2)).allMatch(c->id.equals(c.key()));assertThat(calls.get(2).path()).isEqualTo("/api/orders/by-idempotency-key/"+id);
        assertThat(store.load(id).has("idempotencyKey")).isFalse();
    }
    @Test void legacyAwaitingKeepsOriginalKeyAcrossReplayAndReadOnlyRecovery(){
        String id=preview();legacy(id,"awaiting");String originalDigest=store.load(id).path("digest").asText();
        responses.add(new Failure(503,"lost",true));responses.add(new Failure(503,"lost",true));service.confirmBrowser(caller,id);
        responses.add(order());service.reconcile(caller,id);
        assertThat(calls.stream().map(Call::method)).containsExactly("POST","POST","GET");
        assertThat(calls.subList(0,2)).allMatch(c->"java-legacy-original-key".equals(c.key()));
        assertThat(calls.get(2).path()).isEqualTo("/api/orders/by-idempotency-key/java-legacy-original-key");
        assertThat(store.load(id).path("digest").asText()).isEqualTo(originalDigest);
    }
    @ParameterizedTest @ValueSource(strings={"executing","unknown"}) void legacyPendingQueriesOnlyTheOriginalKey(String state){
        String id=preview();legacy(id,state);assertThat(service.confirmBrowser(caller,id).path("pending").asBoolean()).isTrue();assertThat(calls).isEmpty();
        responses.add(order());service.reconcile(caller,id);
        assertThat(calls).singleElement().satisfies(c->{assertThat(c.method()).isEqualTo("GET");assertThat(c.path()).endsWith("/java-legacy-original-key");});
    }
    @Test void legacySuccessfulReceiptNeedsNeitherRekeyNorBackendRequest(){
        String id=preview();legacy(id,"succeeded");var persisted=store.load(id);
        var first=service.confirmBrowser(caller,id);assertThat(service.reconcile(caller,id)).isEqualTo(first);
        assertThat(first.path("outcome").path("result")).isEqualTo(order());assertThat(store.load(id)).isEqualTo(persisted);assertThat(calls).isEmpty();
    }
    @Test void addedOrChangedKeyMustStillPassOriginalCommandDigest(){
        String id=preview();store.values.get(id).put("idempotencyKey","java-injected-key");
        assertThatThrownBy(()->service.confirmBrowser(caller,id)).isInstanceOf(Failure.class);assertThat(calls).isEmpty();
    }
    @Test void explicitLegacyNullIsNotSilentlyReinterpretedAsANewKey(){
        String id=preview();var command=store.values.get(id);command.putNull("idempotencyKey");command.put("digest",TransactionCommandService.commandDigest(command));
        responses.add(new Failure(400,"missing key",false));service.confirmBrowser(caller,id);assertThat(calls).singleElement().satisfies(c->assertThat(c.key()).isNull());
    }
    @ParameterizedTest @ValueSource(booleans={false,true}) void directAndCartUseOneConfirmationKeyWithIdenticalReplayPayload(boolean cart){
        org.springframework.test.util.ReflectionTestUtils.setField(service,"cartEnabled",true);
        responses.add(n("{\"itemType\":\"PRODUCT\",\"itemId\":42,\"quantity\":2,\"unitPriceMinor\":100,\"payableMinor\":180}"));
        var input=n("{\"productId\":42,\"quantity\":2,\"cartCheckout\":"+cart+"}");String id=service.preview(caller,"create_order",input).path("proposal").path("confirmationId").asText();calls.clear();
        responses.add(new Failure(503,"lost",true));responses.add(order());service.confirmBrowser(caller,id);
        assertThat(calls).hasSize(2).allMatch(c->c.key().equals(id)&&c.path().equals(cart?"/api/orders/cart":"/api/orders"));
        assertThat(calls.get(0).body()).isEqualTo(calls.get(1).body());assertThat(calls.get(0).body().has("cartCheckout")).isFalse();
    }
    @Test void firstSuccessHasOneWriteAndReceiptReuses(){String id=preview();responses.add(order());var result=service.confirm(caller,id,"确认下单");
        assertThat(result.path("outcome").path("result").path("id").asText()).isEqualTo("order-1");
        assertThat(service.confirm(caller,id,"确认下单")).isEqualTo(result);assertThat(service.reconcile(caller,id)).isEqualTo(result);
        assertThat(calls).hasSize(1);assertThat(calls.get(0).method()).isEqualTo("POST");}
    @Test void lostResponseReplaysOriginalCommandWithoutGet(){String id=preview();responses.add(new Failure(503,"lost",true));responses.add(order());
        assertThat(service.confirm(caller,id,"确认下单").path("pending").asBoolean()).isFalse();
        assertThat(calls).hasSize(2).allMatch(c->c.method().equals("POST")&&c.path().equals("/api/orders"));
        assertThat(calls.get(0).key()).isEqualTo(calls.get(1).key());assertThat(calls.get(0).body()).isEqualTo(calls.get(1).body());
        assertThat(calls.get(0).body().path("userCouponId").asText()).isEqualTo("coupon-1");
        assertThat(calls.get(0).body().path("expectedPayableMinor").asLong()).isEqualTo(180);
        assertThat(calls).allMatch(c->c.timeout().compareTo(Duration.ofSeconds(5))<=0);}
    @ParameterizedTest @ValueSource(ints={400,401,403,409,422,429}) void definiteFirstRejectDoesNotReplay(int status){String id=preview();responses.add(new Failure(status,"rejected",false));
        var result=service.confirmBrowser(caller,id);
        assertThat(result.path("outcome").path("status").asText()).isEqualTo("rejected");
        assertThat(result.get("pending").booleanValue()).isFalse();
        assertThat(service.current(caller)).isEqualTo(result);
        assertThat(calls).hasSize(1);}
    @ParameterizedTest @ValueSource(ints={401,403,409,503}) void replayFailurePreservesUnknownAndManualRecovery(int status){String id=preview();responses.add(new Failure(503,"lost",true));responses.add(new Failure(status,"replay failure",status>=500));
        var result=service.confirm(caller,id,"确认下单");assertThat(result.path("pending").asBoolean()).isTrue();
        assertThat(service.confirm(caller,id,"确认下单")).isEqualTo(result);assertThat(calls).hasSize(2);
        responses.add(order());var recovered=service.reconcile(caller,id);assertThat(recovered.path("pending").asBoolean()).isFalse();
        assertThat(calls).hasSize(3);assertThat(calls.get(2).method()).isEqualTo("GET");assertThat(calls.get(2).path()).contains("by-idempotency-key/"+calls.get(0).key());}
    @Test void unchangedUnknownDoesNotInventFailureOrNewCommand(){String id=preview();responses.add(new Failure(503,"lost",true));responses.add(new Failure(503,"lost",true));service.confirm(caller,id,"确认下单");
        responses.add(new Failure(404,"not found",false));assertThat(service.reconcile(caller,id).path("pending").asBoolean()).isTrue();
        assertThat(calls.stream().filter(c->c.method().equals("POST")).count()).isEqualTo(2);}
    @Test void wrongOwnerScopePhraseAndTamperNeverExecute(){String id=preview();
        assertThatThrownBy(()->service.confirm(new TransactionCommandService.Caller("other","scope-1","t",Map.of()),id,"确认下单")).isInstanceOf(Failure.class);
        assertThatThrownBy(()->service.confirm(caller,id,"确认支付")).isInstanceOf(Failure.class);
        store.values.get(id).withObject("payload").put("quantity",9);
        assertThatThrownBy(()->service.confirm(caller,id,"确认下单")).isInstanceOf(Failure.class);assertThat(calls).isEmpty();}
    @Test void oldConfirmationCannotExecuteAfterPreviewReplacement(){
        String old = preview();
        String current = preview();
        assertThatThrownBy(() -> service.confirmBrowser(caller, old))
                .isInstanceOfSatisfying(Failure.class, failure -> assertThat(failure.status).isEqualTo(409));
        assertThat(store.load(old).path("state").asText()).isEqualTo("awaiting");
        var checkout = service.current(caller);
        assertThat(checkout.path("proposal").path("confirmationId").asText()).isEqualTo(current);
        assertThat(checkout.get("pending").booleanValue()).isFalse();
        assertThat(calls).isEmpty();
    }
    @Test void expiredPreviewDoesNotWrite(){String id=preview();service=new TransactionCommandService(store,backend,json,Clock.offset(Clock.systemUTC(),Duration.ofHours(1)));
        assertThatThrownBy(()->service.confirm(caller,id,"确认下单")).isInstanceOf(Failure.class);assertThat(calls).isEmpty();}
    @ParameterizedTest @ValueSource(booleans={false,true}) void previewOrDismissWinningRacePreventsOldConfirmation(boolean dismiss){
        String id=preview();store.beforeClaim=()->{if(dismiss)store.indices.remove(caller.scope());else preview();};
        assertThatThrownBy(()->service.confirm(caller,id,"确认下单")).isInstanceOf(Failure.class);
        assertThat(calls).noneMatch(c->c.path().equals("/api/orders"));assertThat(store.load(id).path("state").asText()).isEqualTo("awaiting");
    }
    @Test void successfulReceiptSurvivesNewPreview(){String id=preview();responses.add(order());var receipt=service.confirm(caller,id,"确认下单");preview();
        assertThat(service.reconcile(caller,id)).isEqualTo(receipt);assertThat(service.confirm(caller,id,"确认下单")).isEqualTo(receipt);assertThat(calls).isEmpty();}
    @Test void browserReceiptSurvivesNewCardForDifferentAction(){String id=preview();responses.add(order());var receipt=service.confirmBrowser(caller,id);
        responses.add(order());service.preview(caller,"create_payment",n("{\"orderId\":\"order-1\"}"));calls.clear();
        assertThat(service.confirmBrowser(caller,id)).isEqualTo(receipt);assertThat(calls).isEmpty();}
    @Test void readOnlyQuoteRetriesOnceBeforeSavingOneConfirmation(){responses.add(new Failure(503,"quote unavailable",true));responses.add(n("{\"itemType\":\"PRODUCT\",\"itemId\":42,\"quantity\":2,\"unitPriceMinor\":100,\"payableMinor\":180}"));
        service.preview(caller,"create_order",n("{\"productId\":\"42\",\"quantity\":2}"));assertThat(calls).hasSize(2).allMatch(c->c.path().equals("/api/orders/preview"));assertThat(store.values).hasSize(1);}
    @Test void quoteRejectionDoesNotRetryOrCreateConfirmation(){responses.add(new Failure(409,"quote rejected",false));
        assertThatThrownBy(()->service.preview(caller,"create_order",n("{\"productId\":42,\"quantity\":2}"))).isInstanceOf(Failure.class);assertThat(calls).hasSize(1);assertThat(store.values).isEmpty();}
    @Test void executingClaimSurvivesCrashAndAllowsReadOnlyRecovery(){String id=preview();var current=store.load(id);var claimed=current.deepCopy();claimed.put("state","executing");store.compareAndSet(current,claimed);
        assertThat(service.confirm(caller,id,"确认下单").path("pending").asBoolean()).isTrue();assertThat(calls).isEmpty();
        responses.add(order());assertThat(service.reconcile(caller,id).path("pending").asBoolean()).isFalse();assertThat(calls).singleElement().satisfies(c->assertThat(c.method()).isEqualTo("GET"));}
    @Test void concurrentConfirmationClaimsOnlyOneExecutor() throws Exception {String id=preview();CountDownLatch entered=new CountDownLatch(1),release=new CountDownLatch(1);AtomicInteger writes=new AtomicInteger();
        when(backend.request(anyString(),anyString(),anyString(),nullable(JsonNode.class),nullable(String.class),anyMap(),any(Duration.class))).thenAnswer(i->{writes.incrementAndGet();entered.countDown();assertThat(release.await(2,TimeUnit.SECONDS)).isTrue();return order();});
        var executor=Executors.newFixedThreadPool(2);try{Future<JsonNode> first=executor.submit(()->service.confirm(caller,id,"确认下单"));assertThat(entered.await(2,TimeUnit.SECONDS)).isTrue();
            assertThat(service.confirm(caller,id,"确认下单").path("pending").asBoolean()).isTrue();release.countDown();assertThat(first.get(2,TimeUnit.SECONDS).path("pending").asBoolean()).isFalse();assertThat(writes).hasValue(1);
        }finally{release.countDown();executor.shutdownNow();}}
    @ParameterizedTest @ValueSource(strings={"create_payment","cancel_order","create_refund"}) void otherActionsKeepQueryBeforeReplay(String action){
        responses.add(order());JsonNode input=n("{\"orderId\":\"order-1\",\"items\":[{\"itemId\":42,\"quantity\":1}],\"reason\":\"测试\"}");
        if(action.equals("create_refund"))responses.add(n("{\"amountMinor\":100,\"items\":[{\"itemId\":42,\"quantity\":1}]}"));
        String id=service.preview(caller,action,input).path("proposal").path("confirmationId").asText();calls.clear();
        if(action.equals("create_refund"))assertThat(store.load(id).path("idempotencyKey").asText()).startsWith("java-");
        else assertThat(store.load(id).path("idempotencyKey").isNull()).isTrue();
        responses.add(new Failure(503,"lost",true));responses.add(action.equals("cancel_order")?order():new Failure(404,"missing",false));responses.add(n("{\"id\":\"done\",\"status\":\"CANCELLED\"}"));
        service.confirm(caller,id,TransactionCommandService.phrase(action));assertThat(calls.stream().map(Call::method)).containsExactly("POST","GET","POST");}
    class MemoryStore extends TransactionCommandStore {
        Map<String,ObjectNode> values=new HashMap<>();Map<String,String> indices=new HashMap<>();
        Runnable beforeClaim;
        MemoryStore(){super(null,json);}
        @Override public synchronized ObjectNode load(String id){var v=values.get(id);return v==null?null:v.deepCopy();}
        @Override public synchronized ObjectNode current(String scope){return load(indices.get(scope));}
        @Override public synchronized boolean create(String scope,ObjectNode value){var old=current(scope);if(old!=null&&Set.of("executing","unknown").contains(old.path("state").asText()))return false;String id=value.path("id").asText();values.put(id,value.deepCopy());indices.put(scope,id);return true;}
        @Override public synchronized boolean compareAndSet(ObjectNode old,ObjectNode next){String id=old.path("id").asText();if(!Objects.equals(values.get(id),old))return false;values.put(id,next.deepCopy());return true;}
        @Override public synchronized boolean claim(String scope,ObjectNode old,ObjectNode next){if(beforeClaim!=null){var run=beforeClaim;beforeClaim=null;run.run();}if(!Objects.equals(indices.get(scope),old.path("id").asText()))return false;return compareAndSet(old,next);}
    }
}
