package com.example.locallife.browsercommerce;

import com.example.locallife.identity.BrowserSessionService;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.servlet.http.HttpServletRequest;
import java.time.Duration;
import java.time.Instant;
import java.util.Map;
import java.util.UUID;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;

@RestController
@ConditionalOnProperty(name = "local-life.browser.enabled", havingValue = "true")
@RequestMapping("/api/browser")
public class BrowserCheckoutController {
    private final BrowserSessionService sessions;
    private final TransactionBackendClient backend;
    private final ObjectMapper json;

    public BrowserCheckoutController(BrowserSessionService sessions, TransactionBackendClient backend, ObjectMapper json) {
        this.sessions = sessions;
        this.backend = backend;
        this.json = json;
    }

    private JsonNode call(HttpServletRequest request, String method, String path, JsonNode body) {
        var session = sessions.require(request);
        return BrowserBusinessController.browserIds(backend.request(method, path, session.accessToken(),
                body, request.getHeader("Idempotency-Key"), Map.of(), Duration.ofSeconds(5)));
    }

    @PostMapping("/orders/preview")
    public JsonNode previewOrder(@RequestBody JsonNode body, HttpServletRequest request) {
        validateProduct(body);
        var quote = call(request, "POST", "/api/orders/preview", body);
        var result = json.createObjectNode();
        result.put("confirmationId", "cfm-web-" + UUID.randomUUID());
        result.put("expiresAt", Instant.now().plusSeconds(300).toString());
        result.set("preview", quote);
        return result;
    }

    @PostMapping("/orders/confirm")
    public JsonNode confirmOrder(@RequestBody JsonNode body, HttpServletRequest request) {
        validateProduct(body);
        String key = request.getHeader("Idempotency-Key");
        if (key == null || !key.matches("cfm-web-[a-f0-9-]{36}")
                || !body.path("expectedUnitPriceMinor").isIntegralNumber()
                || !body.path("expectedPayableMinor").isIntegralNumber()) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "确认编号或预览金额无效");
        }
        // Trade resolves today's price, validates the quote and enforces user + key uniqueness.
        return call(request, "POST", "/api/orders", body);
    }

    private static void validateProduct(JsonNode body) {
        JsonNode quantity = body.path("quantity");
        if (!"PRODUCT".equals(body.path("itemType").asText()) || !quantity.isIntegralNumber()
                || !quantity.canConvertToInt() || quantity.asInt() < 1 || quantity.asInt() > 20) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "invalid product or quantity");
        }
    }

    @GetMapping("/orders/by-idempotency-key/{key}")
    public JsonNode lookupOrder(@PathVariable String key, HttpServletRequest request) {
        BrowserBusinessController.id(key);
        return call(request, "GET", "/api/orders/by-idempotency-key/" + key, null);
    }
}
