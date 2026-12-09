package com.example.locallife.ordering;

/** The initial order INSERT rolled back before any remote inventory command. */
public class OrderCreateContentionException extends RuntimeException {
    public OrderCreateContentionException(Throwable cause) { super("订单幂等键并发写入冲突",cause); }
}
