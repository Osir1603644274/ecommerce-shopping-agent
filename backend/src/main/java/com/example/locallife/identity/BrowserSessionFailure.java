package com.example.locallife.identity;

public class BrowserSessionFailure extends RuntimeException {
    private final int status;
    public BrowserSessionFailure(int status, String message) { super(message); this.status = status; }
    public int status() { return status; }
}
