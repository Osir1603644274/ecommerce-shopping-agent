package com.example.locallife.identity;

import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.servlet.http.Cookie;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;
import org.springframework.security.oauth2.jwt.Jwt;
import org.springframework.security.oauth2.jwt.JwtDecoder;
import java.util.*;
import java.util.concurrent.*;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class BrowserSessionServiceTests {
    BrowserSessionStore store; AuthService auth; JwtDecoder decoder; BrowserSessionService sessions;
    Map<String,String> data; ObjectMapper json=new ObjectMapper();
    String id="existing_browser_cookie_012345678901234567890", csrf="csrf-original";
    @BeforeEach void setup() {
        store=mock(BrowserSessionStore.class); auth=mock(AuthService.class); decoder=mock(JwtDecoder.class);
        data=new ConcurrentHashMap<>();
        when(store.get(anyString())).thenAnswer(i->data.get(i.getArgument(0)));
        doAnswer(i->{data.put(i.getArgument(0),i.getArgument(1));return null;}).when(store).put(anyString(),anyString(),anyLong());
        doAnswer(i->{data.remove(i.getArgument(0));return null;}).when(store).delete(anyString());
        when(store.cas(anyString(),anyString(),nullable(String.class),anyLong())).thenAnswer(i->{
            synchronized(data) {
                String key=i.getArgument(0), expected=i.getArgument(1), next=i.getArgument(2);
                if(!Objects.equals(data.get(key),expected))return false;
                if(next==null)data.remove(key);else data.put(key,next);return true;
            }
        });
        when(decoder.decode(anyString())).thenAnswer(i->Jwt.withTokenValue(i.getArgument(0)).header("alg","HS256")
                .subject("u1").claim("username","alice").claim("type","access").build());
        sessions=new BrowserSessionService(store,auth,json,decoder,false);
        seed(false);
    }
    Map<String,Object> envelope(boolean expired) {
        long now=BrowserSessionService.now();
        return new LinkedHashMap<>(Map.of("accessToken","access-original","refreshToken","refresh-original","username","alice",
                "csrfDigest",BrowserSessionService.digest(csrf),"sessionBinding",BrowserSessionService.digest(id),
                "accessExpiresAtEpoch",now+(expired?-1:300),"refreshExpiresAtEpoch",now+3000,"sessionExpiresAtEpoch",now+1500));
    }
    void seed(boolean expired) {data.put(BrowserSessionService.key(id),sessions.encode(envelope(expired)));}
    MockHttpServletRequest request() {
        var r=new MockHttpServletRequest();r.setScheme("http");r.addHeader("Host","127.0.0.1:15175");r.addHeader("Origin","http://127.0.0.1:15175");
        r.addHeader(BrowserSessionService.CSRF,csrf);r.setCookies(new Cookie(BrowserSessionService.COOKIE,id));return r;
    }
    AuthTokensResponse tokens() {return new AuthTokensResponse("access-new","refresh-new","Bearer",900,3600,new AuthUserResponse("u1","alice",List.of("USER")));}
    @Test void keepsExistingCookieAndIdentityWithoutExposingTokensInMe() {
        assertThat(sessions.require(request()).userId()).isEqualTo("u1");
        var result=sessions.me(request());
        assertThat(result).containsKeys("authenticated","username","csrfToken").doesNotContainKeys("accessToken","refreshToken");
        assertThat(data).containsKey(BrowserSessionService.key(id));
        verifyNoInteractions(auth);
    }
    @Test void loginIssuesHttpOnlyCookieAndNoBrowserJwt() {
        when(auth.login(any())).thenReturn(tokens());var response=new MockHttpServletResponse();
        var result=sessions.login(new RegisterRequest("alice","password1"),response,false);
        assertThat(result).containsOnlyKeys("authenticated","username","csrfToken");
        assertThat(response.getHeader("Set-Cookie")).contains("HttpOnly","SameSite=Lax","Path=/").doesNotContain("access-new","refresh-new");
    }
    @Test void rejectsCrossSiteRequests() {
        var request=request();request.removeHeader("Origin");request.addHeader("Origin","https://attacker.invalid");
        assertThatThrownBy(()->sessions.require(request)).isInstanceOf(BrowserSessionFailure.class).hasMessage("same-origin request required");
    }
    @Test void rejectsMissingCookie() {
        var request=request();request.setCookies();
        assertThatThrownBy(()->sessions.me(request)).isInstanceOf(BrowserSessionFailure.class).hasMessage("authentication required");
    }
    @Test void legacyOpenTabSurvivesMeAndNewTabsShareStableToken() {
        long deadline=BrowserSessionService.number(sessions.decode(data.get(BrowserSessionService.key(id))),"sessionExpiresAtEpoch");
        var first=sessions.me(request());
        var second=sessions.me(request());
        assertThat(first.get("csrfToken")).isEqualTo(second.get("csrfToken")).isNotEqualTo(csrf);
        assertThat(sessions.require(request()).userId()).isEqualTo("u1");
        assertThat(sessions.require(id,(String)first.get("csrfToken")).userId()).isEqualTo("u1");
        var stored=sessions.decode(data.get(BrowserSessionService.key(id)));
        assertThat(stored.get("legacyCsrfDigest")).isEqualTo(BrowserSessionService.digest(csrf));
        assertThat(BrowserSessionService.number(stored,"sessionExpiresAtEpoch")).isEqualTo(deadline);
    }
    @Test void newLoginTokenStaysStableAcrossReadsWithoutSessionWrites() {
        when(auth.login(any())).thenReturn(tokens());var response=new MockHttpServletResponse();
        var login=sessions.login(new RegisterRequest("alice","password1"),response,false);
        String cookie=response.getHeader("Set-Cookie").split(";",2)[0].split("=",2)[1];
        var r=request();r.setCookies(new Cookie(BrowserSessionService.COOKIE,cookie));
        assertThat(sessions.me(r).get("csrfToken")).isEqualTo(login.get("csrfToken"));
        assertThat(sessions.me(r).get("csrfToken")).isEqualTo(login.get("csrfToken"));
        assertThat(sessions.require(cookie,(String)login.get("csrfToken")).userId()).isEqualTo("u1");
        assertThat(sessions.decode(data.get(BrowserSessionService.key(cookie)))).doesNotContainKey("legacyCsrfDigest");
        verify(store,never()).cas(anyString(),anyString(),nullable(String.class),anyLong());
    }
    @Test void concurrentLegacyMigrationPublishesOneTokenAcrossInstances() throws Exception {
        var other=new BrowserSessionService(store,auth,json,decoder,false);
        var executor=Executors.newFixedThreadPool(6);
        var start=new CountDownLatch(1);
        try {
            var tasks=new ArrayList<Future<Object>>();
            for(int i=0;i<6;i++) {
                var service=i%2==0?sessions:other;
                tasks.add(executor.submit(()->{start.await();return service.me(request()).get("csrfToken");}));
            }
            start.countDown();var values=new HashSet<Object>();
            for(var future:tasks)values.add(future.get(3,TimeUnit.SECONDS));
            assertThat(values).hasSize(1);
            assertThat(sessions.require(request()).userId()).isEqualTo("u1");
        } finally {executor.shutdownNow();}
    }
    @Test void tokenRefreshPreservesBothStableAndLegacyCsrf() {
        String stable=(String)sessions.me(request()).get("csrfToken");
        var value=sessions.decode(data.get(BrowserSessionService.key(id)));
        value.put("accessExpiresAtEpoch",BrowserSessionService.now()-1);data.put(BrowserSessionService.key(id),sessions.encode(value));
        when(auth.refresh(any())).thenReturn(tokens());
        assertThat(sessions.me(request()).get("csrfToken")).isEqualTo(stable);
        assertThat(sessions.require(id,stable).accessToken()).isEqualTo("access-new");
        assertThat(sessions.require(request()).accessToken()).isEqualTo("access-new");
        verify(auth,times(1)).refresh(any());
    }
    @Test void logoutRevokesStableAndLegacyTokensTogether() {
        String stable=(String)sessions.me(request()).get("csrfToken");
        sessions.logout(request(),new MockHttpServletResponse());
        assertThatThrownBy(()->sessions.require(id,stable)).isInstanceOf(BrowserSessionFailure.class);
        assertThatThrownBy(()->sessions.require(request())).isInstanceOf(BrowserSessionFailure.class);
    }
    @Test void migratedSessionStillRejectsMissingWrongAndOtherSessionTokens() {
        sessions.me(request());
        for(String token:Arrays.asList(null,"wrong",""))
            assertThatThrownBy(()->sessions.require(id,token)).isInstanceOf(BrowserSessionFailure.class).hasMessage("csrf validation failed");
        String second="other_browser_cookie_012345678901234567890";
        var value=envelope(false);value.put("sessionBinding",BrowserSessionService.digest(second));value.put("csrfDigest",BrowserSessionService.digest("other-csrf"));
        data.put(BrowserSessionService.key(second),sessions.encode(value));
        var r=request();r.setCookies(new Cookie(BrowserSessionService.COOKIE,second));
        String otherToken=(String)sessions.me(r).get("csrfToken");
        assertThatThrownBy(()->sessions.require(id,otherToken)).isInstanceOf(BrowserSessionFailure.class).hasMessage("csrf validation failed");
    }
    @Test void anotherCookieCannotReuseFirstUsersCsrf() {
        String second="other_browser_cookie_012345678901234567890";
        var value=envelope(false); value.put("sessionBinding",BrowserSessionService.digest(second)); value.put("csrfDigest",BrowserSessionService.digest("other-csrf"));
        data.put(BrowserSessionService.key(second),sessions.encode(value));
        var request=request();request.setCookies(new Cookie(BrowserSessionService.COOKIE,second));
        assertThatThrownBy(()->sessions.require(request)).isInstanceOf(BrowserSessionFailure.class).hasMessage("csrf validation failed");
    }
    @Test void expiredSessionIsRemovedWithoutRefresh() {
        var value=envelope(false);value.put("sessionExpiresAtEpoch",BrowserSessionService.now()-1);data.put(BrowserSessionService.key(id),sessions.encode(value));
        assertThatThrownBy(()->sessions.load(id)).isInstanceOf(BrowserSessionFailure.class);
        assertThat(data).isEmpty();verifyNoInteractions(auth);
    }
    @Test void refreshOnceAcrossConcurrentReadersAndKeepAbsoluteDeadline() throws Exception {
        seed(true);long fixed=BrowserSessionService.number(sessions.decode(data.get(BrowserSessionService.key(id))),"sessionExpiresAtEpoch");
        when(auth.refresh(any())).thenAnswer(i->{Thread.sleep(100);return tokens();});
        var executor=Executors.newFixedThreadPool(6);
        try {
            var tasks=new ArrayList<Future<BrowserSessionService.Session>>();
            for(int i=0;i<6;i++)tasks.add(executor.submit(()->sessions.load(id)));
            for(var future:tasks)assertThat(future.get(3,TimeUnit.SECONDS).accessToken()).isEqualTo("access-new");
        } finally {executor.shutdownNow();}
        verify(auth,times(1)).refresh(any());
        assertThat(BrowserSessionService.number(sessions.decode(data.get(BrowserSessionService.key(id))),"sessionExpiresAtEpoch")).isEqualTo(fixed);
    }
    @Test void concurrentLogoutCannotBeUndoneByRefresh() {
        seed(true);when(auth.refresh(any())).thenAnswer(i->{data.clear();return tokens();});
        assertThatThrownBy(()->sessions.load(id)).isInstanceOf(BrowserSessionFailure.class);
        assertThat(data).isEmpty();
    }
    @Test void refreshFailureNeverReusesConsumedToken() {
        seed(true);when(auth.refresh(any())).thenThrow(new IllegalStateException("lost response"));
        assertThatThrownBy(()->sessions.load(id)).isInstanceOf(BrowserSessionFailure.class);
        assertThatThrownBy(()->sessions.load(id)).isInstanceOf(BrowserSessionFailure.class);
        verify(auth,times(1)).refresh(any()); assertThat(data).isEmpty();
    }
    @Test void logoutDeletesSessionAndCookieAndRevokesRefreshFamily() {
        var response=new MockHttpServletResponse();sessions.logout(request(),response);
        assertThat(data).isEmpty(); assertThat(response.getHeader("Set-Cookie")).contains("Max-Age=0");
        verify(auth).logout(new RefreshRequest("refresh-original"));
    }
    @Test void internalResolverFailsClosedWithoutStrongSecret() {
        var controller=new BrowserSessionInternalController(sessions,"");
        assertThatThrownBy(()->controller.resolve(Map.of("sessionId",id),request(),new MockHttpServletResponse()))
                .isInstanceOf(BrowserSessionFailure.class).hasMessage("service authentication required");
    }
    @Test void internalResolverRequiresSecretAndReturnsOnlyServerEnvelope() {
        String secret="internal-only-012345678901234567890123456789";
        var controller=new BrowserSessionInternalController(sessions,secret);var request=request();
        assertThatThrownBy(()->controller.resolve(Map.of("sessionId",id),request,new MockHttpServletResponse())).isInstanceOf(BrowserSessionFailure.class);
        request.addHeader("X-Browser-Service-Token",secret);
        assertThatThrownBy(()->controller.resolve(Map.of("sessionId",id,"csrfToken","wrong"),request,new MockHttpServletResponse()))
                .isInstanceOf(BrowserSessionFailure.class).hasMessage("csrf validation failed");
        assertThat(controller.resolve(Map.of("sessionId",id,"csrfToken",request.getHeader(BrowserSessionService.CSRF)),request,new MockHttpServletResponse()))
                .containsOnlyKeys("accessToken","userId","username","sessionBinding");
    }
}
