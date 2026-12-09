package com.example.locallife.browsercommerce;
import com.fasterxml.jackson.databind.JsonNode;
import jakarta.servlet.http.HttpServletRequest;
import org.springframework.web.bind.annotation.*;
@RestController
@org.springframework.boot.autoconfigure.condition.ConditionalOnProperty(name="local-life.browser.enabled",havingValue="true")
@RequestMapping("/api/browser/backend-traces")
public class BrowserTraceController {
    private final BrowserCallObservation observations;
    public BrowserTraceController(BrowserCallObservation observations){this.observations=observations;}
    @GetMapping("/{ticket}") public JsonNode read(@PathVariable String ticket,HttpServletRequest request){return observations.read(ticket,request);}
}
