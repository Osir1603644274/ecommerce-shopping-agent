package com.example.locallife.identity;

import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import jakarta.validation.Valid;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.web.bind.annotation.*;
import java.util.Map;

@RestController
@RequestMapping("/api/browser")
@ConditionalOnProperty(name="local-life.browser.enabled", havingValue="true")
public class BrowserSessionController {
    private final BrowserSessionService sessions;
    private final boolean simulator;
    public BrowserSessionController(BrowserSessionService sessions,
            @Value("${local-life.payment.simulator-enabled:false}") boolean simulator) {
        this.sessions=sessions; this.simulator=simulator;
    }
    @GetMapping("/capability")
    public Map<String,Boolean> capability() {return Map.of("enabled",true,"paymentSimulationEnabled",simulator);}
    @PostMapping("/login")
    public Map<String,Object> login(@Valid @RequestBody RegisterRequest body,HttpServletRequest request,HttpServletResponse response) {
        BrowserSessionService.requireSameOrigin(request); response.setHeader("Cache-Control","no-store");
        return sessions.login(body,response,false);
    }
    @PostMapping("/register")
    public Map<String,Object> register(@Valid @RequestBody RegisterRequest body,HttpServletRequest request,HttpServletResponse response) {
        BrowserSessionService.requireSameOrigin(request); response.setHeader("Cache-Control","no-store");
        return sessions.login(body,response,true);
    }
    @GetMapping("/me")
    public Map<String,Object> me(HttpServletRequest request,HttpServletResponse response) {
        response.setHeader("Cache-Control","no-store"); return sessions.me(request);
    }
    @PostMapping("/logout")
    public Map<String,Boolean> logout(HttpServletRequest request,HttpServletResponse response) {
        response.setHeader("Cache-Control","no-store"); sessions.logout(request,response); return Map.of("loggedOut",true);
    }
}
