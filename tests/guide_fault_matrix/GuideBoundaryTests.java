package com.example.locallife.browsercommerce;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import static org.assertj.core.api.Assertions.*;
import static com.example.locallife.browsercommerce.TransactionBackendClient.Failure;

class GuideBoundaryTests {
    TransactionCommandServiceTests f = new TransactionCommandServiceTests();
    String prepare(String action){
        f.setup(); f.responses.add(f.order());
        if(action.equals("create_refund")) f.responses.add(f.n("{\"amountMinor\":100,\"items\":[{\"itemId\":42,\"quantity\":1}]}"));
        String id=f.service.preview(f.caller,action,f.n("{\"orderId\":\"order-1\",\"items\":[{\"itemId\":42,\"quantity\":1}],\"reason\":\"fixture\"}")).path("proposal").path("confirmationId").asText();
        f.calls.clear(); return id;
    }
    String lookup(String action,String id) {
        return "/api/payments/orders/order-1"+(action.equals("create_refund") ? "/partial-refunds/by-key/"+f.store.load(id).path("idempotencyKey").asText() : "");
    }
    @ParameterizedTest @ValueSource(strings={"create_payment","create_refund"})
    void lostAckFindsExistingReceipt(String action) {
        String id=prepare(action);
        f.responses.add(new Failure(503,"lost",true));f.responses.add(f.n("{\"id\":\"receipt-1\"}"));
        for(int i=0;i<2;i++)assertThat(f.service.confirmBrowser(f.caller,id).at("/outcome/result/id").asText()).isEqualTo("receipt-1");
        assertThat(f.calls).extracting(c->c.method()).containsExactly("POST","GET");
        assertThat(f.calls.get(1).path()).isEqualTo(lookup(action,id));
        if(action.equals("create_refund"))assertThat(f.calls.get(0).key()).isEqualTo(f.store.load(id).path("idempotencyKey").asText());
    }
    @ParameterizedTest @ValueSource(strings={"create_payment","create_refund"})
    void unresolvedThenReadOnly(String action){
        String id=prepare(action);
        for(int i=0;i<4;i++) f.responses.add(new Failure(503,"timeout",true));
        for(int i=0;i<2;i++)assertThat(f.service.confirmBrowser(f.caller,id).path("pending").asBoolean()).isTrue();
        f.responses.add(new Failure(503,"offline",true)); assertThat(f.service.reconcile(f.caller,id).path("pending").asBoolean()).isTrue();
        f.responses.add(f.n("{\"id\":\"receipt-2\"}"));
        assertThat(f.service.reconcile(f.caller,id).at("/outcome/result/id").asText()).isEqualTo("receipt-2");
        assertThat(f.calls).extracting(c->c.method()).containsExactly("POST","GET","POST","GET","GET","GET");
        assertThat(f.calls.get(0)).isEqualTo(f.calls.get(2));
        assertThat(f.calls.stream().filter(c->c.method().equals("GET"))).allMatch(c->c.path().equals(lookup(action,id)));
    }
    @ParameterizedTest @ValueSource(strings={"create_payment","create_refund"})
    void noConfirmationNoEffect(String action){
        String id=prepare(action);
        f.service.reconcile(f.caller,id);
        assertThatThrownBy(()->f.service.confirm(f.caller,id,"wrong")).isInstanceOf(Failure.class);
        assertThatThrownBy(()->f.service.confirmBrowser(new TransactionCommandService.Caller("other","scope-1","fixture",java.util.Map.of()),id)).isInstanceOf(Failure.class);
        assertThatThrownBy(()->f.service.confirmBrowser(new TransactionCommandService.Caller("user-1","other","fixture",java.util.Map.of()),id)).isInstanceOf(Failure.class);
        assertThat(f.calls).isEmpty();
    }
}
