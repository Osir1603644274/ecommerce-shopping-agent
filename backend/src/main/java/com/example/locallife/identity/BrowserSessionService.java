package com.example.locallife.identity;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.servlet.http.Cookie;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.http.ResponseCookie;
import org.springframework.security.oauth2.jwt.JwtDecoder;
import org.springframework.stereotype.Service;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.time.Instant;
import java.util.Base64;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.locks.LockSupport;

/** Java owns opaque browser sessions and one-use refresh-token rotation. */
@Service
@ConditionalOnProperty(name="local-life.browser.enabled", havingValue="true")
public class BrowserSessionService {
    public static final String COOKIE = "commerce_demo_session";
    public static final String CSRF = "X-CSRF-Token";
    private final BrowserSessionStore store;
    private final SessionCredentials auth;
    private final ObjectMapper json;
    private final JwtDecoder accessDecoder;
    private final boolean secureCookie;
    public record Session(String accessToken, String userId, String username, String csrfDigest, String sessionBinding, String legacyCsrfDigest) {
        @Override public String toString() { return "BrowserSession[redacted]"; }
    }
    public BrowserSessionService(BrowserSessionStore store, SessionCredentials auth, ObjectMapper json,
            @Qualifier("accessJwtDecoder") JwtDecoder accessDecoder,
            @Value("${local-life.browser.cookie-secure:${LOCAL_LIFE_BROWSER_COOKIE_SECURE:false}}") boolean secureCookie) {
        this.store=store; this.auth=auth; this.json=json; this.accessDecoder=accessDecoder; this.secureCookie=secureCookie;
    }
    public Session require(HttpServletRequest request) {
        requireSameOrigin(request);
        return require(cookie(request), request.getHeader(CSRF));
    }
    Session require(String sessionId, String csrf) {
        Session session=load(sessionId);
        if (csrf==null || csrf.length()>256)
            throw new BrowserSessionFailure(403,"csrf validation failed");
        String supplied=digest(csrf);
        // Existing open tabs retain their pre-migration token until this session expires.
        boolean valid=equal(session.csrfDigest(),supplied);
        if(session.legacyCsrfDigest()!=null) valid |= equal(session.legacyCsrfDigest(),supplied);
        if(!valid) throw new BrowserSessionFailure(403,"csrf validation failed");
        return session;
    }
    public Session load(String id) {
        Map<String,Object> value=envelope(id);
        try {
            var jwt=accessDecoder.decode(string(value,"accessToken"));
            if (jwt.getSubject()==null || jwt.getSubject().isBlank() || !"access".equals(jwt.getClaimAsString("type")) || !string(value,"username").equals(jwt.getClaimAsString("username")))
                throw expired();
            return new Session(string(value,"accessToken"),jwt.getSubject(),string(value,"username"),string(value,"csrfDigest"),string(value,"sessionBinding"),
                    value.get("legacyCsrfDigest") instanceof String legacy ? legacy : null);
        } catch (BrowserSessionFailure e) { throw e; }
        catch (RuntimeException e) { throw expired(); }
    }
    public Map<String,Object> login(RegisterRequest credentials, HttpServletResponse response, boolean register) {
        AuthTokensResponse tokens=register ? auth.register(credentials) : auth.login(new LoginRequest(credentials.username(),credentials.password()));
        String id=random(), csrf=random(); long now=now(), ttl=tokens.refreshExpiresInSeconds()-30;
        if (ttl<=0) throw new BrowserSessionFailure(503,"identity authority invalid");
        Map<String,Object> value=new LinkedHashMap<>();
        value.put("accessToken",tokens.accessToken()); value.put("refreshToken",tokens.refreshToken());
        value.put("username",tokens.user().username()); value.put("csrfDigest",digest(csrf)); value.put("sessionBinding",digest(id));
        value.put("csrfToken",csrf);
        value.put("accessExpiresAtEpoch",now+tokens.accessExpiresInSeconds()-30);
        value.put("refreshExpiresAtEpoch",now+ttl); value.put("sessionExpiresAtEpoch",now+ttl);
        store.put(key(id),encode(value),ttl);
        response.addHeader("Set-Cookie",ResponseCookie.from(COOKIE,id).httpOnly(true).secure(secureCookie).sameSite("Lax").path("/").maxAge(ttl).build().toString());
        return Map.of("authenticated",true,"username",tokens.user().username(),"csrfToken",csrf);
    }
    public Map<String,Object> me(HttpServletRequest request) {
        requireSameOrigin(request);
        String id=cookie(request); load(id); String key=key(id);
        for(int attempt=0;attempt<10;attempt++) {
            envelope(id); // Complete refresh before reading or migrating the session CSRF token.
            String raw=store.get(key); if(raw==null) throw expired();
            Map<String,Object> value=decode(raw);
            if(value.containsKey("refreshPendingAtEpoch")) continue;
            long ttl=deadline(value)-now();
            if(ttl<=0) throw expired();
            if(value.get("csrfToken") instanceof String csrf && equal(digest(csrf),string(value,"csrfDigest")))
                return Map.of("authenticated",true,"username",string(value,"username"),"csrfToken",csrf);
            // Old sessions contain only a digest, which cannot recover the original token.
            // Atomically add one stable token while keeping that digest for already open tabs.
            String csrf=random(); value.put("legacyCsrfDigest",string(value,"csrfDigest"));
            value.put("csrfToken",csrf); value.put("csrfDigest",digest(csrf));
            if(store.cas(key,raw,encode(value),ttl))
                return Map.of("authenticated",true,"username",string(value,"username"),"csrfToken",csrf);
        }
        throw new BrowserSessionFailure(503,"authentication refresh in progress");
    }
    public void logout(HttpServletRequest request,HttpServletResponse response) {
        require(request); String id=cookie(request), key=key(id);
        String raw=store.get(key);
        // Delete first: a concurrent refresh CAS cannot revive this session.
        store.delete(key);
        response.addHeader("Set-Cookie",ResponseCookie.from(COOKIE,"").httpOnly(true).secure(secureCookie).sameSite("Lax").path("/").maxAge(0).build().toString());
        if(raw!=null) auth.logout(new RefreshRequest(string(decode(raw),"refreshToken")));
    }
    Map<String,Object> envelope(String id) {
        if(id==null || !id.matches("[A-Za-z0-9_-]{20,128}")) throw new BrowserSessionFailure(401,"authentication required");
        String key=key(id); long waitDeadline=System.nanoTime()+8_000_000_000L;
        while(true) {
            String raw=store.get(key); if(raw==null) throw expired();
            Map<String,Object> value=decode(raw); long now=now();
            if(!equal(digest(id),string(value,"sessionBinding"))) throw expired();
            long ttl=deadline(value)-now;
            if(ttl<=0) {store.cas(key,raw,null,1); throw expired();}
            if(value.containsKey("refreshPendingAtEpoch")) {
                if(now-number(value,"refreshPendingAtEpoch")>=30) {store.cas(key,raw,null,1); throw expired();}
                if(System.nanoTime()>=waitDeadline) throw new BrowserSessionFailure(503,"authentication refresh in progress");
                LockSupport.parkNanos(25_000_000L);
                if(Thread.currentThread().isInterrupted()) throw new BrowserSessionFailure(503,"authentication refresh interrupted");
                continue;
            }
            if(number(value,"accessExpiresAtEpoch")>now) return value;
            if(!value.containsKey("refreshExpiresAtEpoch")) {store.cas(key,raw,null,1); throw expired();}
            Map<String,Object> claimed=new LinkedHashMap<>(value); claimed.put("refreshPendingAtEpoch",now);
            String claim=encode(claimed);
            if(!store.cas(key,raw,claim,ttl)) continue;
            try {
                AuthTokensResponse tokens=auth.refresh(new RefreshRequest(string(value,"refreshToken")));
                if(!tokens.user().username().equals(string(value,"username"))) throw expired();
                value.put("accessToken",tokens.accessToken()); value.put("refreshToken",tokens.refreshToken());
                value.put("accessExpiresAtEpoch",now()+tokens.accessExpiresInSeconds()-30);
                value.put("refreshExpiresAtEpoch",now()+tokens.refreshExpiresInSeconds()-30);
                ttl=deadline(value)-now();
                if(ttl<=0 || !store.cas(key,claim,encode(value),ttl)) throw expired();
                return value;
            } catch(RuntimeException e) {store.cas(key,claim,null,1); throw expired();}
        }
    }
    public static void requireSameOrigin(HttpServletRequest request) {
        String host=request.getHeader("Host");
        String expected=request.getScheme()+"://"+host;
        String origin=request.getHeader("Origin"), site=request.getHeader("Sec-Fetch-Site");
        if(host!=null && expected.equals(origin)) return;
        if(origin==null && ("same-origin".equals(site) || "none".equals(site))) return;
        throw new BrowserSessionFailure(403,"same-origin request required");
    }
    public static String cookie(HttpServletRequest request) {
        if(request.getCookies()!=null) for(Cookie cookie:request.getCookies()) if(COOKIE.equals(cookie.getName())) return cookie.getValue();
        return null;
    }
    static String key(String id) { return "commerce:demo:session:"+digest(id); }
    public static String digest(String value) {
        try {return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(value.getBytes(StandardCharsets.UTF_8)));}
        catch(Exception e) {throw new IllegalStateException(e);}
    }
    static boolean equal(String a,String b) {return MessageDigest.isEqual(a.getBytes(StandardCharsets.UTF_8),b.getBytes(StandardCharsets.UTF_8));}
    static String random() {byte[] value=new byte[32]; new SecureRandom().nextBytes(value); return Base64.getUrlEncoder().withoutPadding().encodeToString(value);}
    static long now() {return Instant.now().getEpochSecond();}
    static long deadline(Map<String,Object> value) {
        return value.containsKey("sessionExpiresAtEpoch") ? Math.min(number(value,"sessionExpiresAtEpoch"),number(value,"refreshExpiresAtEpoch")) : number(value,"accessExpiresAtEpoch");
    }
    static String string(Map<String,Object> value,String name) {Object v=value.get(name); if(!(v instanceof String s) || s.isEmpty()) throw expired(); return s;}
    static long number(Map<String,Object> value,String name) {Object v=value.get(name); if(!(v instanceof Number n)) throw expired(); return n.longValue();}
    static BrowserSessionFailure expired() {return new BrowserSessionFailure(401,"authentication expired");}
    Map<String,Object> decode(String raw) {try {return json.readValue(raw,new TypeReference<LinkedHashMap<String,Object>>(){});}catch(Exception e){throw expired();}}
    String encode(Map<String,Object> value) {try{return json.writeValueAsString(value);}catch(Exception e){throw new IllegalStateException(e);}}
}
