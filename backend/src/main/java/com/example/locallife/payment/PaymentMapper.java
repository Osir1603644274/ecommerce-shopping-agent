package com.example.locallife.payment;

import org.apache.ibatis.annotations.Insert;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;
import org.apache.ibatis.annotations.Select;
import org.apache.ibatis.annotations.Update;

import java.time.LocalDateTime;

@Mapper
interface PaymentMapper {
    @Insert("""
            INSERT INTO payment_channel_check(payment_id,next_check_at,close_after)
            VALUES(#{id},FROM_UNIXTIME(#{epochMillis}/1000.0),FROM_UNIXTIME(#{epochMillis}/1000.0))
            ON DUPLICATE KEY UPDATE close_after=COALESCE(close_after,FROM_UNIXTIME(#{epochMillis}/1000.0))
            """)
    int scheduleChannelClose(@Param("id") String id, @Param("epochMillis") long epochMillis);

    @Select("SELECT COUNT(*) FROM payment_channel_check WHERE payment_id=#{id} AND close_after<=CURRENT_TIMESTAMP(3)")
    boolean channelCloseDue(String id);

    @Insert("""
            INSERT INTO payment_channel_check(payment_id,next_check_at) VALUES(#{id},CURRENT_TIMESTAMP(3))
            ON DUPLICATE KEY UPDATE next_check_at=LEAST(next_check_at,CURRENT_TIMESTAMP(3))
            """)
    int rememberChannelCheck(String id);

    @Select("""
            SELECT payment_id FROM payment_channel_check WHERE next_check_at<=CURRENT_TIMESTAMP(3)
            ORDER BY next_check_at,payment_id LIMIT 32
            """)
    java.util.List<String> dueChannelChecks();

    @Update("""
            UPDATE payment_channel_check SET next_check_at=DATE_ADD(CURRENT_TIMESTAMP(3),INTERVAL 10 SECOND)
            WHERE payment_id=#{id} AND next_check_at<=CURRENT_TIMESTAMP(3)
            """)
    int deferChannelCheck(String id);

    @Update("UPDATE payment_channel_check SET next_check_at=NULL WHERE payment_id=#{id}")
    int finishChannelCheck(String id);

    @Insert("""
            INSERT INTO payment_channel_refund(refund_id,late_payment,next_check_at)
            VALUES(#{id},#{late},CURRENT_TIMESTAMP(3)) ON DUPLICATE KEY UPDATE refund_id=refund_id
            """)
    int submitChannelRefund(@Param("id") String id,@Param("late") boolean late);

    @Select("SELECT refund_id FROM payment_channel_refund WHERE next_check_at<=CURRENT_TIMESTAMP(3) ORDER BY next_check_at,refund_id LIMIT 32")
    java.util.List<String> dueRefundChecks();

    @Update("""
            UPDATE payment_channel_refund SET next_check_at=DATE_ADD(CURRENT_TIMESTAMP(3),INTERVAL 10 SECOND)
            WHERE refund_id=#{id} AND next_check_at<=CURRENT_TIMESTAMP(3)
            """)
    int deferRefundCheck(String id);

    @Select("SELECT late_payment FROM payment_channel_refund WHERE refund_id=#{id} FOR UPDATE")
    Boolean lockRefundWork(String id);

    @Update("UPDATE payment_channel_refund SET next_check_at=NULL WHERE refund_id=#{id}")
    int finishRefundCheck(String id);

    @Select("SELECT COUNT(*) FROM order_line_allocation WHERE order_id=#{orderId}")
    int cartLines(@Param("orderId") String orderId);

    String PAYMENT_COLUMNS = """
            id, payment_no, COALESCE(order_id,flash_order_id) AS order_id, user_id, provider, status, amount_minor,
            currency, provider_trade_no, paid_at, version, created_at, updated_at
            """;

    @Insert("""
            INSERT INTO payment_record(
                id, payment_no, order_id, flash_order_id, user_id, provider, status,
                amount_minor, currency, version
            ) VALUES(
                #{payment.id}, #{payment.paymentNo}, CASE WHEN #{flash} THEN NULL ELSE #{payment.orderId} END,
                CASE WHEN #{flash} THEN #{payment.orderId} ELSE NULL END, #{payment.userId},
                #{payment.provider}, #{payment.status}, #{payment.amountMinor},
                #{payment.currency}, 0
            )
            """)
    int insertPayment(@Param("payment") PaymentRecord payment, @Param("flash") boolean flash);

    @Select("SELECT " + PAYMENT_COLUMNS + " FROM payment_record WHERE id = #{id}")
    PaymentRecord findById(@Param("id") String id);

    @Select("SELECT " + PAYMENT_COLUMNS + " FROM payment_record WHERE flash_order_id=#{id}")
    PaymentRecord findFlash(String id);

    @Select("SELECT COUNT(*) FROM payment_record WHERE id=#{id} AND flash_order_id IS NOT NULL")
    boolean isFlash(String id);

    @Select("SELECT " + PAYMENT_COLUMNS + " FROM payment_record WHERE payment_no = #{paymentNo}")
    PaymentRecord findByPaymentNo(@Param("paymentNo") String paymentNo);

    @Select("SELECT " + PAYMENT_COLUMNS + " FROM payment_record WHERE payment_no=#{paymentNo} FOR UPDATE")
    PaymentRecord lockByPaymentNo(@Param("paymentNo") String paymentNo);

    @Select("SELECT " + PAYMENT_COLUMNS + " FROM payment_record WHERE order_id = #{orderId}")
    PaymentRecord findByOrderId(@Param("orderId") String orderId);

    @Update("""
            UPDATE payment_record
            SET status = 'SUCCESS', provider_trade_no = #{providerTradeNo},
                paid_at = #{paidAt}, version = version + 1
            WHERE id = #{id} AND status = 'CREATED'
            """)
    int markSuccess(
            @Param("id") String id,
            @Param("providerTradeNo") String providerTradeNo,
            @Param("paidAt") LocalDateTime paidAt
    );

    @Update("""
            UPDATE payment_record
            SET status = 'FAILED', provider_trade_no = #{providerTradeNo}, version = version + 1
            WHERE id = #{id} AND status = 'CREATED'
            """)
    int markFailed(
            @Param("id") String id,
            @Param("providerTradeNo") String providerTradeNo
    );

    @Update("UPDATE payment_record SET status='CLOSED',version=version+1 WHERE id=#{id} AND status='CREATED'")
    int markChannelClosed(String id);

    @Insert("""
            INSERT INTO payment_notification(
                provider, event_id, payment_no, payload_hash
            ) VALUES(#{provider}, #{eventId}, #{paymentNo}, #{payloadHash})
            """)
    int insertNotification(
            @Param("provider") String provider,
            @Param("eventId") String eventId,
            @Param("paymentNo") String paymentNo,
            @Param("payloadHash") String payloadHash
    );

    @Select("""
            SELECT payload_hash FROM payment_notification
            WHERE provider = #{provider} AND event_id = #{eventId}
            """)
    String findNotificationHash(
            @Param("provider") String provider,
            @Param("eventId") String eventId
    );

    @Insert("""
            INSERT INTO refund_record(
                id, refund_no, payment_id, order_id, flash_order_id, user_id,
                amount_minor, reason, status
            ) VALUES(
                #{refund.id}, #{refund.refundNo}, #{refund.paymentId}, CASE WHEN #{flash} THEN NULL ELSE #{refund.orderId} END,
                CASE WHEN #{flash} THEN #{refund.orderId} ELSE NULL END,
                #{refund.userId}, #{refund.amountMinor}, #{refund.reason}, #{refund.status}
            )
            """)
    int insertRefund(@Param("refund") RefundRecord refund, @Param("flash") boolean flash);

    @Select("""
            SELECT id, refund_no, payment_id, COALESCE(order_id,flash_order_id) AS order_id, user_id, amount_minor,
                   reason, status, provider_refund_no, refunded_at, created_at, updated_at
            FROM refund_record WHERE id = #{id}
            """)
    RefundRecord findRefundById(@Param("id") String id);

    @Select("SELECT id FROM refund_record WHERE refund_no=#{refundNo}")
    String findRefundIdByNo(@Param("refundNo") String refundNo);

    @Select("""
            SELECT id, refund_no, payment_id, order_id, user_id, amount_minor,
                   reason, status, provider_refund_no, refunded_at, created_at, updated_at
            FROM refund_record WHERE order_id = #{orderId}
            """)
    RefundRecord findRefundByOrderId(@Param("orderId") String orderId);

    @Select("""
            SELECT id, refund_no, payment_id, flash_order_id AS order_id, user_id, amount_minor,
                   reason, status, provider_refund_no, refunded_at, created_at, updated_at
            FROM refund_record WHERE flash_order_id=#{id}
            """)
    RefundRecord findFlashRefund(String id);

    @Update("""
            UPDATE refund_record
            SET status = 'SUCCESS', provider_refund_no = #{providerRefundNo},
                refunded_at = #{refundedAt}, updated_at = CURRENT_TIMESTAMP
            WHERE id = #{id} AND status = 'PROCESSING'
            """)
    int markRefundSuccess(
            @Param("id") String id,
            @Param("providerRefundNo") String providerRefundNo,
            @Param("refundedAt") LocalDateTime refundedAt
    );
}
