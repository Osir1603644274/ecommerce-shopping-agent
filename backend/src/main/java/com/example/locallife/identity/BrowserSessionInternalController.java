package com.example.locallife.identity;

import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.web.bind.annotation.*;
import java.util.Map;

/** Never routed by the public gateway. Tokens are returned only to the Agent service. */
@RestController
@RequestMapping("/internal/browser-session")
@ConditionalOnProperty(name="local-life.browser.enabled", havingValue="true")
public class BrowserSessionInternalController {
    private final BrowserSessionService sessions;
    private final String secret;
    public BrowserSessionInternalController(BrowserSessionService sessions,
            @Value("${local-life.browser.internal-token:${LOCAL_LIFE_BROWSER_INTERNAL_TOKEN:}}") String secret) {
        this.sessions=sessions; this.secret=secret;
    }
    @PostMapping("/resolve")
    public Map<String,String> resolve(@RequestBody Map<String,String> body,HttpServletRequest request,HttpServletResponse response) {
        String supplied=request.getHeader("X-Browser-Service-Token");
        if(secret.length()<32 || supplied==null || !BrowserSessionService.equal(secret,supplied))
            throw new BrowserSessionFailure(403,"service authentication required");
        if(body.size()!=2 || !body.containsKey("sessionId") || !body.containsKey("csrfToken"))
            throw new BrowserSessionFailure(400,"invalid session request");
        response.setHeader("Cache-Control","no-store");
        var session=sessions.require(body.get("sessionId"),body.get("csrfToken"));
        return Map.of("accessToken",session.accessToken(),"userId",session.userId(),"username",session.username(),
                "sessionBinding",session.sessionBinding());
    }
}
