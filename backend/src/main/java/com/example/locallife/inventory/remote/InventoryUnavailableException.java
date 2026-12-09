package com.example.locallife.inventory.remote;

/** Transport or unresolved receipt: callers must keep the original command identity. */
public class InventoryUnavailableException extends IllegalStateException {
    public InventoryUnavailableException(String message) { super(message); }
    public InventoryUnavailableException(String message, Throwable cause) { super(message, cause); }
}
