package com.example.locallife.payment;

import com.example.locallife.ordering.CustomerOrder;
import org.springframework.web.client.ResourceAccessException;
import org.springframework.web.client.RestClient;
import java.util.Arrays;
import java.util.List;
import java.util.function.Function;

public class RemotePaymentOrders implements PaymentOrders {
    public record Intent(String user,String reason) {}
    private final List<PaymentPeer> peers;
    private final PaymentEventStore events;
    private final PaymentMapper mapper;
    public RemotePaymentOrders(String urls,String token,PaymentEventStore events,PaymentMapper mapper) {
        peers=Arrays.stream(urls.split(",")).map(url->new PaymentPeer(url.strip(),token)).toList();
        this.events=events; this.mapper=mapper;
    }
    private <T> T request(Function<RestClient,T> action) {
        for(int i=0;;i++) {
            var client=peers.get(i).http;
            try { return PaymentPeer.call(()->action.apply(client)); }
            catch(ResourceAccessException e) { if(i+1==peers.size()) throw e; }
        }
    }
    public CustomerOrder owned(String id,String user) {
        return request(c->c.get().uri("/internal/payment-orders/{id}/owned/{user}",id,user).retrieve().body(CustomerOrder.class));
    }
    public int cartLines(String id) {
        return request(c->c.get().uri("/internal/payment-orders/{id}/cart-lines",id).retrieve().body(Integer.class));
    }
    public void flashPaid(PaymentRecord p) { events.append("FLASH_PAID",p); }
    public void paid(PaymentRecord p) { events.append("PAID",p); }
    public void beginRefund(String id,String user,String reason) {
        request(c->c.post().uri("/internal/payment-orders/{id}/refund",id).body(new Intent(user,reason))
                .retrieve().toBodilessEntity());
    }
    public void refunded(RefundRecord r) { events.append("REFUNDED",mapper.findById(r.paymentId())); }
}
