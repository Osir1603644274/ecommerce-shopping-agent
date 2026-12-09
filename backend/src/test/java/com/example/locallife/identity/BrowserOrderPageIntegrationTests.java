package com.example.locallife.identity;

import com.example.locallife.browsercommerce.BrowserBusinessController;
import com.example.locallife.browsercommerce.TransactionBackendClient;
import com.example.locallife.ordering.OrderPageService;
import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.servlet.http.Cookie;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.context.bean.override.mockito.MockitoSpyBean;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.request.MockHttpServletRequestBuilder;
import org.springframework.transaction.annotation.Transactional;

import java.net.HttpCookie;
import java.time.LocalDateTime;
import java.util.HashMap;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.*;
import static org.springframework.security.test.web.servlet.request.SecurityMockMvcRequestPostProcessors.jwt;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

@SpringBootTest(properties = "local-life.browser.enabled=true")
@AutoConfigureMockMvc
@Transactional
class BrowserOrderPageIntegrationTests {
    private static final String PAGE = "/api/browser/orders/page";
    private static final long PRODUCT_ID = 9_007_199_254_740_993L;
    private static final LocalDateTime TIME = LocalDateTime.of(2026, 9, 4, 12, 0);

    @Autowired MockMvc mvc;
    @Autowired JdbcTemplate jdbc;
    @Autowired ObjectMapper json;
    @MockitoBean BrowserSessionStore store;
    @MockitoBean TransactionBackendClient backend;
    @MockitoSpyBean OrderPageService pages;

    private BrowserSession alice;
    private BrowserSession bob;

    @BeforeEach void setUp() throws Exception {
        var sessions = new HashMap<String, String>();
        doAnswer(invocation -> {
            sessions.put(invocation.getArgument(0), invocation.getArgument(1));
            return null;
        }).when(store).put(anyString(), anyString(), anyLong());
        when(store.get(anyString())).thenAnswer(invocation -> sessions.get(invocation.getArgument(0)));
        alice = register("browser-page-alice");
        bob = register("browser-page-bob");
    }

    @AfterEach void noHttpForwarding() {
        verifyNoInteractions(backend);
    }

    @Test void queriesOwnOrdersInReceivingInstanceAndPreservesResponse() throws Exception {
        String newest = null;
        for (int i = 0; i < 21; i++) {
            newest = addOrder(alice.userId(), "PAID", TIME.plusSeconds(i));
        }
        addOrder(bob.userId(), "PAID", TIME.plusMinutes(1));

        var browser = mvc.perform(page(alice).header("X-User-Id", bob.userId()))
                .andExpect(status().isOk())
                .andExpect(handler().methodName("orders"))
                .andExpect(request().asyncNotStarted())
                .andExpect(jsonPath("$.orders.length()").value(20))
                .andExpect(jsonPath("$.orders[0].id").value(newest))
                .andExpect(jsonPath("$.orders[0].items[0].id").isString())
                .andExpect(jsonPath("$.orders[0].items[0].itemId").value(Long.toString(PRODUCT_ID)))
                .andExpect(jsonPath("$.hasMore").value(true))
                .andReturn().getResponse();
        verify(pages).page(alice.userId(), 20, null, null);

        var javaApi = mvc.perform(get("/api/orders/page").with(jwt().jwt(j -> j.subject(alice.userId()))))
                .andExpect(status().isOk()).andReturn().getResponse();
        var expected = BrowserBusinessController.browserIds(json.readTree(javaApi.getContentAsByteArray()).get("data"));
        assertThat(json.readTree(browser.getContentAsByteArray())).isEqualTo(expected);
    }

    @Test void filtersAndContinuesPageWithCursorBoundToUserAndStatus() throws Exception {
        String older = addOrder(alice.userId(), "PAID", TIME);
        String newer = addOrder(alice.userId(), "PAID", TIME.plusSeconds(1));
        addOrder(alice.userId(), "CANCELLED", TIME.plusSeconds(2));
        addOrder(bob.userId(), "PAID", TIME.plusSeconds(3));

        var firstPage = mvc.perform(page(alice).queryParam("size", "1").queryParam("status", " paid "))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.orders.length()").value(1))
                .andExpect(jsonPath("$.orders[0].id").value(newer))
                .andExpect(jsonPath("$.hasMore").value(true))
                .andReturn().getResponse();
        String cursor = json.readTree(firstPage.getContentAsByteArray()).get("nextCursor").asText();

        mvc.perform(page(alice).queryParam("size", "1").queryParam("status", "PAID").queryParam("cursor", cursor))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.orders.length()").value(1))
                .andExpect(jsonPath("$.orders[0].id").value(older))
                .andExpect(jsonPath("$.hasMore").value(false))
                .andExpect(jsonPath("$.nextCursor").isEmpty());
        mvc.perform(page(bob).queryParam("status", "PAID").queryParam("cursor", cursor))
                .andExpect(status().isBadRequest()).andExpect(jsonPath("$.detail").isString());
        mvc.perform(page(alice).queryParam("status", "CANCELLED").queryParam("cursor", cursor))
                .andExpect(status().isBadRequest());
    }

    @Test void rejectsUnauthenticatedAndInvalidRequestsBeforeQueryingOrders() throws Exception {
        mvc.perform(get(PAGE).header("Sec-Fetch-Site", "same-origin"))
                .andExpect(status().isUnauthorized()).andExpect(jsonPath("$.detail").isString());
        mvc.perform(get(PAGE).header("Sec-Fetch-Site", "same-origin").cookie(alice.cookie()))
                .andExpect(status().isForbidden());
        mvc.perform(page(alice).queryParam("userId", bob.userId())).andExpect(status().isBadRequest());
        mvc.perform(page(alice).queryParam("size", "1", "2")).andExpect(status().isBadRequest());
        mvc.perform(page(alice).queryParam("size", "101")).andExpect(status().isBadRequest());
        verifyNoInteractions(pages);
        mvc.perform(page(alice).queryParam("status", "UNKNOWN"))
                .andExpect(status().isBadRequest()).andExpect(jsonPath("$.detail").isString());
    }

    private BrowserSession register(String username) throws Exception {
        var response = mvc.perform(post("/api/browser/register").header("Sec-Fetch-Site", "same-origin")
                        .contentType("application/json")
                        .content(json.writeValueAsString(new RegisterRequest(username, "test-password"))))
                .andExpect(status().isOk()).andReturn().getResponse();
        var session = HttpCookie.parse(response.getHeader("Set-Cookie")).get(0);
        String csrf = json.readTree(response.getContentAsByteArray()).get("csrfToken").asText();
        String userId = jdbc.queryForObject("SELECT id FROM user_account WHERE username = ?", String.class, username);
        return new BrowserSession(userId, new Cookie(session.getName(), session.getValue()), csrf);
    }

    private String addOrder(String userId, String status, LocalDateTime time) {
        String id = UUID.randomUUID().toString();
        jdbc.update("""
                INSERT INTO customer_order(id,order_no,user_id,idempotency_key,request_hash,status,
                    total_minor,discount_minor,payable_minor,currency,expires_at,version,created_at)
                VALUES(?,?,?,?,?,?,100,0,100,'CNY',?,0,?)
                """, id, id.replace("-", ""), userId, id, "hash", status, time.plusDays(1), time);
        jdbc.update("""
                INSERT INTO order_item(order_id,item_type,item_id,title_snapshot,unit_price_minor,quantity,subtotal_minor,evidence_json)
                VALUES(?,'PRODUCT',?,'snapshot',100,1,100,'{}')
                """, id, PRODUCT_ID);
        return id;
    }

    private static MockHttpServletRequestBuilder page(BrowserSession session) {
        return get(PAGE).header("Sec-Fetch-Site", "same-origin")
                .cookie(session.cookie()).header(BrowserSessionService.CSRF, session.csrfToken());
    }

    private record BrowserSession(String userId, Cookie cookie, String csrfToken) { }
}
