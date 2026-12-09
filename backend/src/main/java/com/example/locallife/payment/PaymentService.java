package com.example.locallife.payment;

import com.example.locallife.common.BusinessConflictException;
import com.example.locallife.common.ForbiddenOperationException;
import com.example.locallife.common.InvalidBusinessStateException;
import com.example.locallife.common.ResourceNotFoundException;
import com.example.locallife.ordering.CustomerOrder;

import com.example.locallife.ordering.OrderStatus;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Clock;
import java.time.Instant;
import java.time.LocalDateTime;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.HexFormat;
import java.util.Locale;
import java.util.UUID;

@Service
@org.springframework.boot.autoconfigure.condition.ConditionalOnExpression("'${ordinary-payment.role:local}' != 'trade'")
public class PaymentService {
    private static final DateTimeFormatter PAYMENT_TIME = DateTimeFormatter.ofPattern("yyyyMMddHHmmss");
    private final PaymentMapper mapper;
    private final PaymentOrders orderService;
    private final PaymentSignature signature;
    private final PaymentProperties properties;
    private final Clock clock;

    @Autowired
    public PaymentService(
            PaymentMapper mapper,
            PaymentOrders orderService,
            PaymentSignature signature,
            PaymentProperties properties
    ) {
        this(mapper, orderService, signature, properties, Clock.systemUTC());
    }

    PaymentService(
            PaymentMapper mapper,
            PaymentOrders orderService,
            PaymentSignature signature,
            PaymentProperties properties,
            Clock clock
    ) {
        this.mapper = mapper;
        this.orderService = orderService;
        this.signature = signature;
        this.properties = properties;
        this.clock = clock;
    }

    // A duplicate INSERT waits for the winner's commit. Its subsequent lookup
    // must use a fresh snapshot rather than the initial REPEATABLE_READ view.
    @Transactional(isolation=org.springframework.transaction.annotation.Isolation.READ_COMMITTED)
    public PaymentRecord create(String orderId, String userId) {
        CustomerOrder order = orderService.owned(orderId, userId);
        return createRecord(order.id(),userId,order.payableMinor(),order.currency(),order.expiresAt(),
                OrderStatus.PENDING_PAYMENT.name().equals(order.status()),false);
    }

    @Transactional(isolation=org.springframework.transaction.annotation.Isolation.READ_COMMITTED)
    public PaymentRecord createFlash(FlashPayments.Quote quote) {
        return createRecord(quote.orderId(),quote.userId(),quote.amount(),"CNY",quote.expiresAt(),true,true);
    }

    private PaymentRecord createRecord(String orderId,String userId,long amount,String currency,
            LocalDateTime expiresAt,boolean payable,boolean flash) {
        PaymentRecord existing = flash ? mapper.findFlash(orderId) : mapper.findByOrderId(orderId);
        if (existing != null) {
            if (expiresAt!=null && PaymentCheckout.PROVIDER.equals(existing.provider()) && "CREATED".equals(existing.status()))
                mapper.scheduleChannelClose(existing.id(),expiresAt.toInstant(ZoneOffset.UTC).toEpochMilli());
            return existing;
        }
        if (!payable || expiresAt==null || !LocalDateTime.now(clock).isBefore(expiresAt)) {
            throw new InvalidBusinessStateException("订单当前不可支付");
        }
        PaymentRecord payment = new PaymentRecord(
                UUID.randomUUID().toString(),
                newPaymentNo(LocalDateTime.now(clock)),
                orderId,
                userId,
                properties.externalChannel() ? PaymentCheckout.PROVIDER : "LOCAL_SIMULATOR",
                "CREATED",
                amount,
                currency,
                null,
                null,
                0L,
                null,
                null
        );
        try {
            mapper.insertPayment(payment,flash);
        } catch (DuplicateKeyException exception) {
            PaymentRecord raced = flash ? mapper.findFlash(orderId) : mapper.findByOrderId(orderId);
            if (raced != null) {
                return raced;
            }
            throw new BusinessConflictException("支付单正在创建，请按原订单查询或重试");
        } catch (org.springframework.dao.ConcurrencyFailureException exception) {
            throw new BusinessConflictException("支付单正在并发创建，请按原订单查询或重试");
        }
        if (PaymentCheckout.PROVIDER.equals(payment.provider()))
            mapper.scheduleChannelClose(payment.id(),expiresAt.toInstant(ZoneOffset.UTC).toEpochMilli());
        return requirePayment(payment.id());
    }

    @Transactional(readOnly = true)
    public PaymentRecord getByOrderId(String orderId, String userId) {
        orderService.owned(orderId, userId);
        PaymentRecord payment = mapper.findByOrderId(orderId);
        if (payment == null) {
            throw new ResourceNotFoundException("订单对应的支付单不存在");
        }
        return payment;
    }

    @Transactional(isolation=org.springframework.transaction.annotation.Isolation.READ_COMMITTED)
    public PaymentRecord processCallback(
            String provider,
            PaymentCallbackRequest request,
            String callbackSignature
    ) {
        signature.verify(request, callbackSignature);
        PaymentRecord payment = mapper.lockByPaymentNo(request.paymentNo());
        if (payment == null) throw new ResourceNotFoundException("支付单不存在");
        if (!payment.provider().equals(provider)) {
            throw new ForbiddenOperationException("支付渠道不匹配");
        }
        if ((request.currency() != null || PaymentCheckout.PROVIDER.equals(provider))
                && !payment.currency().equals(request.currency())) {
            throw new ForbiddenOperationException("支付币种不匹配");
        }
        // A channel retry signs a fresh timestamp. Persist only the immutable facts.
        String payloadHash = sha256(request.currency() == null
                ? request.legacyPayload(0L) : request.signedPayload(0L));
        try {
            mapper.insertNotification(provider, request.eventId(), request.paymentNo(), payloadHash);
        } catch (DuplicateKeyException duplicate) {
            String storedHash = mapper.findNotificationHash(provider, request.eventId());
            boolean originalLegacyEvent = request.currency() == null
                    && sha256(request.legacyPayload(request.timestamp())).equals(storedHash);
            if (!payloadHash.equals(storedHash) && !originalLegacyEvent) {
                throw new ForbiddenOperationException("相同支付事件号的通知负载不一致");
            }
            return requirePaymentNo(request.paymentNo());
        } catch (org.springframework.dao.ConcurrencyFailureException exception) {
            throw new BusinessConflictException("支付通知正在并发处理，请按原支付单回查或重试");
        }
        if (!payment.amountMinor().equals(request.amountMinor())) {
            throw new ForbiddenOperationException("支付金额不匹配");
        }
        if ("SUCCESS".equals(request.status())) {
            if ("SUCCESS".equals(payment.status())) {
                if (PaymentCheckout.PROVIDER.equals(provider) && !request.providerTradeNo().equals(payment.providerTradeNo()))
                    throw new ForbiddenOperationException("同一支付单出现不同渠道扣款流水");
                return payment;
            }
            if (mapper.markSuccess(payment.id(), request.providerTradeNo(),
                    LocalDateTime.ofInstant(Instant.ofEpochSecond(request.timestamp()), ZoneOffset.UTC)) != 1) {
                throw new BusinessConflictException("支付状态已变更");
            }
            if (mapper.isFlash(payment.id())) orderService.flashPaid(payment);
            else orderService.paid(payment);
            if (PaymentCheckout.PROVIDER.equals(provider)) mapper.finishChannelCheck(payment.id());
        } else if ("CLOSED".equals(request.status()) && PaymentCheckout.PROVIDER.equals(provider)) {
            if (!"CLOSED".equals(payment.status()) && mapper.markChannelClosed(payment.id())!=1)
                throw new BusinessConflictException("渠道关单结果与支付状态冲突");
            mapper.finishChannelCheck(payment.id());
        } else if ("FAILED".equals(request.status())) {
            mapper.markFailed(payment.id(), request.providerTradeNo());
        } else {
            throw new InvalidBusinessStateException("不支持的支付回调状态");
        }
        return requirePayment(payment.id());
    }

    @Transactional(isolation=org.springframework.transaction.annotation.Isolation.READ_COMMITTED)
    public PaymentRecord simulateSuccess(String paymentId, String userId) {
        if (!properties.simulatorEnabled()) {
            throw new ForbiddenOperationException("本地支付模拟器未启用");
        }
        PaymentRecord payment = requirePayment(paymentId);
        if (!payment.userId().equals(userId)) {
            throw new ForbiddenOperationException("无权操作该支付单");
        }
        if (PaymentCheckout.PROVIDER.equals(payment.provider()))
            throw new InvalidBusinessStateException("独立渠道支付必须使用渠道扣款回执");
        long timestamp = Instant.now(clock).getEpochSecond();
        PaymentCallbackRequest callback = new PaymentCallbackRequest(
                UUID.randomUUID().toString(),
                payment.paymentNo(),
                "SIM-" + UUID.randomUUID(),
                payment.amountMinor(),
                "SUCCESS",
                timestamp
        );
        return processCallback(payment.provider(), callback, signature.sign(callback));
    }

    @Transactional(isolation=org.springframework.transaction.annotation.Isolation.READ_COMMITTED)
    public RefundRecord requestRefund(String orderId, String userId, String reason) {
        CustomerOrder order = orderService.owned(orderId, userId);
        if (orderService.cartLines(order.id()) != 0) {
            throw new BusinessConflictException("购物车订单请使用按数量退款接口，不能混用整单退款");
        }
        PaymentRecord payment = mapper.findByOrderId(orderId);
        if (payment == null || !"SUCCESS".equals(payment.status())) {
            throw new InvalidBusinessStateException("订单没有可退款的成功支付");
        }
        RefundRecord existing = mapper.findRefundByOrderId(orderId);
        if (existing != null) {
            return existing;
        }
        orderService.beginRefund(order.id(),userId,reason);
        RefundRecord refund = new RefundRecord(
                UUID.randomUUID().toString(),
                "R" + newPaymentNo(LocalDateTime.now(clock)).substring(1),
                payment.id(),
                order.id(),
                userId,
                payment.amountMinor(),
                reason.strip(),
                "PROCESSING",
                null,
                null,
                null,
                null
        );
        return persistRefund(refund);
    }

    @Transactional
    public RefundRecord simulateRefundSuccess(String refundId, String userId) {
        if (!properties.simulatorEnabled()) {
            throw new ForbiddenOperationException("本地支付模拟器未启用");
        }
        RefundRecord refund = requireRefund(refundId);
        if (!refund.userId().equals(userId)) {
            throw new ForbiddenOperationException("无权操作该退款单");
        }
        if ("SUCCESS".equals(refund.status())) {
            return refund;
        }
        if (PaymentCheckout.PROVIDER.equals(requirePayment(refund.paymentId()).provider())) {
            mapper.submitChannelRefund(refund.id(),false);
            return refund;
        }
        if (mapper.markRefundSuccess(refund.id(), "SIM-R-" + UUID.randomUUID(),
                LocalDateTime.now(clock)) != 1) {
            throw new BusinessConflictException("退款状态已变更");
        }
        orderService.refunded(refund);
        return requireRefund(refund.id());
    }

    @Transactional(isolation=org.springframework.transaction.annotation.Isolation.READ_COMMITTED)
    public RefundRecord reconcileRefund(RefundChannelReceipt receipt,String signed) {
        signature.verify(receipt,signed);
        if (!"SUCCESS".equals(receipt.status())) throw new BusinessConflictException("渠道尚未确认退款成功");
        String id=mapper.findRefundIdByNo(receipt.refundNo());
        if (id==null) throw new ResourceNotFoundException("退款单不存在");
        Boolean late=mapper.lockRefundWork(id);
        if (late==null) throw new BusinessConflictException("找不到渠道退款任务");
        RefundRecord refund=requireRefund(id);
        PaymentRecord payment=requirePayment(refund.paymentId());
        if (!PaymentCheckout.PROVIDER.equals(payment.provider()) || !payment.paymentNo().equals(receipt.paymentNo())
                || !payment.currency().equals(receipt.currency()) || !refund.amountMinor().equals(receipt.amountMinor()))
            throw new BusinessConflictException("渠道退款回执不匹配");
        if (!"SUCCESS".equals(refund.status())) {
            if (mapper.markRefundSuccess(id,receipt.refundNo(),LocalDateTime.now(clock))!=1)
                throw new BusinessConflictException("退款状态已变更");
            if (!late) orderService.refunded(refund);
        }
        mapper.finishRefundCheck(id);
        return requireRefund(id);
    }

    private RefundRecord persistRefund(RefundRecord refund) {
        try { mapper.insertRefund(refund,false); }
        catch (DuplicateKeyException e) {
            RefundRecord existing=mapper.findRefundByOrderId(refund.orderId());
            if(existing!=null) return existing;
            throw e;
        }
        return requireRefund(refund.id());
    }

    @Transactional(isolation=org.springframework.transaction.annotation.Isolation.READ_COMMITTED)
    public RefundRecord deliverRefundIntent(String order,String user,String reason) {
        PaymentRecord p=mapper.findByOrderId(order);
        if(p==null || !p.userId().equals(user) || !"SUCCESS".equals(p.status()))
            throw new InvalidBusinessStateException("退款支付记录不匹配");
        var existing=mapper.findRefundByOrderId(order);
        if(existing!=null) return existing;
        return persistRefund(new RefundRecord(UUID.randomUUID().toString(),"R"+newPaymentNo(LocalDateTime.now(clock)).substring(1),
                p.id(),order,user,p.amountMinor(),reason,"PROCESSING",null,null,null,null));
    }

    private PaymentRecord requirePayment(String id) {
        PaymentRecord payment = mapper.findById(id);
        if (payment == null) {
            throw new ResourceNotFoundException("支付单不存在");
        }
        return payment;
    }

    private PaymentRecord requirePaymentNo(String paymentNo) {
        PaymentRecord payment = mapper.findByPaymentNo(paymentNo);
        if (payment == null) {
            throw new ResourceNotFoundException("支付单不存在");
        }
        return payment;
    }

    private RefundRecord requireRefund(String id) {
        RefundRecord refund = mapper.findRefundById(id);
        if (refund == null) {
            throw new ResourceNotFoundException("退款单不存在");
        }
        return refund;
    }

    private static String newPaymentNo(LocalDateTime now) {
        return "P" + PAYMENT_TIME.format(now)
                + UUID.randomUUID().toString().replace("-", "").substring(0, 12).toUpperCase(Locale.ROOT);
    }

    private static String sha256(String value) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256")
                    .digest(value.getBytes(StandardCharsets.UTF_8)));
        } catch (Exception exception) {
            throw new IllegalStateException("无法生成支付回调摘要", exception);
        }
    }
}
