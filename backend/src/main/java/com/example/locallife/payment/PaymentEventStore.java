package com.example.locallife.payment;

import java.time.LocalDateTime;
import java.util.UUID;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.annotation.Transactional;

public class PaymentEventStore {
    public record Event(String id,String kind,String orderId,String paymentId,String userId,long amount,String currency) {}
    private final JdbcTemplate jdbc;
    private final PaymentMapper mapper;
    public PaymentEventStore(JdbcTemplate jdbc,PaymentMapper mapper) { this.jdbc=jdbc; this.mapper=mapper; }

    public void append(String kind,PaymentRecord payment) {
        jdbc.update("""
            INSERT INTO payment_delivery(id,kind,order_id,payment_id,user_id,amount_minor,currency)
            VALUES(?,?,?,?,?,?,?)
            """,UUID.randomUUID().toString(),kind,payment.orderId(),payment.id(),payment.userId(),
                payment.amountMinor(),payment.currency());
    }
    Event flashPaidEvent(String orderId) {
        String id=jdbc.queryForObject("SELECT id FROM payment_delivery WHERE payment_id=? AND kind='FLASH_PAID'",
                String.class,mapper.findFlash(orderId).id());
        return event(id);
    }
    public Event event(String id) {
        return jdbc.queryForObject("SELECT id,kind,order_id,payment_id,user_id,amount_minor,currency FROM payment_delivery WHERE id=?",
                (rs,n)->new Event(rs.getString(1),rs.getString(2),rs.getString(3),rs.getString(4),
                        rs.getString(5),rs.getLong(6),rs.getString(7)),id);
    }
    @Transactional
    public void acknowledge(String id,String outcome) {
        String previous=jdbc.queryForObject("SELECT outcome FROM payment_delivery WHERE id=? FOR UPDATE",String.class,id);
        if(previous!=null) {
            if(!previous.equals(outcome)) throw new IllegalStateException("Conflicting payment event receipt");
            return;
        }
        Event e=event(id);
        if("LATE_REFUND".equals(outcome) && ("PAID".equals(e.kind()) || "FLASH_PAID".equals(e.kind()))) {
            PaymentRecord p=mapper.findById(e.paymentId());
            settleLateRefund(mapper,p,"FLASH_PAID".equals(e.kind()));
        } else if(!"APPLIED".equals(outcome)) throw new IllegalArgumentException("Invalid payment receipt");
        jdbc.update("UPDATE payment_delivery SET outcome=? WHERE id=?",outcome,id);
    }

    static void settleLateRefund(PaymentMapper mapper,PaymentRecord p,boolean flash) {
        boolean external=PaymentCheckout.PROVIDER.equals(p.provider());
        if((!external && !"LOCAL_SIMULATOR".equals(p.provider())) || !"SUCCESS".equals(p.status()))
            throw new IllegalStateException("Unsupported late payment");
        RefundRecord refund=flash ? mapper.findFlashRefund(p.orderId()) : mapper.findRefundByOrderId(p.orderId());
        if(refund==null) {
            String key=UUID.randomUUID().toString();
            refund=new RefundRecord(key,"R"+key.replace("-","").substring(0,27),p.id(),p.orderId(),p.userId(),
                    p.amountMinor(),"关闭订单收到支付成功回调","PROCESSING",null,null,null,null);
            mapper.insertRefund(refund,flash);
        }
        if(external) {
            mapper.submitChannelRefund(refund.id(),true);
            return;
        }
        if(!"SUCCESS".equals(refund.status()) && mapper.markRefundSuccess(refund.id(),
                "SIM-R-"+refund.id(),LocalDateTime.now(java.time.Clock.systemUTC()))!=1)
            throw new IllegalStateException("Late refund did not settle");
    }
}
