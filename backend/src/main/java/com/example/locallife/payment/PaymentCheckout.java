package com.example.locallife.payment;

import com.example.locallife.common.BusinessConflictException;
import com.example.locallife.common.ForbiddenOperationException;
import com.example.locallife.common.ResourceNotFoundException;
import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.boot.autoconfigure.condition.ConditionalOnExpression;
import org.springframework.http.client.SimpleClientHttpRequestFactory;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;
import org.springframework.web.client.HttpClientErrorException;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClientException;

import java.time.Duration;
import java.util.Map;

/** Shared checkout for both order types. The merchant payment and lookup intent commit before network I/O. */
@Service
@ConditionalOnExpression("'${ordinary-payment.role:local}' != 'trade'")
public class PaymentCheckout implements FlashPayments {
    static final String PROVIDER = "INDEPENDENT_SIM";
    private static final Logger log = LoggerFactory.getLogger(PaymentCheckout.class);
    private final PaymentService service;
    private final PaymentMapper mapper;
    private final PaymentProperties properties;
    private final RestClient channel;
    private final com.fasterxml.jackson.databind.ObjectMapper json;

    public PaymentCheckout(PaymentService service, PaymentMapper mapper, PaymentProperties properties,
                           com.fasterxml.jackson.databind.ObjectMapper json) {
        this.service=service;
        this.mapper=mapper;
        this.properties=properties;
        this.json=json;
        var transport = new SimpleClientHttpRequestFactory();
        transport.setConnectTimeout(Duration.ofSeconds(2));
        transport.setReadTimeout(Duration.ofSeconds(3));
        this.channel = properties.externalChannel() ? RestClient.builder().baseUrl(properties.channelUrl())
                .defaultHeader("Authorization","Bearer "+properties.channelToken()).requestFactory(transport).build() : null;
    }

    @Override
    public PaymentRecord createFlash(Quote quote) { return service.createFlash(quote); }

    @Override
    public void payFlash(Quote quote) { pay(createFlash(quote).id(),quote.userId()); }

    public PaymentRecord pay(String id,String user) {
        if (!properties.simulatorEnabled()) throw new ForbiddenOperationException("本地支付模拟器未启用");
        var payment=mapper.findById(id);
        if (payment==null) throw new ResourceNotFoundException("支付单不存在");
        if (!payment.userId().equals(user)) throw new ForbiddenOperationException("无权操作该支付单");
        if ("SUCCESS".equals(payment.status())) return payment;
        if (!"CREATED".equals(payment.status())) throw new BusinessConflictException("支付单当前不可扣款");
        if (!PROVIDER.equals(payment.provider())) return service.simulateSuccess(id,user);
        if (channel==null) throw new BusinessConflictException("支付渠道暂不可用");
        mapper.rememberChannelCheck(id);
        var result=submitAndLookup(payment,mapper.channelCloseDue(id) ? "/v1/close" : "/v1/charge");
        if (result==null) throw new BusinessConflictException("支付结果待确认，请按原支付单查询");
        if ("CLOSED".equals(result.status())) throw new BusinessConflictException("支付单已关闭");
        return result;
    }

    private PaymentRecord submitAndLookup(PaymentRecord payment,String path) {
        try {
            post(path,Map.of("paymentNo",payment.paymentNo(),"amountMinor",payment.amountMinor(),"currency",payment.currency()));
        } catch (RestClientException unknown) {
            // The channel may have committed before the reply was lost. Query the same payment number.
            log.info("Checking uncertain channel response for payment {}",payment.id());
        }
        return lookup(payment);
    }

    @JsonIgnoreProperties(ignoreUnknown=true)
    private record Reply(String status,PaymentCallbackRequest event,String signature) {}

    private void post(String path,Map<String,Object> fields) {
        try {
            var body=json.writeValueAsBytes(fields);
            channel.post().uri(path).contentType(org.springframework.http.MediaType.APPLICATION_JSON)
                    .contentLength(body.length).body(body).retrieve().toBodilessEntity();
        } catch (com.fasterxml.jackson.core.JsonProcessingException invalid) {
            throw new IllegalStateException("Cannot serialize channel request",invalid);
        }
    }

    @JsonIgnoreProperties(ignoreUnknown=true)
    private record RefundReply(String status, RefundChannelReceipt event, String signature) {}

    private PaymentRecord lookup(PaymentRecord payment) {
        Reply reply;
        try {
            reply=channel.get().uri(b->b.path("/v1/charge").queryParam("paymentNo",payment.paymentNo()).build())
                    .retrieve().body(Reply.class);
        } catch (HttpClientErrorException.NotFound absent) {
            return null;
        } catch (RestClientException unavailable) {
            log.warn("Channel lookup unavailable for payment {}",payment.id());
            return null;
        }
        if (reply==null || !("SUCCESS".equals(reply.status()) || "CLOSED".equals(reply.status()))) return null;
        if (reply.event()==null || !payment.paymentNo().equals(reply.event().paymentNo())
                || !reply.status().equals(reply.event().status()))
            throw new BusinessConflictException("渠道回查返回了不匹配的支付结果");
        return service.processCallback(PROVIDER,reply.event(),reply.signature());
    }

    @Scheduled(fixedDelayString="${local-life.payment.channel-check-delay:PT5S}")
    public void recover() {
        if (channel==null) return;
        for (String id:mapper.dueChannelChecks()) {
            if (mapper.deferChannelCheck(id)==0) continue;
            try {
                var payment=mapper.findById(id);
                if (payment==null) throw new IllegalStateException("Missing payment for channel lookup");
                if ("CREATED".equals(payment.status()) && mapper.channelCloseDue(id)) submitAndLookup(payment,"/v1/close");
                else if ("CREATED".equals(payment.status())) lookup(payment);
                else mapper.finishChannelCheck(id);
            } catch (RuntimeException error) {
                log.warn("Payment channel recovery pending for {}",id,error);
            }
        }
        for (String id:mapper.dueRefundChecks()) {
            if (mapper.deferRefundCheck(id)==0) continue;
            try {
                RefundRecord refund=mapper.findRefundById(id);
                PaymentRecord payment=mapper.findById(refund.paymentId());
                post("/v1/refund",Map.of("refundNo",refund.refundNo(),
                        "paymentNo",payment.paymentNo(),"amountMinor",refund.amountMinor()));
                RefundReply reply=channel.get().uri(b->b.path("/v1/refund").queryParam("refundNo",refund.refundNo())
                        .build()).retrieve().body(RefundReply.class);
                if (reply != null && "SUCCESS".equals(reply.status())) {
                    if (reply.event() == null || !refund.refundNo().equals(reply.event().refundNo())) {
                        throw new BusinessConflictException("渠道回查返回了不匹配的退款结果");
                    }
                    service.reconcileRefund(reply.event(), reply.signature());
                }
            } catch (RuntimeException error) {
                log.warn("Channel refund recovery pending for {}",id,error);
            }
        }
    }
}
