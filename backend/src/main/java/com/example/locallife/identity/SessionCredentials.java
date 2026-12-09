package com.example.locallife.identity;

interface SessionCredentials {
    AuthTokensResponse register(RegisterRequest request);
    AuthTokensResponse login(LoginRequest request);
    AuthTokensResponse refresh(RefreshRequest request);
    void logout(RefreshRequest request);
}
