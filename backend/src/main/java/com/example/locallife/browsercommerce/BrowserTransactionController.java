package com.example.locallife.browsercommerce;

import com.example.locallife.identity.BrowserSessionService;
import com.fasterxml.jackson.databind.JsonNode;
import jakarta.servlet.http.HttpServletRequest;
import org.springframework.web.bind.annotation.*;
import java.util.Map;

@RestController
@org.springframework.boot.autoconfigure.condition.ConditionalOnProperty(name="local-life.browser.enabled",havingValue="true")
@RequestMapping("/api/browser/transactions")
public class BrowserTransactionController {
    private final BrowserSessionService sessions; private final TransactionCommandService commands;
    public BrowserTransactionController(BrowserSessionService sessions,TransactionCommandService commands){this.sessions=sessions;this.commands=commands;}
    private TransactionCommandService.Caller caller(HttpServletRequest request){
        var s=sessions.require(request);
        // Like the existing Python workspace, a user's pending checkout survives login rotation.
        return new TransactionCommandService.Caller(s.userId(),TransactionCommandService.scope(s.userId(),"browser-workspace"),s.accessToken(),Map.of());
    }
    private JsonNode browser(JsonNode result){return BrowserBusinessController.browserIds(result.deepCopy());}
    @GetMapping("/current") public Map<String,JsonNode> current(HttpServletRequest request){return Map.of("checkout",browser(commands.current(caller(request))));}
    @PostMapping("/dismiss") public Map<String,Boolean> dismiss(HttpServletRequest request){commands.dismiss(caller(request));return Map.of("dismissed",true);}
    @PostMapping("/preview") public JsonNode preview(@RequestBody JsonNode input,HttpServletRequest request){return browser(commands.preview(caller(request),"create_order",input));}
    @PostMapping("/payment-preview") public JsonNode payment(@RequestBody JsonNode input,HttpServletRequest request){return browser(commands.preview(caller(request),"create_payment",input));}
    @PostMapping("/cancel-preview") public JsonNode cancel(@RequestBody JsonNode input,HttpServletRequest request){return browser(commands.preview(caller(request),"cancel_order",input));}
    @PostMapping("/refund-preview") public JsonNode refund(@RequestBody JsonNode input,HttpServletRequest request){return browser(commands.preview(caller(request),"create_refund",input));}
    @PostMapping("/confirm") public JsonNode confirm(@RequestBody JsonNode input,HttpServletRequest request){
        var caller=caller(request);
        // This dedicated, CSRF-protected browser action is the user's explicit confirmation.
        return browser(commands.confirmBrowser(caller,input.path("confirmationId").asText()));
    }
    @PostMapping("/reconcile") public JsonNode reconcile(@RequestBody JsonNode input,HttpServletRequest request){return browser(commands.reconcile(caller(request),input.path("confirmationId").asText()));}
}
