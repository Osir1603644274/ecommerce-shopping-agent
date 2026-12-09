package com.example.locallife.identity;

import com.example.locallife.common.ApiResponse;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.core.ParameterizedTypeReference;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.client.JdkClientHttpRequestFactory;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClientException;
import org.springframework.web.client.RestClientResponseException;

import java.io.IOException;
import java.net.http.HttpClient;
import java.time.Duration;

@Component
@ConditionalOnProperty(name="local-life.identity.mode", havingValue="remote")
class UserServiceClient implements SessionCredentials {
    private static final ParameterizedTypeReference<ApiResponse<AuthTokensResponse>> RESPONSE =
            new ParameterizedTypeReference<>() {};
    private final RestClient client;
    private final ObjectMapper json;

    UserServiceClient(@Value("${local-life.identity.url}") String url, ObjectMapper json) {
        var http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(2)).build();
        var transport = new JdkClientHttpRequestFactory(http);
        transport.setReadTimeout(Duration.ofSeconds(5));
        this.client = RestClient.builder().baseUrl(url).requestFactory(transport).build();
        this.json = json;
    }

    public AuthTokensResponse register(RegisterRequest request) { return post("register", request); }
    public AuthTokensResponse login(LoginRequest request) { return post("login", request); }
    public AuthTokensResponse refresh(RefreshRequest request) { return post("refresh", request); }
    public void logout(RefreshRequest request) { post("logout", request); }

    private AuthTokensResponse post(String action, Object body) {
        try {
            var response = client.post().uri("/api/auth/{action}", action)
                    .contentType(MediaType.APPLICATION_JSON).body(body).retrieve().body(RESPONSE);
            if (response == null || !response.success() || (response.data() == null && !"logout".equals(action)))
                throw unavailable();
            return response.data();
        } catch (RestClientResponseException rejected) {
            var status = HttpStatus.resolve(rejected.getStatusCode().value());
            if (status != null && status.is4xxClientError()) {
                try {
                    var error = json.readTree(rejected.getResponseBodyAsByteArray());
                    String message = error == null ? "" : error.path("message").asText();
                    throw new AuthFailureException(status, message.isBlank() ? "身份请求失败" : message);
                } catch (IOException malformed) {
                    throw new AuthFailureException(status, "身份请求失败");
                }
            }
            throw unavailable();
        } catch (RestClientException unavailable) {
            throw unavailable();
        }
    }

    private static AuthFailureException unavailable() {
        return new AuthFailureException(HttpStatus.SERVICE_UNAVAILABLE, "用户服务暂时不可用");
    }
}
